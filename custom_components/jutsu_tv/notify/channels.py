"""Notification channels: where the runtime's messages go.

A channel is a ``channel`` config subentry (see ``flow_channel.py``). Three kinds exist:

* ``telegram_bot``: a chat of Home Assistant's Telegram bot integration. Gets inline keyboards and may also accept
  commands (``notify/telegram.py``).
* ``notify_entity``: any ``notify`` entity (``notify.send_message``), for example a phone's mobile app. Plain text.
* ``notify_service``: a legacy ``notify.<name>`` service. Plain text.

``ChannelSender`` implements the ``Sender`` of ``hub.HubNotifier``. A message has a ``kind`` (``const.KINDS``) and goes
to every channel that ticked it. A reply to a Telegram chat carries that chat's id and goes only there.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from homeassistant.core import HomeAssistant

from ..const import (
    CHANNEL_NOTIFY_ENTITY,
    CHANNEL_NOTIFY_SERVICE,
    CHANNEL_TELEGRAM_BOT,
    CONF_BOT_ENTRY_ID,
    CONF_CHANNEL_KIND,
    CONF_CHAT_ID,
    CONF_COMMANDS,
    CONF_ENTITY_ID,
    CONF_KINDS,
    CONF_SERVICE,
    KINDS,
)
from .telegram import TelegramChannel

_LOGGER = logging.getLogger(__name__)

NOTIFY_TITLE = "Jutsu TV"
VOICE_REPLIES = "voice_replies"
TELEGRAM_ONLY_KINDS = frozenset({VOICE_REPLIES})

TEST_MESSAGES = {
    "en": "Jutsu TV is connected. This channel now gets the notifications you choose.",
    "ru": "Jutsu TV подключён. Теперь в этот канал будут приходить выбранные вами уведомления.",
}

Keyboard = list[list[tuple[str, str]]] | list[list[list[str]]]


class SubentryLike(Protocol):
    """The parts of ``ConfigSubentry`` a channel is built from."""

    subentry_id: str
    title: str
    data: Mapping[str, Any]


def default_kinds() -> frozenset[str]:
    return frozenset(kind for kind, on in KINDS.items() if on)


def connected_message(language: str) -> str:
    return TEST_MESSAGES["ru" if language.lower().startswith("ru") else "en"]


def legacy_service_name(value: str) -> str:
    """``notify.mobile_app_pixel`` and ``mobile_app_pixel`` both name the service ``mobile_app_pixel``."""
    value = value.strip()
    return value.removeprefix("notify.")


@dataclass(frozen=True, slots=True)
class ChannelConfig:
    """One notification channel, as stored in its subentry."""

    id: str
    name: str
    kind: str
    kinds: frozenset[str] = field(default_factory=default_kinds)
    bot_entry_id: str = ""
    chat_id: str = ""
    commands: bool = True
    entity_id: str = ""
    service: str = ""

    @classmethod
    def from_subentry(cls, subentry: SubentryLike) -> ChannelConfig:
        data = subentry.data
        kind = str(data.get(CONF_CHANNEL_KIND) or "")
        raw_kinds = data.get(CONF_KINDS)
        kinds = default_kinds() if raw_kinds is None else frozenset(str(k) for k in raw_kinds)
        if kind != CHANNEL_TELEGRAM_BOT:
            kinds -= TELEGRAM_ONLY_KINDS
        return cls(
            id=str(subentry.subentry_id),
            name=str(subentry.title),
            kind=kind,
            kinds=kinds,
            bot_entry_id=str(data.get(CONF_BOT_ENTRY_ID) or ""),
            chat_id=str(data.get(CONF_CHAT_ID) or ""),
            commands=bool(data.get(CONF_COMMANDS, True)),
            entity_id=str(data.get(CONF_ENTITY_ID) or ""),
            service=legacy_service_name(str(data.get(CONF_SERVICE) or "")),
        )

    @property
    def is_telegram(self) -> bool:
        return self.kind == CHANNEL_TELEGRAM_BOT

    def wants(self, kind: str) -> bool:
        return kind in self.kinds

    def accepts_commands_from(self, bot_entry_id: str, chat_id: str) -> bool:
        return (
            self.is_telegram
            and self.commands
            and self.bot_entry_id == bot_entry_id
            and self.chat_id == str(chat_id)
        )


def channels_from_subentries(subentries: Iterable[SubentryLike]) -> list[ChannelConfig]:
    return [ChannelConfig.from_subentry(sub) for sub in subentries]


class DeliveryError(Exception):
    """Channels wanted a message and every one of them failed to take it."""


class ChannelSender:
    """Delivers messages to the channels. A failing channel is logged and skipped; ``send`` raises ``DeliveryError``
    only when every channel that wanted the message failed."""

    def __init__(self, hass: HomeAssistant, channels: Iterable[ChannelConfig] = ()) -> None:
        self._hass = hass
        # Mutated in place by ``update`` so a ``TelegramListener`` holding this list sees changes at once.
        self.channels: list[ChannelConfig] = list(channels)
        self.last_delivery: dict[str, datetime] = {}
        self.last_error: dict[str, str] = {}

    def update(self, channels: Iterable[ChannelConfig]) -> None:
        self.channels[:] = list(channels)

    async def send(
        self,
        text: str,
        *,
        keyboard: Keyboard | None = None,
        kind: str,
        chat_id: str | None = None,
        bot_entry_id: str | None = None,
    ) -> int:
        """Send to the channels that want ``kind`` (or to the chat a reply belongs to).

        Returns the number of deliveries: ``0`` means no channel wanted the message. Raises ``DeliveryError`` when
        at least one channel wanted it and none took it, so the caller can retry later."""
        if not text:
            return 0
        targets = self._targets(kind, chat_id, bot_entry_id)
        delivered = 0
        for channel in targets:
            # Buttons are answered only by channels that take commands; the others get the plain text.
            channel_keyboard = keyboard if channel.is_telegram and channel.commands else None
            if await self.send_to(channel, text, keyboard=channel_keyboard):
                delivered += 1
        if targets and not delivered:
            raise DeliveryError(f"no channel took the {kind!r} message")
        return delivered

    async def send_to(self, channel: ChannelConfig, text: str, *, keyboard: Keyboard | None = None) -> bool:
        """Send to one channel; returns whether it was delivered."""
        try:
            if channel.is_telegram:
                await TelegramChannel(self._hass, channel.bot_entry_id, channel.chat_id).send(text, keyboard)
            elif channel.kind == CHANNEL_NOTIFY_ENTITY:
                await self._hass.services.async_call(
                    "notify",
                    "send_message",
                    {"entity_id": channel.entity_id, "message": text},
                    blocking=True,
                )
            elif channel.kind == CHANNEL_NOTIFY_SERVICE:
                await self._hass.services.async_call(
                    "notify",
                    channel.service,
                    {"message": text, "title": NOTIFY_TITLE},
                    blocking=True,
                )
            else:
                _LOGGER.warning("event=notify.unknown_channel channel=%s kind=%s", channel.name, channel.kind)
                return False
        except Exception as err:  # noqa: BLE001 - one broken channel must not stop the others
            self.last_error[channel.id] = str(err)
            _LOGGER.warning(
                "event=notify.failed channel=%s kind=%s error=%s", channel.name, channel.kind, err
            )
            return False
        self.last_delivery[channel.id] = datetime.now(UTC)
        self.last_error.pop(channel.id, None)
        return True

    async def send_test(self, channel: ChannelConfig) -> bool:
        return await self.send_to(channel, connected_message(self._hass.config.language))

    def _targets(
        self, kind: str, chat_id: str | None, bot_entry_id: str | None = None
    ) -> list[ChannelConfig]:
        if chat_id:
            # A reply belongs to the chat that asked (of the bot that received it), whatever that chat ticked.
            return [
                c
                for c in self.channels
                if c.is_telegram
                and c.chat_id == str(chat_id)
                and (not bot_entry_id or c.bot_entry_id == bot_entry_id)
            ]
        targets = [c for c in self.channels if c.wants(kind)]
        if not targets:
            _LOGGER.debug("event=notify.no_channel kind=%s", kind)
        return targets
