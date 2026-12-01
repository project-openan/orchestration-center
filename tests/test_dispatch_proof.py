# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0

"""Center dispatch proof wire contract: signing, verification windows, and
the cross-restart replay claims file.

The proof binds a center history record to one signed dispatch; these tests
protect the signature envelope, the acceptance window, and the claim file
that must reject replays even after a host restart.
"""

import json
import time
import uuid

import pytest

from host_agent.dispatch_proof import (
    CENTER_DISPATCH_PROOF,
    KEY_ENV,
    claim_execution,
    verified_center_dispatch_id,
    write_center_dispatch_proof,
)

VALID_KEY = "k" * 40  # at least 32 bytes
INTENT = "diagnose service"


def _metadata(psop_id="wf-1"):
    return {"__orch_psop_id__": psop_id, "__orch_psop__": json.dumps({"id": psop_id})}


@pytest.fixture(autouse=True)
def _configure_key(monkeypatch):
    monkeypatch.setenv(KEY_ENV, VALID_KEY)
    monkeypatch.delenv("OPENAN_CENTER_DISPATCH_CLAIMS", raising=False)


def test_write_without_a_key_is_a_no_op(monkeypatch):
    monkeypatch.delenv(KEY_ENV, raising=False)
    metadata = _metadata()

    write_center_dispatch_proof(metadata, execution_id=str(uuid.uuid4()), intent=INTENT)

    assert CENTER_DISPATCH_PROOF not in metadata


def test_write_rejects_a_too_short_key(monkeypatch):
    monkeypatch.setenv(KEY_ENV, "short")
    with pytest.raises(ValueError, match="at least 32 bytes"):
        write_center_dispatch_proof(_metadata(), execution_id=str(uuid.uuid4()), intent=INTENT)


@pytest.mark.parametrize("execution_id", ["not-a-uuid", "", "e3e70682-c249-4e63-9eca-9dfc", None])
def test_write_rejects_non_uuid4_execution_ids(execution_id):
    with pytest.raises(ValueError, match="must be a UUID4"):
        write_center_dispatch_proof(_metadata(), execution_id=execution_id, intent=INTENT)


def test_verified_dispatch_returns_the_signed_execution_id():
    metadata = _metadata()
    execution_id = str(uuid.uuid4())
    write_center_dispatch_proof(metadata, execution_id=execution_id, intent=INTENT)

    assert verified_center_dispatch_id(metadata, intent=INTENT) == execution_id


def test_verification_ignores_metadata_without_a_proof():
    assert verified_center_dispatch_id(_metadata(), intent=INTENT) is None


def test_verification_rejects_a_non_mapping_proof(monkeypatch):
    monkeypatch.setenv("OPENAN_CENTER_DISPATCH_CLAIMS", "")
    metadata = {CENTER_DISPATCH_PROOF: "forged"}

    assert verified_center_dispatch_id(metadata, intent=INTENT) is None


def test_verification_requires_a_configured_key(monkeypatch):
    metadata = _metadata()
    execution_id = str(uuid.uuid4())
    write_center_dispatch_proof(metadata, execution_id=execution_id, intent=INTENT)
    monkeypatch.setenv(KEY_ENV, "short")

    assert verified_center_dispatch_id(metadata, intent=INTENT) is None


@pytest.mark.parametrize("proof_patch", [
    {"execution_id": 42},
    {"issued_at": "not-a-timestamp"},
    {"issued_at": 12345},
    {"signature": "z" * 64},
    {"signature": "aa" * 31},
])
def test_verification_rejects_malformed_proof_fields(proof_patch):
    metadata = _metadata()
    write_center_dispatch_proof(metadata, execution_id=str(uuid.uuid4()), intent=INTENT)
    metadata[CENTER_DISPATCH_PROOF].update(proof_patch)

    assert verified_center_dispatch_id(metadata, intent=INTENT) is None


def test_verification_rejects_proofs_outside_the_window():
    metadata = _metadata()
    write_center_dispatch_proof(metadata, execution_id=str(uuid.uuid4()), intent=INTENT)
    stale = str(int(time.time()) - 600)
    metadata[CENTER_DISPATCH_PROOF]["issued_at"] = stale
    # re-sign so only the window check can reject it
    from host_agent.dispatch_proof import _signature
    metadata[CENTER_DISPATCH_PROOF]["signature"] = _signature(
        VALID_KEY.encode(), metadata[CENTER_DISPATCH_PROOF]["execution_id"], stale,
        INTENT, metadata)

    assert verified_center_dispatch_id(metadata, intent=INTENT) is None


def test_verification_rejects_non_uuid4_execution_ids():
    metadata = _metadata()
    from host_agent.dispatch_proof import _signature
    issued_at = str(int(time.time()))
    execution_id = str(uuid.uuid1())
    metadata[CENTER_DISPATCH_PROOF] = {
        "execution_id": execution_id,
        "issued_at": issued_at,
        "signature": _signature(VALID_KEY.encode(), execution_id, issued_at, INTENT, metadata),
    }

    assert verified_center_dispatch_id(metadata, intent=INTENT) is None


def test_verification_rejects_a_tampered_signature():
    metadata = _metadata()
    write_center_dispatch_proof(metadata, execution_id=str(uuid.uuid4()), intent=INTENT)
    metadata["__orch_psop__"] = json.dumps({"id": "wf-1", "tampered": True})

    assert verified_center_dispatch_id(metadata, intent=INTENT) is None


def test_verification_rejects_unserializable_metadata():
    metadata = _metadata()
    write_center_dispatch_proof(metadata, execution_id=str(uuid.uuid4()), intent=INTENT)
    metadata["__orch_psop__"] = {"nan": float("nan")}

    assert verified_center_dispatch_id(metadata, intent=INTENT) is None


def test_verified_dispatch_accepts_metadata_order_changes():
    metadata = _metadata()
    execution_id = str(uuid.uuid4())
    write_center_dispatch_proof(metadata, execution_id=execution_id, intent=INTENT)

    reordered = dict(reversed(list(metadata.items())))

    assert verified_center_dispatch_id(reordered, intent=INTENT) == execution_id


def test_signature_covers_the_psop_revision_when_present():
    from host_agent.dispatch_proof import PSOP_REVISION_KEY
    metadata = _metadata()
    metadata[PSOP_REVISION_KEY] = 7
    execution_id = str(uuid.uuid4())
    write_center_dispatch_proof(metadata, execution_id=execution_id, intent=INTENT)

    assert verified_center_dispatch_id(metadata, intent=INTENT) == execution_id

    metadata[PSOP_REVISION_KEY] = 8
    assert verified_center_dispatch_id(metadata, intent=INTENT) is None


def test_claim_write_failure_cleans_up_the_temporary_file(tmp_path, monkeypatch):
    claims_file = tmp_path / "claims.json"
    monkeypatch.setenv("OPENAN_CENTER_DISPATCH_CLAIMS", str(claims_file))
    claim_execution("exec-claim-4", now=1000.0)

    import os

    def failing_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", failing_replace)

    with pytest.raises(OSError, match="disk full"):
        claim_execution("exec-claim-5", now=1001.0)

    leftovers = [p.name for p in tmp_path.iterdir() if p.name.startswith(".claims.")]
    assert leftovers == [], "the failed temporary claim file must be removed"


def test_claim_execution_rejects_replays_and_expires_old_claims(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAN_CENTER_DISPATCH_CLAIMS", str(tmp_path / "claims.json"))
    execution_id = "exec-claim-1"

    claim_execution(execution_id, now=1000.0)
    with pytest.raises(ValueError, match="already received"):
        claim_execution(execution_id, now=1100.0)

    # Outside the acceptance window the claim expires and may be reused.
    claim_execution(execution_id, now=1000.0 + 600)
    stored = json.loads((tmp_path / "claims.json").read_text(encoding="utf-8"))
    assert stored[execution_id] == pytest.approx(1600.0)


def test_claim_execution_survives_a_corrupt_claims_file(tmp_path, monkeypatch):
    claims_file = tmp_path / "claims.json"
    claims_file.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("OPENAN_CENTER_DISPATCH_CLAIMS", str(claims_file))

    claim_execution("exec-claim-2", now=2000.0)

    stored = json.loads(claims_file.read_text(encoding="utf-8"))
    assert stored["exec-claim-2"] == 2000.0


def test_claim_execution_drops_non_numeric_entries(tmp_path, monkeypatch):
    claims_file = tmp_path / "claims.json"
    claims_file.write_text(json.dumps({"legacy": "not-a-number"}), encoding="utf-8")
    monkeypatch.setenv("OPENAN_CENTER_DISPATCH_CLAIMS", str(claims_file))

    claim_execution("exec-claim-3", now=3000.0)

    stored = json.loads(claims_file.read_text(encoding="utf-8"))
    assert "legacy" not in stored
    assert stored["exec-claim-3"] == 3000.0
