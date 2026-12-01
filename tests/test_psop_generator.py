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

import json

import pytest
from a2a.types import AgentCard, AgentSkill

from orchestrate.core.model.preflow import PreFlow
from orchestrate.core.psop_generator import PsopGenerator, WorkflowGeneratorError
from orchestrate.core.role_generation import RoleGenerationContext, RoleGenerationError
from tests.role_generation_helpers import JsonModel, catalog_payload, planning_draft


def _card(name):
    return AgentCard(name=name, skills=[AgentSkill(id="lookup", name="Lookup")])


@pytest.mark.parametrize("source", ["intent", "sop"])
def test_planning_preserves_the_owner_of_shared_skill_names(source, monkeypatch):
    draft = {"name": "Draft", "steps": [{"name": "query", "subtasks": [
        {"agent": "catalog", "skill": "s2", "description": "Look up the affected object"},
    ]}]}
    model = JsonModel(draft)
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)
    generator = PsopGenerator()
    cards = [_card("Worker A"), _card("Worker B")]
    if source == "intent":
        workflow = generator.generate_from_intent("Look up affected object", cards, "Desired name")
        assert workflow.name == "Desired name"
        assert workflow.user_intent == "Look up affected object"
        assert "## User Intent" in model.prompts[0]
    else:
        preflow = PreFlow(name="Lookup SOP", steps_md="Look up affected object")
        workflow = generator.generate_from_sop_text(preflow, cards)
        assert workflow.name == preflow.name
        assert workflow.related_preflow == preflow.id
        assert "## SOP steps" in model.prompts[0]
    task = workflow.steps[0].subtasks[0]
    assert task.agent == "Worker B" and task.skill == "Lookup" and task.binding == "instance"


@pytest.mark.parametrize("source", ["intent", "sop"])
def test_planning_rejects_an_unbound_task_in_the_model_output(source, monkeypatch):
    draft = {"name": "Draft", "steps": [{"name": "query", "subtasks": [
        {"agent": "catalog", "skill": "s1", "description": "Look up the affected object"},
        {"agent": "unmatched", "skill": "human", "description": "Approve the change"},
    ]}]}
    model = JsonModel(draft, draft)
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)
    generator = PsopGenerator()
    with pytest.raises(WorkflowGeneratorError, match="Invalid catalog skill reference in: query"):
        if source == "intent":
            generator.generate_from_intent("Approve a change", [_card("Worker A")])
        else:
            generator.generate_from_sop_text(
                PreFlow(name="Approval SOP", steps_md="Approve a change"), [_card("Worker A")],
            )


@pytest.mark.parametrize("binding", ["role", "instance"])
def test_sop_accepts_a_workflow_covering_only_the_supported_actions(binding, monkeypatch):
    draft = planning_draft("s1")
    model = JsonModel(draft)
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)
    context = RoleGenerationContext(json.dumps(catalog_payload())) if binding == "role" else None
    preflow = PreFlow(name="SPG", steps_md="Analyze the incident, wait for human approval and perform on-site repair.")

    result = PsopGenerator().generate_from_sop_text(preflow, [_card("Worker A")], binding=binding, role_context=context)

    assert [step.name for step in result.steps] == ["analyze"]
    assert result.steps[0].subtasks[0].binding == binding
    assert len(model.prompts) == 1
    assert "Leave unsupported source actions out of the output" in model.prompts[0]


@pytest.mark.parametrize(("step_fields", "detail"), [
    ({"type": "SelfLoop"}, "Role step 'analyze' uses unsupported step type SelfLoop"),
    ({"next": [{"step": "unknown", "condition": ""}]}, "references unknown step 'unknown'"),
])
def test_role_sop_reports_the_step_validation_error(step_fields, detail, monkeypatch):
    draft = planning_draft("s1")
    draft["steps"][0].update(step_fields)
    model = JsonModel(draft, draft)
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)
    context = RoleGenerationContext(json.dumps(catalog_payload()))
    with pytest.raises(RoleGenerationError) as error:
        PsopGenerator().generate_from_sop_text(PreFlow(name="SOP", steps_md="Analyze"),
                                                binding="role", role_context=context)
    assert error.value.code == "INVALID_GENERATED_WORKFLOW"
    assert detail in error.value.message
