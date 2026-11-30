"""The Jutsu app on an LG TV: finding it, launching an episode in it, choosing it over the stream, and re-reading the
site once the app leaves the screen."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
import respx

from custom_components.jutsu_tv.config import TargetConfig
from custom_components.jutsu_tv.core.service import APP_FRONT_WAIT_S, APP_POLL_S, Service
from custom_components.jutsu_tv.fakes import FakeClock
from custom_components.jutsu_tv.ha.bridge import HaError
from custom_components.jutsu_tv.i18n import t
from custom_components.jutsu_tv.playback.base import AppStatus, PlayerError, Target
from custom_components.jutsu_tv.playback.target import app_for, build_targets
from custom_components.jutsu_tv.playback.webos_app import (
    APP_ID,
    APP_INFO_COMMAND,
    FROM_START_VERSION,
    LAUNCH_COMMAND,
    STATUS_PORT,
    WebosApp,
    parse_status,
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


async def test_from_start_needs_an_app_that_takes_it(fake_ha: FakeHa) -> None:
    """``fromStart`` (0:00, not the site's position) is sent only to an app that knows it."""
    _tv(fake_ha)
    app = WebosApp(fake_ha, TV)
    assert not app.can_start_over()  # not asked yet
    for version, can in (("0.3.0", False), (".".join(map(str, FROM_START_VERSION)), True), ("1.0.0", True)):
        fake_ha.service_hook = lambda d, s, data, v=version: _app_info(v)
        assert await app.installed() and app.can_start_over() is can
    fake_ha.service_hook = None
    await app.play("horimiya/season-2/episode-6.html", slug="horimiya", from_start=True)
    params = fake_ha.service_calls("webostv", "command")[-1]["payload"]["params"]
    assert params == {
        "action": "play",
        "path": "horimiya/season-2/episode-6.html",
        "slug": "horimiya",
        "fromStart": True,
    }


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


# --- what the app plays (its /status) -------------------------------------------------------------------------------
STATUS = {
    "app": "jutsu-webos",
    "version": "0.3.0",
    "state": "playing",
    "path": "horimiya/season-2/episode-9.html",
    "slug": "horimiya",
    "animeTitle": "Хоримия",
    "title": "Тепло",
    "season": 2,
    "episode": 9,
    "positionS": 612.4,
    "durationS": 1420,
    "quality": 1080,
    "updatedAt": 1700000000000,
}


def test_parse_status() -> None:
    st = parse_status(STATUS)
    assert st == AppStatus(
        state="playing",
        path="horimiya/season-2/episode-9.html",
        slug="horimiya",
        anime_title="Хоримия",
        title="Тепло",
        season=2,
        episode=9,
        position_s=612.4,
        duration_s=1420.0,
        quality=1080,
    )
    assert parse_status({**STATUS, "state": "idle"}) is None  # plays nothing (or silent for 45 s)
    assert parse_status({**STATUS, "app": "something-else"}) is None and parse_status([]) is None
    odd = parse_status({**STATUS, "season": None, "episode": "x", "positionS": "bad", "path": "/a/b.html"})
    assert odd is not None and odd.season is None and odd.episode is None and odd.position_s == 0.0
    assert odd.path == "a/b.html"


@respx.mock
async def test_status_reads_the_app_on_the_tv(fake_ha: FakeHa) -> None:
    route = respx.get(f"http://tv.local:{STATUS_PORT}/status").mock(
        return_value=httpx.Response(200, json=STATUS)
    )
    async with httpx.AsyncClient() as http:
        app = WebosApp(fake_ha, TV, host=lambda: "tv.local", http=http)
        st = await app.status()
        assert st is not None and st.slug == "horimiya" and st.episode == 9 and route.called
        route.mock(side_effect=httpx.ConnectError("refused"))  # the TV off, or an app before 0.3.0
        assert await app.status() is None
        route.mock(return_value=httpx.Response(404))
        assert await app.status() is None
        route.mock(return_value=httpx.Response(200, text="not json"))
        assert await app.status() is None
        assert await WebosApp(fake_ha, TV, host=lambda: "", http=http).status() is None  # no address known
    assert await WebosApp(fake_ha, TV).status() is None  # no Home Assistant behind the bridge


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
        self.start_over = True
        self.front = False
        self.now: AppStatus | None = None
        self.launched: list[dict[str, str]] = []

    async def installed(self) -> bool:
        return self.is_installed

    def can_start_over(self) -> bool:
        return self.start_over

    async def play(self, path: str, *, slug: str = "", title: str = "", from_start: bool = False) -> None:
        if self.fail:
            raise PlayerError("refused")
        self.launched.append({"path": path, "slug": slug, "title": title})
        if from_start:
            self.launched[-1]["from_start"] = True
        self.front = True

    async def in_front(self) -> bool:
        return self.front

    async def status(self) -> AppStatus | None:
        return self.now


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


def _np(notifier) -> dict:
    return next(
        x["entities"]["now_playing"]
        for x in reversed(notifier.states)
        if "now_playing" in x.get("entities", {})
    )


def _player(notifier) -> dict:
    return next(
        x["entities"]["player"] for x in reversed(notifier.states) if "player" in x.get("entities", {})
    )


def _in_app(episode: int, position: float, state: str = "playing") -> AppStatus:
    return AppStatus(
        state=state,
        path=f"naruto/episode-{episode}.html",
        slug="naruto",
        anime_title="Наруто",
        title=f"Серия {episode}",
        episode=episode,
        position_s=position,
        duration_s=1400,
        quality=1080,
    )


async def test_what_the_app_plays_is_shown(
    clock: FakeClock, svc: Service, app: FakeApp, site, notifier
) -> None:
    await clock.drive(svc.play("naruto", episode=2))
    assert _np(notifier)["state"] == "idle"  # launched; the app has not said anything yet
    app.now = _in_app(2, 100)
    await clock.run(APP_POLL_S + 1)
    np = _np(notifier)
    attrs = np["attributes"]
    assert np["state"] == "playing" and attrs["via"] == "app" and attrs["anime"] == "Наруто"
    assert attrs["episode"] == 2 and attrs["episode_title"] == "Серия 2" and attrs["position_s"] == 100
    assert attrs["duration_s"] == 1400 and attrs["target"] == "living_room" and attrs["position_updated_at"]
    player = _player(notifier)
    pa = player["attributes"]
    assert player["state"] == "playing" and pa["via"] == "app" and pa["supported_features"] == 0
    assert (
        pa["media_title"] == "Серия 2" and pa["media_series_title"] == "Наруто" and pa["media_episode"] == "2"
    )
    assert pa["media_position"] == 100 and pa["media_duration"] == 1400

    # a steady position is not pushed again: the entity runs it on from the last report
    pushes = len(notifier.states)
    app.now = _in_app(2, 100 + APP_POLL_S + 1)
    await clock.run(APP_POLL_S)
    assert len(notifier.states) == pushes

    # the app moved on by itself (autoplay, «next episode»)
    app.now = _in_app(3, 4)
    await clock.run(APP_POLL_S)
    attrs = _np(notifier)["attributes"]
    assert attrs["episode"] == 3 and attrs["position_s"] == 4 and attrs["episode_title"] == "Серия 3"

    app.now = _in_app(3, 50, state="paused")
    await clock.run(APP_POLL_S)
    assert _np(notifier)["state"] == "paused" and _player(notifier)["state"] == "paused"

    app.now = None  # stopped in the app: nothing plays, the watch goes on while the app is in front
    await clock.run(APP_POLL_S)
    assert _np(notifier)["state"] == "idle"

    app.now, app.front = _in_app(3, 60), False  # the app left the screen
    site.calls.clear()
    await clock.run(APP_POLL_S + 1)
    assert _np(notifier)["state"] == "idle" and ("anime", "naruto") in site.calls


async def test_a_jump_in_the_app_is_shown_at_once(
    clock: FakeClock, svc: Service, app: FakeApp, notifier
) -> None:
    await clock.drive(svc.play("naruto", episode=2))
    app.now = _in_app(2, 100)
    await clock.run(APP_POLL_S + 1)
    app.now = _in_app(2, 900)  # seeked in the app
    await clock.run(APP_POLL_S)
    assert _np(notifier)["attributes"]["position_s"] == 900


async def test_a_stream_wins_over_an_old_app_report(
    clock: FakeClock, svc: Service, app: FakeApp, notifier
) -> None:
    await clock.drive(svc.play("naruto", episode=2))
    app.now = _in_app(2, 100)
    await clock.run(APP_POLL_S + 1)
    await clock.drive(svc.play("naruto", episode=1, target="bedroom"))
    np = _np(notifier)
    assert (
        np["state"] == "playing" and np["attributes"].get("via") != "app" and np["attributes"]["episode"] == 1
    )


async def test_from_start_in_the_app(clock: FakeClock, svc: Service, app: FakeApp) -> None:
    """«второй сезон шестую серию сначала»: the app is told to start at 0:00."""
    r = await clock.drive(svc.play("naruto", episode=2, from_start=True))
    assert r.ok and r.data["via"] == "app" and r.data["from_start"] == "yes"
    assert t("play.app_no_start_over") not in r.text
    assert app.launched == [
        {"path": "naruto/episode-2.html", "slug": "naruto", "title": "Наруто", "from_start": True}
    ]
    await clock.drive(svc.play("naruto", episode=3))  # without it: where the site left off
    assert "from_start" not in app.launched[-1]


async def test_from_start_with_an_app_too_old_still_plays_in_the_app(
    clock: FakeClock, svc: Service, app: FakeApp, players, notifier
) -> None:
    """A TV with the app plays in the app, never by DLNA; an app without ``fromStart`` resumes, and the reply says so."""
    app.start_over = False
    r = await clock.drive(svc.play("naruto", episode=2, from_start=True))
    assert r.ok and r.data["via"] == "app" and r.data["from_start"] == "not_supported"
    assert app.launched == [{"path": "naruto/episode-2.html", "slug": "naruto", "title": "Наруто"}]
    assert t("play.app_no_start_over") in r.text and players["dlna"].url is None
    assert _start(notifier)["from_start"] == "not_supported"


async def test_from_start_without_an_episode_starts_the_resume_point_over(
    clock: FakeClock, svc: Service, app: FakeApp, players
) -> None:
    app.is_installed = False
    anime = await svc._load_anime("naruto")
    started = (await svc.repo.list_episodes("naruto"))[1]
    await svc.repo.set_progress(started.id, 700, 1400)  # half watched: the resume point, at 700 s
    ep, start_s = await svc._resume_point(anime)
    assert ep.path == started.path and start_s > 600
    r = await clock.drive(svc.play("naruto", from_start=True))
    assert r.ok and svc.tracker.session.episode.path == ep.path and svc.tracker.session.position_s < 30
