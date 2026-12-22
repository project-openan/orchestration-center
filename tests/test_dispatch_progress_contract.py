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

"""Contract test for the two PSOP progress projections.

The Host projects Host-resolved dispatch snapshots itself; the center
projects its own snapshot on the execute path. Both must move the same
task through the same states for the same SDK events.
"""

from workflow_engine import JumpCondition, Task, Workflow, WorkflowStep

from host_agent.progress import HostProgressProjector, workflow_snapshot
from orchestrate.core.model.psop import PSOP
from orchestrate.runtime.exec_engine import _apply_task_progress


def _workflow():
    return Workflow(
        id="wf-contract", name="Contract workflow",
        steps=[WorkflowStep(
            name="step_1", subtasks=[Task(agent="stub-agent", description="Run stub task")],
            next=[JumpCondition(step="endNode")],
        )],
    )


def test_host_and_center_progress_projection_agree():
    workflow = _workflow()
    center = PSOP.model_validate(workflow_snapshot(workflow))
    projector = HostProgressProjector(workflow)
    latest = projector.initial_event()["data"]["psop"]
    for event in [
        {"type": "task_request", "data": {"step": "step_1", "subtask_index": 0}},
        {"type": "task_status_changed", "data": {"step": "step_1", "subtask_index": 0, "status": "skipped"}},
        {"type": "task_status_changed", "data": {"step": "step_1", "subtask_index": 0, "status": "success"}},
        {"type": "cancelled", "data": {}},
        {"type": "task_status_changed", "data": {"step": "step_1", "subtask_index": 0, "status": "failed"}},
    ]:
        changed = _apply_task_progress(center, event)
        update = projector.observe(event)
        if update is not None:
            latest = update["data"]["psop"]
        assert (update is not None) == changed
        assert latest["steps"][0]["subtasks"][0]["status"] == center.steps[0].subtasks[0].status.value
