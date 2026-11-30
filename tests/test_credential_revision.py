# SPDX-FileCopyrightText: Copyright contributors to the OpenAN project
# SPDX-License-Identifier: Apache-2.0
"""Credential revision v2 and the legacy compatibility window for durable jobs (#206)."""
import hashlib

import pytest

from orchestrate.persistence.documents import FileDocuments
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


def test_legacy_job_past_the_max_age_fails_with_an_explicit_code():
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
