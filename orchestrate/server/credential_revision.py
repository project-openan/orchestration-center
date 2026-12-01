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

Rewriting a legacy access password to ``v4:`` + bcrypt changes the stored
value but not the credential, so it must not invalidate submitted jobs. Each
rewrite replaces one compatibility entry holding the revisions of the replaced
value; they are accepted only while the configured value is still the one that
rewrite produced, so a later real password change invalidates them as usual.
"""

import hashlib
import secrets

from loguru import logger

from orchestrate.persistence.errors import StorageConflictError

REVISION_VERSION = 2
KIND_ACCESS_PASSWORD = "access_password"
KIND_API_TOKEN = "api_token"

EPOCH_NAMESPACE = "settings"
EPOCH_KEY = "credential_revision_epoch"
COMPAT_KEY = "credential_revision_compat"

# Cleanup backstop for stuck pre-upgrade jobs, not the main window.
LEGACY_MAX_AGE_SECONDS = 30 * 24 * 3600
LEGACY_EXPIRED_CODE = "LEGACY_CREDENTIAL_REVISION_EXPIRED"


class LegacyCredentialRevisionExpired(ValueError):
    """A pre-upgrade job outlived the legacy window; it must not run.

    The job's terminal error is ``str(exc)``, which always starts with the
    stable prefix ``LEGACY_CREDENTIAL_REVISION_EXPIRED:``.
    """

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
        # Expected when another replica recorded the epoch first: use its value.
        winner = load_epoch(documents)
        if winner is None:
            logger.warning("Credential revision epoch was written concurrently but cannot be read back; "
                           "jobs submitted before the upgrade are rejected until it can be read")
        else:
            logger.debug("Credential revision epoch was recorded by another replica; using its value")
        return winner
    return now


def record_rewrite(documents, kind: str, old_stored: str, new_stored: str) -> None:
    """Record that ``old_stored`` was rewritten to ``new_stored`` without changing the credential.

    Replaces any earlier entry: only the latest rewrite is ever honoured, so
    repeated rewrites cannot accumulate revisions that stay accepted.
    """
    documents.save(EPOCH_NAMESPACE, COMPAT_KEY, {
        "kind": kind,
        "legacy_revision": legacy_revision(old_stored),
        "revision": revision(kind, old_stored),
        "current_revision": revision(kind, new_stored),
    })


def load_compat(documents):
    return documents.get(EPOCH_NAMESPACE, COMPAT_KEY)


def _compat_accepts(compat, kind: str, current: str, field: str, frozen: str) -> bool:
    """Accept a revision of the replaced value only while the rewrite's result is still configured."""
    if not isinstance(compat, dict) or compat.get("kind") != kind:
        return False
    recorded_current, replaced = compat.get("current_revision"), compat.get(field)
    if not isinstance(recorded_current, str) or not isinstance(replaced, str):
        return False
    return secrets.compare_digest(recorded_current, current) and secrets.compare_digest(frozen, replaced)


def matches(identity: dict, kind: str, stored: str, *, created_at=None, epoch=None, now=None, compat=None) -> bool:
    """Whether a job's frozen revision still matches the configured credential.

    ``compat`` is the entry written by ``record_rewrite``; it lets jobs frozen
    before a format-only rewrite keep matching. It never relaxes the legacy
    window: an unversioned job is checked against the epoch first.

    Raises LegacyCredentialRevisionExpired for an unversioned job that would
    otherwise be considered after the legacy window, so the job fails with the
    stable error prefix ``LEGACY_CREDENTIAL_REVISION_EXPIRED:`` instead of
    being silently accepted.
    """
    frozen = identity.get("credential_revision")
    if not isinstance(frozen, str) or not frozen:
        return False
    version = identity.get("credential_revision_version")
    current = revision(kind, stored)
    if version == REVISION_VERSION:
        return (secrets.compare_digest(frozen, current)
                or _compat_accepts(compat, kind, current, "revision", frozen))
    if version is not None:
        return False  # Unknown future or malformed version.
    # Unversioned: only a job created before the upgrade can carry this form.
    if epoch is None or created_at is None or float(created_at) >= float(epoch):
        return False
    if now is not None and float(now) - float(epoch) > LEGACY_MAX_AGE_SECONDS:
        raise LegacyCredentialRevisionExpired()
    return (secrets.compare_digest(frozen, legacy_revision(stored))
            or _compat_accepts(compat, kind, current, "legacy_revision", frozen))
