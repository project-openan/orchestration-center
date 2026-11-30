# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Storage contract and failure-interleaving tests; optional real SQL backends."""

import contextvars
import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from orchestrate.persistence.documents import FileDocuments, SqlDocuments, bound_sql_connection
from orchestrate.persistence.errors import (
    StorageConflictError,
    StorageCorruptionError,
    StorageUnavailableError,
    StorageValidationError,
)


@pytest.fixture(params=["file", "mysql", "postgresql"])
def documents(request, tmp_path):
    mode = request.param
    if mode == "file":
        yield FileDocuments(tmp_path)
        return
    prefix = "ORCH_MYSQL_TEST_" if mode == "mysql" else "ORCH_POSTGRESQL_TEST_"
    if not os.environ.get(prefix + "HOST"):
        pytest.skip("Real SQL integration is opt-in")
    from database.utils.connection_provider import SqlConnectionProvider

    database = "orch_storage_" + uuid4().hex[:16]
    config = dict(
        host=os.environ[prefix + "HOST"],
        user=os.environ.get(prefix + "USER", "root" if mode == "mysql" else "postgres"),
        password=os.environ.get(prefix + "PASSWORD", ""),
        port=int(os.environ.get(prefix + "PORT", 3306 if mode == "mysql" else 5432)),
        database=database,
    )
    provider = SqlConnectionProvider(mode, config)
    store = SqlDocuments(provider)
    store.initialize()
    try:
        yield store
    finally:
        provider.close()
        if mode == "mysql":
            import pymysql

            conn = pymysql.connect(**{k: v for k, v in config.items() if k != "database"}, autocommit=True)
            with conn.cursor() as cur:
                cur.execute(f"DROP DATABASE `{database}`")
        else:
            import psycopg2

            conn = psycopg2.connect(**{**config, "database": "postgres"})
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(f'DROP DATABASE "{database}" WITH (FORCE)')
        conn.close()


def test_transaction_rolls_back_both_documents(documents):
    with pytest.raises(ValueError):
        with documents.transaction():
            documents.save("solution_packages", "pkg", {"id": "pkg"})
            documents.save("sandbox_templates", "workflow", {"id": "workflow"})
            raise ValueError("link failed")
    assert documents.get("solution_packages", "pkg") is None
    assert documents.get("sandbox_templates", "workflow") is None


def test_two_clients_observe_commits_and_revision_conflicts(documents):
    second = FileDocuments(documents.root) if isinstance(documents, FileDocuments) else SqlDocuments(documents.provider)
    revision = documents.save("preflows", "one", {"id": "one"}, expected_revision=0)
    assert second.get("preflows", "one") == {"id": "one"}
    second.save("preflows", "one", {"id": "new"}, expected_revision=revision)
    with pytest.raises(StorageConflictError):
        documents.save("preflows", "one", {"id": "lost"}, expected_revision=revision)
    assert documents.get("preflows", "one")["id"] == "new"


def test_transaction_gate_prevents_read_modify_write_lost_updates(documents):
    documents.save("counter", "one", {"n": 0})

    def increment(_):
        with documents.transaction():
            value = documents.get("counter", "one")
            value["n"] += 1
            documents.save("counter", "one", value)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(increment, range(20)))
    assert documents.get("counter", "one") == {"n": 20}


def test_caught_nested_failure_marks_entire_uow_for_rollback(documents):
    with pytest.raises(StorageUnavailableError):
        with documents.transaction():
            documents.save("counter", "one", {"n": 1})
            try:
                with documents.transaction():
                    raise ValueError("nested failure")
            except ValueError:
                pass
    assert documents.get("counter", "one") is None


def test_file_partial_replacement_is_recovered_before_any_read(tmp_path, monkeypatch):
    import orchestrate.persistence.documents as module

    store = FileDocuments(tmp_path)
    original = module._atomic
    failed = False

    def fault(path, text):
        nonlocal failed
        if str(path).endswith("b.json") and not failed:
            failed = True
            raise OSError("simulated disk failure after a was published")
        return original(path, text)

    monkeypatch.setattr(module, "_atomic", fault)
    with pytest.raises(StorageUnavailableError):
        with store.transaction():
            store.save("counter", "a", {"n": 1})
            store.save("counter", "b", {"n": 2})
    # Same process, no restart: first read must roll forward b, not expose half-state.
    assert store.get("counter", "a") == {"n": 1}
    assert store.get("counter", "b") == {"n": 2}
    assert not store._state.journal.exists()


def test_sql_legacy_commit_is_owned_by_outer_transaction(documents):
    if isinstance(documents, FileDocuments):
        pytest.skip("SQL transaction ownership contract")
    from database.utils.db_connection import create_connection

    with pytest.raises(ValueError):
        with documents.transaction():
            borrowed = create_connection()
            documents.save("counter", "one", {"n": 1})
            borrowed.commit()
            borrowed.close()
            raise ValueError("outer command fails")
    assert documents.get("counter", "one") is None


def test_preflow_package_and_sandbox_use_same_selected_backend(documents, sample_psop_dict):
    from orchestrate.persistence.document_models import DocumentPreflowRepository
    from orchestrate.core.model.preflow import PreFlow
    from orchestrate.sandbox.store import SandboxStore
    from orchestrate.sandbox.models import StubTemplate
    from orchestrate.solution_package.manager import SolutionPackageManager

    packages = SolutionPackageManager(storage_dir="unused", documents=documents)
    packages.store_solution_package("example.pdf", {"chapter": "content"})
    packages.link_workflow("example.pdf", "wf")
    other = SolutionPackageManager(storage_dir="unused", documents=documents)
    assert other.retrieve_by_filename("example.pdf")["workflow_id"] == "wf"
    sandbox = SandboxStore(documents=documents)
    sandbox.save_templates("wf", [StubTemplate(response_text="example")])
    assert SandboxStore(documents=documents).load_templates("wf")[0].response_text == "example"


def test_job_leases_cancel_and_replay_are_visible_on_second_instance(documents):
    from orchestrate.runtime.durable_runs import JobRepository, LeaseLost

    a, b = JobRepository(documents), JobRepository(documents)
    job = a.submit("execution", {"intent": "test"}, "alice", idempotency_key="retry")
    assert b.submit("execution", {"intent": "test"}, "alice", idempotency_key="retry")["job_id"] == job["job_id"]
    claimed = a.claim(job["job_id"], "instance-A")
    assert b.claim(job["job_id"], "instance-B") is None
    a.append(job["job_id"], "instance-A", claimed["fence"], {"type": "start"})
    snapshot, rows = b.read_events(job["job_id"], "alice")
    assert snapshot["last_seq"] == rows[-1]["seq"] == 1
    assert b.get(job["job_id"], "bob") is None
    b.cancel(job["job_id"], "alice")
    with pytest.raises(LeaseLost):
        a.mark_dispatch(job["job_id"], "instance-A", claimed["fence"])


def test_dispatch_unknown_cannot_be_automatically_reclaimed(documents):
    from orchestrate.runtime.durable_runs import JobRepository, LeaseLost

    a, b = JobRepository(documents), JobRepository(documents)
    job = a.submit("execution", {"intent": "test"}, "alice")
    claimed = a.claim(job["job_id"], "instance-A")
    a.mark_dispatch(job["job_id"], "instance-A", claimed["fence"])
    with documents.transaction():
        current = documents.get("run_jobs", job["job_id"])
        current["lease_until"] = documents.now() - 1
        documents.save("run_jobs", job["job_id"], current)
    assert b.observe_stale(job["job_id"])["status"] == "reconciliation_required"
    assert b.claim(job["job_id"], "instance-B") is None
    with pytest.raises(LeaseLost):
        a.finish(job["job_id"], "instance-A", claimed["fence"], "succeeded")


def test_terminal_state_and_last_event_are_one_snapshot(documents):
    from orchestrate.runtime.durable_runs import JobRepository

    repo = JobRepository(documents)
    job = repo.submit("execution", {}, "alice")
    claimed = repo.claim(job["job_id"], "A")
    repo.finish(job["job_id"], "A", claimed["fence"], "succeeded", {"value": 1})
    snapshot, rows = repo.read_events(job["job_id"], "alice")
    assert snapshot["status"] == "succeeded"
    assert rows[-1]["seq"] == snapshot["last_seq"]
    assert rows[-1]["event"]["data"]["status"] == "succeeded"


def test_real_shared_session_revocation_and_login_race(documents):
    if isinstance(documents, FileDocuments):
        pytest.skip("Real SQL identity contract")
    from database.utils.connection_provider import SqlConnectionProvider
    from database.utils.user_store import _hash_password_bcrypt, _CURRENT_PASSWORD_SCHEME
    from orchestrate.server.sql_sessions import shared_store
    from fastapi import HTTPException

    provider = documents.provider
    conn = provider.connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "CREATE TABLE users (username VARCHAR(64) PRIMARY KEY,password_hash VARCHAR(128),"
                "salt VARCHAR(64),role VARCHAR(16),must_change_password BOOLEAN,password_scheme VARCHAR(16))"
            )
            cur.execute(
                "INSERT INTO users VALUES(%s,%s,%s,%s,%s,%s)",
                ("alice", _hash_password_bcrypt("FirstPassword9!"), "", "user", False, _CURRENT_PASSWORD_SCHEME),
            )
        conn.commit()
    finally:
        conn.close()
    second = SqlConnectionProvider(provider.mode, provider.config)
    try:
        a, b = shared_store(provider), shared_store(second)
        account = a.authenticate("alice", "FirstPassword9!")
        token, _ = a.create("alice", "user", credential_snapshot=account["_auth_snapshot"])
        assert b.identity(token).username == "alice"
        old = a.authenticate("alice", "FirstPassword9!")
        b.update_password("alice", "SecondPassword9!")
        assert a.identity(token) is None
        with pytest.raises(HTTPException):
            a.create("alice", "user", credential_snapshot=old["_auth_snapshot"])
        assert b.authenticate("alice", "SecondPassword9!")
    finally:
        second.close()


def test_real_sql_job_is_observable_and_cancellable_from_fresh_process(documents):
    if isinstance(documents, FileDocuments):
        pytest.skip("File mode intentionally allows only one process")
    import subprocess
    import sys
    from orchestrate.runtime.durable_runs import JobRepository, LeaseLost

    repo = JobRepository(documents)
    job = repo.submit("sandbox", {}, "alice")
    claimed = repo.claim(job["job_id"], "first-process")
    source = """import json,sys
from database.utils.connection_provider import SqlConnectionProvider
from orchestrate.persistence.documents import SqlDocuments
from orchestrate.runtime.durable_runs import JobRepository
v=json.load(sys.stdin)
p=SqlConnectionProvider(v['mode'],v['config'])
r=JobRepository(SqlDocuments(p))
assert r.get(v['id'],'alice')['status']=='preparing'
assert r.get(v['id'],'bob') is None
assert r.cancel(v['id'],'alice')['status']=='cancelled'
p.close()
"""
    result = subprocess.run(
        [sys.executable, "-c", source],
        input=json.dumps({"mode": documents.provider.mode, "config": documents.provider.config, "id": job["job_id"]}),
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert repo.get(job["job_id"], "alice")["status"] == "cancelled"
    with pytest.raises(LeaseLost):
        repo.append(job["job_id"], "first-process", claimed["fence"], {"type": "complete"})


def test_reimport_during_generation_cannot_attach_old_workflow(documents):
    from orchestrate.solution_package.manager import SolutionPackageManager

    manager = SolutionPackageManager(storage_dir="unused", documents=documents)
    manager.store_solution_package("sample.pdf", {"flow": "old"})
    revision = manager.source_revision("sample.pdf")
    manager.store_solution_package("sample.pdf", {"flow": "new"})
    with pytest.raises(StorageConflictError):
        with documents.transaction():
            documents.save("counter", "generated", {"workflow": "old-generation"})
            manager.link_workflow("sample.pdf", "old-generation", expected_revision=revision)
    assert documents.get("counter", "generated") is None
    assert "workflow_id" not in manager.retrieve_by_filename("sample.pdf")


def test_atomic_write_retries_when_windows_temporarily_locks_the_target(tmp_path, monkeypatch):
    """Windows refuses os.replace onto a file an external handle (AV/indexer) holds
    open; the atomic write must retry the transient denial instead of failing the
    whole storage transaction (observed as StorageUnavailableError under the
    sandbox-events append loop)."""
    from orchestrate.persistence import documents as documents_module

    real_replace = os.replace
    attempts = {"count": 0}

    def flaky_replace(src, dst):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise PermissionError(5, "Access is denied")
        return real_replace(src, dst)

    monkeypatch.setattr(documents_module.os, "replace", flaky_replace)
    docs = FileDocuments(tmp_path)

    docs.save("runtime_jobs", "doc", {"status": "succeeded"})

    assert attempts["count"] >= 2  # at least one transient denial was retried away
    assert docs.get("runtime_jobs", "doc") == {"status": "succeeded"}

    monkeypatch.setattr(documents_module.os, "replace", real_replace)  # restore before overwriting
    docs.save("runtime_jobs", "doc", {"status": "committed"})
    assert docs.get("runtime_jobs", "doc") == {"status": "committed"}


def test_documents_reject_invalid_namespace_and_key(documents):
    with pytest.raises(StorageValidationError):
        documents.save("Bad-NS", "one", {"n": 1})
    with pytest.raises(StorageValidationError):
        documents.save("counter", "bad/name", {"n": 1})


def test_documents_reject_non_object_and_unserializable_payloads(documents):
    with pytest.raises(StorageValidationError):
        documents.save("counter", "obj", "not-a-dict")
    with pytest.raises(StorageValidationError):
        documents.save("counter", "obj", {"bad": {1, 2}})


def test_atomic_write_fails_closed_after_persistent_denial(tmp_path, monkeypatch):
    """A denial that outlasts the retry budget must fail the write and leave no journal."""
    from orchestrate.persistence import documents as documents_module

    def denied(src, dst):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(documents_module.os, "replace", denied)
    store = FileDocuments(tmp_path)
    with pytest.raises(PermissionError):
        store.save("runtime_jobs", "doc", {"status": "blocked"})
    assert not store._state.journal.exists()


def test_recovery_rejects_journal_paths_outside_the_storage_root(tmp_path):
    import orchestrate.persistence.documents as module

    root = tmp_path / "store"
    (root / ".store").mkdir(parents=True)
    operations = {"../escape.json": json.dumps({"stolen": True})}
    journal = {
        "operations": operations,
        "sha256": hashlib.sha256(module._encode(operations).encode()).hexdigest(),
    }
    (root / ".store" / "committed.json").write_text(module._encode(journal), encoding="utf-8")

    store = FileDocuments(root)
    with pytest.raises(StorageUnavailableError):
        store.get("counter", "one")
    assert not (tmp_path / "escape.json").exists()


def test_recovery_rejects_a_tampered_journal_and_stays_unavailable(tmp_path):
    root = tmp_path / "store"
    (root / ".store").mkdir(parents=True)
    journal = root / ".store" / "committed.json"
    journal.write_text(json.dumps({"operations": {"a.json": "{}"}, "sha256": "tampered"}), encoding="utf-8")

    store = FileDocuments(root)
    with pytest.raises(StorageUnavailableError, match="needs recovery"):
        store.get("counter", "one")
    journal.unlink()
    with pytest.raises(StorageUnavailableError, match="storage is unavailable"):
        store.get("counter", "one")


def test_transactions_cannot_mix_storage_roots(tmp_path):
    left = FileDocuments(tmp_path / "left")
    right = FileDocuments(tmp_path / "right")
    with pytest.raises(StorageValidationError):
        with left.transaction():
            with right.transaction():
                pass


def test_file_delete_honors_the_expected_revision(documents):
    documents.save("counter", "one", {"n": 1})
    with pytest.raises(StorageConflictError):
        documents.delete("counter", "one", expected_revision=2)
    assert documents.delete("counter", "one") is True
    assert documents.get("counter", "one") is None
    assert documents.revision("counter", "one") == 2
    assert documents.delete("counter", "one") is False


def test_list_sees_uncommitted_saves_from_the_same_transaction(documents):
    with documents.transaction():
        documents.save("runtime_notes", "b", {"n": 2})
        documents.save("runtime_notes", "a", {"n": 1})
        assert documents.get("runtime_notes", "b") == {"n": 2}
        assert documents.list("runtime_notes") == [{"n": 1}, {"n": 2}]
    assert documents.get("runtime_notes", "a") == {"n": 1}


def test_unreadable_stored_document_is_reported_as_corrupt(documents):
    bad = documents.root / "runtime" / "notes" / "bad.json"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(StorageCorruptionError):
        documents.get("notes", "bad")


def test_second_writer_on_the_same_root_is_rejected(tmp_path, monkeypatch):
    import orchestrate.persistence.documents as module

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))  # fresh lock directory
    first = FileDocuments(tmp_path)
    first.get("counter", "warm")  # the first writer owns the process lock
    # Hand the next constructor a fresh writer state, as a second process would get.
    module._FILE_STATES.pop(str(first.root))
    rival = FileDocuments(tmp_path)
    with pytest.raises(StorageUnavailableError):
        rival.get("counter", "warm")
    assert first.get("counter", "warm") is None


# ---------------------------------------------------------------------------
# SQL orchestration behavior on a transactional SQLite dialect harness.
#
# Like test_shared_auth_sql.py, this drives the backend-independent
# orchestration logic (transactions, revisioning, corruption handling) without
# claiming PostgreSQL/MySQL driver or isolation-level verification; real-driver
# behavior stays opt-in through the `documents` fixture above.
# ---------------------------------------------------------------------------


class _SqliteCursor:
    def __init__(self, cur):
        self.cur = cur

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.cur.close()
        return False

    def execute(self, sql, params=()):
        sql = (
            sql.replace("%s", "?")
            .replace(" FOR UPDATE", "")
            .replace(" ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin", "")
        )
        if sql.startswith("SELECT EXTRACT(EPOCH"):
            sql = "SELECT CAST(strftime('%s', 'now') AS REAL)"
        self.cur.execute(sql, params)
        return self

    def fetchone(self):
        return self.cur.fetchone()

    def fetchall(self):
        return self.cur.fetchall()

    def close(self):
        self.cur.close()


class _SqliteConnection:
    """Default sqlite3 isolation gives DML the implicit-transaction DBAPI semantics."""

    def __init__(self, path):
        self.conn = sqlite3.connect(path, timeout=10)

    def autocommit(self, value):
        pass

    def cursor(self):
        return _SqliteCursor(self.conn.cursor())

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()


class _SqliteProvider:
    def __init__(self, path, mode="postgresql"):
        self.path = str(path)
        self.mode = mode

    def connection(self):
        return _SqliteConnection(self.path)


@pytest.fixture
def sql_documents(tmp_path):
    return SqlDocuments(_SqliteProvider(tmp_path / "documents.sqlite"))


def test_sql_documents_save_get_and_revision_roundtrip(sql_documents):
    store = sql_documents
    assert store.save("counter", "one", {"n": 1}, expected_revision=0) == 1
    assert store.get("counter", "one") == {"n": 1}
    assert store.revision("counter", "one") == 1
    assert store.save("counter", "one", {"n": 2}, expected_revision=1) == 2
    assert store.get("counter", "one") == {"n": 2}


def test_sql_save_rejects_non_object_payloads(sql_documents):
    with pytest.raises(StorageValidationError):
        sql_documents.save("counter", "two", ["not-an-object"])


def test_sql_save_rejects_stale_expected_revisions(sql_documents):
    store = sql_documents
    store.save("counter", "one", {"n": 1})
    with pytest.raises(StorageConflictError):
        store.save("counter", "one", {"n": 2}, expected_revision=5)
    assert store.get("counter", "one") == {"n": 1}


def test_sql_transaction_fails_closed_when_the_gate_row_is_missing(sql_documents):
    store = sql_documents
    store.save("counter", "one", {"n": 1})  # initializes the schema and the gate row
    with sqlite3.connect(store.provider.path) as raw:
        raw.execute("DELETE FROM orchestration_uow_gate")
    with pytest.raises(StorageCorruptionError):
        store.get("counter", "one")


def test_sql_documents_delete_honors_the_expected_revision(sql_documents):
    store = sql_documents
    store.save("counter", "one", {"n": 1})
    with pytest.raises(StorageConflictError):
        store.delete("counter", "one", expected_revision=5)
    assert store.delete("counter", "one") is True
    assert store.get("counter", "one") is None
    assert store.revision("counter", "one") == 2
    assert store.delete("counter", "one") is False
    assert store.list("counter") == []


def test_sql_documents_report_unreadable_payloads_as_corrupt(sql_documents):
    store = sql_documents
    store.save("counter", "one", {"n": 1})
    with sqlite3.connect(store.provider.path) as raw:
        raw.execute("UPDATE orchestration_documents SET payload = 'not-json' WHERE document_key = 'one'")
    with pytest.raises(StorageCorruptionError):
        store.get("counter", "one")
    with pytest.raises(StorageCorruptionError):
        store.list("counter")


def test_sql_check_ready_requires_the_migrated_gate(sql_documents):
    store = sql_documents
    store.initialize()
    store.check_ready()
    with sqlite3.connect(store.provider.path) as raw:
        raw.execute("DELETE FROM orchestration_uow_gate")
    with pytest.raises(StorageUnavailableError):
        store.check_ready()


def test_sql_initialize_failure_is_reported_as_unavailable(tmp_path):
    class _ExplodingCursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def execute(self, *args, **kwargs):
            raise RuntimeError("schema refused")

        def close(self):
            pass

    class _BrokenConnection:
        def cursor(self):
            return _ExplodingCursor()

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    def refused():
        raise RuntimeError("connect refused")

    store = SqlDocuments(_SqliteProvider(tmp_path / "refused.sqlite"))
    store.provider.connection = refused
    with pytest.raises(StorageUnavailableError):
        store.initialize()

    store = SqlDocuments(_SqliteProvider(tmp_path / "schema.sqlite"))
    store.provider.connection = _BrokenConnection
    with pytest.raises(StorageUnavailableError):
        store.initialize()


def test_sql_initialize_is_idempotent_under_concurrent_callers(sql_documents, monkeypatch):
    store = sql_documents
    provider = store.provider
    real_connection = provider.connection
    calls = {"count": 0}
    entered = threading.Event()
    proceed = threading.Event()

    def slow_connection():
        calls["count"] += 1
        entered.set()
        assert proceed.wait(timeout=5)
        return real_connection()

    monkeypatch.setattr(provider, "connection", slow_connection)
    failures = []

    def run():
        try:
            store.initialize()
        except Exception as exc:
            failures.append(exc)

    first = threading.Thread(target=run)
    first.start()
    assert entered.wait(timeout=5)
    second = threading.Thread(target=run)
    second.start()
    time.sleep(0.2)  # let the second caller block on the initializer lock
    proceed.set()
    first.join(timeout=5)
    second.join(timeout=5)
    assert failures == []
    assert calls["count"] == 1  # exactly one schema pass ran for both callers
    store.save("counter", "one", {"n": 1})
    assert store.get("counter", "one") == {"n": 1}


def test_sql_transaction_failure_rolls_back_the_unit_of_work(sql_documents):
    store = sql_documents
    with pytest.raises(ValueError):
        with store.transaction():
            store.save("counter", "one", {"n": 1})
            raise ValueError("command failed")
    assert store.get("counter", "one") is None


def test_sql_nested_caught_failure_aborts_the_whole_unit_of_work(sql_documents):
    store = sql_documents
    with pytest.raises(StorageUnavailableError):
        with store.transaction():
            store.save("counter", "one", {"n": 1})
            try:
                with store.transaction():
                    raise ValueError("nested failure")
            except ValueError:
                pass
    assert store.get("counter", "one") is None


def test_sql_transactions_map_driver_failures_to_storage_errors(sql_documents):
    import psycopg2

    store = sql_documents
    with pytest.raises(StorageUnavailableError) as exc:
        with store.transaction():
            raise psycopg2.OperationalError("connection reset by server")
    assert "Document transaction failed" in str(exc.value)


def test_sql_transactions_cannot_mix_backends(sql_documents):
    store = sql_documents
    store.save("counter", "one", {"n": 1})
    rival = SqlDocuments(_SqliteProvider(store.provider.path))
    with pytest.raises(StorageValidationError):
        with store.transaction():
            rival.get("counter", "one")
    assert store.get("counter", "one") == {"n": 1}


def test_sql_transaction_rejects_use_from_another_thread(sql_documents):
    store = sql_documents
    errors = []

    def cross(context):
        try:
            context.run(store.get, "counter", "one")
        except Exception as exc:
            errors.append(exc)

    with pytest.raises(StorageUnavailableError):
        with store.transaction():
            context = contextvars.copy_context()
            worker = threading.Thread(target=cross, args=(context,))
            worker.start()
            worker.join(timeout=10)
    assert isinstance(errors[0], StorageValidationError)


def test_sql_borrowed_connection_has_no_ownership(sql_documents):
    store = sql_documents
    assert bound_sql_connection(store.provider) is None
    store.save("counter", "one", {"n": 1})
    with store.transaction():
        store.save("counter", "one", {"n": 2})
        borrowed = bound_sql_connection(store.provider)
        borrowed.commit()  # a legacy commit must not end the outer transaction
        borrowed.close()  # ...nor close the shared connection
        with borrowed.cursor() as cur:
            cur.execute("SELECT payload FROM orchestration_documents WHERE document_key = %s", ("one",))
            assert json.loads(cur.fetchone()[0]) == {"n": 2}
        assert borrowed.conn.in_transaction  # unknown attributes delegate to the borrowed connection
        rival = SqlDocuments(_SqliteProvider(store.provider.path))
        with pytest.raises(StorageValidationError):
            bound_sql_connection(rival.provider)
    assert store.get("counter", "one") == {"n": 2}


def test_sql_borrowed_rollback_aborts_the_unit_of_work(sql_documents):
    store = sql_documents
    with pytest.raises(StorageUnavailableError):
        with store.transaction():
            store.save("counter", "one", {"n": 1})
            bound_sql_connection(store.provider).rollback()
    assert store.get("counter", "one") is None


def test_sql_documents_now_reads_server_time(sql_documents):
    store = sql_documents
    value = store.now()
    assert isinstance(value, float)
    assert abs(value - time.time()) < 60


def test_atomic_write_retries_when_windows_temporarily_locks_the_target(tmp_path, monkeypatch):
    """Windows refuses os.replace onto a file an external handle (AV/indexer) holds
    open; the atomic write must retry the transient denial instead of failing the
    whole storage transaction (observed as StorageUnavailableError under the
    sandbox-events append loop)."""
    from orchestrate.persistence import documents as documents_module

    real_replace = os.replace
    attempts = {"count": 0}

    def flaky_replace(src, dst):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise PermissionError(5, "Access is denied")
        return real_replace(src, dst)

    monkeypatch.setattr(documents_module.os, "replace", flaky_replace)
    docs = FileDocuments(tmp_path)

    docs.save("runtime_jobs", "doc", {"status": "succeeded"})

    assert attempts["count"] >= 2  # at least one transient denial was retried away
    assert docs.get("runtime_jobs", "doc") == {"status": "succeeded"}

    monkeypatch.setattr(documents_module.os, "replace", real_replace)  # restore before overwriting
    docs.save("runtime_jobs", "doc", {"status": "committed"})
    assert docs.get("runtime_jobs", "doc") == {"status": "committed"}
