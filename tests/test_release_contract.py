# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Check the deployable center against the published engine distribution."""
import tomllib
from importlib.metadata import version
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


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
