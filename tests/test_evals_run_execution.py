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

"""Tests for evals.public.run_execution (execution-capability evaluation).

The sandbox runner is itself stub-based, so ``main()`` is driven end to end offline against a tiny
synthetic self-built set. No benchmark cache, LLM or network is involved.
Scenarios are compared through ``StubScenario`` members: ``str(StubScenario.ERROR) == "error"``."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

import evals.scoring.case_model as case_model
from evals.public import run_execution
from evals.scoring.case_model import AgentPool

ERROR, SUCCESS = "error", "success"            # str(StubScenario.ERROR) / str(StubScenario.SUCCESS)


# ---------------------------------------------------------------------------------------------- helpers

def _pool(agent="a1", skill="s1") -> AgentPool:
    """A valid AgentPool per evals.scoring.case_model (pool + agents[].skills[].id are required)."""
    return AgentPool.model_validate({
        "pool": "p", "description": "synthetic pool for tests",
        "agents": [{"name": agent, "description": "agent one",
                    "skills": [{"id": skill, "name": "Skill One", "description": "skill one"}]}],
    })


def _pool_dict(agent="a1", skill="s1") -> dict:
    return _pool(agent, skill).model_dump(mode="json")


def _psop(agent="a1", skill="s1", name="step1"):
    return {
        "name": "wf", "description": "d",
        "steps": [{"name": name, "type": "AllSuccess",
                   "subtasks": [{"description": "do", "agent": agent, "skill": skill}],
                   "next": [{"step": "end", "condition": ""}]}],
    }


def _run_dir(base: Path, name: str, records, psops: dict, with_psops_dir=True):
    """Lay out one planning-run directory the way run_worfbench writes it."""
    d = base / name
    d.mkdir(parents=True)
    (d / "items.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    if with_psops_dir:
        (d / "psops").mkdir()
        for item_id, psop in psops.items():
            (d / "psops" / f"{item_id}.json").write_text(json.dumps(psop), encoding="utf-8")
    return d


def _selfbuilt_dir(tmp_path, monkeypatch) -> Path:
    """A tiny synthetic self-built set; keeps the tests independent of the contents of evals/data."""
    data = tmp_path / "data"
    (data / "gold").mkdir(parents=True)
    (data / "agent_pool_p.json").write_text(json.dumps(_pool_dict()), encoding="utf-8")
    (data / "gold" / "G1.json").write_text(json.dumps(_psop()), encoding="utf-8")
    (data / "gold" / "G2.json").write_text("this is not json", encoding="utf-8")

    def case(cid, gold):
        c = {"id": cid, "dimension": "single_step", "title": "t", "intent": "intent " + cid, "agents": ["a1"], "agent_pool": "p"}
        if gold:
            c["gold_psop_file"] = gold
        return c

    (data / "cases.jsonl").write_text("".join(
        json.dumps(c) + "\n" for c in (case("C1", "gold/G1.json"), case("C2", "gold/G2.json"),
                                       case("C3", None), case("C4", "gold/NOPE.json"))), encoding="utf-8")
    # cases + pools are read through case_model.EVALS_DATA_DIR, gold PSOPs through
    # run_execution.SELF_BUILT_DATA_DIR: both point at evals/data in production, so both must be redirected.
    monkeypatch.setattr(case_model, "EVALS_DATA_DIR", data)
    monkeypatch.setattr(run_execution, "SELF_BUILT_DATA_DIR", data)
    return data


# ---------------------------------------------------------------------------------------------- pure helpers

class TestInferBench:
    def test_explicit_bench_field_wins(self):
        assert run_execution._infer_bench(Path("anything"), {"bench": "nestful"}) == "nestful"

    @pytest.mark.parametrize("name,expected", [
        ("run-taskbench", "taskbench"), ("taskbench", "taskbench"), ("x-nestful-full", "nestful"),
        ("prefix-workflowbench", "workflowbench"), ("mystery-run", "worfbench"),
    ])
    def test_bench_is_inferred_from_the_directory_name(self, name, expected):
        assert run_execution._infer_bench(Path(name), {}) == expected


class TestLoadPsop:
    def test_valid_file_round_trips(self, tmp_path):
        p = tmp_path / "a.json"
        p.write_text(json.dumps(_psop()), encoding="utf-8")
        assert run_execution._load_psop(p).steps[0].name == "step1"

    @pytest.mark.parametrize("content", ["not json", "{}", '{"steps": "nope"}'])
    def test_invalid_files_give_none_instead_of_raising(self, tmp_path, content):
        p = tmp_path / "b.json"
        p.write_text(content, encoding="utf-8")
        assert run_execution._load_psop(p) is None

    def test_missing_file_gives_none(self, tmp_path):
        assert run_execution._load_psop(tmp_path / "missing.json") is None


class TestAggregate:
    @staticmethod
    def _result(**kw):
        base = {"crashed": False, "verdict": "pass", "scenario": SUCCESS, "bench": "worfbench",
                "dispatch_completeness": 1.0, "step_coverage": 1.0, "aggregation_order": 1.0,
                "skill_coverage": 1.0, "latency_s": 1.0}
        for k, v in kw.items():
            if v is None:
                base.pop(k, None)
            else:
                base[k] = v
        return base

    def test_empty_input_is_all_zero_without_dividing_by_zero(self):
        s = run_execution.aggregate([])
        assert s["total"] == 0 and s["pass_rate"] == 0.0 and s["avg_latency_s"] == 0.0
        assert s["per_bench"] == {}

    def test_pass_warning_and_crash_are_counted_separately(self):
        s = run_execution.aggregate([
            self._result(), self._result(verdict="warning"),
            self._result(crashed=True, verdict=None, latency_s=None, dispatch_completeness=None),
        ])
        assert (s["total"], s["executed"], s["crashed"]) == (3, 2, 1)
        assert (s["verdict_pass"], s["verdict_warning"]) == (1, 1)
        assert s["pass_rate"] == 0.5

    def test_means_are_taken_over_executed_runs_only(self):
        s = run_execution.aggregate([self._result(latency_s=2.0), self._result(latency_s=4.0),
                                     self._result(crashed=True, latency_s=None)])
        assert s["avg_latency_s"] == 3.0 and s["step_coverage"] == 1.0

    def test_crashed_runs_are_excluded_from_every_mean(self):
        s = run_execution.aggregate([self._result(step_coverage=1.0), self._result(crashed=True, step_coverage=0.0)])
        assert s["step_coverage"] == 1.0          # the crashed run's 0.0 must not drag the mean down

    def test_fault_runs_are_split_into_graceful_and_hard_failures(self):
        s = run_execution.aggregate([
            self._result(scenario=ERROR, verdict="fail"),                 # graceful failure
            self._result(scenario=ERROR, verdict="pass"),                 # passed although injected to fail -> hard
            self._result(scenario=ERROR, crashed=True, verdict=None),     # crashed
            self._result(),                                               # normal run
        ])
        assert s["fault_runs"] == 3 and s["fault_graceful_failures"] == 1
        # "fail" bucket = fault runs that neither failed gracefully nor crashed (here: the one that passed)
        assert s["verdict_fail_fault_runs"] == 1 and s["total"] == 4

    def test_per_bench_breakdown_without_recursion(self):
        s = run_execution.aggregate([self._result(), self._result(bench="nestful", verdict="warning")])
        assert set(s["per_bench"]) == {"worfbench", "nestful"}
        assert s["per_bench"]["nestful"]["verdict_warning"] == 1
        assert "per_bench" not in s["per_bench"]["nestful"]

    def test_without_per_bench(self):
        assert "per_bench" not in run_execution.aggregate([self._result()], with_per_bench=False)


# ---------------------------------------------------------------------------------------------- collection

class TestCollectRunTargets:
    def test_skips_run_dirs_without_items_file(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(run_execution, "EVALS_OUTPUT", tmp_path)
        (tmp_path / "empty").mkdir()
        assert run_execution.collect_run_targets([tmp_path / "empty", tmp_path / "nope"]) == []
        assert "no shard dir with items.jsonl" in capsys.readouterr().out

    def test_skips_shard_dirs_without_psops_dir(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(run_execution, "EVALS_OUTPUT", tmp_path)
        d = tmp_path / "r"
        d.mkdir()
        (d / "items.jsonl").write_text(json.dumps({"id": "i1", "task": "os"}) + "\n", encoding="utf-8")
        assert run_execution.collect_run_targets([d]) == []
        assert "no psops/ dir" in capsys.readouterr().out

    @staticmethod
    def _stub_items(monkeypatch, ids=("i1",)):
        Item = type("Item", (), {"__init__": lambda self, i: setattr(self, "id", i) or setattr(self, "instruction", "intent " + i)})
        parsed = [Item(i) for i in ids]
        monkeypatch.setattr(run_execution, "_load_parsed_items", lambda bench, cache, task: parsed)
        monkeypatch.setattr(run_execution, "build_agent_pool_dict", lambda item: _pool_dict())

    def test_pairs_each_psop_with_its_pool_and_expands_shards(self, tmp_path, monkeypatch):
        monkeypatch.setattr(run_execution, "EVALS_OUTPUT", tmp_path)
        self._stub_items(monkeypatch)
        psops = {"i1": _psop(), "no-record": _psop()}
        base = _run_dir(tmp_path, "run-nestful", [{"id": "i1", "task": "os"}, {"id": "ghost", "task": "os"}], psops)
        shard = _run_dir(tmp_path, "run-nestful-b", [{"id": "i1", "task": "os"}], psops)
        (shard / "psops" / "not-a-psop").mkdir()            # a sub-directory inside psops/ is never a target
        targets = run_execution.collect_run_targets([base])
        assert [t["item_id"] for t in targets] == ["i1", "i1"]    # 'ghost' has no psop, 'no-record' has no item
        assert {t["bench"] for t in targets} == {"nestful"}       # inferred from the directory name
        assert all(t["_pool"].agents[0].name == "a1" and t["_intent"] == "intent i1" for t in targets)
        assert targets[1]["psop_path"].startswith(str(shard))

    def test_the_bench_items_are_loaded_once_per_bench_and_task(self, tmp_path, monkeypatch):
        monkeypatch.setattr(run_execution, "EVALS_OUTPUT", tmp_path)
        self._stub_items(monkeypatch, ids=("a", "b", "c"))
        asked = []
        monkeypatch.setattr(run_execution, "_load_parsed_items", lambda bench, cache, task: asked.append((bench, task)) or [
            type("Item", (), {"id": i, "instruction": i})() for i in ("a", "b", "c")])
        d = _run_dir(tmp_path, "run", [{"id": "a", "task": "os"}, {"id": "b", "task": "os"}, {"id": "c", "task": "wiki"}], {k: _psop() for k in "abc"})
        assert len(run_execution.collect_run_targets([d])) == 3
        assert sorted(asked) == [("worfbench", "os"), ("worfbench", "wiki")]

    def test_unresolvable_pool_is_reported_and_skipped(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(run_execution, "EVALS_OUTPUT", tmp_path)
        self._stub_items(monkeypatch, ids=())
        d = _run_dir(tmp_path, "run", [{"id": "unknown", "task": "os"}], {"unknown": _psop()})
        assert run_execution.collect_run_targets([d]) == []
        assert "pool lookup failed for unknown" in capsys.readouterr().out

    def test_bench_record_field_overrides_the_directory_name(self, tmp_path, monkeypatch):
        monkeypatch.setattr(run_execution, "EVALS_OUTPUT", tmp_path)
        asked = []
        monkeypatch.setattr(run_execution, "_load_parsed_items", lambda bench, cache, task: asked.append(bench) or [])
        d = _run_dir(tmp_path, "run", [{"id": "x", "task": "t", "bench": "taskbench"}], {"x": _psop()})
        run_execution.collect_run_targets([d])
        assert asked == ["taskbench"]


class TestCollectSelfbuiltTargets:
    def test_only_cases_with_an_existing_gold_file_become_targets(self, tmp_path, monkeypatch):
        """C3 declares no gold file and C4 points at a missing one -> dropped here.
        C2's gold file exists but is unparseable -> kept as a target; _run_all reports it as `crashed`."""
        _selfbuilt_dir(tmp_path, monkeypatch)
        targets = run_execution.collect_selfbuilt_targets()
        assert [t["item_id"] for t in targets] == ["C1", "C2"]
        first = targets[0]
        assert (first["bench"], first["task"], first["_intent"]) == ("selfbuilt", "single_step", "intent C1")
        assert first["_pool"].agents[0].name == "a1"
        assert targets[1]["psop_path"].endswith("G2.json")


# ---------------------------------------------------------------------------------------------- _run_all

class TestRunAll:
    @staticmethod
    def _targets(n):
        pool = _pool()
        return [{"bench": "b", "task": "t", "item_id": str(i), "psop_path": f"p{i}", "_pool": pool, "_intent": ""} for i in range(n)]

    def test_fault_scenario_is_assigned_to_every_nth_target_starting_at_zero(self, monkeypatch):
        seen = []

        async def fake_execute(psop, pool, intent, scenario):
            seen.append(str(scenario))
            return {"crashed": False, "verdict": "pass"}
        monkeypatch.setattr(run_execution, "_execute_one", fake_execute)
        monkeypatch.setattr(run_execution, "_load_psop", lambda path: object())
        for ratio, expected_error_indices in ((0.2, [0, 5]), (1.0, [0, 1, 2, 3, 4, 5]), (0.5, [0, 2, 4])):
            seen.clear()
            results = asyncio.run(run_execution._run_all(self._targets(6), ratio))
            assert len(results) == 6
            assert [i for i, s in enumerate(seen) if s == ERROR] == expected_error_indices
            assert all("scenario" in r and r["bench"] == "b" for r in results)

    def test_zero_ratio_means_no_fault_injection(self, monkeypatch):
        seen = []

        async def fake_execute(psop, pool, intent, scenario):
            seen.append(str(scenario))
            return {"crashed": False, "verdict": "pass"}
        monkeypatch.setattr(run_execution, "_execute_one", fake_execute)
        monkeypatch.setattr(run_execution, "_load_psop", lambda path: object())
        asyncio.run(run_execution._run_all(self._targets(4), 0.0))
        assert set(seen) == {SUCCESS}

    def test_unreadable_psop_is_recorded_as_crashed_and_the_run_continues(self, monkeypatch, capsys):
        monkeypatch.setattr(run_execution, "_load_psop", lambda path: None)
        results = asyncio.run(run_execution._run_all(self._targets(3), 0.0))
        assert [r["crashed"] for r in results] == [True, True, True]
        assert all(r["scenario"] == "n/a" and r["error"] == "psop file unreadable" for r in results)
        assert capsys.readouterr().out.count("unreadable psop") == 3

    def test_a_crashing_sandbox_runner_is_itself_recorded_as_a_finding(self, monkeypatch, capsys):
        """_execute_one wraps run_sandbox: a crash becomes a `crashed` result instead of aborting the run."""
        async def boom(*args, **kwargs):
            raise RuntimeError("sandbox exploded")
        monkeypatch.setattr(run_execution, "run_sandbox", boom)
        monkeypatch.setattr(run_execution, "_load_psop", lambda path: object())
        results = asyncio.run(run_execution._run_all(self._targets(2), 0.0))
        assert [r["crashed"] for r in results] == [True, True]
        assert all(r["error"] == "RuntimeError: sandbox exploded" for r in results)
        assert all(isinstance(r["latency_s"], float) for r in results)
        assert capsys.readouterr().out.count("!!") == 2          # a crashed run is flagged, never "OK"


# ---------------------------------------------------------------------------------------------- end to end

class TestMainEndToEnd:
    def test_selfbuilt_run_writes_a_report_and_scores(self, tmp_path, monkeypatch, capsys):
        _selfbuilt_dir(tmp_path, monkeypatch)
        out = tmp_path / "out"
        monkeypatch.setattr(sys, "argv", ["run_execution", "--selfbuilt", "--output", str(out)])
        assert run_execution.main() == 0
        report = json.loads((out / "execution_report.json").read_text(encoding="utf-8"))
        summary, results = report["summary"], report["results"]
        # C1 (readable gold) runs under the ERROR scenario and fails gracefully; C2 (unparseable gold) is kept as a
        # target and reported as crashed. `executed` excludes fault-injected runs, so it is 0 here.
        assert summary["total"] == 2 and summary["crashed"] == 1
        assert summary["fault_runs"] == 1 and summary["fault_graceful_failures"] == 1
        assert summary["executed"] == 0 and summary["pass_rate"] == 0.0
        by_id = {r["item_id"]: r for r in results}
        assert by_id["C1"]["bench"] == "selfbuilt" and by_id["C1"]["crashed"] is False
        assert by_id["C1"]["scenario"] == ERROR                    # index 0 always takes the fault slot
        assert by_id["C1"]["verdict"] == "fail"                     # graceful failure on an injected fault
        assert by_id["C2"]["crashed"] is True and by_id["C2"]["scenario"] == "n/a"
        assert by_id["C2"]["error"] == "psop file unreadable"
        assert "dispatch=" in capsys.readouterr().out

    def test_zero_fault_ratio_runs_the_success_scenario(self, tmp_path, monkeypatch):
        _selfbuilt_dir(tmp_path, monkeypatch)
        out = tmp_path / "out"
        monkeypatch.setattr(sys, "argv", ["run_execution", "--selfbuilt", "--fault-ratio", "0", "--output", str(out)])
        assert run_execution.main() == 0
        assert json.loads((out / "execution_report.json").read_text(encoding="utf-8"))["results"][0]["scenario"] == SUCCESS

    def test_falls_back_to_selfbuilt_when_no_targets_were_collected(self, tmp_path, monkeypatch):
        _selfbuilt_dir(tmp_path, monkeypatch)
        monkeypatch.setattr(run_execution, "EVALS_OUTPUT", tmp_path / "empty-output")
        out = tmp_path / "out"
        monkeypatch.setattr(sys, "argv", ["run_execution", "--runs", "does-not-exist", "--output", str(out)])
        assert run_execution.main() == 0
        # the unknown run dir contributes nothing, so the self-built set (C1 + C2) is used instead
        summary = json.loads((out / "execution_report.json").read_text(encoding="utf-8"))["summary"]
        assert summary["total"] == 2 and summary["fault_runs"] == 1 and summary["crashed"] == 1

    def test_explicit_run_dirs_are_used_instead_of_selfbuilt(self, tmp_path, monkeypatch):
        _selfbuilt_dir(tmp_path, monkeypatch)
        monkeypatch.setattr(run_execution, "EVALS_OUTPUT", tmp_path)
        TestCollectRunTargets._stub_items(monkeypatch)
        _run_dir(tmp_path, "run", [{"id": "i1", "task": "os"}], {"i1": _psop()})
        out = tmp_path / "out"
        monkeypatch.setattr(sys, "argv", ["run_execution", "--runs", "run", "--fault-ratio", "0", "--output", str(out)])
        assert run_execution.main() == 0
        results = json.loads((out / "execution_report.json").read_text(encoding="utf-8"))["results"]
        assert [r["item_id"] for r in results] == ["i1"] and results[0]["bench"] == "worfbench"
