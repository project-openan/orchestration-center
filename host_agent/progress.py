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

"""Host-owned PSOP progress snapshots for the raw-intent dispatch path.

``/execute`` sends the PSOP snapshot from the center to the Host, so the
center can project task progress onto it. ``/dispatch`` only sends the
intent: the Host resolves the PSOP itself and the center has no snapshot
to project. The Host publishes the snapshot it loaded as ``psop_update``
so workflow canvases can follow the run without receiving a duplicate
projection on the ``/execute`` path (which already has a center snapshot).
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

_TASK_STATUSES = frozenset({"pending", "running", "success", "failed", "cancelled"})


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _enum_text(value: Any, default: str) -> str:
    if value is None:
        return default
    return str(getattr(value, "value", value))


def _task_status(value: Any) -> str:
    status = _enum_text(value, "pending").strip().lower()
    return status if status in _TASK_STATUSES else "pending"


def _next_edges(step: Any) -> list[dict[str, str]]:
    edges: list[dict[str, str]] = []
    for edge in getattr(step, "next", None) or []:
        if isinstance(edge, Mapping):
            target = edge.get("step", "")
            condition = edge.get("condition", "")
        else:
            target = getattr(edge, "step", "")
            condition = getattr(edge, "condition", "")
        edges.append({"step": _text(target), "condition": _text(condition)})
    return edges


def _mapping_snapshot(workflow: Mapping[str, Any]) -> dict[str, Any]:
    """Build the same minimal snapshot from a raw workflow mapping."""
    steps = []
    for raw_step in workflow.get("steps") or []:
        if not isinstance(raw_step, Mapping):
            continue
        subtasks = []
        for raw_task in raw_step.get("subtasks") or []:
            if not isinstance(raw_task, Mapping):
                continue
            subtasks.append({
                "agent": _text(raw_task.get("agent")),
                "skill": _text(raw_task.get("skill")),
                "description": _text(raw_task.get("description")),
                "status": _task_status(raw_task.get("status")),
            })
        raw_next = raw_step.get("next") or []
        steps.append({
            "name": _text(raw_step.get("name")),
            "type": _enum_text(raw_step.get("type", raw_step.get("step_type")), "AllSuccess"),
            "subtasks": subtasks,
            "next": [
                {
                    "step": _text(edge.get("step")),
                    "condition": _text(edge.get("condition")),
                }
                for edge in raw_next if isinstance(edge, Mapping)
            ],
            "layer": raw_step.get("layer", 0),
            "context_from": raw_step.get("context_from"),
        })
    return {
        "id": _text(workflow.get("id")),
        "name": _text(workflow.get("name")),
        "description": _text(workflow.get("description")),
        "workflow_host": workflow.get("workflow_host"),
        "steps": steps,
    }


def workflow_snapshot(workflow: Any) -> dict[str, Any]:
    """Return the minimal PSOP shape consumed by the workflow canvases."""
    if isinstance(workflow, Mapping):
        return _mapping_snapshot(workflow)
    steps = []
    for step in getattr(workflow, "steps", None) or []:
        subtasks = []
        for task in getattr(step, "subtasks", None) or []:
            subtasks.append({
                "agent": _text(getattr(task, "agent", "")),
                "skill": _text(getattr(task, "skill", "")),
                "description": _text(getattr(task, "description", "")),
                "status": _task_status(getattr(task, "status", None)),
            })
        steps.append({
            "name": _text(getattr(step, "name", "")),
            "type": _enum_text(getattr(step, "step_type", None), "AllSuccess"),
            "subtasks": subtasks,
            "next": _next_edges(step),
            "layer": getattr(step, "layer", 0),
            "context_from": getattr(step, "context_from", None),
        })
    return {
        "id": _text(getattr(workflow, "id", "")),
        "name": _text(getattr(workflow, "name", "")),
        "description": _text(getattr(workflow, "description", "")),
        "workflow_host": getattr(workflow, "workflow_host", None),
        "steps": steps,
    }


def finish_running_tasks(snapshot: dict[str, Any], status: str) -> bool:
    """Apply a terminal status to the running tasks of a wire snapshot."""
    steps = snapshot.get("steps")
    if not isinstance(steps, list):
        return False
    changed = False
    for step in steps:
        subtasks = step.get("subtasks") if isinstance(step, dict) else None
        if not isinstance(subtasks, list):
            continue
        for task in subtasks:
            if isinstance(task, dict) and task.get("status") == "running":
                task["status"] = status
                changed = True
    return changed


class HostProgressProjector:
    """Project Host-resolved PSOP progress onto SDK task events.

    The rules mirror the center's projection for the ``/execute`` path:
    ``task_request`` marks a task running and ``task_status_changed``
    applies the reported status. A snapshot is emitted before the SDK
    event that changed it; the initial snapshot precedes ``start``.

    Drift is checked by ``tests/test_dispatch_progress_contract.py``, which
    applies the same task events to this projector and to
    ``orchestrate.runtime.exec_engine._apply_task_progress``. Keep the two
    state machines in sync when either changes.
    """

    def __init__(self, workflow: Any) -> None:
        self._snapshot = workflow_snapshot(workflow)
        self._emitted_initial = False

    def _event(self) -> dict[str, Any]:
        return {
            "type": "psop_update",
            "data": {"psop": deepcopy(self._snapshot)},
            "timestamp": time.time(),
        }

    def _apply_task_progress(self, kind: str, data: Mapping[str, Any]) -> bool:
        step = next(
            (item for item in self._snapshot["steps"] if item["name"] == data.get("step")),
            None,
        )
        if step is None:
            return False
        subtasks = step["subtasks"]
        index = data.get("subtask_index")
        if index is None and len(subtasks) == 1:
            index = 0
        if type(index) is not int or not 0 <= index < len(subtasks):
            return False
        if kind == "task_request":
            status = "running"
        else:
            status = _enum_text(data.get("status"), "").strip().lower()
            if status not in _TASK_STATUSES:
                return False
        if subtasks[index]["status"] == status:
            return False
        subtasks[index]["status"] = status
        return True

    def initial_event(self) -> dict[str, Any] | None:
        """Take the first snapshot so execution can publish it before any SDK event."""
        if self._emitted_initial:
            return None
        self._emitted_initial = True
        return self._event()

    def observe(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """Return a ``psop_update`` event when this SDK event changes progress."""
        kind = event.get("type")
        data = event.get("data")
        if not isinstance(data, Mapping):
            data = {}
        changed = False
        if kind == "cancelled":
            changed = finish_running_tasks(self._snapshot, "cancelled")
        elif kind == "error":
            # Named branch failures are not terminal for the workflow. A
            # terminal error leaves no running task behind.
            if data.get("error_code") != "workflow.step_failed":
                changed = finish_running_tasks(self._snapshot, "failed")
        elif kind in {"task_request", "task_status_changed"}:
            changed = self._apply_task_progress(kind, data)
        initial = self.initial_event()
        if initial is not None:
            return initial
        return self._event() if changed else None
