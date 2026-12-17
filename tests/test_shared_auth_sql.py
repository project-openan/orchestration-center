# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Shared-session contracts on a transactional SQLite DBAPI dialect harness.

This harness exercises two independent stores/processes and real transactions;
it does not claim PostgreSQL/MySQL driver or isolation-level verification.
"""

import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
from types import SimpleNamespace

from fastapi import HTTPException, Request
import pytest

from database.utils import user_store
from database.utils.connection_provider import connection_scope
from orchestrate.persistence.errors import StorageError, StorageUnavailableError
from orchestrate.server import auth
from orchestrate.server.sql_sessions import LegacyAuthProvider, check_auth_schema, shared_store


class Cursor:
    def __init__(self, cur):
        self.cur = cur

    def execute(self, sql, params=()):
        sql = (
            sql.replace("%s", "?")
            .replace(" FOR UPDATE", "")
            .replace(" ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin", "")
            # MySQL null-safe equality (dialect.null_safe_equal) → SQLite's IS.
            .replace(" <=> ", " IS ")
        )
        if sql == "BEGIN":
            # Serialize short transactions in the harness, including across
            # processes. Production uses users-row locks instead.
            sql = "BEGIN IMMEDIATE"
        if sql.startswith("SELECT EXTRACT(EPOCH") or sql == "SELECT UNIX_TIMESTAMP()":
            sql = "SELECT CAST(strftime('%s', 'now') AS INTEGER)"
        self.cur.execute(sql, params)
        return self

    def fetchone(self):
        return self.cur.fetchone()

    def close(self):
        self.cur.close()


class Connection:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, timeout=10, isolation_level=None)

    def autocommit(self, value):
        pass

    def cursor(self):
        return Cursor(self.conn.cursor())

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()


class Provider:
    def __init__(self, path, mode="postgresql"):
        self.path = str(path)
        self.mode = mode
        self._lock = threading.RLock()

    def connection(self):
        return Connection(self.path)


@pytest.fixture(params=["postgresql", "mysql"])
def pair(tmp_path, request, monkeypatch):
    path = tmp_path / "auth.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE users (username TEXT PRIMARY KEY, password_hash TEXT, "
            "salt TEXT, role TEXT, must_change_password BOOL, password_scheme TEXT)"
        )
    monkeypatch.setattr(auth, "get_conf", lambda: {"access_token_ttl": "60"})
    a, b = Provider(path, request.param), Provider(path, request.param)
    return shared_store(a), shared_store(b), path


def add_user(path, username="alice", password="FirstPassword9!", role="user", pending=False):
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO users VALUES (?, ?, '', ?, ?, ?)",
            (username, user_store._hash_password_bcrypt(password), role, pending, user_store._CURRENT_PASSWORD_SCHEME),
        )


def issue(store, username="alice", password="FirstPassword9!"):
    account = store.authenticate(username, password)
    assert account
    return store.create(username, account["role"], credential_snapshot=account["_auth_snapshot"])[0]


def test_other_instance_can_validate_and_revoke_without_plaintext_storage(pair):
    a, b, path = pair
    add_user(path)
    token = issue(a)
    assert b.identity(token).username == "alice"
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT token_hash FROM account_sessions").fetchall()
    assert rows == [(hashlib.sha256(token.encode()).hexdigest(),)]
    assert token not in path.read_bytes().decode("utf8", errors="ignore")
    b.revoke(token)
    assert a.identity(token) is None


def test_password_change_fences_inflight_login_and_existing_sessions(pair):
    a, b, path = pair
    add_user(path)
    token = issue(a)
    verified_old = a.authenticate("alice", "FirstPassword9!")
    b.update_password("alice", "SecondPassword9!")
    with pytest.raises(HTTPException) as exc:
        a.create("alice", "user", credential_snapshot=verified_old["_auth_snapshot"])
    assert exc.value.status_code == 401
    assert a.identity(token) is None
    assert b.authenticate("alice", "FirstPassword9!") is None
    assert a.authenticate("alice", "SecondPassword9!")


def test_concurrent_self_password_updates_cannot_overwrite_fresher_credentials(pair):
    a, b, path = pair
    add_user(path)
    old = a.authenticate("alice", "FirstPassword9!")["_auth_snapshot"]
    b.update_password("alice", "WinningPassword9!", expected_snapshot=old)
    with pytest.raises(HTTPException) as exc:
        a.update_password("alice", "LosingPassword9!", expected_snapshot=old)
    assert exc.value.status_code == 409
    assert a.authenticate("alice", "WinningPassword9!")
    assert a.authenticate("alice", "LosingPassword9!") is None


def test_delete_recreate_changes_subject_even_when_password_is_identical(pair):
    a, b, path = pair
    add_user(path)
    token = issue(a)
    old = a.identity(token)
    assert b.subject_authorized(old.subject_id, "user")
    b.delete_account("alice")
    add_user(path)
    token2 = issue(b)
    assert a.identity(token) is None
    assert a.identity(token2).subject_id != old.subject_id
    assert not a.subject_authorized(old.subject_id, "user")


def test_forced_change_is_shared_and_enforced_at_authorization(pair, monkeypatch):
    a, b, path = pair
    add_user(path, pending=True)
    token = issue(a)
    monkeypatch.setattr(auth, "get_session_store", lambda: b)
    request = Request({"type": "http", "headers": [(b"authorization", ("Bearer " + token).encode())]})
    with pytest.raises(HTTPException) as exc:
        auth.require_session_identity(request)
    assert exc.value.status_code == 403
    identity = auth.require_session_identity(request, allow_password_change=True)
    assert identity.must_change_password
    assert not b.subject_authorized(identity.subject_id, identity.role)
    assert b.change_password("alice", "FirstPassword9!", "SecondPassword9!")
    assert a.identity(token) is None
    new_token = issue(a, password="SecondPassword9!")
    assert not b.identity(new_token).must_change_password


def test_role_reduction_invalidates_old_role_and_queued_dispatch(pair):
    a, b, path = pair
    add_user(path, role="admin")
    token = issue(a)
    subject = a.identity(token).subject_id
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE users SET role='user' WHERE username='alice'")
    assert b.identity(token) is None
    assert not b.subject_authorized(subject, "admin")
    assert b.subject_authorized(subject, "user")


def test_legacy_mutation_entries_use_shared_authority(pair):
    a, b, path = pair
    add_user(path)
    token = issue(a)
    with connection_scope(b.provider):
        assert user_store.update_password("alice", "SecondPassword9!")
    assert a.identity(token) is None
    token = issue(a, password="SecondPassword9!")
    with connection_scope(b.provider):
        assert user_store.delete_user("alice")
    assert a.identity(token) is None


def test_role_change_invalidates_sessions_and_grants_the_new_role(pair):
    a, b, path = pair
    add_user(path)
    token = issue(a)
    assert b.update_role("alice", "admin") is True
    assert a.identity(token) is None
    new_token = issue(a)
    assert b.identity(new_token).role == "admin"
    assert b.update_role("alice", "admin") is True
    assert b.update_role("ghost", "admin") is False
    with pytest.raises(ValueError):
        b.update_role("alice", "root")


def test_legacy_role_change_uses_shared_authority(pair):
    a, b, path = pair
    add_user(path)
    token = issue(a)
    with connection_scope(b.provider):
        assert user_store.update_role("alice", "admin")
    assert a.identity(token) is None
    assert b.authenticate("alice", "FirstPassword9!")["role"] == "admin"


def test_session_expiry_and_store_failure_fail_closed(pair, monkeypatch):
    a, b, path = pair
    add_user(path)
    token = issue(a)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE account_sessions SET expires_at=0")
    assert b.identity(token) is None

    def unavailable():
        raise ConnectionError("synthetic outage")

    monkeypatch.setattr(a.provider, "connection", unavailable)
    with pytest.raises(StorageUnavailableError):
        a.identity(token)


def test_session_can_be_validated_by_a_fresh_python_process(pair):
    a, _, path = pair
    add_user(path)
    token = issue(a)
    source = Path(__file__).resolve()
    script = (
        "import runpy,sys; m=runpy.run_path(sys.argv[1]); "
        "s=m['shared_store'](m['Provider'](sys.argv[2],sys.argv[3])); "
        "assert s.identity(sys.stdin.read()).username=='alice'"
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(source), str(path), a.provider.mode],
        input=token,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def add_legacy_user(path, username="legacy", password="FirstPassword9!"):
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO users VALUES (?, ?, '', ?, ?, 'legacy')",
            (username, user_store._hash_password(hashlib.sha256(password.encode()).hexdigest(), ""), "user", False),
        )


def test_check_auth_schema_marks_the_provider_ready(pair):
    a, _, _ = pair
    check_auth_schema(a.provider)
    assert a.provider.shared_auth_ready is True


def test_login_revision_defers_to_verified_snapshots(pair):
    a, _, _ = pair
    assert a.login_revision() is None


def test_authenticate_unknown_user_fails_closed(pair):
    a, _, _ = pair
    assert a.authenticate("ghost", "FirstPassword9!") is None


def test_authenticate_upgrades_legacy_scheme_rows(pair):
    a, b, path = pair
    add_legacy_user(path)
    account = a.authenticate("legacy", "FirstPassword9!")
    assert account and account["username"] == "legacy"
    with sqlite3.connect(path) as conn:
        row = conn.execute("SELECT password_hash, password_scheme FROM users WHERE username='legacy'").fetchone()
    assert row[1] == user_store._CURRENT_PASSWORD_SCHEME
    assert b.authenticate("legacy", "FirstPassword9!")


def test_failed_scheme_upgrade_does_not_reject_a_valid_login(pair, monkeypatch):
    a, _, path = pair
    add_legacy_user(path)

    def refused(*args, **kwargs):
        raise StorageError("upgrade refused")

    monkeypatch.setattr(user_store, "_upgrade_password_scheme", refused)
    account = a.authenticate("legacy", "FirstPassword9!")
    assert account and account["username"] == "legacy"


def test_create_requires_a_credential_snapshot_and_a_known_account(pair):
    a, _, path = pair
    add_user(path)
    with pytest.raises(HTTPException) as exc:
        a.create("alice", "user")
    assert exc.value.status_code == 401
    with pytest.raises(HTTPException) as exc:
        a.create("ghost", "user", credential_snapshot={})
    assert exc.value.status_code == 401


def test_identity_helpers_answer_from_the_shared_authority(pair):
    a, b, path = pair
    add_user(path)
    token = issue(a)
    assert b.identity("") is None
    assert b.validate(token) is True
    assert b.get_username(token) == "alice"
    assert b.get_role(token) == "user"
    assert b.get_username("bogus") is None


def test_requires_password_change_reads_the_shared_users_row(pair):
    a, b, path = pair
    add_user(path, pending=True)
    assert b.requires_password_change("alice") is True
    assert b.requires_password_change("ghost") is False
    assert b.change_password("alice", "FirstPassword9!", "SecondPassword9!")
    assert b.requires_password_change("alice") is False


def test_change_password_rejects_a_wrong_current_password(pair):
    a, _, path = pair
    add_user(path)
    with pytest.raises(HTTPException) as exc:
        a.change_password("alice", "WrongPassword9!", "SecondPassword9!")
    assert exc.value.status_code == 401


def test_revoke_user_invalidates_all_sessions(pair):
    a, b, path = pair
    add_user(path)
    token = issue(a)
    b.revoke_user("alice")
    assert a.identity(token) is None
    b.revoke_user("ghost")  # unknown accounts revoke nothing and raise nothing


def test_unknown_account_mutations_fail_softly(pair):
    a, b, _ = pair
    assert b.update_password("ghost", "Whatever9!") is False
    assert b.delete_account("ghost") is False


def test_unexpected_failures_map_to_storage_errors(pair, monkeypatch):
    a, b, path = pair
    add_user(path)
    token = issue(a)

    def boom(self):
        raise RuntimeError("synthetic outage")

    monkeypatch.setattr(Connection, "commit", boom)
    with pytest.raises(StorageError) as exc:
        a.identity(token)
    assert "Shared account session operation" in str(exc.value)

    monkeypatch.setattr(Connection, "rollback", boom)
    with pytest.raises(StorageError) as exc:
        b.identity(token)
    assert "Shared account session operation" in str(exc.value)


def test_subject_authorized_rejects_invalid_inputs(pair):
    a, _, _ = pair
    assert a.subject_authorized("", "user") is False
    assert a.subject_authorized("any-generation", "root") is False


def test_legacy_provider_keeps_its_own_connection_source():
    handed_out = []
    provider = LegacyAuthProvider("postgresql", lambda: handed_out.append(1) or None)
    with pytest.raises(StorageUnavailableError):
        provider.connection()
    assert handed_out == [1]

    borrowed = object()
    provider = LegacyAuthProvider("postgresql", lambda: borrowed)
    assert provider.connection() is borrowed
