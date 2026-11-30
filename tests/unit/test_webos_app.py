"""The Jutsu app on an LG TV: finding it, launching an episode in it, choosing it over the stream, and re-reading the
site once the app leaves the screen."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from custom_components.jutsu_tv.config import TargetConfig
from custom_components.jutsu_tv.core.service import APP_FRONT_WAIT_S, APP_POLL_S, Service
from custom_components.jutsu_tv.fakes import FakeClock
from custom_components.jutsu_tv.ha.bridge import HaError
from custom_components.jutsu_tv.i18n import t
from custom_components.jutsu_tv.playback.base import PlayerError, Target
from custom_components.jutsu_tv.playback.target import app_for, build_targets
from custom_components.jutsu_tv.playback.webos_app import (
    APP_ID,
    APP_INFO_COMMAND,
    LAUNCH_COMMAND,
    WebosApp,
    version_tuple,
)
from custom_components.jutsu_tv.tracker.session import State
from tests.unit.conftest import FakeHa

TV = "media_player.lg"


def _tv(ha: FakeHa, *, app_id: str = "com.webos.app.livetv", state: str = "on") -> None:
    ha.set(TV, state, {"app_id": app_id, "source": "Live TV"})


def _app_info(version: str) -> dict[str, Any]:
    """What ``webostv.command`` answers through the bridge: the reply keyed by the entity (as an LG answers)."""
    info = {"id": APP_ID, "version": version, "title": "Jutsu", "type": "web"}
    return {"service_response": {TV: {"appInfo": info, "appId": APP_ID, "returnValue": True}}}


# --- the app on the TV ----------------------------------------------------------------------------------------------
async def test_installed_asks_for_the_app_and_its_version(fake_ha: FakeHa) -> None:
    _tv(fake_ha)
    fake_ha.service_hook = lambda d, s, data: _app_info("0.2.0")
    assert await WebosApp(fake_ha, TV).installed()
    assert fake_ha.service_calls("webostv", "command") == [
        {"entity_id": TV, "command": APP_INFO_COMMAND, "payload": {"id": APP_ID}}
    ]


@pytest.mark.parametrize(
    ("version", "usable"), [("0.1.0", False), ("0.1.1", True), ("0.10.0", True), ("1.0", True)]
)
async def test_the_app_is_used_from_0_1_1(fake_ha: FakeHa, version: str, usable: bool) -> None:
    """0.1.0 did not come to the front when relaunched while it ran in the background."""
    _tv(fake_ha, app_id=APP_ID)  # even in front, an old app is not used
    fake_ha.service_hook = lambda d, s, data: _app_info(version)
    assert await WebosApp(fake_ha, TV).installed() is usable


def test_version_tuple() -> None:
    assert version_tuple("0.1.1") == (0, 1, 1) and version_tuple(" 1.2 ") == (1, 2)
    assert version_tuple("0.2.0-beta") == (0, 2, 0) and version_tuple("0.10.0") > version_tuple("0.9.9")


async def test_an_app_the_tv_does_not_have_is_not_installed(fake_ha: FakeHa) -> None:
    _tv(fake_ha, state="off")

    def refuse(domain: str, service: str, data: dict) -> None:
        raise HaError("webostv.command failed: TV unreachable")

    fake_ha.service_hook = refuse  # the TV answers getAppInfo for an app it lacks with an error, or is off
    assert not await WebosApp(fake_ha, TV).installed()
    fake_ha.service_hook = lambda d, s, data: {"service_response": {TV: {"returnValue": True}}}
    assert not await WebosApp(fake_ha, TV).installed()


async def test_play_launches_the_episode(fake_ha: FakeHa) -> None:
    await WebosApp(fake_ha, TV).play("horimiya/season-2/episode-8.html", slug="horimiya", title="Хоримия")
    assert fake_ha.service_calls("webostv", "command") == [
        {
            "entity_id": TV,
            "command": LAUNCH_COMMAND,
            "payload": {
                "id": APP_ID,
                "params": {
                    "action": "play",
                    "path": "horimiya/season-2/episode-8.html",
                    "slug": "horimiya",
                    "title": "Хоримия",
                },
            },
        }
    ]


async def test_a_refused_launch_is_a_player_error(fake_ha: FakeHa) -> None:
    def refuse(domain: str, service: str, data: dict) -> None:
        raise HaError("webostv.command failed")

    fake_ha.service_hook = refuse
    with pytest.raises(PlayerError):
        await WebosApp(fake_ha, TV).play("naruto/episode-1.html")


async def test_in_front(fake_ha: FakeHa) -> None:
    app = WebosApp(fake_ha, TV)
    _tv(fake_ha, app_id=APP_ID)
    assert await app.in_front()
    _tv(fake_ha, app_id="com.webos.app.hdmi1")
    assert not await app.in_front()
    _tv(fake_ha, app_id=APP_ID, state="off")
    assert not await app.in_front()


# --- which TVs get it -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("platform", "methods", "lg_app", "expected"),
    [
        ("webostv", ["dlna", "webos_browser"], True, True),
        ("webostv", ["webos_browser"], True, True),
        ("webostv", ["dlna", "webos_browser"], False, False),
        ("webostv", ["play_media"], True, False),  # a method chosen by hand stays the user's
        ("dlna_dmr", ["dlna"], True, False),
        ("cast", ["cast"], True, False),
    ],
)
def test_app_for(fake_ha: FakeHa, platform: str, methods: list[str], lg_app: bool, expected: bool) -> None:
    spec = TargetConfig("tv", "TV", TV, methods=methods, platform=platform, lg_app=lg_app)
    assert (app_for(spec, fake_ha) is not None) is expected


def test_build_targets_attaches_the_app(fake_ha: FakeHa) -> None:
    specs = [
        TargetConfig("lg", "LG", TV, methods=["dlna", "webos_browser"], platform="webostv"),
        TargetConfig("cc", "Cast", "media_player.cc", methods=["cast"], platform="cast"),
    ]
    targets = build_targets(specs, fake_ha)
    assert isinstance(targets["lg"].app, WebosApp) and targets["lg"].app.entity_id == TV
    assert targets["cc"].app is None


# --- the service ----------------------------------------------------------------------------------------------------
class FakeApp:
    name = "webos_app"

    def __init__(self, *, installed: bool = True, fail: bool = False) -> None:
        self.is_installed, self.fail = installed, fail
        self.front = False
        self.launched: list[dict[str, str]] = []

    async def installed(self) -> bool:
        return self.is_installed

    async def play(self, path: str, *, slug: str = "", title: str = "") -> None:
        if self.fail:
            raise PlayerError("refused")
        self.launched.append({"path": path, "slug": slug, "title": title})
        self.front = True

    async def in_front(self) -> bool:
        return self.front


@pytest.fixture
def app(targets: dict[str, Target]) -> FakeApp:
    fake = FakeApp()
    targets["living_room"].app = fake
    return fake


@pytest.fixture
def svc(service: Service, clock: FakeClock) -> Service:
    service._sleep = clock.sleep
    return service


def _start(notifier) -> dict:
    return next(
        x["entities"]["now_playing"]
        for x in reversed(notifier.states)
        if "now_playing" in x.get("entities", {})
    )["attributes"]["start"]


async def test_a_start_goes_to_the_app(
    clock: FakeClock, svc: Service, app: FakeApp, players, notifier, preparers
) -> None:
    r = await clock.drive(svc.play("naruto", episode=2))
    assert r.ok and r.text == t("play.app", title="Наруто", episode="2 серия", target="в гостиной")
    assert r.data["via"] == "app" and r.data["episode"]["slug"] == "naruto"
    assert app.launched == [{"path": "naruto/episode-2.html", "slug": "naruto", "title": "Наруто"}]
    assert preparers["living_room"].calls == 1  # the TV is woken first
    assert (
        players["dlna"].url is None and players["webos"].url is None
    )  # nothing streamed from Home Assistant
    assert svc.tracker.session is None  # the app writes the progress: no tracker session
    start = _start(notifier)
    assert start["phase"] == "app" and start["via"] == "app" and start["episode_label"] == "2 серия"
    assert start["target"] == "living_room" and start["at"] and "step" not in start
    assert (await svc.settings())["target"] == "living_room"


async def test_without_the_app_the_tv_streams(
    clock: FakeClock, svc: Service, app: FakeApp, players, notifier
) -> None:
    app.is_installed = False
    r = await clock.drive(svc.play("naruto", episode=2))
    assert r.ok and players["dlna"].url is not None and app.launched == []
    assert svc.tracker.state is State.PLAYING and _start(notifier) == {"phase": ""}


async def test_a_refused_launch_streams(clock: FakeClock, svc: Service, app: FakeApp, players) -> None:
    app.fail = True
    r = await clock.drive(svc.play("naruto", episode=2))
    assert r.ok and players["dlna"].url is not None and svc.tracker.state is State.PLAYING


async def test_tv_off_fails_like_a_stream(
    clock: FakeClock, svc: Service, app: FakeApp, preparers, notifier
) -> None:
    preparers["living_room"].fail = True
    r = await clock.drive(svc.play("naruto", episode=2))
    assert not r.ok and r.text == t("error.tv_off") and app.launched == []
    start = _start(notifier)
    assert start["phase"] == "failed" and start["error"] == "tv" and start["episode_label"] == "2 серия"


async def test_other_tvs_still_stream(clock: FakeClock, svc: Service, app: FakeApp, players) -> None:
    r = await clock.drive(svc.play("naruto", episode=2, target="bedroom"))
    assert r.ok and players["cast"].url is not None and app.launched == []


async def test_a_stream_playing_is_stopped_first(
    clock: FakeClock, svc: Service, app: FakeApp, players
) -> None:
    app.is_installed = False
    await clock.drive(svc.play("naruto", episode=1, target="bedroom"))
    assert svc.tracker.state is State.PLAYING
    app.is_installed = True
    r = await clock.drive(svc.play("naruto", episode=2, target="living_room"))
    assert r.data["via"] == "app"
    assert not svc.tracker.is_active() and players["cast"].state == "stopped"


async def test_the_site_is_read_again_when_the_app_closes(
    clock: FakeClock, svc: Service, app: FakeApp, site, notifier
) -> None:
    await clock.drive(svc.play("naruto", episode=2))
    site.calls.clear()
    await clock.run(APP_POLL_S * 4)  # still watching
    assert ("anime", "naruto") not in site.calls and _start(notifier)["phase"] == "app"
    app.front = False  # back to the home screen, or the TV went off
    await clock.run(APP_POLL_S + 1)
    assert ("anime", "naruto") in site.calls  # the app's progress is mirrored
    assert _start(notifier) == {"phase": ""}


async def test_an_app_that_never_came_up_is_given_up(
    clock: FakeClock, svc: Service, app: FakeApp, site, notifier
) -> None:
    await clock.drive(svc.play("naruto", episode=2))
    app.front = False  # the launch was answered, the app never reached the screen
    site.calls.clear()
    await clock.run(APP_POLL_S * 2)
    assert ("anime", "naruto") not in site.calls
    await clock.run(APP_FRONT_WAIT_S)
    assert ("anime", "naruto") in site.calls and _start(notifier) == {"phase": ""}


async def test_a_quality_change_keeps_the_stream(
    clock: FakeClock, svc: Service, app: FakeApp, players
) -> None:
    app.is_installed = False
    await clock.drive(svc.play("naruto", episode=2))
    app.is_installed = True
    r = await clock.drive(svc.quality(720))
    assert r.ok and app.launched == [] and svc.tracker.state is State.PLAYING


async def test_shutdown_cancels_the_watch(clock: FakeClock, svc: Service, app: FakeApp) -> None:
    await clock.drive(svc.play("naruto", episode=2))
    task = svc._app_watch
    assert task is not None and not task.done()
    await svc.shutdown()
    await asyncio.sleep(0)
    assert task.cancelled() or task.done()
