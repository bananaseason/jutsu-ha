"""Player adapters (webOS launch, DLNA, Chromecast) and HaTarget with a fake HA and a fake UPnP device."""

from __future__ import annotations

import functools
from datetime import UTC, datetime
from typing import Any

import pytest

from custom_components.jutsu_tv.ha.bridge import HaError
from custom_components.jutsu_tv.playback.base import Player, PlayerError, TargetError, TargetPreparer
from custom_components.jutsu_tv.playback.cast import CastPlayer
from custom_components.jutsu_tv.playback.dlna import (
    AVTRANSPORT,
    PLAY_MARK_BITS,
    PLAY_MARK_CHARS,
    DlnaPlayer,
    build_didl,
    fmt_hms,
    parse_hms,
    play_title,
)
from custom_components.jutsu_tv.playback.play_media import PlayMediaPlayer
from custom_components.jutsu_tv.playback.target import (
    HaTarget,
)
from custom_components.jutsu_tv.playback.webos import BROWSER_APP, WebosLaunchPlayer, leave_browser

HOME_APP = "com.example.home"
TV = "media_player.lounge_tv"
CC = "media_player.cast_tv"


# ----------------------------------------------------------------------------- fake UPnP
class FakeAction:
    def __init__(self, av: FakeAV, name: str) -> None:
        self.av, self.name = av, name

    async def async_call(self, **kw: Any) -> dict[str, Any]:
        self.av.calls.append((self.name, kw))
        if self.name in self.av.fail:
            raise RuntimeError(f"UPnP error {self.av.fail[self.name]}")
        if self.name == "Play":
            self.av.state = "PLAYING"
        elif self.name == "Stop":
            self.av.state = "STOPPED"
        elif self.name == "Pause":
            self.av.state = "PAUSED_PLAYBACK"
        elif self.name == "Seek":
            self.av.rel = kw["Target"]
        elif self.name == "SetAVTransportURI":
            self.av.uri = kw["CurrentURI"]
        elif self.name == "SetNextAVTransportURI":
            self.av.next_uri = kw["NextURI"]
        elif self.name == "Next":  # the remote's Next button: the queued item becomes current
            self.av.uri, self.av.next_uri, self.av.rel = self.av.next_uri, "", "0:00:00"
        elif self.name == "GetTransportInfo":
            return {"CurrentTransportState": self.av.state}
        elif self.name == "GetPositionInfo":
            return {"RelTime": self.av.rel, "TrackDuration": self.av.duration, "TrackURI": self.av.uri}
        elif self.name == "GetMediaInfo":
            return {"CurrentURI": self.av.uri, "NextURI": self.av.next_uri}
        return {}


class FakeAV:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail: dict[str, int] = {}
        self.state = "NO_MEDIA_PRESENT"
        self.rel = "0:00:00"
        self.duration = "0:24:10"
        self.uri = ""
        self.next_uri = ""

    def action(self, name: str) -> FakeAction:
        return FakeAction(self, name)


class FakeDevice:
    friendly_name = "Living room TV"

    def __init__(self, av: FakeAV) -> None:
        self.av = av

    def service(self, service_type: str) -> FakeAV:
        assert service_type == AVTRANSPORT
        return self.av


def dlna_player(av: FakeAV, fake_sleep, **kw: Any) -> DlnaPlayer:
    factories = {"n": 0}

    async def factory(url: str) -> FakeDevice:
        factories["n"] += 1
        return FakeDevice(av)

    player = DlnaPlayer("http://tv:1066/", device_factory=factory, sleep=fake_sleep, **kw)
    player.factory_calls = factories  # type: ignore[attr-defined]
    return player


# ----------------------------------------------------------------------------- DLNA
def test_hms_helpers():
    assert parse_hms("0:01:23") == 83
    assert parse_hms("01:02:03.500") == 3723
    assert parse_hms("NOT_IMPLEMENTED") is None and parse_hms("") is None and parse_hms(None) is None
    assert fmt_hms(83) == "0:01:23" and fmt_hms(3723) == "1:02:03" and fmt_hms(-5) == "0:00:00"
    didl = build_didl("http://mac/stream/a?b=1&c=2", "Ti<tle>")
    assert "http-get:*:video/mp4:DLNA.ORG_OP=01" in didl and "&amp;" in didl and "Ti&lt;tle&gt;" in didl


async def test_dlna_open_sequence_with_seek(fake_sleep):
    av = FakeAV()
    hook_calls = []

    async def hook() -> None:
        hook_calls.append(1)

    player = dlna_player(av, fake_sleep, before_open=hook)
    assert isinstance(player, Player) and player.supports_seek
    await player.open("http://ha.local:8123/stream/t1", start_s=95)
    names = [c[0] for c in av.calls]
    assert names[:3] == ["Stop", "SetAVTransportURI", "Play"]
    assert "Seek" in names and av.calls[-1] == (
        "Seek",
        {"InstanceID": 0, "Unit": "REL_TIME", "Target": "0:01:35"},
    )
    assert hook_calls == [1]
    set_uri = dict(av.calls[1][1])
    assert (
        set_uri["CurrentURI"] == "http://ha.local:8123/stream/t1"
        and "DIDL-Lite" in set_uri["CurrentURIMetaData"]
    )
    assert player.factory_calls["n"] == 1  # device described once and cached


async def test_dlna_open_without_seek_and_stop_failure_ignored(fake_sleep):
    av = FakeAV()
    av.fail["Stop"] = 701
    player = dlna_player(av, fake_sleep)
    await player.open("http://mac/stream")
    names = [c[0] for c in av.calls]
    assert names == ["Stop", "SetAVTransportURI", "Play"]
    assert await player.is_playing()


async def test_dlna_refuses_https(fake_sleep):
    player = dlna_player(FakeAV(), fake_sleep)
    with pytest.raises(PlayerError, match="https"):
        await player.open("https://jut.su/x.mp4")


async def test_dlna_position_state_and_errors(fake_sleep):
    av = FakeAV()
    player = dlna_player(av, fake_sleep)
    await player.open("http://mac/stream")
    av.rel = "0:05:00"
    pos = await player.position()
    assert pos is not None and pos.position_s == 300 and pos.duration_s == 1450 and pos.state == "playing"
    await player.pause()
    assert (await player.position()).state == "paused"
    await player.resume()
    await player.seek(10)
    assert av.rel == "0:00:10"
    await player.stop()
    assert not await player.is_playing()
    av.fail["SetAVTransportURI"] = 716
    with pytest.raises(PlayerError, match="SetAVTransportURI"):
        await player.open("http://mac/stream2")
    assert player.factory_calls["n"] == 1
    av.fail.clear()
    await player.open("http://mac/stream3")  # transport re-described after the failure
    assert player.factory_calls["n"] == 2
    av.fail["GetPositionInfo"] = 500
    assert await player.position() is None


async def test_dlna_seek_waits_for_playing(fake_sleep):
    av = FakeAV()
    player = dlna_player(av, fake_sleep, play_wait_s=2, poll_s=1)
    orig = FakeAction.async_call

    async def slow_play(self, **kw):  # Play is accepted but the state stays TRANSITIONING
        res = await orig(self, **kw)
        if self.name == "Play":
            self.av.state = "TRANSITIONING"
        return res

    FakeAction.async_call = slow_play  # type: ignore[method-assign]
    try:
        with pytest.raises(PlayerError, match="not PLAYING"):
            await player.open("http://mac/stream", start_s=30)
    finally:
        FakeAction.async_call = orig  # type: ignore[method-assign]
    assert fake_sleep.total >= 2


async def test_dlna_next_uri_playlist(fake_sleep):
    """SetNextAVTransportURI queues an item, Next switches to it; TrackURI tells which is playing."""
    av = FakeAV()
    player = dlna_player(av, fake_sleep)
    assert player.supports_next_uri
    await player.open("http://ha.local:8123/stream/t1")
    av.rel = "0:10:00"
    pos = await player.position()
    assert pos is not None and pos.track_uri == "http://ha.local:8123/stream/t1"
    player.media_duration_s = None
    await player.set_next("http://ha.local:8123/stream/t2", size=1234, duration_s=1450, title="Ep 2")
    name, kw = av.calls[-1]
    assert name == "SetNextAVTransportURI" and kw["NextURI"] == "http://ha.local:8123/stream/t2"
    meta = kw["NextURIMetaData"]
    assert 'size="1234"' in meta and 'duration="0:24:10.000"' in meta and "Ep 2" in meta
    assert "DLNA.ORG_OP=01" in meta
    assert await player.next_uri() == "http://ha.local:8123/stream/t2"
    await av.action("Next").async_call(InstanceID=0)  # the remote
    pos = await player.position()
    assert pos is not None and pos.track_uri == "http://ha.local:8123/stream/t2" and pos.position_s == 0
    await player.set_next("http://ha.local:8123/stream/t3", size=1, duration_s=1450, title="Ep 3")
    await player.skip_to_next()  # the ending skip: the same Next action, sent by the service
    assert av.calls[-1] == ("Next", {"InstanceID": 0})
    pos = await player.position()
    assert pos is not None and pos.track_uri == "http://ha.local:8123/stream/t3" and pos.position_s == 0
    av.fail["Next"] = 701
    with pytest.raises(PlayerError, match="Next failed"):
        await player.skip_to_next()
    av.fail.clear()
    await player.clear_next()
    assert av.calls[-1] == (
        "SetNextAVTransportURI",
        {"InstanceID": 0, "NextURI": "", "NextURIMetaData": ""},
    )
    assert await player.next_uri() is None
    with pytest.raises(PlayerError, match="https"):
        await player.set_next("https://jut.su/x.mp4")
    av.fail["SetNextAVTransportURI"] = 701
    with pytest.raises(PlayerError, match="SetNextAVTransportURI"):
        await player.set_next("http://ha.local:8123/stream/t3")


def _didl_title(meta: str) -> str:
    return meta.split("<dc:title>", 1)[1].split("</dc:title>", 1)[0]


async def test_dlna_every_item_gets_a_title_the_tv_has_not_seen(fake_sleep):
    """A renderer may jump to a position it remembers per DIDL title: the same episode, opened again or queued as the
    next one, never repeats a title; the readable part stays as it was and the mark is zero-width only."""
    av = FakeAV()
    player = dlna_player(av, fake_sleep)
    player.media_title = "Атака титанов — 1 сезон, 11 серия"
    await player.open("http://ha.local:8123/stream/t1")
    await player.open("http://ha.local:8123/stream/t2")
    await player.set_next("http://ha.local:8123/stream/t3", title="Атака титанов — 1 сезон, 11 серия")
    sent = [
        _didl_title(kw.get("CurrentURIMetaData") or kw.get("NextURIMetaData", ""))
        for name, kw in av.calls
        if name in ("SetAVTransportURI", "SetNextAVTransportURI")
    ]
    assert len(sent) == 3 and len(set(sent)) == 3
    for title in sent:
        readable, mark = title[: len(player.media_title)], title[len(player.media_title) :]
        assert readable == player.media_title
        assert len(mark) == PLAY_MARK_BITS and set(mark) <= set(PLAY_MARK_CHARS)
    assert play_title("x", 5) != play_title("x", 6) and play_title("x", 5) == play_title("x", 5 + (1 << 16))


async def test_other_players_have_no_playlist(fake_ha, fake_sleep):
    fake_ha.set(TV, "on")
    fake_ha.set(CC, "off")
    for player in (WebosLaunchPlayer(fake_ha, TV), CastPlayer(fake_ha, CC, sleep=fake_sleep)):
        assert isinstance(player, Player) and not player.supports_next_uri
        await player.set_next("http://mac/stream/next")  # no-op, no HA call
        await player.clear_next()
        with pytest.raises(
            PlayerError
        ):  # nothing queued to switch to: the ending skip falls back to the countdown
            await player.skip_to_next()
    assert fake_ha.calls == []


async def test_dlna_needs_url_or_locator(fake_sleep):
    player = DlnaPlayer("", sleep=fake_sleep)
    with pytest.raises(PlayerError, match="no description URL"):
        await player.open("http://mac/stream")


async def test_dlna_locates_the_renderer_without_a_stored_url(fake_sleep):
    av = FakeAV()

    async def locate() -> str | None:
        return "http://tv:1463/"

    player = DlnaPlayer(None, locate=locate, device_factory=lambda url: _device(av), sleep=fake_sleep)
    await player.pause()
    assert player.description_url == "http://tv:1463/" and [name for name, _ in av.calls] == ["Pause"]


async def _device(av: FakeAV) -> FakeDevice:
    return FakeDevice(av)


def moving_renderer(av: FakeAV, found: str | None) -> tuple[Any, Any, list[str], list[int]]:
    """The renderer on a new port: the stored :1066 refuses connections, the locator answers with ``found``."""
    tried: list[str] = []
    looked_up: list[int] = []

    async def factory(url: str) -> FakeDevice:
        tried.append(url)
        if url == "http://tv:1066/":
            raise OSError("Connect call failed ('tv', 1066)")
        return FakeDevice(av)

    async def locate() -> str | None:
        looked_up.append(1)
        return found

    return factory, locate, tried, looked_up


async def test_dlna_relocates_a_moved_renderer(fake_sleep):
    av = FakeAV()
    factory, locate, tried, looked_up = moving_renderer(av, "http://tv:1463/")
    player = DlnaPlayer("http://tv:1066/", locate=locate, device_factory=factory, sleep=fake_sleep)
    await player.pause()
    assert tried == ["http://tv:1066/", "http://tv:1463/"] and looked_up == [1]
    assert player.description_url == "http://tv:1463/"
    assert [name for name, _ in av.calls] == ["Pause"]


@pytest.mark.parametrize("found", [None, "http://tv:1066/"])
async def test_dlna_unreachable_when_the_locator_finds_nothing_new(fake_sleep, found):
    factory, locate, tried, _ = moving_renderer(FakeAV(), found)
    player = DlnaPlayer("http://tv:1066/", locate=locate, device_factory=factory, sleep=fake_sleep)
    with pytest.raises(PlayerError, match=r"unreachable at http://tv:1066/"):
        await player.pause()
    assert tried == ["http://tv:1066/"]


async def test_dlna_unreachable_when_the_locator_fails(fake_sleep):
    factory, _, _, _ = moving_renderer(FakeAV(), None)

    async def broken() -> str | None:
        raise RuntimeError("ssdp not ready")

    player = DlnaPlayer("http://tv:1066/", locate=broken, device_factory=factory, sleep=fake_sleep)
    with pytest.raises(PlayerError, match="unreachable"):
        await player.pause()


# ----------------------------------------------------------------------------- webOS
async def test_webos_open_stop_position(fake_ha):
    fake_ha.set(TV, "on", {"source": "Web Browser"})
    player = WebosLaunchPlayer(fake_ha, TV, home_app=HOME_APP)
    assert isinstance(player, Player) and not player.supports_seek
    assert not await player.is_playing()
    await player.open("http://mac/stream", start_s=120)  # start_s ignored, logged
    call = fake_ha.service_calls("webostv", "command")[0]
    assert call == {
        "entity_id": TV,
        "command": "system.launcher/open",
        "payload": {"target": "http://mac/stream"},
    }
    assert await player.is_playing()  # assumed after a successful open
    pos = await player.position()  # no media_position from the browser player: state only, position 0
    assert pos is not None and pos.position_s == 0 and pos.duration_s is None and pos.state == "playing"
    fake_ha.set(TV, "playing", {"media_position": 42, "media_duration": 1400})
    pos = await player.position()
    assert pos.position_s == 42 and pos.duration_s == 1400 and pos.state == "playing"
    with pytest.raises(PlayerError):
        await player.seek(10)
    await player.pause()
    await player.resume()
    assert [svc for dom, svc, _ in fake_ha.calls if dom == "media_player"] == ["media_pause", "media_play"]
    fake_ha.set(TV, "on", {"app_id": BROWSER_APP})
    await player.stop()
    # never EXIT (no app in front: the TV falls back to its last input): the home app first, then the browser is closed
    assert fake_ha.service_calls("webostv", "button") == []
    assert [(d["command"], d["payload"]) for d in fake_ha.service_calls("webostv", "command")][-2:] == [
        ("system.launcher/launch", {"id": HOME_APP}),
        ("system.launcher/close", {"id": BROWSER_APP}),
    ]
    fake_ha.set(TV, "off")
    assert not await player.is_playing()


async def test_webos_stop_without_a_home_app_opens_the_tv_player_before_closing_the_browser(fake_ha):
    fake_ha.set(TV, "on", {"app_id": BROWSER_APP})
    await WebosLaunchPlayer(fake_ha, TV).stop()
    assert [(d["command"], d["payload"]) for d in fake_ha.service_calls("webostv", "command")] == [
        ("system.launcher/launch", {"id": "com.webos.app.photovideo"}),
        ("system.launcher/close", {"id": BROWSER_APP}),
    ]


async def test_webos_open_failure(fake_ha):
    fake_ha.set(TV, "on")

    def fail(domain: str, service: str, data: dict[str, Any]) -> None:
        raise HaError("webostv: not connected")

    fake_ha.service_hook = fail
    player = WebosLaunchPlayer(fake_ha, TV)
    with pytest.raises(PlayerError):
        await player.open("http://mac/stream")


async def test_leave_browser(fake_ha, fake_sleep):
    def commands():
        return [(d["command"], d["payload"]["id"]) for d in fake_ha.service_calls("webostv", "command")]

    fake_ha.set(TV, "off")
    await leave_browser(fake_ha, TV, sleep=fake_sleep)
    assert fake_ha.calls == []
    # a home screen, a streaming app or an HDMI input in front: nothing (closing it would leave no app in front)
    for app in (HOME_APP, "netflix", "com.webos.app.hdmi1", ""):
        fake_ha.set(TV, "on", {"app_id": app})
        await leave_browser(fake_ha, TV, sleep=fake_sleep)
    assert fake_ha.calls == []
    # the browser in front: the TV's own player is opened first, then the browser closed (never no app in front)
    fake_ha.set(TV, "on", {"app_id": BROWSER_APP})
    await leave_browser(fake_ha, TV, sleep=fake_sleep)
    assert commands() == [
        ("system.launcher/launch", "com.webos.app.photovideo"),
        ("system.launcher/close", BROWSER_APP),
    ]
    assert fake_ha.service_calls("webostv", "button") == []
    fake_ha.calls.clear()
    await leave_browser(
        fake_ha, TV, front_app="", sleep=fake_sleep
    )  # no app named: still never no app in front
    assert commands() == [
        ("system.launcher/launch", "com.webos.app.photovideo"),
        ("system.launcher/close", BROWSER_APP),
    ]


async def test_dlna_start_opens_the_tv_player_in_place_of_the_browser(fake_ha, fake_sleep):
    av = FakeAV()
    hook = functools.partial(leave_browser, fake_ha, TV, sleep=fake_sleep)
    player = dlna_player(av, fake_sleep, before_open=hook)
    fake_ha.set(TV, "on", {"app_id": BROWSER_APP})
    await player.open("http://mac/stream/t1")
    ids = [d["payload"]["id"] for d in fake_ha.service_calls("webostv", "command")]
    assert ids == ["com.webos.app.photovideo", BROWSER_APP]
    assert [c[0] for c in av.calls][:3] == ["Stop", "SetAVTransportURI", "Play"]  # the hook ran first


async def test_leave_browser_survives_failures(fake_ha, fake_sleep):
    def fail(domain: str, service: str, data: dict[str, Any]) -> None:
        raise HaError("webostv: not connected")

    fake_ha.set(TV, "on", {"app_id": BROWSER_APP})
    fake_ha.service_hook = fail
    await leave_browser(fake_ha, TV, sleep=fake_sleep)  # logged, not raised: DLNA still gets its try


# ----------------------------------------------------------------------------- Chromecast
async def test_cast_open_seek_position(fake_ha, fake_sleep):
    fake_ha.set(CC, "off")
    fake_sleep.on_sleep = lambda: fake_ha.set(
        CC,
        "playing",
        {
            "media_position": 10,
            "media_duration": 1400,
            "media_position_updated_at": "2030-01-15T10:00:00+00:00",
        },
    )
    player = CastPlayer(
        fake_ha, CC, sleep=fake_sleep, now=lambda: datetime(2030, 1, 15, 10, 0, 30, tzinfo=UTC)
    )
    assert isinstance(player, Player) and player.supports_seek
    await player.open("http://mac/stream", start_s=300)
    play = fake_ha.service_calls("media_player", "play_media")[0]
    assert play == {
        "entity_id": CC,
        "media_content_id": "http://mac/stream",
        "media_content_type": "video/mp4",
        "extra": {"stream_type": "BUFFERED"},
    }
    assert fake_ha.service_calls("media_player", "media_seek")[0] == {"entity_id": CC, "seek_position": 300}
    # with a title and poster the receiver gets proper metadata (shown instead of "Default Media Receiver")
    player.media_title, player.media_image = "Ван Пис — 6 серия", "http://mac/poster/oneepiece"
    await player.open("http://mac/stream", start_s=0)
    extra = fake_ha.service_calls("media_player", "play_media")[-1]["extra"]
    assert extra["title"] == "Ван Пис — 6 серия" and extra["thumb"] == "http://mac/poster/oneepiece"
    assert extra["metadata"]["images"] == [{"url": "http://mac/poster/oneepiece"}]
    pos = await player.position()
    assert pos.position_s == 40 and pos.duration_s == 1400 and pos.state == "playing"  # 10 s + 30 s elapsed
    await player.pause()
    await player.resume()
    await player.stop()
    assert [s for d, s, _ in fake_ha.calls if d == "media_player"][-3:] == [
        "media_pause",
        "media_play",
        "media_stop",
    ]


async def test_cast_without_extra_is_the_generic_play_media_path(fake_ha, fake_sleep):
    fake_ha.set(
        CC, "playing", {"media_position": 5, "media_position_updated_at": datetime(2026, 1, 1, tzinfo=UTC)}
    )
    player = CastPlayer(
        fake_ha,
        CC,
        cast_extra=False,
        sleep=fake_sleep,
        now=lambda: datetime(2026, 1, 1, 0, 0, 20, tzinfo=UTC),
    )
    player.media_title, player.media_image = "Title", "http://mac/poster/x"
    await player.open("http://mac/stream")
    assert fake_ha.service_calls("media_player", "play_media") == [
        {"entity_id": CC, "media_content_id": "http://mac/stream", "media_content_type": "video/mp4"}
    ]
    pos = await player.position()  # an in-process state carries the timestamp as a datetime, not a string
    assert pos is not None and pos.position_s == 25


async def test_cast_open_without_seek_and_timeout(fake_ha, fake_sleep):
    fake_ha.set(CC, "off")
    player = CastPlayer(fake_ha, CC, sleep=fake_sleep, play_wait_s=2, poll_s=1)
    await player.open("http://mac/stream")
    assert fake_ha.service_calls("media_player", "media_seek") == []
    assert await player.position() is None
    with pytest.raises(PlayerError, match="not playing"):
        await player.open("http://mac/stream", start_s=5)


# ----------------------------------------------------------------------------- target
async def test_ha_target_prepare_ok(fake_ha, fake_sleep):
    fake_ha.set(TV, "off")
    fake_sleep.on_sleep = lambda: fake_ha.set(TV, "on")
    target = HaTarget(
        fake_ha, name="living_room", tv_entity=TV, script_entity="script.prepare_tv", sleep=fake_sleep
    )
    assert isinstance(target, TargetPreparer)
    await target.prepare()
    assert fake_ha.service_calls("media_player", "turn_on") == [
        {"entity_id": TV}
    ]  # the TV was off: switched on
    assert fake_ha.service_calls("script", "prepare_tv") == [{"target": "living_room", "media_player": TV}]


async def test_ha_target_prepare_timeout(fake_ha, fake_sleep):
    fake_ha.set(TV, "unavailable")
    target = HaTarget(
        fake_ha,
        name="living_room",
        tv_entity=TV,
        script_entity="",
        turn_on=False,
        timeout_s=3,
        sleep=fake_sleep,
    )
    with pytest.raises(TargetError, match="did not come on"):
        await target.prepare()
    assert fake_ha.calls == []


async def test_ha_target_tv_on_reads_the_state_without_waking(fake_ha, fake_sleep, monkeypatch):
    target = HaTarget(fake_ha, name="living_room", tv_entity=TV, script_entity="script.prepare_tv")
    for state, on in (("on", True), ("playing", True), ("off", False), ("unavailable", False)):
        fake_ha.set(TV, state)
        assert await target.tv_on() is on
    assert await HaTarget(fake_ha, name="bedroom", tv_entity="media_player.none").tv_on() is False

    async def down(entity_id):
        raise HaError("GET /api/states -> 502")

    monkeypatch.setattr(fake_ha, "get_state", down)
    assert await target.tv_on() is False  # not known to be on: autoplay must not start
    assert fake_ha.calls == []  # never a service call: no wake


async def test_ha_target_tv_on_reads_the_power_entity(fake_ha):
    power = "media_player.cast_tv_power"
    target = HaTarget(fake_ha, name="bedroom", tv_entity=CC, power_entity=power)
    assert target.power_entity == power and target.tv_entity == CC
    fake_ha.set(CC, "off")  # no cast app running (about 10 s after a media_stop), the TV itself is on
    fake_ha.set(power, "on")
    assert await target.tv_on() is True
    for state in ("off", "unavailable"):
        fake_ha.set(CC, "idle")  # the cast entity alone would say "on"
        fake_ha.set(power, state)
        assert await target.tv_on() is False
    assert fake_ha.calls == []  # never a service call: no wake
    # no power entity: the TV entity itself, as before
    plain = HaTarget(fake_ha, name="bedroom", tv_entity=CC)
    assert plain.power_entity == CC
    fake_ha.set(CC, "off")
    assert await plain.tv_on() is False
    fake_ha.set(CC, "idle")
    assert await plain.tv_on() is True


# ----------------------------------------------------------------------------- generic play_media
class Mono:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


async def test_play_media_seeks_only_when_the_entity_can(fake_ha, fake_sleep):
    fake_ha.set(CC, "playing", {"supported_features": 1})  # PAUSE only
    player = PlayMediaPlayer(fake_ha, CC, sleep=fake_sleep)
    await player.open("http://mac/stream", start_s=300)
    assert not player.supports_seek
    assert fake_ha.service_calls("media_player", "media_seek") == []
    with pytest.raises(PlayerError, match="cannot seek"):
        await player.seek(10)
    fake_ha.set(CC, "playing", {"supported_features": 3})  # PAUSE | SEEK
    await player.open("http://mac/stream", start_s=300)
    assert player.supports_seek
    assert fake_ha.service_calls("media_player", "media_seek") == [{"entity_id": CC, "seek_position": 300}]


async def test_play_media_without_a_position_keeps_the_session_alive(fake_ha, fake_sleep):
    mono = Mono()
    fake_ha.set(CC, "playing", {"supported_features": 3})
    player = PlayMediaPlayer(fake_ha, CC, sleep=fake_sleep, monotonic=mono)
    assert await player.position() is None  # nothing opened yet
    await player.open("http://mac/stream", start_s=0)
    first = await player.position()
    assert first is not None and first.state == "playing" and first.position_s == 0
    mono.now += 42
    assert (await player.position()).position_s == 42  # estimated from the time that passed
    fake_ha.set(CC, "paused", {"supported_features": 3})
    mono.now += 10
    paused = await player.position()
    assert paused.state == "paused" and paused.position_s == 52
    mono.now += 100
    assert (await player.position()).position_s == 52  # frozen while paused
    fake_ha.set(CC, "idle", {"supported_features": 3})
    assert (await player.position()).state == "stopped"
    fake_ha.set(CC, "playing", {"supported_features": 3, "media_position": 7, "media_duration": 90})
    reported = await PlayMediaPlayer(fake_ha, CC, sleep=fake_sleep, monotonic=mono).position()
    assert reported is not None and reported.position_s == 7  # a reported position is used as is
