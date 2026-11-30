"""The notification channel subentry flow, driven the way Home Assistant's UI drives it."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigSubentryFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry, async_mock_service

from custom_components.jutsu_tv.const import DOMAIN
from custom_components.jutsu_tv.flow_channel import SUBENTRY_TYPE, ChannelSubentryFlow
from custom_components.jutsu_tv.notify.channels import ChannelConfig


class _SupportingFlow(ConfigFlow):
    """Stands in for the integration's config flow, which only has to name the subentry type."""

    @staticmethod
    def async_get_supported_subentry_types(config_entry: ConfigEntry) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_TYPE: ChannelSubentryFlow}


@pytest.fixture(autouse=True)
def supported_subentry_types() -> Iterator[None]:
    async def handler(hass: HomeAssistant, domain: str, hass_config: Any) -> type[ConfigFlow]:
        return _SupportingFlow

    with patch("homeassistant.config_entries._async_get_flow_handler", handler):
        yield


def chat_subentry(chat_id: int, title: str) -> dict[str, Any]:
    return {
        "data": {"chat_id": chat_id},
        "subentry_type": "allowed_chat_ids",
        "title": title,
        "unique_id": str(chat_id),
    }


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="account", data={})
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def bot(hass: HomeAssistant) -> MockConfigEntry:
    bot = MockConfigEntry(
        domain="telegram_bot",
        title="Test bot",
        subentries_data=[chat_subentry(1001, "Family"), chat_subentry(2002, "Anna")],
    )
    bot.add_to_hass(hass)
    return bot


async def start(hass: HomeAssistant, entry: MockConfigEntry, source: str = "user", **context: Any):
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE), context={"source": source, **context}
    )


async def configure(
    hass: HomeAssistant, result: dict[str, Any], user_input: dict[str, Any]
) -> dict[str, Any]:
    return await hass.config_entries.subentries.async_configure(result["flow_id"], user_input)


def channels(entry: MockConfigEntry) -> list[ChannelConfig]:
    return [
        ChannelConfig.from_subentry(s) for s in entry.subentries.values() if s.subentry_type == SUBENTRY_TYPE
    ]


async def test_telegram_channel_with_one_bot_skips_the_bot_step(
    hass: HomeAssistant, entry: MockConfigEntry, bot: MockConfigEntry
) -> None:
    sent = async_mock_service(hass, "telegram_bot", "send_message")
    result = await start(hass, entry)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"

    result = await configure(hass, result, {"kind": "telegram_bot"})
    assert result["step_id"] == "telegram_chat"
    result = await configure(hass, result, {"name": "Family chat", "chat_id": "1001", "commands": True})
    assert result["step_id"] == "kinds"
    assert len(sent) == 1 and sent[0].data["chat_id"] == 1001  # the test message
    assert sent[0].data["config_entry_id"] == bot.entry_id

    result = await configure(hass, result, {"kinds": ["new_episode", "digest"]})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (channel,) = channels(entry)
    assert (channel.name, channel.kind, channel.bot_entry_id) == ("Family chat", "telegram_bot", bot.entry_id)
    assert (channel.chat_id, channel.commands) == ("1001", True)
    assert channel.kinds == {"new_episode", "digest"}


async def test_with_several_bots_the_bot_is_chosen_first(
    hass: HomeAssistant, entry: MockConfigEntry, bot: MockConfigEntry
) -> None:
    second = MockConfigEntry(
        domain="telegram_bot", title="Second", subentries_data=[chat_subentry(3003, "Kids")]
    )
    second.add_to_hass(hass)
    async_mock_service(hass, "telegram_bot", "send_message")
    result = await configure(hass, await start(hass, entry), {"kind": "telegram_bot"})
    assert result["step_id"] == "telegram_bot"
    result = await configure(hass, result, {"bot_entry_id": second.entry_id})
    assert result["step_id"] == "telegram_chat"
    result = await configure(hass, result, {"name": "Kids", "chat_id": "3003", "commands": False})
    result = await configure(hass, result, {"kinds": ["login"]})
    (channel,) = channels(entry)
    assert (channel.bot_entry_id, channel.chat_id, channel.commands) == (second.entry_id, "3003", False)


async def test_no_telegram_bot_is_an_error_on_the_first_step(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    result = await configure(hass, await start(hass, entry), {"kind": "telegram_bot"})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    assert result["errors"] == {"base": "no_telegram_bot"}
    result = await configure(hass, result, {"kind": "notify_entity"})
    assert result["step_id"] == "notify_entity"


async def test_a_chat_the_bot_does_not_allow_is_refused(
    hass: HomeAssistant, entry: MockConfigEntry, bot: MockConfigEntry
) -> None:
    sent = async_mock_service(hass, "telegram_bot", "send_message")
    result = await configure(hass, await start(hass, entry), {"kind": "telegram_bot"})
    result = await configure(hass, result, {"name": "x", "chat_id": "9999", "commands": True})
    assert result["step_id"] == "telegram_chat" and result["errors"] == {"chat_id": "chat_not_allowed"}
    assert sent == []


async def test_a_test_message_that_telegram_rejects_keeps_the_step(
    hass: HomeAssistant, entry: MockConfigEntry, bot: MockConfigEntry
) -> None:
    async_mock_service(
        hass, "telegram_bot", "send_message", raise_exception=HomeAssistantError("chat not found")
    )
    result = await configure(hass, await start(hass, entry), {"kind": "telegram_bot"})
    result = await configure(hass, result, {"name": "x", "chat_id": "1001", "commands": True})
    assert result["errors"] == {"chat_id": "chat_unreachable"}
    assert result["description_placeholders"] == {"error": "chat not found"}


async def test_the_same_chat_cannot_be_a_channel_twice(
    hass: HomeAssistant, entry: MockConfigEntry, bot: MockConfigEntry
) -> None:
    async_mock_service(hass, "telegram_bot", "send_message")
    for expected in (FlowResultType.CREATE_ENTRY, FlowResultType.FORM):
        result = await configure(hass, await start(hass, entry), {"kind": "telegram_bot"})
        result = await configure(hass, result, {"name": "x", "chat_id": "1001", "commands": True})
        if expected is FlowResultType.CREATE_ENTRY:
            result = await configure(hass, result, {"kinds": ["new_episode"]})
        assert result["type"] is expected
    assert result["errors"] == {"chat_id": "chat_in_use"}


async def test_notify_entity_channel(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    registry = er.async_get(hass)
    registry.async_get_or_create("notify", "mobile_app", "phone-1", suggested_object_id="annas_phone")
    result = await configure(hass, await start(hass, entry), {"kind": "notify_entity"})
    result = await configure(hass, result, {"name": "Anna's phone", "entity_id": "notify.missing"})
    assert result["errors"] == {"entity_id": "notify_target_missing"}
    result = await configure(hass, result, {"name": "Anna's phone", "entity_id": "notify.annas_phone"})
    assert result["step_id"] == "kinds"
    assert "voice_replies" not in result["data_schema"].schema["kinds"].config["options"]
    with pytest.raises(InvalidData):  # the Telegram-only kind is not offered here
        await configure(hass, result, {"kinds": ["voice_replies"]})
    result = await configure(hass, result, {"kinds": ["new_episode", "playback_failed"]})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (channel,) = channels(entry)
    assert (channel.kind, channel.entity_id, channel.name) == (
        "notify_entity",
        "notify.annas_phone",
        "Anna's phone",
    )
    assert channel.kinds == {"new_episode", "playback_failed"}


async def test_notify_service_channel(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    async_mock_service(hass, "notify", "mobile_app_pixel")
    result = await configure(hass, await start(hass, entry), {"kind": "notify_service"})
    result = await configure(hass, result, {"name": "Old phone", "service": "notify.nothing"})
    assert result["errors"] == {"service": "notify_target_missing"}
    result = await configure(hass, result, {"name": "Old phone", "service": "notify.mobile_app_pixel"})
    result = await configure(hass, result, {"kinds": ["new_episode"]})
    (channel,) = channels(entry)
    assert (channel.kind, channel.service) == ("notify_service", "mobile_app_pixel")


async def test_reconfigure_a_telegram_channel(
    hass: HomeAssistant, entry: MockConfigEntry, bot: MockConfigEntry
) -> None:
    sent = async_mock_service(hass, "telegram_bot", "send_message")
    result = await configure(hass, await start(hass, entry), {"kind": "telegram_bot"})
    result = await configure(hass, result, {"name": "Family chat", "chat_id": "1001", "commands": True})
    await configure(hass, result, {"kinds": ["new_episode"]})
    (subentry,) = entry.subentries.values()
    sent.clear()

    result = await start(hass, entry, "reconfigure", subentry_id=subentry.subentry_id)
    assert result["step_id"] == "telegram_chat"  # the bot stays, so its step is skipped
    result = await configure(hass, result, {"name": "Family", "chat_id": "1001", "commands": False})
    assert result["step_id"] == "kinds"
    assert sent == []  # the chat did not change: no new test message
    result = await configure(hass, result, {"kinds": ["new_episode", "digest", "login"]})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful"
    (channel,) = channels(entry)
    assert (channel.name, channel.commands) == ("Family", False)
    assert channel.kinds == {"new_episode", "digest", "login"}
    assert len(entry.subentries) == 1


async def test_reconfigure_a_notify_channel_keeps_its_own_target_free(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    registry = er.async_get(hass)
    registry.async_get_or_create("notify", "mobile_app", "phone-1", suggested_object_id="annas_phone")
    result = await configure(hass, await start(hass, entry), {"kind": "notify_entity"})
    result = await configure(hass, result, {"name": "Phone", "entity_id": "notify.annas_phone"})
    await configure(hass, result, {"kinds": ["new_episode"]})
    (subentry,) = entry.subentries.values()

    result = await start(hass, entry, "reconfigure", subentry_id=subentry.subentry_id)
    assert result["step_id"] == "notify_entity"
    result = await configure(hass, result, {"name": "Anna", "entity_id": "notify.annas_phone"})
    result = await configure(hass, result, {"kinds": ["digest"]})
    assert result["reason"] == "reconfigure_successful"
    assert channels(entry)[0].name == "Anna" and channels(entry)[0].kinds == {"digest"}


async def test_a_chat_used_by_another_account_is_refused(
    hass: HomeAssistant, entry: MockConfigEntry, bot: MockConfigEntry
) -> None:
    """Two accounts on one chat would both answer every message."""
    other = MockConfigEntry(
        domain=DOMAIN,
        title="other account",
        data={},
        subentries_data=[
            {
                "data": {"kind": "telegram_bot", "bot_entry_id": bot.entry_id, "chat_id": "1001"},
                "subentry_type": SUBENTRY_TYPE,
                "title": "Family chat",
                "unique_id": f"telegram_bot:{bot.entry_id}:1001",
            }
        ],
    )
    other.add_to_hass(hass)
    async_mock_service(hass, "telegram_bot", "send_message")
    result = await configure(hass, await start(hass, entry), {"kind": "telegram_bot"})
    result = await configure(hass, result, {"name": "x", "chat_id": "1001", "commands": True})
    assert result["errors"] == {"chat_id": "chat_used_elsewhere"}
    result = await configure(hass, result, {"name": "x", "chat_id": "2002", "commands": True})
    assert result["step_id"] == "kinds"  # another chat of the same bot is fine


@pytest.mark.parametrize(("language", "name"), [("en", "Phone"), ("ru", "Телефон")])
async def test_the_suggested_channel_name_follows_the_ui_language(
    hass: HomeAssistant, entry: MockConfigEntry, language: str, name: str
) -> None:
    hass.config.language = language
    result = await configure(hass, await start(hass, entry), {"kind": "notify_entity"})
    (key,) = (k for k in result["data_schema"].schema if k == "name")
    assert key.default() == name
