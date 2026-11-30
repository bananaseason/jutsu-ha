"""``build_targets``: the players and the preparer of every configured TV, built from the target specs."""

from __future__ import annotations

import functools
from typing import Any

import pytest

from custom_components.jutsu_tv import config as config_mod
from custom_components.jutsu_tv.config import TargetConfig
from custom_components.jutsu_tv.playback import target as target_mod
from custom_components.jutsu_tv.playback.base import TargetError
from custom_components.jutsu_tv.playback.target import HaTarget, build_targets
from custom_components.jutsu_tv.playback.webos import leave_browser
from tests.unit.conftest import FakeHa, FakeSleep


class StubPlayer:
    """Records how a player was built; the real ones are tested in test_players."""

    name = "stub"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args, self.kwargs = args, kwargs


class StubDlna(StubPlayer):
    name = "dlna"


class StubCast(StubPlayer):
    name = "cast"


class StubPlayMedia(StubPlayer):
    name = "play_media"


class StubWebos(StubPlayer):
    name = "webos"


@pytest.fixture(autouse=True)
def stub_players(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(target_mod, "DlnaPlayer", StubDlna)
    monkeypatch.setattr(target_mod, "CastPlayer", StubCast)
    monkeypatch.setattr(target_mod, "PlayMediaPlayer", StubPlayMedia)
    monkeypatch.setattr(target_mod, "WebosLaunchPlayer", StubWebos)


def specs(*items: dict[str, Any]) -> list[TargetConfig]:
    return config_mod.from_dict({"targets": list(items)}).targets


def tv(key: str, **kw: Any) -> dict[str, Any]:
    return {"key": key, "name": key.title(), "media_player": f"media_player.{key}", **kw}


async def locate(udn: str) -> str | None:
    return f"http://tv/{udn}"


def test_one_target_per_spec_with_its_key() -> None:
    targets = build_targets(specs(tv("a"), tv("b"), tv("c")), FakeHa())
    assert list(targets) == ["a", "b", "c"] and all(t.name == k for k, t in targets.items())
    assert build_targets([], FakeHa()) == {}


def test_players_follow_the_methods_in_order() -> None:
    ha = FakeHa()
    targets = build_targets(
        specs(
            tv("lg", platform="webostv", dlna_udn="uuid:lg"),
            tv("cc", platform="cast"),
            tv("sam", platform="samsungtv"),
            tv("plain"),
            tv("forced", platform="webostv", method="webos_browser"),
        ),
        ha,
        locate=locate,
    )
    assert [p.name for p in targets["lg"].players] == ["dlna", "webos"]
    assert [p.name for p in targets["cc"].players] == ["cast"]
    assert [p.name for p in targets["sam"].players] == ["dlna", "play_media"]
    assert [p.name for p in targets["plain"].players] == ["play_media"]
    assert [p.name for p in targets["forced"].players] == ["webos"]


def test_cast_sends_the_cast_extra_and_play_media_does_not() -> None:
    targets = build_targets(specs(tv("cc", platform="cast"), tv("plain")), FakeHa())
    cast, plain = targets["cc"].players[0], targets["plain"].players[0]
    assert cast.args[1] == "media_player.cc" and "cast_extra" not in cast.kwargs
    assert plain.args[1] == "media_player.plain" and plain.kwargs == {}


def test_dlna_player_gets_the_location_the_locator_and_the_browser_hook() -> None:
    ha, factory = FakeHa(), object()
    targets = build_targets(
        specs(tv("lg", platform="webostv", dlna_udn="uuid:lg", dlna_location="http://tv:1/")),
        ha,
        device_factory=factory,
        locate=locate,
    )
    dlna, webos = targets["lg"].players
    assert dlna.args == ("http://tv:1/",) and dlna.kwargs["device_factory"] is factory
    hook = dlna.kwargs["before_open"]
    assert isinstance(hook, functools.partial) and hook.func is leave_browser
    assert hook.args == (ha, "media_player.lg")
    assert webos.args == (ha, "media_player.lg") and webos.kwargs == {"home_app": ""}


async def test_the_locator_is_bound_to_the_udn_of_the_target() -> None:
    targets = build_targets(
        specs(tv("a", platform="dlna_dmr", dlna_udn="uuid:a"), tv("b", platform="dlna_dmr")),
        FakeHa(),
        locate=locate,
    )
    a, b = targets["a"].players[0], targets["b"].players[0]
    assert await a.kwargs["locate"]() == "http://tv/uuid:a"
    assert a.args == (None,)  # no manual location: the locator finds it
    assert b.kwargs["locate"] is None  # no UDN learnt, nothing to look up


def test_browser_hook_and_home_app_follow_the_lg_options() -> None:
    targets = build_targets(
        specs(
            tv("keep", platform="webostv", lg_leave_browser=False, lg_home_app="com.example.home"),
            tv("generic", platform="dlna_dmr"),
        ),
        FakeHa(),
    )
    dlna, webos = targets["keep"].players
    assert dlna.kwargs["before_open"] is None and webos.kwargs == {"home_app": "com.example.home"}
    assert (
        targets["generic"].players[0].kwargs["before_open"] is None
    )  # no webOS browser to take off the screen


# --- the preparer ---------------------------------------------------------------------------------------------------


def preparer(ha: FakeHa, sleep: FakeSleep, **kw: Any) -> HaTarget:
    defaults: dict[str, Any] = {"name": "tv", "tv_entity": "media_player.tv", "timeout_s": 3, "sleep": sleep}
    return HaTarget(ha, **{**defaults, **kw})


def test_the_preparer_comes_from_the_spec() -> None:
    target = build_targets(
        specs(
            tv(
                "cc",
                platform="cast",
                power_entity="remote.cc",
                turn_on=False,
                before_start_script="script.stop_music",
            )
        ),
        FakeHa(),
        timeout_s=7,
    )["cc"]
    p = target.preparer
    assert (p.name, p.tv_entity, p.power_entity, p.turn_on) == ("cc", "media_player.cc", "remote.cc", False)
    assert p.script_entity == "script.stop_music" and p.timeout_s == 7
    assert build_targets(specs(tv("x")), FakeHa())["x"].preparer.power_entity == "media_player.x"


async def test_prepare_switches_on_runs_the_script_then_waits(fake_ha: FakeHa, fake_sleep: FakeSleep) -> None:
    fake_ha.set("media_player.tv", "off")
    fake_sleep.on_sleep = lambda: fake_ha.set("media_player.tv", "on")
    await preparer(fake_ha, fake_sleep, script_entity="script.before").prepare()
    assert fake_ha.calls == [
        ("media_player", "turn_on", {"entity_id": "media_player.tv"}),
        ("script", "before", {"target": "tv", "media_player": "media_player.tv"}),
    ]


async def test_prepare_leaves_a_tv_that_is_on_alone(fake_ha: FakeHa, fake_sleep: FakeSleep) -> None:
    fake_ha.set("media_player.tv", "playing")
    await preparer(fake_ha, fake_sleep).prepare()
    assert fake_ha.calls == []


async def test_turn_on_goes_to_the_power_entity_in_its_own_domain(
    fake_ha: FakeHa, fake_sleep: FakeSleep
) -> None:
    fake_ha.set("media_player.tv", "idle")
    fake_ha.set("remote.tv", "off")
    fake_sleep.on_sleep = lambda: fake_ha.set("remote.tv", "on")
    await preparer(fake_ha, fake_sleep, power_entity="remote.tv").prepare()
    assert fake_ha.calls == [("remote", "turn_on", {"entity_id": "remote.tv"})]
    fake_ha.calls.clear()
    fake_ha.set("sensor.power", "off")  # a power entity nothing can be switched through: only waited for
    fake_sleep.on_sleep = lambda: fake_ha.set("sensor.power", "on")
    await preparer(fake_ha, fake_sleep, power_entity="sensor.power").prepare()
    assert fake_ha.calls == []


async def test_turn_on_can_be_switched_off(fake_ha: FakeHa, fake_sleep: FakeSleep) -> None:
    fake_ha.set("media_player.tv", "idle")
    fake_ha.set("remote.tv", "on")
    await preparer(fake_ha, fake_sleep, power_entity="remote.tv", turn_on=False).prepare()
    assert fake_ha.calls == []


async def test_a_cast_entity_that_reads_off_is_turned_on_although_the_tv_is_on(
    fake_ha: FakeHa, fake_sleep: FakeSleep
) -> None:
    """A cast entity is ``off`` with no receiver running; the wait is on the power entity, and the cast entity is
    always asked to turn on so the receiver is there for ``play_media``."""
    fake_ha.set("media_player.tv", "off")
    fake_ha.set("remote.tv", "on")
    await preparer(fake_ha, fake_sleep, power_entity="remote.tv", cast=True).prepare()
    assert fake_ha.calls == [("media_player", "turn_on", {"entity_id": "media_player.tv"})]


async def test_with_a_power_entity_the_wait_is_on_that_entity(fake_ha: FakeHa, fake_sleep: FakeSleep) -> None:
    fake_ha.set("media_player.tv", "off")  # never leaves ``off`` without a cast app
    fake_ha.set("remote.tv", "off")
    fake_sleep.on_sleep = lambda: fake_ha.set("remote.tv", "on")
    await preparer(fake_ha, fake_sleep, power_entity="remote.tv").prepare()  # not the cast method: no timeout


async def test_a_cast_tv_that_is_off_is_switched_on_once(fake_ha: FakeHa, fake_sleep: FakeSleep) -> None:
    fake_ha.set("media_player.tv", "off")
    fake_sleep.on_sleep = lambda: fake_ha.set("media_player.tv", "on")
    await preparer(fake_ha, fake_sleep, cast=True).prepare()
    assert fake_ha.calls == [("media_player", "turn_on", {"entity_id": "media_player.tv"})]


async def test_a_dlna_target_without_a_device_name_finds_the_renderer_when_it_starts() -> None:
    found = []

    class Info:
        udn, location = "uuid:tv", "http://tv:1/desc.xml"

    async def discover(entity_id: str) -> Info | None:
        found.append(entity_id)
        return Info()

    learned: list[tuple[str, str]] = []
    targets = build_targets(
        specs(tv("lg", platform="webostv")),
        FakeHa(),
        locate=locate,
        discover=discover,
        learned=lambda key, udn: learned.append((key, udn)),
    )
    locator = targets["lg"].players[0].kwargs["locate"]
    assert await locator() == "http://tv:1/desc.xml"
    assert found == ["media_player.lg"] and learned == [("lg", "uuid:tv")]

    # a renderer SSDP has not seen: nothing learnt, no failure
    async def nothing(entity_id: str) -> None:
        return None

    again = build_targets(
        specs(tv("lg", platform="webostv")), FakeHa(), discover=nothing, learned=learned.append
    )
    assert await again["lg"].players[0].kwargs["locate"]() is None
    assert len(learned) == 1


async def test_a_failing_turn_on_is_left_to_the_wait(fake_ha: FakeHa, fake_sleep: FakeSleep) -> None:
    from custom_components.jutsu_tv.ha.bridge import HaError

    def boom(domain: str, service: str, data: dict) -> Any:
        raise HaError("not supported")

    fake_ha.service_hook = boom
    fake_ha.set("media_player.tv", "off")
    with pytest.raises(TargetError, match="did not come on"):
        await preparer(fake_ha, fake_sleep, timeout_s=2).prepare()


async def test_a_failing_script_is_a_target_error(fake_ha: FakeHa, fake_sleep: FakeSleep) -> None:
    from custom_components.jutsu_tv.ha.bridge import HaError

    def boom(domain: str, service: str, data: dict) -> Any:
        if domain == "script":
            raise HaError("script not found")

    fake_ha.service_hook = boom
    fake_ha.set("media_player.tv", "on")
    with pytest.raises(TargetError, match="before-start script failed"):
        await preparer(fake_ha, fake_sleep, script_entity="script.missing").prepare()


async def test_tv_on_reads_the_power_entity(fake_ha: FakeHa, fake_sleep: FakeSleep) -> None:
    p = preparer(fake_ha, fake_sleep, tv_entity="media_player.cc", power_entity="remote.cc")
    fake_ha.set("media_player.cc", "off")  # no cast app running
    fake_ha.set("remote.cc", "on")
    assert await p.tv_on() is True
    fake_ha.set("remote.cc", "off")
    fake_ha.set("media_player.cc", "idle")
    assert await p.tv_on() is False
    assert fake_ha.calls == []  # never a service call: no wake
