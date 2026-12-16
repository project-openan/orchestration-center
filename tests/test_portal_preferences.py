# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: Apache-2.0

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from orchestrate.persistence.documents import FileDocuments
from orchestrate.server import auth, frontend_support_server as server

URL = "/rest/v1/orchestrate/auth/plugins"


@pytest.fixture
def portal(tmp_path, account_session, monkeypatch):
    context = SimpleNamespace(documents=FileDocuments(tmp_path), has_users=False)
    monkeypatch.setattr("orchestrate.server.plugin_preferences.current_context", lambda: context)
    with TestClient(server.app, headers=account_session) as client:
        yield client


def test_preferences_follow_identity_and_distinguish_empty_from_absent(portal):
    empty = {"disabled_plugins": [], "stored": False}
    assert portal.get(URL).json()["data"] == empty
    body = {"disabled_plugins": ["execution-center", "virtual-showroom"]}
    assert portal.put(URL, json=body).json()["data"] == dict(body, stored=True)
    store = auth.get_session_store()
    for name, expected in (("other", empty), ("fixture-admin", dict(body, stored=True))):
        token, _ = store.create(name, "admin")
        assert portal.get(URL, headers={"Authorization": f"Bearer {token}"}).json()["data"] == expected
    assert portal.put(URL, json={"disabled_plugins": []}).status_code == 200
    assert portal.get(URL).json()["data"] == dict(empty, stored=True)
    portal.headers.clear()
    assert portal.get(URL).status_code == 401
    assert portal.put(URL, json=body).status_code == 401


@pytest.mark.parametrize("ids", [["../test"], ["a", "a"], [1], ["x" * 129], ["a"] * 257])
def test_invalid_preferences_are_not_saved(portal, ids):
    assert portal.put(URL, json={"disabled_plugins": ids}).status_code == 422
    assert not portal.get(URL).json()["data"]["stored"]
