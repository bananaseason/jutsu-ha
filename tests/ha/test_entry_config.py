"""Turning a config entry (options in sections or flat, TV subentries, computed paths) into the runtime's Config."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.jutsu_tv.config import ConfigError
from custom_components.jutsu_tv.const import DOMAIN
from custom_components.jutsu_tv.entry_config import (
    build_config,
    get_option,
    hhmm,
    internal_base_url,
    locale_of,
    public_url,
    storage_dir,
    stream_base_url,
    used_words,
)

BASE = "http://192.0.2.5:8123"


def tv(key: str, entity_id: str, **data: Any) -> ConfigSubentryData:
    return ConfigSubentryData(
        data={"key": key, "name": key.title(), "media_player": entity_id, **data},
        subentry_type="target",
        title=key.title(),
        unique_id=key,
    )


def make_entry(
    hass: HomeAssistant,
    options: dict[str, Any] | None = None,
    subentries: list[ConfigSubentryData] | None = None,
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="login",
        unique_id="42",
        data={"username": "login", "password": "secret"},
        options=options or {},
        subentries_data=subentries or [],
    )
    entry.add_to_hass(hass)
    return entry


def register(hass: HomeAssistant, platform: str, name: str) -> str:
    return (
        er.async_get(hass)
        .async_get_or_create("media_player", platform, f"{platform}-{name}", suggested_object_id=name)
        .entity_id
    )


def test_helpers_read_sections_and_flat_options() -> None:
    assert get_option({"a": 1}, "a") == 1
    assert get_option({"sec": {"a": 2}}, "a") == 2
    assert get_option({"sec": {"a": 2}, "a": 1}, "a") == 1  # a flat value wins
    assert get_option({"sec": "text"}, "a", "default") == "default"
    assert hhmm("07:05:00", "x") == "07:05" and hhmm("7:5", "x") == "x" and hhmm("25:00", "x") == "x"
    assert hhmm(None, "04:00") == "04:00"


async def test_defaults(hass: HomeAssistant, tmp_path: Path) -> None:
    entry = make_entry(hass)
    cfg = build_config(hass, entry, tmp_path, BASE)
    assert cfg.service.public_url == f"{BASE}/api/{DOMAIN}/{entry.entry_id}"
    assert cfg.service.db_file == tmp_path / "state.db" and cfg.jutsu.profile_dir == tmp_path
    assert cfg.service.locale == "en"  # Home Assistant's language in the test harness
    assert cfg.jutsu.default_quality == 1080 and cfg.tracker.autoplay_countdown_s == 0
    assert cfg.notify.quiet_hours == ["00:00", "08:00"] and cfg.library.sync_time == "04:00"
    assert cfg.resolver.agent_id == "" and cfg.recommend.enabled is True
    assert cfg.targets == []


async def test_the_locale_follows_home_assistant_unless_chosen(hass: HomeAssistant) -> None:
    hass.config.language = "ru-RU"
    assert locale_of(hass, {}) == "ru"
    assert locale_of(hass, {"general": {"locale": "en"}}) == "en"
    hass.config.language = "de"
    assert locale_of(hass, {}) == "en"  # a language the integration has no texts for


@pytest.mark.parametrize("nested", [True, False])
async def test_options_reach_every_part_of_the_config(
    hass: HomeAssistant, tmp_path: Path, nested: bool
) -> None:
    values = {
        "default_quality": 720,
        "autoplay_countdown_s": 15,
        "quiet_start": "23:00:00",
        "quiet_end": "6:30",
        "check_interval_min": 45,
        "sync_time": "03:10",
        "conversation_agent": "conversation.home",
        "recommendations": False,
        "default_query": "  something light ",
        "locale": "ru",
    }
    options = (
        {
            "playback": {k: values[k] for k in ("default_quality", "autoplay_countdown_s")},
            "notifications": {k: values[k] for k in ("quiet_start", "quiet_end", "check_interval_min")},
            "library": {"sync_time": values["sync_time"]},
            "ai": {k: values[k] for k in ("conversation_agent", "recommendations", "default_query")},
            "general": {"locale": "ru"},
        }
        if nested
        else values
    )
    cfg = build_config(hass, make_entry(hass, options), tmp_path, BASE)
    assert cfg.jutsu.default_quality == 720 and cfg.tracker.autoplay_countdown_s == 15
    assert cfg.notify.quiet_hours == ["23:00", "06:30"]
    assert cfg.notify.check_interval_min == 45 and cfg.library.sync_time == "03:10"
    assert cfg.resolver.agent_id == "conversation.home" and cfg.recommend.enabled is False
    assert cfg.recommend.default_query == "something light" and cfg.service.locale == "ru"


async def test_a_quality_the_site_does_not_have_falls_back(hass: HomeAssistant, tmp_path: Path) -> None:
    cfg = build_config(hass, make_entry(hass, {"default_quality": 4320}), tmp_path, BASE)
    assert cfg.jutsu.default_quality == 1080


async def test_the_stream_address_replaces_the_internal_url(hass: HomeAssistant, tmp_path: Path) -> None:
    entry = make_entry(hass, {"playback": {"stream_base_url": " http://192.0.2.9:8123/ "}})
    assert stream_base_url(entry) == "http://192.0.2.9:8123"
    assert public_url(entry, BASE) == f"http://192.0.2.9:8123/api/{DOMAIN}/{entry.entry_id}"
    assert build_config(hass, entry, tmp_path, BASE).service.public_url.startswith(
        "http://192.0.2.9:8123/api/"
    )


async def test_the_storage_folder_is_one_per_entry(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    assert storage_dir(hass, entry) == Path(hass.config.path(".storage", DOMAIN, entry.entry_id))


async def test_the_internal_url_is_used_and_missing_one_falls_back(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    hass.config.internal_url = "http://ha.lan:8123/"
    assert internal_base_url(hass) == "http://ha.lan:8123"
    hass.config.internal_url = None
    hass.config.external_url = None
    assert internal_base_url(hass) == "http://127.0.0.1:8123"
    assert "event=config.no_internal_url" in caplog.text


async def test_tvs_become_targets_with_their_platform_and_methods(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    lg = register(hass, "webostv", "lg")
    chromecast = register(hass, "cast", "chromecast")
    samsung = register(hass, "samsungtv", "samsung")
    renderer = register(hass, "dlna_dmr", "renderer")
    kodi = register(hass, "kodi", "kodi")
    entry = make_entry(
        hass,
        subentries=[
            tv(
                "lg", lg, words=["living room"], in_phrase="in the living room", default=True, lg_home_app="x"
            ),
            tv("cc", chromecast, power_entity="remote.cc", turn_on=False),
            tv("sam", samsung),
            tv("dmr", renderer, dlna_udn="uuid:a"),
            tv("kodi", kodi),
            tv("forced", lg, method="dlna", dlna_location="http://192.0.2.3:1/d.xml"),
            tv("missing", "media_player.not_registered"),
        ],
    )
    cfg = build_config(hass, entry, tmp_path, BASE)
    by_key = {t.key: t for t in cfg.targets}
    assert list(by_key) == ["lg", "cc", "sam", "dmr", "kodi", "forced", "missing"]
    assert by_key["lg"].methods == ["dlna", "webos_browser"] and by_key["lg"].platform == "webostv"
    assert by_key["lg"].words == ["living room"] and by_key["lg"].in_phrase == "in the living room"
    assert by_key["lg"].lg_home_app == "x" and by_key["lg"].default is True
    assert by_key["cc"].methods == ["cast"] and by_key["cc"].power_entity == "remote.cc"
    assert by_key["cc"].turn_on is False
    assert by_key["sam"].methods == ["dlna", "play_media"]
    assert by_key["dmr"].methods == ["dlna"] and by_key["dmr"].dlna_udn == "uuid:a"
    assert by_key["kodi"].methods == ["play_media"]
    assert by_key["forced"].methods == ["dlna", "webos_browser"]
    assert by_key["forced"].dlna_location == "http://192.0.2.3:1/d.xml"
    assert by_key["missing"].methods == ["play_media"] and by_key["missing"].platform == ""
    assert cfg.default_target is by_key["lg"]


async def test_without_a_default_flag_the_first_tv_is_the_default(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    entry = make_entry(hass, subentries=[tv("a", "media_player.a"), tv("b", "media_player.b")])
    assert build_config(hass, entry, tmp_path, BASE).default_target.key == "a"


async def test_words_may_be_a_comma_separated_text(hass: HomeAssistant, tmp_path: Path) -> None:
    entry = make_entry(hass, subentries=[tv("a", "media_player.a", words="living room, , lounge")])
    assert build_config(hass, entry, tmp_path, BASE).targets[0].words == ["living room", "lounge"]


async def test_an_invalid_value_is_a_config_error(hass: HomeAssistant, tmp_path: Path) -> None:
    entry = make_entry(hass, {"playback": {"autoplay_countdown_s": -1}})
    with pytest.raises(ConfigError, match="autoplay_countdown_s"):
        build_config(hass, entry, tmp_path, BASE)


async def test_used_words_skip_the_tv_being_edited(hass: HomeAssistant) -> None:
    entry = make_entry(
        hass,
        subentries=[
            tv("a", "media_player.a", words=["Lounge", "hall"]),
            tv("b", "media_player.b", words=["den"]),
        ],
    )
    subs = entry.subentries.values()
    assert used_words(subs) == {"lounge": "A", "hall": "A", "den": "B"}
    first = next(iter(subs))
    assert used_words(subs, skip=first.subentry_id) == {"den": "B"}
