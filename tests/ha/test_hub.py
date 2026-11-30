"""StateHub keeps the latest value per key and signals only the keys that changed."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from custom_components.jutsu_tv.const import signal
from custom_components.jutsu_tv.hub import HubNotifier, StateHub


async def test_update_signals_changed_keys_only(hass: HomeAssistant) -> None:
    hub = StateHub(hass, "entry1")
    seen: list[str] = []
    for key in ("now_playing", "library", "settings"):
        async_dispatcher_connect(hass, signal("entry1", key), lambda key=key: seen.append(key))

    payload = {
        "entities": {"now_playing": {"state": "idle", "attributes": {"anime": None}}},
        "settings": {"autoplay": True},
    }
    assert hub.update(payload) == {"now_playing", "settings"}
    await hass.async_block_till_done()
    assert sorted(seen) == ["now_playing", "settings"]
    assert hub.get("now_playing") == ("idle", {"anime": None})
    assert hub.settings == {"autoplay": True}

    seen.clear()
    assert hub.update(payload) == set()
    await hass.async_block_till_done()
    assert seen == []


async def test_notifier_pushes_to_the_hub_and_sends_to_the_sender(hass: HomeAssistant) -> None:
    hub = StateHub(hass, "entry1")
    sent: list[tuple[str, str]] = []

    class Sender:
        async def send(self, text, *, keyboard=None, kind, chat_id=None, bot_entry_id=None):
            sent.append((kind, text))
            return 1

    notifier = HubNotifier(hub, Sender())
    assert await notifier.push_state({"entities": {"login": {"state": "on"}}}) is None
    assert hub.get("login") == ("on", {})
    assert await notifier.send("hello", kind="new_episode") == 1
    assert sent == [("new_episode", "hello")]
