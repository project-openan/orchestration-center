# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Check the deployable center against the published engine distribution."""
import tomllib
from importlib.metadata import version
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
PROJECT = PYPROJECT["project"]


def test_engine_distribution_matches_deployment_and_guides():
    name = "workflow-exec-engine"
    lines = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    pin, = [Requirement(line) for line in lines if line.startswith(name)]
    supported, = [Requirement(dep) for dep in PROJECT["dependencies"] if dep.startswith(name)]
    assert pin.url is None and supported.url is None
    constraint, = pin.specifier
    assert constraint.operator == "=="
    assert constraint.version in supported.specifier
    assert version(name) in pin.specifier
    for guide in ("README.md", "README_zh.md"):
        assert str(pin) in (ROOT / guide).read_text(encoding="utf-8")


def test_api_metadata_matches_center_version():
    from orchestrate.server.frontend_support_server import app

    assert app.openapi()["info"]["version"] == PROJECT["version"]


def test_build_backend_exists():
    """`pip install .` and wheel builds need a backend setuptools really provides.

    Checked by name: setuptools is not installed in the test environment.
    """
    assert PYPROJECT["build-system"]["build-backend"] in {
        "setuptools.build_meta", "setuptools.build_meta:__legacy__"}


def _runtime_requirements():
    lines = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    runtime = []
    for line in lines:
        if line.startswith("# Development dependencies"):
            break
        if line.strip() and not line.startswith("#"):
            runtime.append(Requirement(line))
    return runtime


def test_pyproject_declares_every_runtime_requirement():
    """A wheel install must pull in what the deployment installs from requirements.txt."""
    declared = {Requirement(dep).name.lower() for dep in PROJECT["dependencies"]}
    required = {req.name.lower() for req in _runtime_requirements()}
    assert required - declared == set()
    assert declared - required == set()


def test_packaged_data_files_exist():
    """Every package-data pattern ships at least one file (locales are read via importlib.resources)."""
    for package, patterns in PYPROJECT["tool"]["setuptools"]["package-data"].items():
        base = ROOT.joinpath(*package.split("."))
        for pattern in patterns:
            assert list(base.glob(pattern)), f"{package}: {pattern} matches no file"
