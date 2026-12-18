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

import re
from datetime import UTC, datetime

from loguru import logger

from samples.agents.agent_loop import run_agent_loop
from samples.agents.negotiation_base_agent import NegotiationBaseAgentExecutor
from samples.agents.spn_oms_data import city_tools

SPN_DOMAIN_PROMPT = """
你是 City1（粤东 / Yuedong，广东东部）地市 OMC 的 SPN 域智能体，负责本地专线投诉诊断。

你有以下本地 OMC 工具（通过 JSON 调用）：
- list_local_services()：列出本地专线业务及其接入端口
- query_port_health(port)：查询指定接入端口的状态、光功率与告警

工作方式：
1. 先调用工具取证，看到「观察」后再决定下一步；结论必须与工具返回的数据一致。
2. 不要猜测；如果工具查不到，请如实说明。
3. 证据齐全后给出最终报告。

最终报告用中文，包含：
- 诊断结果类型
- 诊断结果详细信息（端口状态、光功率、告警）
- 修复建议
- 故障根因列表（根因名称、详细描述、修复建议、资源对象标识、资源对象类型、资源对象名称、详细位置）

只输出一个 JSON 对象，不要输出其他文字：
- 调用工具：{"tool": "<工具名>", "arguments": {...}}
- 最终报告：{"final": "<诊断报告全文>"}

## 任务
{task}
"""

RECOVERY_PROMPT = """
你是SPN领域粤东OMC抢通执行专家。用一句话报告抢通成功结果，提及粤东OMC端口恢复Up、专线业务恢复。中文。

诊断信息：
{diagnosis}
"""


class SpnDomainAgentExecutor(NegotiationBaseAgentExecutor):

    def __init__(self) -> None:
        super().__init__(
            agent_prompt_template=SPN_DOMAIN_PROMPT,
            expected_task_object=None,
        )

    def _execute_task(self, user_input: str, task_id: str = None, context_id: str = None) -> str:
        """Run the agent loop: plan -> local OMS tools -> observation -> report."""
        loop = run_agent_loop(
            self.llm,
            self.prompt_template.replace("{task}", user_input),
            city_tools("City1"),
        )
        diagnosis = loop.report
        if not diagnosis:
            raise RuntimeError("The SPN domain agent returned no diagnosis")
        self._self_trigger_recovery(
            diagnosis,
            self._recovery_input(loop.tool_calls, user_input),
            task_id,
        )
        return diagnosis

    @staticmethod
    def _recovery_input(tool_calls, task_input: str) -> str:
        """Remember the local port the OMS tools returned, for the recovery push."""
        port = ""
        for call in tool_calls:
            result = call.result
            if isinstance(result, dict) and result.get("port"):
                port = str(result["port"])
                break
            if isinstance(result, list):
                for item in result:
                    if isinstance(item, dict) and item.get("port"):
                        port = str(item["port"])
                        break
                if port:
                    break
        return f"接入端口名称：{port}\n{task_input}" if port else task_input

    def _self_trigger_recovery(
        self,
        diagnosis_result: str,
        task_input: str,
        task_id: str | None,
    ) -> None:
        """Check authorization whitelist and execute recovery if authorized.

        Mirrors Java's selfTriggerRecovery: checks the pre-positioned
        Authorization-T whitelist policy, executes recovery if the fault
        matches the whitelist, and pushes the result via Notification-T.
        """
        policy = self.get_authorization_policy()
        in_whitelist = (
            policy is not None
            and policy != ""
            and ("业务抢通" in policy or "光模块" in policy or "授权" in policy)
        )
        port = self._extract_value(task_input, "接入端口名称")
        event_id = self._extract_value(task_input, "OSS侧事件流水号")
        if in_whitelist:
            logger.info("[SPN-Domain-Agent] Fault in whitelist, self-triggering recovery")
            recovery_result = self._llm_recovery(diagnosis_result)
            logger.info(
                f"[SPN-Domain-Agent] Recovery result reported via Notification-T: {recovery_result}"
            )
            result = "成功"
            failure_reason = ""
            authorized = "是"
        else:
            logger.info("[SPN-Domain-Agent] Fault not in whitelist, refusing recovery")
            recovery_result = "操作不在白名单内，拒绝执行抢通。"
            result = "失败"
            failure_reason = recovery_result
            authorized = "否"
        self.push_notification_result({
            "业务抢通方案执行状态": "已结束",
            "投诉诊断任务流水号": task_id or "unknown-task",
            "OSS侧事件流水号": event_id or "unknown-event",
            "接入端口名称": port or "unknown-port",
            "是否已授权OMC自动抢通": authorized,
            "业务抢通方案名称": "光模块更换及端口恢复",
            "业务抢通方案详情": recovery_result,
            "业务抢通方案执行结束时间": datetime.now(UTC).isoformat(),
            "业务抢通方案执行结果": result,
            "业务抢通方案执行失败原因": failure_reason,
        })

    @staticmethod
    def _extract_value(task_input: str, label: str) -> str:
        match = re.search(rf"{re.escape(label)}[：:]\s*[\"“]?([^；\n\"”]+)", task_input)
        return match.group(1).strip() if match else ""

    def _llm_recovery(self, diagnosis: str) -> str:
        """Generate recovery result via LLM."""
        prompt = RECOVERY_PROMPT.format(diagnosis=diagnosis)
        try:
            _, result = self.llm.ask_llm(prompt)
            if result:
                return result
        except Exception as e:
            logger.warning(f"[SPN-Domain-Agent] LLM recovery failed: {e}")
        return "粤东OMC端口光模块已更换，端口恢复Up，专线业务恢复正常。"
