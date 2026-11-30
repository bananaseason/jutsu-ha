"""Switches, the default-TV select and the buttons call the service and follow the hub settings."""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.jutsu_tv.core.models import Reply

from .entity_fakes import FakeService, push, setup_entry

SWITCHES = {
    "switch.jutsu_tv_autoplay": ("autoplay", "autoplay"),
    "switch.jutsu_tv_skip_openings": ("skip_openings", "skip_opening"),
    "switch.jutsu_tv_skip_endings": ("skip_endings", "skip_ending"),
}


async def test_switches_ids_and_state_from_settings(hass: HomeAssistant) -> None:
    _, runtime = await setup_entry(hass, ["switch"])
    registry = er.async_get(hass)
    for entity_id, (key, _) in SWITCHES.items():
        assert registry.async_get(entity_id).unique_id == f"user42_{key}"
    push(runtime, settings={"autoplay": True, "skip_opening": False, "skip_ending": True})
    await hass.async_block_till_done()
    assert hass.states.get("switch.jutsu_tv_autoplay").state == "on"
    assert hass.states.get("switch.jutsu_tv_skip_openings").state == "off"
    assert hass.states.get("switch.jutsu_tv_skip_endings").state == "on"


@pytest.mark.parametrize("entity_id", list(SWITCHES))
async def test_switch_commands_reach_the_service(hass: HomeAssistant, entity_id: str) -> None:
    service = FakeService()
    await setup_entry(hass, ["switch"], service=service)
    setting = SWITCHES[entity_id][1]
    await hass.services.async_call("switch", "turn_on", {"entity_id": entity_id}, blocking=True)
    await hass.services.async_call("switch", "turn_off", {"entity_id": entity_id}, blocking=True)
    assert service.calls == [
        ("set_settings", (), {setting: True}),
        ("set_settings", (), {setting: False}),
    ]


async def test_refused_reply_surfaces_as_an_error(hass: HomeAssistant) -> None:
    service = FakeService()
    service.reply = Reply(True, "Not now", ok=False)
    await setup_entry(hass, ["switch"], service=service)
    with pytest.raises(HomeAssistantError, match="Not now"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": "switch.jutsu_tv_autoplay"}, blocking=True
        )


async def test_default_tv_select(hass: HomeAssistant) -> None:
    service = FakeService()
    _, runtime = await setup_entry(hass, ["select"], service=service)
    assert er.async_get(hass).async_get("select.jutsu_tv_default_tv").unique_id == "user42_default_tv"
    push(runtime, settings={"target": "bedroom"})
    await hass.async_block_till_done()
    state = hass.states.get("select.jutsu_tv_default_tv")
    assert state.state == "Bedroom"
    assert state.attributes["options"] == ["Living room", "Bedroom"]

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.jutsu_tv_default_tv", "option": "Living room"},
        blocking=True,
    )
    assert service.calls == [("set_settings", (), {"target": "living_room"})]


async def test_buttons_run_in_the_background(hass: HomeAssistant) -> None:
    service = FakeService()
    release = asyncio.Event()

    async def slow_sync(**kwargs):
        await release.wait()
        return Reply(True, "ok")

    service.sync_library = slow_sync  # type: ignore[method-assign]
    await setup_entry(hass, ["button"], service=service)
    registry = er.async_get(hass)
    assert registry.async_get("button.jutsu_tv_refresh_sign_in").unique_id == "user42_relogin"
    assert registry.async_get("button.jutsu_tv_sync_library").unique_id == "user42_sync_library"

    # the press returns while the library sync is still running
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.jutsu_tv_sync_library"}, blocking=True
    )
    assert not release.is_set()
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.jutsu_tv_refresh_sign_in"}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=False)
    assert service.names() == ["relogin"]
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
