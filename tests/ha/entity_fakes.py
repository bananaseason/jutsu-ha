"""A fake runtime (real StateHub, recording service) to set up the entity platforms without the full integration."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.jutsu_tv.const import DOMAIN
from custom_components.jutsu_tv.core.models import Reply
from custom_components.jutsu_tv.hub import StateHub

TARGETS = [
    SimpleNamespace(
        key="living_room", name="Living room", default=True, method="dlna", dlna_location="http://tv/d.xml"
    ),
    SimpleNamespace(key="bedroom", name="Bedroom", default=False, method="cast", dlna_location=None),
]


class FakeService:
    """Records every call as ``(name, args, kwargs)``; ``reply`` is what each call answers."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.reply = Reply(True, "ok")
        self.search_items: list[dict[str, Any]] = []
        self.tracker = SimpleNamespace(session=None)
        self.health_payload: dict[str, Any] = {"ok": True, "version": "0.1.0", "last_error": None}

    def _call(self, name: str) -> Callable[..., Awaitable[Reply]]:
        async def call(*args: Any, **kwargs: Any) -> Reply:
            self.calls.append((name, args, kwargs))
            return self.reply

        return call

    def __getattr__(self, name: str) -> Callable[..., Awaitable[Reply]]:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._call(name)

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]

    async def start_request(self, request: Awaitable[Reply]) -> Reply:
        return await request

    async def library_search(self, q: str) -> dict[str, Any]:
        self.calls.append(("library_search", (q,), {}))
        return {"q": q, "items": self.search_items}

    def health(self) -> dict[str, Any]:
        return self.health_payload


async def setup_entry(
    hass: HomeAssistant, platforms: list[str], *, service: FakeService | None = None
) -> tuple[ConfigEntry, SimpleNamespace]:
    """Add a config entry whose ``runtime_data`` is a fake runtime and forward ``platforms`` to the integration."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="user42",
        title="vi***",
        data={"username": "viewer", "password": "secret"},
    )
    entry.add_to_hass(hass)
    # the integration counts as set up (its dependencies and lifecycle are not under test here)
    hass.config.components.update(("frontend", "http", "panel_custom", "ssdp", DOMAIN))
    if getattr(hass, "http", None) is None:
        hass.http = MagicMock()  # the media_player component registers its image view
    runtime = SimpleNamespace(
        service=service or FakeService(),
        hub=StateHub(hass, entry.entry_id),
        cfg=SimpleNamespace(targets=list(TARGETS)),
        proxy=None,
    )

    entry.runtime_data = runtime
    # platforms are forwarded to a loaded entry; the integration's own setup (config flow, runtime)
    # is not under test here
    entry.mock_state(hass, ConfigEntryState.LOADED)
    await hass.config_entries.async_forward_entry_setups(entry, platforms)
    await hass.async_block_till_done()
    return entry, runtime


def push(runtime: SimpleNamespace, **keys: Any) -> None:
    """Hand the hub a payload: ``key=(state, attributes)``; ``settings`` / ``following`` are passed as they are."""
    payload: dict[str, Any] = {"entities": {}}
    for key, value in keys.items():
        if key in ("settings", "following"):
            payload[key] = value
        else:
            state, attrs = value
            payload["entities"][key] = {"state": state, "attributes": attrs}
    runtime.hub.update(payload)


async def settle(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Let the background tasks of the entry (starts, Telegram handlers) finish."""
    await hass.async_block_till_done()
    if tasks := list(entry._background_tasks):
        await asyncio.wait(tasks, timeout=2)
    await hass.async_block_till_done()
