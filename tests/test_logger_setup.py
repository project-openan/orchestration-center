# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Behaviour tests for common.log.logger_setup.

Verified on Windows (os.name == "nt"); the POSIX-only permission branches
(lines guarded by ``os.name != "nt"``) are exercised by patching os.name for
the duration of a call, mirroring how the module behaves on Linux.
"""

import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from common.log import logger_setup

_REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def tmp_log_dir():
    """Sandbox log directory under the repo (pytest tmp_path is ACL-blocked here)."""
    base = _REPO_ROOT / ".coverage-boost" / "logger-setup-utest"
    shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True, exist_ok=True)
    yield base
    logger_setup.logger.remove()
    logger_setup.logger.add(sys.stderr)
    for path in base.rglob("*"):
        try:
            os.chmod(path, 0o666)
        except OSError:
            pass
    shutil.rmtree(base, ignore_errors=True)


def test_setup_restores_the_umask_on_posix(monkeypatch, tmp_log_dir):
    """On POSIX the handlers are created under a restrictive umask, and the
    pre-existing process umask is put back afterwards."""
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(logger_setup, "_LOG_DIR", tmp_log_dir)
    calls = []
    current = {"mask": 0o022}

    def fake_umask(mask):
        calls.append(mask)
        previous = current["mask"]
        current["mask"] = mask
        return previous

    monkeypatch.setattr(os, "umask", fake_umask)

    logger_setup.add_module_logger("utest-umask")

    assert calls[0] == 0o027
    assert calls[-1] == 0o022
    assert current["mask"] == 0o022
    assert list(tmp_log_dir.glob("utest-umask*.log"))


def test_rotation_compresses_rotated_logs(monkeypatch, tmp_log_dir):
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(logger_setup, "_LOG_DIR", tmp_log_dir)
    logger_setup.add_module_logger("utest-rotation")
    for _ in range(12):
        logger_setup.logger.info("x" * 1_000_000)

    zips = []
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        logger_setup.logger.complete()
        zips = list(tmp_log_dir.glob("utest-rotation*.zip"))
        if zips:
            break
        time.sleep(0.05)

    assert zips, "crossing the 10 MB rotation threshold must compress the old log"
    assert all(path.stat().st_size > 0 for path in zips)


def test_locked_log_file_degrades_to_stdout_only(monkeypatch, tmp_log_dir):
    from pathlib import Path as _Path

    added = []
    original_add = logger_setup.logger.add

    def guarded(sink, *args, **kwargs):
        if isinstance(sink, _Path):
            # The log file cannot be opened (locked by another process).
            raise PermissionError("log file locked")
        added.append(sink)
        return original_add(sink, *args, **kwargs)

    monkeypatch.setattr(logger_setup.logger, "add", guarded)

    # Must not raise: deployment keeps logging on stdout without the file sink.
    logger_setup.add_module_logger("utest-locked")

    assert added == [sys.stdout]
    assert not any(isinstance(sink, _Path) for sink in added)


def test_compression_failure_is_non_fatal(monkeypatch, tmp_log_dir):
    """A compression hook that cannot write its archive returns None so log
    rotation keeps working without the compressed copy."""
    from pathlib import Path as _Path

    captured = {}
    original_add = logger_setup.logger.add

    def capturing(sink, *args, **kwargs):
        if isinstance(sink, _Path):
            captured["compression"] = kwargs.get("compression")
            return original_add(sink, *args, **kwargs)

        return original_add(sink, *args, **kwargs)

    monkeypatch.setattr(logger_setup.logger, "add", capturing)
    monkeypatch.setattr(logger_setup, "_LOG_DIR", tmp_log_dir)

    logger_setup.add_module_logger("utest-compfail")
    compression = captured["compression"]
    assert callable(compression)

    victim = tmp_log_dir / "utest-compfail.log"
    victim.write_text("old log content", encoding="utf-8")
    (tmp_log_dir / "utest-compfail.log.zip").mkdir()  # blocks the archive path

    assert compression(victim) is None
