"""The sidebar panel and its static files: what is registered, with which config, and how it follows renames."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from homeassistant.components import frontend
from homeassistant.components.frontend import DATA_PANELS
from homeassistant.config_entries import ConfigEntryState, ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry

from custom_components.jutsu_tv import panel
from custom_components.jutsu_tv.const import DOMAIN, VERSION


def target(key: str, name: str, *, default: bool = False) -> ConfigSubentryData:
    return ConfigSubentryData(
        data={"key": key, "name": name, "default": default},
        subentry_type="target",
        title=name,
        unique_id=key,
    )


def make_entry(
    hass: HomeAssistant,
    *,
    options: dict[str, Any] | None = None,
    subentries: list[ConfigSubentryData] | None = None,
    unique_id: str = "12345",
    title: str = "jut.su",
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=title,
        unique_id=unique_id,
        options=options or {},
        subentries_data=subentries or [],
    )
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    return entry


def add_entities(hass: HomeAssistant, entry: MockConfigEntry, *pairs: tuple[str, str]) -> dict[str, str]:
    """Create ``(platform, key)`` entities the way the platforms do (unique id ``<account>_<key>``)."""
    registry = er.async_get(hass)
    made = {}
    for platform, key in pairs:
        item = registry.async_get_or_create(
            platform,
            DOMAIN,
            f"{entry.unique_id}_{key}",
            config_entry=entry,
            suggested_object_id=f"jutsu_tv_{key}",
        )
        made[key] = item.entity_id
    return made


def registered(hass: HomeAssistant, url_path: str = "jutsu-tv") -> Any:
    return hass.data.get(DATA_PANELS, {}).get(url_path)


# --- static files -----------------------------------------------------------------------------------------------


async def test_the_frontend_folder_is_served_once(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, "http", {})
    await panel.async_register_static(hass)
    served = [r.canonical for r in hass.http.app.router.resources()]
    assert panel.STATIC_URL in served
    await panel.async_register_static(hass)  # a second call (a second account, a reload) changes nothing
    assert [r.canonical for r in hass.http.app.router.resources()] == served
    assert (panel.FRONTEND_DIR / panel.MODULE_FILE).is_file()


async def test_the_panel_module_is_served_without_a_login(
    hass: HomeAssistant, hass_client_no_auth: Any
) -> None:
    assert await async_setup_component(hass, "http", {})
    await panel.async_register_static(hass)
    client = await hass_client_no_auth()
    response = await client.get(f"{panel.STATIC_URL}/{panel.MODULE_FILE}?v={VERSION}")
    assert response.status == 200
    assert "jutsu-tv-panel" in await response.text()


# --- registration -----------------------------------------------------------------------------------------------


async def test_the_panel_is_registered_with_a_config_of_entity_ids_and_tvs(hass: HomeAssistant) -> None:
    entry = make_entry(
        hass,
        options={"locale": "ru", "panel_url_path": "anime", "panel_title": "Аниме"},
        subentries=[target("living_room", "Living room"), target("bedroom", "Bedroom", default=True)],
    )
    ids = add_entities(
        hass,
        entry,
        ("sensor", "library"),
        ("sensor", "now_playing"),
        ("media_player", "player"),
        ("switch", "autoplay"),
        ("select", "default_tv"),
        ("button", "relogin"),
        ("binary_sensor", "login"),
    )
    await panel.async_register_panel(hass, entry)

    registration = registered(hass, "anime")
    assert registration.component_name == "custom"
    assert registration.sidebar_title == "Аниме"
    assert registration.sidebar_icon == "mdi:television-play"
    assert registration.require_admin is False
    config = registration.config
    assert config["entry_id"] == entry.entry_id
    assert config["lang"] == "ru"
    assert config["version"] == VERSION
    assert config["entities"] == ids  # only the entities that exist, by the panel's keys
    assert config["targets"] == [
        {"key": "living_room", "name": "Living room"},
        {"key": "bedroom", "name": "Bedroom"},
    ]
    assert config["default_target"] == "bedroom"
    custom = config["_panel_custom"]
    assert custom["name"] == panel.WEBCOMPONENT
    assert custom["module_url"] == f"/jutsu_tv_static/jutsu-tv-panel.js?v={VERSION}"
    assert custom["handle_safe_area"] is True


async def test_defaults_when_the_options_say_nothing(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    await panel.async_register_panel(hass, entry)
    registration = registered(hass)  # the default path
    assert registration.sidebar_title == "Anime"
    assert registration.config["lang"] == "en"  # from Home Assistant's language
    assert registration.config["targets"] == [] and registration.config["default_target"] == ""
    assert registration.config["entities"] == {}


async def test_the_first_tv_is_the_default_when_none_is_marked(hass: HomeAssistant) -> None:
    entry = make_entry(hass, subentries=[target("lg", "LG"), target("cast", "Chromecast")])
    await panel.async_register_panel(hass, entry)
    assert registered(hass).config["default_target"] == "lg"


async def test_other_subentries_are_not_tvs(hass: HomeAssistant) -> None:
    channel = ConfigSubentryData(
        data={"kind": "notify_entity"}, subentry_type="channel", title="Phone", unique_id="phone"
    )
    entry = make_entry(hass, subentries=[channel, target("lg", "LG")])
    await panel.async_register_panel(hass, entry)
    assert registered(hass).config["targets"] == [{"key": "lg", "name": "LG"}]


async def test_options_kept_inside_sections_are_read_too(hass: HomeAssistant) -> None:
    entry = make_entry(
        hass, options={"general": {"locale": "ru", "panel_url_path": "shows", "panel_title": "Shows"}}
    )
    await panel.async_register_panel(hass, entry)
    registration = registered(hass, "shows")
    assert registration.sidebar_title == "Shows"
    assert registration.config["lang"] == "ru"


async def test_the_language_falls_back_to_english_for_an_unsupported_one(hass: HomeAssistant) -> None:
    hass.config.language = "de"
    entry = make_entry(hass)
    await panel.async_register_panel(hass, entry)
    assert registered(hass).config["lang"] == "en"
    hass.config.language = "ru-RU"
    other = make_entry(hass, unique_id="2", options={"panel_url_path": "other"})
    await panel.async_register_panel(hass, other)
    assert registered(hass, "other").config["lang"] == "ru"


async def test_a_unique_id_key_variant_is_found(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    ids = add_entities(hass, entry, ("switch", "skip_openings"), ("switch", "skip_ending"))
    await panel.async_register_panel(hass, entry)
    entities = registered(hass).config["entities"]
    assert entities["skip_opening"] == ids["skip_openings"]
    assert entities["skip_ending"] == ids["skip_ending"]


async def test_show_panel_off_registers_nothing_and_removes_an_earlier_panel(hass: HomeAssistant) -> None:
    entry = make_entry(hass, options={"show_panel": False})
    await panel.async_register_panel(hass, entry)
    assert registered(hass) is None
    hass.config_entries.async_update_entry(entry, options={"show_panel": True})
    await panel.async_register_panel(hass, entry)
    assert registered(hass) is not None
    hass.config_entries.async_update_entry(entry, options={"show_panel": False})
    await panel.async_register_panel(hass, entry)
    assert registered(hass) is None


async def test_unregister_removes_the_panel_even_after_the_path_option_changed(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    await panel.async_register_panel(hass, entry)
    hass.config_entries.async_update_entry(entry, options={"panel_url_path": "elsewhere"})  # not applied yet
    panel.async_unregister_panel(hass, entry)
    assert registered(hass) is None
    assert not frontend.async_panel_exists(hass, "elsewhere")
    panel.async_unregister_panel(hass, entry)  # twice: harmless


async def test_registering_again_replaces_the_panel(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    await panel.async_register_panel(hass, entry)
    first = registered(hass)
    await panel.async_register_panel(hass, entry)
    assert registered(hass) is not first


async def test_a_path_taken_by_another_panel_is_not_overwritten(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    first = make_entry(hass, title="First")
    second = make_entry(hass, unique_id="2", title="Second")
    await panel.async_register_panel(hass, first)
    with caplog.at_level(logging.WARNING):
        await panel.async_register_panel(hass, second)
    assert registered(hass).config["entry_id"] == first.entry_id
    assert "already used by another panel" in caplog.text and "Second" in caplog.text
    panel.async_unregister_panel(hass, second)  # the one that never registered must not remove the other's
    assert registered(hass).config["entry_id"] == first.entry_id


async def test_a_path_taken_by_a_foreign_panel_is_not_overwritten(hass: HomeAssistant) -> None:
    frontend.async_register_built_in_panel(hass, "iframe", frontend_url_path="jutsu-tv")
    entry = make_entry(hass)
    await panel.async_register_panel(hass, entry)
    assert registered(hass).component_name == "iframe"


async def test_two_accounts_with_their_own_paths(hass: HomeAssistant) -> None:
    first = make_entry(hass, title="First")
    second = make_entry(hass, unique_id="2", title="Second", options={"panel_url_path": "jutsu-tv-2"})
    await panel.async_register_panel(hass, first)
    await panel.async_register_panel(hass, second)
    assert registered(hass).config["entry_id"] == first.entry_id
    assert registered(hass, "jutsu-tv-2").config["entry_id"] == second.entry_id


# --- renames ----------------------------------------------------------------------------------------------------


async def test_a_renamed_entity_is_picked_up_by_the_panel(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    ids = add_entities(hass, entry, ("sensor", "library"))
    await panel.async_register_panel(hass, entry)
    assert registered(hass).config["entities"] == {"library": ids["library"]}
    er.async_get(hass).async_update_entity(ids["library"], new_entity_id="sensor.my_anime_library")
    await hass.async_block_till_done()
    assert registered(hass).config["entities"] == {"library": "sensor.my_anime_library"}


async def test_an_entity_created_later_is_picked_up_and_a_foreign_one_is_not(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    await panel.async_register_panel(hass, entry)
    before = registered(hass)
    other = MockConfigEntry(domain="other", unique_id="x")
    other.add_to_hass(hass)
    er.async_get(hass).async_get_or_create("sensor", "other", "x_library", config_entry=other)
    await hass.async_block_till_done()
    assert registered(hass) is before  # somebody else's entity: nothing to do
    ids = add_entities(hass, entry, ("sensor", "now_playing"))
    await hass.async_block_till_done()
    assert registered(hass).config["entities"] == {"now_playing": ids["now_playing"]}


async def test_the_rename_listener_goes_away_with_the_entry(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    ids = add_entities(hass, entry, ("sensor", "library"))
    await panel.async_register_panel(hass, entry)
    panel.async_unregister_panel(hass, entry)
    await entry._async_process_on_unload(hass)
    er.async_get(hass).async_update_entity(ids["library"], new_entity_id="sensor.renamed")
    await hass.async_block_till_done()
    assert registered(hass) is None


async def test_a_refresh_that_runs_after_the_entry_stopped_does_not_bring_the_panel_back(
    hass: HomeAssistant,
) -> None:
    entry = make_entry(hass)
    ids = add_entities(hass, entry, ("sensor", "library"))
    await panel.async_register_panel(hass, entry)
    er.async_get(hass).async_update_entity(
        ids["library"], new_entity_id="sensor.moved"
    )  # a refresh is queued
    panel.async_unregister_panel(hass, entry)  # ... and the entry unloads before it runs
    entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
    await hass.async_block_till_done()
    assert registered(hass) is None


async def test_registering_an_entry_that_is_not_loaded_does_nothing(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await panel.async_register_panel(hass, entry)
    assert registered(hass) is None


@pytest.mark.parametrize(("language", "title"), [("ru", "Аниме"), ("en", "Anime")])
async def test_the_sidebar_title_defaults_to_the_language(
    hass: HomeAssistant, language: str, title: str
) -> None:
    entry = make_entry(hass, options={"locale": language}, subentries=[target("living_room", "Living room")])
    await panel.async_register_panel(hass, entry)
    assert registered(hass, "jutsu-tv").sidebar_title == title
