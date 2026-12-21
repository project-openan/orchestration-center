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
from datetime import UTC, date, datetime
from typing import Any

from loguru import logger

from samples.agents.spn_agent_loop_executor import SpnAgentLoopExecutor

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


def _allows_recovery(policy: str | None, today: date) -> bool:
    """Match the complete sample grant and its validity window, failing closed."""
    grant = re.fullmatch(
        r"(?:1\.\s*)?业务场景是业务投诉诊断，处置类型是业务抢通，操作名称是光模块更换，"
        r"有效期是(\d{4}-\d{2}-\d{2})~(\d{4}-\d{2}-\d{2})",
        (policy or "").strip(),
    )
    if not grant:
        return False
    try:
        return date.fromisoformat(grant[1]) <= today <= date.fromisoformat(grant[2])
    except ValueError:
        return False


class SpnDomainAgentExecutor(SpnAgentLoopExecutor):
    """City1 (粤东 / Yuedong) SPN domain agent."""

    CITY = "City1"
    PROMPT = SPN_DOMAIN_PROMPT

    def _after_report(self, health: dict[str, Any], user_input: str, task_id: str | None) -> None:
        if health["status"] == "down" and any(
            isinstance(alarm, str) and "光模块故障" in alarm for alarm in health["alarms"]
        ):
            self._self_trigger_recovery(health["port"], user_input, task_id)

    def _self_trigger_recovery(self, port: str, task_input: str, task_id: str | None) -> None:
        """Simulate replacement only for an authorized, confirmed optical fault."""
        in_whitelist = _allows_recovery(self.get_authorization_policy(), datetime.now(UTC).date())
        event_id = self._extract_value(task_input, "OSS侧事件流水号")
        if in_whitelist:
            logger.info("[SPN-Domain-Agent] Fault in whitelist, self-triggering recovery")
            recovery_result = f"模拟抢通：已更换端口 {port} 的光模块，端口恢复 Up。"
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
