# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""User management with PostgreSQL or MySQL persistence.

Stores usernames and password hashes in the ``users`` table.
New passwords use the versioned bcrypt scheme in common.util.password_hash.

``password`` parameters below take the real plaintext password (sent by
the frontend over the wire, ideally under TLS). Rows created before #9
(the ``password_scheme='legacy'`` ones) instead stored a hash of the
*client's own* SHA-256 pre-hash of the password -- see
``authenticate_user()`` for how those keep working without a forced
reset.
"""

import hashlib
import secrets as _secrets
import threading
from typing import Optional

from loguru import logger

from common.util.password_hash import (
    PASSWORD_SCHEME, burn_password_check, hash_password, verify_legacy_bcrypt, verify_password,
)
from database.utils.db_connection import create_connection
from database.utils.query_execution import execute_query
from database.utils.sql_dialect import null_safe_equal
from database.utils.storage_errors import require_connection, raise_storage_error, classify_error, close_resource
from orchestrate.persistence.errors import StorageConflictError, StorageError

# has_any_user() gates is_auth_enabled() (orchestrate/server/auth.py),
# which runs on every /rest/v1/orchestrate/* request -- an unpooled DB
# round trip there is a self-inflicted amplification an unauthenticated
# request flood can exploit (see #40). Once any user exists it can never
# stop existing (delete_user() refuses to delete "admin"), so a True
# result is cached for the process lifetime; only the "not yet seeded"
# window before the first user still queries the database.
_any_user_exists_cache = False
_any_user_exists_lock = threading.Lock()


def _mark_user_exists() -> None:
    from database.utils.connection_provider import current_provider
    provider = current_provider()
    if provider is not None:
        provider.users_observed = True
        return
    global _any_user_exists_cache
    if not _any_user_exists_cache:
        with _any_user_exists_lock:
            _any_user_exists_cache = True


# Current on-disk password scheme v4 pre-hashes the full UTF-8 password before
# bcrypt; v3 used bcrypt directly. Both embed their salt. 'v2' rows hold
# _hash_password(plaintext, salt) (single-round salted SHA-256, kept for
# transparent upgrade); 'legacy' rows hold _hash_password(sha256(plaintext),
# salt) -- the client used to pre-hash the password with SHA-256 before it
# ever reached the backend, so the "password" that scheme's _hash_password()
# was ever given is that digest, not the real plaintext.
_CURRENT_PASSWORD_SCHEME = PASSWORD_SCHEME


def _hash_password(password: str, salt: str) -> str:
    """Hash password with salt using SHA-256 (v2 scheme, verification only)."""
    return hashlib.sha256(f"{salt}:{password}".encode()).hexdigest()


def _hash_password_bcrypt(password: str) -> str:
    """Hash the full password under the current, versioned bcrypt scheme."""
    return hash_password(password)


def _verify_password(stored_hash: str, salt: str, scheme: str, password: str) -> bool:
    """Verify a plaintext password against a stored hash of any scheme."""
    if scheme == _CURRENT_PASSWORD_SCHEME:
        return verify_password(password, stored_hash)
    if scheme == "v3" and stored_hash.startswith("$2"):
        return verify_legacy_bcrypt(password, stored_hash)
    if scheme == "legacy":
        legacy_input = hashlib.sha256(password.encode()).hexdigest()
        computed_hash = _hash_password(legacy_input, salt)
    else:
        computed_hash = _hash_password(password, salt)
    # Fast SHA-256 schemes still awaiting their upgrade must cost as much as
    # a bcrypt check, or they would stand out from unknown accounts (#205).
    burn_password_check(password)
    return _secrets.compare_digest(computed_hash, stored_hash)


def _generate_salt() -> str:
    return _secrets.token_hex(16)


def create_user(username: str, password: str, role: str = "user", must_change_password: bool = False) -> bool:
    """True on creation, False on duplicate username; storage failures raise."""
    conn = require_connection(create_connection())
    try:
        # bcrypt (v3) embeds its own salt; the salt column stays empty for
        # schema compatibility.
        password_hash = _hash_password_bcrypt(password)
        _, err = execute_query(
            conn,
            "INSERT INTO users (username, password_hash, salt, role, must_change_password, password_scheme) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (username, password_hash, "", role, must_change_password, _CURRENT_PASSWORD_SCHEME),
        )
        if err:
            if isinstance(classify_error(err, "Create user"), StorageConflictError):
                return False
            raise_storage_error(err, "Create user")
        logger.info(f"User '{username}' created with role '{role}'")
        _mark_user_exists()
        return True
    finally:
        close_resource(conn)


def _upgrade_password_scheme(
    username: str, password: str, old_hash: str, old_salt: str, old_scheme: str | None
) -> None:
    """Re-hash a successfully-authenticated legacy/v2 row under the current scheme.

    Only called after verification in authenticate_user() has already
    confirmed ``password`` is correct, so this is a same-password re-hash,
    not a credential change -- must_change_password is untouched.
    """
    conn = require_connection(create_connection())
    try:
        password_hash = _hash_password_bcrypt(password)
        _, err = execute_query(
            conn,
            "UPDATE users SET password_hash = %s, salt = %s, password_scheme = %s "
            "WHERE username = %s AND password_hash = %s AND salt = %s "
            "AND " + null_safe_equal("password_scheme"),
            (password_hash, "", _CURRENT_PASSWORD_SCHEME, username, old_hash, old_salt, old_scheme),
        )
        if err:
            raise_storage_error(err, "Upgrade password scheme")
        else:
            # execute_query does not expose rowcount; a concurrent password
            # change may make the compare-and-swap a safe no-op.
            logger.debug(f"Password scheme upgrade attempted for '{username}'")
    finally:
        close_resource(conn)


def _shared_auth_store():
    """Resolve the same authoritative store for HTTP and legacy SQL callers."""
    from database.utils.connection_provider import current_provider
    from common.util.persistence_mode import persistence_mode
    provider = current_provider()
    if provider is None and persistence_mode() in {"postgresql", "mysql"}:
        from orchestrate.server.sql_sessions import LegacyAuthProvider
        provider = LegacyAuthProvider(persistence_mode(), create_connection)
    if provider is not None:
        from orchestrate.server.sql_sessions import shared_store
        return shared_store(provider)
    return None


def authenticate_user(username: str, password: str) -> Optional[dict]:
    """Verify username/plaintext password. Returns user dict or None.

    Rows stored under the legacy scheme are verified by reconstructing the
    client-side SHA-256 pre-hash the old frontend used to send, so existing
    accounts keep working with the password their owner already knows --
    no forced reset. A successful legacy or v2 login is opportunistically
    upgraded to the current bcrypt scheme.
    """
    shared = _shared_auth_store()
    if shared is not None:
        return shared.authenticate(username, password)
    conn = require_connection(create_connection())
    try:
        result, err = execute_query(
            conn,
            "SELECT username, password_hash, salt, role, must_change_password, password_scheme "
            "FROM users WHERE username = %s",
            (username,),
        )
        if err:
            raise_storage_error(err, "Authenticate user")
        if not result:
            # Unknown account: spend a real verification so timing doesn't
            # reveal which usernames exist (#205).
            burn_password_check(password)
            return None
        row = result[0]
        stored_hash = row[1]
        salt = row[2]
        role = row[3]
        must_change_password = bool(row[4])
        scheme = row[5] or "legacy"

        if not _verify_password(stored_hash, salt, scheme, password):
            return None

        if scheme != _CURRENT_PASSWORD_SCHEME:
            try:
                _upgrade_password_scheme(username, password, stored_hash, salt, row[5])
            except StorageError:
                # Hash migration is opportunistic, not part of credential
                # verification. A failed upgrade must not reject a valid login.
                logger.warning("Password scheme upgrade deferred after a storage failure")

        return {"username": row[0], "role": role, "must_change_password": must_change_password}
    finally:
        close_resource(conn)


def user_exists(username: str) -> bool:
    conn = require_connection(create_connection())
    try:
        result, err = execute_query(
            conn,
            "SELECT 1 FROM users WHERE username = %s",
            (username,),
        )
        if err:
            raise_storage_error(err, "Check user")
        return bool(result)
    finally:
        close_resource(conn)


def list_users() -> list[dict]:
    """List all users (without password hashes)."""
    conn = require_connection(create_connection())
    try:
        result, err = execute_query(
            conn,
            "SELECT username, role, must_change_password, created_at FROM users ORDER BY created_at",
            None,
        )
        if err:
            raise_storage_error(err, "List users")
        if not result:
            return []
        return [
            {"username": r[0], "role": r[1], "must_change_password": bool(r[2]), "created_at": str(r[3])}
            for r in result
        ]
    finally:
        close_resource(conn)


def delete_user(username: str) -> bool:
    """Delete a user. Returns True on success."""
    shared = _shared_auth_store()
    if shared is not None:
        return shared.delete_account(username)
    conn = require_connection(create_connection())
    try:
        _, err = execute_query(
            conn,
            "DELETE FROM users WHERE username = %s",
            (username,),
        )
        if err:
            raise_storage_error(err, "Delete user")
        return True
    finally:
        close_resource(conn)


def update_role(username: str, role: str) -> bool:
    """Change a user's role. Returns True when the account was updated."""
    if role not in {"admin", "user"}:
        raise ValueError("role must be 'admin' or 'user'")
    shared = _shared_auth_store()
    if shared is not None:
        return shared.update_role(username, role)
    if not user_exists(username):
        return False
    conn = require_connection(create_connection())
    try:
        _, err = execute_query(
            conn,
            "UPDATE users SET role = %s WHERE username = %s",
            (role, username),
        )
        if err:
            raise_storage_error(err, "Update role")
        logger.info(f"Role updated for user '{username}' to '{role}'")
        return True
    finally:
        close_resource(conn)


def has_any_user() -> bool:
    """Check if any user exists in the database.

    Cached once True (see the module-level note above) -- callers on a
    hot path (is_auth_enabled()) skip the DB round trip entirely once at
    least one user has ever been observed to exist.

    Raises StorageUnavailableError when the database is unreachable: the caller
    (auth gate) must fail closed with 503 rather than treat "cannot
    determine" as "no users -> auth disabled", which would leave every
    endpoint unauthenticated during a database outage.
    """
    from database.utils.connection_provider import current_provider
    provider = current_provider()
    cached = provider.users_observed if provider is not None else _any_user_exists_cache
    if cached:
        return True
    conn = require_connection(create_connection())
    try:
        result, err = execute_query(conn, "SELECT 1 FROM users LIMIT 1", None)
        if err:
            raise_storage_error(err, "Check configured users")
        found = bool(result)
        if found:
            _mark_user_exists()
        return found
    finally:
        close_resource(conn)


def update_password(username: str, new_password: str) -> bool:
    """Update a user's password (plaintext) under the current scheme and
    clear any pending forced-change flag. Returns True on success.
    """
    shared = _shared_auth_store()
    if shared is not None:
        return shared.update_password(username, new_password)
    conn = require_connection(create_connection())
    try:
        # bcrypt (v3) embeds its own salt; the salt column stays empty.
        password_hash = _hash_password_bcrypt(new_password)
        _, err = execute_query(
            conn,
            "UPDATE users SET password_hash = %s, salt = %s, must_change_password = FALSE, "
            "password_scheme = %s WHERE username = %s",
            (password_hash, "", _CURRENT_PASSWORD_SCHEME, username),
        )
        if err:
            raise_storage_error(err, "Update password")
        logger.info(f"Password updated for user '{username}'")
        return True
    finally:
        close_resource(conn)

def seed_admin_if_empty(default_password: str = "OpenAN@2026") -> bool:
    """Create default admin user if no users exist.

    The seeded admin is flagged must_change_password so the well-known
    default credential can't be used indefinitely (see #12).
    """
    if has_any_user():
        return False
    return create_user("admin", default_password, "admin", must_change_password=True)
