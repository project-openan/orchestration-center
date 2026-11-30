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

"""Prompts for PSOP planning and retrieval."""

WORKFLOW_BINDING_RULES = """
Use the supplied capability descriptions to match each concrete action and its target. Select
one listed skill token for each matched task with agent="catalog" and skill set to that token.
Every output task must use a listed skill token. Do not emit unbound tasks or invent a matching skill.
Omit binding, role_version, catalog_version, task_id and status. Preserve authorization and approval
requirements.
"""


def build_psop_generation_prompt(
    business_input: str, capabilities_json: str, psop_schema: str,
    *, input_heading: str, input_name: str, additional_rules: str,
) -> str:
    return f"""Generate a PSOP workflow from the supplied {input_name}.

## {input_heading}
{business_input}

## Available capabilities
{capabilities_json}

## PSOP Format Specification
{psop_schema}

## Workflow rules
- Use unique step names. Decompose concrete actions and preserve their dependencies.
- Use next=[] for terminal steps. For an unconditional transition use an empty condition.
- Use conditions grounded in the preceding result for real branches. Keep parallel actions
  parallel when neither consumes the other's result.
- A step without predecessors has layer 0. Use higher layers for aggregation that consumes
  upstream outputs. Use context_from only for upstream steps whose outputs are needed.
- Return a single JSON object conforming to the specification.

{additional_rules}"""


def get_retrieve_psop_prompt(
    user_intent: str, psop_list: str, top_n: int = 1, lang: str = None
) -> str:
    lang_hint = ""
    if lang:
        lang_hint = (
            f"\n5. **Language Consistency (Tiebreaker)**: The user intent is written in {lang}. "
            f"When two or more PSOPs are otherwise equally relevant by the criteria above, "
            f"prefer the one whose name and description are written in the SAME language ({lang}) "
            f"as the user intent. This is a tiebreaker only — it must NOT override a clearly more relevant match."
        )
    return f"""As a senior IT operations expert, select the top {top_n} most suitable existing PSOP workflow(s)
for the given user intent, ordered by relevance.

## User Intent
{user_intent}

## Available PSOP Workflows
{psop_list}

## Selection Criteria
1. **Intent Match**: Evaluate how well each PSOP's name, description, user_intent, tags, and tasks align with the user intent.
2. **Functional Coverage**: Assess whether the PSOP's capabilities cover the user's requirements.
3. **Domain Relevance**: Consider the IT operations domain specialization match.
4. **Relevance Ordering**: Order results from most to least relevant.{lang_hint}

## Output Format
Output a JSON array of matched PSOP names, wrapped in ```json``` markers.
If fewer than {top_n} PSOPs are relevant, include only the relevant ones.

## Output Example
```json
["Server Outage Diagnosis and Recovery", "Network Fault Analysis"]
```

## Important Notes
1. Output only the JSON array; do not include any explanatory text.
2. If no suitable PSOP is found, output an empty array: [].
3. Ensure each selected PSOP name matches the list exactly (character for character).
4. Return at most {top_n} name(s)."""
