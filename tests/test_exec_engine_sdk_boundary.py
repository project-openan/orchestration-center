# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from workflow_engine import A2AStreamEvent

from orchestrate.core.model.psop import PSOP
from orchestrate.core.shared_handlers import SharedHandlers
from orchestrate.runtime.exec_engine import OrchestrationEngine


class _EmptyRetrieval:
    def retrieve_psop_by_intent_topn(self, intent, limit):
        del intent, limit
        return []


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_target", [False, True])
async def test_raw_registry_cards_are_scoped_to_the_selected_host(monkeypatch, bad_target):
    cards = [{"name": "unrelated", "capabilities": "invalid protobuf"},
             {"name": "fallback", "capabilities": "invalid protobuf"},
             {"name": "actual", "capabilities": {}, "supportedInterfaces": [
                 {"url": "https://host.example/a2a", "protocolBinding": "HTTP+JSON"},
             ]}]
    if bad_target:
        cards += [{"name": "actual"}, {"name": "actual", "capabilities": "invalid protobuf"}]
    monkeypatch.setattr("common.util.config_util.get_conf", lambda: {})
    client = _PublicWorkflowClient()
    owning = MagicMock(return_value=client)
    monkeypatch.setattr("orchestrate.runtime.exec_engine.WorkflowEngineClient.owning", owning)
    engine = OrchestrationEngine(cards, target_agent="fallback")
    psop = PSOP(name="Actual PSOP", workflow_host="actual", steps=[])
    events = [event async for event in engine.events("run actual", psop=psop)]
    if bad_target:
        owning.assert_not_called()
        assert events[-1]["data"]["code"] == "HOST_AGENT_AMBIGUOUS"
        error = events[-1]["data"]["error"]
        assert "ambiguous" in error
        assert "supported_interfaces are required: actual" in error
        assert "Failed to parse AgentCard dict" in error
    else:
        owning.assert_called_once()
        assert client.sent[0][0] == "actual"


def test_compatibility_dispatch_selects_the_registered_agent_by_name(monkeypatch):
    """The host is the agent the PSOP's SelfLoop tasks name; a center-only skill is not a marker."""
    worker = SimpleNamespace(name="Domain Worker", skills=[SimpleNamespace(id="diagnose", tags=[])])
    monkeypatch.setattr("common.util.config_util.get_conf", lambda: {})
    transport = MagicMock()
    monkeypatch.setattr("orchestrate.runtime.exec_engine.A2ATransport", transport)
    engine = OrchestrationEngine([worker], target_agent="Domain Worker", select_template=False)

    engine._get_engine_client("Domain Worker")

    transport.assert_called_once()
    assert transport.call_args.kwargs["agent_cards"] == [worker]


def test_psops_with_an_empty_id_do_not_share_task_ids():
    template = {
        "id": "", "name": "Legacy",
        "steps": [{"name": "local", "type": "SelfLoop", "subtasks": [
            {"agent": "Host Agent", "description": "Summarize", "skill": "summarize"},
        ]}],
    }
    first = PSOP.model_validate(template)
    second = PSOP.model_validate(template)
    assert first.steps[0].subtasks[0].task_id != second.steps[0].subtasks[0].task_id


def test_psop_workflow_host_prefers_the_declaration_over_selfloop_agents():
    psop = PSOP(name="Explicit Host", workflow_host="Approved Host", steps=[])
    assert psop.workflow_host_name() == "Approved Host"
    psop = PSOP.model_validate({
        "name": "Conflicting Host", "workflow_host": "Approved Host",
        "steps": [{"name": "local", "type": "SelfLoop", "subtasks": [
            {"agent": "Different Host", "description": "Summarize", "skill": "summarize"},
        ]}],
    })
    assert psop.workflow_host_name() == "Approved Host"


def test_psop_workflow_host_keeps_a_legacy_single_selfloop_agent():
    psop = PSOP.model_validate({
        "name": "Legacy",
        "steps": [{"name": "local", "type": "SelfLoop", "subtasks": [
            {"agent": "Host Agent", "description": "Summarize", "skill": "summarize"},
        ]}],
    })
    assert psop.workflow_host_name() == "Host Agent"


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [False, True])
async def test_same_name_hosts_require_an_unambiguous_organization(monkeypatch, reverse):
    cards = [
        SimpleNamespace(name="Host Agent", provider=SimpleNamespace(organization=org))
        for org in ("Org-A", "Org-B")
    ]
    if reverse:
        cards.reverse()
    config = {}
    monkeypatch.setattr("common.util.config_util.get_conf", lambda: config)
    engine = OrchestrationEngine(cards, select_template=False)
    events = [event async for event in engine.events("diagnose service")]
    assert events[-1]["data"]["code"] == "HOST_AGENT_AMBIGUOUS"

    config["workflow_host_agent_organization"] = "Org-B"
    engine = OrchestrationEngine(cards, select_template=False)
    assert engine._find_target_card().provider.organization == "Org-B"


class _PublicWorkflowClient:
    def __init__(self):
        self.sent = []
        self.closed = False

    async def stream_message(self, agent_name, content):
        self.sent.append((agent_name, content))
        yield A2AStreamEvent(
            event_type="status_update",
            task_id="task-1",
            context_id="context-1",
            task_state="TASK_STATE_WORKING",
            metadata={
                "__sdk_event__": json.dumps({
                    "type": "task_status_changed",
                    "data": {"status": "running"},
                })
            },
        )

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_orchestration_uses_public_workflow_stream_api(monkeypatch):
    client = _PublicWorkflowClient()
    engine = OrchestrationEngine.__new__(OrchestrationEngine)
    engine._select_template = False
    engine.lang = "zh"
    engine._agent_cards = [SimpleNamespace(name="Host Agent")]
    engine._target_agent = "Host Agent"
    monkeypatch.setattr(SharedHandlers, "retrieval", lambda: _EmptyRetrieval())
    monkeypatch.setattr(engine, "_get_engine_client", lambda target=None: client)

    events = [event async for event in engine.events("diagnose service")]

    assert any(
        event == {"type": "task_status_changed", "data": {"status": "running"}}
        for event in events
    )
    assert events
    assert any(event["type"] == "start" and event["data"].get("target_agent") == "Host Agent"
               for event in events)
    assert client.sent[0][0] == "Host Agent"
    assert client.sent[0][1].parts[0].text == "diagnose service"
    assert client.closed


@pytest.mark.asyncio
async def test_orchestration_reports_terminal_cancellation_without_sdk_metadata(monkeypatch):
    class _CancelledClient(_PublicWorkflowClient):
        async def stream_message(self, agent_name, content):
            yield A2AStreamEvent(
                event_type="status_update",
                task_id="task-1",
                context_id="context-1",
                task_state="TASK_STATE_CANCELED",
                metadata={},
            )

    engine = OrchestrationEngine.__new__(OrchestrationEngine)
    engine._select_template = False
    engine.lang = "zh"
    engine._target_agent = "Host Agent"
    monkeypatch.setattr(SharedHandlers, "retrieval", lambda: _EmptyRetrieval())
    monkeypatch.setattr(engine, "_get_engine_client", lambda target=None: _CancelledClient())

    events = [event async for event in engine.events("diagnose service")]
    assert events[-1]["type"] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize(("terminal", "task_state", "last_status", "final_status"), [
    ("cancelled", "TASK_STATE_CANCELED", "running", "cancelled"),
    ("error", "TASK_STATE_FAILED", "running", "failed"),
    ("error", "TASK_STATE_FAILED", "failed", "failed"),
])
async def test_host_snapshot_is_finalized_before_terminal_event(
    monkeypatch, terminal, task_state, last_status, final_status,
):
    snapshot = {
        "id": "host-workflow",
        "revision": "host-revision",
        "steps": [{"name": "s", "subtasks": [
            {"status": last_status}, {"status": "success"}, {"status": "pending"},
        ]}],
    }
    original = {"type": "psop_update", "data": {"psop": snapshot}}
    branch_failure = {"type": "step_failed", "data": {"step": "other"}}

    class _HostClient(_PublicWorkflowClient):
        async def stream_message(self, agent_name, content):
            for event in (original, branch_failure):
                yield A2AStreamEvent(
                    event_type="status_update",
                    task_state="TASK_STATE_WORKING",
                    metadata={"__sdk_event__": json.dumps(event)},
                )
            yield A2AStreamEvent(
                event_type="task",
                task_state=task_state,
                metadata=({"__sdk_event__": json.dumps({
                    "type": "error", "data": {"error": "Host execution failed"},
                })} if terminal == "error" else {}),
            )

    engine = OrchestrationEngine.__new__(OrchestrationEngine)
    engine._select_template = False
    engine.lang = "zh"
    engine._target_agent = "Host Agent"
    monkeypatch.setattr(engine, "_get_engine_client", lambda target=None: _HostClient())

    events = [event async for event in engine.events("diagnose service")]

    assert events[1:3] == [original, branch_failure]
    assert events[-1]["type"] == terminal
    updates = [event["data"]["psop"] for event in events if event["type"] == "psop_update"]
    assert len(updates) == (2 if last_status != final_status else 1)
    assert [task["status"] for task in updates[-1]["steps"][0]["subtasks"]] == [
        final_status, "success", "pending",
    ]
    assert updates[-1]["revision"] == "host-revision"
    assert updates[0]["steps"][0]["subtasks"][0]["status"] == last_status
    if last_status != final_status:
        assert events[-2]["type"] == "psop_update"


@pytest.mark.asyncio
async def test_orchestration_reports_a2a_completion_without_sdk_metadata(monkeypatch):
    class _CompletedClient(_PublicWorkflowClient):
        async def stream_message(self, agent_name, content):
            yield A2AStreamEvent(
                event_type="status_update",
                task_id="task-1",
                context_id="context-1",
                task_state="TASK_STATE_COMPLETED",
                metadata={},
            )

    engine = OrchestrationEngine.__new__(OrchestrationEngine)
    engine._select_template = False
    engine.lang = "zh"
    engine._target_agent = "Host Agent"
    engine._select_template = False
    monkeypatch.setattr(SharedHandlers, "retrieval", lambda: _EmptyRetrieval())
    monkeypatch.setattr(engine, "_get_engine_client", lambda target=None: _CompletedClient())

    events = [event async for event in engine.events("diagnose service")]
    assert events[-1]["type"] == "complete"
    assert all(event["type"] != "error" for event in events)


@pytest.mark.asyncio
async def test_dispatch_survives_a_broken_reporting_proof(monkeypatch):
    from uuid import uuid4

    class _CompletedClient(_PublicWorkflowClient):
        async def stream_message(self, agent_name, content):
            yield A2AStreamEvent(
                event_type="status_update",
                task_id="task-1",
                context_id="context-1",
                task_state="TASK_STATE_COMPLETED",
                metadata={},
            )

    engine = OrchestrationEngine.__new__(OrchestrationEngine)
    engine.lang = "zh"
    engine._target_agent = "Host Agent"
    engine._select_template = False
    monkeypatch.setattr(SharedHandlers, "retrieval", lambda: _EmptyRetrieval())
    monkeypatch.setattr(engine, "_get_engine_client", lambda target=None: _CompletedClient())
    # A too-short reporting key makes the proof signer raise; the run must still dispatch.
    monkeypatch.setenv("OPENAN_CENTER_DISPATCH_KEY", "too-short")

    events = [event async for event in engine.events("diagnose service", execution_id=str(uuid4()))]
    assert events[-1]["type"] == "complete"
    assert all(event["type"] != "error" for event in events)


def test_orchestration_does_not_load_sample_credentials_implicitly(monkeypatch):
    monkeypatch.delenv("ORCH_AGENT_CREDENTIALS_FILE", raising=False)
    monkeypatch.setattr("common.util.config_util.get_conf", lambda: {})
    engine = OrchestrationEngine([], target_agent="Host Agent")
    assert engine._cred_path is None
    assert engine._ssl_verify is True


# ===========================================================================
# SDK boundary hardening: credentials wiring, host resolution failures,
# role-dispatch defense in depth, and malformed transport streams.
# ===========================================================================

from pydantic import ValidationError  # noqa: E402
from pydantic_core import InitErrorDetails  # noqa: E402

from orchestrate.core.catalog_gate import has_role_tasks  # noqa: E402
from orchestrate.persistence.errors import RoleReferenceError  # noqa: E402
from orchestrate.runtime.instance_projection import ResolutionError  # noqa: E402


def _role_psop():
    return PSOP.model_validate({
        "id": "role-flow", "name": "Role Flow", "catalog_version": "catalog-1",
        "steps": [{"name": "s1", "subtasks": [
            {"agent": "worker", "description": "diagnose", "skill": "diagnose",
             "binding": "role", "role_version": "1"},
        ]}],
    })


def _fake_resolution_snapshot(psop_model):
    """Minimal execution-plan snapshot with the fields the dispatch path reads."""
    binding = SimpleNamespace(
        task_id="t1", model_dump=lambda mode=None: {"task_id": "t1"},
    )
    scope = SimpleNamespace(tenant="t", site="s", business_object="b")
    return SimpleNamespace(
        execution_id="exec-1",
        catalog_version="catalog-1",
        config_version="config-1",
        policy_version="policy-1",
        bindings=[binding],
        cards=[SimpleNamespace(fingerprint="fp-1", instance_id="inst-1")],
        template_fingerprint="template-fp",
        fingerprint="snapshot-fp",
        context=SimpleNamespace(scope=scope),
        model_dump=lambda mode=None: {"snapshot": True},
        execution_psop=psop_model,
    )


def _bare_engine(monkeypatch, cards=None):
    engine = OrchestrationEngine.__new__(OrchestrationEngine)
    engine._select_template = False
    engine.lang = "zh"
    engine._agent_cards = cards if cards is not None else [SimpleNamespace(name="Host Agent")]
    engine._target_agent = "Host Agent"
    monkeypatch.setattr(SharedHandlers, "retrieval", lambda: _EmptyRetrieval())
    return engine


def test_configured_credentials_file_must_exist(monkeypatch, tmp_path):
    monkeypatch.setattr("common.util.config_util.get_conf", lambda: {})
    monkeypatch.setenv("ORCH_AGENT_CREDENTIALS_FILE", str(tmp_path / "never-exists.json"))

    with pytest.raises(ValueError, match="Configured agent credentials file does not exist"):
        OrchestrationEngine([], target_agent="Host Agent")


def test_relative_credentials_paths_resolve_against_the_project_root(monkeypatch):
    monkeypatch.setattr("common.util.config_util.get_conf", lambda: {})
    monkeypatch.setenv("ORCH_AGENT_CREDENTIALS_FILE", "tests/conftest.py")

    engine = OrchestrationEngine([], target_agent="Host Agent")

    assert Path(engine._cred_path).parts[-2:] == ("tests", "conftest.py")
    assert Path(engine._cred_path).is_absolute()


def test_empty_host_name_resolves_to_no_card_and_fails_dispatch(monkeypatch):
    monkeypatch.setattr(
        "common.util.config_util.get_conf",
        lambda: {"workflow_host_agent_name": ""},
    )
    engine = OrchestrationEngine([SimpleNamespace(name="Host Agent")])

    assert engine._find_target_card() is None
    with pytest.raises(ResolutionError, match="HOST_AGENT_NOT_FOUND"):
        engine._get_engine_client()


def test_unknown_host_agent_is_reported_as_resolution_error(monkeypatch):
    engine = _bare_engine(monkeypatch)
    engine._target_agent = "Ghost Host"

    with pytest.raises(ResolutionError, match="HOST_AGENT_NOT_FOUND"):
        engine._get_engine_client("Ghost Host")


@pytest.mark.asyncio
async def test_invalid_frozen_snapshot_yields_envelope_schema_error(monkeypatch):
    role_psop = _role_psop()
    assert has_role_tasks(role_psop)
    engine = _bare_engine(monkeypatch)

    invalid_snapshot = ValidationError.from_exception_data(
        "ResolutionSnapshot",
        [InitErrorDetails(type="missing", loc=("bindings",), input={})],
    )

    def broken_resolution(*args, **kwargs):
        raise invalid_snapshot

    monkeypatch.setattr(
        "orchestrate.runtime.exec_engine.resolve_execution_plan", broken_resolution
    )

    events = [event async for event in engine.events("diagnose", psop=role_psop)]

    assert events[-1]["type"] == "error"
    # DispatchValidationError carries its own wire code; the envelope-schema
    # rejection reason is preserved in the message.
    assert events[-1]["data"]["code"] == "INSTANCE_SNAPSHOT_MISMATCH"
    assert "Invalid frozen execution snapshot" in events[-1]["data"]["error"]


@pytest.mark.asyncio
async def test_role_reference_failure_yields_structured_error_event(monkeypatch):
    role_psop = _role_psop()
    engine = _bare_engine(monkeypatch)

    def failing_resolution(*args, **kwargs):
        raise RoleReferenceError("ROLE_INSTANCE_NOT_FOUND")

    monkeypatch.setattr(
        "orchestrate.runtime.exec_engine.resolve_execution_plan", failing_resolution
    )

    events = [event async for event in engine.events("diagnose", psop=role_psop)]

    assert events[-1]["type"] == "error"
    # The structured code prefix survives into the event payload.
    assert events[-1]["data"]["code"] == "ROLE_INSTANCE_NOT_FOUND"


@pytest.mark.asyncio
async def test_unresolved_role_workflows_never_reach_transport(monkeypatch):
    role_psop = _role_psop()
    engine = _bare_engine(monkeypatch)

    class _ForbiddenClient:
        async def stream_message(self, agent_name, content):
            raise AssertionError("unresolved role workflow must not reach transport")
            yield  # pragma: no cover

        async def close(self):
            pass

    monkeypatch.setattr(
        "orchestrate.runtime.exec_engine.resolve_execution_plan",
        lambda *args, **kwargs: _fake_resolution_snapshot(role_psop.model_copy(deep=True)),
    )
    monkeypatch.setattr(
        engine, "_get_engine_client", lambda target=None: _ForbiddenClient()
    )

    with pytest.raises(ValueError, match="ROLE_EXECUTION_NOT_ENABLED"):
        [event async for event in engine.events("diagnose", psop=role_psop)]


@pytest.mark.asyncio
async def test_dispatch_survives_a_failed_psop_revision(monkeypatch):
    client = _PublicWorkflowClient()
    engine = _bare_engine(monkeypatch)
    psop = PSOP.model_validate({
        "id": "plain-flow", "name": "Plain Flow",
        "steps": [{"name": "s1", "subtasks": [
            {"agent": "Host Agent", "description": "diagnose", "skill": "diagnose"},
        ]}],
    })
    monkeypatch.setattr(
        "orchestrate.runtime.exec_engine.psop_revision",
        lambda psop_model: (_ for _ in ()).throw(RuntimeError("revision store down")),
    )
    monkeypatch.setattr(engine, "_get_engine_client", lambda target=None: client)

    events = [event async for event in engine.events("diagnose", psop=psop)]

    assert all(event["type"] != "error" for event in events)
    metadata = client.sent[0][1].metadata
    # Dispatch proceeds without the revision key instead of failing the run.
    assert metadata["__orch_psop_id__"] == "plain-flow"
    assert metadata.get("__orch_psop__")
    assert "psop_revision" not in metadata
    assert client.closed


@pytest.mark.asyncio
async def test_dispatch_guard_freezes_the_outbound_envelope(monkeypatch):
    client = _PublicWorkflowClient()
    engine = _bare_engine(monkeypatch)
    psop = PSOP.model_validate({
        "id": "plain-flow", "name": "Plain Flow",
        "steps": [{"name": "s1", "subtasks": [
            {"agent": "Host Agent", "description": "diagnose", "skill": "diagnose"},
        ]}],
    })
    monkeypatch.setattr(engine, "_get_engine_client", lambda target=None: client)
    guard = AsyncMock()

    events = [event async for event in engine.events(
        "diagnose", psop=psop, dispatch_guard=guard)]

    assert events[0]["type"] == "start"
    guard.assert_awaited_once()
    envelope = guard.await_args.args[0]
    assert envelope["target_agent"] == "Host Agent"
    assert envelope["psop"]["id"] == "plain-flow"
    assert envelope["resolution_snapshot"] is None
    assert envelope["metadata"]["__orch_psop_id__"] == "plain-flow"


@pytest.mark.asyncio
async def test_transport_observer_receives_each_remote_task_update(monkeypatch):
    client = _PublicWorkflowClient()
    engine = _bare_engine(monkeypatch)
    monkeypatch.setattr(engine, "_get_engine_client", lambda target=None: client)
    observer = AsyncMock()

    events = [event async for event in engine.events(
        "diagnose", transport_observer=observer)]

    observer.assert_awaited_once_with({
        "task_id": "task-1",
        "context_id": "context-1",
        "task_state": "TASK_STATE_WORKING",
    })
    assert events


@pytest.mark.asyncio
async def test_undecodable_sdk_events_are_skipped(monkeypatch):
    class _GarbageClient(_PublicWorkflowClient):
        async def stream_message(self, agent_name, content):
            yield A2AStreamEvent(
                event_type="status_update",
                task_id="task-1",
                context_id="context-1",
                task_state="TASK_STATE_WORKING",
                metadata={"__sdk_event__": "{not json"},
            )
            yield A2AStreamEvent(
                event_type="status_update",
                task_id="task-1",
                context_id="context-1",
                task_state="TASK_STATE_COMPLETED",
                metadata={},
            )

    engine = _bare_engine(monkeypatch)
    monkeypatch.setattr(engine, "_get_engine_client", lambda target=None: _GarbageClient())

    events = [event async for event in engine.events("diagnose")]

    assert events[-1]["type"] == "complete"
    assert not any(event.get("type") == "{not json" for event in events)


@pytest.mark.asyncio
async def test_transport_failure_yields_unknown_outcome_error(monkeypatch):
    class _BrokenClient(_PublicWorkflowClient):
        async def stream_message(self, agent_name, content):
            raise RuntimeError("transport broke")
            yield  # pragma: no cover

    engine = _bare_engine(monkeypatch)
    monkeypatch.setattr(engine, "_get_engine_client", lambda target=None: _BrokenClient())

    events = [event async for event in engine.events("diagnose")]

    assert events[-1]["type"] == "error"
    assert events[-1]["data"]["error"] == "transport broke"
    assert events[-1]["data"]["dispatch_outcome"] == "unknown"


@pytest.mark.asyncio
async def test_host_agent_not_found_yields_error_event_during_stream(monkeypatch):
    engine = _bare_engine(monkeypatch)
    engine._target_agent = "Ghost Host"

    events = [event async for event in engine.events("diagnose")]

    assert events[-1]["type"] == "error"
    assert events[-1]["data"]["code"] == "HOST_AGENT_NOT_FOUND"


def test_psop_update_shaping_applies_known_and_unknown_statuses():
    engine = OrchestrationEngine.__new__(OrchestrationEngine)
    psop = PSOP.model_validate({
        "id": "plain-flow", "name": "Plain Flow",
        "created_at": "2026-01-01T00:00:00Z",
        "steps": [{"name": "s1", "subtasks": [
            {"agent": "Host Agent", "description": "diagnose", "skill": "diagnose"},
        ]}],
    })

    running = list(engine._shape_psop_update(
        {"type": "task_status_changed", "data": {"step": "s1", "subtask_index": 0, "status": "running"}},
        psop,
    ))
    assert running[0]["type"] == "psop_update"
    persisted = json.loads(json.dumps(running[0]))["data"]["psop"]
    assert persisted["created_at"] == "2026-01-01T00:00:00Z"
    assert persisted["steps"][0]["subtasks"][0]["status"] == "running"
    assert psop.steps[0].subtasks[0].status.value == "running"
    assert running[1]["data"]["step"] == "s1"

    unknown = list(engine._shape_psop_update(
        {"type": "task_status_changed", "data": {"step": "s1", "subtask_index": 0, "status": "bogus"}},
        psop,
    ))
    assert unknown and [e["type"] for e in unknown] == ["task_status_changed"]
    assert psop.steps[0].subtasks[0].status.value == "running"


def test_parallel_task_projection_keeps_siblings_isolated():
    engine = OrchestrationEngine.__new__(OrchestrationEngine)
    task = dict(agent="same", description="check", skill="check")
    psop = PSOP(name="parallel", steps=[dict(name="s", subtasks=[task, task])])

    def project(kind, index, **extra):
        event = dict(type=kind, data=dict(step="s", subtask_index=index, **extra))
        events = list(engine._shape_psop_update(event, psop))
        assert events[-1] == event
        return events

    for bad in (-1, True, "0", 2):
        assert len(project("task_request", bad)) == 1
    start = project("task_request", 1, taskId="java")
    assert len(start) == 2
    project("task_request", 0, task_id="python")
    project("task_status_changed", 1, status="CANCELLED")
    assert [t.status.value for t in psop.steps[0].subtasks] == ["running", "cancelled"]
    assert start[0]["data"]["psop"]["steps"][0]["subtasks"][0]["status"] == "pending"
    cancelled = list(engine._shape_psop_update({"type": "cancelled", "data": {}}, psop))
    assert [e["type"] for e in cancelled] == ["psop_update", "cancelled"]
    assert [task.status.value for task in psop.steps[0].subtasks] == ["cancelled", "cancelled"]
