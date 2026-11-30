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

import pytest

from orchestrate.core.prompts import (
    build_psop_generation_prompt,
    get_retrieve_psop_prompt
)
from orchestrate.core.retrieval import _detect_intent_lang


def test_workflow_prompt_contains_input_capabilities_schema_and_rules():
    prompt = build_psop_generation_prompt(
        "save energy on RAN", '[{"name":"ES Agent"}]', '{"type":"object"}',
        input_heading="User Intent", input_name="user intent", additional_rules="Use a skill token.",
    )
    for expected in ("## User Intent\nsave energy on RAN", "ES Agent", '"type":"object"',
                     "context_from", "Use a skill token."):
        assert expected in prompt


class TestRetrievePsopPrompt:
    def test_contains_intent_and_psops(self):
        prompt = get_retrieve_psop_prompt(
            "find SPN fault workflows",
            '[{"id":"1","name":"SPN Diagnosis"}]'
        )
        assert "find SPN fault workflows" in prompt
        assert "SPN Diagnosis" in prompt

    def test_handles_empty_psop_list(self):
        prompt = get_retrieve_psop_prompt("test", "[]")
        assert isinstance(prompt, str)

    def test_asks_for_id_list(self):
        prompt = get_retrieve_psop_prompt("test", "[{}]")
        assert "json" in prompt.lower()

    def test_lang_hint_injected_for_english(self):
        prompt = get_retrieve_psop_prompt(
            "Live Broadcast Emergency Assurance", '[{"id":"1","name":"x"}]', lang="English"
        )
        assert "Language Consistency" in prompt
        assert "English" in prompt

    def test_lang_hint_injected_for_chinese(self):
        prompt = get_retrieve_psop_prompt(
            "赛事直播应急保障", '[{"id":"1","name":"x"}]', lang="Chinese"
        )
        assert "Language Consistency" in prompt
        assert "Chinese" in prompt

    def test_no_lang_hint_when_none(self):
        prompt = get_retrieve_psop_prompt("test", "[{}]", lang=None)
        assert "Language Consistency" not in prompt

    def test_lang_hint_marked_as_tiebreaker(self):
        prompt = get_retrieve_psop_prompt("test", "[{}]", lang="English")
        assert "Tiebreaker" in prompt
        assert "must NOT override" in prompt


class TestDetectIntentLang:
    def test_english_intent(self):
        assert _detect_intent_lang("Live Broadcast Emergency Assurance") == "English"

    def test_chinese_intent(self):
        assert _detect_intent_lang("赛事直播应急保障") == "Chinese"

    def test_mixed_returns_chinese(self):
        assert _detect_intent_lang("English term 赛事直播") == "Chinese"

    def test_empty_returns_none(self):
        assert _detect_intent_lang("") is None

    def test_none_returns_none(self):
        assert _detect_intent_lang(None) is None
