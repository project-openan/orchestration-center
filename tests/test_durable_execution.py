# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Dispatch ambiguity, snapshot/replay, cancellation and migration regression tests.

Also covers the durable-run API behavior surface: principal resolution, identity
snapshots, the run scheduler lifecycle, the per-event terminal decision matrix
inside ``_execute`` (dispatch guarding, lease monitoring, reconciliation), the
HTTP endpoints (submit, list, read, cancel, SSE replay), history visibility and
frozen-identity validation.
"""

import asyncio
import hashlib
import json
from types import SimpleNamespace
from unittest import mock

from a2a.types import AgentCard
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from orchestrate.core.model.psop import PSOP
from orchestrate.core.persistence import WorkflowStorageError
from orchestrate.persistence.documents import FileDocuments
from orchestrate.persistence.errors import StorageConflictError, StorageUnavailableError, StorageValidationError
from orchestrate.runtime.durable_runs import CursorExpired, JobRepository, run_snapshot
from orchestrate.server import access_password, credential_revision, durable_api
from orchestrate.server.auth import SessionIdentity
from orchestrate.server.durable_api import RunCoordinator, run_router
from orchestrate.server.external_auth import MachineIdentity


def request_spec(**overrides):
    spec = dict(
        intent="test",
        target_agent="Host",
        lang="zh",
        select_template=True,
        psop=None,
        resolution_request={},
        verified_caller_id="alice",
        agent_cards=[{"name": "Host"}],
        identity=credential_revision.snapshot(credential_revision.KIND_ACCESS_PASSWORD, "configured-hash"),
    )
    spec.update(overrides)
    return spec


class ObservedEngine:
    release = None
    sent = 0

    def __init__(self, *args, **kwargs):
        pass

    async def events(self, intent, *, dispatch_guard, execution_id, **kwargs):
        yield {"type": "psop_update", "data": {"psop": {"id": "selected", "name": "Selected"}}}
        await dispatch_guard({"psop": {"id": "selected"}, "metadata": {"frozen": True}})
        type(self).sent += 1
        yield {"type": "start", "data": {"phase": "dispatching"}}
        await type(self).release.wait()
        yield {"type": "complete", "data": {}}


@pytest.mark.asyncio
async def test_observing_from_another_instance_does_not_create_or_cancel_execution(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    ObservedEngine.release = asyncio.Event()
    ObservedEngine.sent = 0
    docs = FileDocuments(tmp_path)
    a = RunCoordinator(docs, engine_factory=ObservedEngine)
    b = RunCoordinator(FileDocuments(tmp_path), engine_factory=ObservedEngine)
    job = a.repo.submit("execution", request_spec(), "alice")
    claimed = a.repo.claim(job["job_id"], a.owner)
    task = asyncio.create_task(a._execute(claimed))
    try:
        for _ in range(100):
            if ObservedEngine.sent:
                break
            await asyncio.sleep(0.01)
        assert ObservedEngine.sent == 1
        assert b.repo.get(job["job_id"], "bob") is None
        state, rows = b.repo.read_events(job["job_id"], "alice")
        assert state["dispatch_envelope"]["metadata"]["frozen"]
        assert state["current_psop"]["id"] == "selected"
        assert rows[-1]["seq"] == state["last_seq"]
        assert not task.done()
        assert b.repo.claim(job["job_id"], b.owner) is None
        ObservedEngine.release.set()
        await task
        state, rows = b.repo.read_events(job["job_id"], "alice")
        assert state["status"] == "succeeded"
        assert rows[-2]["event"]["type"] == "complete"
        assert rows[-1]["event"]["data"]["status"] == "succeeded"
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancel_on_other_instance_retains_unknown_remote_outcome(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    ObservedEngine.release = asyncio.Event()
    ObservedEngine.sent = 0
    docs = FileDocuments(tmp_path)
    a = RunCoordinator(docs, engine_factory=ObservedEngine, lease_seconds=1)
    b = JobRepository(FileDocuments(tmp_path))
    job = b.submit("execution", request_spec(), "alice")
    task = asyncio.create_task(a._execute(b.claim(job["job_id"], a.owner)))
    for _ in range(100):
        if ObservedEngine.sent:
            break
        await asyncio.sleep(0.01)
    assert ObservedEngine.sent == 1
    b.cancel(job["job_id"], "alice")
    await asyncio.wait_for(task, 5)
    state = b.get(job["job_id"], "alice")
    assert state["status"] == "reconciliation_required"
    assert b.claim(job["job_id"], "new-owner") is None
    assert ObservedEngine.sent == 1


def test_migration_dry_run_and_missing_checkpoint_verify_actual_output(tmp_path):
    from scripts.migrate_operational_storage import migrate

    source, target = tmp_path / "source", FileDocuments(tmp_path / "target")
    inputs = FileDocuments(source)
    inputs.save("solution_packages", "example", {"pdf_filename": "example.pdf", "chapters": {}})
    assert migrate(source, None, target_identity="not-used", dry_run=True)["planned"] == 1
    assert target.list("storage_migrations") == []
    assert migrate(source, target, target_identity="db-one")["imported"] == 1
    assert migrate(source, target, target_identity="db-one")["verified"] == 1
    # A different target must be populated, regardless of previous successes.
    other = FileDocuments(tmp_path / "other")
    assert migrate(source, other, target_identity="db-two")["imported"] == 1
    inputs.save("solution_packages", "example", {"pdf_filename": "changed.pdf"})
    with pytest.raises(StorageConflictError):
        migrate(source, target, target_identity="db-one")


def test_cluster_rejects_file_backend_and_missing_schema_is_not_auto_created(tmp_path):
    from orchestrate.persistence.factory import create
    from orchestrate.persistence.errors import StorageConfigError

    with pytest.raises(StorageConfigError):
        create("file", {"deployment_mode": "cluster"})


def test_history_alias_cannot_bypass_run_owner_or_deletion(tmp_path, monkeypatch):
    from orchestrate.server.auth import SessionIdentity

    docs = FileDocuments(tmp_path)
    repo = JobRepository(docs)
    job = repo.submit("execution", {}, "user:alice")
    monkeypatch.setattr(durable_api, "current_context", lambda: SimpleNamespace(documents=docs))
    req = Request({"type": "http", "headers": []})
    req.state.user_identity = SessionIdentity("alice", "user")
    assert durable_api.history_visible(job["job_id"], req)
    req.state.user_identity = SessionIdentity("bob", "user")
    assert not durable_api.history_visible(job["job_id"], req)
    req.state.user_identity = SessionIdentity("alice", "user")
    repo.remove(job["job_id"], "user:alice")
    assert not durable_api.history_visible(job["job_id"], req)


@pytest.mark.asyncio
async def test_two_sandbox_instances_can_query_and_cancel_inflight_run(tmp_path, monkeypatch):
    from orchestrate.sandbox.service import SandboxService
    from orchestrate.sandbox.store import SandboxStore
    from orchestrate.core.model.psop import PSOP

    entered = asyncio.Event()

    async def blocked(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", blocked)
    a = SandboxService(lambda **kwargs: None, SandboxStore(tmp_path))
    b = SandboxService(lambda **kwargs: None, SandboxStore(tmp_path))
    job = await a.start(PSOP(id="wf", name="Wf", steps=[]), [], principal="alice")
    await entered.wait()
    assert b.status(job, "alice")["status"] == "running"
    assert b.status(job, "bob") is None
    assert await b.cancel_and_delete(job, "alice")
    await asyncio.wait_for(a.wait(job), 5)
    assert a.status(job, "alice") is None
    assert a.store.load_report(job) is None


@pytest.mark.asyncio
async def test_sandbox_queued_before_restart_is_claimed_without_new_id(tmp_path, monkeypatch):
    from orchestrate.sandbox.service import SandboxService
    from orchestrate.sandbox.store import SandboxStore
    from orchestrate.sandbox.models import SandboxRunReport, StubScenario
    from orchestrate.core.model.psop import PSOP
    from orchestrate.validation.sandbox_validator import SandboxCheckStatus

    store = SandboxStore(tmp_path)
    repo = JobRepository(store.documents)
    request = dict(
        psop=PSOP(id="wf", name="Wf", steps=[]).model_dump(mode="json"),
        agent_cards=[],
        scenario="success",
        runtime_intent="test",
        templates=[],
        lang="zh",
    )
    queued = repo.submit("sandbox", request, "alice")

    async def succeed(psop, cards, point, *, verification_id, **kwargs):
        return SandboxRunReport(
            verification_id=verification_id,
            workflow_id=psop.id,
            workflow_name=psop.name,
            scenario=StubScenario.SUCCESS,
            verdict=SandboxCheckStatus.PASS,
        )

    monkeypatch.setattr("orchestrate.sandbox.service.run_sandbox", succeed)
    service = SandboxService(lambda **kwargs: None, store)
    service.start_scheduler()
    try:
        for _ in range(100):
            if repo.get(queued["job_id"])["status"] == "succeeded":
                break
            await asyncio.sleep(0.02)
        assert repo.get(queued["job_id"])["status"] == "succeeded"
        assert service.report(queued["job_id"], "alice")["report"]["verification_id"] == queued["job_id"]
        assert len(repo.list()) == 1
    finally:
        await service.aclose()


def test_history_failure_rolls_back_final_state_and_terminal_event(tmp_path):
    from unittest.mock import Mock

    documents = FileDocuments(tmp_path)
    history = Mock()
    history.save.side_effect = ValueError("history persistence failed")
    coordinator = RunCoordinator(documents, history_repository=history)
    job = coordinator.repo.submit("execution", request_spec(), "alice")
    claimed = coordinator.repo.claim(job["job_id"], coordinator.owner)
    with pytest.raises(ValueError):
        coordinator._finish(job["job_id"], claimed["fence"], "succeeded", {}, None, {"type": "complete"})
    current, events = coordinator.repo.read_events(job["job_id"], "alice")
    assert current["status"] == "preparing"
    assert events == []


@pytest.mark.parametrize("retained", [2000, 5])
def test_sandbox_events_include_all_pages_and_explicit_retention_marker(tmp_path, retained):
    from orchestrate.sandbox.service import SandboxService
    from orchestrate.sandbox.store import SandboxStore

    service = SandboxService(lambda **kwargs: None, SandboxStore(tmp_path))
    repo = JobRepository(service.store.documents, event_limit=retained)
    job = repo.submit("sandbox", {}, "alice")
    claimed = repo.claim(job["job_id"], "worker")
    for index in range(205):
        repo.append(job["job_id"], "worker", claimed["fence"], {"type": "progress", "data": {"index": index}})
    events = service.events(job["job_id"], "alice")
    if retained == 5:
        assert events[0] == {"type": "events_truncated", "data": {"through_seq": 200}}
        events = events[1:]
    assert [event["data"]["index"] for event in events] == list(range(max(0, 205 - retained), 205))
    assert service.events(job["job_id"], "bob") == []


# ---------------------------------------------------------------------------
# Durable-run API behavior surface: shared fakes and constants
# ---------------------------------------------------------------------------

#: 42-char external Bearer token; external_auth_configured requires at least 32.
API_TOKEN = "bearer-" * 6

#: Happy-path engine script: freeze a PSOP, dispatch, then complete.
SUCCESS_SCRIPT = (
    {"type": "psop_update", "data": {"psop": {"id": "ps-1", "name": "PS One"}}},
    ("dispatch", {"psop": {"id": "ps-1"}}),
    {"type": "start", "data": {"phase": "dispatching"}},
    {"type": "complete", "data": {}},
)


def set_engine_script(script):
    ScriptedEngine.script = tuple(script)
    ScriptedEngine.dispatches = 0


class ScriptedEngine:
    """Fake engine: tuples are actions (dispatch/transport/wait), dicts are yielded events."""

    script = ()
    dispatches = 0

    def __init__(self, *args, **kwargs):
        pass

    async def events(self, intent, *, dispatch_guard=None, transport_observer=None, **kwargs):
        for step in type(self).script:
            if isinstance(step, tuple):
                action, payload = step
                if action == "dispatch":
                    await dispatch_guard(payload)
                    type(self).dispatches += 1
                elif action == "transport":
                    await transport_observer(payload)
                elif action == "wait":
                    await payload.wait()
            else:
                yield step


class RecordingHistory:
    """In-memory execution-record repository; save upserts by execution id."""

    def __init__(self):
        self.saved = []

    def get(self, execution_id):
        for record in self.saved:
            if record.execution_id == execution_id:
                return record
        return None

    def save(self, record):
        for index, existing in enumerate(self.saved):
            if existing.execution_id == record.execution_id:
                self.saved[index] = record
                return
        self.saved.append(record)


class FailingHistory:
    """History repository whose persistence always fails."""

    def get(self, execution_id):
        return None

    def save(self, record):
        raise ValueError("history persistence failed")


async def execute_job(coordinator, spec, principal="user:alice"):
    job = coordinator.repo.submit("execution", spec, principal)
    claimed = coordinator.repo.claim(job["job_id"], coordinator.owner)
    await coordinator._execute(claimed)
    return coordinator.repo.get(job["job_id"], principal)


def durable_api_client(monkeypatch, tmp_path, *, conf=None, identity="user", psops=None, prefix=""):
    """Small FastAPI app mounting run_router with a stubbed storage context.

    The patched ``get_run_coordinator`` never starts a scheduler, so queued
    jobs stay queued and every HTTP behavior below is deterministic.
    """
    conf = {"access_password": "configured-hash", **(conf or {})}
    docs = FileDocuments(tmp_path)
    history = RecordingHistory()
    context = SimpleNamespace(documents=docs, psops=SimpleNamespace(get=(psops or {}).get), executions=history)
    monkeypatch.setattr(durable_api, "get_conf", lambda: conf)
    monkeypatch.setattr(durable_api, "current_context", lambda: context)
    monkeypatch.setattr(durable_api, "configured_authorized_instances", lambda: [])
    monkeypatch.setattr(durable_api, "configured_execution_scope", lambda: None)
    coordinator = RunCoordinator(docs, engine_factory=ScriptedEngine, poll_seconds=1000, history_repository=history)
    monkeypatch.setattr(durable_api, "get_run_coordinator", lambda: coordinator)

    async def stub_cards():
        return [AgentCard(name="Host")]

    monkeypatch.setattr(durable_api, "get_raw_agent_cards", stub_cards)

    app = FastAPI()
    app.include_router(run_router, prefix=prefix)

    if identity == "user":
        @app.middleware("http")
        async def attach_user(request, call_next):
            request.state.user_identity = SessionIdentity("alice", "user")
            return await call_next(request)
    elif identity == "machine":
        @app.middleware("http")
        async def attach_machine(request, call_next):
            request.state.machine_identity = MachineIdentity("api-client")
            return await call_next(request)
    else:
        @app.middleware("http")
        async def attach_anonymous(request, call_next):
            return await call_next(request)
    return TestClient(app), coordinator, context


# ---------------------------------------------------------------------------
# principal_for_request
# ---------------------------------------------------------------------------


def test_principal_resolves_users_and_machines_from_the_verified_identity():
    request = Request({"type": "http", "headers": []})
    request.state.user_identity = SessionIdentity("alice", "user", subject_id="sub-1")
    assert durable_api.principal_for_request(request) == "user:sub-1"
    request.state.user_identity = SessionIdentity("alice", "user")
    assert durable_api.principal_for_request(request) == "user:alice"
    request.state.user_identity = None
    request.state.machine_identity = MachineIdentity("api-client", subject_id="sub-9")
    assert durable_api.principal_for_request(request) == "user:sub-9"
    request.state.machine_identity = MachineIdentity("api-client")
    assert durable_api.principal_for_request(request) == "machine:api-client"


def test_principal_without_a_verified_identity_is_refused():
    request = Request({"type": "http", "headers": []})
    with pytest.raises(HTTPException) as refused:
        durable_api.principal_for_request(request)
    assert refused.value.status_code == 401


# ---------------------------------------------------------------------------
# _identity_snapshot
# ---------------------------------------------------------------------------


def test_identity_snapshot_rejects_custom_providers_without_a_durable_contract(monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"external.auth.mode": "custom"})
    request = Request({"type": "http", "headers": []})
    request.state.machine_identity = MachineIdentity("api-client")
    with pytest.raises(HTTPException) as rejected:
        durable_api._identity_snapshot(request)
    assert rejected.value.status_code == 503


def test_identity_snapshot_pins_the_provider_mode_and_bearer_revision(monkeypatch):
    request = Request({"type": "http", "headers": []})
    request.state.machine_identity = MachineIdentity("api-client")
    monkeypatch.setattr(durable_api, "get_conf", lambda: {
        "external.auth.mode": "bearer", "external.auth.token_env": "GAP_TEST_TOKEN"})
    monkeypatch.setenv("GAP_TEST_TOKEN", API_TOKEN)
    snapshot = durable_api._identity_snapshot(request)
    assert snapshot["principal"] == "machine:api-client"
    assert snapshot["provider_mode"] == "bearer"
    assert snapshot["credential_revision"] == credential_revision.revision(
        credential_revision.KIND_API_TOKEN, API_TOKEN)
    assert snapshot["credential_revision_version"] == 2
    # Non-bearer providers freeze the mode only; there is no token revision to pin.
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"external.auth.mode": "mtls"})
    snapshot = durable_api._identity_snapshot(request)
    assert snapshot["provider_mode"] == "mtls"
    assert "credential_revision" not in snapshot


def test_identity_snapshot_ties_a_password_bound_user_to_the_configured_secret(monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    request = Request({"type": "http", "headers": []})
    request.state.user_identity = SessionIdentity("alice", "user")
    snapshot = durable_api._identity_snapshot(request)
    assert snapshot["principal"] == "user:alice"
    assert snapshot["credential_revision"] == credential_revision.revision(
        credential_revision.KIND_ACCESS_PASSWORD, "configured-hash")
    assert snapshot["credential_revision_version"] == 2
    request.state.user_identity = SessionIdentity("alice", "user", subject_id="sub-1")
    snapshot = durable_api._identity_snapshot(request)
    assert "credential_revision" not in snapshot
    assert snapshot["subject_id"] == "sub-1"


# ---------------------------------------------------------------------------
# RunCoordinator lifecycle: start/_schedule, submit, cancel, observe, aclose
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scheduler_claims_queued_runs_and_reaps_lost_owners(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script(SUCCESS_SCRIPT)
    docs = FileDocuments(tmp_path)
    coordinator = RunCoordinator(docs, engine_factory=ScriptedEngine, poll_seconds=0.05)
    fresh = coordinator.repo.submit("execution", request_spec(), "user:alice")
    stale = coordinator.repo.submit("execution", request_spec(), "user:alice")
    coordinator.repo.claim(stale["job_id"], "lost-owner")
    aged = docs.get("run_jobs", stale["job_id"])
    aged["lease_until"] = docs.now() - 5
    docs.save("run_jobs", stale["job_id"], aged)
    coordinator.start()
    try:
        fresh_state = stale_state = None
        for _ in range(200):
            fresh_state = coordinator.repo.get(fresh["job_id"])
            stale_state = coordinator.repo.get(stale["job_id"])
            if (
                fresh_state["status"] == "succeeded"
                and stale_state["status"] == "reconciliation_required"
                and not coordinator.tasks  # the done callback popped the finished execution
            ):
                break
            await asyncio.sleep(0.05)
        assert fresh_state["status"] == "succeeded"
        assert stale_state["status"] == "reconciliation_required"
        assert coordinator.tasks == {}  # finished executions leave no tracked task behind
        scheduler_before = coordinator.scheduler
        coordinator.start()
        assert coordinator.scheduler is scheduler_before  # start is idempotent while the loop is alive
    finally:
        await coordinator.aclose()


@pytest.mark.asyncio
async def test_scheduler_survives_storage_failures_and_keeps_claiming(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script(SUCCESS_SCRIPT)
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine, poll_seconds=0.05)
    real_list = coordinator.repo.list
    polls = {"count": 0}

    def flaky_list(principal=None, kind=None):
        polls["count"] += 1
        if polls["count"] <= 2:
            raise RuntimeError("storage blip")
        return real_list(principal, kind)

    monkeypatch.setattr(coordinator.repo, "list", flaky_list)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    coordinator.start()
    try:
        for _ in range(200):
            if coordinator.repo.get(job["job_id"])["status"] == "succeeded":
                break
            await asyncio.sleep(0.05)
        assert coordinator.repo.get(job["job_id"])["status"] == "succeeded"
        assert polls["count"] >= 3  # the loop kept polling past the storage blips
    finally:
        await coordinator.aclose()


@pytest.mark.asyncio
async def test_scheduler_never_exceeds_the_active_run_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script(SUCCESS_SCRIPT)
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine, poll_seconds=0.05, max_active=1)
    held = coordinator.repo.submit("execution", request_spec(), "user:alice")
    coordinator.repo.claim(held["job_id"], "another-owner")  # occupies the single active slot
    waiting = coordinator.repo.submit("execution", request_spec(), "user:alice")
    coordinator.start()
    try:
        await asyncio.sleep(0.5)  # several scheduler polls
        state = coordinator.repo.get(waiting["job_id"])
        assert state["status"] == "queued"  # the budget keeps it queued instead of claiming it
        assert waiting["job_id"] not in coordinator.tasks
    finally:
        await coordinator.aclose()


@pytest.mark.asyncio
async def test_aclose_on_a_never_started_coordinator_is_a_noop(tmp_path):
    coordinator = RunCoordinator(FileDocuments(tmp_path))
    await coordinator.aclose()
    assert coordinator.closing is True
    assert coordinator.scheduler is None
    assert coordinator.tasks == {}


@pytest.mark.asyncio
async def test_submit_records_pending_history_and_cancel_marks_it_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    history = RecordingHistory()
    coordinator = RunCoordinator(FileDocuments(tmp_path), history_repository=history)
    job = coordinator.submit(request_spec(), "user:alice", idempotency_key="same-intent")
    record = history.get(job["job_id"])
    assert record.status == "running" and record.completed_at is None
    assert record.psop_id == "dispatch-" + job["job_id"]  # no PSOP yet: derived placeholder id
    assert record.psop_name == "test"
    repeat = coordinator.submit(request_spec(), "user:alice", idempotency_key="same-intent")
    assert repeat["job_id"] == job["job_id"]  # an idempotent retry returns the original run
    assert len(history.saved) == 1  # the replay does not duplicate the history row
    cancelled = coordinator.cancel(job["job_id"], "user:alice")
    assert cancelled["status"] == "cancelled"
    record = history.get(job["job_id"])
    assert record.status == "stopped" and record.completed_at is not None
    assert coordinator.cancel("does-not-exist", "user:alice") is None


@pytest.mark.asyncio
async def test_observe_flags_a_lost_owner_for_reconciliation(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    docs = FileDocuments(tmp_path)
    history = RecordingHistory()
    coordinator = RunCoordinator(docs, lease_seconds=1, history_repository=history)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    coordinator.repo.claim(job["job_id"], "lost-owner")
    aged = docs.get("run_jobs", job["job_id"])
    aged["lease_until"] = docs.now() - 5
    docs.save("run_jobs", job["job_id"], aged)
    state = coordinator.observe(job["job_id"])
    assert state["status"] == "reconciliation_required"
    assert state["error"] == "Execution owner lost; remote outcome requires reconciliation"
    record = history.get(job["job_id"])
    assert record is not None and record.status == "stopped"
    assert coordinator.observe("does-not-exist") is None


@pytest.mark.asyncio
async def test_aclose_cancels_the_scheduler_and_inflight_executions(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    gate = asyncio.Event()
    set_engine_script((("wait", gate),))
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine, poll_seconds=0.05)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    coordinator.start()
    try:
        for _ in range(200):
            if job["job_id"] in coordinator.tasks:
                break
            await asyncio.sleep(0.02)
        running = coordinator.tasks[job["job_id"]]
        assert not running.done()
    finally:
        await coordinator.aclose()
    assert coordinator.closing is True
    assert coordinator.scheduler.done()
    assert running.done()
    # A not-yet-dispatched run shut down by aclose is recorded as cancelled, not lost.
    assert coordinator.repo.get(job["job_id"])["status"] == "cancelled"


@pytest.mark.asyncio
async def test_run_coordinator_is_cached_per_storage_with_the_configured_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {
        "access_password": "configured-hash", "execution_lease_seconds": "5",
        "execution_max_active": "2", "execution_deadline_seconds": "600"})
    history = RecordingHistory()
    docs = FileDocuments(tmp_path)
    monkeypatch.setattr(durable_api, "current_context", lambda: SimpleNamespace(documents=docs, executions=history))
    coordinator = durable_api.get_run_coordinator()
    assert coordinator.repo.lease_seconds == 5.0
    assert coordinator.repo.max_active == 2
    assert coordinator.deadline_seconds == 600.0
    assert coordinator.history_repository is history
    assert durable_api.get_run_coordinator() is coordinator  # one coordinator per storage instance
    await durable_api.close_durable_runs()
    assert coordinator.scheduler.done()
    assert durable_api._coordinators == {}


# ---------------------------------------------------------------------------
# _execute terminal decision matrix
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_revoked_frozen_identity_fails_the_run_before_any_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    checks = {"count": 0}

    def revoked(subject_id, role):
        checks["count"] += 1
        return False

    monkeypatch.setattr("orchestrate.server.auth.validate_job_identity", revoked)
    set_engine_script(())
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine)
    spec = request_spec(identity={"subject_id": "sub-1", "role": "user"})
    state = await execute_job(coordinator, spec)
    assert state["status"] == "failed"
    assert state["error"] == "Submitting identity is no longer permitted to execute"
    assert state["dispatch_attempt_id"] is None
    assert checks["count"] == 1  # refused once at admission; the engine was never constructed


# ---------------------------------------------------------------------------
# error_code on terminal job states (#230)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_expired_legacy_job_records_its_error_code_everywhere(tmp_path, monkeypatch):
    """The code reaches the job, the run_status event, the public snapshot and the history record."""
    docs = FileDocuments(tmp_path)
    history = RecordingHistory()
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    monkeypatch.setattr(durable_api, "current_context", lambda: SimpleNamespace(documents=docs))
    epoch = docs.now() - credential_revision.LEGACY_MAX_AGE_SECONDS - 60  # the 30-day window has passed
    docs.save(credential_revision.EPOCH_NAMESPACE, credential_revision.EPOCH_KEY, {"epoch": epoch})
    set_engine_script(())
    coordinator = RunCoordinator(docs, engine_factory=ScriptedEngine, history_repository=history)
    legacy = {"credential_revision": hashlib.sha256(b"configured-hash").hexdigest()}
    job = coordinator.repo.submit("execution", request_spec(identity=legacy), "user:alice")
    submitted = docs.get("run_jobs", job["job_id"])
    submitted["created_at"] = epoch - 60  # submitted before the upgrade
    docs.save("run_jobs", job["job_id"], submitted)
    await coordinator._execute(coordinator.repo.claim(job["job_id"], coordinator.owner))

    code = credential_revision.LEGACY_EXPIRED_CODE
    state, events = coordinator.repo.read_events(job["job_id"], "user:alice")
    assert state["status"] == "failed"
    assert state["error"].startswith(code + ":")  # the message is unchanged
    assert state["error_code"] == code
    status_event = [row["event"] for row in events if row["event"]["type"] == "run_status"][-1]
    assert status_event["data"]["error_code"] == code
    assert run_snapshot(state)["error_code"] == code
    record = history.get(job["job_id"])
    assert record.error_code == code and record.error == state["error"]


@pytest.mark.asyncio
async def test_a_failure_without_a_code_has_a_null_error_code(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    history = RecordingHistory()
    set_engine_script(())
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine, history_repository=history)
    state = await execute_job(coordinator, request_spec(agent_cards=[]))
    assert state["status"] == "failed"
    assert state["error"] == "No agent cards available"
    assert state["error_code"] is None
    assert run_snapshot(state)["error_code"] is None
    assert history.get(state["job_id"]).error_code is None


def test_jobs_and_records_from_before_error_code_read_as_null(tmp_path):
    from orchestrate.core.model.execution_record import ExecutionRecord

    docs = FileDocuments(tmp_path)
    repo = JobRepository(docs)
    job = repo.submit("execution", request_spec(), "user:alice")
    stored = docs.get("run_jobs", job["job_id"])
    stored.pop("error_code", None)  # a job saved by an earlier release
    assert "error_code" not in stored
    assert run_snapshot(stored)["error_code"] is None
    old_record = ExecutionRecord(psop_id="p1", status="failed", error="boom").model_dump(mode="json")
    old_record.pop("error_code")
    assert ExecutionRecord.model_validate(old_record).error_code is None


def test_finish_stores_only_well_formed_error_codes(tmp_path):
    """The storage boundary re-checks the code, whatever the caller passes (#231 review)."""
    repo = JobRepository(FileDocuments(tmp_path))
    job = repo.submit("execution", request_spec(), "user:alice")
    claimed = repo.claim(job["job_id"], "owner-1")
    finished = repo.finish(job["job_id"], "owner-1", claimed["fence"], "failed", error="boom", error_code="not a code")
    assert finished["error_code"] is None
    _, rows = repo.read_events(job["job_id"], "user:alice")
    assert rows[-1]["event"]["data"]["error_code"] is None


def test_owner_lost_run_status_event_has_the_same_fields_as_finish(tmp_path):
    """Both run_status producers emit error and error_code, so clients can index them (#231 review)."""
    docs = FileDocuments(tmp_path)
    repo = JobRepository(docs, lease_seconds=1)
    job = repo.submit("execution", request_spec(), "user:alice")
    repo.claim(job["job_id"], "lost-owner")
    aged = docs.get("run_jobs", job["job_id"])
    aged["lease_until"] = docs.now() - 5
    docs.save("run_jobs", job["job_id"], aged)
    state = repo.observe_stale(job["job_id"])
    _, rows = repo.read_events(job["job_id"], "user:alice")
    event = [row["event"] for row in rows if row["event"]["type"] == "run_status"][-1]
    assert set(event["data"]) == {"execution_id", "status", "error", "error_code"}
    assert event["data"]["error"] == state["error"] == "Execution owner lost; remote outcome requires reconciliation"
    assert event["data"]["error_code"] is None and state["error_code"] is None


@pytest.mark.asyncio
async def test_the_dispatch_guard_rechecks_the_frozen_identity_before_sending(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    checks = {"count": 0}

    def revoked_after_start(subject_id, role):
        checks["count"] += 1
        return checks["count"] < 2

    monkeypatch.setattr("orchestrate.server.auth.validate_job_identity", revoked_after_start)
    set_engine_script((("dispatch", {"psop": {"id": "ps-1"}}),))
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine)
    spec = request_spec(identity={"subject_id": "sub-1", "role": "user"})
    state = await execute_job(coordinator, spec)
    assert state["status"] == "failed"
    assert state["error"] == "Submitting identity is no longer permitted to dispatch"
    assert state["dispatch_attempt_id"] is None  # refused before any persisted send intent
    assert ScriptedEngine.dispatches == 0
    assert checks["count"] == 2  # accepted at admission, refused again at the dispatch guard


@pytest.mark.asyncio
async def test_a_run_without_agent_cards_fails_immediately(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script(())
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine)
    state = await execute_job(coordinator, request_spec(agent_cards=[]))
    assert state["status"] == "failed"
    assert state["error"] == "No agent cards available"


@pytest.mark.asyncio
async def test_a_dispatching_start_event_without_the_guard_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script((
        {"type": "psop_update", "data": {"psop": {"id": "ps-1", "name": "PS One"}}},
        {"type": "start", "data": {"phase": "dispatching"}},  # no dispatch_guard call happened
    ))
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine)
    state = await execute_job(coordinator, request_spec())
    assert state["status"] == "failed"
    assert state["error"] == "Execution engine bypassed the durable dispatch guard"
    assert state["dispatch_attempt_id"] is None


@pytest.mark.asyncio
async def test_resolution_and_psop_events_freeze_the_result_snapshot_and_history(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script((
        {"type": "psop_update", "data": {"psop": {"id": "ps-1", "name": "PS One"}}},
        ("dispatch", {"psop": {"id": "ps-1"}}),
        {"type": "start", "data": {"phase": "dispatching"}},
        {"type": "resolution", "data": {"catalog_version": "c1", "policy_version": "p1",
                                        "card_fingerprints": ["f1"], "resolution_snapshot": {"scope": "t/s/b"}}},
        {"type": "complete", "data": {}},
    ))
    history = RecordingHistory()
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine, history_repository=history)
    spec = request_spec(psop={"id": "wf-1", "name": "WF One", "steps": []})
    state = await execute_job(coordinator, spec)
    assert state["status"] == "succeeded"
    assert state["result"]["final_psop"]["id"] == "ps-1"  # psop_update overrides the submitted template
    assert state["result"]["resolution"]["catalog_version"] == "c1"
    assert [event["type"] for event in state["result"]["events"]] == [
        "psop_update", "start", "resolution", "complete"]
    record = history.get(state["job_id"])
    assert record.status == "success"
    assert record.psop_id == "ps-1" and record.psop_name == "PS One"
    assert record.catalog_version == "c1"
    assert record.resolution_snapshot == {"scope": "t/s/b"}
    assert record.completed_at is not None


@pytest.mark.asyncio
async def test_an_unknown_remote_outcome_is_retained_for_reconciliation(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script((
        {"type": "psop_update", "data": {"psop": {"id": "ps-1", "name": "PS One"}}},
        ("dispatch", {"psop": {"id": "ps-1"}}),
        {"type": "start", "data": {"phase": "dispatching"}},
        {"type": "error", "data": {"error": "connection lost", "dispatch_outcome": "unknown"}},
    ))
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine)
    state = await execute_job(coordinator, request_spec())
    assert state["status"] == "reconciliation_required"
    assert state["error"] == "connection lost"
    assert coordinator.repo.claim(state["job_id"], "new-owner") is None  # reconciliation holds no slot


@pytest.mark.asyncio
async def test_a_dispatched_error_with_a_known_outcome_fails_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script((
        {"type": "psop_update", "data": {"psop": {"id": "ps-1", "name": "PS One"}}},
        ("dispatch", {"psop": {"id": "ps-1"}}),
        {"type": "start", "data": {"phase": "dispatching"}},
        {"type": "error", "data": {"error": "engine crash"}},
    ))
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine)
    state = await execute_job(coordinator, request_spec())
    assert state["status"] == "failed"
    assert state["error"] == "engine crash"


@pytest.mark.asyncio
async def test_an_error_before_dispatch_fails_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script(({"type": "error", "data": {"error": "boot failure"}},))
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine)
    state = await execute_job(coordinator, request_spec())
    assert state["status"] == "failed"
    assert state["error"] == "boot failure"
    assert state["dispatch_attempt_id"] is None


@pytest.mark.asyncio
async def test_a_stream_ending_after_dispatch_requires_reconciliation(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script((
        {"type": "psop_update", "data": {"psop": {"id": "ps-1", "name": "PS One"}}},
        ("dispatch", {"psop": {"id": "ps-1"}}),
        {"type": "start", "data": {"phase": "dispatching"}},
        {"type": "progress", "data": {"note": "tail"}},  # generator ends without a terminal event
    ))
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine)
    state = await execute_job(coordinator, request_spec())
    assert state["status"] == "reconciliation_required"
    assert state["error"] == "Host stream ended without a confirmed terminal outcome"


@pytest.mark.asyncio
async def test_a_stream_ending_before_dispatch_fails_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script(({"type": "psop_update", "data": {"psop": {"id": "ps-1", "name": "PS One"}}},))
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine)
    state = await execute_job(coordinator, request_spec())
    assert state["status"] == "failed"
    assert state["error"] == "Host stream ended without a confirmed terminal outcome"


@pytest.mark.asyncio
async def test_transport_observation_records_the_host_task_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script((
        {"type": "psop_update", "data": {"psop": {"id": "ps-1", "name": "PS One"}}},
        ("dispatch", {"psop": {"id": "ps-1"}}),
        ("transport", {"task_id": "task-1", "context_id": "ctx-1", "task_state": "WORKING"}),
        {"type": "complete", "data": {}},
    ))
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine)
    state = await execute_job(coordinator, request_spec())
    assert state["status"] == "succeeded"
    assert state["host_task_id"] == "task-1"
    assert state["host_context_id"] == "ctx-1"
    assert durable_api.run_snapshot(state)["host_task_id"] == "task-1"


@pytest.mark.asyncio
async def test_an_engine_cancelled_event_marks_the_run_cancelled(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script((
        {"type": "psop_update", "data": {"psop": {"id": "ps-1", "name": "PS One"}}},
        ("dispatch", {"psop": {"id": "ps-1"}}),
        {"type": "cancelled", "data": {"reason": "operator"}},
    ))
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine)
    state = await execute_job(coordinator, request_spec())
    assert state["status"] == "cancelled"
    assert state["error"] is None
    _, rows = coordinator.repo.read_events(state["job_id"], "user:alice")
    assert rows[-2]["event"]["type"] == "cancelled"  # the engine's terminal event is retained
    assert rows[-1]["event"]["data"]["status"] == "cancelled"  # followed by the run_status record


@pytest.mark.asyncio
async def test_a_lost_lease_during_dispatch_never_resends_the_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    gate = asyncio.Event()
    set_engine_script((
        {"type": "psop_update", "data": {"psop": {"id": "ps-1", "name": "PS One"}}},
        ("dispatch", {"psop": {"id": "ps-1"}}),
        ("wait", gate),
        {"type": "complete", "data": {}},
    ))
    docs = FileDocuments(tmp_path)
    coordinator = RunCoordinator(docs, engine_factory=ScriptedEngine, lease_seconds=1)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    claimed = coordinator.repo.claim(job["job_id"], coordinator.owner)
    task = asyncio.create_task(coordinator._execute(claimed))
    try:
        for _ in range(200):
            if ScriptedEngine.dispatches:
                break
            await asyncio.sleep(0.02)
        assert ScriptedEngine.dispatches == 1
        corrupted = docs.get("run_jobs", job["job_id"])
        corrupted["fence"] = claimed["fence"] + 1  # simulate a new owner taking over the run
        docs.save("run_jobs", job["job_id"], corrupted)
        await asyncio.wait_for(task, 10)
    finally:
        gate.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert ScriptedEngine.dispatches == 1  # the interrupted owner never resends
    aged = docs.get("run_jobs", job["job_id"])
    aged["lease_until"] = 0
    docs.save("run_jobs", job["job_id"], aged)
    state = coordinator.observe(job["job_id"])
    assert state["status"] == "reconciliation_required"  # a later instance reconciles the unknown outcome


@pytest.mark.asyncio
async def test_cancellation_before_dispatch_lets_the_owner_stand_down(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    gate = asyncio.Event()
    set_engine_script((("wait", gate), {"type": "complete", "data": {}}))
    docs = FileDocuments(tmp_path)
    coordinator = RunCoordinator(docs, engine_factory=ScriptedEngine, lease_seconds=1)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    claimed = coordinator.repo.claim(job["job_id"], coordinator.owner)
    task = asyncio.create_task(coordinator._execute(claimed))
    try:
        held = docs.get("run_jobs", job["job_id"])
        held["cancel_requested"] = True
        docs.save("run_jobs", job["job_id"], held)
        await asyncio.wait_for(task, 10)
    finally:
        gate.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    state = coordinator.repo.get(job["job_id"], "user:alice")
    assert state["status"] == "cancelled"
    assert state["error"] == "Execution cancelled before dispatch"
    assert ScriptedEngine.dispatches == 0


@pytest.mark.asyncio
async def test_a_cancelled_run_refuses_its_dispatch_attempt_without_terminal_state(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    ready = asyncio.Event()
    set_engine_script((("wait", ready), ("dispatch", {"psop": {"id": "ps-1"}})))
    docs = FileDocuments(tmp_path)
    coordinator = RunCoordinator(docs, engine_factory=ScriptedEngine)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    claimed = coordinator.repo.claim(job["job_id"], coordinator.owner)
    task = asyncio.create_task(coordinator._execute(claimed))
    try:
        await asyncio.sleep(0.05)  # the engine is parked before its dispatch call
        held = docs.get("run_jobs", job["job_id"])
        held["cancel_requested"] = True
        docs.save("run_jobs", job["job_id"], held)
        ready.set()
        await asyncio.wait_for(task, 10)
    finally:
        ready.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    state = coordinator.repo.get(job["job_id"], "user:alice")
    # mark_dispatch refuses the cancelled run: no dispatch attempt, no terminal write.
    assert state["status"] == "preparing"
    assert state["dispatch_attempt_id"] is None
    assert state["result"] is None


@pytest.mark.asyncio
async def test_the_lease_monitor_tolerates_transient_storage_failures_before_giving_up(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    gate = asyncio.Event()
    set_engine_script((("wait", gate), {"type": "complete", "data": {}}))
    coordinator = RunCoordinator(FileDocuments(tmp_path), engine_factory=ScriptedEngine, lease_seconds=30)
    real_get = coordinator.repo.get
    reads = {"count": 0}

    def flaky_get(job_id, principal=None):
        reads["count"] += 1
        if reads["count"] > 1:
            raise RuntimeError("storage blip")
        return real_get(job_id, principal)

    monkeypatch.setattr(coordinator.repo, "get", flaky_get)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    claimed = coordinator.repo.claim(job["job_id"], coordinator.owner)
    task = asyncio.create_task(coordinator._execute(claimed))
    try:
        await asyncio.wait_for(task, 15)
    finally:
        gate.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert reads["count"] == 4  # one healthy renewal, then three failures: the third gives up
    state = real_get(job["job_id"], "user:alice")
    assert state["status"] == "cancelled"
    assert state["error"] == "Execution cancelled before dispatch"
    assert ScriptedEngine.dispatches == 0


@pytest.mark.asyncio
async def test_a_history_failure_retains_the_run_for_lease_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    set_engine_script(SUCCESS_SCRIPT)
    coordinator = RunCoordinator(
        FileDocuments(tmp_path), engine_factory=ScriptedEngine, history_repository=FailingHistory())
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    claimed = coordinator.repo.claim(job["job_id"], coordinator.owner)
    await coordinator._execute(claimed)
    # The rolled-back terminal write leaves the run at its last committed state,
    # so lease recovery (observe_stale) can still reconcile the unknown outcome.
    state = coordinator.repo.get(job["job_id"], "user:alice")
    assert state["status"] == "dispatching"
    assert state["result"] is None


# ---------------------------------------------------------------------------
# HTTP endpoints
# ---------------------------------------------------------------------------


def test_submit_run_returns_a_durable_snapshot(tmp_path, monkeypatch):
    psop = PSOP(id="wf-1", name="WF One", steps=[])
    client, coordinator, _ = durable_api_client(monkeypatch, tmp_path, psops={"wf-1": psop})
    response = client.post("/runs", json={"intent": "Check alarms", "workflow_id": "wf-1"})
    assert response.status_code == 202
    body = response.json()
    assert body["code"] == 202 and body["status"] == "success"
    assert body["message"] == "Execution accepted; disconnecting does not cancel it"
    snapshot = body["data"]
    assert snapshot["status"] == "queued"
    assert snapshot["execution_id"] == snapshot["job_id"]
    assert "request" not in snapshot  # the public projection never exposes the frozen spec
    stored = coordinator.repo.get(snapshot["job_id"], "user:alice")
    assert stored["principal"] == "user:alice"
    assert stored["request"]["psop"]["id"] == "wf-1"


def test_submit_run_rejects_an_unknown_workflow(tmp_path, monkeypatch):
    client, _, _ = durable_api_client(monkeypatch, tmp_path)
    response = client.post("/runs", json={"intent": "Check alarms", "workflow_id": "missing"})
    assert response.status_code == 404
    assert response.json()["detail"] == "Workflow not found"


def test_submit_run_maps_storage_failures_to_stable_codes(tmp_path, monkeypatch):
    client, _, _ = durable_api_client(monkeypatch, tmp_path)

    def unavailable():
        raise StorageUnavailableError("Execution queue is full")

    monkeypatch.setattr(durable_api, "get_run_coordinator", unavailable)
    response = client.post("/runs", json={"intent": "Check alarms"})
    assert response.status_code == 503
    assert response.json()["detail"] == "Storage backend unavailable"


def test_submit_run_refuses_instances_outside_server_authorization(tmp_path, monkeypatch):
    client, _, _ = durable_api_client(monkeypatch, tmp_path)
    response = client.post("/runs", json={"intent": "Check alarms", "authorized_instance_ids": ["inst-9"]})
    assert response.status_code == 403
    assert response.json()["detail"] == "Requested instances exceed server authorization"


def test_submit_run_requires_a_verified_identity(tmp_path, monkeypatch):
    client, _, _ = durable_api_client(monkeypatch, tmp_path, identity="none")
    response = client.post("/runs", json={"intent": "Check alarms"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Verified identity required"


def test_run_listing_is_scoped_to_the_calling_principal(tmp_path, monkeypatch):
    client, coordinator, _ = durable_api_client(monkeypatch, tmp_path)
    mine = coordinator.repo.submit("execution", request_spec(), "user:alice")
    coordinator.repo.submit("execution", request_spec(), "user:bob")
    response = client.get("/runs")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "success"
    assert [job["job_id"] for job in body["data"]] == [mine["job_id"]]

    def unavailable(principal=None, kind=None):
        raise StorageUnavailableError("storage down")

    monkeypatch.setattr(coordinator.repo, "list", unavailable)
    broken = client.get("/runs")
    assert broken.status_code == 503
    assert broken.json()["detail"] == "Storage backend unavailable"


def test_run_snapshot_read_reenters_observe_and_reports_unknown_jobs(tmp_path, monkeypatch):
    client, coordinator, _ = durable_api_client(monkeypatch, tmp_path)
    missing = client.get("/runs/does-not-exist")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Execution not found"
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    found = client.get(f"/runs/{job['job_id']}")
    assert found.status_code == 200
    data = found.json()["data"]
    assert data["status"] == "queued"
    assert data["execution_id"] == job["job_id"]

    def unavailable(job_id, principal=None):
        raise StorageUnavailableError("storage down")

    monkeypatch.setattr(coordinator.repo, "get", unavailable)
    broken = client.get(f"/runs/{job['job_id']}")
    assert broken.status_code == 503
    assert broken.json()["detail"] == "Storage backend unavailable"


def test_cancel_endpoint_marks_a_queued_run_cancelled(tmp_path, monkeypatch):
    client, coordinator, _ = durable_api_client(monkeypatch, tmp_path)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    response = client.post(f"/runs/{job['job_id']}/cancel")
    assert response.status_code == 202
    body = response.json()
    assert body["data"]["status"] == "cancelled"
    assert body["data"]["cancel_requested"] is True
    assert body["message"] == "Cancellation requested; remote stop may require reconciliation"
    missing = client.post("/runs/does-not-exist/cancel")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Execution not found"

    def unavailable(job_id, principal):
        raise StorageValidationError("bad operation")

    monkeypatch.setattr(coordinator, "cancel", unavailable)
    broken = client.post(f"/runs/{job['job_id']}/cancel")
    assert broken.status_code == 422
    assert broken.json()["detail"] == "Invalid storage operation"


def test_events_stream_opens_with_acceptance_and_replays_to_the_terminal_frame(tmp_path, monkeypatch):
    client, coordinator, _ = durable_api_client(monkeypatch, tmp_path)
    monkeypatch.setattr("orchestrate.server.auth.require_session_identity", lambda request, **kwargs: None)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    claimed = coordinator.repo.claim(job["job_id"], "worker")
    coordinator.repo.append(job["job_id"], "worker", claimed["fence"], {"type": "progress", "data": {"step": 1}})
    coordinator.repo.finish(job["job_id"], "worker", claimed["fence"], "succeeded")
    response = client.get(f"/runs/{job['job_id']}/events")
    assert response.status_code == 200
    assert response.headers["x-execution-id"] == job["job_id"]
    assert response.headers["x-execution-lifecycle"] == "durable"
    assert response.headers["content-type"].startswith("text/event-stream")
    body = response.text
    assert '"type": "execution_accepted"' in body  # first frame always confirms the acceptance
    assert f"id: {job['job_id']}:1" in body and '"type": "progress"' in body
    assert f"id: {job['job_id']}:2" in body and '"status": "succeeded"' in body


def test_events_stream_rejects_cursors_from_other_executions(tmp_path, monkeypatch):
    client, coordinator, _ = durable_api_client(monkeypatch, tmp_path)
    monkeypatch.setattr("orchestrate.server.auth.require_session_identity", lambda request, **kwargs: None)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    claimed = coordinator.repo.claim(job["job_id"], "worker")
    coordinator.repo.append(job["job_id"], "worker", claimed["fence"], {"type": "progress", "data": {"step": 1}})
    coordinator.repo.finish(job["job_id"], "worker", claimed["fence"], "succeeded")
    for cursor in ["other-run:1", "not-a-cursor", f"{job['job_id']}:abc"]:
        response = client.get(f"/runs/{job['job_id']}/events", headers={"Last-Event-ID": cursor})
        assert response.status_code == 400
        assert response.json()["detail"] == "Event cursor belongs to a different execution"
    resumed = client.get(f"/runs/{job['job_id']}/events", headers={"Last-Event-ID": f"{job['job_id']}:1"})
    assert resumed.status_code == 200
    assert f"id: {job['job_id']}:1" not in resumed.text  # the acknowledged frame is not replayed
    assert f"id: {job['job_id']}:2" in resumed.text


def test_events_stream_reports_subscription_errors_instead_of_silent_gaps(tmp_path, monkeypatch):
    client, coordinator, _ = durable_api_client(monkeypatch, tmp_path)
    monkeypatch.setattr("orchestrate.server.auth.require_session_identity", lambda request, **kwargs: None)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    real_read = coordinator.repo.read_events
    reads = {"count": 0}

    def flaky_read(job_id, principal, after=0):
        reads["count"] += 1
        if reads["count"] > 1:
            raise CursorExpired("Event cursor is outside the retained history; reload the snapshot")
        return real_read(job_id, principal, after)

    monkeypatch.setattr(coordinator.repo, "read_events", flaky_read)
    response = client.get(f"/runs/{job['job_id']}/events")
    assert response.status_code == 200  # headers were already sent; the failure is a protocol event
    assert "execution_accepted" in response.text
    assert "event: stream_error" in response.text
    assert "Subscription unavailable" in response.text


def test_events_stream_follows_the_run_until_a_terminal_state(tmp_path, monkeypatch):
    client, coordinator, _ = durable_api_client(monkeypatch, tmp_path)
    monkeypatch.setattr("orchestrate.server.auth.require_session_identity", lambda request, **kwargs: None)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    docs = coordinator.repo.documents
    real_read = coordinator.repo.read_events
    reads = {"count": 0}

    def settle_then_read(job_id, principal, after=0):
        reads["count"] += 1
        if reads["count"] == 2:  # another instance finishes the run between two polls
            settled = docs.get("run_jobs", job["job_id"])
            settled["status"] = "succeeded"
            docs.save("run_jobs", job["job_id"], settled)
        return real_read(job_id, principal, after)

    monkeypatch.setattr(coordinator.repo, "read_events", settle_then_read)
    response = client.get(f"/runs/{job['job_id']}/events")
    assert response.status_code == 200
    assert response.text.count("execution_accepted") == 1
    assert "event: stream_error" not in response.text  # the terminal state closed the stream cleanly
    assert reads["count"] == 2  # the subscription kept polling until the run settled
    assert coordinator.repo.get(job["job_id"], "user:alice")["status"] == "succeeded"


def test_events_stream_stops_on_a_disconnected_client_without_cancelling_the_run(tmp_path, monkeypatch):
    client, coordinator, _ = durable_api_client(monkeypatch, tmp_path)
    monkeypatch.setattr("orchestrate.server.auth.require_session_identity", lambda request, **kwargs: None)
    from starlette.requests import Request as StarletteRequest

    polls = {"count": 0}

    async def disconnects_on_second_poll(self):
        polls["count"] += 1
        return polls["count"] > 1

    monkeypatch.setattr(StarletteRequest, "is_disconnected", disconnects_on_second_poll)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    response = client.get(f"/runs/{job['job_id']}/events")
    assert response.status_code == 200
    assert "execution_accepted" in response.text
    assert polls["count"] == 2
    state = coordinator.repo.get(job["job_id"], "user:alice")
    # Disconnecting a subscription never cancels the durable execution.
    assert state["status"] == "queued"
    assert state["cancel_requested"] is False


def test_events_stream_refuses_to_open_on_unknown_runs_and_stale_cursors(tmp_path, monkeypatch):
    client, coordinator, _ = durable_api_client(monkeypatch, tmp_path)
    monkeypatch.setattr("orchestrate.server.auth.require_session_identity", lambda request, **kwargs: None)
    missing = client.get("/runs/does-not-exist/events")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Execution not found"
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    claimed = coordinator.repo.claim(job["job_id"], "worker")
    coordinator.repo.append(job["job_id"], "worker", claimed["fence"], {"type": "progress", "data": {"step": 1}})
    stale = client.get(f"/runs/{job['job_id']}/events", params={"after_seq": 5})
    # A cursor beyond the retained history is refused with a stable code before the stream opens.
    assert stale.status_code == 409
    assert stale.json()["detail"] == "Storage conflict"


def test_events_stream_ends_when_the_run_is_removed(tmp_path, monkeypatch):
    client, coordinator, _ = durable_api_client(monkeypatch, tmp_path)
    monkeypatch.setattr("orchestrate.server.auth.require_session_identity", lambda request, **kwargs: None)
    job = coordinator.repo.submit("execution", request_spec(), "user:alice")
    docs = coordinator.repo.documents
    real_read = coordinator.repo.read_events
    reads = {"count": 0}

    def remove_then_read(job_id, principal, after=0):
        reads["count"] += 1
        if reads["count"] == 2:  # the owner deletes the run between two polls
            held = docs.get("run_jobs", job["job_id"])
            held["deletion_requested"] = True
            docs.save("run_jobs", job["job_id"], held)
        return real_read(job_id, principal, after)

    monkeypatch.setattr(coordinator.repo, "read_events", remove_then_read)
    response = client.get(f"/runs/{job['job_id']}/events")
    assert response.status_code == 200
    assert "execution_accepted" in response.text
    assert "event: stream_error" not in response.text  # removal closes the stream without a protocol error
    assert reads["count"] == 2


def test_events_stream_refuses_to_outlive_a_rotated_machine_credential(tmp_path, monkeypatch):
    client, coordinator, _ = durable_api_client(
        monkeypatch, tmp_path, identity="machine", prefix="/api/v1",
        conf={"external.auth.mode": "bearer", "external.auth.token_env": "GAP_TEST_TOKEN"})
    monkeypatch.setenv("GAP_TEST_TOKEN", API_TOKEN)

    async def rotated(request, conf):
        return MachineIdentity("rotated-client")

    monkeypatch.setattr("orchestrate.server.external_auth.authenticate_external", rotated)
    job = coordinator.repo.submit("execution", request_spec(), "machine:api-client")
    claimed = coordinator.repo.claim(job["job_id"], "worker")
    coordinator.repo.append(job["job_id"], "worker", claimed["fence"], {"type": "progress", "data": {"step": 1}})
    coordinator.repo.finish(job["job_id"], "worker", claimed["fence"], "succeeded")
    response = client.get(f"/api/v1/runs/{job['job_id']}/events")
    assert response.status_code == 200
    assert "execution_accepted" in response.text
    assert "event: stream_error" in response.text  # a changed machine identity is a protocol error

    async def stable(request, conf):
        return MachineIdentity("api-client")

    monkeypatch.setattr("orchestrate.server.external_auth.authenticate_external", stable)
    resumed = client.get(f"/api/v1/runs/{job['job_id']}/events")
    assert "event: stream_error" not in resumed.text
    assert f"id: {job['job_id']}:2" in resumed.text


@pytest.mark.asyncio
async def test_submit_execution_freezes_identity_authorization_and_raw_body(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    monkeypatch.setattr(durable_api, "configured_authorized_instances", lambda: ["inst-2", "inst-1"])
    monkeypatch.setattr(durable_api, "configured_execution_scope", lambda: None)
    docs = FileDocuments(tmp_path)
    coordinator = RunCoordinator(docs, engine_factory=ScriptedEngine, poll_seconds=1000)
    monkeypatch.setattr(durable_api, "get_run_coordinator", lambda: coordinator)
    scope = {
        "type": "http", "method": "POST", "scheme": "http", "server": ("testserver", 80),
        "path": "/runs", "query_string": b"", "headers": [(b"host", b"testserver")],
    }

    async def receive():
        return {"type": "http.request", "body": b"\xff\xfe raw bytes", "more_body": False}

    request = Request(scope, receive)
    request.state.user_identity = SessionIdentity("alice", "user", subject_id="sub-1")
    resolution = durable_api.ResolutionRequest(scope="tenant/site/bo", authorized_instance_ids=["inst-2", "inst-1"])
    job = await durable_api.submit_execution(
        request, agent_cards=[AgentCard(name="Host")], intent="Check alarms", resolution_request=resolution)
    stored = docs.get("run_jobs", job["job_id"])
    assert stored["principal"] == "user:sub-1"
    spec = stored["request"]
    assert spec["identity"]["principal"] == "user:sub-1"
    assert "credential_revision" not in spec["identity"]  # subject-bound users carry no password revision
    assert spec["verified_caller_id"] == "alice"  # the middleware identity, never a caller-claimed id
    assert spec["resolution_request"]["authorized_instance_ids"] == ["inst-1", "inst-2"]  # normalized ceiling
    assert spec["resolution_request"]["scope"] == "tenant/site/bo"  # an explicitly requested scope is preserved
    # A non-JSON body is pinned by its digest instead of being rejected.
    assert spec["_idempotency_payload"]["body"] == hashlib.sha256(b"\xff\xfe raw bytes").hexdigest()
    assert spec["target_agent"] == "Host Agent"  # deployment default when no target is requested


# ---------------------------------------------------------------------------
# history visibility, history removal, frozen identity validation
# ---------------------------------------------------------------------------


def test_history_visibility_follows_run_ownership_and_deletion(tmp_path, monkeypatch):
    docs = FileDocuments(tmp_path)
    repo = JobRepository(docs)
    job = repo.submit("execution", {}, "user:alice")
    monkeypatch.setattr(durable_api, "current_context", lambda: SimpleNamespace(documents=docs))
    request = Request({"type": "http", "headers": []})
    request.state.user_identity = SessionIdentity("alice", "user")
    assert durable_api.history_visible(job["job_id"], request)
    assert durable_api.history_visible("", request)  # legacy rows without an id stay visible
    assert durable_api.history_visible("unknown-run", request)  # legacy shared-workspace rows stay visible
    request.state.user_identity = SessionIdentity("bob", "user")
    assert not durable_api.history_visible(job["job_id"], request)
    repo.remove(job["job_id"], "user:alice")
    request.state.user_identity = SessionIdentity("alice", "user")
    assert not durable_api.history_visible(job["job_id"], request)  # deletion hides it even for the owner


def test_remove_history_job_requires_the_run_owner(tmp_path, monkeypatch):
    docs = FileDocuments(tmp_path)
    repo = JobRepository(docs)
    job = repo.submit("execution", {}, "user:alice")
    monkeypatch.setattr(durable_api, "current_context", lambda: SimpleNamespace(documents=docs))
    request = Request({"type": "http", "headers": []})
    request.state.user_identity = SessionIdentity("alice", "user")
    durable_api.remove_history_job(job["job_id"], request)
    stored = docs.get("run_jobs", job["job_id"])
    assert stored["deletion_requested"] is True
    assert durable_api.remove_history_job("never-existed", request) is None
    other = repo.submit("execution", {}, "user:bob")
    with pytest.raises(HTTPException) as refused:
        durable_api.remove_history_job(other["job_id"], request)  # alice cannot remove bob's run
    assert refused.value.status_code == 404
    with pytest.raises(WorkflowStorageError):
        durable_api.remove_history_job("../escape", request)  # traversal-shaped ids never reach storage


def test_frozen_user_revision_must_match_the_configured_password(monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    identity = credential_revision.snapshot(credential_revision.KIND_ACCESS_PASSWORD, "configured-hash")
    assert durable_api.validate_frozen_identity(identity)
    assert not durable_api.validate_frozen_identity({"credential_revision": "stale", "credential_revision_version": 2})


def test_legacy_revision_follows_the_upgrade_window(monkeypatch, tmp_path):
    """Unversioned revisions from before #206: accepted only for jobs created before the epoch."""
    docs = FileDocuments(tmp_path)
    epoch = credential_revision.ensure_epoch(docs)
    monkeypatch.setattr(durable_api, "current_context", lambda: SimpleNamespace(documents=docs))
    monkeypatch.setattr(durable_api, "get_conf", lambda: {"access_password": "configured-hash"})
    legacy = {"credential_revision": hashlib.sha256(b"configured-hash").hexdigest()}
    assert durable_api.validate_frozen_identity(legacy, epoch - 60)
    assert not durable_api.validate_frozen_identity(legacy, epoch + 1)
    assert not durable_api.validate_frozen_identity(legacy)
    monkeypatch.setattr(docs, "now", lambda: epoch + credential_revision.LEGACY_MAX_AGE_SECONDS + 1)
    with pytest.raises(credential_revision.LegacyCredentialRevisionExpired):
        durable_api.validate_frozen_identity(legacy, epoch - 60)


LEGACY_PLAINTEXT = "LegacyAdmin9!"


def _file_mode_deployment(monkeypatch, tmp_path, plaintext=LEGACY_PLAINTEXT):
    """A file-mode deployment upgraded to #206 while server.conf still holds a legacy value."""
    monkeypatch.delenv("ORCH_ACCESS_PASSWORD", raising=False)
    monkeypatch.setattr(access_password, "_reported", set())
    docs = FileDocuments(tmp_path / "data")
    epoch = credential_revision.ensure_epoch(docs)
    conf_path = tmp_path / "server.conf"
    legacy = hashlib.sha256(plaintext.encode()).hexdigest()
    conf_path.write_text(f"access_password={legacy}\n", encoding="utf-8")
    monkeypatch.setattr(durable_api, "current_context", lambda: SimpleNamespace(documents=docs))
    monkeypatch.setattr(durable_api, "get_conf", lambda: {
        "access_password": access_password.configured_value_in_conf(str(conf_path))})
    return docs, epoch, str(conf_path), legacy


def test_format_rewrite_keeps_submitted_jobs_valid_until_a_real_password_change(monkeypatch, tmp_path):
    """#206 review matrix: A (unversioned, before the upgrade) and B (v2, frozen while the rewrite
    was deferred) survive the login rewrite; D a repeated rewrite changes nothing and does not
    extend the legacy window; C a real password change afterwards rejects both."""
    docs, epoch, conf_path, legacy = _file_mode_deployment(monkeypatch, tmp_path)
    job_a = {"credential_revision": credential_revision.legacy_revision(legacy)}
    created_a = epoch - 60

    # First login after the upgrade: server.conf is not writable, so the rewrite is deferred.
    with mock.patch.object(access_password, "update_access_password_in_conf", side_effect=OSError("read-only")):
        assert not access_password.upgrade_legacy_access_password(legacy, LEGACY_PLAINTEXT, conf_path, documents=docs)
    assert credential_revision.load_compat(docs) is None
    job_b = credential_revision.snapshot(credential_revision.KIND_ACCESS_PASSWORD, legacy)
    created_b = epoch + 60
    assert durable_api.validate_frozen_identity(job_a, created_a)
    assert durable_api.validate_frozen_identity(job_b, created_b)

    # A later login rewrites the value; the password itself is unchanged.
    assert access_password.upgrade_legacy_access_password(legacy, LEGACY_PLAINTEXT, conf_path, documents=docs)
    rewritten = access_password.configured_value_in_conf(conf_path)
    assert rewritten.startswith("v4:")
    assert durable_api.validate_frozen_identity(job_a, created_a)
    assert durable_api.validate_frozen_identity(job_b, created_b)
    job_after = credential_revision.snapshot(credential_revision.KIND_ACCESS_PASSWORD, rewritten)
    assert durable_api.validate_frozen_identity(job_after, created_b)

    # D: another login still holding the legacy value, and a login with the new value,
    # change nothing: the file and the single compatibility entry stay as they were.
    entry = credential_revision.load_compat(docs)
    assert not access_password.upgrade_legacy_access_password(legacy, LEGACY_PLAINTEXT, conf_path, documents=docs)
    assert not access_password.upgrade_legacy_access_password(rewritten, LEGACY_PLAINTEXT, conf_path, documents=docs)
    assert access_password.configured_value_in_conf(conf_path) == rewritten
    assert credential_revision.load_compat(docs) == entry
    # ...and the legacy window still closes 30 days after the epoch, not after the rewrite.
    with mock.patch.object(docs, "now", lambda: epoch + credential_revision.LEGACY_MAX_AGE_SECONDS + 1):
        with pytest.raises(credential_revision.LegacyCredentialRevisionExpired):
            durable_api.validate_frozen_identity(job_a, created_a)
        assert durable_api.validate_frozen_identity(job_b, created_b)

    # C: a real password change (the change-password path) rejects A, B and post-rewrite jobs.
    assert access_password.update_access_password_in_conf(
        conf_path, access_password.hash_access_password("NewAdmin9!pass"))
    assert not durable_api.validate_frozen_identity(job_a, created_a)
    assert not durable_api.validate_frozen_identity(job_b, created_b)
    assert not durable_api.validate_frozen_identity(job_after, created_b)


def test_each_rewrite_replaces_the_compatibility_entry(monkeypatch, tmp_path):
    """Only the latest rewrite is honoured: entries never accumulate."""
    docs, epoch, conf_path, first_legacy = _file_mode_deployment(monkeypatch, tmp_path)
    first_job = credential_revision.snapshot(credential_revision.KIND_ACCESS_PASSWORD, first_legacy)
    assert access_password.upgrade_legacy_access_password(first_legacy, LEGACY_PLAINTEXT, conf_path, documents=docs)
    assert durable_api.validate_frozen_identity(first_job, epoch + 60)

    # The operator replaces the password with another legacy value (a real change), which a later
    # login rewrites in turn.
    second_plaintext = "SecondLegacy9!"
    second_legacy = hashlib.sha256(second_plaintext.encode()).hexdigest()
    assert access_password.update_access_password_in_conf(conf_path, second_legacy)
    second_job = credential_revision.snapshot(credential_revision.KIND_ACCESS_PASSWORD, second_legacy)
    assert access_password.upgrade_legacy_access_password(second_legacy, second_plaintext, conf_path, documents=docs)

    entry = credential_revision.load_compat(docs)
    assert entry["legacy_revision"] == credential_revision.legacy_revision(second_legacy)
    assert durable_api.validate_frozen_identity(second_job, epoch + 120)
    assert not durable_api.validate_frozen_identity(first_job, epoch + 60)


def test_rewrite_is_skipped_when_it_cannot_be_recorded(monkeypatch, tmp_path):
    """Rewriting without the compatibility entry would strand submitted jobs, so it does not happen."""
    docs, epoch, conf_path, legacy = _file_mode_deployment(monkeypatch, tmp_path)
    job = credential_revision.snapshot(credential_revision.KIND_ACCESS_PASSWORD, legacy)
    with mock.patch.object(docs, "save", side_effect=StorageUnavailableError("store offline")):
        assert not access_password.upgrade_legacy_access_password(legacy, LEGACY_PLAINTEXT, conf_path, documents=docs)
    assert access_password.configured_value_in_conf(conf_path) == legacy
    assert durable_api.validate_frozen_identity(job, epoch + 60)


def test_frozen_machine_identity_binds_mode_and_current_token(monkeypatch):
    monkeypatch.setattr(durable_api, "get_conf", lambda: {
        "external.auth.mode": "bearer", "external.auth.token_env": "GAP_TEST_TOKEN"})
    monkeypatch.setenv("GAP_TEST_TOKEN", API_TOKEN)
    revision = credential_revision.snapshot(credential_revision.KIND_API_TOKEN, API_TOKEN)
    assert durable_api.validate_frozen_identity(
        {"principal": "machine:api-client", "provider_mode": "bearer", **revision})
    monkeypatch.setenv("GAP_TEST_TOKEN", "rotated-" + "x" * 34)  # token rotation keeps >= 32 chars
    assert not durable_api.validate_frozen_identity(
        {"principal": "machine:api-client", "provider_mode": "bearer", **revision})
    assert not durable_api.validate_frozen_identity(
        {"principal": "machine:api-client", "provider_mode": "mtls", **revision})


def test_frozen_subject_identity_defers_to_session_authority(monkeypatch):
    decision = {"allowed": True}
    monkeypatch.setattr(
        "orchestrate.server.auth.validate_job_identity", lambda subject_id, role: decision["allowed"])
    identity = {"subject_id": "sub-1", "role": "admin"}
    assert durable_api.validate_frozen_identity(identity)
    decision["allowed"] = False
    assert not durable_api.validate_frozen_identity(identity)
