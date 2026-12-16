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

import asyncio
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from orchestrate.core.model.psop import PSOP, JumpCondition, Step, Task
from orchestrate.sandbox.models import SandboxRunReport, StubScenario, StubTemplate
from orchestrate.sandbox.service import SandboxService
from orchestrate.sandbox.store import SandboxStore
from orchestrate.server import sandbox_api
from orchestrate.validation.sandbox_validator import SandboxCheckStatus


def _psop():
    return PSOP(
        id="wf-1",
        name="sandbox api flow",
        steps=[
            Step(
                name="step_1",
                subtasks=[Task(description="task", agent="agent-a", skill="skill-a")],
                next=[JumpCondition(step="endNode", condition="")],
            )
        ],
    )


class _FakeRetrieval:
    def get_psop_by_id(self, workflow_id):
        if workflow_id == "wf-1":
            return _psop()
        return None


class _FakeStore:
    def __init__(self):
        self.reports = {}
        self.deleted = []

    def load_report(self, verification_id):
        return self.reports.get(verification_id)

    def list_reports(self):
        return []

    def delete_report(self, verification_id):
        if verification_id not in self.reports:
            return False
        del self.reports[verification_id]
        self.deleted.append(verification_id)
        return True

    def save_templates(self, workflow_id, templates):
        return len(templates)

    def load_templates(self, workflow_id):
        return []


class _FakeService:
    def __init__(self):
        self.store = _FakeStore()
        self.started = None

    async def start(self, psop, agent_cards, **kwargs):
        self.started = {
            "workflow_id": psop.id,
            "agent_cards": agent_cards,
            "scenario": kwargs.get("scenario"),
            "templates": kwargs.get("templates"),
        }
        return "verification-1"

    async def cancel_and_delete(self, verification_id, principal=None):
        return self.store.delete_report(verification_id)

    def report(self, verification_id, principal=None):
        return self.store.load_report(verification_id)

    def list_reports(self, principal=None):
        return self.store.list_reports()

    def validate_templates(self, payload):
        if not isinstance(payload, list):
            raise ValueError("templates must be a JSON array")
        if any(item.get("response_text") == "bad" for item in payload):
            raise ValueError("Invalid stub template")
        return payload


@pytest.fixture()
def client(monkeypatch):
    fake_service = _FakeService()
    monkeypatch.setattr(sandbox_api, "sandbox_service", fake_service)
    monkeypatch.setattr(
        sandbox_api.SharedHandlers,
        "retrieval",
        lambda: _FakeRetrieval(),
    )
    async def fake_agent_cards():
        return []

    monkeypatch.setattr(sandbox_api, "get_raw_agent_cards", fake_agent_cards)
    app = FastAPI()
    @app.middleware("http")
    async def verified_fixture(request, call_next):
        from orchestrate.server.auth import SessionIdentity
        request.state.user_identity = SessionIdentity("fixture-admin", "admin")
        return await call_next(request)
    app.include_router(sandbox_api.sandbox_router, prefix="/rest/v1/orchestrate")
    yield TestClient(app), fake_service


def test_start_sandbox_uses_separate_api_and_service(client):
    api, service = client
    response = api.post(
        "/rest/v1/orchestrate/sandbox/wf-1/run",
        json={"scenario": "error", "templates": [{"response_text": "hello"}]},
    )

    assert response.status_code == 202
    assert response.json()["data"]["verification_id"] == "verification-1"
    assert response.json()["data"]["status"] == "queued"
    assert service.started["workflow_id"] == "wf-1"
    assert service.started["scenario"] == StubScenario.ERROR


@pytest.mark.parametrize("bad_target", [False, True])
def test_sandbox_ignores_unreferenced_raw_cards_and_validates_selected_ones(client, monkeypatch, bad_target):
    from orchestrate.server import response_utils

    api, service = client
    psop = _psop()
    agent = psop.steps[0].subtasks[0].agent
    cards = [{"name": "unreferenced", "capabilities": "not a protobuf message"},
             {"name": agent, "capabilities": {}, "supportedInterfaces": [
                 {"url": "http://127.0.0.1:9000", "protocolBinding": "HTTP+JSON"},
             ]}]
    if bad_target:
        cards += [{"name": agent}, {"name": agent, "capabilities": "not a protobuf message"}]
    registry = SimpleNamespace(list_exact=AsyncMock(return_value=cards), close=AsyncMock())
    monkeypatch.setattr(response_utils, "AgentRegistryClientFactory", lambda: SimpleNamespace(
        create_from_env=lambda: registry,
    ))
    monkeypatch.setattr(sandbox_api, "get_raw_agent_cards", response_utils.get_raw_agent_cards)
    response = api.post("/rest/v1/orchestrate/sandbox/wf-1/run",
                        json={"psop": psop.model_dump(mode="json")})
    registry.close.assert_awaited_once()
    if bad_target:
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert "ambiguous" in detail
        assert "supported_interfaces are required" in detail
        assert "Failed to parse AgentCard dict" in detail
        assert service.started is None
    else:
        assert response.status_code == 202
        assert [card.name for card in service.started["agent_cards"]] == [agent]


def test_sandbox_routes_are_not_exposed_by_external_api():
    from orchestrate.server.external_api import router as external_router

    assert not any("/sandbox" in route.path for route in external_router.routes)


def test_start_sandbox_uses_editor_snapshot_without_persistence(client):
    api, service = client
    psop = _psop().model_dump(mode="json")
    psop["id"] = "draft-workflow"

    response = api.post(
        "/rest/v1/orchestrate/sandbox/draft-workflow/run",
        json={"scenario": "success", "psop": psop},
    )

    assert response.status_code == 202
    assert response.json()["data"]["verification_id"] == "verification-1"
    assert service.started["workflow_id"] == "draft-workflow"


def test_invalid_template_is_rejected(client):
    api, service = client
    response = api.post(
        "/rest/v1/orchestrate/sandbox/wf-1/run",
        json={"templates": [{"response_text": "bad"}]},
    )

    assert response.status_code == 400
    assert service.started is None


@pytest.mark.parametrize("editor_snapshot", [True, False])
def test_role_sandbox_rejects_before_registry_or_queue(client, monkeypatch, editor_snapshot):
    api, service = client
    payload = _psop().model_dump(mode="json")
    payload["catalog_version"] = "synthetic-v1"
    payload["steps"][0]["subtasks"][0].update(binding="role", role_version="1")
    role_psop = PSOP.model_validate(payload)
    monkeypatch.setattr(sandbox_api.SharedHandlers, "retrieval", lambda: SimpleNamespace(
        get_psop_by_id=lambda _: role_psop))
    registry = AsyncMock(return_value=[])
    monkeypatch.setattr(sandbox_api, "get_raw_agent_cards", registry)
    response = api.post("/rest/v1/orchestrate/sandbox/wf-1/run",
                        json={"psop": payload} if editor_snapshot else {})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "ROLE_SANDBOX_NOT_SUPPORTED"
    registry.assert_not_awaited()
    assert service.started is None


def test_get_sandbox_report_and_events(client):
    api, service = client
    service.store.reports["verification-1"] = {
        "status": "completed",
        "report": {"verification_id": "verification-1", "verdict": "pass"},
        "events": [{"type": "start"}],
    }

    report = api.get("/rest/v1/orchestrate/sandbox/verifications/verification-1")
    events = api.get("/rest/v1/orchestrate/sandbox/verifications/verification-1/events")

    assert report.status_code == 200
    assert report.json()["data"]["report"]["verdict"] == "pass"
    assert events.status_code == 200
    assert events.json()["data"] == [{"type": "start"}]


def test_delete_sandbox_report_endpoint(client):
    api, service = client
    service.store.reports["verification-1"] = {
        "status": "completed",
        "report": {"verification_id": "verification-1", "verdict": "pass"},
        "events": [],
    }

    response = api.delete("/rest/v1/orchestrate/sandbox/verifications/verification-1")
    missing = api.delete("/rest/v1/orchestrate/sandbox/verifications/verification-1")

    assert response.status_code == 200
    assert response.json()["data"]["deleted"] == "verification-1"
    assert service.store.deleted == ["verification-1"]
    assert missing.status_code == 404


def test_save_templates_endpoint(client):
    api, _ = client
    response = api.put(
        "/rest/v1/orchestrate/sandbox/templates/wf-1",
        json=[{"response_text": "ok"}],
    )

    assert response.status_code == 200
    assert response.json()["data"]["template_count"] == 1


def test_sandbox_store_persists_reports():
    base = Path("data") / "test-sandbox-store"
    shutil.rmtree(base, ignore_errors=True)
    try:
        store = SandboxStore(base)
        report = SandboxRunReport(
            workflow_id="wf-1",
            workflow_name="flow",
            scenario=StubScenario.SUCCESS,
            verdict=SandboxCheckStatus.PASS,
        )
        store.save_report(report, [{"type": "start"}])

        loaded = store.load_report(report.verification_id)
        assert loaded["status"] == "completed"
        assert loaded["report"]["mode"] == "sandbox"
        assert loaded["events"] == [{"type": "start"}]

        assert store.delete_report(report.verification_id) is True
        assert store.load_report(report.verification_id) is None
        assert store.delete_report(report.verification_id) is False
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_sandbox_store_bounds_persisted_report(tmp_path):
    store = SandboxStore(tmp_path, max_report_bytes=1500)
    report = SandboxRunReport(
        workflow_id="wf-1",
        workflow_name="flow",
        scenario=StubScenario.SUCCESS,
        verdict=SandboxCheckStatus.PASS,
        risks=["large-risk" * 1000],
    )

    store.save_report(report, [{"type": "start", "data": "large-event" * 1000}])
    stored = store.load_report(report.verification_id)
    assert (store.report_dir / f"{report.verification_id}.json").stat().st_size <= 1500
    assert stored["report"]["verdict"] == "pass"
    assert stored["report"]["report_truncated"] is True
    assert stored["report"]["events_truncated"] is True
    assert stored["events"] == []


@pytest.mark.asyncio
async def test_service_uses_polling_id_for_report(monkeypatch, tmp_path):
    captured = {}

    async def fake_run_sandbox(
        psop, agent_cards, control_point, *, verification_id, **kwargs
    ):
        captured["verification_id"] = verification_id
        return SandboxRunReport(
            verification_id=verification_id,
            workflow_id=psop.id,
            workflow_name=psop.name,
            scenario=kwargs.get("scenario", StubScenario.SUCCESS),
            verdict=SandboxCheckStatus.PASS,
        )

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", fake_run_sandbox)
    service = SandboxService(
        control_point_factory=lambda **kwargs: None,
        store=SandboxStore(tmp_path),
    )
    verification_id = await service.start(
        _psop(),
        [],
        templates=[StubTemplate(response_text="ok")],
    )
    await service.wait(verification_id)

    assert captured["verification_id"] == verification_id
    assert service.status(verification_id)["status"] == "completed"
    assert service.store.load_report(verification_id)["report"]["verification_id"] == verification_id
    assert service.delete_report(verification_id) is True
    assert service.status(verification_id) is None
    assert service.events(verification_id) == []


@pytest.mark.asyncio
async def test_control_point_transport_defaults_follow_server_defaults(monkeypatch, tmp_path):
    # 键缺省时,沙箱推导的传输参数必须与主服务的默认一致(https + 服务端校验),
    # 否则省略配置的部署会出现沙箱走 http、主服务在 https 的静默失配
    captured = {}

    async def fake_run_sandbox(psop, agent_cards, control_point, *, verification_id, **kwargs):
        return SandboxRunReport(
            verification_id=verification_id,
            workflow_id=psop.id,
            workflow_name=psop.name,
            scenario=StubScenario.SUCCESS,
            verdict=SandboxCheckStatus.PASS,
        )

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", fake_run_sandbox)
    monkeypatch.setattr("orchestrate.sandbox.service.get_conf", lambda: {})
    service = SandboxService(
        control_point_factory=lambda **kwargs: captured.update(kwargs) or None,
        store=SandboxStore(tmp_path),
    )
    verification_id = await service.start(_psop(), [])
    await service.wait(verification_id)

    assert captured["orch_url"] == "https://127.0.0.1:5001"
    assert captured["ssl_verify"] is True


@pytest.mark.asyncio
async def test_service_limits_concurrent_runs(monkeypatch, tmp_path):
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    starts = 0

    async def fake_run_sandbox(
        psop, agent_cards, control_point, *, verification_id, **kwargs
    ):
        nonlocal starts
        starts += 1
        if starts == 1:
            first_started.set()
            await release_first.wait()
        return SandboxRunReport(
            verification_id=verification_id,
            workflow_id=psop.id,
            workflow_name=psop.name,
            scenario=kwargs.get("scenario", StubScenario.SUCCESS),
            verdict=SandboxCheckStatus.PASS,
        )

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", fake_run_sandbox)
    service = SandboxService(
        control_point_factory=lambda **kwargs: None,
        store=SandboxStore(tmp_path),
        max_concurrent_runs=1,
    )

    first_id = await service.start(_psop(), [])
    await first_started.wait()
    second_id = await service.start(_psop(), [])
    await asyncio.sleep(0)

    assert service.status(first_id)["status"] == "running"
    assert service.status(second_id)["status"] == "queued"
    assert starts == 1

    release_first.set()
    await service.wait(first_id)
    await service.wait(second_id)
    assert starts == 2


@pytest.mark.asyncio
async def test_delete_cancels_a_running_verification(monkeypatch, tmp_path):
    started = asyncio.Event()

    async def fake_run_sandbox(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", fake_run_sandbox)
    service = SandboxService(
        control_point_factory=lambda **kwargs: None,
        store=SandboxStore(tmp_path),
    )
    verification_id = await service.start(_psop(), [])
    await started.wait()

    assert await service.cancel_and_delete(verification_id) is True
    assert service.status(verification_id) is None
    assert service.store.load_report(verification_id) is None
    assert await service.cancel_and_delete(verification_id) is False


@pytest.mark.asyncio
async def test_service_times_out_a_long_running_verification(monkeypatch, tmp_path):
    async def fake_run_sandbox(*args, **kwargs):
        await asyncio.sleep(1)

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", fake_run_sandbox)
    service = SandboxService(
        control_point_factory=lambda **kwargs: None,
        store=SandboxStore(tmp_path),
        run_timeout_seconds=0.01,
    )
    verification_id = await service.start(_psop(), [])
    await service.wait(verification_id)

    stored = service.store.load_report(verification_id)
    assert service.status(verification_id)["status"] == "timed_out"
    assert stored["status"] == "timed_out"
    assert "exceeded" in stored["report"]["error"]


# ===========================================================================
# API error-contract tests: every endpoint must map failures to stable
# HTTP statuses instead of leaking driver errors or crashing the worker.
# ===========================================================================

from fastapi import HTTPException  # noqa: E402
from orchestrate.persistence.errors import StorageUnavailableError  # noqa: E402


class _ProbeStore(_FakeStore):
    def __init__(self):
        super().__init__()
        self.statuses = {}
        self.templates = []
        self.save_error = None
        self.load_templates_error = None

    def save_templates(self, workflow_id, templates):
        if self.save_error is not None:
            raise self.save_error
        return len(templates)

    def load_templates(self, workflow_id):
        if self.load_templates_error is not None:
            raise self.load_templates_error
        return [StubTemplate(response_text=text) for text in self.templates]


class _ProbeService:
    """Fake sandbox service with the full API surface and injectable failures."""

    def __init__(self):
        self.store = _ProbeStore()
        self.failures = {}
        self.started = None

    def _maybe_fail(self, operation):
        error = self.failures.get(operation)
        if error is not None:
            raise error

    async def start(self, psop, agent_cards, **kwargs):
        self._maybe_fail("start")
        self.started = {"workflow_id": psop.id}
        return "verification-1"

    async def cancel_and_delete(self, verification_id, principal=None):
        self._maybe_fail("delete")
        return self.store.delete_report(verification_id)

    def report(self, verification_id, principal=None):
        self._maybe_fail("report")
        return self.store.load_report(verification_id)

    def status(self, verification_id, principal=None):
        self._maybe_fail("status")
        return self.store.statuses.get(verification_id)

    def list_reports(self, principal=None):
        self._maybe_fail("list")
        return self.store.list_reports()

    def events(self, verification_id, principal=None):
        self._maybe_fail("events")
        return [{"type": "replayed"}]

    def validate_templates(self, payload):
        if not isinstance(payload, list):
            raise ValueError("templates must be a JSON array")
        if any(item.get("response_text") == "bad" for item in payload):
            raise ValueError("Invalid stub template")
        return payload


@pytest.fixture()
def probe_client(monkeypatch):
    service = _ProbeService()
    monkeypatch.setattr(sandbox_api, "sandbox_service", service)
    monkeypatch.setattr(sandbox_api.SharedHandlers, "retrieval", lambda: _FakeRetrieval())

    async def fake_agent_cards():
        return []

    monkeypatch.setattr(sandbox_api, "get_raw_agent_cards", fake_agent_cards)
    app = FastAPI()

    @app.middleware("http")
    async def verified_fixture(request, call_next):
        from orchestrate.server.auth import SessionIdentity
        request.state.user_identity = SessionIdentity("fixture-admin", "admin")
        return await call_next(request)

    app.include_router(sandbox_api.sandbox_router, prefix="/rest/v1/orchestrate")
    yield TestClient(app, raise_server_exceptions=False), service


def test_start_rejects_a_malformed_editor_snapshot(probe_client):
    api, service = probe_client
    response = api.post(
        "/rest/v1/orchestrate/sandbox/wf-1/run",
        json={"psop": {"name": "no steps declared"}},
    )

    assert response.status_code == 400
    assert response.json()["detail"].startswith("Invalid workflow snapshot")
    assert service.started is None


def test_start_reports_a_missing_workflow(probe_client):
    api, service = probe_client
    response = api.post("/rest/v1/orchestrate/sandbox/missing-wf/run", json={})

    assert response.status_code == 404
    assert response.json()["detail"] == "Workflow missing-wf not found"
    assert service.started is None


def test_start_maps_storage_outage_to_503(probe_client):
    api, service = probe_client
    service.failures["start"] = StorageUnavailableError("sqlite locked")

    response = api.post("/rest/v1/orchestrate/sandbox/wf-1/run", json={})

    assert response.status_code == 503
    assert response.json()["detail"] == "Storage backend unavailable"


def test_start_maps_unexpected_failure_to_500(probe_client):
    api, service = probe_client
    service.failures["start"] = RuntimeError("boom")

    response = api.post("/rest/v1/orchestrate/sandbox/wf-1/run", json={})

    assert response.status_code == 500
    assert response.json()["detail"] == "Failed to start sandbox verification"


def test_list_reports_success_and_error_mapping(probe_client):
    api, service = probe_client

    ok_response = api.get("/rest/v1/orchestrate/sandbox/verifications")
    assert ok_response.status_code == 200
    assert ok_response.json()["data"] == []

    service.failures["list"] = StorageUnavailableError("sqlite locked")
    assert api.get("/rest/v1/orchestrate/sandbox/verifications").status_code == 503

    service.failures["list"] = RuntimeError("boom")
    unavailable = api.get("/rest/v1/orchestrate/sandbox/verifications")
    assert unavailable.status_code == 500
    assert unavailable.json()["detail"] == "Failed to list sandbox reports"


def test_get_report_falls_back_to_live_status_while_running(probe_client):
    api, service = probe_client
    service.store.statuses["verification-1"] = {"status": "running"}

    response = api.get("/rest/v1/orchestrate/sandbox/verifications/verification-1")

    assert response.status_code == 200
    assert response.json()["data"] == {"status": "running"}


def test_get_report_404_for_unknown_verification(probe_client):
    api, _ = probe_client

    response = api.get("/rest/v1/orchestrate/sandbox/verifications/ghost")

    assert response.status_code == 404
    assert response.json()["detail"] == "Sandbox verification not found"


def test_get_report_error_mapping(probe_client):
    api, service = probe_client
    service.failures["report"] = StorageUnavailableError("sqlite locked")
    assert api.get("/rest/v1/orchestrate/sandbox/verifications/verification-1").status_code == 503

    service.failures["report"] = RuntimeError("boom")
    unavailable = api.get("/rest/v1/orchestrate/sandbox/verifications/verification-1")
    assert unavailable.status_code == 500
    assert unavailable.json()["detail"] == "Failed to get sandbox report"


def test_delete_report_error_mapping(probe_client):
    api, service = probe_client
    service.failures["delete"] = StorageUnavailableError("sqlite locked")
    assert api.delete("/rest/v1/orchestrate/sandbox/verifications/verification-1").status_code == 503

    service.failures["delete"] = RuntimeError("boom")
    unavailable = api.delete("/rest/v1/orchestrate/sandbox/verifications/verification-1")
    assert unavailable.status_code == 500
    assert unavailable.json()["detail"] == "Failed to delete sandbox report"


def test_events_replay_for_a_running_verification(probe_client):
    api, service = probe_client
    service.store.statuses["verification-1"] = {"status": "running"}

    response = api.get("/rest/v1/orchestrate/sandbox/verifications/verification-1/events")

    assert response.status_code == 200
    assert response.json()["data"] == [{"type": "replayed"}]


def test_events_404_for_unknown_verification(probe_client):
    api, _ = probe_client

    response = api.get("/rest/v1/orchestrate/sandbox/verifications/ghost/events")

    assert response.status_code == 404
    assert response.json()["detail"] == "Sandbox verification not found"


def test_events_error_mapping(probe_client):
    api, service = probe_client
    service.store.statuses["verification-1"] = {"status": "running"}
    service.failures["events"] = StorageUnavailableError("sqlite locked")
    assert api.get("/rest/v1/orchestrate/sandbox/verifications/verification-1/events").status_code == 503

    service.failures["report"] = RuntimeError("boom")
    unavailable = api.get("/rest/v1/orchestrate/sandbox/verifications/verification-1/events")
    assert unavailable.status_code == 500
    assert unavailable.json()["detail"] == "Failed to get sandbox events"


def test_get_templates_roundtrip(probe_client):
    api, service = probe_client
    service.store.templates = ["hello"]

    response = api.get("/rest/v1/orchestrate/sandbox/templates/wf-1")

    assert response.status_code == 200
    assert response.json()["data"][0]["response_text"] == "hello"


def test_get_templates_error_mapping(probe_client):
    api, service = probe_client
    service.store.load_templates_error = StorageUnavailableError("sqlite locked")
    assert api.get("/rest/v1/orchestrate/sandbox/templates/wf-1").status_code == 503

    service.store.load_templates_error = RuntimeError("boom")
    unavailable = api.get("/rest/v1/orchestrate/sandbox/templates/wf-1")
    assert unavailable.status_code == 500
    assert unavailable.json()["detail"] == "Failed to load sandbox templates"


def test_save_templates_rejects_invalid_payload(probe_client):
    api, service = probe_client

    response = api.put(
        "/rest/v1/orchestrate/sandbox/templates/wf-1",
        json=[{"response_text": "bad"}],
    )

    assert response.status_code == 400
    assert "Invalid stub template" in response.json()["detail"]


def test_save_templates_error_mapping(probe_client):
    api, service = probe_client
    service.store.save_error = StorageUnavailableError("sqlite locked")
    assert api.put(
        "/rest/v1/orchestrate/sandbox/templates/wf-1",
        json=[{"response_text": "ok"}],
    ).status_code == 503

    service.store.save_error = RuntimeError("boom")
    unavailable = api.put(
        "/rest/v1/orchestrate/sandbox/templates/wf-1",
        json=[{"response_text": "ok"}],
    )
    assert unavailable.status_code == 500
    assert unavailable.json()["detail"] == "Failed to save sandbox templates"



# ===========================================================================
# SandboxService internals: durable scheduling, lease fencing, event writer
# failure containment, identity revocation and cancellation races.
# ===========================================================================

from orchestrate.persistence.documents import FileDocuments  # noqa: E402
from orchestrate.runtime.durable_runs import JobRepository  # noqa: E402
from orchestrate.sandbox.control_point import SandboxControlPoint  # noqa: E402

TASK_T_URI = "https://projects.tmforum.org/a2aproject/telecommunication/extensions/Task-T/v1"


def _sandbox_report(verification_id, verdict=SandboxCheckStatus.PASS):
    return SandboxRunReport(
        verification_id=verification_id,
        workflow_id="wf-1",
        workflow_name="sandbox api flow",
        scenario=StubScenario.SUCCESS,
        verdict=verdict,
    )


def _sandbox_request(psop=None):
    return {
        "identity": None,
        "agent_cards": [],
        "psop": (psop or _psop()).model_dump(mode="json"),
        "scenario": "success",
        "runtime_intent": "沙箱调度恢复",
        "lang": "zh",
        "templates": [{"response_text": "ok"}],
    }


def _stub_card(name="agent-a"):
    from a2a.types import (
        AgentCapabilities,
        AgentCard,
        AgentExtension,
        AgentInterface,
        AgentSkill,
    )

    return AgentCard(
        name=name,
        description="SPN diagnosis capability",
        capabilities=AgentCapabilities(extensions=[AgentExtension(uri=TASK_T_URI)]),
        skills=[AgentSkill(id="skill-a", name="skill-a", description="SPN skill")],
        supported_interfaces=[AgentInterface(url="http://127.0.0.1:9/a2a/v1")],
    )


def test_service_rejects_non_positive_limits(tmp_path):
    with pytest.raises(ValueError, match="must be positive"):
        SandboxService(
            lambda **kwargs: None, SandboxStore(tmp_path), max_concurrent_runs=0
        )
    with pytest.raises(ValueError, match="must be positive"):
        SandboxService(
            lambda **kwargs: None, SandboxStore(tmp_path), run_timeout_seconds=0
        )


def test_validate_templates_enforces_payload_contract(tmp_path):
    service = SandboxService(lambda **kwargs: None, SandboxStore(tmp_path))

    validated = service.validate_templates([{"response_text": "ok"}])
    assert [template.response_text for template in validated] == ["ok"]

    with pytest.raises(ValueError, match="JSON array"):
        service.validate_templates({"response_text": "ok"})
    with pytest.raises(ValueError, match="at most 200"):
        service.validate_templates([{"response_text": "x"}] * 201)
    with pytest.raises(ValueError, match="Invalid stub template"):
        service.validate_templates([{"response_text": 123}])
    with pytest.raises(ValueError, match="Invalid stub template"):
        service.validate_templates([{"template_id": {"nested": "dict"}}])


@pytest.mark.asyncio
async def test_service_deduplicates_start_with_idempotency_key(monkeypatch, tmp_path):
    release = asyncio.Event()
    first_running = asyncio.Event()

    async def blocking_run_sandbox(*args, **kwargs):
        first_running.set()
        await release.wait()
        return _sandbox_report(kwargs["verification_id"])

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", blocking_run_sandbox)
    service = SandboxService(lambda **kwargs: None, SandboxStore(tmp_path))
    # One PSOP instance keeps the serialized request byte-identical across
    # both submissions; fresh PSOPs would mint new task ids and a new hash.
    workflow = _psop()

    first = await service.start(workflow, [], idempotency_key="same-key")
    await first_running.wait()
    second = await service.start(workflow, [], idempotency_key="same-key")
    release.set()
    await service.wait(first)

    assert second == first


@pytest.mark.asyncio
async def test_service_skips_execution_when_job_already_terminal(monkeypatch, tmp_path):
    store = SandboxStore(tmp_path)

    async def failing_run_sandbox(*args, **kwargs):
        raise AssertionError("run_sandbox must not run for a terminal job")

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", failing_run_sandbox)
    service = SandboxService(lambda **kwargs: None, store)
    verification_id = await service.start(_psop(), [])
    # The execute task exists but has not been scheduled yet; fence the job
    # into a terminal state before the event loop runs it.
    with store.documents.transaction():
        job = store.documents.get("run_jobs", verification_id)
        job["status"] = "cancelled"
        store.documents.save("run_jobs", verification_id, job)

    await service.wait(verification_id)
    await asyncio.sleep(0)

    assert verification_id not in service._tasks
    assert store.load_report(verification_id) is None


@pytest.mark.asyncio
async def test_service_abandons_claim_when_another_instance_won(monkeypatch, tmp_path):
    store = SandboxStore(tmp_path)

    async def failing_run_sandbox(*args, **kwargs):
        raise AssertionError("run_sandbox must not run for a foreign claim")

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", failing_run_sandbox)
    service = SandboxService(lambda **kwargs: None, store)
    verification_id = await service.start(_psop(), [])
    with store.documents.transaction():
        job = store.documents.get("run_jobs", verification_id)
        job.update(
            status="preparing",
            owner="instance-b",
            fence=1,
            lease_until=store.documents.now() + 30,
        )
        store.documents.save("run_jobs", verification_id, job)

    await service.wait(verification_id)

    job = store.documents.get("run_jobs", verification_id)
    assert job["status"] == "preparing"  # untouched: instance-b still owns it
    assert store.load_report(verification_id) is None


@pytest.mark.asyncio
async def test_service_stops_when_lease_is_lost_before_running(monkeypatch, tmp_path):
    store = SandboxStore(tmp_path)
    offset = {"value": 0.0}
    real_now = FileDocuments.now
    monkeypatch.setattr(
        FileDocuments, "now", lambda self: real_now(self) + offset["value"]
    )
    original_claim = JobRepository.claim

    def claim_then_stall(self, job_id, owner):
        offset["value"] = 0.0
        job = original_claim(self, job_id, owner)
        # The owner stalls for an hour between claiming and marking running.
        offset["value"] = 3600.0
        return job

    monkeypatch.setattr(JobRepository, "claim", claim_then_stall)

    async def failing_run_sandbox(*args, **kwargs):
        raise AssertionError("run_sandbox must not run after the lease was lost")

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", failing_run_sandbox)
    service = SandboxService(lambda **kwargs: None, store)
    verification_id = await service.start(_psop(), [])

    await service.wait(verification_id)

    job = store.documents.get("run_jobs", verification_id)
    assert job["status"] == "preparing"
    assert store.load_report(verification_id) is None


@pytest.mark.asyncio
async def test_service_keeps_durable_state_when_event_writer_fails(monkeypatch, tmp_path):
    store = SandboxStore(tmp_path)
    loop = asyncio.get_running_loop()
    appended_ok = asyncio.Event()
    writer_failed = asyncio.Event()
    original_append = JobRepository.append

    def append_and_flag(self, job_id, owner, fence, event):
        try:
            row = original_append(self, job_id, owner, fence, event)
        except Exception:
            loop.call_soon_threadsafe(writer_failed.set)
            raise
        loop.call_soon_threadsafe(appended_ok.set)
        return row

    monkeypatch.setattr(JobRepository, "append", append_and_flag)

    async def emitting_run_sandbox(psop, agent_cards, control_point, *, verification_id, **kwargs):
        sink = kwargs["event_sink"]
        sink({"type": "start", "data": {"step": "step_1"}})
        await appended_ok.wait()  # the good event is durably appended
        sink({"type": "poison", "data": {"payload": {1, 2}}})  # not JSON-serializable
        await writer_failed.wait()  # the writer rejected the poison event
        # Cancellation from the writer lands here; the report is never returned.
        await asyncio.sleep(5)

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", emitting_run_sandbox)
    service = SandboxService(lambda **kwargs: None, store)
    verification_id = await service.start(_psop(), [])

    await service.wait(verification_id)

    assert store.load_report(verification_id) is None  # nothing published on a lost fence
    job = store.documents.get("run_jobs", verification_id)
    assert job["status"] == "running"


@pytest.mark.asyncio
async def test_service_cancels_run_when_lease_renewal_fails(monkeypatch, tmp_path):
    store = SandboxStore(tmp_path)

    async def hanging_run_sandbox(*args, **kwargs):
        await asyncio.sleep(2)
        raise AssertionError("run_sandbox must be cancelled by the lease monitor")

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", hanging_run_sandbox)

    def broken_renew(self, job_id, owner, fence):
        raise RuntimeError("lease storage unavailable")

    monkeypatch.setattr(JobRepository, "renew", broken_renew)
    service = SandboxService(lambda **kwargs: None, store)
    verification_id = await service.start(_psop(), [])

    await service.wait(verification_id)

    stored = store.load_report(verification_id)
    assert stored["status"] == "cancelled"
    assert stored["report"]["error"] == "Sandbox verification was cancelled"
    job = store.documents.get("run_jobs", verification_id)
    assert job["status"] == "cancelled"


@pytest.mark.asyncio
async def test_service_rejects_revoked_identity_before_running(monkeypatch, tmp_path):
    store = SandboxStore(tmp_path)

    async def failing_run_sandbox(*args, **kwargs):
        raise AssertionError("run_sandbox must not run for a revoked identity")

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", failing_run_sandbox)
    monkeypatch.setattr(
        "orchestrate.server.durable_api.validate_frozen_identity",
        lambda identity, created_at=None: False,
    )
    service = SandboxService(lambda **kwargs: None, store)
    verification_id = await service.start(_psop(), [], identity={"sub": "admin"})

    await service.wait(verification_id)

    stored = store.load_report(verification_id)
    assert stored["status"] == "failed"
    assert "no longer permitted" in stored["report"]["error"]
    assert stored["report"]["error_code"] is None  # a failure without a declared code
    job = store.documents.get("run_jobs", verification_id)
    assert job["status"] == "failed"


@pytest.mark.asyncio
async def test_service_reports_the_error_code_of_an_expired_legacy_identity(monkeypatch, tmp_path):
    """A sandbox run submitted before the #206 upgrade fails with the stable code (#230)."""
    from orchestrate.server.credential_revision import LEGACY_EXPIRED_CODE, LegacyCredentialRevisionExpired

    store = SandboxStore(tmp_path)

    async def failing_run_sandbox(*args, **kwargs):
        raise AssertionError("run_sandbox must not run after the legacy window")

    def expired(identity, created_at=None):
        raise LegacyCredentialRevisionExpired()

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", failing_run_sandbox)
    monkeypatch.setattr("orchestrate.server.durable_api.validate_frozen_identity", expired)
    service = SandboxService(lambda **kwargs: None, store)
    verification_id = await service.start(_psop(), [], identity={"sub": "admin"})

    await service.wait(verification_id)

    stored = store.load_report(verification_id)
    assert stored["status"] == "failed"
    assert stored["report"]["error"].startswith(LEGACY_EXPIRED_CODE + ":")
    assert stored["report"]["error_code"] == LEGACY_EXPIRED_CODE
    assert service.report(verification_id)["report"]["error_code"] == LEGACY_EXPIRED_CODE


@pytest.mark.asyncio
async def test_service_respects_pre_dispatch_cancellation_on_completion(monkeypatch, tmp_path):
    store = SandboxStore(tmp_path)
    release = asyncio.Event()
    started = asyncio.Event()

    async def waiting_run_sandbox(*args, **kwargs):
        started.set()
        await release.wait()
        return _sandbox_report(kwargs["verification_id"])

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", waiting_run_sandbox)
    service = SandboxService(lambda **kwargs: None, store)
    verification_id = await service.start(_psop(), [], principal="tester")
    await started.wait()
    await asyncio.sleep(0.05)  # let the run reach its waiting state
    # A pre-dispatch cancel fences the job; normal completion must not republish.
    service.jobs.cancel(verification_id, "tester")
    release.set()

    await service.wait(verification_id)

    job = store.documents.get("run_jobs", verification_id)
    assert job["status"] == "cancelled"
    assert store.load_report(verification_id) is None


@pytest.mark.asyncio
async def test_service_report_is_dropped_when_lease_expires_before_finish(monkeypatch, tmp_path):
    store = SandboxStore(tmp_path)
    offset = {"value": 0.0}
    real_now = FileDocuments.now
    monkeypatch.setattr(
        FileDocuments, "now", lambda self: real_now(self) + offset["value"]
    )

    async def run_and_stall(psop, agent_cards, control_point, *, verification_id, **kwargs):
        offset["value"] = 3600.0  # lease expires while the run is in flight
        return _sandbox_report(verification_id)

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", run_and_stall)
    service = SandboxService(lambda **kwargs: None, store)
    verification_id = await service.start(_psop(), [])

    await service.wait(verification_id)

    job = store.documents.get("run_jobs", verification_id)
    assert job["status"] == "running"  # finish refused: the fence no longer belongs to us
    assert store.load_report(verification_id) is None


@pytest.mark.asyncio
async def test_cancel_and_delete_removes_standalone_reports(tmp_path):
    store = SandboxStore(tmp_path)
    service = SandboxService(lambda **kwargs: None, store)
    store.save_report(_sandbox_report("legacy-1"), [])

    assert await service.cancel_and_delete("legacy-1") is True
    assert store.load_report("legacy-1") is None
    assert await service.cancel_and_delete("legacy-1") is False


@pytest.mark.asyncio
async def test_status_and_listing_fall_back_to_stored_reports(tmp_path):
    store = SandboxStore(tmp_path)
    service = SandboxService(lambda **kwargs: None, store)
    store.save_report(_sandbox_report("stored-1"), [])

    status = service.status("stored-1")
    assert status == {
        "verification_id": "stored-1",
        "status": "completed",
        "verdict": "pass",
    }
    assert service.report("stored-1")["report"]["verdict"] == "pass"
    assert [item["verification_id"] for item in service.list_reports()] == ["stored-1"]

    # A deletion_requested job stays hidden even though its document remains.
    store.documents.save(
        "run_jobs",
        "hidden-1",
        {"job_id": "hidden-1", "principal": "p", "deletion_requested": True},
    )
    assert service.status("hidden-1") is None

    assert service.status("ghost") is None
    assert service.report("ghost") is None


@pytest.mark.asyncio
async def test_scheduler_requeues_persisted_jobs(monkeypatch, tmp_path):
    store = SandboxStore(tmp_path)
    captured = {}

    async def fake_run_sandbox(psop, agent_cards, control_point, *, verification_id, **kwargs):
        captured["verification_id"] = verification_id
        captured["scenario"] = kwargs.get("scenario")
        return _sandbox_report(verification_id)

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", fake_run_sandbox)
    service = SandboxService(lambda **kwargs: None, store)
    job = service.jobs.submit("sandbox", _sandbox_request(), "tester")
    service.start_scheduler()

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5
    while store.load_report(job["job_id"]) is None and loop.time() < deadline:
        await asyncio.sleep(0.05)
    await service.aclose()

    assert captured["verification_id"] == job["job_id"]
    assert captured["scenario"] == StubScenario.SUCCESS
    assert service.status(job["job_id"])["status"] == "completed"


@pytest.mark.asyncio
async def test_scheduler_marks_orphaned_runs_for_reconciliation(tmp_path):
    store = SandboxStore(tmp_path)
    service = SandboxService(lambda **kwargs: None, store)
    job = service.jobs.submit("sandbox", _sandbox_request(), "tester")
    with store.documents.transaction():
        current = store.documents.get("run_jobs", job["job_id"])
        current.update(
            status="preparing",
            owner="instance-a",
            fence=1,
            lease_until=store.documents.now() - 1,
        )
        store.documents.save("run_jobs", job["job_id"], current)

    service.start_scheduler()

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5
    job_doc = store.documents.get("run_jobs", job["job_id"])
    while job_doc["status"] != "reconciliation_required" and loop.time() < deadline:
        await asyncio.sleep(0.05)
        job_doc = store.documents.get("run_jobs", job["job_id"])
    await service.aclose()

    assert job_doc["status"] == "reconciliation_required"


@pytest.mark.asyncio
async def test_scheduler_survives_listing_failures(monkeypatch, tmp_path):
    def broken_list(self, principal=None, kind=None):
        raise RuntimeError("documents unavailable")

    monkeypatch.setattr(JobRepository, "list", broken_list)
    service = SandboxService(lambda **kwargs: None, SandboxStore(tmp_path))

    service.start_scheduler()
    await asyncio.sleep(0.2)
    assert not service._scheduler.done()

    await service.aclose()


@pytest.mark.asyncio
async def test_service_completes_real_stub_run_with_default_control_point(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "orchestrate.server.durable_api.validate_frozen_identity", lambda identity, created_at=None: True
    )
    store = SandboxStore(tmp_path)
    service = SandboxService(
        lambda **kwargs: SandboxControlPoint(lang=kwargs.get("lang", "zh")),
        store,
    )

    verification_id = await service.start(
        _psop(),
        [_stub_card()],
        templates=[StubTemplate(response_text="stub ok")],
        identity={"sub": "admin"},
    )
    await service.wait(verification_id)

    stored = store.load_report(verification_id)
    assert stored["status"] == "completed"
    assert stored["report"]["verdict"] == "pass"
    assert stored["events"]
    status = service.status(verification_id)
    assert status["status"] == "completed"
    assert status["verdict"] == "pass"
    events = service.events(verification_id)
    assert any(event.get("type") == "start" for event in events)


@pytest.mark.asyncio
async def test_sandbox_control_point_answers_every_workflow_callback():
    control_point = SandboxControlPoint(
        orch_url="https://orch.test", ssl_verify=True, lang="zh"
    )

    task_content = await control_point.on_task(
        SimpleNamespace(step_name="step_1", instruction="diagnose")
    )
    assert "step_1" in task_content.parts[0].text

    self_result = await control_point.on_self_task(SimpleNamespace(step_name="merge"))
    assert self_result.success is True
    assert self_result.outputs

    route = await control_point.on_route(SimpleNamespace())
    assert route.allowed is True

    reply = await control_point.on_negotiation(SimpleNamespace())
    assert reply.content.parts
