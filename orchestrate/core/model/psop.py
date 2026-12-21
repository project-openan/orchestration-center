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

from datetime import datetime, timezone
from enum import Enum
from typing import List, Literal, Optional
from uuid import NAMESPACE_URL, uuid4, uuid5

from loguru import logger
from pydantic import BaseModel, Field, model_validator


"""
PSOP (Parallel-Standard Operation Process): Runtime workflow for system execution.
Defines explicit tasks and their relationships at agent granularity.
Each task specifies which agent and skill to use.
"""

class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StepType(str, Enum):
    ALL_SUCCESS = "AllSuccess"
    ANY_SUCCESS = "AnySuccess"
    SELF_LOOP = "SelfLoop"


class Task(BaseModel):
    task_id: str = Field(default_factory=lambda: str(uuid4()), description="Unique task identifier")
    description: str = Field(..., description="Task description", examples=['Execute energy saving analysis'])
    agent: str = Field(..., description="Name of the agent executing the task")
    skill: str = Field(..., description="Skill required to execute the task",
                       examples=['best_effort_energy_saving', 'extreme_backup_energy_saving'])
    status: TaskStatus = Field(TaskStatus.PENDING, description="Task execution status")
    binding: Literal["instance", "role"] = "instance"
    role_version: Optional[str] = Field(None, min_length=1)
    binding_group: Optional[str] = Field(None, min_length=1)

    @model_validator(mode="after")
    def validate_binding(self):
        if self.binding == "role":
            if not self.role_version or not self.role_version.strip():
                raise ValueError("Role tasks require role_version")
            if not self.agent.strip() or not self.skill.strip():
                raise ValueError("Role tasks require non-empty role and skill IDs")
        elif self.role_version is not None or self.binding_group is not None:
            raise ValueError("Instance tasks cannot carry role version or binding group")
        if self.binding_group is not None and not self.binding_group.strip():
            raise ValueError("binding_group must not be blank")
        return self


class JumpCondition(BaseModel):
    step: str = Field(..., description="Target step name")
    condition: str = Field(..., description="Condition description for jumping")


class Step(BaseModel):
    name: str = Field(..., description="Step identifier", examples=['step1', 'step2'])
    type: StepType = Field(
        StepType.ALL_SUCCESS,
        description="Step success condition - "
        "AllSuccess (all subtasks succeed), AnySuccess (any subtask succeeds), "
        "or SelfLoop (the workflow-executing agent handles the task locally "
        "via onSelfTask, no A2A-T message to itself)",
        examples=[StepType.ALL_SUCCESS, StepType.ANY_SUCCESS, StepType.SELF_LOOP],
    )
    subtasks: List[Task] = Field(..., description="List of subtasks within the step"
                                                  "no dependencies between subtasks, can be executed in parallel")
    next: Optional[List[JumpCondition]] = Field(None,
                                                description="Jump conditions to next steps. List of jump \
                                                conditions (if empty, unconditional jump)")
    layer: int = Field(0, description="Orchestration layer. 0 = execution layer (leaf agent, runs independently). "
                                      "1 = aggregation layer (summarizes upstream outputs). "
                                      "Values > 1 are treated identically to 1. "
                                      "If layer > 0 and context_from is not set, "
                                      "the engine automatically derives predecessors from the graph topology "
                                      "(steps whose 'next' points to this step).")
    context_from: Optional[List[str]] = Field(None,
                                              description="List of step names whose outputs should be provided as "
                                                          "context to this step's agents. "
                                                          "Use ['*'] to include ALL predecessors transitively "
                                                          "(direct + indirect, every ancestor in the DAG). "
                                                          "If None and layer > 0, only direct predecessors "
                                                          "are auto-derived from graph edges. "
                                                          "At runtime the engine respects conditional branches: "
                                                          "only outputs from steps that actually executed are included.")


class PSOP(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def assign_legacy_task_ids(cls, value):
        if not isinstance(value, dict) or not isinstance(value.get("steps"), (list, tuple)):
            return value
        # An empty or null id must not feed the deterministic ref: every such PSOP would then
        # derive the same task ids for the same step/task position.
        psop_id = value.get("id") or str(uuid4())
        steps = []
        for step_index, step in enumerate(value["steps"]):
            if isinstance(step, dict) and isinstance(step.get("subtasks"), (list, tuple)):
                subtasks = []
                for task_index, task in enumerate(step["subtasks"]):
                    if isinstance(task, dict) and "task_id" not in task:
                        ref = f"urn:openan:psop:{psop_id}/steps/{step_index}/tasks/{task_index}"
                        task = task | {"task_id": str(uuid5(NAMESPACE_URL, ref))}
                    subtasks.append(task)
                step = step | {"subtasks": subtasks}
            steps.append(step)
        return value | {"id": psop_id, "steps": steps}

    def workflow_host_name(self) -> str | None:
        """Resolve the declared host.

        The host is the agent this PSOP runs its SelfLoop tasks on. An explicit ``workflow_host``
        wins; a definition whose SelfLoop agents disagree is reported as a data problem, not a
        runtime failure, so historical PSOPs keep executing.
        """
        names: list[str] = []
        for step in self.steps:
            if step.type != StepType.SELF_LOOP:
                continue
            for task in step.subtasks:
                agent = task.agent.strip()
                if agent and agent not in names:
                    names.append(agent)
        if self.workflow_host and self.workflow_host.strip():
            declared = self.workflow_host.strip()
            if any(name != declared for name in names):
                logger.warning(
                    "PSOP {} declares host {} but its SelfLoop tasks name {}; using the declaration",
                    self.id, declared, names)
            return declared
        if len(names) > 1:
            logger.warning(
                "PSOP {} has multiple SelfLoop hosts {}; using the first",
                self.id, names)
        return names[0] if names else None

    id: str = Field(default_factory=lambda: str(uuid4()),
                    description="Unique workflow identifier (auto-generated if not provided)")
    name: str = Field(..., description="Workflow name", examples=['energy_saving_process', 'fault_diagnosis_process'])
    workflow_host: str | None = Field(None, description="Name of the registered host that executes this PSOP")
    description: Optional[str] = Field(None, description="Brief work description, empty by default")
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=timezone.utc), description="Creation timestamp")
    steps: List[Step] = Field(..., description="List of steps in the agent collaboration workflow")
    related_preflow: Optional[str] = Field(None,
                                           description="Associated Preflow ID that this PSOP was generated from,\
                                            empty by default")
    user_intent: Optional[str] = Field(None,
                                       description="Original user intent that generated this workflow,\
                                        empty by default")
    tags: Optional[List[str]] = Field(default_factory=list, description="Tags for quick filtering")
    source: Optional[str] = Field(None, description="Creation method: graph_editor, ai_intent, solution_package, template")
    creator: Optional[str] = Field(None, description="Creator: username, or 系统 for system/SPG imports")
    catalog_version: Optional[str] = Field(None, min_length=1)

    @model_validator(mode="after")
    def validate_role_bindings(self):
        groups: dict[str, tuple[str, str | None]] = {}
        task_ids = set()
        has_roles = any(t.binding == "role" for s in self.steps for t in s.subtasks)
        if not has_roles:
            return self
        if not self.catalog_version or not self.catalog_version.strip():
            raise ValueError("Role workflows require catalog_version")
        for step in self.steps:
            for task in step.subtasks:
                if task.task_id in task_ids:
                    raise ValueError("Role workflows require unique task IDs")
                task_ids.add(task.task_id)
                if task.binding != "role":
                    continue
                if step.type == StepType.SELF_LOOP:
                    raise ValueError("Role binding is not supported in SelfLoop")
                if task.binding_group:
                    identity = (task.agent, task.role_version)
                    previous = groups.setdefault(task.binding_group, identity)
                    if previous != identity:
                        raise ValueError("Binding groups require the same role and version")
        return self
