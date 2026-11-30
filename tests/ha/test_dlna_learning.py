"""A DLNA target added while its TV was off learns the renderer when an episode starts, and keeps playing."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.jutsu_tv import runtime
from custom_components.jutsu_tv.playback.discovery import RendererInfo
from tests.ha.site_fakes import dependencies, fake_jutsu, site  # noqa: F401 - fixtures
from tests.ha.test_init import make_entry, setup, target

UDN = "uuid:abc-123"
LOCATION = "http://192.0.2.10:1234/desc.xml"


async def test_the_udn_is_found_at_start_and_stored_without_a_reload(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    sub = target()
    sub["data"]["method"] = "dlna"
    entry = make_entry(hass, subentries=[sub])
    await setup(hass, entry)
    first = entry.runtime_data
    (subentry,) = entry.subentries.values()
    assert not subentry.data.get("dlna_udn")

    asked: list[str] = []

    async def renderer(hass_: HomeAssistant, entity_id: str) -> RendererInfo:
        asked.append(entity_id)
        return RendererInfo(UDN, LOCATION, "TV")

    monkeypatch.setattr(runtime, "async_renderer_for_entity", renderer)
    player = first.targets["living_room"].players[0]
    assert await player._locate() == LOCATION  # what the start does when the stored location is empty
    await hass.async_block_till_done()

    assert asked == ["media_player.tv"]
    assert entry.subentries[subentry.subentry_id].data["dlna_udn"] == UDN
    # the update did not reload the entry: the runtime that is playing is still the one running
    assert entry.state is ConfigEntryState.LOADED and entry.runtime_data is first
    assert not first.reload_pending
    assert await hass.config_entries.async_unload(entry.entry_id)
