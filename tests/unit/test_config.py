"""Config dataclasses: defaults, validation of a plain dict, targets and the playback method table; i18n and log basics."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from custom_components.jutsu_tv import config as config_mod
from custom_components.jutsu_tv import i18n
from custom_components.jutsu_tv.config import Config, ConfigError, TargetConfig, methods_for
from custom_components.jutsu_tv.log import format_event
from tests.unit.conftest import LEGACY_TARGETS


def target(**kw: Any) -> dict[str, Any]:
    return {"key": "tv", "name": "TV", "media_player": "media_player.tv", **kw}


def test_defaults_without_input() -> None:
    cfg = config_mod.from_dict({})
    assert cfg.playback.stream_mode == "proxy" and cfg.tracker.autoplay is True
    assert cfg.tracker.skip_opening is False and cfg.tracker.skip_ending is False  # both skips start off
    assert cfg.notify.quiet_hours == ["00:00", "08:00"] and cfg.resolver.agent_id == ""
    assert cfg.artwork.provider_order == ["anilist", "kitsu", "jutsu"] and cfg.artwork.cache_days == 30
    assert cfg.artwork.prefer_banner_for_hero is True
    assert cfg.targets == [] and cfg.default_target is None


def test_values_and_paths_come_from_the_dict(tmp_path: Path) -> None:
    cfg = config_mod.from_dict(
        {
            "service": {
                "db_file": str(tmp_path / "x" / "state.db"),
                "public_url": "http://ha.example:8123/api",
            },
            "jutsu": {"profile_dir": str(tmp_path / "p"), "default_quality": 720},
        }
    )
    assert cfg.service.db_file == tmp_path / "x" / "state.db" and cfg.jutsu.profile_dir == tmp_path / "p"
    assert cfg.service.public_url.endswith("/api") and cfg.jutsu.default_quality == 720


def test_to_dict_has_no_secrets(cfg: Config) -> None:
    d = config_mod.to_dict(cfg)
    assert isinstance(d["jutsu"]["profile_dir"], str) and d["targets"][0]["key"] == "living_room"
    assert "home_assistant" not in d and "token" not in str(d).lower()


@pytest.mark.parametrize(
    ("patch", "needle"),
    [
        ({"service": {"locale": "de"}}, "service.locale"),
        ({"service": {"public_url": "homeassistant"}}, "public_url"),
        ({"service": {"nonsense": 1}}, "unknown key(s) nonsense"),
        ({"service": {"host": "0.0.0.0"}}, "unknown key(s) host"),
        ({"bogus": {}}, "unknown key(s) bogus"),
        ({"home_assistant": {}}, "unknown key(s) home_assistant"),
        ({"jutsu": {"default_quality": 999}}, "default_quality"),
        ({"jutsu": {"min_interval_s": "fast"}}, "expected a number"),
        ({"playback": {"default_target": "garage"}}, "unknown key(s) default_target"),
        ({"playback": {"stream_mode": "magic"}}, "stream_mode"),
        ({"playback": {"open_timeout_s": -1}}, "open_timeout_s"),
        ({"auth": {"credentials_file": "x"}}, "unknown key(s) credentials_file"),
        ({"tracker": {"watched_ratio": 1.5}}, "watched_ratio"),
        ({"tracker": {"save_interval_s": 1, "poll_interval_s": 5}}, "save_interval_s"),
        ({"tracker": {"autoplay": "yes"}}, "expected true/false"),
        ({"tracker": {"skip_opening": 1}}, "expected true/false"),
        ({"tracker": {"skip_ending": "on"}}, "expected true/false"),
        ({"tracker": {"poll_interval_s": True}}, "expected a number"),
        ({"tracker": {"resume_min_s": 1.5}}, "expected an integer"),
        ({"notify": {"quiet_hours": ["00:00"]}}, "quiet_hours"),
        ({"notify": {"quiet_hours": ["25:00", "08:00"]}}, "quiet_hours"),
        ({"notify": {"digest_time": "8am"}}, "digest_time"),
        ({"notify": {"check_interval_min": 0}}, "check_interval_min"),
        ({"service": {"db_file": 3}}, "expected a path string"),
        ({"service": {"locale": 3}}, "expected a string"),
        ({"notify": {"quiet_hours": "00:00-08:00"}}, "expected a list"),
        ({"path": "x"}, "'path' is not a config key"),
        ({"artwork": {"provider_order": ["imdb"]}}, "artwork.provider_order"),
        ({"artwork": {"provider_order": []}}, "artwork.provider_order"),
        ({"artwork": {"cache_days": 0}}, "artwork.cache_days"),
        ({"artwork": {"prefer_banner_for_hero": "yes"}}, "expected true/false"),
        ({"targets": "tv"}, "expected a list"),
        ({"targets": ["tv"]}, "expected a table"),
        ({"targets": [{"key": "tv", "name": "TV"}]}, "missing"),
        ({"targets": [target(key="Living Room")]}, "targets[0].key"),
        ({"targets": [target(), target()]}, "used twice"),
        ({"targets": [target(name=" ")]}, "targets[0].name"),
        ({"targets": [target(media_player="tv")]}, "not an entity id"),
        ({"targets": [target(method="smoke")]}, "targets[0].method"),
        ({"targets": [target(methods=["smoke"])]}, "targets[0].methods"),
        (
            {"targets": [target(), target(key="b", default=True), target(key="c", default=True)]},
            "more than one default",
        ),
        ({"targets": [target(unknown=1)]}, "unknown key(s) unknown"),
    ],
)
def test_validation_errors_are_clear(patch: dict, needle: str) -> None:
    with pytest.raises(ConfigError) as exc:
        config_mod.from_dict(patch)
    assert needle in str(exc.value)


# --- targets ---------------------------------------------------------------------------------------------------


def test_targets_are_built_and_the_first_is_the_default_unless_marked() -> None:
    cfg = config_mod.from_dict({"targets": [target(), target(key="other", name="Other")]})
    assert [t.key for t in cfg.targets] == ["tv", "other"] and cfg.default_target.key == "tv"
    assert cfg.target("other").name == "Other" and cfg.target("nope") is None
    cfg = config_mod.from_dict({"targets": [target(), target(key="other", name="Other", default=True)]})
    assert cfg.default_target.key == "other" and [t.default for t in cfg.targets] == [False, True]


def test_target_defaults() -> None:
    spec = config_mod.from_dict({"targets": [target()]}).targets[0]
    assert isinstance(spec, TargetConfig)
    assert spec.method == "auto" and spec.methods == [
        "play_media"
    ]  # an unknown platform plays through play_media
    assert spec.turn_on is True and spec.lg_leave_browser is True and spec.lg_home_app == ""
    assert spec.lg_app is True
    assert spec.power_entity == spec.before_start_script == spec.dlna_udn == spec.dlna_location == ""
    assert spec.words == [] and spec.in_phrase == ""


def test_legacy_fixture_targets(cfg: Config) -> None:
    living, bedroom = cfg.targets
    assert living.methods == ["dlna", "webos_browser"] and bedroom.methods == ["cast"]
    assert cfg.default_target.key == "living_room" and bedroom.power_entity == "remote.tv_two"
    assert [t["key"] for t in LEGACY_TARGETS] == ["living_room", "bedroom"]


@pytest.mark.parametrize(
    ("platform", "method", "expected"),
    [
        ("cast", "auto", ["cast"]),
        ("webostv", "auto", ["dlna", "webos_browser"]),
        ("dlna_dmr", "auto", ["dlna"]),
        ("samsungtv", "auto", ["dlna", "play_media"]),
        ("braviatv", "auto", ["dlna", "play_media"]),
        ("androidtv", "auto", ["play_media"]),
        (None, "auto", ["play_media"]),
        ("webostv", "dlna", ["dlna", "webos_browser"]),
        ("webostv", "webos_browser", ["webos_browser"]),
        ("webostv", "cast", ["cast"]),
        ("samsungtv", "dlna", ["dlna"]),
        ("dlna_dmr", "play_media", ["play_media"]),
        (None, "cast", ["cast"]),
    ],
)
def test_methods_for(platform: str | None, method: str, expected: list[str]) -> None:
    assert methods_for(platform, method) == expected


def test_methods_are_resolved_from_the_platform_when_not_given() -> None:
    cfg = config_mod.from_dict({"targets": [target(platform="samsungtv"), target(key="b", methods=["cast"])]})
    assert cfg.targets[0].methods == ["dlna", "play_media"] and cfg.targets[1].methods == ["cast"]


# --- i18n ------------------------------------------------------------------------------------------------------


def test_locales_have_identical_keys() -> None:
    ru, en = i18n.load("ru"), i18n.load("en")
    assert set(ru) == set(en)
    assert ru["meta.language"] == "ru" and en["meta.language"] == "en"
    assert i18n.available() == ["en", "ru"]


def test_t_formats_and_degrades_gracefully() -> None:
    i18n.set_locale("ru")
    assert i18n.t("episode.label", number=13) == "13 серия"
    assert i18n.t("no.such.key") == "no.such.key"
    assert i18n.t("episode.label") == "{number} серия"  # missing argument stays visible
    assert (
        i18n.t("play.started", title="X", episode="E", position="P", target="T") == "▶️ X, E, с P. Включаю T."
    )
    i18n.set_locale("en")
    assert i18n.get_locale() == "en" and i18n.t("episode.label", number=13) == "episode 13"
    with pytest.raises(FileNotFoundError):
        i18n.set_locale("xx")
    assert i18n.get_locale() == "en"


def test_fallback_to_english_for_missing_key(monkeypatch) -> None:
    i18n.set_locale("ru")
    monkeypatch.setitem(i18n._tables, "ru", {k: v for k, v in i18n.load("ru").items() if k != "pause.done"})
    assert i18n.t("pause.done") == "⏸ Paused."


@pytest.mark.parametrize(
    ("s", "out"), [(0, "00:00"), (65, "01:05"), (3600, "1:00:00"), (3725, "1:02:05"), (None, "00:00")]
)
def test_human_duration(s, out) -> None:
    assert i18n.human_duration(s) == out


# --- log -------------------------------------------------------------------------------------------------------


def test_format_event_quotes_values() -> None:
    assert format_event("play", slug="onepiece", n=3, skip=None) == "event=play slug=onepiece n=3"
    assert format_event("x", text='a "b" c', empty="") == 'event=x text="a \'b\' c" empty=""'
    assert format_event("x", kv="a=b") == 'event=x kv="a=b"'
