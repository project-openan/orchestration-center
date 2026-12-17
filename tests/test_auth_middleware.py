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

"""Regression coverage for #16: the base _SessionStore and auth_middleware
behavior had no direct tests -- only higher-level features built on top of
them (admin gate, forced password change, server-side hashing) were tested,
each exercising just the slice of this surface it needed.
"""

import time
from types import SimpleNamespace

import pytest
from fastapi import Request
from fastapi.responses import PlainTextResponse

from orchestrate.server import auth as auth_module
from orchestrate.server.auth import _SessionStore, auth_middleware, _PUBLIC_AUTH_PATHS


def _make_request(path, token=None, method="GET", as_cookie=False, extra_headers=None):
    headers = [(k.lower().encode(), v.encode()) for k, v in (extra_headers or {}).items()]
    if token:
        if as_cookie:
            headers.append((b"cookie", f"session_token={token}".encode()))
        else:
            headers.append((b"authorization", f"Bearer {token}".encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "headers": headers,
        "query_string": b"",
    }
    return Request(scope)


async def _call_next(request):
    return PlainTextResponse("ok")


class TestSessionStoreLifecycle:
    def test_create_returns_unique_tokens(self):
        store = _SessionStore()
        token1, _ = store.create("alice")
        token2, _ = store.create("alice")
        assert token1 != token2

    def test_validate_true_for_fresh_token(self):
        store = _SessionStore()
        token, _ = store.create("alice")
        assert store.validate(token) is True

    def test_validate_false_for_unknown_token(self):
        store = _SessionStore()
        assert store.validate("does-not-exist") is False

    def test_validate_false_for_empty_token(self):
        store = _SessionStore()
        assert store.validate("") is False
        assert store.validate(None) is False

    def test_validate_false_and_evicts_expired_token(self):
        store = _SessionStore()
        token, _ = store.create("alice")
        username, role, _ = store._tokens[token]
        store._tokens[token] = (username, role, time.time() - 1)
        assert store.validate(token) is False
        assert token not in store._tokens

    def test_get_username_returns_username_for_valid_token(self):
        store = _SessionStore()
        token, _ = store.create("alice")
        assert store.get_username(token) == "alice"

    def test_get_username_none_for_unknown_token(self):
        store = _SessionStore()
        assert store.get_username("does-not-exist") is None

    def test_get_username_none_for_empty_token(self):
        store = _SessionStore()
        assert store.get_username("") is None

    def test_revoke_removes_the_token(self):
        store = _SessionStore()
        token, _ = store.create("alice")
        store.revoke(token)
        assert store.validate(token) is False
        assert store.get_username(token) is None

    def test_revoke_unknown_token_is_a_no_op(self):
        store = _SessionStore()
        store.revoke("does-not-exist")  # must not raise


class TestPublicAuthPaths:
    def test_login_check_register_are_public(self):
        assert _PUBLIC_AUTH_PATHS == {
            "/rest/v1/orchestrate/auth/login",
            "/rest/v1/orchestrate/auth/check",
            "/rest/v1/orchestrate/auth/register",
        }


@pytest.mark.anyio
class TestAuthMiddleware:
    @pytest.mark.parametrize("path", ["/rest/v1/orchestrate/workflows", "/psops", "/api/v1/executions"])
    async def test_cors_preflight_is_anonymous(self, monkeypatch, path):
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        request = _make_request(path, method="OPTIONS", extra_headers={
            "Origin": "https://portal.example", "Access-Control-Request-Method": "POST"})
        response = await auth_middleware(request, _call_next)
        assert response.status_code == 200

    @pytest.mark.parametrize("headers", [
        {},
        {"Origin": "https://portal.example"},
        {"Access-Control-Request-Method": "GET"},
    ], ids=["bare", "origin-only", "acrm-only"])
    async def test_non_preflight_options_requires_login(self, monkeypatch, headers):
        """#204: a plain OPTIONS must not reach the router unauthenticated."""
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        request = _make_request("/rest/v1/orchestrate/execute", method="OPTIONS", extra_headers=headers)
        response = await auth_middleware(request, _call_next)
        assert response.status_code == 401

    async def test_non_preflight_options_on_external_api_requires_auth(self, monkeypatch):
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        monkeypatch.setattr(auth_module, "get_conf", lambda: {"enable_https": "false"})
        monkeypatch.setenv("ORCH_API_TOKEN", "test-only-machine-token-at-least-32-bytes")
        request = _make_request("/api/v1/orchestrate/sop", method="OPTIONS")
        response = await auth_middleware(request, _call_next)
        assert response.status_code == 401

    async def test_external_api_requires_machine_auth(self, monkeypatch):
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        request = _make_request("/api/v1/orchestrate/sop")
        monkeypatch.setattr(auth_module, "get_conf", lambda: {"enable_https": "false"})
        monkeypatch.setenv("ORCH_API_TOKEN", "test-only-machine-token-at-least-32-bytes")
        response = await auth_middleware(request, _call_next)
        assert response.status_code == 401

    @pytest.mark.parametrize("ip", ["127.0.0.1", "0.0.0.0"])
    async def test_unconfigured_auth_fails_closed_even_with_removed_dev_flag(self, monkeypatch, ip):
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: False)
        monkeypatch.setattr(auth_module, "get_conf",
                            lambda: {"ip": ip, "security.dev_insecure_mode": "true"})
        request = _make_request("/rest/v1/orchestrate/workflows")
        response = await auth_middleware(request, _call_next)
        assert response.status_code == 503

    @pytest.mark.parametrize("path", sorted(_PUBLIC_AUTH_PATHS))
    async def test_public_auth_paths_bypass_without_a_token(self, monkeypatch, path):
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        request = _make_request(path)
        response = await auth_middleware(request, _call_next)
        assert response.status_code == 200

    async def test_missing_token_on_protected_path_is_401(self, monkeypatch):
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        request = _make_request("/rest/v1/orchestrate/workflows")
        response = await auth_middleware(request, _call_next)
        assert response.status_code == 401

    async def test_guest_mode_allows_anonymous_get_as_guest(self, monkeypatch):
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        monkeypatch.setattr(auth_module, "get_conf",
                            lambda: {"enable_https": "false", "auth.guest.allowed": "true"})
        request = _make_request("/rest/v1/orchestrate/workflows")
        response = await auth_middleware(request, _call_next)
        assert response.status_code == 200
        assert request.state.user_identity == auth_module.GUEST_IDENTITY

    @pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
    async def test_guest_mode_still_requires_login_for_writes(self, monkeypatch, method):
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        monkeypatch.setattr(auth_module, "get_conf",
                            lambda: {"enable_https": "false", "auth.guest.allowed": "true"})
        request = _make_request("/rest/v1/orchestrate/workflows", method=method)
        response = await auth_middleware(request, _call_next)
        assert response.status_code == 401

    @pytest.mark.parametrize("path", ["/rest/v1/orchestrate/execute", "/rest/v1/orchestrate/dispatch"])
    async def test_guest_mode_never_allows_action_get_routes(self, monkeypatch, path):
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        monkeypatch.setattr(auth_module, "get_conf",
                            lambda: {"enable_https": "false", "auth.guest.allowed": "true"})
        response = await auth_middleware(_make_request(path), _call_next)
        assert response.status_code == 401

    async def test_guest_mode_does_not_downgrade_invalid_token(self, monkeypatch):
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        monkeypatch.setattr(auth_module, "get_conf",
                            lambda: {"enable_https": "false", "auth.guest.allowed": "true"})
        request = _make_request("/rest/v1/orchestrate/workflows", token="not-a-real-token")
        response = await auth_middleware(request, _call_next)
        assert response.status_code == 401

    async def test_guest_mode_does_not_open_external_api_or_default_mode(self, monkeypatch):
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        monkeypatch.setattr(auth_module, "get_conf",
                            lambda: {"enable_https": "false", "auth.guest.allowed": "true"})
        assert (await auth_middleware(_make_request("/api/v1/no-such-route"), _call_next)).status_code == 401
        monkeypatch.setattr(auth_module, "get_conf", lambda: {"enable_https": "false"})
        assert (await auth_middleware(_make_request("/rest/v1/orchestrate/workflows"), _call_next)).status_code == 401

    async def test_invalid_token_on_protected_path_is_401(self, monkeypatch):
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        request = _make_request("/rest/v1/orchestrate/workflows", token="not-a-real-token")
        response = await auth_middleware(request, _call_next)
        assert response.status_code == 401

    async def test_valid_token_on_protected_path_passes_through(self, monkeypatch):
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        store = auth_module.get_session_store()
        token, _ = store.create("alice")
        try:
            request = _make_request("/rest/v1/orchestrate/workflows", token=token)
            response = await auth_middleware(request, _call_next)
            assert response.status_code == 200
        finally:
            store.revoke(token)

    async def test_valid_token_via_cookie_passes_through(self, monkeypatch):
        """The session cookie is the primary path -- EventSource sends it
        automatically without needing a header or URL param."""
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        store = auth_module.get_session_store()
        token, _ = store.create("alice")
        try:
            request = _make_request("/rest/v1/orchestrate/workflows", token=token, as_cookie=True)
            response = await auth_middleware(request, _call_next)
            assert response.status_code == 200
        finally:
            store.revoke(token)

    async def test_query_param_token_no_longer_accepted(self, monkeypatch):
        """?access_token=... is the pre-migration scheme this replaces (see
        #39) -- it must not be honored anymore."""
        monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
        store = auth_module.get_session_store()
        token, _ = store.create("alice")
        try:
            scope = {
                "type": "http", "method": "GET",
                "path": "/rest/v1/orchestrate/workflows", "headers": [],
                "query_string": f"access_token={token}".encode(),
            }
            response = await auth_middleware(Request(scope), _call_next)
            assert response.status_code == 401
        finally:
            store.revoke(token)


# ===========================================================================
# Error-contract tests: storage outages must map to 503, never to "auth
# disabled"; cookie policy and SQL session bindings are explicit contracts.
# ===========================================================================

from fastapi import HTTPException  # noqa: E402
from orchestrate.persistence.errors import StorageError  # noqa: E402
from starlette.responses import Response  # noqa: E402


def _raise(exc):
    return lambda *args, **kwargs: (_ for _ in ()).throw(exc)


class _FakeSqlSessionStore:
    """Shape-compatible stand-in for orchestrate.server.sql_sessions store."""

    def __init__(self):
        self.calls = []

    def create(self, username, role, credential_snapshot=None):
        self.calls.append(("create", username, role, credential_snapshot))
        return "sql-token"

    def subject_authorized(self, subject_id, role):
        self.calls.append(("subject_authorized", subject_id, role))
        return subject_id == "admin" and role == "admin"

    def requires_password_change(self, username):
        self.calls.append(("requires_password_change", username))
        if username == "broken-user":
            raise StorageError("user table unreachable")
        return username == "pending-user"


class TestSessionCookiePolicy:
    def _cookie(self, response):
        return dict(response.raw_headers)[b"set-cookie"]

    def test_secure_cookie_follows_https_config_when_request_missing(self, monkeypatch):
        monkeypatch.setattr(auth_module, "get_conf", lambda: {"enable_https": "true"})
        response = Response()

        auth_module.set_session_cookie(response, "tok", 600, request=None)

        cookie = self._cookie(response)
        assert cookie.startswith(b"session_token=tok;")
        assert b"secure" in cookie.lower()
        assert b"httponly" in cookie.lower()

    def test_insecure_cookie_when_https_disabled(self, monkeypatch):
        monkeypatch.setattr(auth_module, "get_conf", lambda: {"enable_https": "false"})
        response = Response()

        auth_module.set_session_cookie(response, "tok", 600, request=None)

        assert b"secure" not in self._cookie(response).lower()

    def test_invalid_public_scheme_is_rejected(self, monkeypatch):
        monkeypatch.setattr(auth_module, "get_conf", lambda: {"public_scheme": "ftp"})

        with pytest.raises(ValueError, match="public_scheme must be http or https"):
            auth_module.set_session_cookie(Response(), "tok", 600, request=None)


class TestSessionStoreInternals:
    def test_get_role_none_for_empty_token(self):
        store = _SessionStore()
        assert store.get_role("") is None
        assert store.get_role(None) is None

    def test_get_role_returns_stamped_role(self):
        store = _SessionStore()
        token, _ = store.create("alice", "admin")
        assert store.get_role(token) == "admin"

    def test_create_evicts_expired_tokens(self):
        store = _SessionStore()
        stale_token, _ = store.create("stale-user")
        username, role, _ = store._tokens[stale_token]
        store._tokens[stale_token] = (username, role, time.time() - 1)

        fresh_token, _ = store.create("fresh-user")

        assert stale_token not in store._tokens
        assert fresh_token in store._tokens


class TestSqlSessionBinding:
    def test_create_account_session_passes_credential_snapshot(self, monkeypatch):
        monkeypatch.setattr(
            "orchestrate.server.sql_sessions.SqlSessionStore", _FakeSqlSessionStore
        )
        store = _FakeSqlSessionStore()

        token = auth_module.create_account_session(
            store,
            {"username": "u1", "role": "admin", "_auth_snapshot": "snap-1"},
            revision=3,
        )

        assert token == "sql-token"
        assert store.calls == [("create", "u1", "admin", "snap-1")]

    def test_validate_job_identity_delegates_to_sql_store(self, monkeypatch):
        monkeypatch.setattr(
            "orchestrate.server.sql_sessions.SqlSessionStore", _FakeSqlSessionStore
        )
        store = _FakeSqlSessionStore()
        monkeypatch.setattr(auth_module, "get_session_store", lambda: store)

        assert auth_module.validate_job_identity("admin", "admin") is True
        assert auth_module.validate_job_identity("user", "admin") is False
        assert ("subject_authorized", "admin", "admin") in store.calls

    def test_validate_job_identity_file_mode_requires_admin_auth(self, monkeypatch):
        monkeypatch.setattr(
            auth_module,
            "current_context",
            lambda: SimpleNamespace(mode="file", has_users=False),
        )
        monkeypatch.setattr(
            auth_module, "get_conf", lambda: {"access_password": "configured"}
        )

        assert auth_module.validate_job_identity("admin", "admin") is True
        assert auth_module.validate_job_identity("admin", "user") is False

        monkeypatch.setattr(auth_module, "get_conf", lambda: {"access_password": ""})
        assert auth_module.validate_job_identity("admin", "admin") is False

    def test_username_must_change_password_reads_sql_store(self, monkeypatch):
        monkeypatch.setattr(
            "orchestrate.server.sql_sessions.SqlSessionStore", _FakeSqlSessionStore
        )
        store = _FakeSqlSessionStore()
        monkeypatch.setattr(auth_module, "get_session_store", lambda: store)

        assert auth_module.username_must_change_password("pending-user") is True
        assert auth_module.username_must_change_password("alice") is False

    def test_username_must_change_password_maps_storage_outage(self, monkeypatch):
        monkeypatch.setattr(
            "orchestrate.server.sql_sessions.SqlSessionStore", _FakeSqlSessionStore
        )
        store = _FakeSqlSessionStore()
        monkeypatch.setattr(auth_module, "get_session_store", lambda: store)
        monkeypatch.setattr(
            auth_module,
            "storage_http_exception",
            lambda exc: HTTPException(503, "Storage backend unavailable"),
        )

        with pytest.raises(HTTPException) as exc_info:
            auth_module.username_must_change_password("broken-user")

        assert exc_info.value.status_code == 503


class TestFailClosedContracts:
    def test_require_user_authentication_maps_storage_outage(self, monkeypatch):
        monkeypatch.setattr(
            auth_module, "is_auth_enabled", _raise(StorageError("db down"))
        )
        monkeypatch.setattr(
            auth_module,
            "storage_http_exception",
            lambda exc: HTTPException(503, "Storage backend unavailable"),
        )

        with pytest.raises(HTTPException) as exc_info:
            auth_module.require_user_authentication()

        assert exc_info.value.status_code == 503

    def test_require_session_identity_maps_storage_outage(self, monkeypatch):
        request = _make_request("/rest/v1/orchestrate/workflows", token="tok")
        monkeypatch.setattr(
            auth_module, "get_session_store", _raise(StorageError("db down"))
        )
        monkeypatch.setattr(
            auth_module,
            "storage_http_exception",
            lambda exc: HTTPException(503, "Storage backend unavailable"),
        )

        with pytest.raises(HTTPException) as exc_info:
            auth_module.require_session_identity(request)

        assert exc_info.value.status_code == 503

    def test_require_session_identity_rejects_unknown_role(self, monkeypatch):
        store = _SessionStore()
        token, _ = store.create("mallory", "guest")
        request = _make_request("/rest/v1/orchestrate/workflows", token=token)
        monkeypatch.setattr(auth_module, "get_session_store", lambda: store)

        with pytest.raises(HTTPException) as exc_info:
            auth_module.require_session_identity(request)

        assert exc_info.value.status_code == 403

    def test_require_admin_fails_closed_when_backend_unreachable(self, monkeypatch):
        request = _make_request("/rest/v1/orchestrate/admin/workflows")
        monkeypatch.setattr(
            auth_module, "is_auth_enabled", _raise(RuntimeError("db down"))
        )

        with pytest.raises(HTTPException) as exc_info:
            auth_module.require_admin(request)

        assert exc_info.value.status_code == 503

    def test_require_admin_maps_storage_outage(self, monkeypatch):
        request = _make_request("/rest/v1/orchestrate/admin/workflows")
        monkeypatch.setattr(
            auth_module, "is_auth_enabled", _raise(StorageError("db down"))
        )
        monkeypatch.setattr(
            auth_module,
            "storage_http_exception",
            lambda exc: HTTPException(503, "Storage backend unavailable"),
        )

        with pytest.raises(HTTPException) as exc_info:
            auth_module.require_admin(request)

        assert exc_info.value.status_code == 503

    @pytest.mark.parametrize("storage_failure", [RuntimeError("db down"), StorageError("db down")])
    def test_require_admin_when_authenticated_fails_closed(
        self, monkeypatch, storage_failure
    ):
        request = _make_request("/rest/v1/orchestrate/solution-packages")
        monkeypatch.setattr(
            auth_module, "is_auth_enabled", _raise(storage_failure)
        )
        monkeypatch.setattr(
            auth_module,
            "storage_http_exception",
            lambda exc: HTTPException(503, "Storage backend unavailable"),
        )

        with pytest.raises(HTTPException) as exc_info:
            auth_module.require_admin_when_authenticated(request)

        assert exc_info.value.status_code == 503

    @pytest.mark.anyio
    async def test_middleware_maps_storage_outage_to_503(self, monkeypatch):
        request = _make_request("/rest/v1/orchestrate/workflows")
        monkeypatch.setattr(
            auth_module, "is_auth_enabled", _raise(StorageError("db down"))
        )
        monkeypatch.setattr(
            auth_module,
            "storage_http_exception",
            lambda exc: HTTPException(503, "Storage backend unavailable"),
        )

        response = await auth_middleware(request, _call_next)

        assert response.status_code == 503
