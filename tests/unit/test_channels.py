"""Channel configuration and delivery: kinds filter, replies to a chat, plain text outside Telegram."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.jutsu_tv.notify.channels import (
    ChannelConfig,
    ChannelSender,
    DeliveryError,
    channels_from_subentries,
    connected_message,
    legacy_service_name,
)


class FakeServices:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.fail: set[str] = set()

    async def async_call(
        self, domain: str, service: str, data: dict[str, Any], blocking: bool = False
    ) -> None:
        assert blocking is True
        if f"{domain}.{service}" in self.fail:
            raise RuntimeError("boom")
        self.calls.append((domain, service, data))


class FakeHass:
    def __init__(self) -> None:
        self.services = FakeServices()
        self.config = SimpleNamespace(language="en")


def sub(subentry_id: str, title: str, **data: Any) -> SimpleNamespace:
    return SimpleNamespace(subentry_id=subentry_id, title=title, data=data)


TELEGRAM = sub(
    "c1",
    "Family chat",
    kind="telegram_bot",
    bot_entry_id="bot1",
    chat_id="1001",
    commands=True,
    kinds=["new_episode", "voice_replies"],
)
PHONE = sub("c2", "Phone", kind="notify_entity", entity_id="notify.phone", kinds=["new_episode", "digest"])
LEGACY = sub("c3", "Old phone", kind="notify_service", service="notify.mobile_app_old", kinds=["new_episode"])


def make(*subentries: SimpleNamespace) -> tuple[FakeHass, ChannelSender]:
    hass = FakeHass()
    return hass, ChannelSender(hass, channels_from_subentries(subentries))  # type: ignore[arg-type]


def test_config_from_subentry() -> None:
    config = ChannelConfig.from_subentry(TELEGRAM)
    assert (config.id, config.name, config.kind) == ("c1", "Family chat", "telegram_bot")
    assert (config.bot_entry_id, config.chat_id, config.commands) == ("bot1", "1001", True)
    assert config.kinds == {"new_episode", "voice_replies"}
    assert config.wants("new_episode") and not config.wants("digest")


def test_numeric_chat_id_is_text_and_legacy_service_is_normalised() -> None:
    config = ChannelConfig.from_subentry(sub("c", "x", kind="telegram_bot", chat_id=-1001))
    assert config.chat_id == "-1001"
    assert ChannelConfig.from_subentry(LEGACY).service == "mobile_app_old"
    assert legacy_service_name(" notify.notify ") == "notify"


def test_missing_kinds_use_the_defaults_and_notify_channels_never_get_voice_replies() -> None:
    config = ChannelConfig.from_subentry(sub("c", "x", kind="notify_entity", entity_id="notify.a"))
    assert config.wants("new_episode") and config.wants("login")
    assert not config.wants("playback_started")
    assert not config.wants("voice_replies")
    forced = ChannelConfig.from_subentry(sub("c", "x", kind="notify_entity", kinds=["voice_replies"]))
    assert forced.kinds == frozenset()


def test_commands_match_bot_and_chat_only_when_enabled() -> None:
    config = ChannelConfig.from_subentry(TELEGRAM)
    assert config.accepts_commands_from("bot1", "1001")
    assert config.accepts_commands_from("bot1", 1001)  # type: ignore[arg-type]
    assert not config.accepts_commands_from("bot2", "1001")
    assert not config.accepts_commands_from("bot1", "1002")
    muted = ChannelConfig.from_subentry(
        sub("c", "x", kind="telegram_bot", bot_entry_id="bot1", chat_id="1", commands=False)
    )
    assert not muted.accepts_commands_from("bot1", "1")
    assert not ChannelConfig.from_subentry(PHONE).accepts_commands_from("bot1", "1")


async def test_a_notification_goes_to_every_channel_that_ticked_its_kind() -> None:
    hass, sender = make(TELEGRAM, PHONE, LEGACY)
    await sender.send("A new episode", kind="new_episode")
    assert hass.services.calls == [
        (
            "telegram_bot",
            "send_message",
            {
                "config_entry_id": "bot1",
                "chat_id": 1001,
                "message": "A new episode",
                "parse_mode": "plain_text",
            },
        ),
        ("notify", "send_message", {"entity_id": "notify.phone", "message": "A new episode"}),
        ("notify", "mobile_app_old", {"message": "A new episode", "title": "Jutsu TV"}),
    ]


async def test_a_kind_nobody_ticked_is_dropped() -> None:
    hass, sender = make(TELEGRAM, PHONE)
    await sender.send("Digest", kind="digest")  # only the phone ticked it
    assert [c[1] for c in hass.services.calls] == ["send_message"]
    assert hass.services.calls[0][0] == "notify"
    hass.services.calls.clear()
    await sender.send("Started", kind="playback_started")
    assert hass.services.calls == []


async def test_voice_replies_reach_telegram_channels_only() -> None:
    hass, sender = make(TELEGRAM, PHONE)
    await sender.send("A list", kind="voice_replies", keyboard=[[("1", "play:1")]])
    assert [c[0] for c in hass.services.calls] == ["telegram_bot"]


async def test_keyboards_go_to_telegram_only_and_are_plain_lists() -> None:
    hass, sender = make(TELEGRAM, PHONE)
    await sender.send("New", kind="new_episode", keyboard=[[("Watch", "play:7")]])
    telegram, notify = hass.services.calls
    assert telegram[2]["inline_keyboard"] == [[["Watch", "play:7"]]]
    assert "inline_keyboard" not in notify[2]


async def test_a_reply_goes_only_to_the_chat_it_belongs_to() -> None:
    other = sub("c4", "Other chat", kind="telegram_bot", bot_entry_id="bot1", chat_id="2002", kinds=[])
    hass, sender = make(TELEGRAM, other, PHONE)
    await sender.send("Reply", kind="reply", chat_id="2002")
    assert [(c[0], c[2]["chat_id"]) for c in hass.services.calls] == [("telegram_bot", 2002)]
    hass.services.calls.clear()
    await sender.send("Reply", kind="reply", chat_id="9")  # not a known chat: nothing goes anywhere
    assert hass.services.calls == []


async def test_a_failing_channel_is_logged_and_the_others_still_get_the_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    hass, sender = make(TELEGRAM, PHONE)
    hass.services.fail.add("telegram_bot.send_message")
    await sender.send("New", kind="new_episode")
    assert [c[0] for c in hass.services.calls] == ["notify"]
    assert "event=notify.failed channel=Family chat" in caplog.text
    assert sender.last_error["c1"] == "boom"
    assert "c2" in sender.last_delivery and "c1" not in sender.last_delivery


async def test_update_replaces_the_channels_in_place() -> None:
    _, sender = make(PHONE)
    seen = sender.channels
    sender.update(channels_from_subentries([LEGACY]))
    assert sender.channels is seen and [c.id for c in seen] == ["c3"]


async def test_the_test_message_follows_the_language() -> None:
    hass, sender = make(PHONE)
    hass.config.language = "ru"
    assert await sender.send_test(sender.channels[0]) is True
    assert hass.services.calls[0][2]["message"] == connected_message("ru")
    assert connected_message("en") != connected_message("ru")


async def test_an_empty_text_is_not_sent() -> None:
    hass, sender = make(PHONE)
    await sender.send("", kind="new_episode")
    assert hass.services.calls == []


async def test_send_reports_the_deliveries_and_raises_when_every_wanting_channel_failed() -> None:
    hass, sender = make(TELEGRAM, PHONE)
    assert await sender.send("New", kind="new_episode") == 2
    assert await sender.send("Nobody wants this", kind="playback_started") == 0  # not an error
    hass.services.fail.add("telegram_bot.send_message")
    assert await sender.send("New", kind="new_episode") == 1  # one channel still took it
    hass.services.fail.add("notify.send_message")
    with pytest.raises(DeliveryError):
        await sender.send("New", kind="new_episode")


async def test_a_voice_list_with_no_telegram_channel_is_not_delivered() -> None:
    _, sender = make(PHONE)
    assert await sender.send("A list", kind="voice_replies") == 0


async def test_keyboards_go_only_to_channels_that_take_commands() -> None:
    silent = sub(
        "c5",
        "Silent chat",
        kind="telegram_bot",
        bot_entry_id="bot1",
        chat_id="3003",
        commands=False,
        kinds=["voice_replies"],
    )
    hass, sender = make(TELEGRAM, silent)
    await sender.send("A list", kind="voice_replies", keyboard=[[("1", "play:1")]])
    by_chat = {c[2]["chat_id"]: c[2] for c in hass.services.calls}
    assert by_chat[1001]["inline_keyboard"] == [[["1", "play:1"]]]
    assert "inline_keyboard" not in by_chat[3003] and by_chat[3003]["message"] == "A list"


async def test_a_reply_is_routed_by_bot_and_chat() -> None:
    first = sub("c1", "A", kind="telegram_bot", bot_entry_id="bot1", chat_id="1001", kinds=[])
    second = sub("c2", "B", kind="telegram_bot", bot_entry_id="bot2", chat_id="1001", kinds=[])
    hass, sender = make(first, second)
    await sender.send("Reply", kind="reply", chat_id="1001", bot_entry_id="bot2")
    assert [c[2]["config_entry_id"] for c in hass.services.calls] == ["bot2"]
