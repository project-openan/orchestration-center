# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import json
import queue as queue_module
import threading
import uuid
from collections.abc import Mapping
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from a2a.types import Part, TaskState, TaskStatusUpdateEvent
from a2a_t.core import (
    NEGOTIATION_CONTEXT_METADATA_KEY,
    TEMPLATE_URI_METADATA_KEY,
    ContentValidationError,
    MetadataContent,
    NegotiationContext,
    NegotiationPerformative,
)
from a2a_t.core.errors.exceptions import ErrorCatalog as ContentErrorCatalog
from a2a_t.core.metadata import (
    AUTHORIZATION_T_EXTENSION_URI,
    NEGOTIATION_T_EXTENSION_URI,
    NOTIFICATION_T_EXTENSION_URI,
    TASK_T_EXTENSION_URI,
)
from a2a_t.core.standard_templates import (
    AUTHORIZATION_POLICY_MANAGEMENT_URI,
    INFORMATION_NEGOTIATION_ACCEPT_REJECT_URI,
    NEGOTIATION_ABORT_URI,
    PRIVATE_LINE_COMPLAINT_URI,
    SERVICE_RECOVERY_URI,
)
from a2a_t.negotiation.content import NegotiationItem
from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.struct_pb2 import Struct, Value
from workflow_engine import (
    A2atMessages,
    BusinessInput,
    MessageContent,
    NegotiationRequest,
    ReceivedArtifact,
    ReceivedMessage,
    RouteRequest,
    SendMessageResult,
    TaskExecutionResult,
    TaskRequest,
    UpstreamStepResult,
    WorkflowInput,
)
from workflow_engine import TaskStatus as EngineTaskStatus

from host_agent.config import HostAgentConfig
from host_agent.execution import HostExecutionTracker, host_event_state, host_final_state
from host_agent.runtime import HostAgentExecutor
from samples.agents.agent_loop import AgentLoopResult, ToolCall
from samples.agents.assurance_agent import AssuranceAgentExecutor
from samples.agents.energy_saving_agent import EnergySavingAgentExecutor
from samples.agents.energy_saving_intent_agent import EnergySavingIntentAgentExecutor
from samples.agents.live_streaming_agent import (
    LiveStreamingAgentExecutor,
    LiveStreamingControlPoint,
)
from samples.agents.negotiation_base_agent import NegotiationBaseAgentExecutor, _PendingNegotiation
from samples.agents.ran_agent import RanAgentExecutor, _is_conflict_scenario
from samples.agents.spn_domain_agent import SpnDomainAgentExecutor
from samples.agents.spn_domain_agent_city2 import SpnDomainAgentCity2Executor
from samples.spn_host_agent import SpnControlPoint
from samples.spn_host_agent.auth import SampleFixedCredentialAuth
from samples.spn_host_agent.content import (
    INFORMATION_NEGOTIATION_PROPOSE_URI,
    RECOVERY_RESULT_REQUIRED_FIELDS,
    authorization_content,
    complaint_data,
    metadata_for,
    negotiation_abort_content,
    negotiation_accept_content,
    negotiation_prompt,
    negotiation_reject_content,
    notification_content,
    task_content,
)
from samples.spn_host_agent.lifecycle import SpnExtensionLifecycle


class _NegotiationClient:
    def __init__(self, requested_fields):
        self._requested_fields = requested_fields

    def validate_propose_prompt_and_data_filling(self, *args, **kwargs):
        del args, kwargs
        return SimpleNamespace(data={"items": self._requested_fields, "relationship": "AND"})

    def generate_negotiation_accept_prompt_from_data(self, data, template_uri):
        answers = "; ".join(f"{item.name}={item.value}" for item in data.content.items)
        return MetadataContent(
            template_uri,
            f"accept: {answers}",
            NEGOTIATION_T_EXTENSION_URI,
            data.context.with_performative(NegotiationPerformative.ACCEPT),
        )

    def generate_negotiation_reject_prompt_from_data(self, data, template_uri):
        return MetadataContent(
            template_uri,
            "reject",
            NEGOTIATION_T_EXTENSION_URI,
            data.context.with_performative(NegotiationPerformative.REJECT),
        )


class _EventQueue:
    def __init__(self):
        self.events = []

    async def enqueue_event(self, event):
        self.events.append(event)


class _RouteLlm:
    def __init__(self, decisions):
        self._decisions = iter(decisions)
        self.prompts = []

    def ask_llm(self, prompt):
        self.prompts.append(prompt)
        return None, next(self._decisions)


def _task_request(step_name: str, agent_name: str) -> TaskRequest:
    return TaskRequest(
        execution_id="execution-1",
        task_id=f"task-{step_name}",
        input=BusinessInput.from_text("执行任务"),
        agent_name=agent_name,
        skill="diagnosis",
        instruction="执行任务",
        step_name=step_name,
    )


def _proposal_request(task: TaskRequest, requested_field: str) -> NegotiationRequest:
    context = NegotiationContext(
        str(uuid.uuid4()),
        1,
        3,
        NegotiationPerformative.PROPOSE,
    )
    metadata = {
        NEGOTIATION_T_EXTENSION_URI: f"请补充{requested_field}",
        TEMPLATE_URI_METADATA_KEY: INFORMATION_NEGOTIATION_PROPOSE_URI,
        NEGOTIATION_CONTEXT_METADATA_KEY: {
            "id": context.id,
            "round": context.round,
            "maxRounds": context.max_rounds,
            "performative": context.performative.value,
        },
    }
    return NegotiationRequest(
        task=task,
        original_submission=MessageContent.text(task.instruction),
        received=ReceivedMessage(task_metadata=metadata),
        previous_exchanges=(),
        remaining_wait_seconds=30,
    )


def _recovery_result() -> dict:
    return {
        "业务抢通方案执行状态": "已结束",
        "投诉诊断任务流水号": "task-1",
        "OSS侧事件流水号": "event-1",
        "接入端口名称": "port-1",
        "是否已授权OMC自动抢通": "是",
        "业务抢通方案名称": "plan-1",
        "业务抢通方案详情": "done",
        "业务抢通方案执行结束时间": "2026-09-10T00:00:00+00:00",
        "业务抢通方案执行结果": "成功",
        "业务抢通方案执行失败原因": "",
    }


@pytest.mark.asyncio
async def test_spn_host_negotiation_uses_the_complaint_ticket_data():
    control_point = SpnControlPoint.__new__(SpnControlPoint)
    control_point.a2at_client = _NegotiationClient(["任务对象"])
    request = _proposal_request(
        _task_request("diagnosis_city2", "SPN Domain Agent City2"),
        "任务对象",
    )

    reply = await control_point.on_negotiation(request)

    context = A2atMessages.context_from_metadata(reply.content.metadata)
    assert context.performative is NegotiationPerformative.ACCEPT
    assert "专线业务名称：客户A粤东-粤西跨城专线" in reply.content.metadata[
        NEGOTIATION_T_EXTENSION_URI
    ]
    assert "P781-" not in reply.content.metadata[NEGOTIATION_T_EXTENSION_URI]
    assert "P882-" not in reply.content.metadata[NEGOTIATION_T_EXTENSION_URI]


@pytest.mark.asyncio
async def test_spn_host_sends_reject_when_requested_field_is_unavailable():
    control_point = SpnControlPoint.__new__(SpnControlPoint)
    control_point.a2at_client = _NegotiationClient(["不存在字段"])
    request = _proposal_request(
        _task_request("diagnosis_city1", "SPN Domain Agent City1"),
        "不存在字段",
    )

    reply = await control_point.on_negotiation(request)

    assert (
        A2atMessages.context_from_metadata(reply.content.metadata).performative
        is NegotiationPerformative.REJECT
    )


@pytest.mark.asyncio
async def test_live_streaming_resolves_ran_sla_negotiation():
    control_point = LiveStreamingControlPoint.__new__(LiveStreamingControlPoint)
    control_point.a2at_client = _NegotiationClient(["SLA授权方案"])
    request = _proposal_request(
        _task_request("ran_energy_saving", "Wireless Domain Agent"),
        "SLA授权方案",
    )

    reply = await control_point.on_negotiation(request)

    context = A2atMessages.context_from_metadata(reply.content.metadata)
    assert context.performative is NegotiationPerformative.ACCEPT
    assert "PRB利用率" in reply.content.metadata[NEGOTIATION_T_EXTENSION_URI]


@pytest.mark.asyncio
@pytest.mark.parametrize("control_point_type", [SpnControlPoint, LiveStreamingControlPoint])
async def test_route_callback_evaluates_each_conditional_edge_independently(
    control_point_type,
):
    control_point = control_point_type.__new__(control_point_type)
    control_point.llm_client = _RouteLlm(["true", "false"])
    current_results = (
        TaskExecutionResult(
            agent_name="agent-1",
            skill="diagnosis",
            task_id="task-1",
            task_description="diagnose",
            status=EngineTaskStatus.SUCCESS,
            outputs=("fault found",),
        ),
    )
    common = {
        "execution_id": "execution-1",
        "step_name": "diagnosis",
        "workflow_input": WorkflowInput(),
        "current_results": current_results,
    }

    first = await control_point.on_route(RouteRequest(
        next_step="repair",
        condition="fault found",
        **common,
    ))
    second = await control_point.on_route(RouteRequest(
        next_step="manual_review",
        condition="diagnosis inconclusive",
        **common,
    ))

    assert first.allowed is True
    assert second.allowed is False
    assert "Candidate next step: repair" in control_point.llm_client.prompts[0]
    assert "Candidate next step: manual_review" in control_point.llm_client.prompts[1]


def test_spn_task_returns_diagnosis_without_notification_payload(monkeypatch):
    executor = SpnDomainAgentExecutor.__new__(SpnDomainAgentExecutor)
    executor.prompt_template = "任务 {task}"
    executor.llm = None
    executor._tools = lambda: {}
    health = {"port": "P", "status": "down", "alarms": ["光模块故障"], "optical_power_dbm": -28}
    executor._loop_runner = lambda *args, **kwargs: AgentLoopResult(
        "diagnosis-only", (ToolCall("query_port_health", {"port": "P"}, health),)
    )
    published = []
    monkeypatch.setattr(
        executor,
        "_self_trigger_recovery",
        lambda *args: published.append(args),
    )

    result = executor._execute_task("task-input", "task-1", "context-1")

    assert result == "diagnosis-only"
    assert published == [("P", "task-input", "task-1")]


def test_spn_recovery_notification_contains_complete_business_result(monkeypatch):
    executor = SpnDomainAgentExecutor.__new__(SpnDomainAgentExecutor)
    executor._authorization_policy = (
        "1. 业务场景是业务投诉诊断，处置类型是业务抢通，操作名称是光模块更换，有效期是2000-01-01~2099-01-01"
    )
    published: list[dict] = []
    monkeypatch.setattr(executor, "push_notification_result", published.append)

    executor._self_trigger_recovery(
        "P781-port",
        "OSS侧事件流水号：event-1；",
        "task-1",
    )

    assert len(published) == 1
    assert set(published[0]) == RECOVERY_RESULT_REQUIRED_FIELDS
    assert published[0]["业务抢通方案执行结果"] == "成功"
    assert published[0]["投诉诊断任务流水号"] == "task-1"


def test_spn_agent_rejects_another_city_task_object():
    executor = SpnDomainAgentExecutor.__new__(SpnDomainAgentExecutor)
    executor._expected_task_object = "city1-port"

    assert executor._semantic_invalid_fields({"任务对象": "city2-port"}) == {"任务对象"}
    assert executor._semantic_invalid_fields({"任务对象": "city1-port"}) == set()


@pytest.mark.asyncio
async def test_notification_subscription_delivers_multiple_results_until_shutdown():
    executor = NegotiationBaseAgentExecutor.__new__(NegotiationBaseAgentExecutor)
    executor.a2at_server = SimpleNamespace(
        validate_notification_prompt_and_data_filling=lambda *args: None
    )
    executor._notification_subscribers = {}
    executor._notification_backlog = [_recovery_result(), _recovery_result()]
    executor._notification_lock = threading.Lock()
    executor._shutdown = False
    context = SimpleNamespace(task_id="notification-1", context_id="context-1")
    event_queue = _EventQueue()
    delivered = asyncio.Event()

    async def enqueue(event):
        event_queue.events.append(event)
        if len(event_queue.events) == 3:
            delivered.set()

    event_queue.enqueue_event = enqueue

    stream = asyncio.create_task(executor._handle_notification_subscription(
        context,
        event_queue,
        {
            NOTIFICATION_T_EXTENSION_URI: "subscription",
            TEMPLATE_URI_METADATA_KEY: SERVICE_RECOVERY_URI,
        },
    ))
    try:
        await asyncio.wait_for(delivered.wait(), timeout=2)
        assert not stream.done()
        assert "notification-1" in executor._notification_subscribers
    finally:
        executor.shutdown()
        await asyncio.wait_for(stream, timeout=2)

    assert event_queue.events[0].status.state == TaskState.TASK_STATE_WORKING
    assert event_queue.events[0].artifacts[0].name == "notification-subscription"
    assert [event.artifact.name for event in event_queue.events[1:]] == ["recovery-result"] * 2
    assert not executor._notification_subscribers


@pytest.mark.asyncio
async def test_notification_listener_distinguishes_ack_and_completed_result():
    lifecycle = SpnExtensionLifecycle.__new__(SpnExtensionLifecycle)
    subscription = SimpleNamespace(closed=False)
    subscription.close = lambda: setattr(subscription, "closed", True)
    acknowledgement = ReceivedMessage(
        artifacts=(ReceivedArtifact(name="notification-subscription"),)
    )

    lifecycle._on_notification(subscription, acknowledgement, "agent-1")

    assert not subscription.closed
    value = ParseDict(_recovery_result(), Value())
    result = ReceivedMessage(
        artifacts=(
            ReceivedArtifact(
                name="recovery-result",
                parts=(Part(data=value),),
            ),
        )
    )
    lifecycle._on_notification(subscription, result, "agent-1")
    await asyncio.sleep(0)
    assert not subscription.closed


@pytest.mark.asyncio
async def test_failed_authorization_is_retried_without_blocking_workflow(monkeypatch):
    lifecycle = SpnExtensionLifecycle.__new__(SpnExtensionLifecycle)
    lifecycle._authorization_targets = ("agent-1",)
    lifecycle._authorized = set()
    lifecycle._stop = asyncio.Event()
    lifecycle._authorization_sender = SimpleNamespace(
        send_authorization=lambda *args: asyncio.sleep(
            0,
            result=SendMessageResult(
                task_state="TASK_STATE_FAILED",
                failure_code="a2a.task_failed",
                failure_message="policy rejected",
            ),
        )
    )
    monkeypatch.setattr(
    "samples.spn_host_agent.lifecycle.create_a2at_client",
        lambda: object(),
    )
    monkeypatch.setattr(
    "samples.spn_host_agent.lifecycle.authorization_content",
        lambda client: MessageContent.text("authorization"),
    )

    await lifecycle._ensure_authorizations()

    assert lifecycle._authorized == set()


@pytest.mark.asyncio
async def test_failed_notification_ack_closes_and_removes_subscription(monkeypatch):
    loop = asyncio.get_running_loop()
    acknowledgement = loop.create_future()
    acknowledgement.set_result(SendMessageResult(
        task_state="TASK_STATE_FAILED",
        failure_code="a2a.task_failed",
        failure_message="subscription rejected",
    ))
    subscription = SimpleNamespace(
        acknowledgement=acknowledgement,
        is_active=True,
        closed=False,
    )
    subscription.close = lambda: setattr(subscription, "closed", True)
    lifecycle = SpnExtensionLifecycle.__new__(SpnExtensionLifecycle)
    lifecycle._notification_targets = ("agent-1",)
    lifecycle._subscriptions = {}
    lifecycle._stop = asyncio.Event()
    lifecycle._notification_sender = SimpleNamespace(
        open_notification=lambda *args: subscription,
    )
    monkeypatch.setattr(
    "samples.spn_host_agent.lifecycle.create_a2at_client",
        lambda: object(),
    )
    monkeypatch.setattr(
    "samples.spn_host_agent.lifecycle.notification_content",
        lambda client: MessageContent.text("notification"),
    )

    await lifecycle._ensure_subscriptions()

    assert "agent-1" not in lifecycle._subscriptions
    assert subscription.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "executor_type",
    [NegotiationBaseAgentExecutor, HostAgentExecutor, LiveStreamingAgentExecutor],
)
async def test_cancel_returns_a2a_canceled_task(executor_type):
    executor = executor_type.__new__(executor_type)
    if executor_type is NegotiationBaseAgentExecutor:
        executor._pending = {}
        executor._notification_subscribers = {}
        executor._notification_lock = threading.Lock()
    else:
        executor._execution_tracker = HostExecutionTracker()
    context = SimpleNamespace(task_id="task-1", context_id="context-1")
    event_queue = _EventQueue()

    await executor.cancel(context, event_queue)

    assert event_queue.events[-1].status.state is TaskState.TASK_STATE_CANCELED


def test_host_executors_do_not_store_request_language(monkeypatch):
    monkeypatch.setattr("samples.agents.live_streaming_agent.get_conf", lambda: {})

    executor = HostAgentExecutor(
        config=HostAgentConfig(
            orchestration_url="https://orch.test",
            registry_url="https://registry.test",
        ),
        control_point_factory=lambda context: SpnControlPoint(
            orch_url=context.orchestration_url,
            ssl_verify=context.ssl_verify,
            lang=context.lang,
        ),
    )
    assert not hasattr(executor, "lang")
    assert not hasattr(LiveStreamingAgentExecutor(), "lang")


# ===========================================================================
# NegotiationBaseAgentExecutor.execute() dispatch matrix. Every extension URI
# must route to its own protocol handler and every Negotiation-T ending must
# follow the A2A-T 1.1 reply contract.
# ===========================================================================


class _FakeA2atServer:
    """A2A-T content server boundary stub with canned validation results."""

    def __init__(self):
        self.task_data = {}
        self.accept_data = {}
        self.task_error = None
        self.calls = []

    def validate_task_prompt_and_data_filling(self, prompt, schema, template_uri):
        self.calls.append(("validate_task", template_uri))
        if self.task_error is not None:
            raise self.task_error
        return SimpleNamespace(data=dict(self.task_data))

    def validate_accept_prompt_and_data_filling(self, prompt, context, schema, template_uri):
        self.calls.append(("validate_accept", template_uri))
        return SimpleNamespace(data=dict(self.accept_data))

    def validate_auth_prompt_and_data_filling(self, prompt, schema, template_uri):
        self.calls.append(("validate_auth", template_uri))
        return SimpleNamespace(data={"授权策略的操作类型": "新增授权策略", "动网操作的授权策略列表": "validated policy"})

    def validate_notification_prompt_and_data_filling(self, prompt, schema, template_uri):
        self.calls.append(("validate_notification", template_uri))
        return SimpleNamespace()

    def generate_negotiation_propose_prompt_from_data(self, data, template_uri):
        self.calls.append(("propose", [item.name for item in data.content.items]))
        return MetadataContent(
            template_uri,
            "请补充缺失字段",
            NEGOTIATION_T_EXTENSION_URI,
            data.context,
        )


class _FakeLlm:
    """Scripted chat-LLM boundary; ask_llm replays queued responses."""

    def __init__(self, responses=(), error=None):
        self._responses = iter(responses)
        self._error = error
        self.prompts = []

    def ask_llm(self, prompt):
        self.prompts.append(prompt)
        if self._error is not None:
            raise self._error
        return None, next(self._responses, None)


def _build_executor(monkeypatch, server, llm=None, expected_task_object=None):
    monkeypatch.setattr(
        "samples.agents.negotiation_base_agent.get_llm_instance", lambda: llm or _FakeLlm()
    )
    monkeypatch.setattr(
        "samples.agents.negotiation_base_agent.create_a2at_server", lambda: server
    )
    return NegotiationBaseAgentExecutor(
        "diagnose: {task}", expected_task_object=expected_task_object
    )


def _request_context(metadata=None, user_input="执行任务", task_id="task-1", context_id="ctx-1"):
    message = SimpleNamespace(metadata=metadata) if metadata is not None else None
    return SimpleNamespace(
        task_id=task_id,
        context_id=context_id,
        message=message,
        get_user_input=lambda: user_input,
    )


def _task_t_metadata(prompt: str) -> dict:
    return {
        TASK_T_EXTENSION_URI: prompt,
        TEMPLATE_URI_METADATA_KEY: PRIVATE_LINE_COMPLAINT_URI,
    }


async def _propose_via_task_t(executor, queue):
    """Run one Task-T diagnosis whose missing field starts a negotiation."""
    await executor.execute(_request_context(metadata=_task_t_metadata("诊断")), queue)
    propose_task = queue.events[0]
    assert propose_task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    # Task.metadata is a protobuf Struct; the reply contract reads plain dicts.
    raw = MessageToDict(propose_task.metadata, preserving_proto_field_name=True)
    return A2atMessages.context_from_metadata(raw)


@pytest.mark.asyncio
async def test_execute_completes_plain_task_without_task_t_prompt(monkeypatch):
    llm = _FakeLlm(["端口光功率-28dBm，诊断完成"])
    executor = _build_executor(monkeypatch, _FakeA2atServer(), llm)
    queue = _EventQueue()

    await executor.execute(_request_context(), queue)

    final_task = queue.events[0]
    assert final_task.status.state == TaskState.TASK_STATE_COMPLETED
    assert final_task.metadata[TASK_T_EXTENSION_URI] == "端口光功率-28dBm，诊断完成"
    assert final_task.artifacts[0].parts[0].text == "端口光功率-28dBm，诊断完成"
    assert "执行任务" in llm.prompts[0]


@pytest.mark.asyncio
async def test_execute_rejects_unsupported_task_t_template(monkeypatch):
    executor = _build_executor(monkeypatch, _FakeA2atServer())
    metadata = {TASK_T_EXTENSION_URI: "prompt", TEMPLATE_URI_METADATA_KEY: "Task-T/other/v1"}

    with pytest.raises(ValueError, match="Unsupported Task-T template"):
        await executor.execute(_request_context(metadata=metadata), _EventQueue())


@pytest.mark.asyncio
async def test_task_t_prompt_missing_required_fields_starts_negotiation(monkeypatch):
    server = _FakeA2atServer()
    server.task_data = {"任务对象": "P781-port(cvlan=100)"}  # 任务上下文 missing
    executor = _build_executor(monkeypatch, server)
    queue = _EventQueue()

    await executor.execute(_request_context(metadata=_task_t_metadata("诊断")), queue)

    propose_task = queue.events[0]
    assert propose_task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    context = A2atMessages.context_from_metadata(
        MessageToDict(propose_task.metadata, preserving_proto_field_name=True)
    )
    assert context.performative is NegotiationPerformative.PROPOSE
    assert context.round == 1
    assert ("propose", ["任务上下文"]) in server.calls
    pending = executor._pending["task-1"]
    assert pending.a2a_context_id == "ctx-1"
    assert pending.requested_fields == ("任务上下文",)


@pytest.mark.asyncio
async def test_task_t_validation_error_uses_error_params_for_negotiation(monkeypatch):
    server = _FakeA2atServer()
    server.task_error = ContentValidationError(
        ContentErrorCatalog.SLOT_NOT_PROVIDED,
        params={"任务对象": "", "任务上下文": ""},
        errors=[SimpleNamespace(slot_name="任务上下文")],
    )
    executor = _build_executor(monkeypatch, server)
    queue = _EventQueue()

    await executor.execute(_request_context(metadata=_task_t_metadata("诊断")), queue)

    propose_task = queue.events[0]
    assert propose_task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    propose_calls = [call for call in server.calls if call[0] == "propose"]
    assert set(propose_calls[0][1]) == {"任务对象", "任务上下文"}


@pytest.mark.asyncio
async def test_negotiation_accept_reply_merges_fields_and_completes(monkeypatch):
    server = _FakeA2atServer()
    server.task_data = {"任务对象": "P781-port(cvlan=100)"}
    llm = _FakeLlm(["诊断完成"])
    executor = _build_executor(monkeypatch, server, llm)
    queue = _EventQueue()

    context = await _propose_via_task_t(executor, queue)
    server.accept_data = {"任务上下文": "投诉分类：专线质差；OSS侧事件流水号：event-1"}
    accept = MetadataContent(
        INFORMATION_NEGOTIATION_ACCEPT_REJECT_URI,
        "accept: 任务上下文=投诉分类：专线质差",
        NEGOTIATION_T_EXTENSION_URI,
        context.with_performative(NegotiationPerformative.ACCEPT),
    )

    await executor.execute(_request_context(metadata=accept.build_metadata_content()), queue)

    final_task = queue.events[-1]
    assert final_task.status.state == TaskState.TASK_STATE_COMPLETED
    assert final_task.metadata[TASK_T_EXTENSION_URI] == "诊断完成"
    assert ("validate_accept", INFORMATION_NEGOTIATION_ACCEPT_REJECT_URI) in server.calls
    assert "任务对象" in llm.prompts[0]
    assert "OSS侧事件流水号" in llm.prompts[0]
    assert executor._pending == {}


@pytest.mark.asyncio
async def test_negotiation_accept_for_wrong_city_target_fails_task(monkeypatch):
    server = _FakeA2atServer()
    server.task_data = {"任务对象": "P882-port(cvlan=200)"}
    executor = _build_executor(monkeypatch, server, expected_task_object="P781-")
    queue = _EventQueue()

    context = await _propose_via_task_t(executor, queue)
    # The ACCEPT must resolve every requested field; 任务对象 resolves to a
    # well-formed port that targets the other city, which the semantic guard
    # rejects with a dedicated failed-task message.
    server.accept_data = {"任务上下文": "投诉分类：专线质差", "任务对象": "P882-port(cvlan=200)"}
    accept = MetadataContent(
        INFORMATION_NEGOTIATION_ACCEPT_REJECT_URI,
        "accept: 任务上下文=投诉分类：专线质差",
        NEGOTIATION_T_EXTENSION_URI,
        context.with_performative(NegotiationPerformative.ACCEPT),
    )

    await executor.execute(_request_context(metadata=accept.build_metadata_content()), queue)

    final_task = queue.events[-1]
    assert final_task.status.state == TaskState.TASK_STATE_FAILED
    assert "supplied data for the wrong target" in final_task.artifacts[0].parts[0].text


@pytest.mark.asyncio
async def test_negotiation_accept_without_resolvable_field_fails_task(monkeypatch):
    server = _FakeA2atServer()
    server.task_data = {"任务对象": "P781-port(cvlan=100)"}
    executor = _build_executor(monkeypatch, server)
    queue = _EventQueue()

    context = await _propose_via_task_t(executor, queue)
    server.accept_data = {"任务上下文": "   "}
    accept = MetadataContent(
        INFORMATION_NEGOTIATION_ACCEPT_REJECT_URI,
        "accept: 任务上下文=blank",
        NEGOTIATION_T_EXTENSION_URI,
        context.with_performative(NegotiationPerformative.ACCEPT),
    )

    await executor.execute(_request_context(metadata=accept.build_metadata_content()), queue)

    final_task = queue.events[-1]
    assert final_task.status.state == TaskState.TASK_STATE_FAILED
    assert "Negotiation did not resolve required field: 任务上下文" in final_task.artifacts[0].parts[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "performative, template_uri, expected_marker",
    [
        (NegotiationPerformative.REJECT, INFORMATION_NEGOTIATION_ACCEPT_REJECT_URI, "Negotiation-T REJECT"),
        (NegotiationPerformative.ABORT, NEGOTIATION_ABORT_URI, "Negotiation-T ABORT"),
    ],
)
async def test_negotiation_ending_replies_fail_the_task(
    monkeypatch, performative, template_uri, expected_marker
):
    server = _FakeA2atServer()
    server.task_data = {"任务对象": "P781-port(cvlan=100)"}
    executor = _build_executor(monkeypatch, server)
    queue = _EventQueue()

    context = await _propose_via_task_t(executor, queue)
    reply = MetadataContent(
        template_uri,
        "ending",
        NEGOTIATION_T_EXTENSION_URI,
        context.with_performative(performative),
    )

    await executor.execute(_request_context(metadata=reply.build_metadata_content()), queue)

    final_task = queue.events[-1]
    assert final_task.status.state == TaskState.TASK_STATE_FAILED
    assert expected_marker in final_task.artifacts[0].parts[0].text


@pytest.mark.asyncio
async def test_negotiation_reply_with_unknown_performative_is_rejected(monkeypatch):
    server = _FakeA2atServer()
    server.task_data = {"任务对象": "P781-port(cvlan=100)"}
    executor = _build_executor(monkeypatch, server)
    queue = _EventQueue()

    context = await _propose_via_task_t(executor, queue)
    reply = MetadataContent(
        INFORMATION_NEGOTIATION_ACCEPT_REJECT_URI,
        "still proposing",
        NEGOTIATION_T_EXTENSION_URI,
        context.with_performative(NegotiationPerformative.PROPOSE),
    )

    await executor.execute(_request_context(metadata=reply.build_metadata_content()), queue)

    final_task = queue.events[-1]
    assert final_task.status.state == TaskState.TASK_STATE_FAILED
    assert "Expected Negotiation-T ACCEPT, REJECT, or ABORT" in final_task.artifacts[0].parts[0].text


def _seed_pending(executor, context_id="ctx-1"):
    executor._pending = {
        "task-1": _PendingNegotiation(
            context_id,
            NegotiationContext("neg-1", 2, 3, NegotiationPerformative.PROPOSE),
            {"任务对象": "P781-port"},
            ("任务上下文",),
        )
    }


def _reply_metadata(context, template_uri=INFORMATION_NEGOTIATION_ACCEPT_REJECT_URI, include_prompt=True):
    metadata = MetadataContent(
        template_uri, "reply prompt", NEGOTIATION_T_EXTENSION_URI, context
    ).build_metadata_content()
    if not include_prompt:
        metadata.pop(NEGOTIATION_T_EXTENSION_URI)
    return metadata


@pytest.mark.asyncio
async def test_negotiation_reply_without_pending_state_is_refused(monkeypatch):
    executor = _build_executor(monkeypatch, _FakeA2atServer())
    executor._pending = {}
    context = NegotiationContext("neg-1", 2, 3, NegotiationPerformative.ACCEPT)
    metadata = _reply_metadata(context)

    with pytest.raises(ValueError, match="No pending negotiation"):
        await executor._handle_negotiation_reply(_request_context(), metadata)


@pytest.mark.asyncio
async def test_negotiation_reply_from_another_a2a_context_is_refused(monkeypatch):
    executor = _build_executor(monkeypatch, _FakeA2atServer())
    _seed_pending(executor, context_id="ctx-1")
    reply_context = NegotiationContext("neg-1", 2, 3, NegotiationPerformative.ACCEPT)

    with pytest.raises(ValueError, match="does not match"):
        await executor._handle_negotiation_reply(
            _request_context(context_id="ctx-9"), _reply_metadata(reply_context)
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply_context",
    [
        NegotiationContext("neg-9", 2, 3, NegotiationPerformative.ACCEPT),
        NegotiationContext("neg-1", 3, 3, NegotiationPerformative.ACCEPT),
        NegotiationContext("neg-1", 2, 9, NegotiationPerformative.ACCEPT),
    ],
)
async def test_negotiation_reply_context_mismatch_is_refused(monkeypatch, reply_context):
    executor = _build_executor(monkeypatch, _FakeA2atServer())
    _seed_pending(executor, context_id="ctx-1")

    with pytest.raises(ValueError, match="does not match"):
        await executor._handle_negotiation_reply(
            _request_context(context_id="ctx-1"), _reply_metadata(reply_context)
        )


@pytest.mark.asyncio
async def test_negotiation_reply_without_prompt_is_refused(monkeypatch):
    executor = _build_executor(monkeypatch, _FakeA2atServer())
    _seed_pending(executor)
    context = NegotiationContext("neg-1", 2, 3, NegotiationPerformative.ACCEPT)

    with pytest.raises(ValueError, match="reply prompt is missing"):
        await executor._handle_negotiation_reply(
            _request_context(), _reply_metadata(context, include_prompt=False)
        )


def test_message_metadata_extraction_variants():
    dict_context = _request_context(metadata={"任务对象": "P781-port"})
    extracted = NegotiationBaseAgentExecutor._message_metadata(dict_context)
    assert extracted == {"任务对象": "P781-port"}

    assert NegotiationBaseAgentExecutor._message_metadata(_request_context()) == {}

    proto = Struct()
    proto.update({"任务对象": "P781-port"})
    proto_context = _request_context(metadata=proto)
    assert NegotiationBaseAgentExecutor._message_metadata(proto_context) == {"任务对象": "P781-port"}


class _PlainMapping(Mapping):
    """A stdlib mapping the protobuf encoder rejects; dict() must still win."""

    def __init__(self, data):
        self._data = data

    def __getitem__(self, key):
        return self._data[key]

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._data)


def test_message_metadata_falls_back_to_plain_mapping():
    context = _request_context(metadata=_PlainMapping({"任务对象": "P781-port"}))
    assert NegotiationBaseAgentExecutor._message_metadata(context) == {"任务对象": "P781-port"}


@pytest.mark.asyncio
async def test_authorization_policy_is_accepted_and_stored(monkeypatch):
    server = _FakeA2atServer()
    executor = _build_executor(monkeypatch, server)
    metadata = {
        AUTHORIZATION_T_EXTENSION_URI: "授权策略: 业务抢通 光模块",
        TEMPLATE_URI_METADATA_KEY: AUTHORIZATION_POLICY_MANAGEMENT_URI,
    }
    queue = _EventQueue()

    await executor.execute(_request_context(metadata=metadata), queue)

    assert queue.events[0].status.state == TaskState.TASK_STATE_COMPLETED
    assert executor.get_authorization_policy() == "validated policy"
    assert ("validate_auth", AUTHORIZATION_POLICY_MANAGEMENT_URI) in server.calls


@pytest.mark.asyncio
async def test_authorization_rejects_unsupported_template(monkeypatch):
    executor = _build_executor(monkeypatch, _FakeA2atServer())
    metadata = {
        AUTHORIZATION_T_EXTENSION_URI: "p",
        TEMPLATE_URI_METADATA_KEY: "Authorization-T/other/v1",
    }

    with pytest.raises(ValueError, match="Unsupported Authorization-T template"):
        await executor.execute(_request_context(metadata=metadata), _EventQueue())


@pytest.mark.asyncio
async def test_execute_subscription_rejects_unsupported_template(monkeypatch):
    executor = _build_executor(monkeypatch, _FakeA2atServer())
    metadata = {
        NOTIFICATION_T_EXTENSION_URI: "sub",
        TEMPLATE_URI_METADATA_KEY: "Notification-T/other/v1",
    }

    with pytest.raises(ValueError, match="Unsupported Notification-T template"):
        await executor.execute(_request_context(metadata=metadata), _EventQueue())


@pytest.mark.asyncio
async def test_execute_subscription_survives_idle_timeout_then_delivers_results(monkeypatch):
    server = _FakeA2atServer()
    executor = _build_executor(monkeypatch, server)
    metadata = {
        NOTIFICATION_T_EXTENSION_URI: "sub",
        TEMPLATE_URI_METADATA_KEY: SERVICE_RECOVERY_URI,
    }
    queue = _EventQueue()

    stream = asyncio.create_task(
        executor.execute(_request_context(metadata=metadata), queue)
    )
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5
    while "task-1" not in executor._notification_subscribers and loop.time() < deadline:
        await asyncio.sleep(0.01)
    assert "task-1" in executor._notification_subscribers

    # The subscriber stream polls with a 2s idle timeout; it must stay alive
    # across empty polls and deliver results published afterwards.
    await asyncio.sleep(2.3)
    assert not stream.done()

    executor.push_notification_result(_recovery_result())
    deadline = loop.time() + 2
    while len(queue.events) < 2 and loop.time() < deadline:
        await asyncio.sleep(0.01)

    executor.shutdown()
    await asyncio.wait_for(stream, timeout=2)

    assert queue.events[0].artifacts[0].name == "notification-subscription"
    assert queue.events[1].artifact.name == "recovery-result"
    assert queue.events[1].metadata[NOTIFICATION_T_EXTENSION_URI].startswith("{")
    assert "task-1" not in executor._notification_subscribers


def test_push_notification_result_backfills_and_broadcasts():
    executor = NegotiationBaseAgentExecutor.__new__(NegotiationBaseAgentExecutor)
    executor._notification_subscribers = {}
    executor._notification_backlog = []
    executor._notification_lock = threading.Lock()
    executor._shutdown = False

    executor.push_notification_result(_recovery_result())  # no subscribers yet
    assert len(executor._notification_backlog) == 1

    subscriber_queue = queue_module.Queue()
    executor._notification_subscribers["late-task"] = subscriber_queue
    executor.push_notification_result({"业务抢通方案执行结果": "成功"})

    assert executor._notification_backlog == [_recovery_result()]
    assert subscriber_queue.get_nowait() == {"业务抢通方案执行结果": "成功"}


@pytest.mark.asyncio
async def test_cancel_wakes_and_removes_active_subscription():
    executor = NegotiationBaseAgentExecutor.__new__(NegotiationBaseAgentExecutor)
    executor._pending = {}
    executor._notification_subscribers = {}
    executor._notification_backlog = []
    executor._notification_lock = threading.Lock()
    executor._shutdown = False
    subscriber_queue = queue_module.Queue()
    executor._notification_subscribers["task-1"] = subscriber_queue
    queue = _EventQueue()

    await executor.cancel(_request_context(), queue)

    assert "task-1" not in executor._notification_subscribers
    assert subscriber_queue.get_nowait() is None
    assert queue.events[0].status.state == TaskState.TASK_STATE_CANCELED


def test_execute_task_requires_a_llm_response():
    executor = NegotiationBaseAgentExecutor.__new__(NegotiationBaseAgentExecutor)
    executor.llm = _FakeLlm([None])
    executor.prompt_template = "diagnose: {task}"

    with pytest.raises(RuntimeError, match="returned no response"):
        executor._execute_task("端口Down", "task-1", "ctx-1")


@pytest.mark.parametrize(
    "executor_factory, expected_object",
    [
        (SpnDomainAgentExecutor, None),
        (SpnDomainAgentCity2Executor, None),
        (AssuranceAgentExecutor, None),
        (EnergySavingAgentExecutor, None),
        (EnergySavingIntentAgentExecutor, None),
        (RanAgentExecutor, None),
    ],
)
def test_sample_agent_constructors_wire_prompt_and_negotiation_state(
    monkeypatch, executor_factory, expected_object
):
    monkeypatch.setattr(
        "samples.agents.negotiation_base_agent.get_llm_instance", lambda: None
    )
    monkeypatch.setattr(
        "samples.agents.negotiation_base_agent.create_a2at_server", lambda: _FakeA2atServer()
    )

    executor = executor_factory()

    assert executor._expected_task_object == expected_object
    assert executor._pending == {}
    assert executor._notification_subscribers == {}
    assert executor._notification_backlog == []
    assert executor._shutdown is False
    assert "{task}" in executor.prompt_template


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "intent",
    ["节能方案与SLA保障冲突", "energy-saving plan conflicts with sla guarantee"],
)
async def test_ran_agent_requests_sla_negotiation_for_conflict_intents(monkeypatch, intent):
    server = _FakeA2atServer()
    monkeypatch.setattr(
        "samples.agents.negotiation_base_agent.get_llm_instance", lambda: _FakeLlm()
    )
    monkeypatch.setattr(
        "samples.agents.negotiation_base_agent.create_a2at_server", lambda: server
    )
    executor = RanAgentExecutor()

    task = await executor._handle_task(
        _request_context(user_input=intent, metadata={}), {}
    )

    assert task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    assert ("propose", ["SLA授权方案"]) in server.calls
    pending = executor._pending["task-1"]
    assert pending.requested_fields == ("SLA授权方案",)
    assert pending.validated_data == {"原始任务": intent}


@pytest.mark.asyncio
async def test_ran_agent_delegates_non_conflict_tasks_to_business_llm(monkeypatch):
    llm = _FakeLlm(["RAN 诊断结果"])
    monkeypatch.setattr(
        "samples.agents.negotiation_base_agent.get_llm_instance", lambda: llm
    )
    monkeypatch.setattr(
        "samples.agents.negotiation_base_agent.create_a2at_server",
        lambda: _FakeA2atServer(),
    )
    executor = RanAgentExecutor()

    task = await executor._handle_task(_request_context(user_input="端口光功率异常"), {})

    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    assert task.metadata[TASK_T_EXTENSION_URI] == "RAN 诊断结果"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("", False),
        ("节能与SLA冲突，需授权", True),
        ("Energy-saving conflicts with SLA", True),
        ("energy_save plan against sla conflict", True),
        ("SLA保障冲突", False),
        ("端口光功率异常", False),
    ],
)
def test_conflict_scenario_detection_matrix(text, expected):
    assert _is_conflict_scenario(text) is expected


# ===========================================================================
# SpnControlPoint callback matrix: task generation, self-loop merge policy,
# route condition defense, and the negotiation accept/reject/abort contract.
# ===========================================================================


def _build_spn_control_point(monkeypatch, llm=None, lang="zh", orch_url="https://orch.test/"):
    monkeypatch.setattr(
        "samples.spn_host_agent.control_point.get_llm_instance", lambda: llm
    )
    monkeypatch.setattr(
        "samples.spn_host_agent.control_point.create_a2at_client", lambda: object()
    )
    return SpnControlPoint(orch_url=orch_url, ssl_verify=True, lang=lang)


@pytest.mark.asyncio
async def test_spn_control_point_constructor_normalizes_connection_settings(monkeypatch):
    control_point = _build_spn_control_point(monkeypatch, lang=None)

    assert control_point.orch_url == "https://orch.test"
    assert control_point.ssl_verify is True
    assert control_point.lang == "zh"
    assert control_point.a2at_client is not None


@pytest.mark.asyncio
async def test_spn_control_point_on_task_wraps_generation_errors(monkeypatch):
    control_point = _build_spn_control_point(monkeypatch)
    ok_content = MessageContent.text("task-t prompt")
    monkeypatch.setattr(
        "samples.spn_host_agent.control_point.task_content",
        lambda client, request: ok_content,
    )

    result = await control_point.on_task(
        _task_request("diagnosis_city1", "SPN Domain Agent City1")
    )
    assert result is ok_content

    def boom(client, request):
        raise RuntimeError("template missing")

    monkeypatch.setattr("samples.spn_host_agent.control_point.task_content", boom)
    with pytest.raises(RuntimeError, match="template missing"):
        await control_point.on_task(
            _task_request("diagnosis_city1", "SPN Domain Agent City1")
        )


@pytest.mark.asyncio
async def test_spn_control_point_self_task_merges_and_reports_local_failures(monkeypatch):
    control_point = _build_spn_control_point(
        monkeypatch, llm=_FakeLlm(["合并后的汇总结果"])
    )

    succeeded = await control_point.on_self_task(
        SimpleNamespace(instruction="汇总诊断", workflow_input=WorkflowInput())
    )
    assert succeeded.success is True
    assert succeeded.outputs == ("合并后的汇总结果",)

    class _BrokenWorkflowInput:
        @property
        def runtime_intent(self):
            raise RuntimeError("context unavailable")

    failed = await control_point.on_self_task(
        SimpleNamespace(instruction="汇总诊断", workflow_input=_BrokenWorkflowInput())
    )
    assert failed.success is False
    assert failed.error_code == "self_task.failed"
    assert "context unavailable" in failed.error


@pytest.mark.asyncio
@pytest.mark.parametrize("lang, hint", [("zh", "Respond in Chinese."), ("en", "Respond in English.")])
async def test_spn_control_point_merge_falls_back_without_llm_output(monkeypatch, lang, hint):
    control_point = _build_spn_control_point(monkeypatch, llm=_FakeLlm([None]), lang=lang)

    merged = await control_point._llm_merge("汇总", WorkflowInput())

    assert merged == "Self-loop processing complete (LLM unavailable)."
    assert hint in control_point.llm_client.prompts[0]


@pytest.mark.asyncio
async def test_spn_control_point_merge_survives_llm_failure(monkeypatch):
    control_point = _build_spn_control_point(
        monkeypatch, llm=_FakeLlm(error=RuntimeError("llm down"))
    )

    merged = await control_point._llm_merge("汇总", WorkflowInput())

    assert merged == "Self-loop processing complete (LLM unavailable)."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "items, expected_reason",
    [
        ([], "No requested fields were extracted"),
        ("任务对象", "No requested fields were extracted"),
        (["接入端口名称"], "Cannot supply field: 接入端口名称"),
    ],
)
async def test_spn_control_point_rejects_unusable_negotiation_proposals(
    monkeypatch, items, expected_reason
):
    control_point = _build_spn_control_point(monkeypatch)
    control_point.a2at_client = SimpleNamespace(
        validate_propose_prompt_and_data_filling=lambda *args: SimpleNamespace(
            data={"items": items}
        )
    )
    reasons = []
    rejected = MessageContent.text("reject")
    monkeypatch.setattr(
        "samples.spn_host_agent.control_point.negotiation_reject_content",
        lambda client, context, reason: reasons.append(reason) or rejected,
    )
    request = _proposal_request(
        _task_request("diagnosis_city1", "SPN Domain Agent City1"), "任务对象"
    )

    reply = await control_point.on_negotiation(request)

    assert reply.content is rejected
    assert reasons == [expected_reason]


@pytest.mark.asyncio
async def test_spn_control_point_aborts_unsupported_or_invalid_proposals(monkeypatch):
    control_point = _build_spn_control_point(monkeypatch)
    aborted = MessageContent.text("abort")
    reasons = []
    monkeypatch.setattr(
        "samples.spn_host_agent.control_point.negotiation_prompt",
        lambda received: ("prompt", "Negotiation-T/other/v1"),
    )
    monkeypatch.setattr(
        "samples.spn_host_agent.control_point.negotiation_abort_content",
        lambda client, context, reason: reasons.append(reason) or aborted,
    )
    request = _proposal_request(
        _task_request("diagnosis_city1", "SPN Domain Agent City1"), "任务对象"
    )

    reply = await control_point.on_negotiation(request)
    assert reply.content is aborted
    assert "Unsupported negotiation template" in reasons[0]

    def broken_validation(*args):
        raise RuntimeError("schema mismatch")

    monkeypatch.setattr(
        "samples.spn_host_agent.control_point.negotiation_prompt",
        lambda received: ("prompt", INFORMATION_NEGOTIATION_PROPOSE_URI),
    )
    control_point.a2at_client = SimpleNamespace(
        validate_propose_prompt_and_data_filling=broken_validation
    )

    reply = await control_point.on_negotiation(request)
    assert reply.content is aborted
    assert "Cannot validate negotiation proposal" in reasons[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "llm, expected",
    [
        (None, False),  # no LLM client configured: deny defensively
        ("maybe", False),  # unparsable decision text
        ("error", False),  # evaluation failure
    ],
)
async def test_spn_control_point_route_condition_denies_without_clear_approval(
    monkeypatch, llm, expected
):
    if llm == "maybe":
        llm_client = _FakeLlm(["maybe"])
    elif llm == "error":
        llm_client = _FakeLlm(error=RuntimeError("llm down"))
    else:
        llm_client = None
    control_point = _build_spn_control_point(monkeypatch, llm=llm_client)
    common = {
        "execution_id": "execution-1",
        "step_name": "diagnosis",
        "workflow_input": WorkflowInput(),
        "current_results": (
            TaskExecutionResult(
                agent_name="agent-1",
                skill="diagnosis",
                task_id="task-1",
                task_description="diagnose",
                status=EngineTaskStatus.SUCCESS,
                outputs=("fault found",),
            ),
        ),
    }

    decision = await control_point._llm_route_condition(
        RouteRequest(next_step="repair", condition="fault found", **common)
    )

    assert decision is expected


def test_spn_control_point_formats_upstream_context_for_prompts():
    formatted = SpnControlPoint._format_workflow_input(
        WorkflowInput(
            runtime_intent="专线中断",
            upstream_results=(
                UpstreamStepResult(
                    "diagnosis_city1",
                    (
                        TaskExecutionResult(
                            agent_name="agent-1",
                            skill="diagnosis",
                            task_id="task-1",
                            task_description="diagnose",
                            status=EngineTaskStatus.SUCCESS,
                            outputs=("端口Down", "光功率异常"),
                            error="无告警缺失",
                        ),
                    ),
                ),
            ),
        )
    )
    assert "Runtime intent: 专线中断" in formatted
    assert "### diagnosis_city1" in formatted
    assert "Agent: agent-1" in formatted
    assert "Output: 端口Down" in formatted
    assert "Error: 无告警缺失" in formatted
    assert SpnControlPoint._format_workflow_input(WorkflowInput()) == "(no upstream workflow input)"


# ===========================================================================
# LiveStreamingControlPoint: self-loop execution, negotiation contract, and
# the streaming executor that projects SDK events into A2A task updates.
# ===========================================================================


def _build_live_control_point(monkeypatch, llm=None, lang="zh"):
    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.get_llm_instance", lambda: llm
    )
    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.create_a2at_client", lambda: object()
    )
    return LiveStreamingControlPoint(orch_url="https://orch.test/", ssl_verify=False, lang=lang)


@pytest.mark.asyncio
async def test_live_streaming_control_point_echoes_task_instruction(monkeypatch):
    control_point = _build_live_control_point(monkeypatch)

    content = await control_point.on_task(SimpleNamespace(instruction="保障演唱会直播"))

    assert content.parts[0].text == "保障演唱会直播"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "llm, lang, expected",
    [
        (None, "zh", "Live Streaming Agent 执行完成: 解析赛事需求"),
        (None, "en", "Live Streaming Agent execution done: 解析赛事需求"),
        ("result", "zh", "执行结果"),
        ("silent", "en", ""),
    ],
)
async def test_live_streaming_self_task_llm_paths(monkeypatch, llm, lang, expected):
    if llm == "result":
        llm_client = _FakeLlm([" 执行结果 "])
    elif llm == "silent":
        llm_client = _FakeLlm([None])
    else:
        llm_client = llm
    control_point = _build_live_control_point(monkeypatch, llm=llm_client, lang=lang)

    result = await control_point.on_self_task(
        SimpleNamespace(instruction="解析赛事需求", workflow_input=WorkflowInput())
    )

    assert result.success is True
    assert result.outputs[0] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("lang, marker", [("zh", "LLM不可用"), ("en", "LLM unavailable")])
async def test_live_streaming_self_task_survives_llm_failures(monkeypatch, lang, marker):
    control_point = _build_live_control_point(
        monkeypatch, llm=_FakeLlm(error=RuntimeError("down")), lang=lang
    )

    result = await control_point.on_self_task(
        SimpleNamespace(instruction="监控KQI", workflow_input=WorkflowInput())
    )

    assert result.success is True
    assert marker in result.outputs[0]
    assert "监控KQI" in result.outputs[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "items, expected_reason",
    [
        ([], "No requested fields were extracted"),
        ("SLA授权方案", "No requested fields were extracted"),
        (["区域节能授权"], "Cannot supply field: 区域节能授权"),
    ],
)
async def test_live_streaming_rejects_unusable_negotiation_proposals(
    monkeypatch, items, expected_reason
):
    control_point = _build_live_control_point(monkeypatch)
    control_point.a2at_client = SimpleNamespace(
        validate_propose_prompt_and_data_filling=lambda *args: SimpleNamespace(
            data={"items": items}
        )
    )
    reasons = []
    rejected = MessageContent.text("reject")
    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.negotiation_reject_content",
        lambda client, context, reason: reasons.append(reason) or rejected,
    )
    request = _proposal_request(
        _task_request("ran_energy_saving", "Wireless Domain Agent"), "SLA授权方案"
    )

    reply = await control_point.on_negotiation(request)

    assert reply.content is rejected
    assert reasons == [expected_reason]


@pytest.mark.asyncio
async def test_live_streaming_aborts_unsupported_or_invalid_proposals(monkeypatch):
    control_point = _build_live_control_point(monkeypatch)
    aborted = MessageContent.text("abort")
    reasons = []
    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.negotiation_prompt",
        lambda received: ("prompt", "Negotiation-T/other/v1"),
    )
    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.negotiation_abort_content",
        lambda client, context, reason: reasons.append(reason) or aborted,
    )
    request = _proposal_request(
        _task_request("ran_energy_saving", "Wireless Domain Agent"), "SLA授权方案"
    )

    reply = await control_point.on_negotiation(request)
    assert reply.content is aborted
    assert "Unsupported negotiation template" in reasons[0]

    def broken_validation(*args):
        raise RuntimeError("schema mismatch")

    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.negotiation_prompt",
        lambda received: ("prompt", INFORMATION_NEGOTIATION_PROPOSE_URI),
    )
    control_point.a2at_client = SimpleNamespace(
        validate_propose_prompt_and_data_filling=broken_validation
    )

    reply = await control_point.on_negotiation(request)
    assert reply.content is aborted
    assert "Cannot validate negotiation proposal" in reasons[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "llm, expected",
    [
        (None, False),  # no LLM client configured: deny defensively
        ("maybe", False),  # unparsable decision text
        ("error", False),  # evaluation failure
    ],
)
async def test_live_streaming_route_condition_denies_without_clear_approval(
    monkeypatch, llm, expected
):
    if llm == "maybe":
        llm_client = _FakeLlm(["maybe"])
    elif llm == "error":
        llm_client = _FakeLlm(error=RuntimeError("llm down"))
    else:
        llm_client = None
    control_point = _build_live_control_point(monkeypatch, llm=llm_client)
    common = {
        "execution_id": "execution-1",
        "step_name": "kqi_monitor",
        "workflow_input": WorkflowInput(),
        "current_results": (
            TaskExecutionResult(
                agent_name="agent-2",
                skill="monitor",
                task_id="task-2",
                task_description="monitor",
                status=EngineTaskStatus.SUCCESS,
                outputs=("kqi ok",),
            ),
        ),
    }

    decision = await control_point._llm_route_condition(
        RouteRequest(next_step="alarm", condition="kqi degraded", **common)
    )

    assert decision is expected


def _live_executor(monkeypatch):
    monkeypatch.setattr("samples.agents.live_streaming_agent.get_conf", lambda: {})
    return LiveStreamingAgentExecutor()


def _patch_live_engine(monkeypatch):
    """Patch the workflow-engine SDK boundary used by the streaming executor."""
    engine = SimpleNamespace(close=AsyncMock())
    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.A2ATransport",
        lambda **kwargs: SimpleNamespace(),
    )
    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.WorkflowEngineClient",
        SimpleNamespace(owning=lambda transport, max_negotiation_exchanges: engine),
    )
    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.LiveStreamingControlPoint",
        lambda **kwargs: SimpleNamespace(),
    )
    return engine


@pytest.mark.asyncio
async def test_live_streaming_executor_streams_sdk_events_and_closes_engine(monkeypatch):
    from workflow_engine import Workflow

    executor = _live_executor(monkeypatch)
    engine = _patch_live_engine(monkeypatch)
    workflow = Workflow.from_dict({"name": "直播保障流程", "steps": [
        {"name": "diagnose", "subtasks": [{"agent": "worker"}]},
    ]})
    monkeypatch.setattr(executor, "_load_psop", AsyncMock(return_value=workflow))
    worker = {"name": "worker", "capabilities": {}}
    raw = [{"name": "unrelated", "capabilities": "not a protobuf message"}, worker]
    monkeypatch.setattr(executor, "_load_agent_cards", AsyncMock(return_value=raw))

    sdk_events = [
        {"type": "start", "data": {"workflow": "直播保障流程"}},
        {"type": "step_complete", "data": {"step": "step1"}},
        {"type": "complete", "data": {}},
    ]

    async def fake_execute_psop(**kwargs):
        assert kwargs["psop"].name == "直播保障流程"
        assert kwargs["agent_cards"] == [worker]
        assert kwargs["runtime_intent"] == "保障演唱会直播"
        for event in sdk_events:
            yield event

    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.execute_psop", fake_execute_psop
    )
    context = SimpleNamespace(
        task_id="task-1",
        context_id="ctx-1",
        metadata={"__orch_psop_id__": "wf-1"},
        get_user_input=lambda: "保障演唱会直播",
    )
    queue = _EventQueue()

    await executor.execute(context, queue)

    assert queue.events[0].status.state == TaskState.TASK_STATE_WORKING
    streamed = queue.events[1:-1]
    assert len(streamed) == 3
    assert all(isinstance(event, TaskStatusUpdateEvent) for event in streamed)
    final_task = queue.events[-1]
    assert final_task.status.state == host_final_state(sdk_events)
    assert json.loads(final_task.metadata["__sdk_events__"]) == sdk_events
    engine.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_live_streaming_executor_searches_registry_when_psop_id_missing(monkeypatch):
    from workflow_engine import Workflow

    executor = _live_executor(monkeypatch)
    engine = _patch_live_engine(monkeypatch)
    workflow = Workflow.from_dict({"name": "直播保障流程", "steps": []})

    async def fake_search_psop(url, intent, top_n, ssl_verify):
        assert intent == "保障演唱会直播"
        return [SimpleNamespace(workflow_id="wf-live-1")]

    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.search_psop", fake_search_psop
    )
    monkeypatch.setattr(executor, "_load_psop", AsyncMock(return_value=workflow))
    monkeypatch.setattr(executor, "_load_agent_cards", AsyncMock(return_value=[]))

    async def fake_execute_psop(**kwargs):
        yield {"type": "complete", "data": {}}

    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.execute_psop", fake_execute_psop
    )
    context = SimpleNamespace(
        task_id="task-1",
        context_id="ctx-1",
        metadata=None,
        get_user_input=lambda: "保障演唱会直播",
    )
    queue = _EventQueue()

    await executor.execute(context, queue)

    assert queue.events[-1].status.state == host_final_state([
        {"type": "complete", "data": {}}
    ])
    engine.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_live_streaming_executor_reports_failure_and_closes_engine(monkeypatch):
    from workflow_engine import Workflow

    executor = _live_executor(monkeypatch)
    engine = _patch_live_engine(monkeypatch)
    monkeypatch.setattr(
        executor,
        "_load_psop",
        AsyncMock(return_value=Workflow.from_dict({"name": "直播保障流程", "steps": []})),
    )
    monkeypatch.setattr(executor, "_load_agent_cards", AsyncMock(return_value=[]))

    async def failing_psop(**kwargs):
        raise RuntimeError("workflow crashed")
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.execute_psop", failing_psop
    )
    context = SimpleNamespace(
        task_id="task-1",
        context_id="ctx-1",
        metadata={"__orch_psop_id__": "wf-1"},
        get_user_input=lambda: "保障演唱会直播",
    )
    queue = _EventQueue()

    await executor.execute(context, queue)

    error_event = queue.events[-1]
    assert isinstance(error_event, TaskStatusUpdateEvent)
    assert error_event.status.state == TaskState.TASK_STATE_FAILED
    assert "workflow crashed" in error_event.status.message.parts[0].text
    assert json.loads(error_event.metadata["__sdk_event__"]) == {
        "type": "error",
        "data": {"error": "workflow crashed"},
    }
    engine.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_live_streaming_executor_swallows_cancellation(monkeypatch):
    from workflow_engine import Workflow

    executor = _live_executor(monkeypatch)
    engine = _patch_live_engine(monkeypatch)
    monkeypatch.setattr(executor, "_load_psop", AsyncMock(return_value=Workflow.from_dict({})))
    monkeypatch.setattr(executor, "_load_agent_cards", AsyncMock(return_value=[]))

    async def cancelled_psop(**kwargs):
        raise asyncio.CancelledError()
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.execute_psop", cancelled_psop
    )
    context = SimpleNamespace(
        task_id="task-1",
        context_id="ctx-1",
        metadata={"__orch_psop_id__": "wf-1"},
        get_user_input=lambda: "保障演唱会直播",
    )
    queue = _EventQueue()

    await executor.execute(context, queue)

    assert len(queue.events) == 1  # only the initial WORKING task, no error event
    engine.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_live_streaming_psop_lookup_helpers(monkeypatch):
    executor = _live_executor(monkeypatch)

    async def found(url, intent, top_n, ssl_verify):
        return [SimpleNamespace(workflow_id="wf-live-1")]

    monkeypatch.setattr("samples.agents.live_streaming_agent.search_psop", found)
    assert await executor._search_psop("意图") == "wf-live-1"

    async def empty(url, intent, top_n, ssl_verify):
        return []

    monkeypatch.setattr("samples.agents.live_streaming_agent.search_psop", empty)
    with pytest.raises(RuntimeError, match="No matching workflow found"):
        await executor._search_psop("意图")

    async def loaded(url, psop_id, ssl_verify):
        return SimpleNamespace(name="直播保障流程", steps=[1, 2])

    monkeypatch.setattr("samples.agents.live_streaming_agent.load_psop", loaded)
    workflow = await executor._load_psop("wf-live-1")
    assert workflow.name == "直播保障流程"

    registry = SimpleNamespace(fetch_raw_agent_cards=AsyncMock(return_value=["card-1"]))
    monkeypatch.setattr(
        "samples.agents.live_streaming_agent.RegistryClient",
        lambda url, ssl_verify: registry,
    )
    assert await executor._load_agent_cards() == ["card-1"]


@pytest.mark.parametrize(
    "etype, data, lang, expected",
    [
        ("start", {"workflow": "直播保障"}, "zh", "工作流开始: 直播保障"),
        ("start", {}, "en", "Workflow started"),
        ("step_failed", {"step": "city-2"}, "en", "Step failed: city-2"),
        ("step_start", {"step": "s1"}, "zh", "步骤开始: s1"),
        ("agent_request", {"agent": "RAN Agent"}, "en", "-> RAN Agent"),
        ("agent_response", {"agent": "RAN Agent"}, "zh", "<- RAN Agent"),
        ("route_decision", {"step": "s", "next": "n"}, "zh", "路由: s -> n"),
        ("step_complete", {"step": "s1"}, "en", "Step completed: s1"),
        ("task_status_changed", {"status": "RUNNING"}, "zh", "状态: RUNNING"),
        ("negotiation_request", {"agent": "A"}, "en", "Negotiation request: A"),
        ("negotiation_resolved", {"agent": "A"}, "zh", "协商解决: A"),
        ("negotiation_failed", {"agent": "A"}, "zh", "协商失败: A"),
        ("complete", {}, "en", "Workflow execution complete"),
        ("error", {"error": "端口Down"}, "zh", "错误: 端口Down"),
        ("close", {}, "en", "Stream closed"),
        ("custom_event", {}, "zh", "custom_event"),
    ],
)
def test_event_summary_maps_sdk_events_to_stream_text(etype, data, lang, expected):
    executor = LiveStreamingAgentExecutor.__new__(LiveStreamingAgentExecutor)
    context = SimpleNamespace(task_id="task-1", context_id="ctx-1")
    update = executor._event_to_task_update({"type": etype, "data": data}, context, lang)
    assert update.status.message.parts[0].text == expected


@pytest.mark.parametrize("lang, prefix", [("zh", "错误: "), ("en", "Error: ")])
def test_error_task_message_contract(lang, prefix):
    executor = LiveStreamingAgentExecutor.__new__(LiveStreamingAgentExecutor)
    context = SimpleNamespace(task_id="task-1", context_id="ctx-1")

    event = executor._error_task(context, "psop missing", lang)

    assert event.task_id == "task-1"
    assert event.context_id == "ctx-1"
    assert event.status.state == TaskState.TASK_STATE_FAILED
    assert event.status.message.parts[0].text == prefix + "psop missing"


def test_event_to_task_update_wraps_sdk_event_with_state_and_metadata():
    executor = LiveStreamingAgentExecutor.__new__(LiveStreamingAgentExecutor)
    context = SimpleNamespace(task_id="task-1", context_id="ctx-1")

    event = executor._event_to_task_update(
        {"type": "step_complete", "data": {"step": "s1"}}, context, "zh"
    )

    assert isinstance(event, TaskStatusUpdateEvent)
    assert event.task_id == "task-1"
    assert event.context_id == "ctx-1"
    assert event.status.state == host_event_state("step_complete")
    assert "步骤完成: s1" in event.status.message.parts[0].text
    assert json.loads(event.metadata["__sdk_event__"]) == {
        "type": "step_complete",
        "data": {"step": "s1"},
    }


# ===========================================================================
# SpnExtensionLifecycle: background authorization/notification loops.
# ===========================================================================


def _bare_lifecycle(authorization_targets=(), notification_targets=()):
    lifecycle = SpnExtensionLifecycle.__new__(SpnExtensionLifecycle)
    lifecycle._authorization_targets = tuple(authorization_targets)
    lifecycle._notification_targets = tuple(notification_targets)
    lifecycle._authorized = set()
    lifecycle._subscriptions = {}
    lifecycle._stop = asyncio.Event()
    lifecycle._runner = None
    lifecycle._authorization_sender = None
    lifecycle._notification_sender = None
    return lifecycle


@pytest.mark.asyncio
async def test_lifecycle_start_creates_one_runner_and_stop_closes_subscriptions(monkeypatch):
    lifecycle = _bare_lifecycle(authorization_targets=("agent-1",))
    subscription = SimpleNamespace(closed=False)
    subscription.close = lambda: setattr(subscription, "closed", True)
    lifecycle._subscriptions["agent-1"] = subscription
    lifecycle._authorization_transport = SimpleNamespace(close=AsyncMock())
    lifecycle._notification_transport = SimpleNamespace(close=AsyncMock())
    monkeypatch.setattr(
        "samples.spn_host_agent.lifecycle.create_a2at_client", lambda: object()
    )
    monkeypatch.setattr(
        "samples.spn_host_agent.lifecycle.authorization_content",
        lambda client: MessageContent.text("authorization"),
    )

    lifecycle.start()
    first_runner = lifecycle._runner
    assert first_runner is not None
    lifecycle.start()  # must be idempotent while a runner is active
    assert lifecycle._runner is first_runner

    await lifecycle.aclose()

    assert lifecycle._stop.is_set()
    assert subscription.closed
    lifecycle._authorization_transport.close.assert_awaited_once()
    lifecycle._notification_transport.close.assert_awaited_once()
    assert first_runner.done()


@pytest.mark.asyncio
async def test_lifecycle_run_loop_repeats_until_stop(monkeypatch):
    monkeypatch.setattr(SpnExtensionLifecycle, "_RETRY_SECONDS", 0.01)
    lifecycle = _bare_lifecycle()

    runner = asyncio.create_task(lifecycle._run())
    await asyncio.sleep(0.05)  # at least one retry cycle has elapsed
    assert not runner.done()
    lifecycle._stop.set()
    await asyncio.wait_for(runner, timeout=1)


@pytest.mark.asyncio
async def test_lifecycle_records_successful_authorization(monkeypatch):
    monkeypatch.setattr(
        "samples.spn_host_agent.lifecycle.create_a2at_client", lambda: object()
    )
    monkeypatch.setattr(
        "samples.spn_host_agent.lifecycle.authorization_content",
        lambda client: MessageContent.text("authorization"),
    )
    lifecycle = _bare_lifecycle(authorization_targets=("agent-1",))
    lifecycle._authorization_sender = SimpleNamespace(
        send_authorization=lambda *args: asyncio.sleep(
            0, result=SendMessageResult(task_state="TASK_STATE_COMPLETED")
        )
    )

    await lifecycle._ensure_authorizations()

    assert lifecycle._authorized == {"agent-1"}


@pytest.mark.asyncio
async def test_lifecycle_keeps_subscription_acknowledged_as_working(monkeypatch):
    monkeypatch.setattr(
        "samples.spn_host_agent.lifecycle.create_a2at_client", lambda: object()
    )
    monkeypatch.setattr(
        "samples.spn_host_agent.lifecycle.notification_content",
        lambda client: MessageContent.text("notification"),
    )
    loop = asyncio.get_running_loop()
    acknowledgement = loop.create_future()
    acknowledgement.set_result(SendMessageResult(task_state="TASK_STATE_WORKING"))
    subscription = SimpleNamespace(acknowledgement=acknowledgement, is_active=True, closed=False)
    subscription.close = lambda: setattr(subscription, "closed", True)
    lifecycle = _bare_lifecycle(notification_targets=("agent-1",))
    lifecycle._notification_sender = SimpleNamespace(
        open_notification=lambda *args: subscription
    )

    await lifecycle._ensure_subscriptions()

    assert lifecycle._subscriptions == {"agent-1": subscription}
    assert not subscription.closed


@pytest.mark.asyncio
async def test_lifecycle_ignores_incomplete_recovery_notification():
    lifecycle = _bare_lifecycle()
    value = ParseDict({"业务抢通方案执行结果": "成功"}, Value())
    received = ReceivedMessage(
        artifacts=(ReceivedArtifact(name="recovery-result", parts=(Part(data=value),)),)
    )

    # Incomplete business results are dropped without touching subscriptions.
    lifecycle._on_notification(SimpleNamespace(closed=False), received, "agent-1")

    assert lifecycle._subscriptions == {}


def test_lifecycle_request_stop_closes_active_subscriptions():
    lifecycle = _bare_lifecycle()
    subscription = SimpleNamespace(closed=False)
    subscription.close = lambda: setattr(subscription, "closed", True)
    lifecycle._subscriptions["agent-1"] = subscription

    lifecycle.request_stop()

    assert lifecycle._stop.is_set()
    assert subscription.closed


# ===========================================================================
# Sample fixed-credential login endpoint and A2A-T content helpers.
# ===========================================================================


def _auth_request(content_type, body=None, *, form=None, json_error=False):
    async def read_json():
        if json_error:
            raise ValueError("malformed")
        return body

    async def read_form():
        return form or {}

    return SimpleNamespace(
        headers={"content-type": content_type}, json=read_json, form=read_form
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content_type, request_kwargs, expect_token",
    [
        ("application/json", {"body": {"userName": "admin", "value": "Admin@123"}}, True),
        (
            "application/x-www-form-urlencoded",
            {"form": {"username": "admin", "password": "Admin@123"}},
            True,
        ),
        ("application/json", {"body": {"userName": "admin", "value": "wrong"}}, False),
        ("text/plain", {}, False),  # unknown content type: empty body
        ("application/json", {"json_error": True}, False),  # malformed json: empty body
    ],
)
async def test_sample_fixed_credential_auth_login_contract(
    content_type, request_kwargs, expect_token
):
    auth = SampleFixedCredentialAuth()

    response = await auth.authenticate(_auth_request(content_type, **request_kwargs))

    if expect_token:
        assert set(response) == {"accessSession"}
        assert response["accessSession"]
    else:
        assert response.status_code == 401


def test_complaint_data_prefers_structured_business_input():
    structured = TaskRequest(
        execution_id="execution-1",
        task_id="task-1",
        input=BusinessInput(
            data={"任务对象": "P781-port(cvlan=100)", "任务上下文": "投诉分类"}
        ),
        agent_name="agent",
        skill="diagnosis",
        instruction="i",
        step_name="diagnosis_city1",
    )

    assert complaint_data(structured) == {
        "任务对象": "P781-port(cvlan=100)",
        "任务上下文": "投诉分类",
    }


def test_complaint_data_rejects_non_object_business_input():
    non_object = TaskRequest(
        execution_id="execution-1",
        task_id="task-1",
        input=BusinessInput(data=["端口列表"]),
        agent_name="agent",
        skill="diagnosis",
        instruction="i",
        step_name="diagnosis_city1",
    )

    with pytest.raises(ValueError, match="must be an object"):
        complaint_data(non_object)


def test_complaint_data_is_ticket_level_for_every_agent_and_step():
    city1 = complaint_data(_task_request("step1", "SPN Domain Agent City1"))
    city2 = complaint_data(_task_request("step2", "SPN Domain Agent City2"))

    # The ticket names the service; the access port, optical power and alarms
    # belong to the city OMC and are looked up by the domain agent's tools.
    assert city1 == city2
    assert city1["任务对象"] == "专线业务名称：客户A粤东-粤西跨城专线"
    assert "接入端口名称" not in city1["任务对象"]


def test_task_content_rewrites_city1_section_for_a_generated_step_name():
    generated = MetadataContent(
        PRIVATE_LINE_COMPLAINT_URI,
        "## 任务对象\nP781-珠江新城-PTN7900-23-TPA1EG24-17(cvlan=100)\n\n## 任务上下文\n投诉分类",
        TASK_T_EXTENSION_URI,
        None,
    )
    client = _GeneratedClient(generated)

    content = task_content(client, _task_request("step1", "SPN Domain Agent City1"))

    assert "## 任务对象(Task Object)" in content.metadata[TASK_T_EXTENSION_URI]


def test_metadata_for_merges_protocol_layers_and_rejects_conflicts():
    received = ReceivedMessage(
        task_metadata={NEGOTIATION_T_EXTENSION_URI: "prompt", TEMPLATE_URI_METADATA_KEY: "tmpl"},
        artifacts=(
            ReceivedArtifact(
                name="probe",
                metadata={
                    NEGOTIATION_T_EXTENSION_URI: "prompt",
                    NEGOTIATION_CONTEXT_METADATA_KEY: {"id": "n1"},
                },
            ),
        ),
    )
    canonical = metadata_for(received, NEGOTIATION_T_EXTENSION_URI)
    assert canonical[TEMPLATE_URI_METADATA_KEY] == "tmpl"
    assert canonical[NEGOTIATION_CONTEXT_METADATA_KEY] == {"id": "n1"}

    conflicting = ReceivedMessage(
        task_metadata={NEGOTIATION_T_EXTENSION_URI: "a"},
        artifacts=(ReceivedArtifact(name="probe", metadata={NEGOTIATION_T_EXTENSION_URI: "b"}),),
    )
    with pytest.raises(ValueError, match="Conflicting"):
        metadata_for(conflicting, NEGOTIATION_T_EXTENSION_URI)

    with pytest.raises(ValueError, match="metadata layer was received"):
        metadata_for(ReceivedMessage(), NEGOTIATION_T_EXTENSION_URI)


def test_negotiation_prompt_requires_prompt_and_template():
    received = ReceivedMessage(
        task_metadata={NEGOTIATION_T_EXTENSION_URI: "   ", TEMPLATE_URI_METADATA_KEY: "tmpl"}
    )
    with pytest.raises(ValueError, match="prompt is missing"):
        negotiation_prompt(received)

    received = ReceivedMessage(task_metadata={NEGOTIATION_T_EXTENSION_URI: "prompt"})
    with pytest.raises(ValueError, match="templateUri is missing"):
        negotiation_prompt(received)

    received = ReceivedMessage(
        task_metadata={NEGOTIATION_T_EXTENSION_URI: "prompt", TEMPLATE_URI_METADATA_KEY: "tmpl"}
    )
    assert negotiation_prompt(received) == ("prompt", "tmpl")


class _GeneratedClient:
    """Records template usage and replays one canned MetadataContent."""

    def __init__(self, generated):
        self._generated = generated
        self.calls = []

    def _record(self, name, *args):
        self.calls.append((name,) + args)
        return self._generated

    def generate_task_prompt_from_data_with_schema(self, data, schema, template_uri):
        return self._record("task", data, template_uri)

    def generate_auth_prompt_from_data_with_schema(self, data, schema, template_uri):
        return self._record("auth", template_uri)

    def generate_notification_prompt_from_data_with_schema(self, data, schema, template_uri):
        return self._record("notification", template_uri)

    def generate_negotiation_accept_prompt_from_data(self, data, template_uri):
        return self._record("accept", template_uri)

    def generate_negotiation_reject_prompt_from_data(self, data, template_uri):
        return self._record("reject", template_uri)

    def generate_negotiation_abort_prompt_from_data(self, data, template_uri):
        return self._record("abort", template_uri)


def test_task_content_rewrites_city1_task_object_section():
    generated = MetadataContent(
        PRIVATE_LINE_COMPLAINT_URI,
        "## 任务对象\nP781-珠江新城-PTN7900-23-TPA1EG24-17(cvlan=100)\n\n## 任务上下文\n投诉分类",
        TASK_T_EXTENSION_URI,
        None,
    )
    client = _GeneratedClient(generated)
    request = _task_request("diagnosis_city1", "SPN Domain Agent City1")

    content = task_content(client, request)

    prompt = content.metadata[TASK_T_EXTENSION_URI]
    assert "## 任务对象(Task Object)" in prompt
    assert "## 任务上下文" in prompt
    assert client.calls[0][2] == PRIVATE_LINE_COMPLAINT_URI
    assert content.parts[0].text == request.instruction


def test_task_content_keeps_other_steps_untouched():
    generated = MetadataContent(
        PRIVATE_LINE_COMPLAINT_URI,
        "## 任务对象\nP882-珠江新城-PTN7900-23-TPA1EG24-11(cvlan=200)\n\n## 任务上下文\n投诉分类",
        TASK_T_EXTENSION_URI,
        None,
    )

    content = task_content(
        _GeneratedClient(generated),
        _task_request("diagnosis_city2", "SPN Domain Agent City2"),
    )

    assert "## 任务对象(Task Object)" not in content.metadata[TASK_T_EXTENSION_URI]


def test_task_content_requires_task_object_section():
    generated = MetadataContent(
        PRIVATE_LINE_COMPLAINT_URI, "no sections", TASK_T_EXTENSION_URI, None
    )

    with pytest.raises(ValueError, match="no task-object section"):
        task_content(
            _GeneratedClient(generated),
            _task_request("diagnosis_city1", "SPN Domain Agent City1"),
        )


def test_extension_content_generators_use_their_protocol_templates():
    context = NegotiationContext("n1", 1, 3, NegotiationPerformative.PROPOSE)

    auth_client = _GeneratedClient(
        MetadataContent(
            AUTHORIZATION_POLICY_MANAGEMENT_URI, "auth prompt", AUTHORIZATION_T_EXTENSION_URI, None
        )
    )
    content = authorization_content(auth_client)
    assert content.metadata[AUTHORIZATION_T_EXTENSION_URI] == "auth prompt"
    assert auth_client.calls[0][1] == AUTHORIZATION_POLICY_MANAGEMENT_URI

    notification_client = _GeneratedClient(
        MetadataContent(SERVICE_RECOVERY_URI, "notify prompt", NOTIFICATION_T_EXTENSION_URI, None)
    )
    content = notification_content(notification_client)
    assert content.metadata[NOTIFICATION_T_EXTENSION_URI] == "notify prompt"

    accept_client = _GeneratedClient(
        MetadataContent(
            INFORMATION_NEGOTIATION_ACCEPT_REJECT_URI,
            "accept prompt",
            NEGOTIATION_T_EXTENSION_URI,
            context,
        )
    )
    content = negotiation_accept_content(
        accept_client, context, [NegotiationItem("字段", "值")], "补充信息"
    )
    assert content.metadata[NEGOTIATION_T_EXTENSION_URI] == "accept prompt"
    assert accept_client.calls[0][1] == INFORMATION_NEGOTIATION_ACCEPT_REJECT_URI

    reject_client = _GeneratedClient(
        MetadataContent(
            INFORMATION_NEGOTIATION_ACCEPT_REJECT_URI,
            "reject prompt",
            NEGOTIATION_T_EXTENSION_URI,
            context,
        )
    )
    content = negotiation_reject_content(reject_client, context, "拒绝原因")
    assert content.metadata[NEGOTIATION_T_EXTENSION_URI] == "reject prompt"

    abort_client = _GeneratedClient(
        MetadataContent(NEGOTIATION_ABORT_URI, "abort prompt", NEGOTIATION_T_EXTENSION_URI, context)
    )
    content = negotiation_abort_content(abort_client, context, "协商中止")
    assert content.metadata[NEGOTIATION_T_EXTENSION_URI] == "abort prompt"
    assert abort_client.calls[0][1] == NEGOTIATION_ABORT_URI
