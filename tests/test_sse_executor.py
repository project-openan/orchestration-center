# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0

"""Tests for sse_executor.dispatch_intent_sse.

Drives the async generator with a stub OrchestrationEngine, exercising:
- empty agent_cards -> error stream
- normal event flow (start, psop_update, generic)
- error event -> ExecutionStatus.FAILED
- engine exception -> error event in queue
- heartbeat timeout -> ': heartbeat' comment
- ExecutionRecord save in finally block
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import anyio
from starlette.responses import StreamingResponse

from orchestrate.server.sse_executor import dispatch_intent_sse


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

HOST = SimpleNamespace(name="test-host", skills=[SimpleNamespace(id="workflow-host", tags=[])])


class _StubEngine:
    """Minimal async iterator that yields pre-defined events."""

    def __init__(self, events=None, exc=None):
        self._events = events or []
        self._exc = exc

    async def events(self, intent, *, psop=None, resolution_request=None, execution_id=None):
        for evt in self._events:
            yield evt
        if self._exc:
            raise self._exc


def _collect_stream(response: StreamingResponse):
    """Drain a StreamingResponse's body iterator synchronously."""
    import asyncio as _aio

    async def _drain():
        chunks = []
        async for chunk in response.body_iterator:
            chunks.append(chunk)
        return chunks

    loop = _aio.new_event_loop()
    try:
        return loop.run_until_complete(_drain())
    finally:
        loop.close()


def _run_and_collect(coro):
    """Run an async coroutine and return the result."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ===========================================================================
# 1. Empty agent_cards -> error stream
# ===========================================================================

class TestEmptyAgentCards:
    def test_error_stream_returned(self):
        response = _run_and_collect(dispatch_intent_sse([], "test intent"))
        assert isinstance(response, StreamingResponse)
        chunks = _collect_stream(response)
        assert len(chunks) == 1
        data = json.loads(chunks[0].removeprefix("data: ").strip())
        assert data["type"] == "error"
        assert "No agent cards" in data["message"]


@pytest.mark.asyncio
async def test_dispatch_slot_is_held_until_stream_is_consumed():
    semaphore = anyio.Semaphore(1)
    first = await dispatch_intent_sse([], "first", semaphore=semaphore)
    with pytest.raises(anyio.WouldBlock):
        await dispatch_intent_sse([], "second", semaphore=semaphore)
    assert [chunk async for chunk in first.body_iterator]
    second = await dispatch_intent_sse([], "second", semaphore=semaphore)
    assert [chunk async for chunk in second.body_iterator]


@pytest.mark.asyncio
async def test_incomplete_stream_is_not_recorded_as_success():
    from orchestrate.core.model.execution_record import ExecutionStatus

    with patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=_StubEngine([{"type": "start", "data": {}}])):
        with patch("common.custom.HandlerRegistry") as registry, \
             patch("orchestrate.core.model.execution_record.ExecutionRecord") as record:
            registry.get_handler.return_value = MagicMock()
            record.return_value = MagicMock(execution_id="record-1")
            response = await dispatch_intent_sse([HOST], "intent", target_agent=HOST.name)
            assert [chunk async for chunk in response.body_iterator]
            assert record.call_args.kwargs["status"] == ExecutionStatus.FAILED


@pytest.mark.asyncio
async def test_recorded_events_are_bounded_and_note_truncation():
    events = [{"type": "progress", "data": {"index": index}} for index in range(5)]
    events.append({"type": "complete", "data": {}})
    with patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=_StubEngine(events)), \
         patch("orchestrate.server.sse_executor._RECORDED_EVENT_LIMIT", 3), \
         patch("common.custom.HandlerRegistry") as registry, \
         patch("orchestrate.core.model.execution_record.ExecutionRecord") as record:
        registry.get_handler.return_value = MagicMock()
        record.return_value = MagicMock(execution_id="record-2")
        response = await dispatch_intent_sse([HOST], "intent", target_agent=HOST.name)
        assert len([chunk async for chunk in response.body_iterator]) == 6
        saved_events = record.call_args.kwargs["events"]
        assert saved_events[0] == {"type": "events_truncated", "data": {"dropped": 3}}
        assert saved_events[-1]["type"] == "complete"


@pytest.mark.asyncio
async def test_disconnecting_backpressured_stream_closes_engine_and_records_stop():
    from orchestrate.core.model.execution_record import ExecutionStatus

    source_closed = asyncio.Event()
    produced = 0

    class EndlessEngine:
        async def events(self, intent, *, psop=None, resolution_request=None, execution_id=None):
            nonlocal produced
            try:
                while True:
                    produced += 1
                    yield {"type": "progress", "data": {"index": produced}}
            finally:
                source_closed.set()

    with patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=EndlessEngine()), \
         patch("common.custom.HandlerRegistry") as registry, \
         patch("orchestrate.core.model.execution_record.ExecutionRecord") as record:
        registry.get_handler.return_value = MagicMock()
        record.return_value = MagicMock(execution_id="record-disconnected")
        response = await dispatch_intent_sse([HOST], "intent", target_agent=HOST.name)
        await anext(response.body_iterator)
        await asyncio.sleep(0.01)
        assert produced <= 66, "a slow consumer must backpressure the engine"

        await response.body_iterator.aclose()

        assert source_closed.is_set()
        assert record.call_args.kwargs["status"] == ExecutionStatus.STOPPED


# ===========================================================================
# 2. Normal event flow
# ===========================================================================

class TestNormalFlow:
    def test_start_and_generic_event(self):
        events = [
            {"type": "start", "data": {"workflow_id": "wf-1", "workflow": "MyWF"}},
            {"type": "progress", "data": {"step": 1}},
        ]
        with patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=_StubEngine(events)):
            with patch("common.custom.HandlerRegistry") as mock_reg, \
                 patch("orchestrate.core.model.execution_record.ExecutionRecord") as mock_er:
                mock_reg.get_handler.return_value = MagicMock()
                mock_er.return_value = MagicMock(execution_id="test-1")
                response = _run_and_collect(dispatch_intent_sse([HOST], "test", target_agent=HOST.name))
                chunks = _collect_stream(response)
                # 2 data events
                data_chunks = [c for c in chunks if c.startswith("data: ")]
                assert len(data_chunks) == 2
                first = json.loads(data_chunks[0].removeprefix("data: ").strip())
                assert first["type"] == "start"
                assert first["data"]["workflow_id"] == "wf-1"

    def test_psop_update_event(self):
        events = [
            {"type": "psop_update", "data": {"psop": {"id": "psop-1", "name": "Test"}}},
        ]
        with patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=_StubEngine(events)):
            with patch("common.custom.HandlerRegistry") as mock_reg, \
                 patch("orchestrate.core.model.execution_record.ExecutionRecord") as mock_er:
                mock_reg.get_handler.return_value = MagicMock()
                mock_er.return_value = MagicMock(execution_id="test-2")
                response = _run_and_collect(dispatch_intent_sse([HOST], "intent", target_agent=HOST.name))
                chunks = _collect_stream(response)
                data_chunks = [c for c in chunks if c.startswith("data: ")]
                assert len(data_chunks) == 1
                evt = json.loads(data_chunks[0].removeprefix("data: ").strip())
                assert evt["type"] == "psop_update"


# ===========================================================================
# 3. Error event from engine
# ===========================================================================

class TestErrorEvent:
    def test_error_event_sets_failed_status(self):
        events = [
            {"type": "error", "data": {"error": "Something went wrong"}},
        ]
        with patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=_StubEngine(events)):
            with patch("common.custom.HandlerRegistry") as mock_reg, \
                 patch("orchestrate.core.model.execution_record.ExecutionRecord") as mock_er:
                mock_handler = MagicMock()
                mock_reg.get_handler.return_value = mock_handler
                mock_er.return_value = MagicMock(execution_id="test-3")
                response = _run_and_collect(dispatch_intent_sse([HOST], "intent", target_agent=HOST.name))
                chunks = _collect_stream(response)
                data_chunks = [c for c in chunks if c.startswith("data: ")]
                assert len(data_chunks) == 1
                evt = json.loads(data_chunks[0].removeprefix("data: ").strip())
                assert evt["type"] == "error"
                # ExecutionRecord was saved
                mock_handler.handle.assert_called_once()


# ===========================================================================
# 4. Engine raises exception -> error event queued
# ===========================================================================

class TestEngineException:
    def test_engine_exception_produces_error_event(self):
        events = []
        with patch("orchestrate.server.sse_executor.OrchestrationEngine",
                   return_value=_StubEngine(events, exc=RuntimeError("engine crash"))):
            with patch("common.custom.HandlerRegistry") as mock_reg, \
                 patch("orchestrate.core.model.execution_record.ExecutionRecord") as mock_er:
                mock_handler = MagicMock()
                mock_reg.get_handler.return_value = mock_handler
                mock_er.return_value = MagicMock(execution_id="test-4")
                response = _run_and_collect(dispatch_intent_sse([HOST], "intent", target_agent=HOST.name))
                chunks = _collect_stream(response)
                data_chunks = [c for c in chunks if c.startswith("data: ")]
                # The exception is caught in _drain_engine and an error event is queued
                assert len(data_chunks) == 1
                evt = json.loads(data_chunks[0].removeprefix("data: ").strip())
                assert evt["type"] == "error"
                assert "engine crash" in evt["data"]["error"]


# ===========================================================================
# 5. Heartbeat timeout
# ===========================================================================

class TestHeartbeat:
    def test_heartbeat_on_timeout(self):
        """When the engine yields no events for HEARTBEAT_INTERVAL seconds,
        a ': heartbeat\\n\\n' comment should be yielded."""
        events = [{"type": "done", "data": {}}]

        call_count = 0

        async def fast_wait_for(coro, timeout):
            nonlocal call_count
            call_count += 1
            if call_count <= 2:
                # First two calls: simulate timeout
                coro.close()  # suppress unused coroutine warning
                raise asyncio.TimeoutError()
            return await coro

        with patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=_StubEngine(events)):
            with patch("common.custom.HandlerRegistry") as mock_reg, \
                 patch("orchestrate.core.model.execution_record.ExecutionRecord") as mock_er, \
                 patch("asyncio.wait_for", side_effect=fast_wait_for):
                mock_handler = MagicMock()
                mock_reg.get_handler.return_value = mock_handler
                mock_er.return_value = MagicMock(execution_id="test-5")
                response = _run_and_collect(dispatch_intent_sse([HOST], "intent", target_agent=HOST.name))
                chunks = _collect_stream(response)
                # Should contain heartbeat comments
                heartbeat_chunks = [c for c in chunks if c.startswith(": heartbeat")]
                assert len(heartbeat_chunks) == 2
                # Should also contain the real event
                data_chunks = [c for c in chunks if c.startswith("data: ")]
                assert len(data_chunks) == 1


# ===========================================================================
# 6. ExecutionRecord saved in finally block
# ===========================================================================

class TestExecutionRecordSave:
    def test_frozen_evidence_survives_event_truncation_and_final_status_updates(self):
        snapshot = {"execution_psop": {"id": "wf", "status": "pending"}, "template": {"id": "wf"}}
        resolution = {"execution_id": "frozen-id", "resolution_snapshot": snapshot,
                      "template_fingerprint": "template-hash", "snapshot_fingerprint": "snapshot-hash",
                      "bindings": [{"selection_reason": "highest_priority", "exclusions": {"b": ["OUT_OF_SCOPE"]}}]}
        events = [{"type": "resolution", "data": resolution}]
        events += [{"type": "progress", "data": {}} for _ in range(1001)]
        events += [{"type": "psop_update", "data": {"psop": {"id": "wf", "status": "completed"}}},
                   {"type": "complete", "data": {}}]
        handler = MagicMock()
        with patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=_StubEngine(events)), \
             patch("orchestrate.handlers.dispatch.get_storage_handler", return_value=handler):
            response = _run_and_collect(dispatch_intent_sse([MagicMock()], "intent"))
            _collect_stream(response)
        record = handler.handle.call_args.args[0]
        assert record.execution_id == "frozen-id"
        assert record.resolution_snapshot == snapshot
        assert record.template_fingerprint == "template-hash"
        assert record.snapshot_fingerprint == "snapshot-hash"
        assert record.final_psop["status"] == "completed"
        assert record.resolution_snapshot["execution_psop"]["status"] == "pending"
        assert not any(event["type"] == "resolution" for event in record.events)

    def test_record_saved_on_success(self):
        events = [{"type": "start", "data": {"workflow_id": "wf-final"}}]
        with patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=_StubEngine(events)):
            with patch("common.custom.HandlerRegistry") as mock_reg, \
                 patch("orchestrate.core.model.execution_record.ExecutionRecord") as mock_er:
                mock_handler = MagicMock()
                mock_reg.get_handler.return_value = mock_handler
                mock_er.return_value = MagicMock(execution_id="rec-1")
                response = _run_and_collect(dispatch_intent_sse([HOST], "my intent", target_agent=HOST.name))
                _collect_stream(response)
                # handle() should have been called with the record
                mock_handler.handle.assert_called_once()
                # ExecutionRecord was constructed with correct psop_id
                call_args = mock_er.call_args
                assert call_args.kwargs["psop_id"] == "wf-final"

    def test_record_saved_with_dispatch_id_when_no_psop_id(self):
        events = [{"type": "progress", "data": {}}]
        with patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=_StubEngine(events)):
            with patch("common.custom.HandlerRegistry") as mock_reg, \
                 patch("orchestrate.core.model.execution_record.ExecutionRecord") as mock_er:
                mock_handler = MagicMock()
                mock_reg.get_handler.return_value = mock_handler
                mock_er.return_value = MagicMock(execution_id="rec-2")
                response = _run_and_collect(dispatch_intent_sse([HOST], "fallback intent", target_agent=HOST.name))
                _collect_stream(response)
                mock_handler.handle.assert_called_once()
                call_args = mock_er.call_args
                # psop_id should start with "dispatch-"
                assert call_args.kwargs["psop_id"].startswith("dispatch-")
                # psop_name should be the intent
                assert call_args.kwargs["psop_name"] == "fallback intent"

    def test_record_save_failure_does_not_crash(self):
        events = [{"type": "start", "data": {"workflow_id": "wf-err"}}]
        with patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=_StubEngine(events)):
            with patch("common.custom.HandlerRegistry") as mock_reg, \
                 patch("orchestrate.core.model.execution_record.ExecutionRecord") as mock_er:
                # handle() raises -- the finally block should swallow this
                mock_handler = MagicMock()
                mock_handler.handle.side_effect = RuntimeError("db unavailable")
                mock_reg.get_handler.return_value = mock_handler
                mock_er.return_value = MagicMock(execution_id="rec-3")
                response = _run_and_collect(dispatch_intent_sse([HOST], "intent", target_agent=HOST.name))
                # Should not raise
                chunks = _collect_stream(response)
                assert len(chunks) > 0


@pytest.mark.anyio
async def test_omitted_target_is_rejected_before_dispatch(monkeypatch):
    from orchestrate.core.shared_handlers import SharedHandlers
    from orchestrate.runtime import exec_engine
    monkeypatch.setattr(SharedHandlers, "retrieval", lambda: SimpleNamespace(
        retrieve_psop_by_intent_topn=lambda *_: [],
    ))
    monkeypatch.setattr("common.util.config_util.get_conf", lambda: {})
    transport = MagicMock()
    monkeypatch.setattr(exec_engine, "A2ATransport", transport)
    with patch("orchestrate.handlers.dispatch.get_storage_handler"):
        response = await dispatch_intent_sse([HOST], "intent", target_agent=None)
        events = [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith("data: ")]
    assert events[-1]["type"] == "error"
    assert events[-1]["data"]["code"] == "PSOP_NOT_FOUND"
    transport.assert_not_called()


def test_a_normal_host_card_is_selected_without_a_center_only_skill(monkeypatch):
    """The host is the agent the PSOP names; workflow-orchestration is not a host marker."""
    from orchestrate.runtime import exec_engine
    monkeypatch.setattr("common.util.config_util.get_conf", lambda: {})
    transport = MagicMock()
    monkeypatch.setattr(exec_engine, "A2ATransport", transport)
    worker = SimpleNamespace(name="worker", skills=[])

    engine = exec_engine.OrchestrationEngine([HOST, worker], target_agent="worker")
    engine._get_engine_client("worker")

    transport.assert_called_once()
    assert transport.call_args.kwargs["agent_cards"] == [worker]


# ===========================================================================
# Cluster mode: durable execution hand-off and event-cursor resume.
# ===========================================================================

from fastapi import HTTPException  # noqa: E402
from orchestrate.core.model.execution_record import ExecutionStatus  # noqa: E402
from orchestrate.server.sse_executor import resume_execution_sse  # noqa: E402


def _cluster_request(last_event_id=None, idempotency_key=None, request_key=None):
    headers = {}
    if last_event_id is not None:
        headers["Last-Event-ID"] = last_event_id
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return SimpleNamespace(
        headers=headers,
        query_params={"request_key": request_key} if request_key else {},
    )


@pytest.fixture()
def cluster_mode(monkeypatch):
    monkeypatch.setattr(
        "common.util.config_util.get_conf", lambda: {"deployment_mode": "cluster"}
    )
    submit = AsyncMock(return_value={"job_id": "job-1"})
    durable = AsyncMock(return_value=SimpleNamespace(name="durable-response"))
    monkeypatch.setattr("orchestrate.server.durable_api.submit_execution", submit)
    monkeypatch.setattr(
        "orchestrate.server.durable_api.durable_event_response", durable
    )
    return submit, durable


class TestClusterDispatchHandoff:
    @pytest.mark.asyncio
    async def test_rejects_unverified_request_in_cluster_mode(self, cluster_mode):
        with pytest.raises(HTTPException) as exc_info:
            await dispatch_intent_sse([MagicMock()], "intent")

        assert exc_info.value.status_code == 503

    @pytest.mark.asyncio
    async def test_rejects_malformed_event_cursor(self, cluster_mode):
        submit, durable = cluster_mode

        for cursor in ("job-1", "job-1:not-a-seq"):
            with pytest.raises(HTTPException) as exc_info:
                await dispatch_intent_sse(
                    [], "intent", request=_cluster_request(last_event_id=cursor)
                )
            assert exc_info.value.status_code == 400

        submit.assert_not_awaited()
        durable.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_valid_cursor_resumes_without_new_execution(self, cluster_mode):
        submit, durable = cluster_mode
        request = _cluster_request(last_event_id="job-1:12")

        response = await dispatch_intent_sse([], "intent", request=request)

        assert response.name == "durable-response"
        submit.assert_not_awaited()
        durable.assert_awaited_once_with(request, "job-1", 12)

    @pytest.mark.asyncio
    async def test_rejects_dispatch_without_idempotency_key(self, cluster_mode):
        with pytest.raises(HTTPException) as exc_info:
            await dispatch_intent_sse([], "intent", request=_cluster_request())

        assert exc_info.value.status_code == 428

    @pytest.mark.asyncio
    async def test_hands_off_to_durable_submission(self, cluster_mode):
        submit, durable = cluster_mode
        psop = SimpleNamespace(id="wf-1")
        request = _cluster_request(idempotency_key="intent-key")

        response = await dispatch_intent_sse(
            [MagicMock()], "intent", target_agent="host", lang="zh",
            psop=psop, request=request,
        )

        assert response.name == "durable-response"
        kwargs = submit.await_args.kwargs
        assert kwargs["idempotency_key"] == "intent-key"
        assert kwargs["intent"] == "intent"
        assert kwargs["target_agent"] == "host"
        assert kwargs["lang"] == "zh"
        assert kwargs["psop"] is psop
        durable.assert_awaited_once_with(request, "job-1")

    @pytest.mark.asyncio
    async def test_request_key_query_param_is_accepted(self, cluster_mode):
        submit, _ = cluster_mode
        request = _cluster_request(request_key="query-key")

        await dispatch_intent_sse([], "intent", request=request)

        assert submit.await_args.kwargs["idempotency_key"] == "query-key"


@pytest.mark.asyncio
async def test_dispatch_slot_is_released_when_response_build_fails():
    semaphore = anyio.Semaphore(1)

    with patch(
        "orchestrate.server.sse_executor.OrchestrationEngine",
        side_effect=RuntimeError("engine unavailable"),
    ):
        with pytest.raises(RuntimeError, match="engine unavailable"):
            await dispatch_intent_sse([MagicMock()], "intent", semaphore=semaphore)

    # The dispatch slot was released again: another dispatch can acquire it
    # (acquire_nowait raises WouldBlock only when the slot is still taken).
    semaphore.acquire_nowait()


class TestCancelledAndBrokenStreamRecording:
    def test_cancelled_event_records_stopped_status(self):
        events = [
            {"type": "start", "data": {"workflow_id": "wf-1", "workflow": "cancellable"}},
            {"type": "cancelled", "data": {"reason": "user cancelled"}},
        ]
        handler = MagicMock()
        with patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=_StubEngine(events)), \
             patch("orchestrate.handlers.dispatch.get_storage_handler", return_value=handler):
            response = _run_and_collect(dispatch_intent_sse([HOST], "intent", target_agent=HOST.name))
            _collect_stream(response)

        record = handler.handle.call_args.args[0]
        assert record.status == ExecutionStatus.STOPPED
        assert record.error == "user cancelled"

    def test_stream_exception_records_failed_status(self):
        events = [{"type": "step_start", "data": "not-a-mapping"}]
        handler = MagicMock()
        with patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=_StubEngine(events)), \
             patch("orchestrate.handlers.dispatch.get_storage_handler", return_value=handler):
            response = _run_and_collect(dispatch_intent_sse([HOST], "intent", target_agent=HOST.name))
            _collect_stream(response)

        record = handler.handle.call_args.args[0]
        assert record.status == ExecutionStatus.FAILED
        assert "object has no attribute 'get'" in record.error


class TestResumeExecutionSse:
    @pytest.mark.asyncio
    async def test_returns_none_outside_cluster_mode(self, monkeypatch):
        monkeypatch.setattr("common.util.config_util.get_conf", lambda: {})

        assert await resume_execution_sse(_cluster_request(last_event_id="job-1:1")) is None

    @pytest.mark.asyncio
    async def test_returns_none_without_cursor_header(self, cluster_mode):
        assert await resume_execution_sse(_cluster_request()) is None

    @pytest.mark.asyncio
    async def test_rejects_malformed_cursor(self, cluster_mode):
        for cursor in ("job-1", "job-1:x"):
            with pytest.raises(HTTPException) as exc_info:
                await resume_execution_sse(_cluster_request(last_event_id=cursor))
            assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_resumes_durable_events_from_cursor(self, cluster_mode):
        _, durable = cluster_mode
        request = _cluster_request(last_event_id="job-9:34")

        response = await resume_execution_sse(request)

        assert response.name == "durable-response"
        durable.assert_awaited_once_with(request, "job-9", 34)


@pytest.mark.asyncio
async def test_failed_step_and_successful_sibling_are_both_recorded():
    from orchestrate.core.model.execution_record import ExecutionStatus

    events = [
        {"type": "step_start", "data": {"step": "city1"}},
        {"type": "step_start", "data": {"step": "city2"}},
        {"type": "step_failed", "data": {"step": "city2", "error": "worker unavailable",
                                        "error_code": "workflow.step_failed"}},
        {"type": "task_response", "data": {"step": "city1", "outputs": ["recovered"]}},
        {"type": "step_complete", "data": {"step": "city1"}},
        {"type": "error", "data": {"error": "Workflow failed"}},
    ]
    with (
        patch("orchestrate.server.sse_executor.OrchestrationEngine", return_value=_StubEngine(events)),
        patch("common.custom.HandlerRegistry"),
        patch("orchestrate.core.model.execution_record.ExecutionRecord") as record,
    ):
        response = await dispatch_intent_sse([HOST], "intent", target_agent=HOST.name)
        frames = [json.loads(c.removeprefix("data: ")) async for c in response.body_iterator]
    saved = record.call_args.kwargs
    assert saved["status"] == ExecutionStatus.FAILED
    assert saved["events"] == frames == events
    success, failure = saved["execution_history"]
    assert success["status"] == "success" and success["tasks"][0]["outputs"] == ["recovered"]
    assert failure == {"step": "city2", "tasks": [], "status": "failed",
                       "error": "worker unavailable", "error_code": "workflow.step_failed"}
