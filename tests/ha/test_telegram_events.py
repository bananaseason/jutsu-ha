"""The Telegram listener: bot events of the command chats become service calls, everything else is left alone."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry, async_mock_service

from custom_components.jutsu_tv.const import DOMAIN, EVENT_UNHANDLED_TEXT
from custom_components.jutsu_tv.notify.channels import ChannelConfig, ChannelSender
from custom_components.jutsu_tv.notify.telegram import TelegramListener

BOT = "bot_entry_1"
CHAT = 1001


@dataclass
class Reply:
    handled: bool = True
    text: str = ""
    ok: bool = True
    data: dict = field(default_factory=dict)
    keyboard: list | None = None
    edit: bool = False
    toast: str = ""


class FakeService:
    def __init__(self) -> None:
        self.commands: list[tuple[str, str, str]] = []
        self.callbacks: list[tuple[str, str, Any]] = []
        self.reply = Reply(text="ok")
        self.callback_reply = Reply()
        self.fail = False

    async def command(self, text: str, chat_id: str, source: str) -> Reply:
        self.commands.append((text, chat_id, source))
        if self.fail:
            raise RuntimeError("parser bug")
        return self.reply

    async def callback(self, data: str, chat_id: str = "", message_id: Any = None) -> Reply:
        self.callbacks.append((data, chat_id, message_id))
        return self.callback_reply


def channel(**over: Any) -> ChannelConfig:
    data = {
        "kind": "telegram_bot",
        "bot_entry_id": BOT,
        "chat_id": str(CHAT),
        "commands": True,
        "kinds": [],
        **over,
    }
    return ChannelConfig.from_subentry(SimpleNamespace(subentry_id="c1", title="Family chat", data=data))


@pytest.fixture
def calls(hass: HomeAssistant) -> dict[str, list]:
    return {
        name: async_mock_service(hass, "telegram_bot", name)
        for name in ("send_message", "edit_message", "answer_callback_query")
    }


@pytest.fixture
def service() -> FakeService:
    return FakeService()


@pytest.fixture
def unhandled(hass: HomeAssistant) -> list:
    seen: list = []
    hass.bus.async_listen(EVENT_UNHANDLED_TEXT, seen.append)
    return seen


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    config_entry = MockConfigEntry(domain=DOMAIN, unique_id="user42")
    config_entry.add_to_hass(hass)
    return config_entry


@pytest.fixture(autouse=True)
def settled(hass: HomeAssistant, entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch) -> None:
    """``async_block_till_done`` also waits for the entry's background tasks, where the handlers run."""
    original = hass.async_block_till_done

    async def block_till_done(*args: Any, **kwargs: Any) -> None:
        await original(*args, **kwargs)
        if tasks := list(entry._background_tasks):
            await asyncio.wait(tasks, timeout=2)
        await original(*args, **kwargs)

    monkeypatch.setattr(hass, "async_block_till_done", block_till_done)


@pytest.fixture
def listener(hass: HomeAssistant, entry: MockConfigEntry, service: FakeService, calls: dict[str, list]):
    sender = ChannelSender(hass, [channel()])
    stop = TelegramListener(hass, entry, service, sender.channels).async_start()
    yield sender
    stop()


def text_event(text: str, *, chat: int | None = CHAT, bot: str = BOT) -> dict[str, Any]:
    return {
        "bot": {"config_entry_id": bot, "id": 7, "username": "jutsu_bot"},
        "chat_id": chat,
        "id": 55,
        "text": text,
        "user_id": 5,
        "from_first": "Anna",
        "from_last": "K",
    }


def callback_event(data: str, *, chat: int | None = CHAT) -> dict[str, Any]:
    return {
        "bot": {"config_entry_id": BOT},
        "chat_id": chat,
        "id": 9001,
        "data": data,
        "message": {"message_id": 321, "chat": {"id": chat}},
    }


async def test_a_handled_text_is_answered_in_its_chat_with_the_keyboard(
    hass: HomeAssistant, listener, service: FakeService, calls: dict, unhandled: list
) -> None:
    service.reply = Reply(text="Starting One Piece", keyboard=[[["Stop", "play:1"]]])
    hass.bus.async_fire("telegram_text", text_event("watch one piece"))
    await hass.async_block_till_done()
    assert service.commands == [("watch one piece", "1001", "telegram")]
    (sent,) = calls["send_message"]
    assert sent.data == {
        "config_entry_id": BOT,
        "chat_id": CHAT,
        "message": "Starting One Piece",
        "parse_mode": "plain_text",
        "inline_keyboard": [[["Stop", "play:1"]]],
    }
    assert unhandled == []


async def test_an_unhandled_text_fires_the_event_and_is_not_answered(
    hass: HomeAssistant, listener, service: FakeService, calls: dict, unhandled: list
) -> None:
    service.reply = Reply(handled=False)
    hass.bus.async_fire("telegram_text", text_event("what is the weather"))
    await hass.async_block_till_done()
    assert calls["send_message"] == []
    (event,) = unhandled
    assert event.data["text"] == "what is the weather"
    assert event.data["chat_id"] == CHAT
    assert event.data["config_entry_id"] == BOT
    assert event.data["channel"] == "Family chat"
    assert event.data["message_id"] == 55
    assert event.data["user_name"] == "Anna K"


async def test_a_foreign_chat_or_bot_is_ignored(
    hass: HomeAssistant, listener, service: FakeService, calls: dict, unhandled: list
) -> None:
    hass.bus.async_fire("telegram_text", text_event("watch one piece", chat=777))
    hass.bus.async_fire("telegram_text", text_event("watch one piece", bot="other_bot"))
    hass.bus.async_fire("telegram_callback", callback_event("play:5", chat=777))
    await hass.async_block_till_done()
    assert service.commands == [] and service.callbacks == []
    assert calls["send_message"] == [] and calls["answer_callback_query"] == []
    assert unhandled == []


async def test_a_chat_with_commands_off_is_ignored(
    hass: HomeAssistant, entry: MockConfigEntry, service: FakeService, calls: dict, unhandled: list
) -> None:
    sender = ChannelSender(hass, [channel(commands=False)])
    stop = TelegramListener(hass, entry, service, sender.channels).async_start()
    hass.bus.async_fire("telegram_text", text_event("watch one piece"))
    await hass.async_block_till_done()
    assert service.commands == [] and unhandled == []
    # Turning commands on later takes effect at once: the listener reads the live channel list.
    sender.update([channel()])
    hass.bus.async_fire("telegram_text", text_event("watch one piece"))
    await hass.async_block_till_done()
    assert len(service.commands) == 1
    stop()


async def test_a_command_deeplink_is_the_same_path_as_text(
    hass: HomeAssistant, listener, service: FakeService, calls: dict
) -> None:
    event = text_event("")
    event.pop("text")
    event.update({"command": "/watch_onepiece_1130@jutsu_bot", "args": []})
    hass.bus.async_fire("telegram_command", event)
    event2 = {**event, "command": "/recommend", "args": ["isekai", "comedy"]}
    hass.bus.async_fire("telegram_command", event2)
    await hass.async_block_till_done()
    assert [c[0] for c in service.commands] == ["/watch_onepiece_1130", "/recommend isekai comedy"]
    assert len(calls["send_message"]) == 2


async def test_an_unhandled_command_fires_the_event_with_the_joined_text(
    hass: HomeAssistant, listener, service: FakeService, unhandled: list
) -> None:
    service.reply = Reply(handled=False)
    event = {**text_event(""), "command": "/lights", "args": ["off"]}
    hass.bus.async_fire("telegram_command", event)
    await hass.async_block_till_done()
    assert unhandled[0].data["text"] == "/lights off"


async def test_a_page_button_edits_the_message_and_answers_the_query(
    hass: HomeAssistant, listener, service: FakeService, calls: dict
) -> None:
    service.callback_reply = Reply(text="Season 2", keyboard=[[["1", "play:1"]]], edit=True, toast="Page 2")
    hass.bus.async_fire("telegram_callback", callback_event("lib:p:onepiece:a3:1"))
    await hass.async_block_till_done()
    assert service.callbacks == [("lib:p:onepiece:a3:1", "1001", 321)]
    (edit,) = calls["edit_message"]
    assert edit.data["message_id"] == 321 and edit.data["chat_id"] == CHAT
    assert edit.data["message"] == "Season 2"
    assert edit.data["inline_keyboard"] == [[["1", "play:1"]]]
    (answer,) = calls["answer_callback_query"]
    assert answer.data == {
        "config_entry_id": BOT,
        "callback_query_id": 9001,
        "message": "Page 2",
        "show_alert": False,
    }
    assert calls["send_message"] == []


async def test_a_play_button_is_answered_at_once_and_its_reply_is_a_new_message(
    hass: HomeAssistant, listener, service: FakeService, calls: dict
) -> None:
    service.callback_reply = Reply(text="Playing episode 5", toast="Episode 5")
    hass.bus.async_fire("telegram_callback", callback_event("play:42"))
    await hass.async_block_till_done()
    (answer,) = calls["answer_callback_query"]  # answered once: Telegram accepts one answer per query
    assert answer.data["message"] == ""
    (sent,) = calls["send_message"]
    assert sent.data["message"] == "Playing episode 5"
    assert calls["edit_message"] == []


async def test_a_failed_callback_is_an_alert_toast(
    hass: HomeAssistant, listener, service: FakeService, calls: dict
) -> None:
    service.callback_reply = Reply(text="", ok=False, toast="The site did not answer", handled=True)
    hass.bus.async_fire("telegram_callback", callback_event("home:u:frieren"))
    await hass.async_block_till_done()
    (answer,) = calls["answer_callback_query"]
    assert answer.data["message"] == "The site did not answer" and answer.data["show_alert"] is True


async def test_foreign_callback_data_is_left_alone(
    hass: HomeAssistant, listener, service: FakeService, calls: dict
) -> None:
    hass.bus.async_fire("telegram_callback", callback_event("lights:toggle"))
    hass.bus.async_fire("telegram_callback", {**callback_event("play:1"), "chat_id": None})
    await hass.async_block_till_done()
    assert service.callbacks == [] and calls["answer_callback_query"] == []


async def test_a_service_error_does_not_stop_the_listener(
    hass: HomeAssistant, listener, service: FakeService, calls: dict, caplog: pytest.LogCaptureFixture
) -> None:
    service.fail = True
    hass.bus.async_fire("telegram_text", text_event("watch one piece"))
    await hass.async_block_till_done()
    assert calls["send_message"] == []
    service.fail = False
    hass.bus.async_fire("telegram_text", text_event("watch one piece"))
    await hass.async_block_till_done()
    assert len(calls["send_message"]) == 1


async def test_a_rejected_telegram_call_is_logged_not_raised(
    hass: HomeAssistant, entry: MockConfigEntry, service: FakeService
) -> None:
    from homeassistant.exceptions import HomeAssistantError

    async_mock_service(
        hass, "telegram_bot", "send_message", raise_exception=HomeAssistantError("rate limited")
    )
    sender = ChannelSender(hass, [channel()])
    stop = TelegramListener(hass, entry, service, sender.channels).async_start()
    hass.bus.async_fire("telegram_text", text_event("watch one piece"))
    await hass.async_block_till_done()
    assert service.commands
    stop()


async def test_stopping_unsubscribes(
    hass: HomeAssistant, entry: MockConfigEntry, service: FakeService, calls: dict
) -> None:
    sender = ChannelSender(hass, [channel()])
    stop = TelegramListener(hass, entry, service, sender.channels).async_start()
    stop()
    stop()  # idempotent
    hass.bus.async_fire("telegram_text", text_event("watch one piece"))
    await hass.async_block_till_done()
    assert service.commands == []


async def test_the_handlers_are_callbacks_that_run_as_tasks_of_the_entry(
    hass: HomeAssistant, entry: MockConfigEntry, calls: dict
) -> None:
    release = asyncio.Event()

    class Slow(FakeService):
        async def command(self, text: str, chat_id: str, source: str) -> Reply:
            await release.wait()
            return await super().command(text, chat_id, source)

    slow = Slow()
    sender = ChannelSender(hass, [channel()])
    stop = TelegramListener(hass, entry, slow, sender.channels).async_start()
    hass.bus.async_fire("telegram_text", text_event("watch one piece"))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    (task,) = entry._background_tasks
    assert "telegram_text" in task.get_name()
    await entry._async_process_on_unload(hass)
    assert task.cancelled()
    release.set()
    assert slow.commands == [] and calls["send_message"] == []
    stop()
