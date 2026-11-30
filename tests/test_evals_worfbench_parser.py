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

"""Branch-level tests for the WorfBench item parser (evals.public.worfbench_data).

The parser accepts several action-list layouts and a small graph grammar. These tests pin every branch
with the smallest input that reaches it, including the malformed inputs the parser must survive."""

import json
import random

import pytest

from evals.public import worfbench_data as wd
from evals.public.worfbench_data import (
    WorfBenchItem,
    _actions_from_literal,
    _literal_prefix,
    _parse_actions_tail,
    _parse_gold_graph,
    _parse_user_turn,
    _resolve_endpoint,
    _skill_id,
    build_agent_pool_dict,
    parse_item,
    sample_items,
    sample_parsed_items,
    to_graph,
)


def _user(instruction, actions=None, marker="My problem is:"):
    text = f"{marker} {instruction}"
    if actions is not None:
        text += "\n" + actions
    return text


def _assistant(nodes, edges=None, label="Edge:"):
    body = "\n".join(f"{i}: {n}" for i, n in enumerate(nodes, 1))
    if edges is not None:
        body += f"\n{label} {edges}"
    return body


# --------------------------------------------------------------------------- user turn

class TestParseUserTurn:
    def test_instruction_is_taken_between_marker_and_action_list(self):
        instruction, actions = _parse_user_turn(
            _user(" Search files [SEP]  with  spaces  Search ", "The action list you can take: bash: run code"), [])
        assert instruction == "Search files with spaces"
        assert actions == {"bash": "run code"}

    @pytest.mark.parametrize("marker", ["My problem is:", "Your task is to:", "Task:", "Instruction:", "my problem is:"])
    def test_every_instruction_marker_is_recognised_case_insensitively(self, marker):
        instruction, _ = _parse_user_turn(_user("do it", "The action list you can take: bash: run code", marker=marker), [])
        assert instruction == "do it"

    def test_missing_instruction_marker_warns_and_uses_the_whole_text(self):
        warnings = []
        instruction, _ = _parse_user_turn("no marker here", warnings)
        assert instruction == "no marker here" and warnings == ["no instruction marker found", "no actions marker found"]

    @pytest.mark.parametrize("marker", ["The api list you can use", "The tool list you can select from", "api_list:",
                                         "The database tables and corresponding fields you can operate are"])
    def test_every_actions_marker_is_recognised(self, marker):
        _, actions = _parse_user_turn("Task: x\n" + marker + ": find: locate things", [])
        assert actions == {"find": "locate things"}

    def test_no_actions_marker_warns_and_gives_no_actions(self):
        warnings = []
        instruction, actions = _parse_user_turn("Task: just an instruction", warnings)
        assert instruction == "just an instruction" and actions == {}
        assert warnings == ["no actions marker found"]

    def test_actions_marker_before_instruction_marker_still_ends_the_instruction(self):
        text = "The api list you can use: a: b\nTask: late instruction"
        instruction, actions = _parse_user_turn(text, [])
        # everything after the action marker is the action list, so "Task: late instruction" is parsed as an action
        assert instruction == "" and actions == {"a": "b", "Task": "late instruction"}

    def test_empty_action_list_warns(self):
        warnings = []
        _, actions = _parse_user_turn("Task: x\nThe action list you can take:", warnings)
        assert actions == {} and "no actions marker found" not in warnings
        assert warnings == ["action list parsed empty"]


# --------------------------------------------------------------------------- skill ids and literals

class TestSkillId:
    def test_non_alphanumerics_become_dashes_and_are_trimmed(self):
        assert _skill_id("  Run the (big) test!!  ", 1) == "run-the-big-test"

    def test_is_truncated_to_sixty_characters(self):
        assert len(_skill_id("x" * 100, 1)) == 60

    @pytest.mark.parametrize("text", ["", None, "!!!", "---"])
    def test_unusable_text_falls_back_to_a_positional_id(self, text):
        assert _skill_id(text, 7) == "action_7"


class TestLiteralPrefix:
    @pytest.mark.parametrize("text,expected", [
        ('["a", "b"] and trailing prose', ["a", "b"]),
        ('{"k": [1, 2]}', {"k": [1, 2]}),
        (r'["it\"s", "with ] bracket"]', ['it"s', 'with ] bracket']),   # escape + bracket inside a string
        ("no literal here", None),
        ("[1, 2", None),                       # never closed
        ("[not, valid, python]", None),        # closes but is not a literal
    ])
    def test_first_complete_literal_is_extracted(self, text, expected):
        assert _literal_prefix(text) == expected

    def test_backslash_escape_inside_a_string_does_not_end_the_string(self):
        assert _literal_prefix(r'["a\\", "b"]') == ["a\\", "b"]


class TestActionsFromLiteral:
    def test_dict_values_are_joined_or_stringified(self):
        actions = _actions_from_literal({"multi": ["a", "b"], "single": 3, " key ": " v "}, [])
        assert actions == {"multi": "a, b", "single": "3", "key": "v"}

    def test_list_of_strings_uses_sanitised_ids_and_first_occurrence_wins(self):
        actions = _actions_from_literal(["Find users", "find   users", "Delete user"], [])
        assert list(actions) == ["find-users", "delete-user"]
        assert actions["find-users"] == "Find users"

    def test_list_of_dicts_supports_both_naming_schemes(self):
        actions = _actions_from_literal([
            {"api_name": "search", "api_description": "search things"},
            {"name": "book", "description": "book things"},
            {},
        ], [])
        assert actions == {"search": "search things", "book": "book things", "action_3": ""}
        assert list(actions)[-1] == "action_3"

    def test_unsupported_literal_container_warns(self):
        warnings = []
        assert _actions_from_literal(42, warnings) == {}
        assert warnings == ["literal actions container empty"]

    def test_empty_container_warns(self):
        warnings = []
        assert _actions_from_literal([], warnings) == {} and warnings == ["literal actions container empty"]


class TestParseActionsTail:
    def test_json_literal_wins_over_line_parsing(self):
        assert _parse_actions_tail('[{"name": "a", "description": "x"}]', []) == {"a": "x"}

    def test_an_unterminated_literal_yields_no_actions(self):
        assert _parse_actions_tail('[{"name": "a", "description": "x"', []) == {}

    def test_a_valid_non_empty_literal_short_circuits_the_line_parser(self):
        tail = '[{"name": "a", "description": "x"}]\nbash: run code'
        assert _parse_actions_tail(tail, []) == {"a": "x"}          # "bash" on the next line is NOT added

    def test_an_empty_literal_falls_back_to_line_parsing(self):
        assert _parse_actions_tail('[]\nbash: run code', []) == {"bash": "run code"}

    @pytest.mark.parametrize("line,expected", [
        ("1. search the web", {"search-the-web": "search the web"}),
        ("2) book a flight", {"book-a-flight": "book a flight"}),
        ("weather : forecast tomorrow", {"weather": "forecast tomorrow"}),
        ("lookup[id-123].", {"lookup": "id-123"}),
        ("", {}),
        ("   ", {}),
        ("!!! no pattern matches", {}),
    ])
    def test_line_formats(self, line, expected):
        assert _parse_actions_tail(line, []) == expected

    def test_trailing_period_is_stripped_before_parsing(self):
        assert _parse_actions_tail("bash: run code.", []) == {"bash": "run code"}

    def test_first_occurrence_of_a_key_wins_across_lines(self):
        assert _parse_actions_tail("a: first\na: second", []) == {"a": "first"}


# --------------------------------------------------------------------------- gold graph

class TestParseGoldGraph:
    def test_nodes_are_sorted_by_id_and_edges_resolved_to_indices(self):
        text = _assistant(["second", "first", "third"], "(START,2) (2,1) (1,3) (3,END)")
        # ids 1..3 -> indices 0..2 ; node text order is by id
        assert _parse_gold_graph(text, []) == (["second", "first", "third"], [(1, 0), (0, 2)])

    def test_node_ids_may_be_sparse_and_need_not_start_at_one(self):
        text = "10: a\n3: b\n7: c\nEdge: (3,10) (10,7)"
        assert _parse_gold_graph(text, []) == (["b", "c", "a"], [(0, 2), (2, 1)])

    @pytest.mark.parametrize("label", ["Edge:", "Edges:"])
    def test_both_edge_labels_are_supported(self, label):
        assert _parse_gold_graph(_assistant(["a", "b"], "(1,2)", label=label), []) == (["a", "b"], [(0, 1)])

    def test_without_an_edge_label_everything_is_node_text(self):
        assert _parse_gold_graph("1: a\n2: b", []) == (["a", "b"], [])

    def test_duplicate_node_ids_are_dropped_with_a_warning(self):
        warnings = []
        nodes, _ = _parse_gold_graph("1: first\n1: duplicate\n2: b", warnings)
        assert nodes == ["first", "b"] and warnings == ["duplicate node id 1"]

    def test_colon_and_dot_separators_both_work(self):
        assert _parse_gold_graph("1. a\n2: b", []) == (["a", "b"], [])

    def test_non_node_lines_are_ignored(self):
        assert _parse_gold_graph("Here is the plan.\n1: a\n\nrandom text\n2: b", [])[0] == ["a", "b"]

    def test_bad_edge_endpoints_are_reported_not_raised(self):
        warnings = []
        _, edges = _parse_gold_graph("1: a\n2: b\nEdge: (1,2) (a,2) (1,9) (2,)", warnings)
        assert edges == [(0, 1)]
        assert warnings == ["edge endpoint unparsed: a", "edge endpoint references unknown node id 9"]

    def test_an_edge_with_an_empty_endpoint_is_dropped_silently(self):
        # "(2,)" has no second endpoint, so the edge pattern does not match it at all
        assert _parse_gold_graph("1: a\n2: b\nEdge: (2,)", []) == (["a", "b"], [])


class TestResolveEndpoint:
    def test_start_and_end_markers_map_to_none(self):
        assert _resolve_endpoint("start", {}, []) is None and _resolve_endpoint("End", {}, []) is None

    def test_unknown_or_non_numeric_ids_warn(self):
        warnings = []
        assert _resolve_endpoint("x", {1: 0}, warnings) is None
        assert _resolve_endpoint("5", {1: 0}, warnings) is None
        assert warnings == ["edge endpoint unparsed: x", "edge endpoint references unknown node id 5"]

    def test_known_id_maps_to_its_index(self):
        assert _resolve_endpoint("2", {1: 0, 2: 1}, []) == 1


# --------------------------------------------------------------------------- parse_item and helpers

class TestParseItem:
    def test_only_the_last_user_and_assistant_turns_are_used(self):
        raw = {"id": 5, "source": "os", "conversations": [
            {"role": "system", "content": "ignored"},
            {"role": "user", "content": _user("stale")},
            {"role": "assistant", "content": "stale"},
            {"role": "user", "content": _user("real task", "The action list you can take: bash: code")},
            {"role": "assistant", "content": _assistant(["do it"], "(START,1) (1,END)")},
        ]}
        item = parse_item(raw)
        assert (item.id, item.source, item.instruction) == ("5", "os", "real task")
        assert item.actions == {"bash": "code"} and item.gold_nodes == ["do it"] and item.gold_edges == []

    def test_an_item_without_conversations_is_empty_with_warnings(self):
        item = parse_item({"id": "x"})
        assert item == WorfBenchItem(id="x", source="", parse_warnings=["no instruction marker found",
                                                                        "no actions marker found"])

    def test_to_graph_returns_nodes_and_edges(self):
        item = parse_item({"id": "x", "conversations": [
            {"role": "assistant", "content": _assistant(["a", "b"], "(1,2)")}]})
        assert to_graph(item) == (["a", "b"], [(0, 1)])


class TestSampling:
    @pytest.mark.parametrize("sampler,make", [
        (sample_items, lambda i: {"id": "item-%02d" % i}),
        (sample_parsed_items, lambda i: WorfBenchItem(id="item-%02d" % i, source="s")),
    ])
    class TestBothSamplers:
        def test_returns_everything_sorted_when_per_task_is_large_enough(self, sampler, make):
            items = [make(i) for i in (3, 1, 2)]
            out = sampler(items, per_task=10, seed=1)
            assert [getattr(x, "id", None) or x["id"] for x in out] == ["item-01", "item-02", "item-03"]

        def test_result_depends_only_on_the_seed(self, sampler, make):
            items = [make(i) for i in range(20)]
            first = sampler(items, per_task=5, seed=42)
            random.random()                                     # perturb global state: must not matter
            second = sampler(items, per_task=5, seed=42)
            third = sampler(items, per_task=5, seed=7)
            ids = lambda xs: [getattr(x, "id", None) or x["id"] for x in xs]
            assert ids(first) == ids(second) and len(first) == 5 and first == sorted(first, key=lambda x: getattr(x, "id", None) or x["id"])
            assert ids(third) != ids(first)

        def test_empty_input_gives_empty_output(self, sampler, make):
            assert sampler([], per_task=5, seed=1) == []


class TestBuildAgentPoolDict:
    def test_one_operator_agent_whose_skills_are_the_actions(self):
        pool = build_agent_pool_dict(WorfBenchItem(id="1", source="os", actions={"bash": "run code", "find": "find files"}))
        assert pool["pool"] == "worfbench-os"
        (agent,) = pool["agents"]
        assert agent["name"] == "os Operator" and agent["skills"] == [
            {"id": "bash", "name": "bash", "description": "run code"},
            {"id": "find", "name": "find", "description": "find files"},
        ]
        assert agent["supportedInterfaces"][0]["protocolBinding"] == "HTTP+JSON"
        json.dumps(pool)                                        # must stay JSON serialisable (it is written to disk)

    def test_an_item_without_actions_still_yields_a_valid_pool(self):
        pool = build_agent_pool_dict(WorfBenchItem(id="1", source="wikihow"))
        assert pool["agents"][0]["skills"] == []
