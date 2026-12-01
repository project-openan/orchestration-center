# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0

"""Offline tests for AgentCard loading and security declaration compatibility."""

import copy
import json
from pathlib import Path

import pytest

from orchestrate.agentcard_loader import AgentCardLoader, _normalize_agent_dict


def _sample_card():
    sample_file = (
        Path(__file__).resolve().parents[1]
        / "samples"
        / "agentcard"
        / "instances"
        / "spn_agent_card_city1.json"
    )
    return json.loads(sample_file.read_text(encoding="utf-8"))[0]


def test_normalization_supports_flat_bearer_and_api_key_without_mutating_source():
    card = _sample_card()
    card["securitySchemes"] = {
        "bearerAuth": {
            "scheme": "Bearer",
            "bearerFormat": "JWT",
            "description": "access token",
        },
        "apiKeyAuth": {
            "type": "apiKey",
            "in": "header",
            "name": "X-Custom-Key",
        },
    }
    card["securityRequirements"] = [{"schemes": ["bearerAuth", "apiKeyAuth"]}]
    original = copy.deepcopy(card)

    normalized = _normalize_agent_dict(card)

    assert card == original
    assert normalized["securitySchemes"]["bearerAuth"] == {
        "httpAuthSecurityScheme": {
            "scheme": "Bearer",
            "bearerFormat": "JWT",
            "description": "access token",
        }
    }
    assert normalized["securitySchemes"]["apiKeyAuth"] == {
        "apiKeySecurityScheme": {
            "location": "header",
            "name": "X-Custom-Key",
        }
    }
    assert normalized["securityRequirements"] == [
        {"schemes": {"bearerAuth": {}, "apiKeyAuth": {}}}
    ]


def test_missing_security_requirements_are_derived_from_schemes():
    card = _sample_card()
    del card["securityRequirements"]

    normalized = _normalize_agent_dict(card)

    assert "securityRequirements" not in card
    assert normalized["securityRequirements"] == [
        {"schemes": {"bearerAuth": {}}}
    ]


def test_loader_preserves_raw_card_and_parses_normalized_security(tmp_path):
    card = _sample_card()
    card["securitySchemes"] = {"bearerAuth": {"scheme": "Bearer"}}
    card["securityRequirements"] = [{"schemes": ["bearerAuth"]}]
    (tmp_path / "card.json").write_text(
        json.dumps({"agents": [card]}), encoding="utf-8"
    )
    loader = AgentCardLoader(tmp_path)

    raw = loader.get_raw_agent_dicts()
    parsed = loader.get_all_agent_cards()

    assert raw == [card]
    assert raw[0]["securitySchemes"]["bearerAuth"] == {"scheme": "Bearer"}
    assert len(parsed) == 1
    assert parsed[0].name == card["name"]
    assert parsed[0].security_schemes["bearerAuth"].http_auth_security_scheme.scheme == "Bearer"
    assert "bearerAuth" in parsed[0].security_requirements[0].schemes


def test_loader_skips_invalid_file_and_keeps_valid_cards(tmp_path):
    (tmp_path / "bad.json").write_text("{broken", encoding="utf-8")
    (tmp_path / "valid.json").write_text(
        json.dumps([_sample_card()]), encoding="utf-8"
    )

    cards = AgentCardLoader(tmp_path).get_all_agent_cards()

    assert [card.name for card in cards] == ["SPN Domain Agent City1"]


def test_loader_rejects_directory_without_agent_definitions(tmp_path):
    (tmp_path / "empty.yaml").write_text("agents: []\n", encoding="utf-8")

    with pytest.raises(ValueError, match="No agent card definitions found"):
        AgentCardLoader(tmp_path).get_raw_agent_dicts()


# ===========================================================================
# Normalization edge cases and loader error contracts for foreign card files.
# ===========================================================================

from orchestrate.agentcard_loader import (  # noqa: E402
    _normalize_security_requirements,
    _normalize_security_schemes,
)


class TestNormalizeSecuritySchemes:
    def test_missing_or_non_dict_schemes_collapse_to_empty_mapping(self):
        assert _normalize_security_schemes(None) == {}
        assert _normalize_security_schemes("") == {}
        assert _normalize_security_schemes("opaque") == "opaque"

    def test_non_dict_scheme_entries_pass_through(self):
        assert _normalize_security_schemes({"legacy": "opaque"}) == {"legacy": "opaque"}

    def test_api_key_scheme_keeps_location_name_and_description(self):
        normalized = _normalize_security_schemes({
            "apiKeyAuth": {
                "type": "apiKey",
                "in": "header",
                "name": "X-Key",
                "description": "tenant key",
            },
        })
        assert normalized == {"apiKeyAuth": {"apiKeySecurityScheme": {
            "location": "header", "name": "X-Key", "description": "tenant key",
        }}}

    def test_unrecognized_scheme_dicts_pass_through_unchanged(self):
        scheme = {"type": "openIdConnect", "openIdConnectSecurityScheme": {"url": "x"}}
        assert _normalize_security_schemes({"oidc": scheme}) == {"oidc": scheme}


class TestNormalizeSecurityRequirements:
    def test_non_list_requirements_collapse_to_empty_list(self):
        assert _normalize_security_requirements(None) == []
        assert _normalize_security_requirements("all") == []

    def test_non_dict_entries_are_dropped(self):
        assert _normalize_security_requirements(["bearerAuth"]) == []

    def test_requirements_without_scheme_lists_pass_through(self):
        requirement = {"schemes": "bearerAuth"}
        assert _normalize_security_requirements([requirement]) == [requirement]


class TestLoaderFileContracts:
    def test_missing_cards_directory_is_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="Agent cards directory not found"):
            AgentCardLoader(tmp_path / "does-not-exist")

    def test_empty_config_files_are_skipped(self, tmp_path):
        (tmp_path / "empty.json").write_text("null", encoding="utf-8")
        (tmp_path / "card.json").write_text(json.dumps([_sample_card()]), encoding="utf-8")

        cards = AgentCardLoader(tmp_path).get_all_agent_cards()

        assert [card.name for card in cards] == ["SPN Domain Agent City1"]

    def test_agents_field_must_be_a_list(self, tmp_path):
        (tmp_path / "card.json").write_text(
            json.dumps({"agents": {"name": "not-a-list"}}), encoding="utf-8")

        with pytest.raises(ValueError, match="'agents' field must be a list"):
            AgentCardLoader(tmp_path)._load_card_file(tmp_path / "card.json")

    def test_documents_without_an_agents_key_are_skipped(self, tmp_path):
        (tmp_path / "notes.yaml").write_text("topology: mesh\n", encoding="utf-8")

        assert AgentCardLoader(tmp_path)._load_card_file(tmp_path / "notes.yaml") == []

    def test_unparsable_cards_are_skipped_with_valid_cards_kept(self, tmp_path):
        broken = _sample_card()
        broken["skills"] = "not-a-list"  # fails the protobuf AgentCard parse
        (tmp_path / "broken.json").write_text(json.dumps([broken]), encoding="utf-8")
        (tmp_path / "valid.json").write_text(json.dumps([_sample_card()]), encoding="utf-8")

        cards = AgentCardLoader(tmp_path).get_all_agent_cards()

        assert [card.name for card in cards] == ["SPN Domain Agent City1"]

    def test_directory_with_only_broken_cards_is_rejected(self, tmp_path):
        (tmp_path / "broken.json").write_text("{broken", encoding="utf-8")

        with pytest.raises(ValueError, match="No agent card definitions found"):
            AgentCardLoader(tmp_path).get_all_agent_cards()

    def test_raw_dict_loading_survives_broken_files(self, tmp_path):
        (tmp_path / "broken.json").write_text("{broken", encoding="utf-8")
        (tmp_path / "valid.json").write_text(json.dumps([_sample_card()]), encoding="utf-8")

        raw = AgentCardLoader(tmp_path).get_raw_agent_dicts()

        assert raw == [_sample_card()]
