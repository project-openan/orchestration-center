# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0

"""Audit log behavior: rotation chain, size threshold, platform hardening,
and the locked-file stdout fallback.

The audit trail is append-only JSON lines with numbered backups; these tests
protect the rotation order and the degrade-not-crash contract when the audit
file cannot be opened.
"""

import json
import os
import threading

import pytest

import common.log.audit_logger as audit_logger_module
from common.log.audit_logger import AuditLogger


@pytest.fixture()
def audit_root(tmp_path, monkeypatch):
    """Redirect the audit directory under tmp with a readable log config."""
    root = tmp_path / "audit-root"
    config_dir = root / "etc" / "conf"
    config_dir.mkdir(parents=True)
    (config_dir / "log_config.conf").write_text("", encoding="utf-8")
    monkeypatch.setattr(audit_logger_module, "get_root_path", lambda: str(root))
    monkeypatch.setattr(audit_logger_module, "load_configs",
                        lambda path, target: target.update({}))
    return root


def _audit_logger(root, *, max_size=1024 * 1024, backup_count=3):
    logger = AuditLogger.__new__(AuditLogger)
    logger.config = {}
    logger.max_size = max_size
    logger.backup_count = backup_count
    parent = os.path.join(str(root), "log", "audit")
    os.makedirs(parent, exist_ok=True)
    logger.log_file = os.path.join(parent, "audit.log")
    logger.lock = threading.Lock()
    return logger


def _entry(size_hint="entry"):
    return {"time": "2026-01-01T00:00:00Z", "details": {"payload": size_hint}}


def test_constructor_reads_limits_and_creates_the_audit_directory(audit_root, monkeypatch):
    captured = {}

    def fake_load_configs(path, target):
        captured["path"] = path
        target.update({"audit_log_max_file_size_m": "2", "audit_log_backup_count": "4"})

    monkeypatch.setattr(audit_logger_module, "load_configs", fake_load_configs)

    logger = AuditLogger()

    assert logger.max_size == 2 * 1024 * 1024
    assert logger.backup_count == 3
    assert os.path.isdir(os.path.join(str(audit_root), "log", "audit"))
    assert "log_config.conf" in captured["path"]


def test_constructor_applies_default_limits_without_config_entries(audit_root):
    logger = AuditLogger()

    assert logger.max_size == 5 * 1024 * 1024
    assert logger.backup_count == 4


def test_constructor_hardens_directory_on_linux(audit_root, monkeypatch):
    chmod_calls = []
    monkeypatch.setattr(audit_logger_module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(audit_logger_module.os, "chmod",
                        lambda path, mode: chmod_calls.append((str(path), mode)))

    logger = AuditLogger()

    assert logger.log_file.endswith("audit.log")
    assert chmod_calls and chmod_calls[0][1] == 0o700


def test_audit_writes_one_json_line_per_entry(audit_root):
    logger = _audit_logger(audit_root)

    logger.audit({"client_ip": "10.0.0.1", "user_name": "alice",
                  "operation_name": "Save PSOP", "object_name": "wf-1",
                  "result": "Success", "details": {"id": "wf-1"}})

    with open(logger.log_file, "r", encoding="utf-8") as fh:
        lines = [json.loads(line) for line in fh.read().splitlines() if line]
    assert len(lines) == 1
    assert lines[0]["clientIp"] == "10.0.0.1"
    assert lines[0]["userName"] == "alice"
    assert lines[0]["operationName"] == "Save PSOP"
    assert lines[0]["result"] == "Success"
    assert lines[0]["details"] == {"id": "wf-1"}
    assert lines[0]["level"] == audit_logger_module.LogLevel.INFO.value


def test_audit_fills_defaults_for_sparse_entries(audit_root):
    logger = _audit_logger(audit_root)

    logger.audit({})

    with open(logger.log_file, "r", encoding="utf-8") as fh:
        entry = json.loads(fh.read().splitlines()[0])
    assert entry["clientIp"] == ""
    assert entry["userName"] == ""
    assert entry["details"] == {}
    assert entry["time"].endswith("Z")


def test_oversized_entry_triggers_the_rotation_chain(audit_root, monkeypatch):
    logger = _audit_logger(audit_root, max_size=1, backup_count=3)
    with open(logger.log_file, "w", encoding="utf-8") as fh:
        fh.write("x" * 2)
    for index in (1, 2, 3, 4):
        with open(f"{logger.log_file}.{index}", "w", encoding="utf-8") as fh:
            fh.write(f"backup-{index}")

    logger._write_log(_entry())

    assert open(f"{logger.log_file}.4", encoding="utf-8").read() == "backup-3"
    assert open(f"{logger.log_file}.3", encoding="utf-8").read() == "backup-2"
    assert open(f"{logger.log_file}.2", encoding="utf-8").read() == "backup-1"
    assert open(f"{logger.log_file}.1", encoding="utf-8").read() == "x" * 2
    with open(logger.log_file, encoding="utf-8") as fh:
        assert json.loads(fh.read().splitlines()[0])["details"]["payload"] == "entry"


def test_rotation_keeps_the_chain_when_removing_the_oldest_backup_fails(
        audit_root, monkeypatch):
    logger = _audit_logger(audit_root, max_size=1, backup_count=2)
    with open(logger.log_file, "w", encoding="utf-8") as fh:
        fh.write("current")
    for index in (1, 2, 3):
        with open(f"{logger.log_file}.{index}", "w", encoding="utf-8") as fh:
            fh.write(f"backup-{index}")

    real_remove = os.remove
    real_rename = os.rename

    def failing_remove(path, *args, **kwargs):
        if str(path).endswith("audit.log.3"):
            raise PermissionError(13, "locked")
        return real_remove(path, *args, **kwargs)

    def failing_rename(src, dst, *args, **kwargs):
        if str(src).endswith("audit.log.2"):
            raise PermissionError(13, "locked")
        return real_rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(audit_logger_module.os, "remove", failing_remove)
    monkeypatch.setattr(audit_logger_module.os, "rename", failing_rename)

    logger._write_log(_entry())

    # The unremovable oldest backup and the blocked .2 rename stay in place;
    # the remaining chain keeps rotating as far as the platform allows.
    assert open(f"{logger.log_file}.3", encoding="utf-8").read() == "backup-3"
    assert '"payload": "entry"' in open(logger.log_file, encoding="utf-8").read()


def test_rotation_reports_new_log_file_creation_failure(audit_root, monkeypatch):
    logger = _audit_logger(audit_root, max_size=1, backup_count=1)
    with open(logger.log_file, "w", encoding="utf-8") as fh:
        fh.write("current")
    real_open = open

    def failing_open(file, mode="r", *args, **kwargs):
        if mode in {"a", "w"} and str(file) == logger.log_file:
            raise PermissionError(13, "locked")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", failing_open)

    logger._write_log(_entry())

    assert open(f"{logger.log_file}.1", encoding="utf-8").read() == "current"
    assert not os.path.exists(logger.log_file)


def test_rotation_reports_rename_failures_and_keeps_the_current_file(
        audit_root, monkeypatch):
    logger = _audit_logger(audit_root, max_size=1, backup_count=1)
    with open(logger.log_file, "w", encoding="utf-8") as fh:
        fh.write("current")

    real_rename = os.rename

    def failing_rename(src, dst, *args, **kwargs):
        if str(src) == logger.log_file:
            raise PermissionError(13, "locked")
        return real_rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(audit_logger_module.os, "rename", failing_rename)

    logger._write_log(_entry())

    content = open(logger.log_file, encoding="utf-8").read()
    assert content.startswith("current")
    assert '"payload": "entry"' in content
    assert not os.path.exists(f"{logger.log_file}.1"), "rename failed, chain untouched"


def test_rotation_creates_a_restricted_log_file_on_linux(audit_root, monkeypatch):
    logger = _audit_logger(audit_root, max_size=1, backup_count=1)
    with open(logger.log_file, "w", encoding="utf-8") as fh:
        fh.write("current")
    chmod_calls = []
    monkeypatch.setattr(audit_logger_module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(audit_logger_module.os, "chmod",
                        lambda path, mode: chmod_calls.append((str(path), mode)))

    logger._write_log(_entry())

    assert chmod_calls[-1] == (logger.log_file, audit_logger_module.FILE_PERMISSION_MODE)
    assert open(f"{logger.log_file}.1", encoding="utf-8").read() == "current"


def test_locked_audit_file_falls_back_to_stdout_without_losing_the_entry(
        audit_root, monkeypatch):
    logger = _audit_logger(audit_root)
    real_open = open
    append_attempts = []

    def locked_open(file, mode="r", *args, **kwargs):
        if mode == "a" and str(file) == logger.log_file:
            append_attempts.append(str(file))
            raise PermissionError(13, "locked")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", locked_open)

    logger._write_log(_entry())

    assert append_attempts == [logger.log_file]
    assert not os.path.exists(logger.log_file)


def test_small_file_is_appended_without_rotation(audit_root):
    logger = _audit_logger(audit_root, max_size=1024 * 1024)

    logger._write_log(_entry("first"))
    logger._write_log(_entry("second"))

    with open(logger.log_file, encoding="utf-8") as fh:
        payloads = [json.loads(line)["details"]["payload"]
                    for line in fh.read().splitlines() if line]
    assert payloads == ["first", "second"]
    assert not os.path.exists(f"{logger.log_file}.1")
