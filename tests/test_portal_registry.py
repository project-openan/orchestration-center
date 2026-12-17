# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Only permitted operations can use the center's registry credential."""

import httpx
import pytest
from fastapi.testclient import TestClient

from orchestrate.registry_client.client import AgentRegistryClient
from orchestrate.server import auth
from orchestrate.server.frontend_support_server import app

BASE = "/rest/v1/orchestrate/registry/"


@pytest.fixture
def registry(monkeypatch, account_session):
    seen = []
    monkeypatch.setenv("REGISTRY_ACCESS_TOKEN", "fixture-registry-only")

    def handle(request):
        seen.append(request)
        if request.method == "POST" and request.url.path.endswith("/agent-cards"):
            return httpx.Response(201, json={"results": [{"status": "registered"}]})
        if request.url.path.endswith("/stream"):
            return httpx.Response(200, text="data: ready\n\n", headers={"Content-Type": "text/event-stream"})
        if request.url.path.endswith("/manage"):
            return httpx.Response(403, json={"detail": "not authorized"})
        if request.url.path.endswith("/keys"):
            return httpx.Response(302, headers={"Location": "https://other.invalid/"})
        return httpx.Response(200, json={"items": []}, headers={"Set-Cookie": "upstream=secret"})

    async def connect(self):
        self._client = httpx.AsyncClient(headers=self.headers, transport=httpx.MockTransport(handle))
        return self._client

    monkeypatch.setattr(AgentRegistryClient, "_get_client", connect)
    with TestClient(app) as client:
        yield seen, client, account_session["Authorization"].split()[1]


def test_registry_session_and_upstream_credentials(registry):
    seen, client, token = registry
    assert client.get(BASE + "agent-cards").status_code == 401
    assert not seen
    client.cookies.set("session_token", token)
    res = client.get(BASE + "agent-cards?name=Site%20A")
    assert res.status_code == 200
    assert "set-cookie" not in res.headers and "fixture-registry-only" not in res.text
    assert seen[0].headers["authorization"] == "Bearer fixture-registry-only"
    assert "cookie" not in seen[0].headers
    assert seen[0].url.path == "/rest/v1/registry-center/agent-cards"
    assert seen[0].url.params["name"] == "Site A"
    assert client.get(BASE + "agent-cards/manage").status_code == 403
    assert client.get(BASE + "keys").status_code == 502
    assert client.get(BASE + "agents/health/stream").text == "data: ready\n\n"
    assert client.post(BASE + "agent-cards/team/Site%20A/publish", json={"remark": "ok"}).is_success
    assert seen[-1].url.path.endswith("/team/Site A/publish")
    assert seen[-1].method == "POST"
    assert client.post(BASE + "agent-cards/team/name/publish", content="x").status_code == 415
    assert client.post(BASE + "agent-cards/team/name/publish", json={},
                       headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_registry_user_cannot_borrow_admin_permissions(registry):
    seen, client, _ = registry
    token, _ = auth.get_session_store().create("reader", "user")
    client.cookies.set("session_token", token)
    assert client.get(BASE + "agent-cards/team/agent").status_code == 200
    for path in ("agent-cards/manage", "operation-logs", "agents/health", "agents/health/stream"):
        assert client.get(BASE + path).status_code == 403
    assert client.post(BASE + "agent-cards/team/agent/publish", json={}).status_code == 403
    for path in ("subscriptions", "integration/v1/oauth2/token", "agent-cards/%2e%2e/agent",
                 "agent-cards/a%5Cb/agent", "agent-cards/a%252Fb/agent", "agent-cards/a%2Fb/agent"):
        assert client.get(BASE + path).status_code == 404
    assert len(seen) == 1
    auth.get_session_store().revoke(token)
    assert client.get(BASE + "agent-cards").status_code == 401


def test_portal_registration_is_admin_only_and_preserves_the_layer(registry):
    seen, client, admin = registry
    endpoint = BASE + "agent-cards"
    payload = {"agentCards": [{"layer": "network", "agentCard": {"name": "sample"}}]}
    assert client.post(endpoint, json=payload).status_code == 401
    reader, _ = auth.get_session_store().create("reader", "user")
    client.cookies.set("session_token", reader)
    assert client.post(endpoint, json=payload).status_code == 403
    client.cookies.set("session_token", admin)
    assert client.post(endpoint, json=payload, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.post(endpoint, content="invalid").status_code == 415
    assert client.post(endpoint + "/team/name", json=payload).status_code == 404
    assert not seen
    result = client.post(endpoint, json=payload)
    assert result.status_code == 201
    assert result.json()["results"][0]["status"] == "registered"
    assert len(seen) == 1
    assert seen[0].url.path == "/rest/v1/registry-center/agent-cards"
    assert seen[0].content == result.request.content
    assert "cookie" not in seen[0].headers


@pytest.mark.parametrize("action", ["publish", "unpublish", "reject", "deprecate"])
def test_review_actions_require_admin_and_exact_card_path(registry, action):
    seen, client, admin = registry
    endpoint = BASE + "agent-cards/team/site/" + action
    reader, _ = auth.get_session_store().create("reader", "user")
    client.cookies.set("session_token", reader)
    assert client.post(endpoint, json={}).status_code == 403
    client.cookies.set("session_token", admin)
    assert client.post(endpoint + "/other", json={}).status_code == 404
    assert not seen
    assert client.post(endpoint, json={"remark": "review"}).is_success
    assert seen[0].url.path.endswith("/team/site/" + action)
