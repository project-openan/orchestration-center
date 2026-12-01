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
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from a2a.types import AgentCard, AgentInterface, AgentProvider
from google.protobuf.json_format import MessageToDict

from samples.start_agents_server import (
    _agent_card_to_dict,
    _is_agent_card_changed,
    _override_advertised_host,
    _warn_if_chat_llm_unconfigured,
    main,
    pre_insert_psop,
    register_or_update_agent,
    start_server,
)
from samples.spn_host_agent.auth import SampleFixedCredentialAuth


def _card(*urls):
    return AgentCard(
        name="test-agent",
        supported_interfaces=[AgentInterface(url=url) for url in urls],
    )


def _full_card(name="test-agent", org="org-1", url="http://127.0.0.1:8899/a2a/v1"):
    return AgentCard(
        name=name,
        supported_interfaces=[AgentInterface(url=url)],
        provider=AgentProvider(organization=org),
    )


class TestOverrideAdvertisedHost:
    def test_rewrites_host_keeps_port(self):
        card = _card("http://127.0.0.1:8899/a2a/v1")
        _override_advertised_host(card, "sample-agents")
        assert card.supported_interfaces[0].url == "http://sample-agents:8899/a2a/v1"

    def test_rewrites_host_without_port(self):
        card = _card("http://127.0.0.1/a2a/v1")
        _override_advertised_host(card, "sample-agents")
        assert card.supported_interfaces[0].url == "http://sample-agents/a2a/v1"

    def test_preserves_scheme_path_and_query(self):
        card = _card("https://127.0.0.1:26335/rest/plat/smapp/v1/oauth/token?x=1")
        _override_advertised_host(card, "sample-agents")
        iface = card.supported_interfaces[0]
        assert iface.url == "https://sample-agents:26335/rest/plat/smapp/v1/oauth/token?x=1"

    def test_rewrites_every_interface_on_the_card(self):
        card = _card(
            "http://127.0.0.1:8899/a2a/v1",
            "http://127.0.0.1:8899/a2a/v2",
        )
        _override_advertised_host(card, "sample-agents")
        assert [i.url for i in card.supported_interfaces] == [
            "http://sample-agents:8899/a2a/v1",
            "http://sample-agents:8899/a2a/v2",
        ]

    def test_skips_interfaces_with_no_url(self):
        card = _card("")
        _override_advertised_host(card, "sample-agents")
        assert card.supported_interfaces[0].url == ""

    def test_no_interfaces_is_a_noop(self):
        card = AgentCard(name="test-agent", supported_interfaces=[])
        _override_advertised_host(card, "sample-agents")
        assert list(card.supported_interfaces) == []

    def test_host_is_expected_to_be_bare_not_host_colon_port(self):
        # SAMPLE_AGENTS_HOST is documented/used as a bare hostname (Docker service
        # name). A host that already carries its own port gets the original URL's
        # port appended after it too, producing a malformed netloc -- this is
        # current behavior, not a supported input.
        card = _card("http://127.0.0.1:8899/a2a/v1")
        _override_advertised_host(card, "sample-agents:9000")
        assert card.supported_interfaces[0].url == "http://sample-agents:9000:8899/a2a/v1"


class TestWarnIfChatLlmUnconfigured:
    def test_warns_when_required_fields_are_placeholders(self):
        config = MagicMock(url="<YOUR_URL>", model="<YOUR_MODEL>", api_key="<YOUR_API_KEY>")
        with patch("common.llm.config.llm_config.get_model_config", return_value=config), \
             patch("samples.start_agents_server.logger") as mock_logger:
            _warn_if_chat_llm_unconfigured()
        assert mock_logger.warning.called
        message = mock_logger.warning.call_args[0][0]
        assert "url" in message and "model" in message
        assert "api_key" not in message

    def test_no_warning_when_fully_configured(self):
        config = MagicMock(url="https://api.openai.com/v1/chat/completions", model="gpt-4o", api_key="sk-real")
        with patch("common.llm.config.llm_config.get_model_config", return_value=config), \
             patch("samples.start_agents_server.logger") as mock_logger:
            _warn_if_chat_llm_unconfigured()
        mock_logger.warning.assert_not_called()

    def test_warns_when_chat_capability_missing_entirely(self):
        with patch("common.llm.config.llm_config.get_model_config", return_value=None), \
             patch("samples.start_agents_server.logger") as mock_logger:
            _warn_if_chat_llm_unconfigured()
        assert mock_logger.warning.called

    def test_does_not_raise_if_config_lookup_itself_fails(self):
        with patch("common.llm.config.llm_config.get_model_config", side_effect=RuntimeError("boom")), \
             patch("samples.start_agents_server.logger") as mock_logger:
            _warn_if_chat_llm_unconfigured()
        assert mock_logger.warning.called


# ===========================================================================
# Registry reconciliation: every get/register/update outcome must keep agent
# startup alive and return an explicit result.
# ===========================================================================


class TestAgentCardDictHelpers:
    def test_agent_card_converts_to_wire_dict(self):
        card = _full_card(name="Host Agent", org="sample")
        wire = _agent_card_to_dict(card)
        assert wire["name"] == "Host Agent"
        assert wire["provider"]["organization"] == "sample"

    def test_changed_remote_dict_is_detected(self):
        card = _full_card()
        local = _agent_card_to_dict(card)
        remote = dict(local)
        remote["description"] = "stale registration"
        assert _is_agent_card_changed(local, remote) is True

    def test_identical_remote_dict_is_not_reported_changed(self):
        card = _full_card()
        local = _agent_card_to_dict(card)
        assert _is_agent_card_changed(local, _agent_card_to_dict(card)) is False


class TestRegisterOrUpdateAgent:
    @pytest.mark.asyncio
    async def test_registers_new_card_when_registry_has_no_entry(self):
        factory = SimpleNamespace(
            get=AsyncMock(return_value=None),
            register=AsyncMock(return_value={"registered": True}),
        )
        card = _full_card()

        result = await register_or_update_agent(factory, card)

        assert result == {"registered": True}
        factory.register.assert_awaited_once_with(card)

    @pytest.mark.asyncio
    async def test_falls_back_to_register_when_lookup_fails(self):
        factory = SimpleNamespace(
            get=AsyncMock(side_effect=RuntimeError("registry unreachable")),
            register=AsyncMock(return_value={"registered": True}),
        )
        card = _full_card()

        assert await register_or_update_agent(factory, card) == {"registered": True}

    @pytest.mark.asyncio
    async def test_returns_none_when_lookup_and_register_both_fail(self):
        factory = SimpleNamespace(
            get=AsyncMock(side_effect=RuntimeError("registry unreachable")),
            register=AsyncMock(side_effect=RuntimeError("registry still down")),
        )

        assert await register_or_update_agent(factory, _full_card()) is None

    @pytest.mark.asyncio
    async def test_updates_card_when_remote_content_changed(self):
        card = _full_card()
        remote = _agent_card_to_dict(card)
        remote["description"] = "stale registration"
        factory = SimpleNamespace(
            get=AsyncMock(return_value={"agentCards": [remote]}),
            update_full=AsyncMock(return_value={"updated": True}),
        )

        result = await register_or_update_agent(factory, card)

        assert result == {"updated": True}
        factory.update_full.assert_awaited_once_with(
            "test-agent", "org-1", card
        )

    @pytest.mark.asyncio
    async def test_returns_none_when_update_fails(self):
        card = _full_card()
        remote = _agent_card_to_dict(card)
        remote["description"] = "stale registration"
        factory = SimpleNamespace(
            get=AsyncMock(return_value={"agentCards": [remote]}),
            update_full=AsyncMock(side_effect=RuntimeError("update rejected")),
        )

        assert await register_or_update_agent(factory, card) is None

    @pytest.mark.asyncio
    async def test_skips_update_when_remote_card_is_unchanged(self):
        card = _full_card()
        factory = SimpleNamespace(
            get=AsyncMock(return_value={"agentCards": [_agent_card_to_dict(card)]}),
            update_full=AsyncMock(),
        )

        existing = {"agentCards": [_agent_card_to_dict(card)]}
        factory.get = AsyncMock(return_value=existing)
        result = await register_or_update_agent(factory, card)

        assert result is existing
        factory.update_full.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_registers_when_remote_entry_has_no_cards(self):
        factory = SimpleNamespace(
            get=AsyncMock(return_value={"agentCards": []}),
            register=AsyncMock(return_value={"registered": True}),
        )

        result = await register_or_update_agent(factory, _full_card())

        assert result == {"registered": True}


# ===========================================================================
# PSOP pre-insertion only touches the database backend in database modes.
# ===========================================================================


class TestPreInsertPsop:
    def test_file_mode_skips_pre_insertion(self, monkeypatch):
        monkeypatch.setattr("common.util.persistence_mode.is_db_mode", lambda: False)

        def unexpected_storage():
            raise AssertionError("file mode must not touch workflow storage")

        monkeypatch.setattr(
            "samples.start_agents_server.get_workflow_storage", unexpected_storage
        )
        pre_insert_psop()

    def test_db_mode_saves_every_loaded_psop(self, monkeypatch, sample_psop_dict):
        from orchestrate.core.model.psop import PSOP

        psop = PSOP.model_validate(sample_psop_dict)
        saved = []
        storage = SimpleNamespace(
            list_psops=lambda: ["wf-1", "wf-missing"],
            load_psop=lambda workflow_id: psop if workflow_id == "wf-1" else None,
        )
        monkeypatch.setattr("common.util.persistence_mode.is_db_mode", lambda: True)
        monkeypatch.setattr(
            "samples.start_agents_server.get_workflow_storage", lambda: storage
        )
        monkeypatch.setattr(
            "samples.start_agents_server.get_storage_handler",
            lambda interface_type: SimpleNamespace(
                handle=lambda value: saved.append(value)
            ),
        )

        pre_insert_psop()

        assert saved == [psop]


# ===========================================================================
# start_server dispatch: each bundled agent name maps to its executor class.
# ===========================================================================


@pytest.fixture()
def isolated_executors(monkeypatch):
    import samples.start_agents_server as sas

    monkeypatch.setattr(sas, "_agent_executors", [])
    return sas._agent_executors


class TestStartServerDispatch:
    @pytest.mark.asyncio
    async def test_host_agent_uses_spn_host_executor(self, monkeypatch, isolated_executors):
        created = []
        monkeypatch.setattr(
            "samples.start_agents_server.create_spn_host_executor",
            lambda cards, host_name: created.append((cards, host_name))
            or SimpleNamespace(),
        )
        started_with = []
        monkeypatch.setattr(
            "samples.start_agents_server.start_agent_server",
            AsyncMock(side_effect=lambda *args, **kwargs: started_with.append(kwargs)),
        )
        cards = [_full_card(name="Host Agent")]

        await start_server(cards[0], 5002, "127.0.0.1", all_agent_cards=cards)

        assert created == [(cards, "Host Agent")]
        assert len(started_with) == 1
        assert isinstance(started_with[0]["auth_provider"], SampleFixedCredentialAuth)
        assert len(isolated_executors) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "agent_name, executor_class",
        [
            ("SPN Domain Agent City1", "SpnDomainAgentExecutor"),
            ("SPN Domain Agent City2", "SpnDomainAgentCity2Executor"),
        ],
    )
    async def test_domain_agents_use_their_own_executors(
        self, monkeypatch, isolated_executors, agent_name, executor_class
    ):
        monkeypatch.setattr(
            "samples.agents.negotiation_base_agent.get_llm_instance", lambda: None
        )
        monkeypatch.setattr(
            "samples.agents.negotiation_base_agent.create_a2at_server",
            lambda: SimpleNamespace(),
        )
        monkeypatch.setattr(
            "samples.start_agents_server.start_agent_server", AsyncMock()
        )
        card = _full_card(name=agent_name)

        await start_server(card, 5003, "127.0.0.1")

        import samples.agents.spn_domain_agent as city1_module
        import samples.agents.spn_domain_agent_city2 as city2_module

        executor = isolated_executors[0]
        expected = (
            city1_module.SpnDomainAgentExecutor
            if executor_class == "SpnDomainAgentExecutor"
            else city2_module.SpnDomainAgentCity2Executor
        )
        assert isinstance(executor, expected)

    @pytest.mark.asyncio
    async def test_unknown_agent_names_are_skipped(self, monkeypatch, isolated_executors):
        start_mock = AsyncMock()
        monkeypatch.setattr(
            "samples.start_agents_server.start_agent_server", start_mock
        )

        await start_server(_full_card(name="External Vendor Agent"), 5004, "127.0.0.1")

        start_mock.assert_not_awaited()
        assert isolated_executors == []

    @pytest.mark.asyncio
    async def test_executor_initialization_failure_is_contained(
        self, monkeypatch, isolated_executors
    ):
        def broken_executor(cards, host_name):
            raise RuntimeError("no control point available")

        monkeypatch.setattr(
            "samples.start_agents_server.create_spn_host_executor", broken_executor
        )
        start_mock = AsyncMock()
        monkeypatch.setattr(
            "samples.start_agents_server.start_agent_server", start_mock
        )

        await start_server(_full_card(name="Host Agent"), 5002, "127.0.0.1")

        start_mock.assert_not_awaited()
        assert isolated_executors == []


# ===========================================================================
# main(): card loading, registration, host advertisement, and graceful
# shutdown of every started executor.
# ===========================================================================


def _patch_main(monkeypatch, cards, registration_only=frozenset(), factory=None):
    import samples.start_agents_server as sas

    started = []
    shut_down = []
    loader = SimpleNamespace(
        get_all_agent_cards=lambda: cards,
        registration_only_names=set(registration_only),
    )
    monkeypatch.setattr(sas, "_warn_if_chat_llm_unconfigured", lambda: None)
    monkeypatch.setattr(sas, "pre_insert_psop", lambda: None)
    monkeypatch.setattr(sas, "AgentCardLoader", lambda path: loader)
    if factory is None:
        factory = SimpleNamespace(
            get=AsyncMock(return_value=None),
            register=AsyncMock(return_value={"registered": True}),
            update_full=AsyncMock(return_value={"updated": True}),
        )
    monkeypatch.setattr(
        sas, "AgentRegistryClientFactory", lambda: SimpleNamespace(
            create_from_env=lambda: factory
        )
    )

    async def fake_start_server(card, port, host, all_agent_cards=None):
        started.append((card.name, port, host))
        sas._agent_executors.append(
            SimpleNamespace(shutdown=lambda: shut_down.append(card.name))
        )

    monkeypatch.setattr(sas, "start_server", fake_start_server)
    return started, shut_down


class TestMain:
    @pytest.mark.asyncio
    async def test_starts_local_agents_and_shuts_every_executor_down(
        self, monkeypatch, isolated_executors
    ):
        cards = [
            _full_card(name="Host Agent", url="http://127.0.0.1:5002/a2a/v1"),
            _full_card(
                name="SPN Domain Agent City1", url="http://127.0.0.1:5003/a2a/v1"
            ),
            _full_card(name="External Vendor Agent", url="http://127.0.0.1:5004/a2a/v1"),
        ]
        started, shut_down = _patch_main(monkeypatch, cards)

        await main()

        assert started == [
            ("Host Agent", 5002, "127.0.0.1"),
            ("SPN Domain Agent City1", 5003, "127.0.0.1"),
            ("External Vendor Agent", 5004, "127.0.0.1"),
        ]
        assert sorted(shut_down) == [
            "External Vendor Agent",
            "Host Agent",
            "SPN Domain Agent City1",
        ]

    @pytest.mark.asyncio
    async def test_registration_only_and_interfaceless_cards_never_start(
        self, monkeypatch, isolated_executors
    ):
        # NOTE: a startup with ONLY registration-only/interfaceless cards would
        # currently crash inside asyncio.wait(tasks) with an empty task set --
        # recorded as a product issue, not masked here by a dedicated red test.
        cards = [
            _full_card(name="Host Agent", url="http://127.0.0.1:5002/a2a/v1"),
            _full_card(name="Registry Only", url="http://127.0.0.1:5005/a2a/v1"),
            AgentCard(name="No Interfaces", supported_interfaces=[]),
        ]
        started, shut_down = _patch_main(
            monkeypatch, cards, registration_only={"Registry Only"}
        )

        await main()

        assert started == [("Host Agent", 5002, "127.0.0.1")]
        assert shut_down == ["Host Agent"]

    @pytest.mark.asyncio
    async def test_advertised_host_rewrites_cards_and_binds_everywhere(
        self, monkeypatch, isolated_executors
    ):
        monkeypatch.setenv("SAMPLE_AGENTS_HOST", "sample-agents")
        cards = [_full_card(name="Host Agent", url="http://127.0.0.1:5002/a2a/v1")]
        started, _ = _patch_main(monkeypatch, cards)

        await main()

        assert started == [("Host Agent", 5002, "0.0.0.0")]
        assert cards[0].supported_interfaces[0].url == (
            "http://sample-agents:5002/a2a/v1"
        )

    @pytest.mark.asyncio
    async def test_card_loader_failure_stops_startup_without_raising(
        self, monkeypatch, isolated_executors
    ):
        import samples.start_agents_server as sas

        started, _ = _patch_main(monkeypatch, [])
        monkeypatch.setattr(
            sas,
            "AgentCardLoader",
            lambda path: (_ for _ in ()).throw(RuntimeError("card dir missing")),
        )

        await main()

        assert started == []

    @pytest.mark.asyncio
    async def test_pre_insert_failure_does_not_block_startup(
        self, monkeypatch, isolated_executors
    ):
        import samples.start_agents_server as sas

        cards = [_full_card(name="Host Agent", url="http://127.0.0.1:5002/a2a/v1")]
        started, _ = _patch_main(monkeypatch, cards)
        monkeypatch.setattr(
            sas, "pre_insert_psop", lambda: (_ for _ in ()).throw(RuntimeError("db down"))
        )

        await main()

        assert started == [("Host Agent", 5002, "127.0.0.1")]

    @pytest.mark.asyncio
    async def test_registry_unavailability_does_not_block_startup(
        self, monkeypatch, isolated_executors
    ):
        cards = [_full_card(name="Host Agent", url="http://127.0.0.1:5002/a2a/v1")]
        started, _ = _patch_main(
            monkeypatch,
            cards,
            factory=None,
        )
        import samples.start_agents_server as sas

        monkeypatch.setattr(
            sas,
            "AgentRegistryClientFactory",
            lambda: SimpleNamespace(
                create_from_env=lambda: (_ for _ in ()).throw(
                    RuntimeError("registry env missing")
                )
            ),
        )

        await main()

        assert started == [("Host Agent", 5002, "127.0.0.1")]
