# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

# tests/test_frontend_support_server.py
import pytest
from unittest.mock import patch, MagicMock, AsyncMock
from io import BytesIO
import json
from pathlib import Path
from fastapi.testclient import TestClient

from a2a.types import AgentCard

import httpx

from orchestrate.core.catalog_gate import CatalogGate
from orchestrate.core.model.execution_record import ExecutionStatus
from orchestrate.core.model.instance_binding import (
    InstanceBinding, InstanceRegistry, ServiceScope, SkillMapping,
)
from orchestrate.core.model.psop import PSOP
from orchestrate.core.model.role_catalog import RoleCatalog
from orchestrate.core.shared_handlers import SharedHandlers
from orchestrate.server.frontend_support_server import app


BASE = "/rest/v1/orchestrate"


@pytest.fixture
def client(account_session):
    """Create FastAPI test client"""
    with TestClient(app, headers=account_session) as client:
        yield client


@pytest.fixture
def mock_storage():
    """Mock SharedHandlers save/delete"""
    with patch('orchestrate.core.shared_handlers.SharedHandlers.save_psop'), \
         patch('orchestrate.core.shared_handlers.SharedHandlers.delete_psop'):
        yield


@pytest.fixture
def mock_retrieval():
    """Mock WorkflowRetrieval via SharedHandlers"""
    with patch('orchestrate.core.shared_handlers.SharedHandlers.retrieval') as mock:
        inner = MagicMock()
        mock.return_value = inner
        yield inner


@pytest.fixture
def mock_agent_lib():
    """Mock AgentRegistryClient (used internally by get_agent_cards)"""
    with patch('orchestrate.server.frontend_support_server.get_agent_cards', return_value=[]) as mock, \
         patch('orchestrate.server.frontend_support_server.get_raw_agent_cards', new=mock):
        yield mock


@pytest.fixture
def mock_parser():
    """Mock SolutionPackageParser"""
    from orchestrate.solution_package.parse_flow import SolutionPackageParser
    select_title = SolutionPackageParser.select_chapter_title
    with patch('orchestrate.server.frontend_support_server.SolutionPackageParser') as MockParser:
        MockParser.select_chapter_title.side_effect = select_title
        mock_instance = MockParser.return_value
        yield mock_instance


class TestParsePdfEndpoint:
    """Test /parse-pdf endpoint"""

    def test_parse_pdf_missing_file(self, client):
        """Test missing file"""
        response = client.post(f'{BASE}/parse-pdf')
        assert response.status_code == 422

    def test_parse_pdf_empty_filename(self, client):
        """Test empty filename.

        httpx's files= helper drops an empty filename from the multipart
        Content-Disposition header entirely, so the body is written by hand to
        keep filename="" explicit. Which layer rejects that explicit empty name
        depends on the multipart implementation: Starlette up to 1.8 passes it to
        the handler, whose own `if not file.filename` answers 400, while Starlette
        1.9 treats it as a missing upload and multipart validation answers 422
        before the handler runs. Both refuse the request, so assert the rejection
        rather than the layer that produced it.
        """
        body = (
            b'--boundary123\r\n'
            b'Content-Disposition: form-data; name="file"; filename=""\r\n'
            b'Content-Type: application/octet-stream\r\n\r\n'
            b'\r\n'
            b'--boundary123--\r\n'
        )
        response = client.post(
            f'{BASE}/parse-pdf',
            content=body,
            headers={'Content-Type': 'multipart/form-data; boundary=boundary123'},
        )
        assert response.status_code in (400, 422)
        if response.status_code == 400:
            assert 'Filename is required' in response.json()['message']

    def test_parse_pdf_wrong_extension(self, client):
        """Test non-PDF file"""
        response = client.post(f'{BASE}/parse-pdf', files={
            'file': ('test.txt', BytesIO(b'test'))
        })
        assert response.status_code == 400
        data = response.json()
        assert 'Invalid filename format' in data['message']

    def test_parse_pdf_not_pdf_content(self, client):
        """Test a .pdf-named file whose content isn't a real PDF"""
        response = client.post(f'{BASE}/parse-pdf', files={
            'file': ('test.pdf', BytesIO(b'not a pdf'))
        })
        assert response.status_code == 400
        assert 'not a valid PDF' in response.json()['message']

    def test_parse_pdf_success(self, client, mock_parser, tmp_path, monkeypatch):
        """Test successful PDF parsing: all chapters stored, chapter 5 -> PreFlow"""
        monkeypatch.setattr(
            "orchestrate.server.frontend_support_server.solution_package_manager.storage_dir",
            tmp_path,
        )
        mock_parser.parse_pdf_all_chapters.return_value = {
            '5. Interaction Flow': '# Test Markdown',
            '1. Overview': 'overview content',
        }

        response = client.post(f'{BASE}/parse-pdf', files={
            'file': ('test.pdf', BytesIO(b'%PDF-1.4 test'))
        })

        assert response.status_code == 200
        assert response.json()['data']['steps_md'] == "# Test Markdown"
        # the manager strips the .pdf extension when storing
        stored = json.loads((tmp_path / 'test.json').read_text(encoding='utf-8'))
        assert stored['chapters']['1. Overview'] == 'overview content'
        assert 'workflow_id' not in stored

    def test_parse_pdf_parse_failure(self, client, mock_parser):
        """Test parsing failure (no chapters extracted)"""
        mock_parser.parse_pdf_all_chapters.return_value = {}

        response = client.post(f'{BASE}/parse-pdf', files={
            'file': ('test.pdf', BytesIO(b'%PDF-1.4 test'))
        })

        assert response.status_code == 400
        assert 'No chapters found in PDF' in response.json()['message']


class TestPlanEndpoint:
    """Test /plan endpoint"""

    def test_plan_empty_content(self, client):
        """Test empty request body"""
        response = client.post(f'{BASE}/generate-from-preflow')
        assert response.status_code == 422

    @pytest.mark.skip(reason='Plan endpoint tests are temporarily disabled')
    def test_plan_empty_body(self, client):
        """Test empty request body"""
        response = client.post(f'{BASE}/generate-from-preflow', json={})
        assert response.status_code == 400

    @pytest.mark.skip(reason='Plan endpoint tests are temporarily disabled')
    def test_plan_missing_fields(self, client):
        """Test missing required fields"""
        response = client.post(f'{BASE}/generate-from-preflow', json={"preflow": {}})
        assert response.status_code == 400

    @pytest.mark.skip(reason='Plan endpoint tests are temporarily disabled')
    def test_plan_success(self, client, mock_storage):
        """Test successful planning"""
        with patch('orchestrate.server.frontend_support_server.PsopGenerator') as MockGen, \
                patch('orchestrate.server.frontend_support_server.PreFlow') as MockPreFlow, \
                patch('orchestrate.server.frontend_support_server.AgentCard') as MockCard:
            mock_gen = MockGen.return_value
            mock_workflow = MagicMock()
            mock_workflow.model_dump_json.return_value = '{"id": "123"}'
            mock_gen.generate_from_sop_text.return_value = mock_workflow
            mock_storage.save_psop.return_value = "123"

            MockPreFlow.model_validate.return_value = MagicMock()
            MockCard.model_validate.return_value = MagicMock()

            response = client.post(f'{BASE}/generate-from-preflow', json={
                "preflow": {"name": "test", "description": "desc", "steps_md": "# test"},
                "agent_cards": [{"name": "agent1"}]
            })

            assert response.status_code == 200
            data = response.json()
            assert data['status'] == 'success'


class TestPsopsEndpoints:
    """Test /psops related endpoints"""

    @pytest.mark.skip(reason='PSOP CRUD endpoint tests are temporarily disabled')
    def test_get_psops_list(self, client, mock_retrieval):
        """Test getting PSOP list"""
        mock_wf = MagicMock()
        mock_wf.to_dict.return_value = {"id": "123", "name": "test"}
        mock_retrieval.list_recent_workflows.return_value = [mock_wf]

        response = client.get('/psops?limit=5&workflow_type=psop')
        assert response.status_code == 200
        data = response.json()
        assert data['count'] == 1

    @pytest.mark.skip(reason='PSOP CRUD endpoint tests are temporarily disabled')
    def test_get_psop_by_id_found(self, client, mock_retrieval):
        """Test getting existing PSOP by ID"""
        mock_psop = MagicMock()
        mock_psop.model_dump.return_value = {"id": "123", "name": "test"}
        mock_retrieval.get_psop_by_id.return_value = mock_psop

        response = client.get('/psops/123')
        assert response.status_code == 200
        data = response.json()
        assert data['status'] == 'success'

    def test_get_psop_by_id_not_found(self, client, mock_retrieval):
        """Test getting nonexistent PSOP by ID"""
        mock_retrieval.get_psop_by_id.return_value = None

        response = client.get('/psops/nonexistent')
        assert response.status_code == 404

    @pytest.mark.skip(reason='PSOP CRUD endpoint tests are temporarily disabled')
    def test_save_psop_success(self, client, mock_storage):
        """Test saving PSOP"""
        with patch('orchestrate.server.frontend_support_server.PSOP') as MockPSOP:
            mock_psop = MagicMock()
            mock_psop.model_dump.return_value = {"id": "123"}
            MockPSOP.model_validate.return_value = mock_psop
            mock_storage.save_psop.return_value = "123"

            response = client.post('/psops', json={"id": "123", "name": "test"})

            assert response.status_code == 201

    @pytest.mark.skip(reason='PSOP CRUD endpoint tests are temporarily disabled')
    def test_delete_psop_success(self, client, mock_retrieval, mock_storage):
        """Test deleting PSOP"""
        mock_psop = MagicMock()
        mock_retrieval.get_psop_by_id.return_value = mock_psop
        mock_storage.delete_psop.return_value = True

        response = client.delete('/psops/123')
        assert response.status_code == 200
        data = response.json()
        assert data['status'] == 'success'

    def test_delete_psop_not_found(self, client, mock_retrieval):
        """Test deleting nonexistent PSOP"""
        mock_retrieval.get_psop_by_id.return_value = None

        response = client.delete('/psops/nonexistent')
        assert response.status_code == 404


class TestWorkflowBpmnEndpoint:
    """GET /workflows/{id}/bpmn -- PSOP retrieved via the normal query path,
    converted to BPMN 2.0 XML for the frontend export button."""

    BASE_URL = f'{BASE}/workflows'

    @staticmethod
    def _real_psop():
        from orchestrate.core.model.psop import PSOP, Step, Task, JumpCondition
        return PSOP(
            id="wf-bpmn-internal",
            name="内部导出流程",
            steps=[
                Step(name="step1", subtasks=[Task(description="t1", agent="a1", skill="s1")],
                     next=[JumpCondition(step="step2", condition="")]),
                Step(name="step2", subtasks=[Task(description="t2", agent="a2", skill="s2")]),
            ],
        )

    def test_get_workflow_bpmn_success(self, client, mock_retrieval):
        mock_retrieval.get_psop_by_id.return_value = self._real_psop()

        response = client.get(f'{self.BASE_URL}/wf-bpmn-internal/bpmn')
        assert response.status_code == 200
        assert response.headers['content-type'].startswith('application/xml')
        disposition = response.headers.get('content-disposition', '')
        assert '.bpmn' in disposition
        # Chinese workflow names cannot travel in a latin-1 header: they ride
        # the RFC 5987 filename* parameter, with an ASCII fallback alongside.
        assert "filename*=UTF-8''" in disposition
        assert response.text.startswith('<?xml version="1.0"')
        assert '<bpmn:process' in response.text
        assert '<bpmn:task' in response.text

    def test_get_workflow_bpmn_not_found(self, client, mock_retrieval):
        mock_retrieval.get_psop_by_id.return_value = None

        response = client.get(f'{self.BASE_URL}/nonexistent/bpmn')
        assert response.status_code == 404

    def test_get_workflow_bpmn_conversion_error(self, client, mock_retrieval):
        """A PSOP without steps cannot be converted -> 500."""
        mock_retrieval.get_psop_by_id.return_value = self._real_psop().model_copy(update={"steps": []})

        response = client.get(f'{self.BASE_URL}/wf-empty/bpmn')
        assert response.status_code == 500

    def test_get_workflow_bpmn_retrieval_error(self, client, mock_retrieval):
        mock_retrieval.get_psop_by_id.side_effect = RuntimeError('db down')

        response = client.get(f'{self.BASE_URL}/err-id/bpmn')
        assert response.status_code == 500


class TestAgentCardsEndpoint:
    """Test /agent-cards endpoint"""

    @pytest.fixture(autouse=True)
    def mock_agent_cards_semaphore(self):
        """Mock agent_cards_semaphore to prevent blocking in tests"""
        mock_sem = MagicMock()
        with patch('orchestrate.server.frontend_support_server.agent_cards_semaphore', mock_sem):
            yield mock_sem

    def test_get_agent_cards_success(self, client, mock_agent_lib):
        """Test successfully getting AgentCard list"""
        mock_card = MagicMock()
        mock_agent_lib.return_value = [mock_card]

        with patch('orchestrate.server.frontend_support_server.MessageToDict') as mock_msg:
            mock_msg.return_value = {"name": "agent1", "url": "http://test"}

            response = client.get('/rest/v1/orchestrate/agent-cards')
            assert response.status_code == 200
            data = response.json()
            assert data['data'][0]['name'] == 'agent1'

    def test_get_agent_cards_config_not_found(self, client, mock_agent_lib):
        """Test config file not found"""
        mock_agent_lib.side_effect = FileNotFoundError("config not found")

        response = client.get('/rest/v1/orchestrate/agent-cards')
        assert response.status_code == 404

    def test_get_agent_cards_value_error(self, client, mock_agent_lib):
        """Test data format error"""
        mock_agent_lib.side_effect = ValueError("invalid format")

        response = client.get('/rest/v1/orchestrate/agent-cards')
        assert response.status_code == 400


AGENT_CARD_PAYLOAD = {
    "name": "AgentA",
    "version": "1.0.0",
    "description": "demo agent",
    "provider": {"organization": "OrgA", "url": "http://localhost:8080"},
    "skills": [{"id": "s1", "name": "skill1", "description": "d"}],
}


def _http_status_error(status_code, message="Agent not found"):
    req = httpx.Request('PUT', 'http://registry/agent-cards')
    resp = httpx.Response(status_code, request=req,
                          json={"errors": {"error": [{"errorMessage": message}]}})
    return httpx.HTTPStatusError(message, request=req, response=resp)


class TestAgentCardWriteEndpoints:
    """Test admin PUT/DELETE /agent-cards/{organization}/{name} proxy endpoints"""

    @pytest.fixture(autouse=True)
    def mock_write_semaphore(self):
        mock_sem = MagicMock()
        with patch('orchestrate.server.frontend_support_server.agent_card_write_semaphore', mock_sem):
            yield mock_sem

    @pytest.fixture
    def mock_registry_client(self):
        with patch('orchestrate.server.frontend_support_server.AgentRegistryClientFactory') as mock_factory:
            client_mock = MagicMock()
            client_mock.update_full = AsyncMock(return_value={"results": []})
            client_mock.deregister = AsyncMock(return_value={"deleted": True})
            client_mock.close = AsyncMock(return_value=None)
            mock_factory.return_value.create_from_env.return_value = client_mock
            yield client_mock

    def test_update_agent_card_success(self, client, mock_registry_client):
        """Test successful card update via the registry proxy"""
        response = client.put(f'{BASE}/agent-cards/OrgA/AgentA', json=AGENT_CARD_PAYLOAD)
        assert response.status_code == 200
        data = response.json()
        assert data['code'] == 200
        assert data['data']['updated'] is True
        mock_registry_client.update_full.assert_awaited_once()
        # agent-level signatures must never be forwarded: the edited content
        # invalidates them, and the registry re-signs when signing is enabled
        forwarded = mock_registry_client.update_full.await_args.args[2]
        assert len(forwarded.signatures) == 0

    def test_update_agent_card_name_mismatch(self, client, mock_registry_client):
        """Body identity must match the URL path, or the registry would re-key"""
        response = client.put(f'{BASE}/agent-cards/OrgA/AgentA', json={
            **AGENT_CARD_PAYLOAD, "name": "Other",
        })
        assert response.status_code == 400
        mock_registry_client.update_full.assert_not_awaited()

    def test_update_agent_card_org_mismatch(self, client, mock_registry_client):
        response = client.put(f'{BASE}/agent-cards/OrgA/AgentA', json={
            **AGENT_CARD_PAYLOAD,
            "provider": {"organization": "Other", "url": "http://localhost:8080"},
        })
        assert response.status_code == 400

    def test_update_agent_card_invalid_payload(self, client, mock_registry_client):
        response = client.put(f'{BASE}/agent-cards/OrgA/AgentA', json=["not", "a", "dict"])
        assert response.status_code == 400

    def test_update_agent_card_registry_not_found(self, client, mock_registry_client):
        mock_registry_client.update_full.side_effect = _http_status_error(404)
        response = client.put(f'{BASE}/agent-cards/OrgA/AgentA', json=AGENT_CARD_PAYLOAD)
        assert response.status_code == 404
        assert 'Agent not found' in response.json()['message']

    def test_update_agent_card_registry_validation_error(self, client, mock_registry_client):
        mock_registry_client.update_full.side_effect = _http_status_error(422, "invalid url")
        response = client.put(f'{BASE}/agent-cards/OrgA/AgentA', json=AGENT_CARD_PAYLOAD)
        assert response.status_code == 400
        assert 'invalid url' in response.json()['message']

    def test_delete_agent_card_success(self, client, mock_registry_client):
        response = client.delete(f'{BASE}/agent-cards/OrgA/AgentA')
        assert response.status_code == 200
        data = response.json()
        assert data['code'] == 200
        assert data['data']['deleted'] is True
        mock_registry_client.deregister.assert_awaited_once_with("AgentA", "OrgA")

    def test_delete_agent_card_registry_not_found(self, client, mock_registry_client):
        mock_registry_client.deregister.side_effect = _http_status_error(404)
        response = client.delete(f'{BASE}/agent-cards/OrgA/AgentA')
        assert response.status_code == 404


class TestIntentEndpoints:
    """Test intent-related endpoints"""

    @pytest.fixture(autouse=True)
    def mock_agent_cards_semaphore(self):
        """Mock agent_cards_semaphore to prevent blocking in tests"""
        mock_sem = MagicMock()
        with patch('orchestrate.server.frontend_support_server.agent_cards_semaphore', mock_sem):
            yield mock_sem

    def test_generate_from_intent_success(self, client, mock_agent_lib, monkeypatch):
        """Test generating PSOP from intent successfully"""
        mock_agent_lib.return_value = [AgentCard(name="agent1")]
        saved = _RecordingHandler()
        monkeypatch.setattr(SharedHandlers, "_save_handle", saved)

        with patch('orchestrate.server.frontend_support_server.PsopGenerator') as MockGen:
            mock_gen = MockGen.return_value
            mock_psop = PSOP(id="123", name="generated", steps=[{"name": "Analyze", "subtasks": []}])
            mock_gen.generate_from_intent.return_value = mock_psop

            response = client.post(f'{BASE}/generate-psop', json={
                "source": "intent", "input": "Create a workflow for me"
            })

            assert response.status_code == 200
            data = response.json()
            assert data['status'] == 'success'
            assert saved.saved == ["123"]

    def test_generate_from_intent_missing_intent(self, client):
        """Test missing user_intent field"""
        response = client.post(f'{BASE}/generate-from-intent', json={})
        assert response.status_code == 422

    def test_retrieve_by_intent_success(self, client, mock_retrieval):
        """Test successful retrieval by intent"""
        mock_psop = MagicMock()
        mock_psop.model_dump.return_value = {"id": "123", "name": "matched"}
        mock_psop.id = "123"
        mock_psop.name = "matched"
        mock_retrieval.retrieve_psop_by_intent.return_value = mock_psop

        response = client.post(f'{BASE}/retrieve-by-intent', json={
            "user_intent": "Find workflow"
        })

        assert response.status_code == 200
        data = response.json()
        assert data['status'] == 'success'

    def test_retrieve_by_intent_no_match(self, client, mock_retrieval):
        """Test retrieval by intent with no match"""
        mock_retrieval.retrieve_psop_by_intent.return_value = None

        response = client.post(f'{BASE}/retrieve-by-intent', json={
            "user_intent": "Not found"
        })

        assert response.status_code == 200
        data = response.json()
        assert data['data'] is None or data['data'] == {}


class TestStartProcessStreamEndpoint:
    """Test /execute endpoint"""

    def test_stream_missing_psop_id(self, client):
        """Test missing psop_id parameter"""
        response = client.get(f'{BASE}/execute')
        assert response.status_code == 422

    def test_stream_psop_not_found(self, client, mock_retrieval):
        """Test PSOP not found"""
        mock_retrieval.get_psop_by_id.return_value = None

        response = client.get(f'{BASE}/execute?psop_id=nonexistent')
        assert response.status_code == 404

    def test_stream_no_agent_cards(self, client, mock_retrieval, mock_agent_lib):
        """Test no available AgentCards"""
        mock_psop = MagicMock()
        mock_psop.id = "123"
        mock_psop.name = "test_workflow"
        mock_psop.steps = []
        mock_retrieval.get_psop_by_id.return_value = mock_psop
        mock_agent_lib.return_value = []

        response = client.get(f'{BASE}/execute?psop_id=123')
        assert response.status_code == 200




# ===========================================================================
# Catalog gate on /generate-from-intent (sub-requirement 2)
# ===========================================================================

_GATE_SOURCE = dict(package="synthetic", pdf="synthetic.pdf", pdf_pages=[1])


def _gate_catalog(tmp_path, status="approved"):
    catalog = RoleCatalog.model_validate(dict(
        catalog_version="pilot-v1",
        roles=[dict(
            role_id="optimizer", role_version="1", name="Optimizer",
            description="Synthetic test role", source=_GATE_SOURCE, review_status=status,
            skills=[dict(skill_id="explore", name="explore", description="explore",
                         source=_GATE_SOURCE, review_status=status)],
        )],
    ))
    path = tmp_path / "catalog.json"
    path.write_text(catalog.model_dump_json(), encoding="utf-8")
    return str(path)


def _gate_role_psop():
    return PSOP.model_validate(dict(
        id="wf-explore", name="Role demo", catalog_version="pilot-v1",
        steps=[dict(name="optimize", subtasks=[dict(
            task_id="t1", description="Explore intent", binding="role",
            agent="optimizer", skill="explore", role_version="1",
        )])],
    ))


class _RecordingHandler:
    def __init__(self):
        self.saved = []

    def handle(self, psop):
        self.saved.append(psop.id)
        return psop.id


class _ExplodingHandler:
    def handle(self, psop):
        raise RuntimeError("storage down")


class TestGenerateFromIntentCatalogGate:
    def _post(self, client, monkeypatch, generated_psop, save_handler):
        monkeypatch.setattr(SharedHandlers, "_save_handle", save_handler)
        with patch("orchestrate.server.frontend_support_server.get_agent_cards",
                   new_callable=AsyncMock) as mock_cards, \
             patch("orchestrate.server.frontend_support_server.PsopGenerator") as mock_gen_class:
            mock_cards.return_value = [AgentCard()]
            mock_gen = MagicMock()
            mock_gen.generate_from_intent.return_value = generated_psop
            mock_gen_class.return_value = mock_gen
            return client.post(
                f"{BASE}/generate-from-intent", json={"user_intent": "optimize energy"})

    def test_unauthorized_role_psop_is_422_not_success(self, client, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "orchestrate.core.catalog_gate.configured_catalog_path",
            lambda: _gate_catalog(tmp_path, status="draft"))
        recording = _RecordingHandler()
        resp = self._post(client, monkeypatch, _gate_role_psop(),
                          CatalogGate(recording))
        assert resp.status_code == 422
        assert "INVALID_ROLE_SKILL" in resp.text
        assert recording.saved == []

    def test_missing_catalog_rejects_role_psop(self, client, monkeypatch):
        monkeypatch.setattr(
            "orchestrate.core.catalog_gate.configured_catalog_path", lambda: None)
        recording = _RecordingHandler()
        resp = self._post(client, monkeypatch, _gate_role_psop(),
                          CatalogGate(recording))
        assert resp.status_code == 422
        assert "CATALOG_VERSION_UNAVAILABLE" in resp.text
        assert recording.saved == []

    def test_approved_role_psop_saves_and_returns_result(self, client, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "orchestrate.core.catalog_gate.configured_catalog_path",
            lambda: _gate_catalog(tmp_path))
        recording = _RecordingHandler()
        resp = self._post(client, monkeypatch, _gate_role_psop(),
                          CatalogGate(recording))
        assert resp.status_code == 200
        assert resp.json()["data"]["id"] == "wf-explore"
        assert recording.saved == ["wf-explore"]

    def test_generic_auto_save_failure_is_reported(self, client, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "orchestrate.core.catalog_gate.configured_catalog_path",
            lambda: _gate_catalog(tmp_path))
        resp = self._post(client, monkeypatch, _gate_role_psop(), _ExplodingHandler())
        assert resp.status_code == 500
        assert "storage down" in resp.json()["message"]


# ===========================================================================
# GET /execute: dispatch-time role resolution threading (sub-requirement 4)
# ===========================================================================

_ROLE_SEED_CATALOG = Path("samples/role_pilot/role_catalog.json")
_ROLE_OPTIMIZER = "ran-energy-optimizer"


def _role_approve_all(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "review_status":
                value[key] = "approved"
            else:
                _role_approve_all(item)
    elif isinstance(value, list):
        for item in value:
            _role_approve_all(item)


def _role_approved_catalog_file(tmp_path):
    data = json.loads(_ROLE_SEED_CATALOG.read_text(encoding="utf-8"))
    _role_approve_all(data)
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return str(path)


def _role_registry_file(tmp_path):
    scope = ServiceScope(tenant="t", site="s", business_object="b")
    registry = InstanceRegistry(config_version="cfg-v1", instances=[
        InstanceBinding(
            instance_id="inst-a", agent_name="Technical RAN A", endpoint="http://127.0.0.1:1",
            enabled=True, technical_status="passed", scopes=[scope],
            skills=[SkillMapping(role_id=_ROLE_OPTIMIZER, role_version="1.0.0",
                                 skill_id="explore-energy-intent",
                                 instance_skill_id="explore-a", execution_skill="Explore A")],
        ),
        InstanceBinding(
            instance_id="inst-b", agent_name="Technical RAN B", endpoint="http://127.0.0.1:2",
            enabled=True, technical_status="passed", scopes=[scope],
            skills=[SkillMapping(role_id=_ROLE_OPTIMIZER, role_version="1.0.0",
                                 skill_id="fulfill-energy-intent",
                                 instance_skill_id="explore-b", execution_skill="Explore B")],
        ),
    ])
    path = tmp_path / "registry.json"
    path.write_text(registry.model_dump_json(), encoding="utf-8")
    return str(path)


def _pilot_role_psop():
    return PSOP.model_validate(dict(
        id="wf-role-pilot", name="Role pilot", catalog_version="pilot-wireless-v1",
        steps=[dict(name="explore", subtasks=[dict(
            task_id="t1", description="Explore energy intent", binding="role",
            agent=_ROLE_OPTIMIZER, skill="explore-energy-intent", role_version="1.0.0",
        )])],
    ))


def _pilot_cards():
    from samples.role_pilot.technical_server import pilot_card
    return [pilot_card("a", 1), pilot_card("b", 2)]


def _sse_events(response):
    return [json.loads(line.removeprefix("data: "))
            for line in response.text.splitlines()
            if line.startswith("data: ")]


class _RecordingRecordHandler:
    def __init__(self):
        self.records = []

    def handle(self, record):
        self.records.append(record)
        return record.execution_id


class _CapturingHostClient:
    """Stands in for the A2A-T transport so dispatch stays offline."""

    def __init__(self):
        self.contents = []

    async def stream_message(self, agent_name, content):
        self.contents.append(content)
        yield {"task_state": "COMPLETED", "metadata": {}}

    async def close(self):
        pass


class TestExecuteRoleResolution:
    """GET /execute threads scope/authorized/caller into role resolution,
    the SSE body carries the resolution evidence, and the saved execution
    record captures it. Fail-closed when the registry is unconfigured."""

    @pytest.fixture(autouse=True)
    def stub_transport(self, monkeypatch):
        from orchestrate.runtime.exec_engine import OrchestrationEngine
        client = _CapturingHostClient()
        monkeypatch.setattr(OrchestrationEngine, "_get_engine_client", lambda self, target=None: client)
        self.host_client = client

    @pytest.fixture(autouse=True)
    def capture_records(self, monkeypatch):
        handler = _RecordingRecordHandler()
        monkeypatch.setattr("orchestrate.handlers.dispatch.get_storage_handler",
                            lambda interface_type: handler)
        self.records = handler.records

    @pytest.fixture(autouse=True)
    def role_retrieval(self, mock_retrieval):
        mock_retrieval.get_psop_by_id.return_value = _pilot_role_psop()

    def _dispatch(self, client, monkeypatch, tmp_path, *, registry=True, params=None):
        monkeypatch.setattr("orchestrate.runtime.instance_projection.configured_authorized_instances", lambda: ["inst-a", "inst-b"])
        monkeypatch.setattr(
            "orchestrate.core.catalog_gate.configured_catalog_path",
            lambda: _role_approved_catalog_file(tmp_path))
        monkeypatch.setattr(
            "orchestrate.runtime.instance_projection.configured_registry_path",
            lambda: _role_registry_file(tmp_path) if registry else None)
        with patch("orchestrate.server.frontend_support_server.get_raw_agent_cards",
                   new_callable=AsyncMock) as mock_cards:
            mock_cards.return_value = _pilot_cards()
            query = {"psop_id": "wf-role-pilot"}
            query.update(params or {})
            return client.get(f"{BASE}/execute", params=query)

    def test_scope_params_resolve_and_capture_evidence(self, client, monkeypatch, tmp_path):
        response = self._dispatch(client, monkeypatch, tmp_path, params={
            "scope": "t/s/b",
            "authorized_instances": "inst-a,inst-b",
            "caller_id": "endpoint-test",
        })
        assert response.status_code == 200

        events = _sse_events(response)
        resolutions = [e for e in events if e["type"] == "resolution"]
        assert len(resolutions) == 1
        resolution = resolutions[0]["data"]
        assert resolution["catalog_version"] == "pilot-wireless-v1"
        assert resolution["execution_scope"] == "t/s/b"

        psop_updates = [e for e in events if e["type"] == "psop_update"]
        assert psop_updates
        final_psop = psop_updates[-1]["data"]["psop"]
        assert all(task["binding"] == "instance"
                   for step in final_psop["steps"] for task in step["subtasks"])

        assert len(self.records) == 1
        record = self.records[0]
        assert record.catalog_version == "pilot-wireless-v1"
        assert record.execution_scope == "t/s/b"
        assert record.bindings
        assert record.card_fingerprints
        assert record.execution_id == resolution["execution_id"]

        assert self.host_client.contents == []
        assert events[-1]["data"]["code"] == "ROLE_EXECUTION_NOT_ENABLED"
        assert record.status == ExecutionStatus.FAILED
        assert record.resolution_snapshot["context"]["caller_id"] == "fixture-admin"
        assert record.resolution_snapshot["bindings"][0]["selection_reason"]
        assert record.template_fingerprint == resolution["template_fingerprint"]

    def test_without_registry_fails_closed(self, client, monkeypatch, tmp_path):
        response = self._dispatch(client, monkeypatch, tmp_path, registry=False, params={
            "scope": "t/s/b",
            "authorized_instances": "inst-a,inst-b",
        })
        assert response.status_code == 200

        events = _sse_events(response)
        errors = [e for e in events if e["type"] == "error"]
        assert len(errors) == 1
        assert errors[0]["data"]["code"] == "RESOLUTION_INPUT_INVALID"
        assert all(e["type"] != "resolution" for e in events)

        assert len(self.records) == 1
        record = self.records[0]
        assert record.status == ExecutionStatus.FAILED
        assert not record.bindings
        assert not record.catalog_version
        # Fail-closed: nothing reached transport.
        assert self.host_client.contents == []


# ===========================================================================
# Coverage round 2: auth edge cases, middleware guards, error mapping and
# legacy aliases. Only external boundaries are mocked (session/user stores,
# registry client, PDF parser, filesystem); everything else runs through the
# real middleware stack of `app`.
# ===========================================================================

import asyncio
import os
import anyio
from types import SimpleNamespace
from fastapi import HTTPException
from starlette.requests import Request as StarletteRequest
from starlette.responses import Response as StarletteResponse

import orchestrate.server.frontend_support_server as fss
from orchestrate.server import auth
from orchestrate.core.persistence import WorkflowStorageError
from orchestrate.core.psop_generator import WorkflowGeneratorError
from orchestrate.core.role_generation import RoleGenerationError
from orchestrate.persistence.errors import StorageUnavailableError


class _BusyParallelismBudget:
    """An anyio parallelism budget with every slot taken.

    The endpoints translate an exhausted parallelism budget into a 503
    "Server is busy" response. anyio semaphores cannot be pre-filled from a
    foreign event loop, so the budget is patched at the module seam the
    endpoint itself owns (the same seam the existing semaphore mocks use).
    """

    def acquire_nowait(self):
        raise anyio.WouldBlock


class _ExplodingStorageHandler:
    """Save/delete handler that fails like an unreachable storage backend."""

    def handle(self, psop):
        raise StorageUnavailableError("storage down")


def _bare_request(method="POST", path="/"):
    """Minimal starlette Request for direct endpoint-function invocation.

    Used only where auth_middleware's 503-on-auth-disabled answer makes the
    endpoint branch unreachable through the ASGI stack.
    """
    return StarletteRequest({
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "scheme": "http",
        "query_string": b"",
        "headers": [(b"host", b"testserver")],
        "client": ("testclient", 123),
    })


class TestAuthDisabledResponses:
    """Auth-off contracts of the public auth endpoints.

    auth_middleware answers 503 for every internal path when authentication
    is disabled, so the auth-disabled branches inside login/auth_check (and
    the token-less guard of change_password) can never execute behind the
    ASGI stack. The endpoint contracts are asserted on the handler functions
    directly; the session/config seams are patched like `account_session`
    does, no product code is touched.
    """

    def _disable_auth(self, monkeypatch):
        monkeypatch.setattr(auth, "get_conf", lambda: {"enable_https": "false"})
        monkeypatch.setattr(auth, "current_context", lambda: SimpleNamespace(has_users=False))
        monkeypatch.setattr(fss, "current_context", lambda: SimpleNamespace(has_users=False))

    def test_login_reports_auth_disabled(self, monkeypatch):
        self._disable_auth(monkeypatch)
        result = asyncio.run(fss.login(
            fss.LoginRequest(username="admin", password="whatever"),
            StarletteResponse(),
            _bare_request(path="/rest/v1/orchestrate/auth/login"),
            None,
        ))
        assert result["message"] == "Authentication disabled"
        assert result["data"] == {"auth_required": False}

    def test_auth_check_reports_auth_disabled(self, monkeypatch):
        self._disable_auth(monkeypatch)
        result = asyncio.run(fss.auth_check(
            _bare_request("GET", "/rest/v1/orchestrate/auth/check")))
        assert result["status"] == "success"
        assert result["data"]["auth_required"] is False
        assert result["data"]["registration_enabled"] is False
        assert result["data"]["single_account"] is True

    def test_change_password_requires_login_token(self):
        request = _bare_request("POST", "/rest/v1/orchestrate/auth/change-password")
        with pytest.raises(HTTPException) as excinfo:
            asyncio.run(fss.change_password(
                fss.ChangePasswordRequest(old_password="whatever", new_password="Abcd1234!"),
                request))
        assert excinfo.value.status_code == 401


class TestGlobalErrorHandling:
    """App-level guards: storage envelope, logging middleware, URL/body caps."""

    def test_startup_handler_suppresses_connection_reset(self, monkeypatch):
        """The startup-installed loop handler swallows ConnectionResetError
        (WinError 10054 noise on Windows) and forwards everything else to the
        default handler."""
        async def scenario():
            loop = asyncio.get_running_loop()
            handler = next(h for h in app.router.on_startup
                           if getattr(h, "__name__", "") == "_setup_exception_handler")
            await handler()
            forwarded = []
            monkeypatch.setattr(loop, "default_exception_handler",
                                lambda context: forwarded.append(context))
            loop.call_exception_handler({
                "exception": ConnectionResetError(10054, "peer reset"),
                "message": "test reset",
            })
            assert forwarded == []
            loop.call_exception_handler({
                "exception": ValueError("other failure"),
                "message": "test other",
            })
            assert len(forwarded) == 1
            assert isinstance(forwarded[0]["exception"], ValueError)
        asyncio.run(scenario())

    def test_storage_error_from_session_store_uses_public_storage_envelope(self, client, monkeypatch):
        """A StorageError escaping an endpoint is answered with the mapped
        public storage envelope, never driver details."""
        class _BrokenSessionStore:
            def revoke(self, token):
                raise StorageUnavailableError("session backend down")

        monkeypatch.setattr(fss, "get_session_store", lambda: _BrokenSessionStore())
        response = client.post(f"{BASE}/auth/logout")
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_logging_middleware_logs_and_reraises_unhandled_errors(self, monkeypatch):
        """Errors from downstream are logged with request context and then
        re-raised (the re-raise keeps upper layers in charge of the response)."""
        seen = []

        class _SpyLogger:
            def info(self, *args, **kwargs):
                seen.append(("info", args))

            def error(self, *args, **kwargs):
                seen.append(("error", args))

        monkeypatch.setattr(fss, "logger", _SpyLogger())
        request = _bare_request("POST", "/rest/v1/orchestrate/broken")

        async def exploding(request):
            raise RuntimeError("kaboom")

        with pytest.raises(RuntimeError, match="kaboom"):
            asyncio.run(fss.logging_middleware(request, exploding))

        error_lines = [str(args) for kind, args in seen if kind == "error"]
        assert error_lines
        assert "kaboom" in error_lines[0]
        assert "/rest/v1/orchestrate/broken" in error_lines[0]

    def test_uri_too_long_is_rejected_before_routing(self, client):
        response = client.get(f"{BASE}/auth/check", params={"padding": "a" * 1100})
        assert response.status_code == 414
        assert response.text == "URI Too Long"

    def test_oversized_request_body_is_rejected(self, client):
        response = client.post(
            f"{BASE}/auth/login",
            content=b"a" * (1024 * 1024 + 1),
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 413
        assert "Request body is too large" in response.text

    def test_unreadable_body_stream_answers_bad_request(self, client, monkeypatch):
        """A request body that cannot be read is answered 400, not crashed."""

        async def broken_stream(self):
            raise RuntimeError("stream broken")
            yield b""

        monkeypatch.setattr(StarletteRequest, "stream", broken_stream)
        response = client.post(f"{BASE}/auth/login", json={"username": "admin", "password": "x"})
        assert response.status_code == 400
        assert response.text == "Bad Request"


class TestRegistrationAndUserAdmin:
    """Self-registration opt-in and admin user administration."""

    def _enable_registration(self, monkeypatch):
        monkeypatch.setattr(fss, "get_conf", lambda: {"auth.register.enabled": "true"})
        monkeypatch.setattr(fss, "current_context", lambda: SimpleNamespace(has_users=True))

    def test_register_rejects_invalid_username(self, client, monkeypatch):
        self._enable_registration(monkeypatch)
        response = client.post(f"{BASE}/auth/register", json={
            "username": "1bad name", "password": "Abcd1234!"})
        assert response.status_code == 400
        assert "Username must start with a letter" in response.json()["message"]

    def test_register_rejects_existing_username(self, client, monkeypatch):
        self._enable_registration(monkeypatch)
        monkeypatch.setattr("database.utils.user_store.user_exists", lambda username: True)
        response = client.post(f"{BASE}/auth/register", json={
            "username": "newuser", "password": "Abcd1234!"})
        assert response.status_code == 409
        assert "Username already exists" in response.json()["message"]

    def test_register_reports_store_failure(self, client, monkeypatch):
        self._enable_registration(monkeypatch)
        monkeypatch.setattr("database.utils.user_store.user_exists", lambda username: False)
        monkeypatch.setattr("database.utils.user_store.create_user",
                            lambda username, password, **kwargs: False)
        response = client.post(f"{BASE}/auth/register", json={
            "username": "newuser", "password": "Abcd1234!"})
        assert response.status_code == 500
        assert "Failed to register user" in response.json()["message"]

    def test_list_users_returns_account_list(self, client, monkeypatch):
        monkeypatch.setattr("database.utils.user_store.list_users",
                            lambda: [{"username": "admin", "role": "admin"}])
        response = client.get(f"{BASE}/auth/users")
        assert response.status_code == 200
        data = response.json()["data"]
        assert data[0]["username"] == "admin"
        assert data[0]["role"] == "admin"

    def test_auth_check_reports_guest_mode(self, client, monkeypatch):
        monkeypatch.setattr(fss, "get_conf", lambda: {"auth.guest.allowed": "true"})
        response = client.get(f"{BASE}/auth/check")
        assert response.status_code == 200
        assert response.json()["data"]["guest_allowed"] is True

    def test_auth_check_guest_mode_defaults_off(self, client):
        response = client.get(f"{BASE}/auth/check")
        assert response.status_code == 200
        assert response.json()["data"]["guest_allowed"] is False

    def test_delete_user_rejects_admin_username(self, client):
        response = client.delete(f"{BASE}/auth/users/admin")
        assert response.status_code == 403
        assert "Cannot delete admin user" in response.json()["message"]

    def test_delete_unknown_user_returns_404(self, client, monkeypatch):
        monkeypatch.setattr("database.utils.user_store.delete_user", lambda username: False)
        response = client.delete(f"{BASE}/auth/users/ghost")
        assert response.status_code == 404
        assert "User not found" in response.json()["message"]

    def test_create_user_passes_role_and_force_change_flag(self, client, monkeypatch):
        monkeypatch.setattr("database.utils.user_store.user_exists", lambda username: False)
        captured = {}

        def fake_create(username, password, role="user", must_change_password=False):
            captured.update(username=username, password=password, role=role,
                            must_change_password=must_change_password)
            return True

        monkeypatch.setattr("database.utils.user_store.create_user", fake_create)
        response = client.post(f"{BASE}/auth/users", json={
            "username": "alice", "password": "Abcd1234!", "role": "admin",
            "must_change_password": True,
        })
        assert response.status_code == 201
        assert response.json()["data"] == {"username": "alice", "role": "admin"}
        assert captured == {"username": "alice", "password": "Abcd1234!", "role": "admin",
                            "must_change_password": True}

    def test_create_user_rejects_duplicate_and_invalid_input(self, client, monkeypatch):
        monkeypatch.setattr("database.utils.user_store.user_exists", lambda username: True)
        duplicate = client.post(f"{BASE}/auth/users", json={
            "username": "alice", "password": "Abcd1234!"})
        assert duplicate.status_code == 409
        assert "Username already exists" in duplicate.json()["message"]
        invalid_name = client.post(f"{BASE}/auth/users", json={
            "username": "1bad name", "password": "Abcd1234!"})
        assert invalid_name.status_code == 400
        weak_password = client.post(f"{BASE}/auth/users", json={
            "username": "alice", "password": "abcdefgh"})
        assert weak_password.status_code == 400
        monkeypatch.setattr("database.utils.user_store.user_exists", lambda username: False)
        monkeypatch.setattr("database.utils.user_store.create_user",
                            lambda username, password, **kwargs: False)
        conflict = client.post(f"{BASE}/auth/users", json={
            "username": "alice", "password": "Abcd1234!"})
        assert conflict.status_code == 409

    def test_update_user_role_revokes_existing_sessions(self, client, monkeypatch):
        from orchestrate.server import auth
        monkeypatch.setattr("database.utils.user_store.user_exists", lambda username: True)
        monkeypatch.setattr("database.utils.user_store.update_role", lambda username, role: True)
        token, _ = auth.get_session_store().create("alice", "user")
        response = client.put(f"{BASE}/auth/users/alice/role", json={"role": "admin"})
        assert response.status_code == 200
        assert response.json()["data"] == {"username": "alice", "role": "admin"}
        assert auth.get_session_store().identity(token) is None

    def test_update_role_protects_admin_and_validates_input(self, client, monkeypatch):
        protected = client.put(f"{BASE}/auth/users/admin/role", json={"role": "user"})
        assert protected.status_code == 403
        monkeypatch.setattr("database.utils.user_store.user_exists", lambda username: True)
        monkeypatch.setattr("database.utils.user_store.update_role", lambda username, role: False)
        missing_after_check = client.put(f"{BASE}/auth/users/alice/role", json={"role": "admin"})
        assert missing_after_check.status_code == 404
        monkeypatch.setattr("database.utils.user_store.user_exists", lambda username: False)
        missing = client.put(f"{BASE}/auth/users/ghost/role", json={"role": "admin"})
        assert missing.status_code == 404
        invalid = client.put(f"{BASE}/auth/users/alice/role", json={"role": "root"})
        assert invalid.status_code == 422

    def test_reset_password_updates_credentials_and_revokes_sessions(self, client, monkeypatch):
        from orchestrate.server import auth
        monkeypatch.setattr("database.utils.user_store.user_exists", lambda username: True)
        captured = {}

        def fake_update(username, new_password):
            captured.update(username=username, new_password=new_password)
            return True

        monkeypatch.setattr("database.utils.user_store.update_password", fake_update)
        token, _ = auth.get_session_store().create("alice", "user")
        response = client.post(f"{BASE}/auth/users/alice/reset-password", json={
            "new_password": "NewPassw0rd!"})
        assert response.status_code == 200
        assert captured == {"username": "alice", "new_password": "NewPassw0rd!"}
        assert auth.get_session_store().identity(token) is None

    def test_reset_password_protects_admin_and_validates_input(self, client, monkeypatch):
        protected = client.post(f"{BASE}/auth/users/admin/reset-password", json={
            "new_password": "NewPassw0rd!"})
        assert protected.status_code == 403
        weak = client.post(f"{BASE}/auth/users/alice/reset-password", json={
            "new_password": "abcdefgh"})
        assert weak.status_code == 400
        monkeypatch.setattr("database.utils.user_store.user_exists", lambda username: True)
        monkeypatch.setattr("database.utils.user_store.update_password",
                            lambda username, new_password: False)
        missing_after_check = client.post(f"{BASE}/auth/users/alice/reset-password", json={
            "new_password": "NewPassw0rd!"})
        assert missing_after_check.status_code == 404
        monkeypatch.setattr("database.utils.user_store.user_exists", lambda username: False)
        missing = client.post(f"{BASE}/auth/users/ghost/reset-password", json={
            "new_password": "NewPassw0rd!"})
        assert missing.status_code == 404


class TestChangePasswordEndpoint:
    """POST /auth/change-password contract per persistence mode."""

    _OLD = "OldPass1!"
    _NEW = "NewPass123!"

    def test_user_mode_rejects_wrong_current_password(self, client, monkeypatch):
        users = SimpleNamespace(authenticate=lambda username, password: None,
                                update_password=lambda username, password: False)
        monkeypatch.setattr(fss, "current_context",
                            lambda: SimpleNamespace(has_users=True, users=users))
        response = client.post(f"{BASE}/auth/change-password", json={
            "old_password": self._OLD, "new_password": self._NEW})
        assert response.status_code == 401
        assert "Current password is incorrect" in response.json()["message"]

    def test_user_mode_reports_update_failure(self, client, monkeypatch):
        users = SimpleNamespace(
            authenticate=lambda username, password: {"username": username, "role": "user"},
            update_password=lambda username, password: False)
        monkeypatch.setattr(fss, "current_context",
                            lambda: SimpleNamespace(has_users=True, users=users))
        response = client.post(f"{BASE}/auth/change-password", json={
            "old_password": self._OLD, "new_password": self._NEW})
        assert response.status_code == 500
        assert "Failed to change password" in response.json()["message"]

    def _file_mode(self, monkeypatch):
        monkeypatch.setattr(fss, "get_conf", lambda: {
            "access_password": fss._hash_access_password(self._OLD)})
        monkeypatch.setattr(fss, "current_context", lambda: SimpleNamespace(has_users=False))

    def test_file_mode_reports_missing_conf_file(self, client, monkeypatch):
        self._file_mode(monkeypatch)
        real_exists = os.path.exists

        def fake_exists(path):
            if str(path).endswith("server.conf"):
                return False
            return real_exists(path)

        monkeypatch.setattr(os.path, "exists", fake_exists)
        response = client.post(f"{BASE}/auth/change-password", json={
            "old_password": self._OLD, "new_password": self._NEW})
        assert response.status_code == 500
        assert "server.conf not found" in response.json()["message"]

    def test_file_mode_reports_missing_access_password_key(self, client, monkeypatch):
        self._file_mode(monkeypatch)
        real_exists = os.path.exists

        def fake_exists(path):
            if str(path).endswith("server.conf"):
                return True
            return real_exists(path)

        monkeypatch.setattr(os.path, "exists", fake_exists)
        monkeypatch.setattr(fss, "_update_access_password_in_conf", lambda path, new_hash: False)
        response = client.post(f"{BASE}/auth/change-password", json={
            "old_password": self._OLD, "new_password": self._NEW})
        assert response.status_code == 500
        assert "access_password key not found" in response.json()["message"]


class TestWorkflowCrudErrorPaths:
    """Parallelism exhaustion and failure mapping for workflow CRUD."""

    def test_list_workflows_reports_busy_when_parallelism_exhausted(self, client, monkeypatch):
        monkeypatch.setattr(fss, "all_psop_semaphore", _BusyParallelismBudget())
        response = client.get(f"{BASE}/workflows")
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_list_workflows_maps_unexpected_storage_failure(self, client, mock_retrieval):
        mock_retrieval.list_recent_workflows.side_effect = RuntimeError("index corrupted")
        response = client.get(f"{BASE}/workflows")
        assert response.status_code == 500
        assert "index corrupted" in response.json()["message"]

    def test_get_workflow_reports_busy_when_parallelism_exhausted(self, client, monkeypatch):
        monkeypatch.setattr(fss, "one_psop_semaphore", _BusyParallelismBudget())
        response = client.get(f"{BASE}/workflows/wf-1")
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_get_workflow_maps_unexpected_storage_failure(self, client, mock_retrieval):
        mock_retrieval.get_psop_by_id.side_effect = RuntimeError("reader crashed")
        response = client.get(f"{BASE}/workflows/wf-1")
        assert response.status_code == 500
        assert "reader crashed" in response.json()["message"]

    def test_bpmn_export_reports_busy_when_parallelism_exhausted(self, client, monkeypatch):
        monkeypatch.setattr(fss, "one_psop_semaphore", _BusyParallelismBudget())
        response = client.get(f"{BASE}/workflows/wf-1/bpmn")
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_bpmn_export_maps_storage_failure(self, client, mock_retrieval):
        mock_retrieval.get_psop_by_id.side_effect = StorageUnavailableError("store offline")
        response = client.get(f"{BASE}/workflows/wf-1/bpmn")
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_create_workflow_reports_busy_when_parallelism_exhausted(self, client, monkeypatch):
        monkeypatch.setattr(fss, "save_psop_semaphore", _BusyParallelismBudget())
        response = client.post(f"{BASE}/workflows", json={"psop": {"id": "x"}})
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_create_workflow_maps_invalid_psop_payload_to_500(self, client):
        response = client.post(f"{BASE}/workflows", json={"psop": {"steps": "not-a-list"}})
        assert response.status_code == 500
        assert "PSOP" in response.json()["message"]

    def test_delete_workflow_reports_failed_delete(self, client, mock_retrieval):
        mock_retrieval.get_psop_by_id.return_value = MagicMock()
        with patch("orchestrate.core.shared_handlers.SharedHandlers.delete_psop") as mock_delete:
            mock_delete.return_value.handle.return_value = False
            response = client.delete(f"{BASE}/workflows/wf-1")
        assert response.status_code == 500
        assert "Failed to delete workflow" in response.json()["message"]

    def test_delete_workflow_reports_busy_when_parallelism_exhausted(self, client, monkeypatch):
        monkeypatch.setattr(fss, "delete_psop_semaphore", _BusyParallelismBudget())
        response = client.delete(f"{BASE}/workflows/wf-1")
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_delete_workflow_maps_storage_failure(self, client, mock_retrieval):
        mock_retrieval.get_psop_by_id.side_effect = StorageUnavailableError("store offline")
        response = client.delete(f"{BASE}/workflows/wf-1")
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_delete_workflow_maps_unexpected_failure(self, client, mock_retrieval):
        mock_retrieval.get_psop_by_id.side_effect = RuntimeError("delete crashed")
        response = client.delete(f"{BASE}/workflows/wf-1")
        assert response.status_code == 500
        assert "delete crashed" in response.json()["message"]


class TestParsePdfErrorPaths:
    """Size cap, storage failures and parallelism for /parse-pdf."""

    def test_oversized_pdf_upload_is_rejected(self, client, monkeypatch):
        monkeypatch.setattr(fss, "MAX_FILE_SIZE_BYTES", 100)
        response = client.post(f"{BASE}/parse-pdf", files={
            "file": ("big.pdf", BytesIO(b"%PDF-1.4 " + b"x" * 100))})
        assert response.status_code == 413
        assert "File size exceeds maximum allowed" in response.json()["message"]

    def test_storage_failure_is_mapped_to_503(self, client, mock_parser, monkeypatch):
        def _raise(*args, **kwargs):
            raise StorageUnavailableError("package store offline")

        monkeypatch.setattr(fss.solution_package_manager, "store_solution_package", _raise)
        mock_parser.parse_pdf_all_chapters.return_value = {
            "5. Interaction Flow": "# md", "1. Overview": "ov"}
        response = client.post(f"{BASE}/parse-pdf", files={
            "file": ("test.pdf", BytesIO(b"%PDF-1.4 test"))})
        assert response.status_code == 503
        assert "Solution package storage unavailable" in response.json()["message"]

    def test_reports_busy_when_parallelism_exhausted(self, client, monkeypatch):
        monkeypatch.setattr(fss, "parse_pdf_semaphore", _BusyParallelismBudget())
        response = client.post(f"{BASE}/parse-pdf", files={
            "file": ("test.pdf", BytesIO(b"%PDF-1.4 test"))})
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_parser_storage_failure_is_mapped_to_public_envelope(self, client, mock_parser):
        mock_parser.parse_pdf_all_chapters.side_effect = StorageUnavailableError("parser backend down")
        response = client.post(f"{BASE}/parse-pdf", files={
            "file": ("test.pdf", BytesIO(b"%PDF-1.4 test"))})
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"


class TestPreflowGenerationErrorPaths:
    """POST /generate-from-preflow failure mapping."""

    _PREFLOW = {"name": "p1", "description": "d", "steps_md": "# md"}

    @pytest.fixture(autouse=True)
    def configure_registry(self, mock_agent_lib):
        mock_agent_lib.return_value = [AgentCard(name="a")]

    def _generated_psop(self):
        return PSOP.model_validate({
            "id": "wf-generated", "name": "Generated",
            "steps": [{"name": "step1", "subtasks": [
                {"task_id": "t1", "description": "d", "agent": "a", "skill": "s"}]}],
        })

    def test_generation_survives_solution_package_link_failure(self, client, monkeypatch):
        """A failed solution-package backlink only logs a warning: the
        generated workflow is still saved and returned."""

        def _broken_link(*args, **kwargs):
            raise RuntimeError("link failed")

        monkeypatch.setattr(fss.solution_package_manager, "link_workflow", _broken_link)
        monkeypatch.setattr(SharedHandlers, "_save_handle", _RecordingHandler())
        with patch("orchestrate.server.frontend_support_server.PsopGenerator") as mock_gen_class:
            mock_gen_class.return_value.generate_from_sop_text.return_value = self._generated_psop()
            response = client.post(f"{BASE}/generate-from-preflow", json={
                "preflow": self._PREFLOW})
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["id"] == "wf-generated"
        assert data["source"] == "solution_package"

    def test_reports_busy_when_parallelism_exhausted(self, client, monkeypatch):
        monkeypatch.setattr(fss, "plan_semaphore", _BusyParallelismBudget())
        response = client.post(f"{BASE}/generate-from-preflow", json={
            "preflow": self._PREFLOW})
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_unmatched_agent_tasks_map_to_422(self, client):
        with patch("orchestrate.server.frontend_support_server.PsopGenerator") as mock_gen_class:
            mock_gen_class.return_value.generate_from_sop_text.side_effect = WorkflowGeneratorError(
                "no registered agent can run step step1")
            response = client.post(f"{BASE}/generate-from-preflow", json={
                "preflow": self._PREFLOW})
        assert response.status_code == 422
        assert "no registered agent can run step step1" in response.json()["message"]

    def test_save_storage_failure_maps_to_503(self, client, monkeypatch):
        monkeypatch.setattr(SharedHandlers, "_save_handle", _ExplodingStorageHandler())
        with patch("orchestrate.server.frontend_support_server.PsopGenerator") as mock_gen_class:
            mock_gen_class.return_value.generate_from_sop_text.return_value = self._generated_psop()
            response = client.post(f"{BASE}/generate-from-preflow", json={
                "preflow": self._PREFLOW})
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_unexpected_failure_maps_to_500(self, client):
        with patch("orchestrate.server.frontend_support_server.PsopGenerator") as mock_gen_class:
            mock_gen_class.return_value.generate_from_sop_text.side_effect = RuntimeError(
                "generator crashed")
            response = client.post(f"{BASE}/generate-from-preflow", json={
                "preflow": self._PREFLOW})
        assert response.status_code == 500
        assert "generator crashed" in response.json()["message"]


class TestRoleCatalogErrorPaths:
    """GET /role-catalog failure mapping."""

    def test_http_errors_from_catalog_loader_pass_through(self, client, monkeypatch):
        def _raise(*args, **kwargs):
            raise HTTPException(503, "catalog busy")

        monkeypatch.setattr(fss, "load_generation_context", _raise)
        response = client.get(f"{BASE}/role-catalog")
        assert response.status_code == 503
        assert response.json()["message"] == "catalog busy"

    def test_unexpected_failure_maps_to_500(self, client, monkeypatch):
        def _raise(*args, **kwargs):
            raise RuntimeError("catalog loader crashed")

        monkeypatch.setattr(fss, "load_generation_context", _raise)
        response = client.get(f"{BASE}/role-catalog")
        assert response.status_code == 500
        assert response.json()["message"] == "Role catalog unavailable"


class TestIntentGenerationErrorPaths:
    """POST /generate-from-intent failure mapping."""

    def test_requires_agent_cards_when_no_role_catalog(self, client, mock_agent_lib):
        mock_agent_lib.return_value = []
        response = client.post(f"{BASE}/generate-from-intent", json={
            "user_intent": "build a workflow"})
        assert response.status_code == 404
        assert "No available AgentCards found" in response.json()["message"]

    def test_save_role_rejection_maps_to_422(self, client, mock_agent_lib, monkeypatch):
        class _RejectingHandler:
            def handle(self, psop):
                raise RoleGenerationError("INVALID_ROLE_SKILL", "role not approved")

        monkeypatch.setattr(SharedHandlers, "_save_handle", _RejectingHandler())
        mock_agent_lib.return_value = [AgentCard()]
        with patch("orchestrate.server.frontend_support_server.PsopGenerator") as mock_gen_class:
            mock_gen_class.return_value.generate_from_intent.return_value = _gate_role_psop()
            response = client.post(f"{BASE}/generate-from-intent", json={
                "user_intent": "optimize energy"})
        assert response.status_code == 422
        assert response.json()["message"]["code"] == "INVALID_ROLE_SKILL"

    def test_save_failure_reraises_under_role_context(self, client, monkeypatch, tmp_path):
        """With a role catalog attached, a plain save failure is no longer
        non-fatal: the endpoint re-raises and the client sees a 500."""
        catalog_file = _gate_catalog(tmp_path)
        monkeypatch.setattr("orchestrate.core.role_generation.configured_catalog_path",
                            lambda: catalog_file)
        monkeypatch.setattr(SharedHandlers, "_save_handle", _ExplodingHandler())
        with patch("orchestrate.server.frontend_support_server.PsopGenerator") as mock_gen_class:
            mock_gen_class.return_value.generate_from_intent.return_value = _gate_role_psop()
            response = client.post(f"{BASE}/generate-from-intent", json={
                "user_intent": "optimize energy", "binding": "role"})
        assert response.status_code == 500
        assert "storage down" in response.json()["message"]

    def test_save_storage_failure_maps_to_503_under_role_context(self, client, monkeypatch, tmp_path):
        """A storage-backend outage while saving a role-bound workflow maps
        to the public storage envelope instead of a generic 500."""
        catalog_file = _gate_catalog(tmp_path)
        monkeypatch.setattr("orchestrate.core.role_generation.configured_catalog_path",
                            lambda: catalog_file)
        monkeypatch.setattr(SharedHandlers, "_save_handle", _ExplodingStorageHandler())
        with patch("orchestrate.server.frontend_support_server.PsopGenerator") as mock_gen_class:
            mock_gen_class.return_value.generate_from_intent.return_value = _gate_role_psop()
            response = client.post(f"{BASE}/generate-from-intent", json={
                "user_intent": "optimize energy", "binding": "role"})
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_reports_busy_when_parallelism_exhausted(self, client, monkeypatch):
        monkeypatch.setattr(fss, "generate_semaphore", _BusyParallelismBudget())
        response = client.post(f"{BASE}/generate-from-intent", json={
            "user_intent": "build a workflow"})
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_unmatched_agent_tasks_map_to_422(self, client, mock_agent_lib):
        mock_agent_lib.return_value = [AgentCard()]
        with patch("orchestrate.server.frontend_support_server.PsopGenerator") as mock_gen_class:
            mock_gen_class.return_value.generate_from_intent.side_effect = WorkflowGeneratorError(
                "no agent matches requested skills")
            response = client.post(f"{BASE}/generate-from-intent", json={
                "user_intent": "optimize energy"})
        assert response.status_code == 422
        assert "no agent matches requested skills" in response.json()["message"]


class TestRetrievalErrorPaths:
    """Intent retrieval endpoints: parallelism and failure mapping."""

    def test_retrieve_by_intent_reports_busy(self, client, monkeypatch):
        monkeypatch.setattr(fss, "retrieve_semaphore", _BusyParallelismBudget())
        response = client.post(f"{BASE}/retrieve-by-intent", json={"user_intent": "x"})
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_retrieve_by_intent_maps_storage_failure(self, client, mock_retrieval):
        mock_retrieval.retrieve_psop_by_intent.side_effect = StorageUnavailableError("store offline")
        response = client.post(f"{BASE}/retrieve-by-intent", json={"user_intent": "x"})
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_retrieve_by_intent_maps_unexpected_failure(self, client, mock_retrieval):
        mock_retrieval.retrieve_psop_by_intent.side_effect = RuntimeError("retriever crashed")
        response = client.post(f"{BASE}/retrieve-by-intent", json={"user_intent": "x"})
        assert response.status_code == 500
        assert "retriever crashed" in response.json()["message"]

    def test_retrieve_topn_reports_busy(self, client, monkeypatch):
        monkeypatch.setattr(fss, "retrieve_semaphore", _BusyParallelismBudget())
        response = client.post(f"{BASE}/retrieve-topn-by-intent", json={
            "user_intent": "x", "top_n": 2})
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_retrieve_topn_maps_storage_failure(self, client, mock_retrieval):
        mock_retrieval.retrieve_psop_by_intent_topn.side_effect = StorageUnavailableError("store offline")
        response = client.post(f"{BASE}/retrieve-topn-by-intent", json={
            "user_intent": "x", "top_n": 2})
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_retrieve_topn_maps_unexpected_failure(self, client, mock_retrieval):
        mock_retrieval.retrieve_psop_by_intent_topn.side_effect = RuntimeError("topn crashed")
        response = client.post(f"{BASE}/retrieve-topn-by-intent", json={
            "user_intent": "x", "top_n": 2})
        assert response.status_code == 500
        assert "topn crashed" in response.json()["message"]


class TestAgentCardsListingErrorPaths:
    """GET /agent-cards: parallelism and failure mapping."""

    def test_reports_busy_when_parallelism_exhausted(self, client, monkeypatch):
        monkeypatch.setattr(fss, "agent_cards_semaphore", _BusyParallelismBudget())
        response = client.get(f"{BASE}/agent-cards")
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_http_errors_from_registry_pass_through(self, client, mock_agent_lib):
        mock_agent_lib.side_effect = HTTPException(404, "registry has no agents")
        response = client.get(f"{BASE}/agent-cards")
        assert response.status_code == 404
        assert response.json()["message"] == "registry has no agents"

    def test_storage_failure_maps_to_public_envelope(self, client, mock_agent_lib):
        mock_agent_lib.side_effect = StorageUnavailableError("registry store offline")
        response = client.get(f"{BASE}/agent-cards")
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_unexpected_failure_maps_to_500(self, client, mock_agent_lib):
        mock_agent_lib.side_effect = RuntimeError("registry client crashed")
        response = client.get(f"{BASE}/agent-cards")
        assert response.status_code == 500
        assert "registry client crashed" in response.json()["message"]


class TestAgentCardWriteErrorPaths:
    """PUT/DELETE /agent-cards registry proxy: parallelism and failure mapping."""

    @pytest.fixture
    def mock_registry_client(self):
        with patch("orchestrate.server.frontend_support_server.AgentRegistryClientFactory") as mock_factory:
            client_mock = MagicMock()
            client_mock.update_full = AsyncMock(return_value={"results": []})
            client_mock.deregister = AsyncMock(return_value={"deleted": True})
            client_mock.close = AsyncMock(return_value=None)
            mock_factory.return_value.create_from_env.return_value = client_mock
            yield client_mock

    def test_update_reports_busy_when_parallelism_exhausted(self, client, monkeypatch):
        monkeypatch.setattr(fss, "agent_card_write_semaphore", _BusyParallelismBudget())
        response = client.put(f"{BASE}/agent-cards/OrgA/AgentA", json=AGENT_CARD_PAYLOAD)
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_update_rejects_unparseable_card_payload(self, client, mock_registry_client):
        """A dict body that does not decode into the AgentCard protobuf is
        rejected 400 before the registry is contacted."""
        response = client.put(f"{BASE}/agent-cards/OrgA/AgentA",
                              json={"nonsense_field": 1, "name": "AgentA"})
        assert response.status_code == 400
        assert "Invalid AgentCard payload" in response.json()["message"]
        mock_registry_client.update_full.assert_not_awaited()

    def test_update_uses_fallback_detail_for_non_json_registry_error(self, client, mock_registry_client):
        """When the registry error body is not JSON, the proxy falls back to
        the HTTP error text instead of leaking a parse failure."""
        request = httpx.Request("PUT", "http://registry/agent-cards")
        error_response = httpx.Response(503, request=request, content=b"<html>oops</html>")
        mock_registry_client.update_full.side_effect = httpx.HTTPStatusError(
            "registry unavailable (503)", request=request, response=error_response)
        response = client.put(f"{BASE}/agent-cards/OrgA/AgentA", json=AGENT_CARD_PAYLOAD)
        assert response.status_code == 502
        assert "registry unavailable (503)" in response.json()["message"]

    def test_update_maps_storage_failure(self, client, mock_registry_client):
        mock_registry_client.update_full.side_effect = StorageUnavailableError("registry store down")
        response = client.put(f"{BASE}/agent-cards/OrgA/AgentA", json=AGENT_CARD_PAYLOAD)
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_update_maps_unexpected_failure(self, client, mock_registry_client):
        mock_registry_client.update_full.side_effect = RuntimeError("registry client crashed")
        response = client.put(f"{BASE}/agent-cards/OrgA/AgentA", json=AGENT_CARD_PAYLOAD)
        assert response.status_code == 500
        assert "registry client crashed" in response.json()["message"]

    def test_delete_reports_busy_when_parallelism_exhausted(self, client, monkeypatch):
        monkeypatch.setattr(fss, "agent_card_write_semaphore", _BusyParallelismBudget())
        response = client.delete(f"{BASE}/agent-cards/OrgA/AgentA")
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_delete_maps_storage_failure(self, client, mock_registry_client):
        mock_registry_client.deregister.side_effect = StorageUnavailableError("registry store down")
        response = client.delete(f"{BASE}/agent-cards/OrgA/AgentA")
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_delete_maps_unexpected_failure(self, client, mock_registry_client):
        mock_registry_client.deregister.side_effect = RuntimeError("registry client crashed")
        response = client.delete(f"{BASE}/agent-cards/OrgA/AgentA")
        assert response.status_code == 500
        assert "registry client crashed" in response.json()["message"]


class TestTemplateEndpoints:
    """GET /templates and POST /templates/{id}/import."""

    _BUNDLED_ID = "template_spn_cross_city_diagnosis"

    def test_import_loads_bundled_template_for_editing(self, client):
        response = client.post(f"{BASE}/templates/{self._BUNDLED_ID}/import")
        assert response.status_code == 201
        data = response.json()["data"]
        assert data["id"] != self._BUNDLED_ID
        assert data["name"]
        assert data["steps"]

    def test_import_reports_busy_when_parallelism_exhausted(self, client, monkeypatch):
        monkeypatch.setattr(fss, "save_psop_semaphore", _BusyParallelismBudget())
        response = client.post(f"{BASE}/templates/whatever/import")
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_list_reports_corrupt_template_file(self, client, tmp_path, monkeypatch):
        (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(fss, "_templates_dir", tmp_path)
        response = client.get(f"{BASE}/templates")
        assert response.status_code == 500
        assert response.json()["message"]

    def test_import_reports_corrupt_template_file(self, client, tmp_path, monkeypatch):
        (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(fss, "_templates_dir", tmp_path)
        response = client.post(f"{BASE}/templates/whatever/import")
        assert response.status_code == 500
        assert response.json()["message"]


class TestExecuteAndDispatchErrorPaths:
    """GET /execute and GET /dispatch guards."""

    def test_execute_rejects_empty_psop_id(self, client):
        response = client.get(f"{BASE}/execute", params={"psop_id": ""})
        assert response.status_code == 400
        assert "Missing psop_id" in response.json()["message"]

    def test_execute_reports_busy_when_dispatch_budget_exhausted(self, client, mock_retrieval,
                                                                 mock_agent_lib, monkeypatch):
        mock_retrieval.get_psop_by_id.return_value = MagicMock()
        mock_agent_lib.return_value = [AgentCard()]

        async def busy(*args, **kwargs):
            raise anyio.WouldBlock

        monkeypatch.setattr(fss, "dispatch_intent_sse", busy)
        response = client.get(f"{BASE}/execute", params={"psop_id": "wf-1"})
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_execute_maps_storage_failure(self, client, mock_retrieval):
        mock_retrieval.get_psop_by_id.side_effect = StorageUnavailableError("store offline")
        response = client.get(f"{BASE}/execute", params={"psop_id": "wf-1"})
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_execute_maps_unexpected_failure(self, client, mock_retrieval):
        mock_retrieval.get_psop_by_id.side_effect = RuntimeError("execute crashed")
        response = client.get(f"{BASE}/execute", params={"psop_id": "wf-1"})
        assert response.status_code == 500
        assert "execute crashed" in response.json()["message"]

    def test_dispatch_reports_busy_when_dispatch_budget_exhausted(self, client, mock_agent_lib,
                                                                  monkeypatch):
        mock_agent_lib.return_value = [AgentCard()]

        async def busy(*args, **kwargs):
            raise anyio.WouldBlock

        monkeypatch.setattr(fss, "dispatch_intent_sse", busy)
        response = client.get(f"{BASE}/dispatch", params={
            "intent": "diagnose the cell", "agent_name": "host-a"})
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_dispatch_passes_registry_http_errors_through(self, client, mock_agent_lib):
        mock_agent_lib.side_effect = HTTPException(404, "No available agents found")
        response = client.get(f"{BASE}/dispatch", params={
            "intent": "diagnose the cell", "agent_name": "host-a"})
        assert response.status_code == 404
        assert response.json()["message"] == "No available agents found"

    def test_dispatch_maps_storage_failure(self, client, mock_agent_lib):
        mock_agent_lib.side_effect = StorageUnavailableError("registry store offline")
        response = client.get(f"{BASE}/dispatch", params={
            "intent": "diagnose the cell", "agent_name": "host-a"})
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_dispatch_maps_unexpected_failure(self, client, mock_agent_lib):
        mock_agent_lib.side_effect = RuntimeError("dispatch crashed")
        response = client.get(f"{BASE}/dispatch", params={
            "intent": "diagnose the cell", "agent_name": "host-a"})
        assert response.status_code == 500
        assert "dispatch crashed" in response.json()["message"]


class TestExecutionRecordEndpoints:
    """Execution record listing/detail/delete failure mapping."""

    def _handler(self, monkeypatch, **attrs):
        handler = MagicMock()
        for name, value in attrs.items():
            setattr(handler, name, value)
        monkeypatch.setattr(fss, "get_storage_handler", lambda interface_type: handler)
        return handler

    def test_delete_reports_missing_record(self, client, monkeypatch):
        self._handler(monkeypatch, handle=MagicMock(return_value=False))
        monkeypatch.setattr(fss, "observation_enabled", lambda: False)
        response = client.delete(f"{BASE}/execution-records/er-missing")
        assert response.status_code == 404
        assert "er-missing" in response.json()["message"]

    def test_delete_maps_unexpected_failure(self, client, monkeypatch):
        self._handler(monkeypatch, handle=MagicMock(side_effect=RuntimeError("record store crashed")))
        response = client.delete(f"{BASE}/execution-records/er-1")
        assert response.status_code == 500
        assert "record store crashed" in response.json()["message"]

    def test_list_passes_http_errors_through(self, client, monkeypatch):
        self._handler(monkeypatch,
                      handle=MagicMock(side_effect=HTTPException(404, "records unavailable")))
        response = client.get(f"{BASE}/execution-records")
        assert response.status_code == 404
        assert response.json()["message"] == "records unavailable"

    def test_list_maps_unexpected_failure(self, client, monkeypatch):
        self._handler(monkeypatch, handle=MagicMock(side_effect=RuntimeError("record list crashed")))
        response = client.get(f"{BASE}/execution-records")
        assert response.status_code == 500
        assert "record list crashed" in response.json()["message"]

    def test_get_returns_observed_record_first(self, client, monkeypatch):
        monkeypatch.setattr(fss, "observed_detail",
                            lambda execution_id: {"execution_id": execution_id, "status": "RUNNING"})
        response = client.get(f"{BASE}/execution-records/er-observed")
        assert response.status_code == 200
        assert response.json()["data"]["execution_id"] == "er-observed"

    def test_get_maps_illegal_id_to_400(self, client, monkeypatch):
        self._handler(monkeypatch,
                      handle=MagicMock(side_effect=WorkflowStorageError("illegal record id")))
        monkeypatch.setattr(fss, "observed_detail", lambda execution_id: None)
        response = client.get(f"{BASE}/execution-records/er-bad")
        assert response.status_code == 400
        assert "illegal record id" in response.json()["message"]

    def test_get_maps_storage_failure(self, client, monkeypatch):
        self._handler(monkeypatch,
                      handle=MagicMock(side_effect=StorageUnavailableError("record store offline")))
        monkeypatch.setattr(fss, "observed_detail", lambda execution_id: None)
        response = client.get(f"{BASE}/execution-records/er-1")
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_get_maps_unexpected_failure(self, client, monkeypatch):
        self._handler(monkeypatch, handle=MagicMock(side_effect=RuntimeError("record read crashed")))
        monkeypatch.setattr(fss, "observed_detail", lambda execution_id: None)
        response = client.get(f"{BASE}/execution-records/er-1")
        assert response.status_code == 500
        assert "record read crashed" in response.json()["message"]


class TestLegacyPsopAliases:
    """Legacy /psops aliases expose the same CRUD surface behind the gate."""

    def test_legacy_get_workflow_returns_psop(self, client, mock_retrieval):
        psop = MagicMock()
        psop.model_dump.return_value = {"id": "wf-1", "name": "legacy"}
        mock_retrieval.get_psop_by_id.return_value = psop
        response = client.get("/psops/wf-1")
        assert response.status_code == 200
        data = response.json()
        assert data["code"] == 200
        assert data["data"]["id"] == "wf-1"

    def test_legacy_save_workflow_creates_psop(self, client, sample_psop_dict, monkeypatch):
        monkeypatch.setattr(SharedHandlers, "_save_handle", _RecordingHandler())
        response = client.post("/psops", json={"psop": sample_psop_dict})
        assert response.status_code == 201
        data = response.json()
        assert data["code"] == 201
        assert data["data"]["workflow_id"] == sample_psop_dict["id"]

    def test_legacy_save_reports_busy_when_parallelism_exhausted(self, client, sample_psop_dict,
                                                                 monkeypatch):
        monkeypatch.setattr(fss, "save_psop_semaphore", _BusyParallelismBudget())
        response = client.post("/psops", json={"psop": sample_psop_dict})
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_legacy_save_maps_storage_failure(self, client, sample_psop_dict, monkeypatch):
        monkeypatch.setattr(SharedHandlers, "_save_handle", _ExplodingStorageHandler())
        response = client.post("/psops", json={"psop": sample_psop_dict})
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_legacy_save_maps_unexpected_failure(self, client, sample_psop_dict, monkeypatch):
        class _FailingHandler:
            def handle(self, psop):
                raise RuntimeError("legacy save crashed")

        monkeypatch.setattr(SharedHandlers, "_save_handle", _FailingHandler())
        response = client.post("/psops", json={"psop": sample_psop_dict})
        assert response.status_code == 500
        assert "legacy save crashed" in response.json()["message"]

    def test_legacy_delete_workflow_deletes_psop(self, client, mock_retrieval):
        mock_retrieval.get_psop_by_id.return_value = MagicMock()
        with patch("orchestrate.core.shared_handlers.SharedHandlers.delete_psop") as mock_delete:
            mock_delete.return_value.handle.return_value = True
            response = client.delete("/psops/wf-1")
        assert response.status_code == 200
        data = response.json()
        assert data["code"] == 200
        assert "wf-1" in data["message"]

    def test_legacy_delete_reports_busy_when_parallelism_exhausted(self, client, monkeypatch):
        monkeypatch.setattr(fss, "delete_psop_semaphore", _BusyParallelismBudget())
        response = client.delete("/psops/wf-1")
        assert response.status_code == 503
        assert response.json()["message"] == "Server is busy"

    def test_legacy_delete_maps_storage_failure(self, client, mock_retrieval):
        mock_retrieval.get_psop_by_id.side_effect = StorageUnavailableError("store offline")
        response = client.delete("/psops/wf-1")
        assert response.status_code == 503
        assert response.json()["message"] == "Storage backend unavailable"

    def test_legacy_delete_maps_unexpected_failure(self, client, mock_retrieval):
        mock_retrieval.get_psop_by_id.side_effect = RuntimeError("legacy delete crashed")
        response = client.delete("/psops/wf-1")
        assert response.status_code == 500
        assert "legacy delete crashed" in response.json()["message"]
