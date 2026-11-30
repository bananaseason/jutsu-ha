"""Telegram through Home Assistant's own ``telegram_bot`` integration.

``TelegramChannel`` sends, edits and answers in one chat with the bot's services. ``TelegramListener`` turns the
bot's events (``telegram_text``, ``telegram_command``, ``telegram_callback``) of the chats a channel has opened for
commands into ``Service.command`` / ``Service.callback`` calls and writes the answers back. Texts that are not anime
commands are never answered here: they are passed on as the ``jutsu_tv_unhandled_text`` event, so the chat can be
shared with an assistant.

The bot's own allowed-chat list already drops every other chat; the listener additionally ignores chats that no
channel with ``commands`` on belongs to, and callback data that is not ours.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Protocol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback

from ..const import DOMAIN, EVENT_UNHANDLED_TEXT

if TYPE_CHECKING:
    from .channels import ChannelConfig

_LOGGER = logging.getLogger(__name__)

BOT_DOMAIN = "telegram_bot"
BOT_CHAT_SUBENTRY = "allowed_chat_ids"  # the bot's subentry type; its data holds ``chat_id``

EVENT_TEXT = "telegram_text"
EVENT_COMMAND = "telegram_command"
EVENT_CALLBACK = "telegram_callback"

PARSE_MODE = "plain_text"  # /watch_<slug>_<n> links contain underscores; Markdown would swallow them
CALLBACK_PREFIXES = ("lib:", "play:", "home:", "cat:", "rec:")
# Buttons that start playback or hit the site: the spinner on the button is stopped before the work begins.
SLOW_CALLBACKS = ("play:", "home:p:", "home:n:", "cat:w:", "lib:w:", "lib:1:", "rec:play:", "rec:more")

Keyboard = Sequence[Sequence[Sequence[str]]]


def _rows(keyboard: Keyboard | None) -> list[list[list[str]]] | None:
    if not keyboard:
        return None
    return [[[str(text), str(data)] for text, data in row] for row in keyboard]


def _chat(chat_id: str | int) -> int:
    try:
        return int(chat_id)
    except ValueError as err:
        raise ValueError(f"not a Telegram chat id: {chat_id!r}") from err


class TelegramChannel:
    """One chat of one bot."""

    def __init__(self, hass: HomeAssistant, bot_entry_id: str, chat_id: str | int) -> None:
        self._hass = hass
        self._bot = bot_entry_id
        self._chat = chat_id

    def _target(self) -> dict[str, Any]:
        return {"config_entry_id": self._bot, "chat_id": _chat(self._chat)}

    async def send(self, text: str, keyboard: Keyboard | None = None) -> None:
        data: dict[str, Any] = {**self._target(), "message": text, "parse_mode": PARSE_MODE}
        if rows := _rows(keyboard):
            data["inline_keyboard"] = rows
        await self._hass.services.async_call(BOT_DOMAIN, "send_message", data, blocking=True)

    async def edit(self, message_id: int | str, text: str, keyboard: Keyboard | None = None) -> None:
        data: dict[str, Any] = {
            **self._target(),
            "message_id": int(message_id),
            "message": text,
            "parse_mode": PARSE_MODE,
        }
        if rows := _rows(keyboard):
            data["inline_keyboard"] = rows
        await self._hass.services.async_call(BOT_DOMAIN, "edit_message", data, blocking=True)

    async def answer(self, callback_query_id: int | str, text: str = "", *, alert: bool = False) -> None:
        data: dict[str, Any] = {
            "config_entry_id": self._bot,
            "callback_query_id": int(callback_query_id),
            "message": text,
            "show_alert": alert,
        }
        await self._hass.services.async_call(BOT_DOMAIN, "answer_callback_query", data, blocking=True)


class _Reply(Protocol):
    handled: bool
    text: str
    ok: bool
    keyboard: Any
    edit: bool
    toast: str


class _Service(Protocol):
    async def command(self, text: str, chat_id: str, source: str) -> _Reply: ...

    async def callback(self, data: str, chat_id: str = "", message_id: str | int | None = None) -> _Reply: ...


def event_text(event_type: str, data: Mapping[str, Any]) -> str:
    """The text a user typed: the message itself, or a slash command with its arguments."""
    if event_type == EVENT_COMMAND:
        command = str(data.get("command") or "").split("@", 1)[0]
        args = [str(a) for a in data.get("args") or []]
        return " ".join([command, *args]).strip()
    return str(data.get("text") or "").strip()


class TelegramListener:
    """Routes the bot's events of the command chats into the service."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        service: _Service,
        channels: Iterable[ChannelConfig],
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._service = service
        # Read on every event: a list updated in place (``ChannelSender.update``) takes effect without a restart.
        self._channels = channels

    def async_start(self) -> Callable[[], None]:
        """Subscribe to the bot events; the returned function unsubscribes."""
        bus = self._hass.bus
        unsubscribers = [
            bus.async_listen(EVENT_TEXT, self._on_text, event_filter=self._is_ours),
            bus.async_listen(EVENT_COMMAND, self._on_text, event_filter=self._is_ours),
            bus.async_listen(EVENT_CALLBACK, self._on_callback, event_filter=self._is_our_callback),
        ]

        @callback
        def stop() -> None:
            while unsubscribers:
                unsubscribers.pop()()

        return stop

    # ----------------------------------------------------------------------------------------------- matching
    def _channel_for(self, data: Mapping[str, Any]) -> ChannelConfig | None:
        bot = data.get("bot")
        chat_id = data.get("chat_id")
        if not isinstance(bot, Mapping) or chat_id is None:
            return None
        bot_entry_id = str(bot.get("config_entry_id") or "")
        for channel in self._channels:
            if channel.accepts_commands_from(bot_entry_id, str(chat_id)):
                return channel
        return None

    @callback
    def _is_ours(self, data: Mapping[str, Any]) -> bool:
        return self._channel_for(data) is not None

    @callback
    def _is_our_callback(self, data: Mapping[str, Any]) -> bool:
        payload = str(data.get("data") or "")
        return payload.startswith(CALLBACK_PREFIXES) and self._channel_for(data) is not None

    def _telegram(self, channel: ChannelConfig) -> TelegramChannel:
        return TelegramChannel(self._hass, channel.bot_entry_id, channel.chat_id)

    # ----------------------------------------------------------------------------------------- text, commands
    @callback
    def _on_text(self, event: Event) -> None:
        """Start the work as a background task of the entry: unloading the entry cancels it."""
        self._entry.async_create_background_task(
            self._hass, self._handle_text(event), f"{DOMAIN}.telegram_text"
        )

    async def _handle_text(self, event: Event) -> None:
        data = event.data
        channel = self._channel_for(data)
        text = event_text(event.event_type, data)
        if channel is None or not text:
            return
        try:
            reply = await self._service.command(text, channel.chat_id, "telegram")
        except Exception:
            _LOGGER.exception("event=telegram.command_failed channel=%s", channel.name)
            return
        if not reply.handled:
            self._fire_unhandled(channel, data, text)
            return
        if reply.text:
            await self._safely(self._telegram(channel).send(reply.text, reply.keyboard), "send", channel)

    def _fire_unhandled(self, channel: ChannelConfig, data: Mapping[str, Any], text: str) -> None:
        user = " ".join(str(data[k]) for k in ("from_first", "from_last") if data.get(k))
        payload = {
            **data,
            "text": text,
            "message_id": data.get("id"),
            "user_name": user,
            "channel": channel.name,
            "config_entry_id": channel.bot_entry_id,
        }
        self._hass.bus.async_fire(EVENT_UNHANDLED_TEXT, payload)

    # ---------------------------------------------------------------------------------------------- callbacks
    @callback
    def _on_callback(self, event: Event) -> None:
        self._entry.async_create_background_task(
            self._hass, self._handle_callback(event), f"{DOMAIN}.telegram_callback"
        )

    async def _handle_callback(self, event: Event) -> None:
        data = event.data
        channel = self._channel_for(data)
        payload = str(data.get("data") or "")
        if channel is None or not payload.startswith(CALLBACK_PREFIXES):
            return
        telegram = self._telegram(channel)
        query_id = data.get("id")
        message = data.get("message") if isinstance(data.get("message"), Mapping) else {}
        message_id = message.get("message_id")
        answered = False

        async def answer(text: str = "", *, alert: bool = False) -> None:
            nonlocal answered
            if answered or query_id is None:
                return
            answered = True
            await self._safely(telegram.answer(query_id, text, alert=alert), "answer", channel)

        if payload.startswith(SLOW_CALLBACKS):
            await answer()
        try:
            reply = await self._service.callback(payload, channel.chat_id, message_id)
        except Exception:
            _LOGGER.exception("event=telegram.callback_failed channel=%s", channel.name)
            await answer()
            return
        if not reply.handled:
            await answer()
            return
        if reply.text:
            if reply.edit and message_id is not None:
                await self._safely(telegram.edit(message_id, reply.text, reply.keyboard), "edit", channel)
            else:
                await self._safely(telegram.send(reply.text, reply.keyboard), "send", channel)
        await answer(reply.toast, alert=bool(reply.toast) and not reply.ok)

    @staticmethod
    async def _safely(call: Awaitable[None], what: str, channel: ChannelConfig) -> None:
        try:
            await call
        except Exception as err:  # noqa: BLE001 - a rate-limited or rejected message must not stop the listener
            _LOGGER.warning("event=telegram.%s_failed channel=%s error=%s", what, channel.name, err)
