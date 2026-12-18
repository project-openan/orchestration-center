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

"""Plan PSOPs from normalized capabilities and an input-specific planning policy."""

import json
from contextlib import nullcontext

from loguru import logger
from pydantic import ValidationError
from workflow_engine.core.models import Workflow
from workflow_engine.core.workflow_validator import find_workflow_errors

from common.llm import get_llm_instance
from common.util.json_utils import parse_llm_json_response
from orchestrate.core.model.psop import PSOP, StepType, Task
from orchestrate.core.prompts import WORKFLOW_BINDING_RULES, build_psop_generation_prompt
from orchestrate.core.role_generation import (
    RoleGenerationError, RoleGenerationServiceError, generation_context, generation_stage,
    validate_generated_role_workflow,
)


class WorkflowGeneratorError(Exception):
    """The planner could not construct a workflow."""


_SERVER_WORKFLOW_FIELDS = {
    "id", "created_at", "related_preflow", "user_intent", "source", "creator",
    "catalog_version",
}
_SERVER_TASK_IDENTITY_FIELDS = {"binding", "role_version", "binding_group", "task_id"}

DEFAULT_HOST_AGENT_NAME = "Host Agent"


def configured_host_agent_name() -> str:
    """The host that executes generated PSOPs: the setting the dispatcher uses."""
    try:
        from common.util.config_util import get_conf
        name = str(get_conf().get("workflow_host_agent_name") or "").strip()
    except Exception:  # no config in unit tests / standalone use
        name = ""
    return name or DEFAULT_HOST_AGENT_NAME


class PsopGenerator:
    def __init__(self):
        self._llm = get_llm_instance()

    def generate_from_sop_text(self, preflow, agent_cards=None, *, binding="instance", role_context=None):
        if not preflow.steps_md.strip():
            raise WorkflowGeneratorError("PreFlow steps_md cannot be empty")
        context = generation_context(binding, role_context)
        with generation_stage(context, "generate_sop_text") if context else nullcontext():
            workflow = self._plan_workflow(
                preflow.steps_md, agent_cards or [], context,
                input_heading="SOP steps", input_name="SOP",
                rules=("Plan a coherent workflow for as much of the source procedure as the supplied skills can perform. "
                       "Choose the supported actions and compose a complete graph for that scope. "
                       "Leave unsupported source actions out of the output and plan the flow using the available skills. "
                       "Keep transitions and context references consistent with the selected actions."),
            )
        workflow.name = preflow.name
        workflow.related_preflow = preflow.id
        return workflow

    def generate_from_intent(self, user_intent, agent_cards=None, workflow_name=None, *,
                             binding="instance", role_context=None):
        if not user_intent or not user_intent.strip():
            raise WorkflowGeneratorError("User intent cannot be empty")
        context = generation_context(binding, role_context)
        with generation_stage(context, "generate_intent") if context else nullcontext():
            workflow = self._plan_workflow(
                user_intent, agent_cards or [], context,
                input_heading="User Intent", input_name="user intent",
                rules="Plan the actions necessary to meet the intent. Do not omit an essential action.",
            )
        workflow.name = workflow_name or workflow.name.strip() or f"Workflow: {user_intent[:50]}"
        workflow.user_intent = user_intent
        return workflow

    @staticmethod
    def _capability_entries(cards, context):
        if context:
            return [
                {"agent": role["role_id"], "name": role["name"], "description": role["description"],
                 "role_version": role["role_version"],
                 "skills": [{"skill": skill["skill_id"], **{key: skill[key] for key in
                            ("name", "description", "input_summary", "output_summary") if key in skill}}
                            for skill in role["skills"]]}
                for role in context.projection()["roles"]
            ]
        return [
            {"agent": card.name, "name": card.name, "description": card.description, "role_version": None,
             "skills": [{"skill": skill.name, "name": skill.name, "description": skill.description}
                        for skill in card.skills if skill.name]}
            for card in cards
        ]

    def _plan_workflow(self, text, cards, context, *, input_heading, input_name, rules):
        capabilities = self._capability_entries(cards, context)
        references = {}
        catalog = []
        for entry in sorted(capabilities, key=lambda item: (item["name"], item["description"])):
            skills = []
            for skill in sorted(entry["skills"], key=lambda item: (item["name"], item["description"])):
                token = f"s{len(references) + 1}"
                references["catalog", token] = (entry["agent"], skill["skill"], entry["role_version"])
                skills.append({**skill, "skill": token})
            if skills:
                catalog.append({"agent": "catalog", "name": entry["name"],
                                "description": entry["description"], "skills": skills})
        if not references:
            raise WorkflowGeneratorError("No available Agent or role skills")
        schema = PSOP.model_json_schema()
        for key in _SERVER_WORKFLOW_FIELDS:
            schema["properties"].pop(key, None)
        for key in _SERVER_TASK_IDENTITY_FIELDS | {"status"}:
            schema["$defs"][Task.__name__]["properties"].pop(key, None)
        host_name = ""
        if context:
            schema["$defs"][StepType.__name__]["enum"].remove(StepType.SELF_LOOP.value)
            rules += " Role steps use AllSuccess or AnySuccess. SelfLoop is reserved for work performed by the Host."
        else:
            host_name = configured_host_agent_name()
            rules += (
                f"\nThe workflow host (the agent that runs this PSOP) is {host_name}."
                " A step whose tasks are all performed by the host itself (for example a"
                " final aggregation or summary) must use type SelfLoop; do not assign the"
                " host's own work to it as an AllSuccess or AnySuccess step."
            )
        prompt = build_psop_generation_prompt(
            text, json.dumps(catalog, ensure_ascii=False), json.dumps(schema),
            input_heading=input_heading, input_name=input_name,
            additional_rules=f"{WORKFLOW_BINDING_RULES}\n{rules}",
        )
        base_prompt = prompt
        for attempt in range(2):
            try:
                try:
                    _, response = self._llm.ask_llm(prompt)
                except Exception as error:
                    if context:
                        raise RoleGenerationServiceError("Role generation service failed") from error
                    raise WorkflowGeneratorError("Workflow planning model call failed") from error
                draft = parse_llm_json_response(response, redact_errors=True)
                workflow = self._validate_draft(draft)
                # Layer represents workflow dependencies, independent of the
                # Role's network hierarchy or the type of input supplied at intake.
                routed_steps = {edge.step for step in workflow.steps for edge in step.next or []}
                for step in workflow.steps:
                    if step.name not in routed_steps:
                        step.layer = 0
                if any(not step.subtasks for step in workflow.steps):
                    raise WorkflowGeneratorError("Generated steps must contain at least one task")
                invalid = [step.name for step in workflow.steps if any(
                    (task.agent, task.skill) not in references for task in step.subtasks
                )]
                if invalid:
                    message = f"Invalid catalog skill reference in: {', '.join(invalid[:4])}. Use only listed skill tokens."
                    if context:
                        raise RoleGenerationError("INVALID_ROLE_SKILL", message)
                    raise WorkflowGeneratorError(message)
                for step in workflow.steps:
                    if context and step.type == StepType.SELF_LOOP:
                        raise WorkflowGeneratorError(f"Role step '{step.name}' uses unsupported step type SelfLoop")
                    for task in step.subtasks:
                        task.binding = "role" if context else "instance"
                        task.agent, task.skill, task.role_version = references[task.agent, task.skill]
                if host_name:
                    # Deterministic complement to the prompt rule: a step the host
                    # itself performs is a SelfLoop step, never a remote dispatch
                    # to the host agent. The engine takes the local branch only
                    # for SelfLoop, and derives the host from SelfLoop tasks.
                    for step in workflow.steps:
                        if step.type == StepType.SELF_LOOP:
                            continue
                        if {task.agent for task in step.subtasks} == {host_name}:
                            logger.info(
                                "Generated step '{}' targets the host {}; marking it SelfLoop",
                                step.name, host_name,
                            )
                            step.type = StepType.SELF_LOOP
                errors = find_workflow_errors(Workflow.from_dict(workflow.model_dump(mode="json")))
                if errors:
                    raise WorkflowGeneratorError(f"Invalid workflow graph: {'; '.join(errors[:3])}")
                if context:
                    workflow.catalog_version = context.catalog_version
                    workflow = validate_generated_role_workflow(workflow, context)
                return workflow
            except RoleGenerationServiceError:
                raise
            except Exception as error:
                if attempt:
                    if context:
                        if isinstance(error, RoleGenerationError):
                            raise
                        detail = str(error) if isinstance(error, WorkflowGeneratorError) else "Model returned an invalid Role workflow"
                        raise RoleGenerationError(
                            "INVALID_GENERATED_WORKFLOW", detail,
                        ) from error
                    raise WorkflowGeneratorError(f"Planning failed: {error}") from error
                prompt = f"{base_prompt}\nCorrect the previous PSOP: {error}"

    @staticmethod
    def _validate_draft(draft) -> PSOP:
        if draft.get("catalog_version") is not None:
            raise RoleGenerationError("CATALOG_VERSION_UNAVAILABLE", "Model returned a catalog version")
        if _SERVER_TASK_IDENTITY_FIELDS.intersection(draft):
            raise WorkflowGeneratorError("Binding fields are reserved for the server")
        for step in draft.get("steps", []):
            if _SERVER_TASK_IDENTITY_FIELDS.intersection(step):
                raise WorkflowGeneratorError("Binding fields are reserved for the server")
            for task in step.get("subtasks", []):
                if _SERVER_TASK_IDENTITY_FIELDS.intersection(task) or task.get("status", "pending") != "pending":
                    raise WorkflowGeneratorError("The model returned server-owned binding or status fields")
        try:
            return PSOP.model_validate({key: value for key, value in draft.items()
                                        if key not in _SERVER_WORKFLOW_FIELDS})
        except ValidationError as error:
            issues = error.errors(include_url=False, include_context=False, include_input=False)
            fields = "; ".join(f"{'.'.join(map(str, issue['loc']))}: {issue['msg']}" for issue in issues[:3])
            raise WorkflowGeneratorError(f"Invalid workflow fields: {fields}") from error
