"""Sensors and the login binary sensor follow the hub; ids come from the English names."""

from __future__ import annotations

from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.jutsu_tv.const import DOMAIN

from .entity_fakes import push, setup_entry

SENSOR_IDS = {
    "now_playing": "sensor.jutsu_tv_now_playing",
    "continue_watching": "sensor.jutsu_tv_continue_watching",
    "new_episodes": "sensor.jutsu_tv_new_episodes",
    "following": "sensor.jutsu_tv_following",
    "library": "sensor.jutsu_tv_library",
    "recent": "sensor.jutsu_tv_recent",
    "recommendations": "sensor.jutsu_tv_recommendations",
    "selected_anime": "sensor.jutsu_tv_selected_anime",
    "search_results": "sensor.jutsu_tv_search_results",
    "catalog_results": "sensor.jutsu_tv_catalog_results",
    "catalog_filters": "sensor.jutsu_tv_catalog_filters",
}


async def test_entity_ids_unique_ids_and_device(hass: HomeAssistant) -> None:
    entry, _ = await setup_entry(hass, ["sensor", "binary_sensor"])
    registry = er.async_get(hass)
    for key, entity_id in SENSOR_IDS.items():
        item = registry.async_get(entity_id)
        assert item is not None, entity_id
        assert item.unique_id == f"user42_{key}"
        assert item.translation_key == key
    assert registry.async_get("binary_sensor.jutsu_tv_sign_in").unique_id == "user42_login"

    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, "user42"), entry.entry_id)
    assert device is not None
    assert device.name == "Jutsu TV"
    assert device.manufacturer == "jut.su"
    assert device.entry_type is dr.DeviceEntryType.SERVICE


async def test_sensor_follows_the_hub(hass: HomeAssistant) -> None:
    _, runtime = await setup_entry(hass, ["sensor"])
    assert hass.states.get("sensor.jutsu_tv_new_episodes").state == STATE_UNKNOWN

    push(runtime, new_episodes=("2", {"items": [{"slug": "a"}, {"slug": "b"}]}))
    await hass.async_block_till_done()
    state = hass.states.get("sensor.jutsu_tv_new_episodes")
    assert state.state == "2"
    assert state.attributes["items"] == [{"slug": "a"}, {"slug": "b"}]

    push(runtime, new_episodes=("0", {"items": []}))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.jutsu_tv_new_episodes").state == "0"


async def test_now_playing_and_selected_anime_keep_text_states(hass: HomeAssistant) -> None:
    _, runtime = await setup_entry(hass, ["sensor"])
    push(
        runtime,
        now_playing=("playing", {"slug": "onepiece", "start": {"phase": ""}}),
        selected_anime=("onepiece", {"slug": "onepiece"}),
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.jutsu_tv_now_playing").state == "playing"
    assert hass.states.get("sensor.jutsu_tv_now_playing").attributes["start"] == {"phase": ""}
    assert hass.states.get("sensor.jutsu_tv_selected_anime").state == "onepiece"


async def test_following_comes_from_the_hub_list(hass: HomeAssistant) -> None:
    _, runtime = await setup_entry(hass, ["sensor"])
    push(runtime, following=[{"slug": "a", "title": "A"}])
    await hass.async_block_till_done()
    state = hass.states.get("sensor.jutsu_tv_following")
    assert state.state == "1"
    assert state.attributes["items"] == [{"slug": "a", "title": "A"}]


async def test_every_sensor_attribute_is_unrecorded(hass: HomeAssistant) -> None:
    await setup_entry(hass, ["sensor"])
    entities = {e.entity_id: e for e in hass.data["sensor"].entities}
    assert set(entities) == set(SENSOR_IDS.values())
    for entity in entities.values():
        # the recorder reads the combined set: "*" excludes every attribute
        assert "*" in entity._Entity__combined_unrecorded_attributes


async def test_login_binary_sensor(hass: HomeAssistant) -> None:
    _, runtime = await setup_entry(hass, ["binary_sensor"])
    assert hass.states.get("binary_sensor.jutsu_tv_sign_in").state == STATE_UNKNOWN
    push(runtime, login=("on", {}))
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.jutsu_tv_sign_in")
    assert state.state == "on"
    assert "device_class" not in state.attributes
    push(runtime, login=("off", {}))
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.jutsu_tv_sign_in").state == "off"
