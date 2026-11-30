# SPDX-FileCopyrightText: Copyright contributors to the OpenAN project
# SPDX-License-Identifier: Apache-2.0

"""Credential revision frozen into durable jobs, and its upgrade window (#206).

A durable job records which credential submitted it, so that changing the
access password or API token stops jobs submitted under the old one. The
revision is an opaque version marker, not a password hash: version 2 is a
domain-separated digest of the *stored* value (``v4:`` + bcrypt for the access
password), so a leaked revision is no easier to attack than the stored bcrypt
hash itself, and no shared secret is needed.

Version 1 (unversioned) was ``sha256(stored)``. It is accepted only for jobs
created before this release first started (the persisted epoch), and only
until ``LEGACY_MAX_AGE_SECONDS`` after that, so the window closes per job.
The rule lives here so the file and SQL backends cannot drift.
"""

import hashlib
import secrets

from orchestrate.persistence.errors import StorageConflictError

REVISION_VERSION = 2
KIND_ACCESS_PASSWORD = "access_password"
KIND_API_TOKEN = "api_token"

EPOCH_NAMESPACE = "settings"
EPOCH_KEY = "credential_revision_epoch"

# Cleanup backstop for stuck pre-upgrade jobs, not the main window.
LEGACY_MAX_AGE_SECONDS = 30 * 24 * 3600
LEGACY_EXPIRED_CODE = "LEGACY_CREDENTIAL_REVISION_EXPIRED"


class LegacyCredentialRevisionExpired(ValueError):
    """A pre-upgrade job outlived the legacy window; it must not run."""

    code = LEGACY_EXPIRED_CODE

    def __init__(self):
        super().__init__(f"{LEGACY_EXPIRED_CODE}: the job was submitted before the credential revision "
                         "upgrade and its compatibility window has ended; submit it again")


def revision(kind: str, stored: str) -> str:
    """Version-2 revision of a stored credential value."""
    material = f"openan-credential-revision:v{REVISION_VERSION}:{kind}:".encode() + str(stored).encode()
    return hashlib.sha256(material).hexdigest()


def legacy_revision(stored: str) -> str:
    """The unversioned revision written by releases before #206."""
    return hashlib.sha256(str(stored).encode()).hexdigest()


def snapshot(kind: str, stored: str) -> dict:
    """Identity fields frozen into every new job."""
    return {"credential_revision": revision(kind, stored), "credential_revision_version": REVISION_VERSION}


def load_epoch(documents):
    record = documents.get(EPOCH_NAMESPACE, EPOCH_KEY)
    return float(record["epoch"]) if record else None


def ensure_epoch(documents) -> float:
    """Persist the time this release first started; idempotent across restarts and replicas."""
    existing = load_epoch(documents)
    if existing is not None:
        return existing
    now = float(documents.now())
    try:
        documents.save(EPOCH_NAMESPACE, EPOCH_KEY, {"epoch": now}, expected_revision=0)
    except StorageConflictError:
        return load_epoch(documents)  # Another replica recorded it first.
    return now


def matches(identity: dict, kind: str, stored: str, *, created_at=None, epoch=None, now=None) -> bool:
    """Whether a job's frozen revision still matches the configured credential.

    Raises LegacyCredentialRevisionExpired for an unversioned job that would
    otherwise be considered after the legacy window, so it fails with an
    explicit code instead of being silently accepted.
    """
    frozen = identity.get("credential_revision")
    if not isinstance(frozen, str) or not frozen:
        return False
    version = identity.get("credential_revision_version")
    if version == REVISION_VERSION:
        return secrets.compare_digest(frozen, revision(kind, stored))
    if version is not None:
        return False  # Unknown future or malformed version.
    # Unversioned: only a job created before the upgrade can carry this form.
    if epoch is None or created_at is None or float(created_at) >= float(epoch):
        return False
    if now is not None and float(now) - float(epoch) > LEGACY_MAX_AGE_SECONDS:
        raise LegacyCredentialRevisionExpired()
    return secrets.compare_digest(frozen, legacy_revision(stored))
