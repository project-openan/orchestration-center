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

import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from a2a.types import AgentCard
from fastapi import HTTPException

import orchestrate.server.response_utils as response_utils
from orchestrate.server.response_utils import ok, created, error


def _patch_registry_client(monkeypatch, raw_cards=None, list_error=None):
    """Swap AgentRegistryClientFactory for a mock that hands back one fake client.

    Returns the fake client so tests can assert list_exact/close interactions.
    """
    client = AsyncMock(name="registry_client")
    if list_error is not None:
        client.list_exact.side_effect = list_error
    else:
        client.list_exact.return_value = raw_cards or []
    factory_cls = MagicMock(name="AgentRegistryClientFactory")
    factory_cls.return_value.create_from_env.return_value = client
    monkeypatch.setattr(response_utils, "AgentRegistryClientFactory", factory_cls)
    return client


class TestOk:
    def test_returns_standard_envelope(self):
        result = ok(data={"key": "value"})
        assert result["code"] == 200
        assert result["message"] == "success"
        assert result["status"] == "success"
        assert result["data"] == {"key": "value"}

    def test_custom_message(self):
        result = ok(data=[1, 2], message="done")
        assert result["code"] == 200
        assert result["message"] == "done"
        assert result["data"] == [1, 2]

    def test_none_data(self):
        result = ok(data=None)
        assert result["code"] == 200
        assert result["data"] is None

    def test_no_data_argument(self):
        result = ok()
        assert result["code"] == 200
        assert result["data"] is None


class TestCreated:
    def test_returns_201_envelope(self):
        result = created(data={"id": "abc"})
        assert result["code"] == 201
        assert result["message"] == "created"
        assert result["status"] == "success"
        assert result["data"] == {"id": "abc"}

    def test_custom_message(self):
        result = created(data=None, message="workflow saved")
        assert result["code"] == 201
        assert result["message"] == "workflow saved"


class TestError:
    def test_returns_error_envelope_with_data(self):
        result = error(409, "conflict", {"hint": "retry"})
        assert result == {"code": 409, "message": "conflict", "status": "error", "data": {"hint": "retry"}}

    def test_defaults_data_to_none(self):
        assert error(400, "bad request")["data"] is None


class TestGetAgentCards:
    def test_raw_lookup_rejects_a_malformed_catalogue_envelope(self, monkeypatch):
        client = _patch_registry_client(monkeypatch, raw_cards={"name": "Not a list"})

        with pytest.raises(HTTPException) as raised:
            asyncio.run(response_utils.get_raw_agent_cards())

        assert raised.value.status_code == 503
        assert "catalogue must be a list" in str(raised.value.__cause__)
        client.close.assert_awaited_once()

    def test_decoded_catalogue_reports_invalid_card_after_closing_client(self, monkeypatch):
        raw = [{"name": "Invalid Worker", "capabilities": "invalid protobuf"}]
        client = _patch_registry_client(monkeypatch, raw_cards=raw)

        with pytest.raises(HTTPException) as raised:
            asyncio.run(response_utils.get_agent_cards())

        assert raised.value.status_code == 503
        assert raised.value.detail == "Agent registry unavailable"
        client.close.assert_awaited_once()

    def test_returns_normalized_cards_and_closes_client(self, monkeypatch):
        raw = [
            {"name": "Host Agent", "version": "1.0.0"},
            {"name": "Worker Agent", "version": "2.1.0"},
        ]
        client = _patch_registry_client(monkeypatch, raw_cards=raw)

        cards = asyncio.run(response_utils.get_agent_cards())

        assert [card.name for card in cards] == ["Host Agent", "Worker Agent"]
        assert all(isinstance(card, AgentCard) for card in cards)
        client.list_exact.assert_awaited_once()
        client.close.assert_awaited_once()

    def test_empty_registry_raises_404_and_still_closes_client(self, monkeypatch):
        client = _patch_registry_client(monkeypatch, raw_cards=[])

        with pytest.raises(HTTPException) as raised:
            asyncio.run(response_utils.get_agent_cards())

        assert raised.value.status_code == 404
        assert raised.value.detail == "No available agents found"
        client.close.assert_awaited_once()

    def test_registry_failure_raises_503_with_original_cause(self, monkeypatch):
        client = _patch_registry_client(monkeypatch, list_error=ConnectionError("registry down"))

        with pytest.raises(HTTPException) as raised:
            asyncio.run(response_utils.get_agent_cards())

        assert raised.value.status_code == 503
        assert raised.value.detail == "Agent registry unavailable"
        assert isinstance(raised.value.__cause__, ConnectionError)
        client.close.assert_awaited_once()

    def test_http_exception_passes_through_unwrapped(self, monkeypatch):
        original = HTTPException(status_code=409, detail="registry conflict")
        client = _patch_registry_client(monkeypatch, list_error=original)

        with pytest.raises(HTTPException) as raised:
            asyncio.run(response_utils.get_agent_cards())

        assert raised.value is original
        client.close.assert_awaited_once()
