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

"""A small prompt-driven agent loop: plan -> tool -> observe -> ... -> final.

The sample agents talk to the LLM through ``GenericLLM.ask_llm`` (one prompt
in, one text out); there is no function-calling wire.  The loop therefore asks
the model for a JSON action, runs the named tool locally, appends the
observation to the transcript and asks again until the model returns its final
report.  Tools are ordinary Python callables supplied by the agent.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from loguru import logger

MAX_STEPS = 6


@dataclass(frozen=True)
class ToolCall:
    """One executed tool call and the tool's raw result."""

    tool: str
    arguments: dict[str, Any]
    result: Any


@dataclass(frozen=True)
class AgentLoopResult:
    """The final report plus every tool call that led to it."""

    report: str
    tool_calls: tuple[ToolCall, ...] = ()


def _parse_action(text: str) -> dict[str, Any] | None:
    """Read the JSON action from one model answer; tolerant of code fences."""
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidate = fenced.group(1) if fenced else text.strip()
    if not candidate.startswith("{"):
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start < 0 or end <= start:
            return None
        candidate = candidate[start:end + 1]
    try:
        parsed = json.loads(candidate)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _observation(tool: str, result: Any) -> str:
    return f"观察（{tool}）：{json.dumps(result, ensure_ascii=False, default=str)}"


def run_agent_loop(
    llm,
    prompt: str,
    tools: Mapping[str, Callable[..., Any]],
    *,
    max_steps: int = MAX_STEPS,
) -> AgentLoopResult:
    """Drive the model through tool calls until it returns its final report."""
    transcript: list[str] = []
    calls: list[ToolCall] = []
    for step in range(max_steps):
        full_prompt = prompt if not transcript else prompt + "\n\n" + "\n".join(transcript)
        _, answer = llm.ask_llm(full_prompt)
        if not answer:
            raise RuntimeError("The agent loop model returned no response")
        action = _parse_action(answer)
        if action is None or "final" in action:
            report = action.get("final") if action is not None else answer
            return AgentLoopResult(str(report or "").strip(), tuple(calls))
        tool_name = action.get("tool")
        arguments = action.get("arguments") or {}
        if not isinstance(arguments, dict):
            arguments = {}
        handler = tools.get(tool_name) if isinstance(tool_name, str) else None
        if handler is None:
            message = f"未知工具：{tool_name!r}。可用工具：{sorted(tools)}"
            logger.warning(f"[AgentLoop] step {step + 1}: {message}")
            transcript.append(message)
            continue
        try:
            result = handler(**arguments)
        except Exception as error:  # observations, not crashes: the model may recover
            message = f"工具 {tool_name} 调用失败：{error}"
            logger.warning(f"[AgentLoop] step {step + 1}: {message}")
            transcript.append(message)
            continue
        calls.append(ToolCall(tool_name, dict(arguments), result))
        logger.info(f"[AgentLoop] step {step + 1}: {tool_name}({arguments}) -> ok")
        transcript.append(_observation(tool_name, result))
    raise RuntimeError("The agent loop did not reach a final report within max_steps")
