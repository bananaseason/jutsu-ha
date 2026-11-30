"""StateHub: the runtime's state payload, held per logical key and fanned out to the entities.

The service builds one payload (``Service.ha_state()`` and the partial pushes of single keys):
``{"entities": {key: {"state": str, "attributes": dict}}, "settings": {...}, "following": [...]}``.
``HubNotifier.push_state`` hands it to the hub; the hub keeps the latest ``(state, attributes)`` per key and sends a
dispatcher signal per changed key. Entities read ``hub.get(key)`` when added and on every signal of their key.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import signal

_LOGGER = logging.getLogger(__name__)

SETTINGS_KEY = "settings"
FOLLOWING_KEY = "following"


class StateHub:
    """Latest ``(state, attributes)`` per key for one config entry."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self._items: dict[str, tuple[str, dict[str, Any]]] = {}
        self.settings: dict[str, Any] = {}
        self.following: list[Any] = []

    @callback
    def update(self, payload: dict[str, Any]) -> set[str]:
        """Store a payload; returns the keys whose value changed (each got a signal)."""
        changed: set[str] = set()
        for key, item in (payload.get("entities") or {}).items():
            if not isinstance(item, dict):
                continue
            value = (str(item.get("state", "")), dict(item.get("attributes") or {}))
            if self._items.get(key) != value:
                self._items[key] = value
                changed.add(key)
        if SETTINGS_KEY in payload:
            settings = dict(payload[SETTINGS_KEY] or {})
            if settings != self.settings:
                self.settings = settings
                changed.add(SETTINGS_KEY)
        if FOLLOWING_KEY in payload:
            following = list(payload[FOLLOWING_KEY] or [])
            if following != self.following:
                self.following = following
                changed.add(FOLLOWING_KEY)
        for key in changed:
            async_dispatcher_send(self.hass, signal(self.entry_id, key))
        return changed

    @callback
    def get(self, key: str) -> tuple[str, dict[str, Any]] | None:
        return self._items.get(key)

    @callback
    def keys(self) -> list[str]:
        return sorted(self._items)

    @callback
    def sizes(self) -> dict[str, int]:
        """Approximate attribute sizes per key (diagnostics)."""
        return {key: len(repr(attrs)) for key, (_, attrs) in self._items.items()}


class Sender(Protocol):
    """Where messages go (the notification channels)."""

    async def send(
        self,
        text: str,
        *,
        keyboard: list[list[tuple[str, str]]] | None = None,
        kind: str,
        chat_id: str | None = None,
        bot_entry_id: str | None = None,
    ) -> int:
        """Deliver; returns the number of channels that took it (``0``: none wanted it). Raises when channels
        wanted it and every one failed."""
        ...


class NullSender:
    """Sender with no channels: messages are only logged."""

    async def send(
        self,
        text: str,
        *,
        keyboard: list[list[tuple[str, str]]] | None = None,
        kind: str,
        chat_id: str | None = None,
        bot_entry_id: str | None = None,
    ) -> int:
        _LOGGER.debug("event=notify.dropped kind=%s chars=%d", kind, len(text))
        return 0


class HubNotifier:
    """The runtime's ``Notifier``: messages to the channels, state payloads to the hub."""

    def __init__(self, hub: StateHub, sender: Sender | None = None) -> None:
        self.hub = hub
        self.sender: Sender = sender or NullSender()

    async def send(
        self,
        text: str,
        *,
        keyboard: list[list[tuple[str, str]]] | None = None,
        kind: str = "reply",
        chat_id: str | None = None,
        bot_entry_id: str | None = None,
    ) -> int:
        return await self.sender.send(
            text, keyboard=keyboard, kind=kind, chat_id=chat_id, bot_entry_id=bot_entry_id
        )

    async def push_state(self, state: dict[str, Any]) -> set[str] | None:
        self.hub.update(state)
        return None  # nothing is ever "created": the entities exist from setup on
