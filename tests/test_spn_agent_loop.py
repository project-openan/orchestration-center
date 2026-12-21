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

"""The SPN domain agents' OMS tools and prompt-driven agent loop."""

from types import SimpleNamespace

import pytest

from samples.agents.agent_loop import AgentLoopResult, ToolCall, run_agent_loop
from samples.agents.spn_domain_agent import SpnDomainAgentExecutor
from samples.agents.spn_domain_agent_city2 import SpnDomainAgentCity2Executor
from samples.agents.spn_oms_data import (
    city_tools,
    list_local_services,
    query_port_health,
)


class _ScriptedLlm:
    def __init__(self, answers):
        self._answers = iter(answers)
        self.prompts = []

    def ask_llm(self, prompt):
        self.prompts.append(prompt)
        return None, next(self._answers)


def test_city_oms_evidence_differs_by_city_not_by_prompt():
    city1 = list_local_services("City1")
    city2 = list_local_services("City2")

    assert city1[0]["port"].startswith("P781-")
    assert city2[0]["port"].startswith("P882-")

    health1 = query_port_health("City1", city1[0]["port"])
    health2 = query_port_health("City2", city2[0]["port"])
    assert health1["status"] == "down"
    assert health1["optical_power_dbm"] == -28.0
    assert "光模块" in health1["alarms"][0]
    assert health2["status"] == "up"
    assert health2["alarms"] == []


def test_oms_tools_reject_unknown_city_or_port():
    with pytest.raises(ValueError, match="Unknown city OMC"):
        list_local_services("City9")
    with pytest.raises(ValueError, match="not in the City2 OMC inventory"):
        query_port_health("City2", "P781-unknown")


def test_agent_loop_runs_tools_then_returns_the_final_report():
    llm = _ScriptedLlm([
        '{"tool": "list_local_services", "arguments": {}}',
        '{"tool": "query_port_health", "arguments": {"port": "P781-珠江新城-PTN7900-23-TPA1EG24-17"}}',
        '{"final": "诊断报告：端口 Down"}',
    ])

    result = run_agent_loop(llm, "你是域智能体。", city_tools("City1"))

    assert result.report == "诊断报告：端口 Down"
    assert [call.tool for call in result.tool_calls] == [
        "list_local_services", "query_port_health",
    ]
    assert result.tool_calls[1].result["status"] == "down"
    assert "观察（list_local_services）" in llm.prompts[1]
    assert "观察（query_port_health）" in llm.prompts[2]


def test_agent_loop_recovers_from_unknown_tool_and_tool_error():
    llm = _ScriptedLlm([
        '{"tool": "no_such_tool", "arguments": {}}',
        '{"tool": "query_port_health", "arguments": {"port": "nope"}}',
        '{"final": "报告"}',
    ])

    result = run_agent_loop(llm, "p", city_tools("City2"))

    assert result.report == "报告"
    assert result.tool_calls == ()
    assert "未知工具" in llm.prompts[1]
    assert "调用失败" in llm.prompts[2]


def test_agent_loop_accepts_fenced_json():
    llm = _ScriptedLlm(['```json\n{"final": "fenced report"}\n```'])
    result = run_agent_loop(llm, "p", {})
    assert result.report == "fenced report"


def _fake_agent_runtime(monkeypatch, answers):
    """Construct a real executor with a scripted LLM and no A2A-T server."""
    llm = _ScriptedLlm(answers)
    monkeypatch.setattr(
        "samples.agents.negotiation_base_agent.get_llm_instance", lambda: llm
    )
    monkeypatch.setattr(
        "samples.agents.negotiation_base_agent.create_a2at_server", lambda: object()
    )
    return llm


def test_city1_domain_agent_diagnoses_from_tool_evidence(monkeypatch):
    llm = _fake_agent_runtime(monkeypatch, [
        '{"tool": "list_local_services", "arguments": {}}',
        '{"tool": "query_port_health", "arguments": {"port": "P781-珠江新城-PTN7900-23-TPA1EG24-17"}}',
        '{"final": "诊断结果：端口 P781 Down，光功率 -28dBm，光模块故障"}',
    ])
    executor = SpnDomainAgentExecutor()
    published = []
    monkeypatch.setattr(executor, "_self_trigger_recovery", lambda *args: published.append(args))

    report = executor._execute_task(
        "任务对象：专线业务名称：客户A粤东-粤西跨城专线", "task-1", "ctx-1"
    )

    assert report.startswith("诊断结果：")
    assert len(published) == 1
    port, task_input, task_id = published[0]
    assert port == "P781-珠江新城-PTN7900-23-TPA1EG24-17"
    assert "接入端口名称" not in task_input
    assert task_id == "task-1"
    assert "City1" in llm.prompts[0]


def test_city2_domain_agent_uses_its_own_oms_tools(monkeypatch):
    llm = _fake_agent_runtime(monkeypatch, [
        '{"tool": "list_local_services", "arguments": {}}',
        '{"tool": "query_port_health", "arguments": {"port": "P882-珠江新城-PTN7900-23-TPA1EG24-11"}}',
        '{"final": "City2 正常"}',
    ])
    executor = SpnDomainAgentCity2Executor()

    report = executor._execute_task("任务对象：专线业务名称：客户A粤东-粤西跨城专线")

    assert report == "City2 正常"
    # the evidence the model saw came from the City2 OMC tools
    assert "P882-" in llm.prompts[1]
    assert "P781-" not in llm.prompts[1]
    assert "City2" in llm.prompts[0]


def test_spn_agent_executor_accepts_injected_tools_and_loop_runner(monkeypatch):
    _fake_agent_runtime(monkeypatch, [])
    seen = {}
    health = {"port": "P", "status": "up", "alarms": [], "optical_power_dbm": -18}
    loop_result = AgentLoopResult("injected report", (ToolCall("query_port_health", {"port": "P"}, health),))

    def runner(llm, prompt, tools):
        seen["prompt"] = prompt
        seen["tools"] = tools
        return loop_result

    executor = SpnDomainAgentExecutor(
        tools=lambda: {"ping": lambda: "pong"},
        loop_runner=runner,
    )

    assert executor._execute_task("任务文本") == "injected report"
    assert set(seen["tools"]) == {"ping"}
    assert "任务文本" in seen["prompt"]


def test_invalid_actions_are_retried_with_a_limit():
    invalid = ['{"tool":broken', '{"final":123}', '{"final":"ok","tool":"query_port_health"}']
    assert run_agent_loop(_ScriptedLlm(invalid + ['{"final":"valid"}']), "p", {}).report == "valid"
    with pytest.raises(RuntimeError, match="max_steps"):
        run_agent_loop(_ScriptedLlm(invalid), "p", {}, max_steps=3)


def test_report_without_health_evidence_cannot_trigger_recovery(monkeypatch):
    _fake_agent_runtime(monkeypatch, ['{"final":"unverified"}'])
    agent = SpnDomainAgentExecutor()
    monkeypatch.setattr(agent, "_self_trigger_recovery", lambda *_: pytest.fail("unexpected recovery"))
    with pytest.raises(RuntimeError, match="evidence"):
        agent._execute_task("diagnose")


@pytest.mark.parametrize("name", ["City10", "City1 / City2", "remote"])
def test_city_is_not_inferred_from_partial_or_ambiguous_names(name):
    from samples.spn_host_agent.content import _complaint_city
    request = SimpleNamespace(agent_name=name, instruction="粤东-粤西", step_name="diagnosis_city1")
    assert _complaint_city(request) is None

@pytest.mark.parametrize("status,alarms", [("up", []), ("down", ["unrelated alarm"])])
def test_non_matching_health_never_triggers_recovery(monkeypatch, status, alarms):
    _fake_agent_runtime(monkeypatch, [])
    agent = SpnDomainAgentExecutor()
    monkeypatch.setattr(agent, "_self_trigger_recovery", lambda *_: pytest.fail("unexpected recovery"))
    agent._after_report({"port": "P", "status": status, "alarms": alarms}, "complaint", "task")


@pytest.mark.parametrize("policy", [None, "未授权光模块更换", "禁止业务抢通", "授权",
    "业务场景是业务投诉诊断，处置类型是业务抢通，操作名称是光模块更换，有效期是2020-01-01~2021-01-01"])
def test_missing_or_expired_grant_is_not_authorization(monkeypatch, policy):
    _fake_agent_runtime(monkeypatch, [])
    agent = SpnDomainAgentExecutor()
    agent._authorization_policy = policy
    results: list[dict] = []
    monkeypatch.setattr(agent, "push_notification_result", results.append)
    agent._self_trigger_recovery("P", "complaint", "task")
    assert results[0]["是否已授权OMC自动抢通"] == "否"
    assert results[0]["业务抢通方案执行结果"] == "失败"
