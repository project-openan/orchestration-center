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


class TestSkillFallbackRouting:
    def test_generic_support_does_not_silently_replace_missing_business_skill(self, generator, mock_llm):
        mock_llm.ask_llm.side_effect = [
            ('', '```json\n["IP diagnosis"]\n```'),
            ('', '```json\n{"IP diagnosis":"none"}\n```'),
        ]
        cards = [_card('Support', [_skill('General Orchestration Support')])]
        preflow = SimpleNamespace(steps_md='IP diagnosis', name='WF', id='pf-1')
        with pytest.raises(WorkflowGeneratorError, match='No matching agent'):
            generator.generate_psop_workflow(preflow, cards)

    def test_structure_builder_cannot_introduce_an_unknown_skill(self, generator, mock_llm):
        data = json.loads(_psop_structure_json())
        data['steps'][0]['subtasks'][0]['skill'] = 'Invented skill'
        mock_llm.ask_llm.side_effect = [
            ('', '```json\n["Action A"]\n```'),
            ('', '```json\n{"Action A":"Skill X"}\n```'),
            ('', '```json\n'+json.dumps(data)+'\n```'),
        ]
        with pytest.raises(WorkflowGeneratorError, match='unknown skill'):
            generator.generate_psop_workflow(SimpleNamespace(steps_md='Action A', name='WF', id='pf-1'),
                                             [_card('Owner', [_skill('Skill X')])])

    def test_none_action_falls_back_to_generic_skill(self, generator, mock_llm):
        generator = PsopGenerator(fallback_skill="General Orchestration Support")
        mock_llm.ask_llm.side_effect = [
            ("req_id", '```json\n["Action A", "Helper chore"]\n```'),
            ("req_id", '```json\n{"Action A": "Skill X", "Helper chore": "none"}\n```'),
            ("req_id", f'```json\n{_psop_structure_json()}\n```'),
        ]
        cards = [_card("Owner Agent", [_skill("Skill X"),
                                       _skill("General Orchestration Support")])]
        preflow = SimpleNamespace(steps_md="# Step 1\nAction A", name="WF", id="pf-1")
        psop = generator.generate_psop_workflow(preflow, cards)
        assert isinstance(psop, PSOP)
        # the structure-building LLM invented an agent; it must be normalized
        assert psop.steps[0].subtasks[0].agent == "Owner Agent"
        # the 'none' action was routed through the fallback skill in the prompt
        structure_prompt = mock_llm.ask_llm.call_args_list[2].args[0]
        assert "General Orchestration Support" in structure_prompt
        assert "Helper chore" in structure_prompt

    def test_none_action_without_fallback_raises(self, generator, mock_llm):
        mock_llm.ask_llm.side_effect = [
            ("req_id", '```json\n["Action A", "Helper chore"]\n```'),
            ("req_id", '```json\n{"Action A": "Skill X", "Helper chore": "none"}\n```'),
        ]
        cards = [_card("Owner Agent", [_skill("Skill X")])]
        preflow = SimpleNamespace(steps_md="# Step 1\nAction A", name="WF", id="pf-1")
        with pytest.raises(WorkflowGeneratorError, match="No matching agent found"):
            generator.generate_psop_workflow(preflow, cards)


# ===========================================================================
# Structure-builder and visual-SPG contracts: LLM output is validated before
# it ever becomes a workflow, and every failure keeps its original cause.
# ===========================================================================


class TestBuildPsopStructure:
    def test_empty_tasks_rejected(self, generator):
        preflow = SimpleNamespace(steps_md="steps")
        with pytest.raises(WorkflowGeneratorError, match="Tasks list cannot be empty"):
            generator.build_psop_structure(preflow, [])

    def test_generated_psop_without_steps_rejected(self, generator, mock_llm):
        mock_llm.ask_llm.return_value = ("", '```json\n{"name": "no steps", "steps": []}\n```')
        preflow = SimpleNamespace(steps_md="steps")

        with pytest.raises(WorkflowGeneratorError, match="Generated PSOP has no steps"):
            generator.build_psop_structure(preflow, [{"task": "t", "skill": "s", "agent": "a"}])

    def test_llm_failure_keeps_its_cause(self, generator, mock_llm):
        mock_llm.ask_llm.side_effect = RuntimeError("llm down")
        preflow = SimpleNamespace(steps_md="steps")

        with pytest.raises(WorkflowGeneratorError, match="PSOP workflow generation failed") as exc_info:
            generator.build_psop_structure(preflow, [{"task": "t", "skill": "s", "agent": "a"}])

        assert isinstance(exc_info.value.__cause__, RuntimeError)


class TestGeneratePsopWorkflowGuards:
    def test_empty_steps_md_rejected(self, generator):
        with pytest.raises(WorkflowGeneratorError, match="Preflow steps_md cannot be empty"):
            generator.generate_psop_workflow(SimpleNamespace(steps_md="   "), [])

    def test_missing_agent_cards_rejected(self, generator):
        with pytest.raises(WorkflowGeneratorError, match="agent_cards cannot be empty"):
            generator.generate_psop_workflow(SimpleNamespace(steps_md="steps"), [])

    def test_no_extracted_tasks_rejected(self, generator, mock_llm):
        mock_llm.ask_llm.return_value = ("", '```json\n[]\n```')
        preflow = SimpleNamespace(steps_md="# Step 1\nAction A", name="WF", id="pf-1")

        with pytest.raises(WorkflowGeneratorError, match="No tasks extracted from preflow"):
            generator.generate_psop_workflow(preflow, [_card("Owner", [_skill("Skill X")])])

    def test_skill_unknown_to_every_agent_rejected(self, generator, mock_llm):
        mock_llm.ask_llm.side_effect = [
            ("", '```json\n["Action A"]\n```'),
            ("", '```json\n{"Action A": "Missing Skill"}\n```'),
        ]
        preflow = SimpleNamespace(steps_md="# Step 1\nAction A", name="WF", id="pf-1")

        with pytest.raises(WorkflowGeneratorError, match="Skills not found in any agent: Missing Skill"):
            generator.generate_psop_workflow(preflow, [_card("Owner", [_skill("Skill X")])])


def _clean_spg_psop_json(agent="agent-a", skill="skill-a", description="Run the diagnosis"):
    return json.dumps({
        "name": "SPG flow",
        "steps": [{
            "name": "step1",
            "subtasks": [{
                "description": description,
                "agent": agent,
                "skill": skill,
            }],
            "next": [],
        }],
    })


class TestVisualSpgGeneration:
    def _generator(self, mock_llm):
        return PsopGenerator()

    def test_catalog_skill_plans_an_instance_workflow(self, generator, mock_llm):
        mock_llm.ask_llm.side_effect = [
            ("", f'```json\n{_clean_spg_psop_json()}\n```'),
        ]
        preflow = SimpleNamespace(steps_md="SPG process", name="SPG flow", id="pf-9")

        workflow = generator.generate_psop_workflow(
            preflow, [_card("agent-a", [_skill("skill-a")])], visual_spg=True)

        assert isinstance(workflow, PSOP)
        assert workflow.steps[0].subtasks[0].binding == "instance"
        assert workflow.steps[0].subtasks[0].agent == "agent-a"
        assert workflow.name == "SPG flow"
        assert workflow.source == "solution_package"
        assert workflow.user_intent is None

    def test_unmatched_steps_and_their_dependents_are_omitted(self, generator, mock_llm):
        plan = json.dumps({
            "name": "SPG flow",
            "steps": [
                {"name": "step1", "subtasks": [{
                    "description": "Run the diagnosis",
                    "agent": "agent-a", "skill": "skill-a",
                }], "next": [{"step": "step2", "condition": ""}]},
                {"name": "step2", "subtasks": [{
                    "description": "Await manual approval",
                    "agent": "unmatched", "skill": "unmatched",
                }], "next": [{"step": "step3", "condition": ""}]},
                {"name": "step3", "subtasks": [{
                    "description": "Notify the customer",
                    "agent": "agent-a", "skill": "skill-a",
                }], "next": []},
            ],
        })
        mock_llm.ask_llm.side_effect = [("", f'```json\n{plan}\n```')]
        preflow = SimpleNamespace(steps_md="SPG process", name="SPG flow", id="pf-9")

        workflow = generator.generate_psop_workflow(
            preflow, [_card("agent-a", [_skill("skill-a")])], visual_spg=True)

        # step2 has no catalog capability; step3 depends on it, so both go.
        assert [step.name for step in workflow.steps] == ["step1"]

    def test_non_english_plan_is_corrected_on_a_second_attempt(self, generator, mock_llm):
        chinese_plan = json.dumps({
            "name": "SPG flow",
            "steps": [{"name": "step1", "subtasks": [{
                "description": "执行诊断",
                "agent": "agent-a", "skill": "skill-a",
            }], "next": []}],
        })
        mock_llm.ask_llm.side_effect = [
            ("", f'```json\n{chinese_plan}\n```'),
            ("", f'```json\n{_clean_spg_psop_json()}\n```'),
        ]
        preflow = SimpleNamespace(steps_md="SPG process", name="SPG flow", id="pf-9")

        workflow = generator.generate_psop_workflow(
            preflow, [_card("agent-a", [_skill("skill-a")])], visual_spg=True)

        assert workflow.steps[0].subtasks[0].description == "Run the diagnosis"
        correction_prompt = mock_llm.ask_llm.call_args_list[1].args[0]
        assert "Correct the previous PSOP" in correction_prompt

    def test_dangling_structure_is_rejected_before_omission(self, generator, mock_llm):
        dangling = json.dumps({
            "name": "SPG flow",
            "steps": [{"name": "step1", "subtasks": [{
                "description": "Run the diagnosis",
                "agent": "agent-a", "skill": "skill-a",
            }], "next": [{"step": "ghost", "condition": ""}]}],
        })
        mock_llm.ask_llm.side_effect = [
            ("", f'```json\n{dangling}\n```'),
            ("", f'```json\n{dangling}\n```'),
        ]
        preflow = SimpleNamespace(steps_md="SPG process", name="SPG flow", id="pf-9")

        with pytest.raises(WorkflowGeneratorError, match="Visual SPG planning failed"):
            generator.generate_psop_workflow(
                preflow, [_card("agent-a", [_skill("skill-a")])], visual_spg=True)

    def test_plan_without_any_usable_skill_is_rejected(self, generator):
        preflow = SimpleNamespace(steps_md="SPG process", name="SPG flow", id="pf-9")

        with pytest.raises(WorkflowGeneratorError, match="No available Agent or role skills"):
            generator.generate_psop_workflow(preflow, [], visual_spg=True)
