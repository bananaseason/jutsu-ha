"""The TV subentry flow: add, reconfigure, the method and DLNA discovery, the LG step, the default flag."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.jutsu_tv.const import DOMAIN, SUBENTRY_TARGET
from custom_components.jutsu_tv.entry_config import target_from_subentry
from custom_components.jutsu_tv.playback.discovery import RendererInfo
from tests.ha.site_fakes import dependencies, fake_jutsu, site  # noqa: F401 - fixtures
from tests.unit.test_auth import LOGIN, PASSWORD

DISCOVER = "custom_components.jutsu_tv.flow_target.async_renderer_for_entity"
RENDERER = RendererInfo(udn="uuid:lg-1", location="http://192.0.2.20:3000/desc.xml", friendly_name="LG")


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=LOGIN,
        unique_id="42",
        data={"username": LOGIN, "password": PASSWORD},
        options={"ai": {"recommendations": False}},
    )
    entry.add_to_hass(hass)
    return entry


def player(hass: HomeAssistant, name: str, platform: str) -> str:
    """A media player entity of an integration, as the entity registry knows it."""
    item = er.async_get(hass).async_get_or_create(
        "media_player", platform, f"{platform}-{name}", suggested_object_id=name
    )
    hass.states.async_set(item.entity_id, "idle")
    return item.entity_id


def form(name: str, media_player: str, **fields: Any) -> dict[str, Any]:
    power = fields.pop("power", {})
    advanced = fields.pop("advanced", {})
    return {"name": name, "media_player": media_player, "power": power, "advanced": advanced, **fields}


async def add(hass: HomeAssistant, entry: MockConfigEntry, user_input: dict[str, Any] | None = None) -> Any:
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TARGET), context={"source": "user"}
    )
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    if user_input is None:
        return result
    return await hass.config_entries.subentries.async_configure(result["flow_id"], user_input)


def tvs(entry: MockConfigEntry) -> dict[str, Any]:
    return {s.data["key"]: s for s in entry.subentries.values() if s.subentry_type == SUBENTRY_TARGET}


async def test_the_first_tv_becomes_the_default(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    tv = player(hass, "tv", "cast")
    result = await add(hass, entry, form("Living room", tv, words=["living room", "lounge"]))
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["title"] == "Living room"
    (sub,) = entry.subentries.values()
    assert sub.unique_id == "living_room"
    assert sub.data["key"] == "living_room" and sub.data["default"] is True
    assert sub.data["method"] == "auto" and sub.data["turn_on"] is True
    assert sub.data["words"] == ["living room", "lounge"] and sub.data["media_player"] == tv
    assert "dlna_udn" in sub.data and sub.data["dlna_udn"] == ""  # a Chromecast needs no DLNA renderer
    assert "lg_home_app" not in sub.data


async def test_the_form_suggests_the_default_flag_for_the_first_tv_only(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    first = await add(hass, entry)
    suggested = {str(k): (k.description or {}).get("suggested_value") for k in first["data_schema"].schema}
    assert suggested["default"] is True
    hass.config_entries.subentries.async_abort(first["flow_id"])
    await add(hass, entry, form("A", player(hass, "a", "cast")))
    second = await add(hass, entry)
    suggested = {str(k): (k.description or {}).get("suggested_value") for k in second["data_schema"].schema}
    assert not suggested.get("default")


async def test_a_new_default_clears_the_flag_of_the_other_tvs(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await add(hass, entry, form("Living room", player(hass, "one", "cast")))
    await add(hass, entry, form("Bedroom", player(hass, "two", "cast"), default=True))
    flags = {key: sub.data["default"] for key, sub in tvs(entry).items()}
    assert flags == {"living_room": False, "bedroom": True}
    await add(hass, entry, form("Kitchen", player(hass, "three", "cast")))
    assert {key: sub.data["default"] for key, sub in tvs(entry).items()} == {
        "living_room": False,
        "bedroom": True,
        "kitchen": False,
    }


async def test_the_key_is_a_unique_slug_of_the_name(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await add(hass, entry, form("Гостиная", player(hass, "one", "cast")))
    await add(hass, entry, form("Гостиная!", player(hass, "two", "cast")))
    assert sorted(tvs(entry)) == ["gostinaia", "gostinaia_2"]


async def test_a_media_player_is_added_once(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    tv = player(hass, "tv", "cast")
    await add(hass, entry, form("One", tv))
    result = await add(hass, entry, form("Two", tv))
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"
    assert len(entry.subentries) == 1


async def test_a_command_word_belongs_to_one_tv(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await add(hass, entry, form("Living room", player(hass, "one", "cast"), words=["lounge"]))
    result = await add(hass, entry, form("Bedroom", player(hass, "two", "cast"), words=["Lounge"]))
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": "room_in_use"}
    assert result["description_placeholders"] == {"word": "Lounge", "tv": "Living room"}
    fixed = await hass.config_entries.subentries.async_configure(
        result["flow_id"], form("Bedroom", player(hass, "two", "cast"), words=["bedroom"])
    )
    assert fixed["type"] is FlowResultType.CREATE_ENTRY


async def test_the_before_start_script_must_exist(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    tv = player(hass, "tv", "cast")
    result = await add(hass, entry, form("TV", tv, power={"before_start_script": "script.missing"}))
    assert result["errors"] == {"base": "script_not_found"}
    hass.states.async_set("script.ready", "off")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], form("TV", tv, power={"before_start_script": "script.ready", "turn_on": False})
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (sub,) = entry.subentries.values()
    assert sub.data["before_start_script"] == "script.ready" and sub.data["turn_on"] is False


async def test_the_browser_method_needs_an_lg_player(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    result = await add(hass, entry, form("TV", player(hass, "tv", "cast"), method="webos_browser"))
    assert result["errors"] == {"base": "not_webostv"}


async def test_the_dlna_renderer_is_learnt_and_the_lg_step_follows(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    lg = player(hass, "lg", "webostv")
    with patch(DISCOVER, AsyncMock(return_value=RENDERER)) as discover:
        result = await add(hass, entry, form("LG", lg))
        discover.assert_awaited_once_with(hass, lg)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "lg"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"lg_app": False, "lg_leave_browser": False, "lg_home_app": "com.webos.app.home"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (sub,) = entry.subentries.values()
    assert sub.data["dlna_udn"] == "uuid:lg-1" and sub.data["dlna_location"] == ""
    assert sub.data["lg_leave_browser"] is False and sub.data["lg_home_app"] == "com.webos.app.home"
    assert sub.data["lg_app"] is False
    item = target_from_subentry(hass, sub)
    assert item["platform"] == "webostv" and item["dlna_udn"] == "uuid:lg-1" and item["lg_app"] is False


async def test_an_lg_tv_that_is_off_is_still_added_with_auto(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    lg = player(hass, "lg", "webostv")
    with patch(DISCOVER, AsyncMock(return_value=None)):
        result = await add(hass, entry, form("LG", lg))
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"lg_leave_browser": True}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (sub,) = entry.subentries.values()
    assert sub.data["dlna_udn"] == "" and sub.data["lg_home_app"] == ""
    assert sub.data["lg_app"] is True  # the Jutsu app is used by default when the TV has it


async def test_an_explicit_dlna_method_needs_a_renderer(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    lg = player(hass, "lg", "webostv")
    with patch(DISCOVER, AsyncMock(return_value=None)):
        result = await add(hass, entry, form("LG", lg, method="dlna"))
        assert result["errors"] == {"base": "no_dlna_renderer"}
    with patch(DISCOVER, AsyncMock(return_value=RENDERER)):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], form("LG", lg, method="dlna")
        )
    assert result["step_id"] == "lg"


async def test_a_typed_location_needs_no_discovery(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    tv = player(hass, "tv", "dlna_dmr")
    with patch(DISCOVER, AsyncMock(side_effect=AssertionError("not asked"))):
        result = await add(
            hass,
            entry,
            form("Renderer", tv, method="dlna", advanced={"dlna_location": "http://192.0.2.30:49152/d.xml"}),
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (sub,) = entry.subentries.values()
    assert sub.data["dlna_location"] == "http://192.0.2.30:49152/d.xml" and sub.data["dlna_udn"] == ""


async def test_the_lg_options_are_only_for_webos(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    with patch(DISCOVER, AsyncMock(return_value=RENDERER)):
        result = await add(hass, entry, form("Renderer", player(hass, "r", "dlna_dmr"), method="dlna"))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (sub,) = entry.subentries.values()
    assert "lg_leave_browser" not in sub.data and sub.data["dlna_udn"] == "uuid:lg-1"


# --- reconfigure --------------------------------------------------------------------------------------------------


async def reconfigure(hass: HomeAssistant, entry: MockConfigEntry, sub_id: str) -> Any:
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TARGET), context={"source": "reconfigure", "subentry_id": sub_id}
    )


async def test_reconfigure_keeps_the_key_and_updates_the_rest(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    tv = player(hass, "tv", "cast")
    await add(hass, entry, form("Living room", tv, words=["lounge"]))
    (sub,) = entry.subentries.values()
    result = await reconfigure(hass, entry, sub.subentry_id)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "reconfigure"
    suggested = {str(k): (k.description or {}).get("suggested_value") for k in result["data_schema"].schema}
    assert suggested["name"] == "Living room" and suggested["words"] == ["lounge"]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], form("Big room", tv, words=["lounge", "hall"])
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful"
    (updated,) = entry.subentries.values()
    assert updated.title == "Big room" and updated.data["name"] == "Big room"
    assert updated.data["key"] == "living_room" and updated.unique_id == "living_room"
    assert updated.data["words"] == ["lounge", "hall"] and updated.data["default"] is True


async def test_reconfigure_may_keep_its_own_player_and_words(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    await add(hass, entry, form("One", player(hass, "one", "cast"), words=["lounge"]))
    two = player(hass, "two", "cast")
    await add(hass, entry, form("Two", two))
    sub = tvs(entry)["two"]
    taken = await reconfigure(hass, entry, sub.subentry_id)
    taken = await hass.config_entries.subentries.async_configure(
        taken["flow_id"], form("Two", tvs(entry)["one"].data["media_player"])
    )
    assert taken["errors"] == {"base": "media_player_in_use"}
    result = await hass.config_entries.subentries.async_configure(
        taken["flow_id"], form("Two", two, words=["lounge"])
    )
    assert result["errors"] == {"base": "room_in_use"}


async def test_reconfigure_keeps_the_learnt_renderer_while_the_tv_is_off(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    lg = player(hass, "lg", "webostv")
    with patch(DISCOVER, AsyncMock(return_value=RENDERER)):
        result = await add(hass, entry, form("LG", lg))
        await hass.config_entries.subentries.async_configure(result["flow_id"], {"lg_leave_browser": True})
    (sub,) = entry.subentries.values()
    result = await reconfigure(hass, entry, sub.subentry_id)
    with patch(DISCOVER, AsyncMock(return_value=None)):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], form("LG", lg, method="dlna")
        )
    assert result["step_id"] == "lg"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"lg_leave_browser": False}
    )
    assert result["reason"] == "reconfigure_successful"
    (updated,) = entry.subentries.values()
    assert updated.data["dlna_udn"] == "uuid:lg-1" and updated.data["lg_leave_browser"] is False


async def test_switching_to_a_non_lg_method_drops_the_lg_options(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    lg = player(hass, "lg", "webostv")
    with patch(DISCOVER, AsyncMock(return_value=RENDERER)):
        result = await add(hass, entry, form("LG", lg))
        await hass.config_entries.subentries.async_configure(result["flow_id"], {"lg_leave_browser": True})
    (sub,) = entry.subentries.values()
    result = await reconfigure(hass, entry, sub.subentry_id)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], form("LG", lg, method="play_media")
    )
    assert result["reason"] == "reconfigure_successful"
    (updated,) = entry.subentries.values()
    assert "lg_leave_browser" not in updated.data and updated.data["dlna_udn"] == ""


async def test_the_only_tv_stays_the_default_when_unchecked(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    tv = player(hass, "tv", "cast")
    await add(hass, entry, form("TV", tv))
    (sub,) = entry.subentries.values()
    result = await reconfigure(hass, entry, sub.subentry_id)
    await hass.config_entries.subentries.async_configure(result["flow_id"], form("TV", tv, default=False))
    (updated,) = entry.subentries.values()
    assert updated.data["default"] is True
