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

"""Tests for the environment-driven configuration of the public-benchmark tooling.

These pin the behaviour that replaced the hard-coded machine paths:
  * OPENAN_EVAL_CACHE_DIR  -> cache root, default ``evals/cache`` inside the repository
  * OPENAN_PYTHON          -> interpreter used by the orchestrators, default ``sys.executable``
  * OPENAN_FRAMEWORK_PYTHON -> separate interpreter for the comparison frameworks; no default, clear error
  * OPENAN_CREDENTIALS_FILE -> where gateway_env looks for the gateway key

The orchestrator modules are re-imported under each setting (importlib), so their module-level
environment lookups are exercised for real."""

import importlib
import json
import os
import re
import sys
from pathlib import Path

import pytest

from evals.public import gateway_env, run_worfbench, techniques

REPO_ROOT = Path(__file__).resolve().parents[1]


def _reload(name):
    sys.modules.pop(name, None)
    return importlib.import_module(name)


# --------------------------------------------------------------------------- cache root

class TestCacheRoot:
    def test_default_is_inside_the_repository_and_ignored_by_git(self, monkeypatch):
        monkeypatch.delenv("OPENAN_EVAL_CACHE_DIR", raising=False)
        mod = _reload("evals.public.run_worfbench")
        assert mod.DEFAULT_CACHE_ROOT == (REPO_ROOT / "evals" / "cache").resolve()
        assert ".gitignore" in os.listdir(REPO_ROOT)
        ignored = [ln.strip() for ln in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()]
        assert "evals/cache/" in ignored, "the default cache dir must never be committable"

    def test_environment_variable_overrides_the_default(self, monkeypatch, tmp_path):
        monkeypatch.setenv("OPENAN_EVAL_CACHE_DIR", str(tmp_path / "elsewhere"))
        mod = _reload("evals.public.run_worfbench")
        assert mod.DEFAULT_CACHE_ROOT == (tmp_path / "elsewhere").resolve()
        assert mod.cache_dir_for("worfbench") == tmp_path / "elsewhere" / "WorfBench" / "gold_traj"

    def test_user_home_is_expanded(self, monkeypatch):
        monkeypatch.setenv("OPENAN_EVAL_CACHE_DIR", "~/.openan-eval-cache")
        mod = _reload("evals.public.run_worfbench")
        assert "~" not in str(mod.DEFAULT_CACHE_ROOT)
        assert mod.DEFAULT_CACHE_ROOT == (Path.home() / ".openan-eval-cache").resolve()

    def test_a_blank_value_falls_back_to_the_default(self, monkeypatch):
        monkeypatch.setenv("OPENAN_EVAL_CACHE_DIR", "   ")
        mod = _reload("evals.public.run_worfbench")
        assert mod.DEFAULT_CACHE_ROOT == (REPO_ROOT / "evals" / "cache").resolve()

    @pytest.mark.parametrize("bench,sub", [
        ("worfbench", "WorfBench/gold_traj"), ("taskbench", "TaskBench"),
        ("nestful", "NESTFUL"), ("workflowbench", "WorkflowBench"),
    ])
    def test_every_registered_bench_has_a_cache_dir_under_the_root(self, monkeypatch, tmp_path, bench, sub):
        monkeypatch.setenv("OPENAN_EVAL_CACHE_DIR", str(tmp_path / "root"))
        mod = _reload("evals.public.run_worfbench")
        assert mod.BENCH_DEFAULT_CACHE[bench] == tmp_path / "root" / sub
        assert set(mod.BENCH_DEFAULT_CACHE) == set(mod.BENCHES)

    def test_the_registry_matches_the_helper_for_every_bench(self, monkeypatch):
        monkeypatch.delenv("OPENAN_EVAL_CACHE_DIR", raising=False)
        mod = _reload("evals.public.run_worfbench")
        assert all(mod.BENCH_DEFAULT_CACHE[b] == mod.cache_dir_for(b) for b in mod.BENCHES)

    def test_cli_help_no_longer_shows_a_machine_path(self):
        text = run_worfbench.build_parser().format_help()
        assert "OpenAN\\public-eval-cache" not in text and "D:\\" not in text
        assert "OPENAN_EVAL_CACHE_DIR" in text

    def test_an_unknown_bench_name_is_a_clear_error(self):
        with pytest.raises(KeyError):
            run_worfbench.cache_dir_for("no-such-bench")


# --------------------------------------------------------------------------- prompt adapter

class TestIntentToPsopPrompt:
    ARGS = ("Find all .txt files containing Linux", '[{"agent": "bash"}]', '{"type": "object"}')

    def test_uses_the_prompt_builder_that_exists_on_main(self):
        from orchestrate.core import prompts
        assert hasattr(prompts, "build_psop_generation_prompt")
        assert not hasattr(prompts, "get_intent_to_psop_prompt")      # the old name is gone on main

    def test_keeps_the_user_intent_wording_of_the_retired_prompt(self):
        text = techniques._intent_to_psop_prompt(*self.ARGS)
        assert "## User Intent" in text and "from the supplied user intent" in text
        assert "Business Input" not in text and "business input" not in text
        assert self.ARGS[0] in text and self.ARGS[1] in text and self.ARGS[2] in text

    def test_rag_defaults_to_none_and_is_included_when_given(self):
        assert "## Planning Knowledge\nnone" in techniques._intent_to_psop_prompt(*self.ARGS)
        assert "## Planning Knowledge\nRAG-TEXT" in techniques._intent_to_psop_prompt(*self.ARGS, "RAG-TEXT")

    def test_the_pipeline_stage_uses_the_adapter(self, monkeypatch):
        """pipeline() stage 3 must build its prompt through the adapter (not the removed function)."""
        seen = {}

        class _LLM:
            def ask_llm(self, prompt):
                seen.setdefault("prompts", []).append(prompt)
                # stage 1 -> tasks, stage 2 -> skills, stage 3 -> PSOP json
                n = len(seen["prompts"])
                if n == 1:
                    return None, json.dumps(["task one", "task two"])
                if n == 2:
                    return None, json.dumps({"task one": "bash", "task two": "bash"})
                return None, json.dumps({
                    "name": "wf", "description": "d",
                    "steps": [{"name": "step1", "type": "AllSuccess",
                               "subtasks": [{"description": "do", "agent": "a", "skill": "bash"}],
                               "next": [{"step": "end", "condition": ""}]}],
                })

        from evals.scoring.case_model import AgentPool
        pool = AgentPool.model_validate({"pool": "p", "agents": [
            {"name": "a", "description": "x", "skills": [{"id": "bash", "name": "B", "description": "b"}]}]})
        monkeypatch.setattr(techniques, "_pool_for", lambda item: pool)
        gen = type("Gen", (), {"_llm": _LLM()})()
        item = techniques.WorfBenchItem(id="1", source="os", instruction="do the thing",
                                        actions={"bash": "run code"})
        psop = techniques.pipeline(gen, item)
        assert len(seen["prompts"]) == 3
        stage3 = seen["prompts"][2]
        assert "## User Intent" in stage3                     # built by the adapter
        assert "Pre-decomposed tasks and matched skills" in stage3
        assert psop.steps[0].name == "step1"


# --------------------------------------------------------------------------- orchestrator environment

ORCH_ARGS = ("evals.public.orchestrator", "evals.public.orchestrator_glm")


class TestOrchestratorEnvironment:
    @pytest.mark.parametrize("module", ORCH_ARGS)
    def test_root_is_derived_from_the_file_not_from_a_machine_path(self, module, monkeypatch):
        monkeypatch.delenv("OPENAN_PYTHON", raising=False)
        monkeypatch.delenv("OPENAN_FRAMEWORK_PYTHON", raising=False)
        mod = _reload(module)
        assert mod.ROOT == REPO_ROOT
        assert mod.OUT == REPO_ROOT / "evals" / "output"
        assert mod.GEN.endswith(os.path.join("evals", "public", "frameworks", "gen_plans.py"))
        # Every location is derived from this file / the environment, never from a literal in the source.
        src = (REPO_ROOT / (module.replace('.', '/') + ".py")).read_text(encoding="utf-8")
        assert not re.search(r"[A-Za-z]:\\", src), "no drive-letter path may be hard-coded"
        assert mod.ROOT == Path(mod.__file__).resolve().parents[2]

    @pytest.mark.parametrize("module", ORCH_ARGS)
    def test_python_defaults_to_the_running_interpreter_and_can_be_overridden(self, module, monkeypatch):
        monkeypatch.setattr(sys, "executable", r"/opt/venv/bin/python3")
        monkeypatch.delenv("OPENAN_PYTHON", raising=False)
        monkeypatch.delenv("OPENAN_FRAMEWORK_PYTHON", raising=False)
        assert _reload(module).PY == r"/opt/venv/bin/python3"
        monkeypatch.setenv("OPENAN_PYTHON", r"/other/python.exe")
        assert _reload(module).PY == r"/other/python.exe"

    @pytest.mark.parametrize("module", ORCH_ARGS)
    def test_framework_python_has_no_silent_default(self, module, monkeypatch):
        monkeypatch.delenv("OPENAN_PYTHON", raising=False)
        monkeypatch.delenv("OPENAN_FRAMEWORK_PYTHON", raising=False)
        mod = _reload(module)
        assert mod.FPY == ""
        with pytest.raises(SystemExit, match="OPENAN_FRAMEWORK_PYTHON is not set"):
            mod.require_framework_python()

    @pytest.mark.parametrize("module", ORCH_ARGS)
    def test_framework_python_is_read_from_the_environment_and_trimmed(self, module, monkeypatch):
        monkeypatch.delenv("OPENAN_PYTHON", raising=False)
        monkeypatch.setenv("OPENAN_FRAMEWORK_PYTHON", "  /fw-venv/bin/python  ")
        mod = _reload(module)
        assert mod.require_framework_python() == "/fw-venv/bin/python"

    @pytest.mark.parametrize("module", ORCH_ARGS)
    def test_no_subprocess_launch_uses_the_raw_variable(self, module):
        """Guard against reintroducing `str(FPY)`, which would launch the literal string "None"."""
        src = (REPO_ROOT / (module.replace('.', '/') + ".py")).read_text(encoding="utf-8")
        assert "str(FPY)" not in src
        assert src.count("require_framework_python()") >= 2          # definition + at least one launch site

    def test_the_wave_definitions_are_data_not_paths(self, monkeypatch):
        monkeypatch.delenv("OPENAN_PYTHON", raising=False)
        monkeypatch.delenv("OPENAN_FRAMEWORK_PYTHON", raising=False)
        mod = _reload("evals.public.orchestrator")
        assert all(w["items"].startswith(str(REPO_ROOT)) for w in mod.WAVES)
        assert all(Path(w["items"]).is_absolute() for w in mod.WAVES)


# --------------------------------------------------------------------------- launch sites

class TestLaunchWaveUsesTheConfiguredInterpreters:
    """launch_wave() spawns subprocesses. Stub Popen on the module object under test and assert on the exact
    command lines.

    Ordering matters here and was a real defect: patching by import string and THEN reloading the module leaves
    the stub on the discarded module, so launch_wave() ran with the real Popen. The fixture therefore reloads
    first and patches the object that the tests go on to use; the tests never reload again."""
    WAVE = {"bench": "worfbench", "shards": 2, "fw_shards": 2, "per_task": "7", "outbase": "wb", "items": "items.jsonl"}

    @pytest.fixture
    def launched(self, monkeypatch, tmp_path):
        """-> (module under test, list of Popen calls). Env is set BEFORE the module is imported."""
        calls = []

        class _FakePopen:
            def __init__(self, args, **kwargs):
                calls.append((list(args), kwargs))
                self.pid = 4242

        monkeypatch.setenv("OPENAN_PYTHON", "/openan-venv/bin/python")
        monkeypatch.setenv("OPENAN_FRAMEWORK_PYTHON", "/fw-venv/bin/python")
        monkeypatch.setenv("LANQU_GATEWAY_API_KEY", "dummy-gateway-key-for-tests")
        mod = _reload("evals.public.orchestrator_glm")                 # imported WITH the env above in place
        monkeypatch.setattr(mod.subprocess, "Popen", _FakePopen, raising=True)   # on the object the tests use
        monkeypatch.setattr(mod, "LOG", tmp_path)
        monkeypatch.setattr(mod, "OUT", tmp_path)
        return mod, calls

    @staticmethod
    def _split(calls):
        openan = [c for c in calls if "evals.public.run_worfbench" in c[0]]
        framework = [c for c in calls if any(str(a).endswith("gen_plans.py") for a in c[0])]
        return openan, framework

    def test_every_shard_is_launched_with_its_own_interpreter(self, launched):
        mod, calls = launched
        mod.launch_wave(self.WAVE)
        openan, framework = self._split(calls)
        assert len(openan) == 2 and len(framework) == 6 and len(calls) == 8     # 2 OpenAN + 3 frameworks x 2
        assert all(c[0][0] == "/openan-venv/bin/python" for c in openan)            # OPENAN_PYTHON -> command line
        assert all(c[0][0] == "/fw-venv/bin/python" for c in framework)             # OPENAN_FRAMEWORK_PYTHON -> command line
        assert {c[0][c[0].index("--framework") + 1] for c in framework} == {"langgraph", "agents", "ag2"}
        assert sorted(c[0][c[0].index("--shard-index") + 1] for c in openan) == ["0", "1"]

    def test_shards_run_in_the_repo_root_with_the_gateway_environment(self, launched):
        mod, calls = launched
        mod.launch_wave(self.WAVE)
        assert all(kw["cwd"] == str(mod.ROOT) for _, kw in calls)
        openan, framework = self._split(calls)
        fw_env = next(kw["env"] for c, kw in framework)
        # the key is read through require_gateway_key() at launch time (never cached at import)
        assert fw_env["FW_LLM_API_KEY"] == "dummy-gateway-key-for-tests"
        assert fw_env["OPENAI_API_KEY"] == "dummy-gateway-key-for-tests"
        assert fw_env["FW_LLM_BASE_URL"] == mod.GATEWAY_BASE
        assert next(kw["env"] for c, kw in openan)["EVAL_DISABLE_FILE_LOG"] == "1"

    def test_a_missing_framework_interpreter_is_refused_but_only_after_the_openan_shards_started(self, launched, monkeypatch):
        """Documents current behaviour: the guard fires when the FIRST framework shard is built, which is after the
        OpenAN shards have already been spawned. A caller that forgets OPENAN_FRAMEWORK_PYTHON therefore leaves
        orphan OpenAN processes behind. Pinned here so that a change in either direction is noticed."""
        mod, calls = launched
        monkeypatch.setattr(mod, "FPY", "")                              # as if OPENAN_FRAMEWORK_PYTHON were not set
        with pytest.raises(SystemExit, match="OPENAN_FRAMEWORK_PYTHON is not set"):
            mod.launch_wave(self.WAVE)
        openan, framework = self._split(calls)
        assert len(openan) == self.WAVE["shards"] and framework == []

    def test_a_missing_gateway_key_is_refused_before_any_framework_shard_is_launched(self, launched, monkeypatch):
        mod, calls = launched
        monkeypatch.delenv("LANQU_GATEWAY_API_KEY")                       # the fixture set one; take it away again
        with pytest.raises(SystemExit, match="gateway key unavailable"):
            mod.launch_wave(self.WAVE)
        openan, framework = self._split(calls)
        assert framework == []                                 # no framework shard was started without a key
        assert len(openan) == self.WAVE["shards"]              # OpenAN shards were already launched first (same ordering as the FPY guard)


# --------------------------------------------------------------------------- credentials file

class TestCredentialsFile:
    def test_default_points_at_the_harness_credentials_file(self):
        assert gateway_env.DEFAULT_CREDENTIALS_FILE == Path.home() / ".dsh" / ".credentials.yaml"

    def test_environment_variable_selects_another_file(self, tmp_path, monkeypatch):
        monkeypatch.delenv(gateway_env.ENV_VAR, raising=False)
        creds = tmp_path / "creds.yaml"
        creds.write_text(f"{gateway_env.ENV_VAR}: from-custom-file\n", encoding="utf-8")
        monkeypatch.setenv(gateway_env.ENV_VAR_CREDENTIALS_FILE, str(creds))
        assert gateway_env.load_gateway_key() is True
        assert os.environ[gateway_env.ENV_VAR] == "from-custom-file"

    def test_a_blank_override_means_the_default(self, tmp_path, monkeypatch):
        monkeypatch.delenv(gateway_env.ENV_VAR, raising=False)
        monkeypatch.setattr(gateway_env, "DEFAULT_CREDENTIALS_FILE", tmp_path / "default.yaml")
        (tmp_path / "default.yaml").write_text(f"{gateway_env.ENV_VAR}: from-default\n", encoding="utf-8")
        monkeypatch.setenv(gateway_env.ENV_VAR_CREDENTIALS_FILE, "  ")
        assert gateway_env.load_gateway_key() is True
        assert os.environ[gateway_env.ENV_VAR] == "from-default"

    def test_no_key_anywhere_returns_false_without_touching_the_environment(self, tmp_path, monkeypatch):
        monkeypatch.delenv(gateway_env.ENV_VAR, raising=False)
        monkeypatch.setenv(gateway_env.ENV_VAR_CREDENTIALS_FILE, str(tmp_path / "missing.yaml"))
        assert gateway_env.load_gateway_key() is False
        assert gateway_env.ENV_VAR not in os.environ


# --------------------------------------------------------------------------- sys.path bootstrap

class TestFrameworkExchangeBootstrap:
    def test_repo_root_is_inserted_without_a_machine_path(self):
        src = (REPO_ROOT / "evals" / "public" / "framework_exchange.py").read_text(encoding="utf-8")
        assert 'sys.path.insert(0, str(Path(__file__).resolve().parents[2]))' in src
        assert "OpenAN" not in src, "the bootstrap must not name a machine-specific checkout directory"
