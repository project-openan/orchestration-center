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

"""Shared SPN domain agent executor: a prompt-driven loop over city OMC tools.

Subclasses declare ``CITY`` and ``PROMPT``; everything else — the A2A-T
protocol (Task-T / negotiation / authorization / notification) and the agent
loop — is shared.  The tool set and the loop runner default to the city's own
OMS tools and :func:`run_agent_loop`, and may be injected for tests.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from samples.agents.agent_loop import AgentLoopResult, run_agent_loop
from samples.agents.negotiation_base_agent import NegotiationBaseAgentExecutor
from samples.agents.spn_oms_data import city_tools


class SpnAgentLoopExecutor(NegotiationBaseAgentExecutor):
    """A domain agent that diagnoses its own city through local OMC tools."""

    CITY: str = ""
    PROMPT: str = ""

    def __init__(
        self,
        *,
        tools: Callable[[], Mapping[str, Callable[..., Any]]] | None = None,
        loop_runner: Callable[..., AgentLoopResult] | None = None,
    ) -> None:
        super().__init__(
            agent_prompt_template=self.PROMPT,
            expected_task_object=None,
        )
        self._tools = tools or (lambda: city_tools(self.CITY))
        self._loop_runner = loop_runner or run_agent_loop

    def _execute_task(self, user_input: str, task_id: str | None = None, context_id: str | None = None) -> str:
        """Run the agent loop: plan -> local OMC tools -> observation -> report."""
        loop = self._loop_runner(
            self.llm,
            self.prompt_template.replace("{task}", user_input),
            self._tools(),
        )
        if not loop.report:
            raise RuntimeError("The SPN domain agent returned no diagnosis")
        health = self._health_evidence(loop)
        self._after_report(health, user_input, task_id)
        return loop.report

    @staticmethod
    def _health_evidence(loop: AgentLoopResult) -> dict[str, Any]:
        """Require an actual successful lookup, never a port inferred from model text."""
        for call in reversed(loop.tool_calls):
            if call.tool != "query_port_health":
                continue
            result = call.result
            port = call.arguments.get("port")
            if (isinstance(result, dict) and isinstance(port, str) and port.strip()
                    and result.get("port") == port and result.get("status") in ("up", "down")
                    and isinstance(result.get("alarms"), list)
                    and isinstance(result.get("optical_power_dbm"), (float, int))):
                return result
            break
        raise RuntimeError("Missing or invalid OMC port health evidence")

    def _after_report(self, health: dict[str, Any], user_input: str, task_id: str | None) -> None:
        """Optional action after a verified diagnosis."""
