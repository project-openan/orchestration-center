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
from orchestrate.core.model.psop import PSOP, StepType
from orchestrate.core.psop_generator import PsopGenerator, WorkflowGeneratorError
from orchestrate.core.role_generation import RoleGenerationContext, RoleGenerationError
from tests.role_generation_helpers import JsonModel, catalog_payload, planning_draft


def _card(name, skills=None):
    # Compatible signature for both historical builders: without explicit skills
    # the card carries one Lookup skill; tests that shape the planning catalog
    # pass the skills they need.
    return AgentCard(name=name, skills=skills or [AgentSkill(id="lookup", name="Lookup")])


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


# ===========================================================================
# Unified planning contracts (migrated from the retired extract/map/build
# pipeline and the visual-SPG branch that #227 folded into the shared
# generate_from_sop_text / generate_from_intent path): LLM output is validated
# before it ever becomes a workflow, and every failure keeps its original cause.
# ===========================================================================


def test_blank_sop_steps_are_rejected_before_any_model_call(monkeypatch):
    # Migrated from TestGeneratePsopWorkflowGuards.test_empty_steps_md_rejected.
    model = JsonModel()
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)

    with pytest.raises(WorkflowGeneratorError, match="PreFlow steps_md cannot be empty"):
        PsopGenerator().generate_from_sop_text(PreFlow(name="SOP", steps_md="   "), [_card("Worker A")])

    assert model.prompts == []


def test_planning_without_any_available_agent_skill_is_rejected(monkeypatch):
    # Migrated from TestGeneratePsopWorkflowGuards.test_missing_agent_cards_rejected,
    # TestBuildPsopStructure.test_empty_tasks_rejected and
    # TestVisualSpgGeneration.test_plan_without_any_usable_skill_is_rejected,
    # which all guarded the same no-capability rejection on separate entry paths.
    model = JsonModel()
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)

    with pytest.raises(WorkflowGeneratorError, match="No available Agent or role skills"):
        PsopGenerator().generate_from_sop_text(PreFlow(name="SPG flow", steps_md="SPG process"), [])

    assert model.prompts == []


def test_draft_with_no_steps_is_rejected(monkeypatch):
    # Migrated from TestBuildPsopStructure.test_generated_psop_without_steps_rejected.
    draft = {"name": "no steps", "steps": []}
    model = JsonModel(draft, draft)
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)

    with pytest.raises(WorkflowGeneratorError, match="Invalid workflow graph: workflow has no steps"):
        PsopGenerator().generate_from_sop_text(PreFlow(name="SOP", steps_md="steps"), [_card("Worker A")])


def test_step_without_any_task_is_rejected(monkeypatch):
    # Migrated from TestGeneratePsopWorkflowGuards.test_no_extracted_tasks_rejected:
    # a planned step nobody can execute is rejected instead of silently kept.
    draft = {"name": "WF", "steps": [{"name": "step1", "subtasks": [], "next": []}]}
    model = JsonModel(draft, draft)
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)

    with pytest.raises(WorkflowGeneratorError, match="Generated steps must contain at least one task"):
        PsopGenerator().generate_from_sop_text(PreFlow(name="SOP", steps_md="Action A"), [_card("Worker A")])


def test_draft_echoing_raw_agent_and_skill_names_is_rejected(monkeypatch):
    # Migrated from TestSkillFallbackRouting.test_structure_builder_cannot_introduce_an_unknown_skill:
    # the model output must reference catalog tokens; echoing the real agent and
    # skill names instead of the offered tokens is rejected just the same.
    draft = {"name": "WF", "steps": [{"name": "step1", "subtasks": [
        {"agent": "Owner", "skill": "Skill X", "description": "Action A"},
    ], "next": []}]}
    model = JsonModel(draft, draft)
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)

    with pytest.raises(WorkflowGeneratorError, match="Invalid catalog skill reference in: step1"):
        PsopGenerator().generate_from_sop_text(
            PreFlow(name="SOP", steps_md="Action A"),
            [_card("Owner", [AgentSkill(id="skill-x", name="Skill X")])],
        )


def test_generic_support_skill_is_planned_like_any_declared_skill(monkeypatch):
    # Migrated from TestSkillFallbackRouting.test_generic_support_does_not_silently_replace_missing_business_skill
    # and test_none_action_falls_back_to_generic_skill: the retired fallback
    # channel is gone, so a declared generic support skill enters the planning
    # catalog like any other skill and resolves to its owning agent.
    draft = {"name": "WF", "steps": [{"name": "step1", "subtasks": [
        {"agent": "catalog", "skill": "s1", "description": "Coordinate the request"},
    ], "next": []}]}
    model = JsonModel(draft)
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)

    workflow = PsopGenerator().generate_from_sop_text(
        PreFlow(name="SOP", steps_md="Coordinate the request"),
        [_card("Support", [AgentSkill(id="support", name="General Orchestration Support")])],
    )

    task = workflow.steps[0].subtasks[0]
    assert task.agent == "Support" and task.skill == "General Orchestration Support"
    assert "General Orchestration Support" in model.prompts[0]


def test_llm_failure_keeps_its_original_cause(monkeypatch):
    # Migrated from TestBuildPsopStructure.test_llm_failure_keeps_its_cause:
    # both planning attempts fail, and the raised error keeps the original
    # model-call exception reachable through the cause chain.
    model = JsonModel(RuntimeError("llm down"), RuntimeError("llm down"))
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)

    with pytest.raises(WorkflowGeneratorError, match="Workflow planning model call failed") as exc_info:
        PsopGenerator().generate_from_sop_text(PreFlow(name="SOP", steps_md="Action A"), [_card("Worker A")])

    chain = []
    cause = exc_info.value.__cause__
    while cause is not None:
        chain.append(cause)
        cause = cause.__cause__
    assert any(isinstance(item, RuntimeError) and str(item) == "llm down" for item in chain)


def test_invalid_plan_is_corrected_on_a_second_attempt(monkeypatch):
    # Migrated from TestVisualSpgGeneration.test_non_english_plan_is_corrected_on_a_second_attempt:
    # the correction retry is generic now; the corrected second draft wins and
    # the correction prompt carries the first draft's failure.
    bad_draft = {"name": "WF", "steps": [{"name": "step1", "subtasks": [
        {"agent": "catalog", "skill": "s9", "description": "执行诊断"},
    ], "next": []}]}
    good_draft = {"name": "WF", "steps": [{"name": "step1", "subtasks": [
        {"agent": "catalog", "skill": "s1", "description": "Run the diagnosis"},
    ], "next": []}]}
    model = JsonModel(bad_draft, good_draft)
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)

    workflow = PsopGenerator().generate_from_sop_text(
        PreFlow(name="SOP", steps_md="Run the diagnosis"), [_card("Worker A")])

    assert workflow.steps[0].subtasks[0].description == "Run the diagnosis"
    correction_prompt = model.prompts[1]
    assert "Correct the previous PSOP" in correction_prompt
    assert "Invalid catalog skill reference in: step1" in correction_prompt


def test_draft_with_a_dangling_transition_is_rejected(monkeypatch):
    # Migrated from TestVisualSpgGeneration.test_dangling_structure_is_rejected_before_omission:
    # a plan whose transition targets a step it never planned is invalid.
    draft = {"name": "SPG flow", "steps": [{"name": "step1", "subtasks": [
        {"agent": "catalog", "skill": "s1", "description": "Run the diagnosis"},
    ], "next": [{"step": "ghost", "condition": ""}]}]}
    model = JsonModel(draft, draft)
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)

    with pytest.raises(WorkflowGeneratorError,
                       match=r"Invalid workflow graph: .*references unknown step 'ghost'"):
        PsopGenerator().generate_from_sop_text(
            PreFlow(name="SPG flow", steps_md="SPG process"), [_card("Worker A")])


def test_sop_generation_leaves_server_owned_fields_unset(monkeypatch):
    # Migrated from TestVisualSpgGeneration.test_catalog_skill_plans_an_instance_workflow:
    # provenance stamping (source) moved to the server layer, so the generator
    # returns instance-bound tasks without fabricating server-owned fields.
    model = JsonModel(planning_draft("s1"))
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)
    preflow = PreFlow(name="SPG flow", steps_md="SPG process")

    workflow = PsopGenerator().generate_from_sop_text(preflow, [_card("Worker A")])

    assert isinstance(workflow, PSOP)
    assert workflow.name == "SPG flow"
    assert workflow.related_preflow == preflow.id
    assert workflow.source is None
    assert workflow.user_intent is None
    task = workflow.steps[0].subtasks[0]
    assert task.binding == "instance"
    assert task.agent == "Worker A" and task.skill == "Lookup"


def test_sop_prompt_directs_the_model_to_omit_unsupported_actions(monkeypatch):
    # Migrated from TestVisualSpgGeneration.test_unmatched_steps_and_their_dependents_are_omitted:
    # pruning of steps no agent can perform moved from code into the planning
    # prompt; unmatched references and dangling transitions stay hard errors.
    model = JsonModel(planning_draft("s1"))
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)

    PsopGenerator().generate_from_sop_text(
        PreFlow(name="SPG", steps_md="Analyze the incident, wait for human approval and perform on-site repair."),
        [_card("Worker A")],
    )

    prompt = model.prompts[0]
    assert "Leave unsupported source actions out of the output" in prompt
    assert "plan the flow using the available skills" in prompt
    assert "Keep transitions and context references consistent with the selected actions" in prompt


def _host_card():
    return _card("Host Agent", [AgentSkill(id="aggregate", name="Result Aggregation")])


def test_host_owned_step_is_generated_as_self_loop(monkeypatch):
    """The host's own work (e.g. the final summary) is a SelfLoop step.

    The engine takes the local branch only for SelfLoop and reads the host from
    SelfLoop tasks, so a PSOP generated from intent must not dispatch the
    host's own work to the host agent as a remote AllSuccess step.
    """
    draft = {"name": "WF", "workflow_host": "Host Agent", "steps": [
        {"name": "diagnose", "subtasks": [
            {"agent": "catalog", "skill": "s2", "description": "Diagnose the complaint"},
        ], "next": [{"step": "summary", "condition": ""}]},
        {"name": "summary", "subtasks": [
            {"agent": "catalog", "skill": "s1", "description": "Summarize the results"},
        ], "next": []},
    ]}
    model = JsonModel(draft)
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)

    workflow = PsopGenerator().generate_from_intent(
        "Diagnose then summarize", [_card("Worker A"), _host_card()]
    )

    steps = {step.name: step for step in workflow.steps}
    assert steps["summary"].type == StepType.SELF_LOOP
    assert steps["diagnose"].type == StepType.ALL_SUCCESS
    assert workflow.workflow_host_name() == "Host Agent"
    assert "SelfLoop" in model.prompts[0]


def test_mixed_host_and_remote_step_requires_replanning(monkeypatch):
    draft = {"name": "WF", "steps": [
        {"name": "mixed", "subtasks": [
            {"agent": "catalog", "skill": "s1", "description": "Aggregate with the host"},
            {"agent": "catalog", "skill": "s2", "description": "Diagnose"},
        ], "next": []},
        {"name": "local", "type": "SelfLoop", "subtasks": [
            {"agent": "catalog", "skill": "s1", "description": "Host handles locally"},
        ], "next": []},
    ]}
    model = JsonModel(draft, draft)
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: model)

    with pytest.raises(WorkflowGeneratorError, match="separate host-local"):
        PsopGenerator().generate_from_intent("test", [_card("Worker A"), _host_card()])


def test_conflicting_local_host_is_rejected(monkeypatch):
    draft = {"name": "WF", "workflow_host": "Worker A", "steps": [
        {"name": "local", "type": "SelfLoop", "subtasks": [
            {"agent": "catalog", "skill": "s1", "description": "local"},
        ], "next": []},
    ]}
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: JsonModel(draft, draft))
    with pytest.raises(WorkflowGeneratorError, match="must agree"):
        PsopGenerator().generate_from_intent("test", [_card("Worker A"), _host_card()])


@pytest.mark.parametrize("host", [None, "Worker A"])
def test_default_agent_name_does_not_rewrite_remote_any_success(monkeypatch, host):
    draft = {"name": "WF", "workflow_host": host, "steps": [
        {"name": "remote", "type": "AnySuccess", "subtasks": [
            {"agent": "catalog", "skill": "s1", "description": name} for name in ("one", "two")
        ], "next": []},
    ]}
    monkeypatch.setattr("orchestrate.core.psop_generator.get_llm_instance", lambda: JsonModel(draft))
    workflow = PsopGenerator().generate_from_intent("test", [_card("Worker A"), _host_card()])
    assert workflow.steps[0].type == StepType.ANY_SUCCESS
    assert workflow.workflow_host_name() == host
