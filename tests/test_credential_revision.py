# SPDX-FileCopyrightText: Copyright contributors to the OpenAN project
# SPDX-License-Identifier: Apache-2.0
"""Credential revision v2 and the legacy compatibility window for durable jobs (#206)."""
import hashlib

import pytest

from orchestrate.persistence.documents import FileDocuments
from orchestrate.persistence.errors import StorageConflictError
from orchestrate.server import credential_revision as cr

STORED = "v4:$2b$12$" + "a" * 53
EPOCH = 1_000_000.0
DAY = 24 * 3600


def _legacy(stored=STORED):
    return {"credential_revision": hashlib.sha256(stored.encode()).hexdigest()}


def test_v2_is_domain_separated_and_never_the_bare_digest():
    value = cr.revision(cr.KIND_ACCESS_PASSWORD, STORED)
    assert value != hashlib.sha256(STORED.encode()).hexdigest()
    assert value != cr.revision(cr.KIND_API_TOKEN, STORED)
    assert cr.snapshot(cr.KIND_ACCESS_PASSWORD, STORED) == {
        "credential_revision": value, "credential_revision_version": 2}


def test_v2_is_accepted_regardless_of_epoch_and_age():
    identity = cr.snapshot(cr.KIND_ACCESS_PASSWORD, STORED)
    assert cr.matches(identity, cr.KIND_ACCESS_PASSWORD, STORED)
    assert cr.matches(identity, cr.KIND_ACCESS_PASSWORD, STORED,
                      created_at=EPOCH + 90 * DAY, epoch=EPOCH, now=EPOCH + 365 * DAY)


def test_v2_rejects_a_changed_credential_or_kind():
    identity = cr.snapshot(cr.KIND_ACCESS_PASSWORD, STORED)
    assert not cr.matches(identity, cr.KIND_ACCESS_PASSWORD, STORED + "x")
    assert not cr.matches(identity, cr.KIND_API_TOKEN, STORED)


def test_legacy_job_created_before_epoch_is_accepted():
    assert cr.matches(_legacy(), cr.KIND_ACCESS_PASSWORD, STORED,
                      created_at=EPOCH - 60, epoch=EPOCH, now=EPOCH + DAY)


def test_legacy_job_created_after_epoch_is_rejected():
    for created_at in (EPOCH, EPOCH + 60):
        assert not cr.matches(_legacy(), cr.KIND_ACCESS_PASSWORD, STORED,
                              created_at=created_at, epoch=EPOCH, now=EPOCH + DAY)


def test_legacy_without_epoch_or_creation_time_is_rejected():
    assert not cr.matches(_legacy(), cr.KIND_ACCESS_PASSWORD, STORED, created_at=EPOCH - 60)
    assert not cr.matches(_legacy(), cr.KIND_ACCESS_PASSWORD, STORED, epoch=EPOCH)


def test_legacy_job_past_the_max_age_fails_with_the_stable_error_prefix():
    with pytest.raises(cr.LegacyCredentialRevisionExpired) as err:
        cr.matches(_legacy(), cr.KIND_ACCESS_PASSWORD, STORED, created_at=EPOCH - 60, epoch=EPOCH,
                   now=EPOCH + cr.LEGACY_MAX_AGE_SECONDS + 1)
    assert err.value.code == cr.LEGACY_EXPIRED_CODE
    assert str(err.value).startswith(cr.LEGACY_EXPIRED_CODE)


def test_legacy_revision_for_a_changed_credential_is_rejected():
    assert not cr.matches(_legacy("old"), cr.KIND_ACCESS_PASSWORD, STORED,
                          created_at=EPOCH - 60, epoch=EPOCH, now=EPOCH + DAY)


@pytest.mark.parametrize("identity", [{}, {"credential_revision": ""},
                                      {"credential_revision": "x", "credential_revision_version": 3},
                                      {"credential_revision": "x", "credential_revision_version": "2"}])
def test_missing_unknown_or_malformed_revisions_are_rejected(identity):
    assert not cr.matches(identity, cr.KIND_ACCESS_PASSWORD, STORED,
                          created_at=EPOCH - 60, epoch=EPOCH, now=EPOCH + DAY)


def test_epoch_is_persisted_once_and_survives_restarts(tmp_path):
    documents = FileDocuments(tmp_path)
    assert cr.load_epoch(documents) is None
    first = cr.ensure_epoch(documents)
    assert cr.ensure_epoch(FileDocuments(tmp_path)) == first
    assert cr.load_epoch(FileDocuments(tmp_path)) == first


class _RacingDocuments:
    """Documents whose first epoch save loses to another replica."""

    def __init__(self, winner):
        self.winner = winner
        self.saved = False

    def get(self, namespace, key):
        return {"epoch": self.winner} if self.saved and self.winner is not None else None

    def save(self, namespace, key, payload, expected_revision=None):
        self.saved = True  # The other replica's write landed first.
        raise StorageConflictError("lost compare-and-swap")

    def now(self):
        return EPOCH + 5


def test_epoch_written_by_another_replica_first_is_returned(monkeypatch):
    debug = []
    monkeypatch.setattr(cr.logger, "debug", lambda message: debug.append(message))
    assert cr.ensure_epoch(_RacingDocuments(winner=EPOCH)) == EPOCH
    assert any("another replica" in message for message in debug)


def test_epoch_conflict_without_a_readable_epoch_returns_none_and_warns(monkeypatch):
    warnings = []
    monkeypatch.setattr(cr.logger, "warning", lambda message: warnings.append(message))
    assert cr.ensure_epoch(_RacingDocuments(winner=None)) is None
    assert len(warnings) == 1 and "cannot be read back" in warnings[0]


# --- compatibility entry for a format-only rewrite --------------------------

LEGACY_STORED = hashlib.sha256(b"LegacyAdmin9!").hexdigest()


def _rewritten(tmp_path):
    documents = FileDocuments(tmp_path)
    cr.record_rewrite(documents, cr.KIND_ACCESS_PASSWORD, LEGACY_STORED, STORED)
    return cr.load_compat(documents)


def test_compat_entry_holds_revisions_only(tmp_path):
    entry = _rewritten(tmp_path)
    assert entry == {
        "kind": cr.KIND_ACCESS_PASSWORD,
        "legacy_revision": cr.legacy_revision(LEGACY_STORED),
        "revision": cr.revision(cr.KIND_ACCESS_PASSWORD, LEGACY_STORED),
        "current_revision": cr.revision(cr.KIND_ACCESS_PASSWORD, STORED),
    }
    assert LEGACY_STORED not in entry.values() and STORED not in entry.values()


def test_compat_accepts_both_forms_while_the_rewritten_value_is_configured(tmp_path):
    entry = _rewritten(tmp_path)
    v2 = cr.snapshot(cr.KIND_ACCESS_PASSWORD, LEGACY_STORED)
    legacy = {"credential_revision": cr.legacy_revision(LEGACY_STORED)}
    assert not cr.matches(v2, cr.KIND_ACCESS_PASSWORD, STORED)
    assert cr.matches(v2, cr.KIND_ACCESS_PASSWORD, STORED, compat=entry)
    assert cr.matches(legacy, cr.KIND_ACCESS_PASSWORD, STORED,
                      created_at=EPOCH - 60, epoch=EPOCH, now=EPOCH + DAY, compat=entry)


def test_compat_never_reopens_the_legacy_window(tmp_path):
    entry = _rewritten(tmp_path)
    legacy = {"credential_revision": cr.legacy_revision(LEGACY_STORED)}
    assert not cr.matches(legacy, cr.KIND_ACCESS_PASSWORD, STORED,
                          created_at=EPOCH + 60, epoch=EPOCH, now=EPOCH + DAY, compat=entry)
    with pytest.raises(cr.LegacyCredentialRevisionExpired):
        cr.matches(legacy, cr.KIND_ACCESS_PASSWORD, STORED, created_at=EPOCH - 60, epoch=EPOCH,
                   now=EPOCH + cr.LEGACY_MAX_AGE_SECONDS + 1, compat=entry)


@pytest.mark.parametrize("change", [
    {"stored": STORED + "x"},                 # a real password change after the rewrite
    {"kind": cr.KIND_API_TOKEN},              # another credential kind
    {"entry": {"kind": cr.KIND_ACCESS_PASSWORD}},  # malformed entry
    {"entry": None},
])
def test_compat_is_ignored_when_it_does_not_apply(tmp_path, change):
    entry = change["entry"] if "entry" in change else _rewritten(tmp_path)
    kind = change.get("kind", cr.KIND_ACCESS_PASSWORD)
    v2 = cr.snapshot(kind, LEGACY_STORED)
    assert not cr.matches(v2, kind, change.get("stored", STORED), compat=entry)
