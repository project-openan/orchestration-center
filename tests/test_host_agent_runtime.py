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

import json
from collections import OrderedDict
from string import Formatter
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, TaskState
from workflow_engine import MessageContent, StepType, StubWorkflowEngineClient, Task

from host_agent import i18n
from host_agent.adapters import DefaultEngineClientFactory, RegistryAgentCardProvider
from host_agent.center_dispatch import KEY_ENV, write_center_dispatch_proof
from host_agent.config import HostAgentConfig
from host_agent.execution import HostExecutionTracker
from host_agent.progress import HostProgressProjector
from host_agent.runtime import HostAgentExecutor, _host_projects_progress


def test_event_translations_have_matching_keys_and_parameters():
    def placeholders(language):
        return {
            key: {field for _, field, _, _ in Formatter().parse(template) if field}
            for key, template in i18n._messages(language).items()
        }

    english = placeholders("en")
    assert english["step_failed"] == {"step"}
    assert placeholders("zh") == english


def test_missing_locale_falls_back_without_interrupting_the_host(monkeypatch, tmp_path):
    locales = tmp_path / "locales"
    locales.mkdir()
    (locales / "en.json").write_text('{"step_failed":"Failed: {step}"}', encoding="utf-8")
    monkeypatch.setattr(i18n, "files", lambda package: tmp_path)
    i18n._messages.cache_clear()
    try:
        assert i18n.event_summary("step_failed", {"step": "s1"}, "zh") == "Failed: s1"
        assert i18n.event_summary("custom-{event}", {}, "zh") == "custom-{event}"
    finally:
        i18n._messages.cache_clear()


def test_step_failure_localizes_the_summary_only():
    executor = _executor()
    event = {"type": "step_failed", "data": {"step": "worker-{1}", "error": "bad output"}}
    context = _context()
    english = executor._event_to_task_update(event, context, "en")
    chinese = executor._event_to_task_update(event, context, "zh")
    regional = executor._event_to_task_update(event, context, "zh-CN")

    assert english.status.message.parts[0].text == "Step failed: worker-{1}"
    assert chinese.status.message.parts[0].text != english.status.message.parts[0].text
    assert regional.status.message.parts[0].text == chinese.status.message.parts[0].text
    for update in (english, chinese, regional):
        assert update.status.state == TaskState.TASK_STATE_WORKING
        assert json.loads(update.metadata["__sdk_event__"]) == event


class _EventQueue:
    def __init__(self):
        self.events = []

    async def enqueue_event(self, event):
        self.events.append(event)


def _workflow():
    from workflow_engine import JumpCondition, Task, Workflow, WorkflowStep

    return Workflow(
        id="wf-1",
        name="baseline workflow",
        steps=[
            WorkflowStep(
                name="step_1",
                subtasks=[Task(agent="stub-agent", description="Run stub task")],
                next=[JumpCondition(step="endNode")],
            )
        ],
    )


def _executor():
    executor = HostAgentExecutor.__new__(HostAgentExecutor)
    executor._execution_reporter = None
    executor._seen_center_dispatches = OrderedDict()
    executor._execution_tracker = HostExecutionTracker()
    executor._config = HostAgentConfig(
        orchestration_url="https://orch.test",
        registry_url="https://registry.test",
    )
    executor._extension_lifecycle = None
    executor._workflow_repository = SimpleNamespace(
        get=AsyncMock(),
        find=AsyncMock(),
    )
    return executor


def test_center_dispatch_claim_survives_a_restart(tmp_path, monkeypatch):
    from host_agent.center_dispatch import CLAIMS_VARIABLE

    monkeypatch.setenv(CLAIMS_VARIABLE, str(tmp_path / "claims.json"))
    execution_id = str(uuid4())

    first = _executor()
    first._claim_center_dispatch(execution_id)

    restarted = _executor()
    with pytest.raises(ValueError, match="already received"):
        restarted._claim_center_dispatch(execution_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("proof", ["none", "tampered", "valid", "unsigned_snapshot"])
async def test_only_authenticated_center_dispatch_uses_center_history(monkeypatch, proof):
    executor = _executor()
    executor._execution_reporter = object()
    executor._workflow_repository.find.return_value = _workflow()
    executor._load_agent_cards = AsyncMock(return_value=[])
    executor._engine_client_factory = SimpleNamespace(create=lambda _: StubWorkflowEngineClient())
    executor._control_point_factory = lambda _: None
    context = _context_snapshot() if proof == "unsigned_snapshot" else _context()
    context.metadata["__orch_legacy_proxy__"] = True
    monkeypatch.setenv(KEY_ENV, "synthetic-center-test-key-32-bytes")
    if proof in {"tampered", "valid"}:
        write_center_dispatch_proof(context.metadata, execution_id=str(uuid4()), intent=context.get_user_input())
    if proof == "tampered":
        context.get_user_input = lambda: "modified intent"
    invocations = []

    async def execute_psop(**kwargs):
        invocations.append(kwargs)
        yield {"type": "complete", "data": {"status": "success"}}

    monkeypatch.setattr("host_agent.runtime.execute_psop", execute_psop)
    queue = _EventQueue()
    await executor.execute(context, queue)

    if proof == "unsigned_snapshot":
        assert not invocations
        assert queue.events[-1].status.state is TaskState.TASK_STATE_FAILED
        return
    assert len(invocations) == 1
    assert invocations[0].get("reporter") is (None if proof == "valid" else executor._execution_reporter)
    if proof == "valid":
        await executor.execute(context, _EventQueue())
        assert len(invocations) == 1


def _context(psop_id=None):
    metadata = {"__orch_psop_id__": psop_id} if psop_id else {}
    return SimpleNamespace(
        task_id="task-1",
        context_id="context-1",
        metadata=metadata,
        message=None,
        get_user_input=lambda: "run workflow",
    )


def _context_snapshot():
    snapshot = {
        "id": "wf-1",
        "name": "baseline workflow",
        "steps": [
            {
                "name": "step_1",
                "subtasks": [{"agent": "stub-agent", "description": "Run stub task"}],
                "next": [{"step": "endNode"}],
            }
        ],
    }
    return SimpleNamespace(
        task_id="task-1",
        context_id="context-1",
        metadata={"__orch_psop__": snapshot},
        message=None,
        get_user_input=lambda: "run workflow",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["binding_metadata", "raw_role"])
async def test_role_execution_remains_disabled_until_host_verification(mode):
    executor = _executor()
    context = _context_snapshot()
    if mode == "binding_metadata":
        context.metadata["__orch_binding__"] = "{}"
    else:
        context.metadata["__orch_psop__"]["steps"][0]["subtasks"][0]["binding"] = "role"
    executor._load_agent_cards = AsyncMock()
    queue = _EventQueue()
    await executor.execute(context, queue)
    executor._load_agent_cards.assert_not_awaited()
    errors = [event for event in queue.events if event.status.state == TaskState.TASK_STATE_FAILED]
    assert errors
    assert "ROLE_EXECUTION_NOT_ENABLED" in str(errors[-1])


def test_runtime_requires_a_control_point_factory():
    with pytest.raises(ValueError, match="control_point_factory is required"):
        HostAgentExecutor(
            config=HostAgentConfig(
                orchestration_url="https://orch.test",
                registry_url="https://registry.test",
            ),
            control_point_factory=None,
        )


@pytest.mark.asyncio
async def test_runtime_accepts_an_injected_control_point(monkeypatch):
    executor = _executor()

    class _InjectedControlPoint:
        async def on_task(self, request):
            return MessageContent.text("injected policy")

    executor._control_point_factory = _InjectedControlPoint
    assert isinstance(executor._control_point_factory, type)


@pytest.mark.asyncio
async def test_execute_uses_explicit_psop_id_and_wraps_sdk_events(monkeypatch):
    executor = _executor()
    queue = _EventQueue()
    loaded_ids = []

    async def get_psop(psop_id):
        loaded_ids.append(psop_id)
        workflow = _workflow()
        workflow.id = psop_id
        return workflow

    async def load_agent_cards():
        return [SimpleNamespace(name="stub-agent")]

    async def find_psop(intent):
        raise AssertionError("explicit psop_id must not trigger intent search")

    async def process_intent(intent):
        return intent

    monkeypatch.setattr(executor, "_process_intent", process_intent)
    executor._workflow_repository.get = get_psop
    executor._workflow_repository.find = find_psop
    monkeypatch.setattr(executor, "_load_agent_cards", load_agent_cards)

    executor._engine_client_factory = SimpleNamespace(
        create=lambda agent_cards: StubWorkflowEngineClient()
    )

    class _ExplicitControlPoint:
        def __init__(self, *args, **kwargs):
            pass

        async def on_task(self, request):
            return MessageContent.text("stub task content")

    executor._control_point_factory = _ExplicitControlPoint
    await executor.execute(_context("wf-explicit"), queue)

    assert loaded_ids == ["wf-explicit"]
    sdk_events = [json.loads(event.metadata["__sdk_event__"]) for event in queue.events if hasattr(event, "metadata") and "__sdk_event__" in event.metadata]
    assert [event["type"] for event in sdk_events][:2] == ["start", "step_start"]
    terminal = queue.events[-1]
    assert terminal.status.state in {TaskState.TASK_STATE_COMPLETED, TaskState.TASK_STATE_FAILED}
    assert queue.events[-1].status.state is TaskState.TASK_STATE_COMPLETED


@pytest.mark.asyncio
async def test_host_shuts_down_reporting_even_when_extension_cleanup_fails():
    executor = _executor()
    executor._extension_lifecycle = SimpleNamespace(aclose=AsyncMock(side_effect=RuntimeError("extension failed")))
    phases = []
    executor._execution_reporter = SimpleNamespace(
        close=lambda **kwargs: phases.append(kwargs) or False,
        wait_persisted=lambda timeout: phases.append(("persisted", timeout)) or True,
        wait_closed=lambda timeout: phases.append(("closed", timeout)) or False,
    )
    with pytest.raises(RuntimeError, match="extension failed"):
        await executor.aclose()
    assert phases == [
        {"persist_timeout": 7, "delivery_timeout": 3, "shutdown_timeout": 5},
        ("persisted", 0), ("closed", 0),
    ]


@pytest.mark.asyncio
async def test_selfloop_only_host_does_not_load_the_registry(monkeypatch):
    executor = _executor()
    executor._workflow_repository.find.return_value = {
        "id": "wf-local",
        "name": "Run locally",
        "steps": [{"name": "local", "type": "SelfLoop", "next": [{"step": "endNode"}],
                   "subtasks": [{"description": "Aggregate locally", "agent": "host"}]}],
    }
    executor._load_agent_cards = AsyncMock(side_effect=AssertionError("unexpected registry lookup"))
    executor._engine_client_factory = DefaultEngineClientFactory()
    executor._control_point_factory = lambda _: None

    async def run(**kwargs):
        assert not kwargs["engine_client"].agent_names
        yield {"type": "complete", "data": {"status": "success"}}

    monkeypatch.setattr("host_agent.runtime.execute_psop", run)
    queue = _EventQueue()
    await executor.execute(_context(), queue)
    executor._load_agent_cards.assert_not_awaited()
    assert queue.events[-1].status.state == TaskState.TASK_STATE_COMPLETED


@pytest.mark.asyncio
@pytest.mark.parametrize("duplicate", [False, True])
async def test_plain_host_passes_only_referenced_worker_cards_to_the_sdk(monkeypatch, duplicate):
    executor = _executor()
    executor._workflow_repository.find.return_value = {
        "id": "wf-filter",
        "name": "Filter dispatch cards",
        "steps": [
            {"name": "dispatch", "type": "AllSuccess",
             "subtasks": [{"description": "Run remote work", "agent": "worker"}],
             "next": [{"step": "local"}]},
            {"name": "local", "type": "SelfLoop",
             "subtasks": [{"description": "Aggregate locally", "agent": "host"}],
             "next": [{"step": "endNode"}]},
        ],
    }
    worker = AgentCard(name="worker", capabilities=AgentCapabilities(), supported_interfaces=[
        AgentInterface(url="https://worker.example/a2a", protocol_binding="HTTP+JSON"),
    ])
    from google.protobuf.json_format import MessageToDict

    cards = [
        {"name": "unrelated", "capabilities": "invalid protobuf"},
        {"name": "host", "capabilities": "invalid protobuf"},
        MessageToDict(worker),
    ]
    if duplicate:
        cards += [{"name": "worker", "capabilities": "invalid protobuf"}, {"name": "worker"}]
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"agentCards": cards}))
    create_http_client = httpx.AsyncClient
    monkeypatch.setattr(
        "httpx.AsyncClient",
        lambda **kwargs: create_http_client(transport=transport, **kwargs),
    )
    executor._agent_card_provider = RegistryAgentCardProvider("http://127.0.0.1:9999")
    executor._engine_client_factory = DefaultEngineClientFactory()
    executor._control_point_factory = lambda _: None
    dispatches = []

    async def run(**kwargs):
        dispatches.append(kwargs["engine_client"].agent_names)
        yield {"type": "complete", "data": {"status": "success"}}

    monkeypatch.setattr("host_agent.runtime.execute_psop", run)
    queue = _EventQueue()
    await executor.execute(_context(), queue)

    if duplicate:
        assert dispatches == []
        assert queue.events[-1].status.state == TaskState.TASK_STATE_FAILED
        failure = queue.events[-1].status.message.parts[0].text
        assert "Duplicate AgentCard name: worker" in failure and "ambiguous" in failure
        assert "Failed to parse AgentCard dict" in failure
        assert "supported_interfaces are required: worker" in failure
    else:
        assert dispatches == [["worker"]]
        assert queue.events[-1].status.state == TaskState.TASK_STATE_COMPLETED


async def _execute_sdk_sequence(monkeypatch, events):
    executor = _executor()
    queue = _EventQueue()

    async def load_cards():
        return [SimpleNamespace(name="stub-agent")]

    async def load_workflow(psop_id):
        workflow = _workflow()
        workflow.id = psop_id
        return workflow

    async def process_intent(intent):
        return intent

    async def run_sdk(**_kwargs):
        for event in events:
            yield event

    executor._workflow_repository.get = load_workflow
    executor._engine_client_factory = SimpleNamespace(create=lambda _: StubWorkflowEngineClient())
    monkeypatch.setattr(executor, "_process_intent", process_intent)
    monkeypatch.setattr(executor, "_load_agent_cards", load_cards)
    monkeypatch.setattr("host_agent.runtime.execute_psop", run_sdk)
    executor._control_point_factory = lambda _context: None

    await executor.execute(_context("wf-parallel"), queue)
    sdk_updates = [(json.loads(event.metadata["__sdk_event__"]), event.status.state)
                   for event in queue.events if "__sdk_event__" in event.metadata]
    return sdk_updates, queue.events[-1].status.state


@pytest.mark.asyncio
async def test_step_failure_keeps_a2a_open_for_parallel_sibling_results(monkeypatch):
    sdk_updates, final = await _execute_sdk_sequence(monkeypatch, [
        {"type": "error", "data": {"step": "failed", "error_code": "workflow.step_failed"}},
        {"type": "task_response", "data": {"step": "sibling", "status": "success"}},
        {"type": "error", "data": {"error": "Step execution failed"}},
    ])
    assert [(event["type"], state) for event, state in sdk_updates] == [
        ("step_failed", TaskState.TASK_STATE_WORKING),
        ("task_response", TaskState.TASK_STATE_WORKING),
        ("error", TaskState.TASK_STATE_FAILED),
    ]
    assert sdk_updates[1][0]["data"] == {"step": "sibling", "status": "success"}
    assert final == TaskState.TASK_STATE_FAILED


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [None, "invalid", [], {"error": "bad", "error_code": "workflow.step_failed"}])
async def test_error_without_a_step_remains_terminal(monkeypatch, data):
    updates, final = await _execute_sdk_sequence(monkeypatch, [{"type": "error", "data": data}])
    (event, state), = updates
    assert event["type"] == "error"
    assert event["data"] == (data if isinstance(data, dict) else {"error": "Invalid workflow error payload"})
    assert state == final == TaskState.TASK_STATE_FAILED


@pytest.mark.asyncio
async def test_only_step_failures_do_not_imply_success_on_eof(monkeypatch):
    updates, final = await _execute_sdk_sequence(monkeypatch, [
        {"type": "error", "data": {"step": name, "error_code": "workflow.step_failed"}}
        for name in ("city1", "city2")
    ])
    assert [event["type"] for event, _ in updates] == ["step_failed", "step_failed"]
    assert final == TaskState.TASK_STATE_FAILED


@pytest.mark.asyncio
async def test_sdk_events_remain_wrapped_through_stub_engine(monkeypatch):
    executor = _executor()
    queue = _EventQueue()
    stub_client = StubWorkflowEngineClient()

    async def find_psop(intent):
        return _workflow()

    async def load_agent_cards():
        return [SimpleNamespace(name="stub-agent")]

    async def process_intent(intent):
        return intent

    monkeypatch.setattr(executor, "_process_intent", process_intent)
    monkeypatch.setattr(executor, "_load_agent_cards", load_agent_cards)
    executor._workflow_repository.find = find_psop

    class _ExplicitControlPoint:
        def __init__(self, *args, **kwargs):
            pass

        async def on_task(self, request):
            return MessageContent.text("stub task content")

    executor._engine_client_factory = SimpleNamespace(create=lambda agent_cards: stub_client)
    executor._control_point_factory = _ExplicitControlPoint
    await executor.execute(_context(), queue)

    wrapped = [
        json.loads(event.metadata["__sdk_event__"])
        for event in queue.events
        if hasattr(event, "metadata") and "__sdk_event__" in event.metadata
    ]
    assert "step_start" in [event["type"] for event in wrapped]
    assert "step_complete" in [event["type"] for event in wrapped]


@pytest.mark.asyncio
async def test_execute_prefers_psop_snapshot_from_orchestration(monkeypatch):
    executor = _executor()
    queue = _EventQueue()

    async def fail_repository(*args, **kwargs):
        raise AssertionError("snapshot must not trigger workflow repository")

    async def load_agent_cards():
        return [SimpleNamespace(name="stub-agent")]

    async def process_intent(intent):
        return intent

    executor._workflow_repository.get = fail_repository
    executor._workflow_repository.find = fail_repository
    monkeypatch.setattr(executor, "_process_intent", process_intent)
    monkeypatch.setattr(executor, "_load_agent_cards", load_agent_cards)
    executor._engine_client_factory = SimpleNamespace(
        create=lambda agent_cards: StubWorkflowEngineClient()
    )

    class _ControlPoint:
        def __init__(self, *args, **kwargs):
            pass

        async def on_task(self, request):
            return MessageContent.text("stub task content")

    executor._control_point_factory = _ControlPoint
    context = _context_snapshot()
    monkeypatch.setenv(KEY_ENV, "synthetic-center-test-key-32-bytes")
    write_center_dispatch_proof(context.metadata, execution_id=str(uuid4()), intent=context.get_user_input())
    await executor.execute(context, queue)

    wrapped = [
        json.loads(event.metadata["__sdk_event__"])
        for event in queue.events
        if hasattr(event, "metadata") and "__sdk_event__" in event.metadata
    ]
    assert [event["type"] for event in wrapped][:2] == ["start", "step_start"]


def test_event_update_preserves_raw_sdk_event():
    executor = _executor()
    context = SimpleNamespace(task_id="task-1", context_id="context-1")
    raw = {"type": "task_status_changed", "data": {"status": "success"}}

    update = executor._event_to_task_update(raw, context, "zh")

    assert json.loads(update.metadata["__sdk_event__"]) == raw
    assert update.status.state is TaskState.TASK_STATE_WORKING


def test_close_event_does_not_mark_task_terminal():
    executor = _executor()
    context = SimpleNamespace(task_id="task-1", context_id="context-1")

    update = executor._event_to_task_update({"type": "close", "data": {}}, context, "en")

    assert update.status.state is TaskState.TASK_STATE_WORKING


# ===========================================================================
# Lifecycle, cancellation, dispatch-claim window, and workflow-host/revision
# guards that the execution happy paths do not reach.
# ===========================================================================

import asyncio  # noqa: E402
import time  # noqa: E402

from host_agent.dispatch_proof import (  # noqa: E402
    CLOCK_SKEW_SECONDS,
    MAX_AGE_SECONDS,
    PSOP_REVISION_KEY,
)


class _RecordingReporter:
    instances = []

    def __init__(self, endpoint, token, source, spool):
        self.endpoint = endpoint
        self.token = token
        self.source = source
        self.spool = spool
        self.closed = False
        _RecordingReporter.instances.append(self)

    def close(self):
        self.closed = True


class _Lifecycle:
    def __init__(self):
        self.started = False
        self.aclose_calls = 0
        self.stop_requested = False

    async def start(self):
        self.started = True

    async def aclose(self):
        self.aclose_calls += 1

    def request_stop(self):
        self.stop_requested = True


def test_start_installs_execution_reporter_from_environment(monkeypatch, tmp_path):
    executor = _executor()
    monkeypatch.setenv("OPENAN_CENTER_EVENTS_URL", "https://center.test/events")
    monkeypatch.setenv("OPENAN_EXECUTION_TOKEN", "t" * 40)
    monkeypatch.setenv("OPENAN_EXECUTION_SOURCE", "urn:openan:host:test")
    monkeypatch.setenv("OPENAN_EXECUTION_SPOOL", str(tmp_path / "spool"))
    monkeypatch.setattr("workflow_engine.observation.ExecutionReporter", _RecordingReporter)

    assert executor._execution_reporter is None
    asyncio.run(executor.start())

    reporter = _RecordingReporter.instances[-1]
    assert executor._execution_reporter is reporter
    assert reporter.endpoint == "https://center.test/events"


def test_start_survives_reporter_construction_failure(monkeypatch, tmp_path):
    executor = _executor()
    lifecycle = _Lifecycle()
    executor._extension_lifecycle = lifecycle
    monkeypatch.setenv("OPENAN_CENTER_EVENTS_URL", "https://center.test/events")
    monkeypatch.setenv("OPENAN_EXECUTION_TOKEN", "t" * 40)
    monkeypatch.setenv("OPENAN_EXECUTION_SOURCE", "urn:openan:host:test")
    monkeypatch.setenv("OPENAN_EXECUTION_SPOOL", str(tmp_path / "spool"))

    def broken_reporter(*args, **kwargs):
        raise ValueError("spool directory unavailable")

    monkeypatch.setattr("workflow_engine.observation.ExecutionReporter", broken_reporter)

    asyncio.run(executor.start())

    # Reporting is bypassable: a broken reporter must degrade, not kill startup.
    assert executor._execution_reporter is None
    assert lifecycle.started is True


def test_start_survives_a_missing_observation_module(monkeypatch, tmp_path):
    import workflow_engine.observation as observation_module

    executor = _executor()
    monkeypatch.setenv("OPENAN_CENTER_EVENTS_URL", "https://center.test/events")
    monkeypatch.setenv("OPENAN_EXECUTION_TOKEN", "t" * 40)
    monkeypatch.setenv("OPENAN_EXECUTION_SOURCE", "urn:openan:host:test")
    monkeypatch.setenv("OPENAN_EXECUTION_SPOOL", str(tmp_path / "spool"))
    monkeypatch.delattr(observation_module, "ExecutionReporter")

    asyncio.run(executor.start())

    assert executor._execution_reporter is None


def test_start_starts_extension_lifecycle():
    executor = _executor()
    lifecycle = _Lifecycle()
    executor._extension_lifecycle = lifecycle

    asyncio.run(executor.start())

    assert lifecycle.started is True


def test_aclose_closes_extension_lifecycle_and_reporter():
    executor = _executor()
    lifecycle = _Lifecycle()
    executor._extension_lifecycle = lifecycle
    executor._execution_reporter = _RecordingReporter(
        "https://center.test/events", "t" * 40, "urn:openan:host:test", "spool")

    asyncio.run(executor.aclose())

    assert lifecycle.aclose_calls == 1
    assert executor._execution_reporter.closed is True


def test_shutdown_requests_extension_stop():
    executor = _executor()
    lifecycle = _Lifecycle()
    executor._extension_lifecycle = lifecycle

    executor.shutdown()

    assert lifecycle.stop_requested is True


@pytest.mark.asyncio
async def test_cancelled_execution_enqueues_no_error_event(monkeypatch):
    executor = _executor()
    queue = _EventQueue()

    async def cancelled(intent):
        raise asyncio.CancelledError()

    monkeypatch.setattr(executor, "_process_intent", cancelled)
    await executor.execute(_context(), queue)

    # A cancelled task must not be reported as a workflow failure.
    assert len(queue.events) == 1
    assert queue.events[0].status.state == TaskState.TASK_STATE_WORKING


@pytest.mark.asyncio
async def test_invalid_explicit_psop_id_fails_the_task():
    executor = _executor()
    queue = _EventQueue()
    context = _context()
    context.metadata = {"__orch_psop_id__": "   "}

    await executor.execute(context, queue)

    failed = queue.events[-1]
    assert failed.status.state is TaskState.TASK_STATE_FAILED
    assert "Explicit PSOP ID must be a non-empty string" in str(failed.status.message)


@pytest.mark.asyncio
async def test_agent_card_refresh_failure_is_forwarded_for_plain_dispatch(monkeypatch):
    executor = _executor()
    queue = _EventQueue()
    monkeypatch.setattr(executor, "_load_agent_cards",
                        AsyncMock(side_effect=RuntimeError("registry down")))

    await executor.execute(_context_snapshot(), queue)

    failed = queue.events[-1]
    assert failed.status.state is TaskState.TASK_STATE_FAILED
    assert "registry down" in str(failed.status.message)


def test_orchestration_metadata_ignores_unparsable_message_metadata():
    executor = _executor()
    context = SimpleNamespace(
        metadata={"__orch_psop_id__": "wf-1"},
        message=SimpleNamespace(metadata=object()),
    )

    assert executor._orchestration_metadata(context) == {"__orch_psop_id__": "wf-1"}


def test_claim_store_outage_falls_back_to_in_process_window(monkeypatch):
    executor = _executor()

    def broken_claim(execution_id):
        raise OSError("claim store unavailable")

    monkeypatch.setattr("host_agent.runtime.claim_execution", broken_claim)
    executor._claim_center_dispatch("dispatch-1")

    with pytest.raises(ValueError, match="already received"):
        executor._claim_center_dispatch("dispatch-1")


def test_expired_center_dispatches_are_pruned(monkeypatch):
    executor = _executor()
    monkeypatch.setattr("host_agent.runtime.claim_execution", lambda execution_id: None)
    stale_time = time.monotonic() - MAX_AGE_SECONDS - CLOCK_SKEW_SECONDS - 5
    executor._seen_center_dispatches = OrderedDict([("stale-dispatch", stale_time)])

    executor._claim_center_dispatch("fresh-dispatch")

    assert "stale-dispatch" not in executor._seen_center_dispatches
    assert "fresh-dispatch" in executor._seen_center_dispatches


def _host_workflow(host):
    return {
        "id": "wf-host-test",
        "name": "host test",
        "workflow_host": host,
        "steps": [
            {
                "name": "step_1",
                "subtasks": [{"agent": "stub-agent", "description": "Run stub task"}],
                "next": [{"step": "endNode"}],
            }
        ],
    }


def test_validate_workflow_host_rejects_a_foreign_host():
    executor = _executor()
    executor._host_name = "expected-host"

    with pytest.raises(ValueError, match="declared for host"):
        executor._validate_workflow_host(_host_workflow("foreign-host"))


def test_validate_workflow_host_accepts_the_declared_host():
    executor = _executor()
    executor._host_name = "expected-host"

    executor._validate_workflow_host(_host_workflow("expected-host"))


@pytest.mark.asyncio
async def test_explicit_revision_requires_a_psop_id_and_digest():
    executor = _executor()
    context = _context()
    context.metadata = {PSOP_REVISION_KEY: "nothex"}

    with pytest.raises(ValueError, match="Explicit PSOP revision requires"):
        await executor._resolve_workflow(context, "run workflow")


@pytest.mark.asyncio
async def test_loaded_revision_mismatch_is_rejected():
    executor = _executor()
    executor._workflow_repository.get = AsyncMock(return_value={"id": "wf-explicit"})
    context = _context("wf-explicit")
    context.metadata[PSOP_REVISION_KEY] = "a" * 64

    with pytest.raises(ValueError, match="revision does not match"):
        await executor._resolve_workflow(context, "run workflow")
    executor._workflow_repository.get.assert_awaited_once_with(
        "wf-explicit", revision="a" * 64)


@pytest.mark.asyncio
async def test_host_resolved_dispatch_emits_psop_progress_snapshots(monkeypatch):
    """A raw-intent dispatch gets live snapshots from the Host that resolved the PSOP."""
    executor = _executor()
    queue = _EventQueue()
    workflow = _workflow()
    workflow.steps[0].step_type = StepType.ANY_SUCCESS
    workflow.steps[0].subtasks.append(Task(agent="second-agent", description="Run second stub task"))
    raw_events = [
        {"type": "start", "data": {"workflow": "baseline workflow", "steps": 1, "execution_id": "exec-1"}},
        {"type": "task_request", "data": {"step": "step_1", "subtask_index": 0, "agent": "stub-agent"}},
        {"type": "task_status_changed", "data": {"step": "step_1", "subtask_index": 0, "status": "success"}},
        {"type": "task_request", "data": {"step": "step_1", "subtask_index": 1, "agent": "second-agent"}},
        {"type": "task_status_changed", "data": {"step": "step_1", "subtask_index": 1, "status": "cancelled"}},
        {"type": "complete", "data": {}},
    ]

    async def run_sdk(**kwargs):
        transform = kwargs["on_event"]
        for event in raw_events:
            transformed = transform(event)
            for item in transformed if isinstance(transformed, list) else [transformed]:
                yield item

    async def load_cards():
        return [SimpleNamespace(name="stub-agent"), SimpleNamespace(name="second-agent")]

    executor._workflow_repository.find.return_value = workflow
    executor._engine_client_factory = SimpleNamespace(create=lambda _: StubWorkflowEngineClient())
    executor._control_point_factory = lambda _: None
    monkeypatch.setattr(executor, "_process_intent", AsyncMock(side_effect=lambda intent: intent))
    monkeypatch.setattr(executor, "_load_agent_cards", load_cards)
    monkeypatch.setattr("host_agent.runtime.execute_psop", run_sdk)

    await executor.execute(_context(), queue)

    sdk_events = [
        json.loads(event.metadata["__sdk_event__"])
        for event in queue.events if "__sdk_event__" in event.metadata
    ]
    assert [event["type"] for event in sdk_events] == [
        "psop_update", "start",
        "psop_update", "task_request",
        "psop_update", "task_status_changed",
        "psop_update", "task_request",
        "psop_update", "task_status_changed",
        "complete",
    ]
    updates = [event["data"]["psop"] for event in sdk_events if event["type"] == "psop_update"]
    assert [
        [task["status"] for task in update["steps"][0]["subtasks"]]
        for update in updates
    ] == [
        ["pending", "pending"],
        ["running", "pending"],
        ["success", "pending"],
        ["success", "running"],
        ["success", "cancelled"],
    ]
    initial = updates[0]
    assert initial["id"] == "wf-1"
    assert initial["name"] == "baseline workflow"
    assert initial["steps"][0]["type"] == "AnySuccess"
    assert initial["steps"][0]["next"] == [{"step": "endNode", "condition": ""}]
    assert initial["steps"][0]["subtasks"][0] == {
        "agent": "stub-agent", "skill": "", "description": "Run stub task", "status": "pending",
    }


@pytest.mark.asyncio
async def test_center_supplied_snapshot_is_not_projected_twice_by_the_host(monkeypatch):
    executor = _executor()
    queue = _EventQueue()
    raw_events = [
        {"type": "start", "data": {"workflow": "baseline workflow", "steps": 1, "execution_id": "exec-1"}},
        {"type": "task_request", "data": {"step": "step_1", "subtask_index": 0, "agent": "stub-agent"}},
        {"type": "complete", "data": {}},
    ]

    async def run_sdk(**kwargs):
        transform = kwargs["on_event"]
        for event in raw_events:
            transformed = transform(event)
            for item in transformed if isinstance(transformed, list) else [transformed]:
                yield item

    executor._engine_client_factory = SimpleNamespace(create=lambda _: StubWorkflowEngineClient())
    executor._control_point_factory = lambda _: None
    monkeypatch.setattr(executor, "_load_agent_cards", AsyncMock(return_value=[SimpleNamespace(name="stub-agent")]))
    monkeypatch.setattr("host_agent.runtime.execute_psop", run_sdk)

    await executor.execute(_context_snapshot(), queue)

    sdk_events = [
        json.loads(event.metadata["__sdk_event__"])
        for event in queue.events if "__sdk_event__" in event.metadata
    ]
    assert [event["type"] for event in sdk_events] == ["start", "task_request", "complete"]


def test_progress_projector_marks_running_tasks_cancelled_and_skips_noop_events():
    projector = HostProgressProjector(_workflow())
    assert projector.observe({"type": "start", "data": {}})["data"]["psop"]["steps"][0]["subtasks"][0]["status"] == "pending"
    assert projector.observe({"type": "start", "data": {}}) is None
    assert projector.observe({"type": "task_request", "data": {"step": "step_1", "subtask_index": 0}})
    assert projector.observe({"type": "task_request", "data": {"step": "step_1", "subtask_index": 0}}) is None
    cancelled = projector.observe({"type": "cancelled", "data": {}})
    assert cancelled["data"]["psop"]["steps"][0]["subtasks"][0]["status"] == "cancelled"
    assert projector.observe({"type": "complete", "data": {}}) is None


def test_progress_projector_accepts_a_raw_workflow_mapping():
    projector = HostProgressProjector({
        "id": "wf-map",
        "name": "Mapped workflow",
        "description": "from a mapping",
        "workflow_host": "Host Agent",
        "steps": [
            {
                "name": "diagnose",
                "type": "AnySuccess",
                "layer": 2,
                "context_from": ["prepare"],
                "subtasks": [
                    {"agent": "worker", "skill": "diagnose", "description": "check", "status": "SUCCESS"},
                    {"agent": "backup", "status": "surprising"},
                    "not-a-task",
                ],
                "next": [{"step": "merge", "condition": "ok"}],
            },
            "not-a-step",
            {"name": "merge", "subtasks": [{"agent": "aggregator"}]},
        ],
    })
    update = projector.observe({"type": "start", "data": None})
    snapshot = update["data"]["psop"]
    assert snapshot["id"] == "wf-map"
    assert snapshot["name"] == "Mapped workflow"
    assert snapshot["workflow_host"] == "Host Agent"
    assert snapshot["steps"][0]["type"] == "AnySuccess"
    assert snapshot["steps"][0]["layer"] == 2
    assert snapshot["steps"][0]["context_from"] == ["prepare"]
    assert snapshot["steps"][0]["next"] == [{"step": "merge", "condition": "ok"}]
    assert snapshot["steps"][0]["subtasks"] == [
        {"agent": "worker", "skill": "diagnose", "description": "check", "status": "success"},
        {"agent": "backup", "skill": "", "description": "", "status": "pending"},
    ]
    assert snapshot["steps"][1] == {
        "name": "merge", "type": "AllSuccess", "subtasks": [
            {"agent": "aggregator", "skill": "", "description": "", "status": "pending"},
        ], "next": [], "layer": 0, "context_from": None,
    }
    assert projector.observe({"type": "task_request", "data": {"step": "missing", "subtask_index": 0}}) is None
    assert projector.observe({"type": "task_request", "data": {"step": "diagnose", "subtask_index": 9}}) is None


def test_progress_projector_serializes_objects_and_mapping_edges():
    workflow = SimpleNamespace(
        id="wf-object", name="Object workflow", description="from an object", workflow_host="host",
        steps=[SimpleNamespace(
            name="local", step_type=SimpleNamespace(value="SelfLoop"), layer=1, context_from=None,
            subtasks=[SimpleNamespace(
                agent="host", skill="aggregate", description="merge",
                status=SimpleNamespace(value="RUNNING"),
            )],
            next=[{"step": "endNode", "condition": "done"}],
        )],
    )
    snapshot = HostProgressProjector(workflow).observe({"type": "start", "data": {}})["data"]["psop"]
    assert snapshot["id"] == "wf-object"
    assert snapshot["steps"][0]["type"] == "SelfLoop"
    assert snapshot["steps"][0]["next"] == [{"step": "endNode", "condition": "done"}]
    assert snapshot["steps"][0]["subtasks"][0] == {
        "agent": "host", "skill": "aggregate", "description": "merge", "status": "running",
    }


def test_progress_projector_emits_independent_snapshots_and_handles_null_index():
    projector = HostProgressProjector(_workflow())
    initial = projector.observe({"type": "start", "data": {}})
    running = projector.observe({"type": "task_request", "data": {"step": "step_1", "subtask_index": None}})
    assert initial["data"]["psop"]["steps"][0]["subtasks"][0]["status"] == "pending"
    assert running["data"]["psop"]["steps"][0]["subtasks"][0]["status"] == "running"
    failed = projector.observe({"type": "error", "data": {"error": "terminal failure"}})
    assert failed["data"]["psop"]["steps"][0]["subtasks"][0]["status"] == "failed"
    assert projector.observe({"type": "complete", "data": {}}) is None


def test_progress_projector_keeps_branch_failure_running_and_normalizes_null_text():
    workflow = SimpleNamespace(
        id="wf-null", name=None, description=None, workflow_host=None,
        steps=[SimpleNamespace(
            name=None, step_type=None, layer=0, context_from=None,
            subtasks=[SimpleNamespace(agent=None, skill=None, description=None, status=None)],
            next=[{"step": None, "condition": None}],
        )],
    )
    projector = HostProgressProjector(workflow)
    first = projector.observe({"type": "complete", "data": None})
    assert first is not None
    snapshot = first["data"]["psop"]
    assert snapshot["name"] == "" and snapshot["description"] == ""
    assert snapshot["steps"][0]["name"] == ""
    assert snapshot["steps"][0]["next"] == [{"step": "", "condition": ""}]
    assert snapshot["steps"][0]["subtasks"][0] == {
        "agent": "", "skill": "", "description": "", "status": "pending",
    }
    branch_projector = HostProgressProjector(_workflow())
    branch_projector.observe({"type": "start", "data": {}})
    branch_projector.observe({"type": "task_request", "data": {"step": "step_1", "subtask_index": 0}})
    assert branch_projector.observe({
        "type": "error", "data": {"step": "step_1", "error_code": "workflow.step_failed"},
    }) is None


@pytest.mark.asyncio
async def test_real_execute_psop_flattens_the_host_projector_events():
    from workflow_engine import ControlPoint, execute_psop
    from workflow_engine.core.models import TaskResult, Workflow, WorkflowStep

    workflow = Workflow(
        id="wf-runner", name="Runner workflow",
        steps=[WorkflowStep(
            name="local", step_type=StepType.SELF_LOOP,
            subtasks=[Task(agent="host", description="run locally")], next=[],
        )],
    )
    projector = HostProgressProjector(workflow)

    reported_events = []
    reported_outcomes = []
    observation = SimpleNamespace(
        observe=lambda kind, data: reported_events.append(kind),
        finish=reported_outcomes.append,
    )
    reporter = SimpleNamespace(begin=lambda *args, **kwargs: observation)

    class LocalTasks(ControlPoint):
        async def on_self_task(self, request):
            return TaskResult(success=True, outputs=())

    def on_event(event):
        update = projector.observe(event)
        return [update, event] if update is not None else event

    events = [event async for event in execute_psop(
        psop=workflow, agent_cards=[], control_point=LocalTasks(), on_event=on_event, reporter=reporter,
    )]
    assert [event["type"] for event in events[:2]] == ["psop_update", "start"]
    updates = [event["data"]["psop"] for event in events if event["type"] == "psop_update"]
    assert [update["steps"][0]["subtasks"][0]["status"] for update in updates] == [
        "pending", "running", "success",
    ]
    assert events[-1]["type"] == "close"
    assert reported_events == [event["type"] for event in events if event["type"] != "psop_update"]
    assert reported_outcomes == ["succeeded"]


@pytest.mark.parametrize(
    "metadata, role_dispatch, expected",
    [
        ({}, False, True),
        ({"__orch_psop__": "{}"}, False, False),
        ({"__orch_psop_id__": "wf-1"}, False, False),
        ({"__orch_binding__": "{}"}, True, False),
        ({"__orch_psop__": "{}", "__orch_binding__": "{}"}, True, False),
    ],
)
def test_host_projection_is_limited_to_host_resolved_dispatch(metadata, role_dispatch, expected):
    assert _host_projects_progress(metadata, role_dispatch) is expected


def test_progress_projector_ignores_unknown_status_and_keeps_running():
    projector = HostProgressProjector(_workflow())
    projector.initial_event()
    projector.observe({"type": "task_request", "data": {"step": "step_1", "subtask_index": 0}})
    assert projector.observe({
        "type": "task_status_changed", "data": {"step": "step_1", "subtask_index": 0, "status": "skipped"},
    }) is None
    assert projector.observe({
        "type": "task_status_changed", "data": {"step": "step_1", "subtask_index": 0},
    }) is None
    assert projector.observe({"type": "cancelled", "data": {}})["data"]["psop"]["steps"][0]["subtasks"][0]["status"] == "cancelled"
