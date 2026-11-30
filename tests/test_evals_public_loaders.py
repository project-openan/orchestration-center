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

"""Offline tests for the public-benchmark data loaders.

Every loader reads a cache dir. These tests BUILD that cache in ``tmp_path`` from small fixtures, so they
exercise the real parsing code on any machine (CI has no benchmark cache) instead of being skipped.
Each test asserts on parsed content, not on "did not raise"."""

import hashlib
import json

import pytest

from evals.public import gateway_env
from evals.public.nestful_data import load_items as load_nestful
from evals.public.taskbench_data import DOMAINS, _load_jsonish, _parse_sample, load_domain
from evals.public.workflowbench_data import load_items as load_workflowbench


# --------------------------------------------------------------------------- TaskBench

def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _taskbench_sample(**overrides):
    sample = {
        "id": "t-1",
        "instruction": "  Summarise the video  ",
        "tool_nodes": json.dumps([{"task": "download"}, {"task": "transcribe"}, "download", "summarise"]),
        "tool_steps": json.dumps(["download", "transcribe", "download", "summarise"]),
        "tool_links": json.dumps([{"source": "download", "target": "transcribe"},
                                  {"source": "transcribe", "target": "download"},
                                  {"source": "download", "target": "summarise"}]),
    }
    sample.update(overrides)
    return sample


def _taskbench_cache(tmp_path, samples, domains=("huggingface",), catalog=None, as_json_array=False):
    catalog = catalog if catalog is not None else [{"id": "api.videos", "desc": " list videos "},
                                                   {"id": "api.transcribe", "desc": "transcribe"}]
    for domain in domains:
        d = tmp_path / domain
        d.mkdir(parents=True, exist_ok=True)
        _write(d / "tool_desc.json", json.dumps({"nodes": catalog}))
        body = json.dumps(samples) if as_json_array else "\n".join(json.dumps(s) for s in samples)
        _write(d / "data.json", body)
    return tmp_path


class TestTaskbenchData:
    def test_domains_constant_is_the_official_three(self):
        assert DOMAINS == ("huggingface", "multimedia", "dailylifeapis")

    def test_load_jsonish_accepts_a_json_array(self, tmp_path):
        p = tmp_path / "a.json"
        _write(p, json.dumps([{"x": 1}, {"x": 2}]))
        assert _load_jsonish(p) == [{"x": 1}, {"x": 2}]

    def test_load_jsonish_falls_back_to_json_lines(self, tmp_path):
        p = tmp_path / "b.json"
        _write(p, '{"x": 1}\n\n{"x": 2}\n')
        assert _load_jsonish(p) == [{"x": 1}, {"x": 2}]

    def test_load_jsonish_empty_file_gives_empty_list(self, tmp_path):
        p = tmp_path / "c.json"
        _write(p, "   \n")
        assert _load_jsonish(p) == []

    def test_parse_strips_instruction_and_dedups_blank_steps(self):
        item = _parse_sample(_taskbench_sample(tool_steps=json.dumps(["a", "  ", "", "b"])), {})
        assert item.instruction == "Summarise the video"
        assert item.source == "taskbench"
        assert item.id == "t-1"
        assert item.gold_nodes == ["a", "b"]

    def test_edges_resolve_operation_names_to_first_occurrence_index(self):
        # tool_nodes: download=0, transcribe=1, (plain-string) download=2, summarise=3
        item = _parse_sample(_taskbench_sample(), {})
        # "download" -> 0 (first occurrence wins), so both edges start at 0
        assert item.gold_edges == [(0, 1), (1, 0), (0, 3)]
        assert item.parse_warnings == []

    def test_self_loop_edge_is_skipped_with_a_warning(self):
        item = _parse_sample(_taskbench_sample(tool_links=json.dumps([{"source": "download", "target": "download"}])), {})
        assert item.gold_edges == []
        assert len(item.parse_warnings) == 1 and "self-loop" in item.parse_warnings[0]

    def test_unresolvable_and_malformed_edges_are_reported(self):
        links = [{"source": "nope", "target": "download"}, "not-a-dict"]
        item = _parse_sample(_taskbench_sample(tool_links=json.dumps(links)), {})
        assert item.gold_edges == []
        assert len(item.parse_warnings) == 2
        assert "unresolved" in item.parse_warnings[0] and "unparsed" in item.parse_warnings[1]

    def test_node_count_mismatch_is_warned(self):
        item = _parse_sample(_taskbench_sample(tool_steps=json.dumps(["only-one"])), {})
        assert any("node count mismatch" in w for w in item.parse_warnings)

    def test_actions_come_from_the_domain_tool_catalog(self):
        item = _parse_sample(_taskbench_sample(), {"api.videos": "list videos"})
        assert item.actions == {"api.videos": "list videos"}

    def test_missing_fields_default_safely(self):
        item = _parse_sample({"id": 7}, {})
        assert item.id == "7" and item.instruction == ""
        assert item.gold_nodes == [] and item.gold_edges == [] and item.actions == {}

    def test_load_domain_json_lines_and_catalog_trimming(self, tmp_path):
        cache = _taskbench_cache(tmp_path, [_taskbench_sample()])
        items = load_domain(cache, "huggingface")
        assert len(items) == 1
        assert items[0].actions == {"api.videos": "list videos", "api.transcribe": "transcribe"}

    def test_load_domain_json_array_variant(self, tmp_path):
        cache = _taskbench_cache(tmp_path, [_taskbench_sample(), _taskbench_sample(id="t-2")], as_json_array=True)
        assert [i.id for i in load_domain(cache, "huggingface")] == ["t-1", "t-2"]

    def test_load_domain_every_official_domain(self, tmp_path):
        cache = _taskbench_cache(tmp_path, [_taskbench_sample()], domains=DOMAINS)
        assert all(len(load_domain(cache, d)) == 1 for d in DOMAINS)

    def test_load_domain_non_dict_tool_desc_yields_empty_catalog(self, tmp_path):
        cache = _taskbench_cache(tmp_path, [_taskbench_sample()], catalog=None)
        _write(cache / "huggingface" / "tool_desc.json", "[1, 2, 3]")
        assert load_domain(cache, "huggingface")[0].actions == {}

    def test_missing_cache_raises_with_the_path(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="TaskBench cache missing"):
            load_domain(tmp_path / "nowhere", "huggingface")


# --------------------------------------------------------------------------- NESTFUL

def _nestful_line(**overrides):
    row = {
        "sample_id": "n-1",
        "input": "  Book a flight and a hotel  ",
        "tools": [{"name": "flights.search", "description": " search "}, {"name": "", "description": "x"}],
        "output": [
            {"label": "var_1", "name": "flights.search", "arguments": {}},
            {"label": "var_2", "name": "hotels.search", "arguments": {"near": "$var_1.result$"}},
            {"label": "var_3", "name": "hotels.book", "arguments": {"id": "$var_2.result$", "ref": "$var_9.result$"}},
            {"label": "var_4", "name": "legacy.book", "arguments": ["not", "a", "dict"]},
            {"label": "var_5", "name": "flights.pay", "arguments": {"back": "$var_5.result$"}},
        ],
    }
    row.update(overrides)
    return row


def _nestful_cache(tmp_path, rows):
    _write(tmp_path / "nestful_data.jsonl", "\n".join(json.dumps(r) for r in rows) + "\n\n")
    return tmp_path


class TestNestfulData:
    def test_gold_nodes_are_the_call_names_in_order(self, tmp_path):
        items = load_nestful(_nestful_cache(tmp_path, [_nestful_line()]))
        assert items[0].gold_nodes == ["flights.search", "hotels.search", "hotels.book", "legacy.book", "flights.pay"]

    def test_data_dependencies_become_edges(self, tmp_path):
        items = load_nestful(_nestful_cache(tmp_path, [_nestful_line()]))
        # var_2 <- var_1 ; var_3 <- var_2 ; unknown var_9 and backward/self refs are dropped
        assert items[0].gold_edges == [(0, 1), (1, 2)]

    def test_actions_filter_out_unnamed_tools_and_trim(self, tmp_path):
        items = load_nestful(_nestful_cache(tmp_path, [_nestful_line()]))
        assert items[0].actions == {"flights.search": "search"}

    def test_instruction_is_trimmed_and_id_kept(self, tmp_path):
        item = load_nestful(_nestful_cache(tmp_path, [_nestful_line()]))[0]
        assert item.instruction == "Book a flight and a hotel" and item.id == "n-1" and item.source == "nestful"

    def test_missing_tools_produce_a_warning(self, tmp_path):
        item = load_nestful(_nestful_cache(tmp_path, [_nestful_line(tools=[])]))[0]
        assert item.parse_warnings == ["no candidate tools"]

    def test_missing_optional_fields_default_safely(self, tmp_path):
        item = load_nestful(_nestful_cache(tmp_path, [{"sample_id": 3}]))[0]
        assert item.id == "3" and item.instruction == "" and item.gold_nodes == [] and item.gold_edges == []

    def test_blank_lines_are_skipped_and_all_rows_loaded(self, tmp_path):
        cache = _nestful_cache(tmp_path, [_nestful_line(sample_id="a"), _nestful_line(sample_id="b")])
        assert [i.id for i in load_nestful(cache)] == ["a", "b"]

    def test_missing_cache_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="NESTFUL cache missing"):
            load_nestful(tmp_path)


# --------------------------------------------------------------------------- WorkflowBench

def _wf_entry(query, apis, code, **extra):
    entry = {"query": query, "apis": apis, "annotated_code": code}
    entry.update(extra)
    return entry


class TestWorkflowbenchData:
    def test_calls_are_parsed_in_order_and_consecutive_duplicates_removed(self, tmp_path):
        code = 'a = is_workflow_actions_url(1)\nb = is_workflow_actions_url(2)\nc = other_unknown(3)\nd = is_workflow_parse(4)'
        cache = tmp_path
        _write(cache / "data_samples.json", json.dumps([_wf_entry("q", ["is.workflow.actions.url", "is.workflow.parse"], code)]))
        item = load_workflowbench(cache)[0]
        assert item.gold_nodes == ["is.workflow.actions.url", "is.workflow.parse"]
        assert item.gold_edges == [(0, 1)]

    def test_actions_map_canonical_id_to_itself(self, tmp_path):
        cache = tmp_path
        _write(cache / "data_samples.json", json.dumps([_wf_entry("q", [" a.b ", "", "c.d"], "")]))
        assert load_workflowbench(cache)[0].actions == {"a.b": "a.b", "c.d": "c.d"}

    def test_id_is_a_stable_hash_of_the_query(self, tmp_path):
        cache = tmp_path
        _write(cache / "data_samples.json", json.dumps([_wf_entry("same query", [], ""), _wf_entry("same query", [], "")]))
        ids = [i.id for i in load_workflowbench(cache)]
        assert ids == ["wf-" + hashlib.md5(b"same query").hexdigest()[:8]] * 2

    def test_no_parsed_calls_adds_a_warning(self, tmp_path):
        cache = tmp_path
        _write(cache / "data_samples.json", json.dumps([_wf_entry("q", ["a.b"], "x = unknown_fn(1)")]))
        item = load_workflowbench(cache)[0]
        assert item.gold_nodes == [] and item.gold_edges == []
        assert item.parse_warnings == ["no api calls parsed from annotated_code"]

    def test_non_list_payload_gives_no_items(self, tmp_path):
        cache = tmp_path
        _write(cache / "data_samples.json", json.dumps({"not": "a list"}))
        assert load_workflowbench(cache) == []

    def test_missing_cache_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="WorkflowBench cache missing"):
            load_workflowbench(tmp_path)


# --------------------------------------------------------------------------- gateway env helpers

class TestGatewayEnv:
    def test_load_gateway_key_true_when_already_in_environment(self, monkeypatch):
        monkeypatch.setenv(gateway_env.ENV_VAR, "from-env")
        assert gateway_env.load_gateway_key() is True

    def test_read_key_from_file_supports_yaml_and_dotenv_and_commented_forms(self, tmp_path):
        p = tmp_path / "creds.yaml"
        # obviously-fake values (must not look like real secrets to the secret scanner)
        _write(p, 'other: x\nLANQU_GATEWAY_API_KEY: "dummy-not-a-real-key"\n# DEEPSEEK_API_KEY=redacted-test-value\n')
        assert gateway_env.read_key_from_file(p, "LANQU_GATEWAY_API_KEY") == "dummy-not-a-real-key"
        assert gateway_env.read_key_from_file(p, "DEEPSEEK_API_KEY") == "redacted-test-value"

    def test_read_key_from_file_missing_file_or_absent_variable_is_empty(self, tmp_path):
        assert gateway_env.read_key_from_file(tmp_path / "nope", "X") == ""
        p = tmp_path / "e"
        _write(p, "UNRELATED=1\n")
        assert gateway_env.read_key_from_file(p, "X") == ""

    def test_read_key_from_file_swallows_os_errors(self, tmp_path, monkeypatch):
        p = tmp_path / "dir"
        p.mkdir()

        def boom(self, *a, **k):
            raise OSError("locked")

        monkeypatch.setattr(type(p), "read_text", boom)
        assert gateway_env.read_key_from_file(p, "X") == ""

    def test_load_env_var_from_file_sets_the_variable_and_existing_value_wins(self, tmp_path, monkeypatch):
        monkeypatch.delenv("SOME_TEST_VAR", raising=False)
        env_file = tmp_path / ".env"
        _write(env_file, "SOME_TEST_VAR=from-file\n")
        assert gateway_env.load_env_var_from_file(env_file, "SOME_TEST_VAR") is True
        assert __import__("os").environ["SOME_TEST_VAR"] == "from-file"
        monkeypatch.setenv("SOME_TEST_VAR", "preset")
        assert gateway_env.load_env_var_from_file(env_file, "SOME_TEST_VAR") is True
        assert __import__("os").environ["SOME_TEST_VAR"] == "preset"

    def test_load_env_var_from_file_false_when_not_found(self, tmp_path, monkeypatch):
        monkeypatch.delenv("SOME_TEST_VAR_2", raising=False)
        assert gateway_env.load_env_var_from_file(tmp_path / "none", "SOME_TEST_VAR_2") is False
