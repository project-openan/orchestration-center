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

"""Host-owned step normalisation: pure transformation, no input mutation."""

from workflow_engine import JumpCondition, Task, Workflow, WorkflowStep
from workflow_engine.core.models import StepType

from host_agent.workflow_normalization import run_host_owned_steps_locally


def _dict_workflow():
    return {
        "id": "wf-1",
        "name": "generated workflow",
        "steps": [
            {"name": "step1", "type": "AllSuccess", "next": [{"step": "step2"}],
             "subtasks": [{"agent": "worker", "description": "diagnose"}]},
            {"name": "step2", "type": "AllSuccess", "next": [{"step": "endNode"}],
             "subtasks": [{"agent": "host", "description": "summarize"}]},
        ],
    }


def test_dict_workflow_retypes_host_owned_step_without_mutating_input():
    workflow = _dict_workflow()

    result = run_host_owned_steps_locally(workflow, "host")

    assert result is not workflow
    assert result["steps"][1]["type"] == "SelfLoop"
    assert result["steps"][0]["type"] == "AllSuccess"
    # the input dict is left untouched
    assert workflow["steps"][1]["type"] == "AllSuccess"
    assert workflow["steps"][0]["type"] == "AllSuccess"


def test_model_workflow_retypes_host_owned_step_without_mutating_input():
    workflow = Workflow(
        id="wf-1",
        name="generated workflow",
        steps=[
            WorkflowStep(name="step1", subtasks=[Task(agent="worker", description="diagnose")],
                         next=[JumpCondition(step="step2")]),
            WorkflowStep(name="step2", subtasks=[Task(agent="host", description="summarize")],
                         next=[JumpCondition(step="endNode")]),
        ],
    )

    result = run_host_owned_steps_locally(workflow, "host")

    assert result is not workflow
    assert result.steps[1].step_type == StepType.SELF_LOOP
    assert result.steps[0].step_type == StepType.ALL_SUCCESS
    assert workflow.steps[1].step_type == StepType.ALL_SUCCESS


def test_non_host_and_selfloop_steps_are_kept_as_they_are():
    workflow = {
        "id": "wf-2",
        "steps": [
            {"name": "mixed", "type": "AllSuccess",
             "subtasks": [{"agent": "host"}, {"agent": "worker"}]},
            {"name": "local", "type": "SelfLoop", "subtasks": [{"agent": "host"}]},
            {"name": "remote", "type": "AnySuccess", "subtasks": [{"agent": "worker"}]},
        ],
    }

    assert run_host_owned_steps_locally(workflow, "host") is workflow


def test_missing_host_name_returns_the_same_workflow():
    workflow = _dict_workflow()

    assert run_host_owned_steps_locally(workflow, None) is workflow
    assert run_host_owned_steps_locally(workflow, "") is workflow
