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

"""Normalise a resolved PSOP before the host executes it.

The workflow engine decides "run locally or dispatch remotely" by the step
type (SelfLoop is the only local branch).  A PSOP generated from intent can
assign a step to the host agent itself as an AllSuccess step, which would be
sent to the host as a remote Task-T.  This module marks such steps as
SelfLoop so the host handles its own work locally.

Pure data transformation: accepts the raw PSOP dict or the SDK's Workflow
object, returns a new value and never mutates its input.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any


def _host_step_agents(step: Any) -> set[str]:
    """Agent names of a step's subtasks, for either the dict or model form."""
    if isinstance(step, dict):
        subtasks = step.get("subtasks") or []
        return {
            str(task.get("agent") or "").strip()
            for task in subtasks if isinstance(task, dict)
        }
    subtasks = getattr(step, "subtasks", None) or []
    return {str(getattr(task, "agent", "") or "").strip() for task in subtasks}


def run_host_owned_steps_locally(workflow: Any, host_name: str | None) -> Any:
    """Return *workflow* with host-owned steps retyped to SelfLoop.

    A step is host-owned when every one of its subtasks targets *host_name*.
    Steps that already are SelfLoop, or that target anyone else, are kept as
    they are.  The input is left untouched; the returned value is a new dict /
    Workflow only when something changed (otherwise the original object).
    """
    if not host_name:
        return workflow

    if isinstance(workflow, dict):
        steps = workflow.get("steps")
        if not isinstance(steps, list):
            return workflow
        normalised: list[Any] = []
        changed = False
        for step in steps:
            if (isinstance(step, dict) and step.get("type") != "SelfLoop"
                    and _host_step_agents(step) == {host_name}):
                normalised.append({**step, "type": "SelfLoop"})
                changed = True
            else:
                normalised.append(step)
        return {**workflow, "steps": normalised} if changed else workflow

    from workflow_engine.core.models import StepType

    steps = getattr(workflow, "steps", None)
    if not steps:
        return workflow
    normalised = []
    changed = False
    for step in steps:
        if (getattr(step, "step_type", None) != StepType.SELF_LOOP
                and _host_step_agents(step) == {host_name}):
            normalised.append(replace(step, step_type=StepType.SELF_LOOP))
            changed = True
        else:
            normalised.append(step)
    return replace(workflow, steps=normalised) if changed else workflow
