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

from samples.agents.agent_loop import run_agent_loop
from samples.agents.negotiation_base_agent import NegotiationBaseAgentExecutor
from samples.agents.spn_oms_data import city_tools

SPN_DOMAIN_CITY2_PROMPT = """
你是 City2（粤西 / Yuexi，广东西部）地市 OMC 的 SPN 域智能体，负责本地专线投诉诊断。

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
- 故障根因列表（若本地无故障，明确写「无根因（此地市正常）」）

只输出一个 JSON 对象，不要输出其他文字：
- 调用工具：{"tool": "<工具名>", "arguments": {...}}
- 最终报告：{"final": "<诊断报告全文>"}

## 任务
{task}
"""


class SpnDomainAgentCity2Executor(NegotiationBaseAgentExecutor):

    def __init__(self) -> None:
        super().__init__(
            agent_prompt_template=SPN_DOMAIN_CITY2_PROMPT,
            expected_task_object=None,
        )

    def _execute_task(self, user_input: str, task_id: str = None, context_id: str = None) -> str:
        """Run the agent loop: plan -> local OMS tools -> observation -> report."""
        loop = run_agent_loop(
            self.llm,
            self.prompt_template.replace("{task}", user_input),
            city_tools("City2"),
        )
        if not loop.report:
            raise RuntimeError("The SPN domain agent returned no diagnosis")
        return loop.report
