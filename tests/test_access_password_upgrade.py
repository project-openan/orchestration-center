# SPDX-FileCopyrightText: Copyright contributors to the OpenAN project
# SPDX-License-Identifier: Apache-2.0
"""Deprecated SHA-256 file-mode access_password: startup policy and login upgrade (#206)."""
import hashlib
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from common.util.password_hash import FILE_HASH_PREFIX
from orchestrate.server import access_password, account_auth, security_preflight
from orchestrate.server.access_password import (
    ALLOW_LEGACY_ENV,
    is_legacy_access_password,
    update_access_password_in_conf,
    upgrade_legacy_access_password,
)
from orchestrate.server.account_auth import authenticate_account, verify_access_password
from orchestrate.server.security_preflight import (
    LEGACY_ACCESS_PASSWORD_ALLOWED_WARNING,
    LEGACY_ACCESS_PASSWORD_WARNING,
    SecurityPreflightError,
    _legacy_access_password_policy,
)

ROOT = Path(__file__).resolve().parents[1]
PLAINTEXT = "LegacyAdmin9!"
LEGACY = hashlib.sha256(PLAINTEXT.encode()).hexdigest()


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    for name in ("ORCH_DATA_DIR", "ORCH_ACCESS_PASSWORD", ALLOW_LEGACY_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(access_password, "_reported", set())


def _conf(data_dir, stored=LEGACY):
    return {"persistence_mode": "file", "data_dir": str(data_dir), "access_password": stored}


def _write_conf(path, stored=LEGACY, newline="\n"):
    path.write_bytes(newline.join(["# Access password", f"access_password={stored}", "port=8080", ""]).encode())
    return path


# --- format detection -------------------------------------------------------

def test_only_bare_64_hex_is_the_legacy_format():
    assert is_legacy_access_password(LEGACY)
    assert is_legacy_access_password(LEGACY.upper())
    assert not is_legacy_access_password(FILE_HASH_PREFIX + "$2b$12$" + "a" * 53)
    assert not is_legacy_access_password("$2b$12$" + "a" * 53)
    assert not is_legacy_access_password(LEGACY[:-1])
    assert not is_legacy_access_password("")
    assert not is_legacy_access_password(None)


def test_generator_prints_a_v4_bcrypt_value():
    result = subprocess.run([sys.executable, str(ROOT / "generate_access_password.py")],
                            input="GeneratedPass9!\n", capture_output=True, text=True,
                            cwd=str(ROOT), timeout=60, env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert result.returncode == 0, result.stderr
    line = next(line.strip() for line in result.stdout.splitlines() if line.strip().startswith("access_password="))
    value = line.split("=", 1)[1]
    assert value.startswith(FILE_HASH_PREFIX + "$2")
    assert not is_legacy_access_password(value)
    assert verify_access_password(value, "GeneratedPass9!")
    assert "GeneratedPass9!" not in result.stdout


# --- startup policy ---------------------------------------------------------

def test_fresh_file_mode_start_refuses_a_legacy_value(tmp_path):
    with pytest.raises(SecurityPreflightError) as err:
        _legacy_access_password_policy(_conf(tmp_path / "data"))
    assert "generate_access_password.py" in str(err.value)
    assert LEGACY not in str(err.value)


def test_repository_demo_files_do_not_count_as_existing_state(tmp_path):
    data = tmp_path / "data"
    (data / "workflow_storage" / "psop").mkdir(parents=True)
    (data / "workflow_storage" / "psop" / "demo.json").write_text("{}")
    (data / "solution_packages").mkdir()
    (data / "solution_packages" / "demo.zip").write_bytes(b"x")
    with pytest.raises(SecurityPreflightError):
        _legacy_access_password_policy(_conf(data))


@pytest.mark.parametrize("state", [".store/journal", "runtime/jobs/job-1.json",
                                   "workflow_storage/execution_observation.sqlite3"])
def test_existing_deployment_starts_with_a_warning(tmp_path, state):
    data = tmp_path / "data"
    path = data / state
    path.parent.mkdir(parents=True)
    path.write_text("x")
    assert _legacy_access_password_policy(_conf(data)) == (LEGACY_ACCESS_PASSWORD_WARNING,)


def test_escape_hatch_allows_a_fresh_start_without_logging_the_value(tmp_path, monkeypatch):
    monkeypatch.setenv(ALLOW_LEGACY_ENV, "1")
    warnings = _legacy_access_password_policy(_conf(tmp_path / "data"))
    assert warnings == (LEGACY_ACCESS_PASSWORD_ALLOWED_WARNING,)
    assert LEGACY not in warnings[0]


def test_current_formats_and_db_mode_are_not_affected(tmp_path):
    bcrypt_value = access_password.hash_access_password(PLAINTEXT)
    assert _legacy_access_password_policy(_conf(tmp_path / "data", bcrypt_value)) == ()
    assert _legacy_access_password_policy({**_conf(tmp_path / "data"), "persistence_mode": "sql"}) == ()


def test_security_preflight_refuses_fresh_and_warns_existing(tmp_path):
    conf = {**_conf(tmp_path / "data"), "enable_https": "true"}
    with pytest.raises(SecurityPreflightError):
        security_preflight.security_preflight(conf)
    (tmp_path / "data" / ".store").mkdir(parents=True)
    (tmp_path / "data" / ".store" / "journal").write_text("x")
    result = security_preflight.security_preflight(conf)
    assert LEGACY_ACCESS_PASSWORD_WARNING in result.warnings


# --- rewrite on login -------------------------------------------------------

def test_legacy_login_rewrites_to_v4_and_the_next_login_verifies(tmp_path):
    conf_path = _write_conf(tmp_path / "server.conf")
    assert verify_access_password(LEGACY, PLAINTEXT)
    assert upgrade_legacy_access_password(LEGACY, PLAINTEXT, str(conf_path))

    text = conf_path.read_text()
    stored = next(line for line in text.splitlines() if line.startswith("access_password=")).split("=", 1)[1]
    assert stored.startswith(FILE_HASH_PREFIX + "$2")
    assert LEGACY not in text
    assert "# Access password" in text and "port=8080" in text
    assert verify_access_password(stored, PLAINTEXT)
    assert not verify_access_password(stored, "wrong")
    # Already upgraded: a second call is a no-op.
    assert not upgrade_legacy_access_password(stored, PLAINTEXT, str(conf_path))


def test_rewrite_keeps_windows_line_endings(tmp_path):
    conf_path = _write_conf(tmp_path / "server.conf", newline="\r\n")
    assert upgrade_legacy_access_password(LEGACY, PLAINTEXT, str(conf_path))
    raw = conf_path.read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")


def test_authenticate_account_upgrades_after_a_successful_login(monkeypatch):
    calls = []
    monkeypatch.setattr(account_auth, "upgrade_legacy_access_password",
                        lambda s, p, documents=None: calls.append((s, p, documents)))
    documents = object()
    storage = SimpleNamespace(has_users=False, documents=documents)
    user = authenticate_account("admin", PLAINTEXT, conf={"access_password": LEGACY}, storage=storage)
    assert user["username"] == "admin"
    # The documents store is passed so the rewrite is recorded for submitted durable jobs.
    assert calls == [(LEGACY, PLAINTEXT, documents)]


def test_failed_login_never_rewrites(monkeypatch):
    calls = []
    monkeypatch.setattr(account_auth, "upgrade_legacy_access_password", lambda s, p, documents=None: calls.append(1))
    storage = SimpleNamespace(has_users=False)
    for username, password in (("admin", "wrong"), ("other", PLAINTEXT)):
        with pytest.raises(HTTPException):
            authenticate_account(username, password, conf={"access_password": LEGACY}, storage=storage)
    assert calls == []


def test_read_only_config_warns_once_and_keeps_serving(tmp_path, monkeypatch):
    conf_path = _write_conf(tmp_path / "server.conf")
    warnings = []
    monkeypatch.setattr(access_password.logger, "warning", lambda message: warnings.append(message))

    def refuse(*args, **kwargs):
        raise PermissionError("read-only file system")

    monkeypatch.setattr(access_password.tempfile, "mkstemp", refuse)
    assert not upgrade_legacy_access_password(LEGACY, PLAINTEXT, str(conf_path))
    assert not upgrade_legacy_access_password(LEGACY, PLAINTEXT, str(conf_path))
    assert len(warnings) == 1 and "read-only" in warnings[0]
    assert LEGACY not in warnings[0] and PLAINTEXT not in warnings[0]
    assert f"access_password={LEGACY}" in conf_path.read_text()


def test_environment_value_is_not_rewritten(tmp_path, monkeypatch):
    conf_path = _write_conf(tmp_path / "server.conf")
    monkeypatch.setenv("ORCH_ACCESS_PASSWORD", LEGACY)
    assert not upgrade_legacy_access_password(LEGACY, PLAINTEXT, str(conf_path))
    assert f"access_password={LEGACY}" in conf_path.read_text()


def test_rewrite_is_skipped_when_the_file_holds_another_value(tmp_path):
    other = hashlib.sha256(b"someone-else").hexdigest()
    conf_path = _write_conf(tmp_path / "server.conf", stored=other)
    assert not upgrade_legacy_access_password(LEGACY, PLAINTEXT, str(conf_path))
    assert f"access_password={other}" in conf_path.read_text()


def test_commented_lines_are_never_rewritten(tmp_path):
    conf_path = tmp_path / "server.conf"
    conf_path.write_text(f"#access_password={LEGACY}\naccess_password={LEGACY}  # admin\n")
    assert update_access_password_in_conf(str(conf_path), "v4:new", expected=LEGACY)
    assert conf_path.read_text().splitlines() == [f"#access_password={LEGACY}", "access_password=v4:new"]


def test_concurrent_login_upgrade_does_not_warn(tmp_path, monkeypatch):
    """Two logins verify the same legacy value; the second finds it already upgraded."""
    conf_path = _write_conf(tmp_path / "server.conf")
    warnings, debug = [], []
    monkeypatch.setattr(access_password.logger, "warning", lambda message: warnings.append(message))
    monkeypatch.setattr(access_password.logger, "debug", lambda message: debug.append(message))
    assert upgrade_legacy_access_password(LEGACY, PLAINTEXT, str(conf_path))
    warnings.clear()
    assert not upgrade_legacy_access_password(LEGACY, PLAINTEXT, str(conf_path))
    assert warnings == []
    assert any("concurrent login" in message for message in debug)


# --- server.conf file mode and owner ---------------------------------------

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")


@posix_only
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o600])
def test_rewrite_preserves_the_file_mode(tmp_path, mode):
    conf_path = _write_conf(tmp_path / "server.conf")
    conf_path.chmod(mode)
    assert upgrade_legacy_access_password(LEGACY, PLAINTEXT, str(conf_path))
    assert stat.S_IMODE(conf_path.stat().st_mode) == mode


@posix_only
def test_rewrite_continues_when_mode_or_owner_cannot_be_copied(tmp_path, monkeypatch):
    conf_path = _write_conf(tmp_path / "server.conf")
    debug = []
    monkeypatch.setattr(access_password.logger, "debug", lambda message: debug.append(message))

    def refuse(*args, **kwargs):
        raise PermissionError("operation not permitted")

    monkeypatch.setattr(access_password.os, "chmod", refuse)
    monkeypatch.setattr(access_password.os, "chown", refuse)
    assert upgrade_legacy_access_password(LEGACY, PLAINTEXT, str(conf_path))
    assert conf_path.read_text().count("access_password=v4:") == 1
    assert any("file mode" in message for message in debug)
    assert any("owner" in message for message in debug)
