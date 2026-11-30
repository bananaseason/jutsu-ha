"""Service use cases with the fake site / players / notifier: play, continue, next, stop, lists, settings,
switch target, login-required mode, error replies, text command dispatch."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.jutsu_tv.const import VERSION
from custom_components.jutsu_tv.core.models import Episode, Source
from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.core.site import GatedError, LoginExpired, SiteError
from custom_components.jutsu_tv.fakes import FakeClock, FakePlayer, FakePreparer, FakeSite, demo_catalogue
from custom_components.jutsu_tv.i18n import t
from custom_components.jutsu_tv.tracker.loop import Tracker
from custom_components.jutsu_tv.tracker.session import State


def onepiece(site: FakeSite):
    return next(a for a in site.catalogue if a.slug == "onepiece")


# --- play -------------------------------------------------------------------------------------------------------


async def test_play_first_episode_on_living_room(
    clock: FakeClock, service: Service, players, site: FakeSite, proxy
) -> None:
    r = await clock.drive(service.play("ван пис"))
    assert r.ok and r.handled
    assert r.text == t("play.started_from_start", title="Ван Пис", episode="1 серия", target="в гостиной")
    assert service.tracker.state is State.PLAYING
    assert r.data["episode"]["slug"] == "onepiece" and r.data["episode"]["episode"] == 1
    assert players["dlna"].url is not None and players["dlna"].url.startswith("http://127.0.0.1:8123/stream/")
    token = players["dlna"].url.rsplit("/", 1)[1]
    entry = proxy.registry.get(token)
    assert entry is not None and "q=1080" in entry.url and entry.headers["Referer"]
    assert ("sources", onepiece(site).episodes()[0].id) in site.calls


async def test_play_specific_episode_and_target(clock: FakeClock, service: Service, players) -> None:
    r = await clock.drive(service.play("one piece", episode=3, target="bedroom"))
    assert r.ok and "3 серия" in r.text
    assert players["cast"].url is not None and players["dlna"].url is None
    assert service.tracker.session is not None and service.tracker.session.target == "bedroom"
    assert (await service.settings())["target"] == "bedroom"


async def test_play_season_episode(clock: FakeClock, service: Service) -> None:
    r = await clock.drive(service.play("frieren", season=2, episode=1))
    assert r.ok and "2 сезон, 1 серия" in r.text


async def test_play_unknown_episode(clock: FakeClock, service: Service) -> None:
    r = await clock.drive(service.play("naruto", episode=99))
    assert not r.ok and r.text == t("error.no_episode", title="Наруто", episode="99 серия")


async def test_play_not_found(clock: FakeClock, service: Service) -> None:
    r = await clock.drive(service.play("nonexistent"))
    assert not r.ok and r.text == t("error.not_found", query="nonexistent")


async def test_play_resumes_from_site_position(
    clock: FakeClock, service: Service, site: FakeSite, players
) -> None:
    ep = onepiece(site).episodes()[0]
    site.positions[ep.id] = (100, 600)
    r = await clock.drive(service.play("onepiece"))
    assert r.text == t(
        "play.started", title="Ван Пис", episode="1 серия", position="01:35", target="в гостиной"
    )
    assert players["dlna"].calls[0] == ("open", (players["dlna"].url, 95))


async def test_play_skips_watched_episodes(clock: FakeClock, service: Service, site: FakeSite) -> None:
    eps = onepiece(site).episodes()
    site.watched.update({eps[0].id, eps[1].id})
    r = await clock.drive(service.play("onepiece"))
    assert "3 серия" in r.text


async def test_quality_fallback_and_per_anime_setting(
    clock: FakeClock, service: Service, proxy, players
) -> None:
    r = await clock.drive(service.play("onepiece", quality=720))
    assert r.ok
    token = players["dlna"].url.rsplit("/", 1)[1]
    assert "q=720" in proxy.registry.get(token).url
    assert Service.pick_source([Source(480, "a"), Source(1080, "b")], 720).quality == 480
    assert Service.pick_source([Source(1080, "b")], 720).quality == 1080
    assert Service.pick_source([], 720) is None


async def test_play_replaces_current(clock: FakeClock, service: Service, players) -> None:
    await clock.drive(service.play("onepiece"))
    r = await clock.drive(service.play("naruto"))
    assert r.ok and r.text.startswith(t("play.replaced", old="Ван Пис", new="Наруто"))
    assert players["dlna"].calls.count(("stop", None)) == 1


async def test_play_invalid_arguments(clock: FakeClock, service: Service) -> None:
    assert not (await clock.drive(service.play("onepiece", quality=999))).ok
    assert not (await clock.drive(service.play("onepiece", target="kitchen"))).ok


async def test_play_tv_off(clock: FakeClock, service: Service, preparers) -> None:
    preparers["living_room"].fail = True
    r = await clock.drive(service.play("onepiece"))
    assert not r.ok and r.text == t("error.tv_off")
    assert service.tracker.state is State.IDLE


async def test_play_player_failed(clock: FakeClock, service: Service, players) -> None:
    players["dlna"].fail_open = True
    players["webos"].fail_open = True
    r = await clock.drive(service.play("onepiece"))
    assert not r.ok and r.text == t("error.player_failed", quality=1080)
    assert service.last_error is not None


def _start_attr(service: Service, notifier) -> dict:
    name = "now_playing"
    return next(x["entities"][name] for x in reversed(notifier.states) if name in x.get("entities", {}))[
        "attributes"
    ]["start"]


async def test_now_playing_tells_a_start_and_why_it_failed(
    clock: FakeClock, service: Service, preparers, notifier
) -> None:
    """Pressing play on a TV that never comes on: the panel must not show nothing for the 35 s wait. The sensor says
    ``starting`` from the press, then ``failed`` after the give-up."""
    assert _start_attr(service, notifier) == {"phase": ""}
    preparers["living_room"].hang = True
    task = asyncio.ensure_future(service.play("naruto", episode=2))
    await clock.run(3)
    start = _start_attr(service, notifier)
    assert start["phase"] == "starting" and start["step"] == "tv"
    assert (start["slug"], start["anime"], start["episode_label"]) == ("naruto", "Наруто", "2 серия")
    assert start["target"] == "living_room" and start["since"]
    r = await clock.drive(task)
    assert not r.ok and r.text == t("error.tv_off")
    failed = _start_attr(service, notifier)
    assert failed["phase"] == "failed" and failed["error"] == "tv" and failed["text"] == t("error.tv_off")
    assert failed["episode_label"] == "2 серия" and failed["at"] and "step" not in failed

    preparers["living_room"].hang = False  # the TV is back: the next press plays and the failure is gone
    r = await clock.drive(service.play("naruto", episode=2))
    assert r.ok and _start_attr(service, notifier) == {"phase": ""}


async def test_a_refused_start_is_told_through_the_sensor(
    clock: FakeClock, service: Service, site: FakeSite, preparers, notifier
) -> None:
    """The panel starts HA's scripts without waiting and HA drops the reply of ``/play``: a start refused before any TV
    was asked (the site is down, no such episode) must still reach the screen."""
    site.down = True
    r = await clock.drive(service.start_request(service.play("onepiece")))
    assert not r.ok and r.text == t("error.site_down")
    start = _start_attr(service, notifier)
    assert (start["phase"], start["error"], start["text"]) == ("failed", "refused", t("error.site_down"))
    assert start["at"] and "slug" not in start  # nothing was resolved

    site.down = False
    r = await clock.drive(service.start_request(service.continue_()))  # nothing was ever played
    assert _start_attr(service, notifier)["text"] == t("play.nothing_to_continue")

    # a start the tracker itself gave up on keeps its own reason and its episode
    preparers["living_room"].fail = True
    r = await clock.drive(service.start_request(service.play("naruto", episode=2)))
    start = _start_attr(service, notifier)
    assert (start["phase"], start["error"], start["episode_label"]) == ("failed", "tv", "2 серия")

    preparers["living_room"].fail = False  # and one that plays leaves nothing behind
    r = await clock.drive(service.start_request(service.play("naruto", episode=2)))
    assert r.ok and _start_attr(service, notifier) == {"phase": ""}


async def test_play_gated(clock: FakeClock, service: Service, site: FakeSite) -> None:
    site.gated.add(onepiece(site).episodes()[0].id)
    r = await clock.drive(service.play("onepiece"))
    assert not r.ok and r.text == t("error.gated")


async def test_play_site_down(clock: FakeClock, service: Service, site: FakeSite) -> None:
    site.down = True
    r = await clock.drive(service.play("onepiece"))
    assert not r.ok and r.text == t("error.site_down")


# --- continue / next / prev ---------------------------------------------------------------------------------------


async def test_continue_nothing(clock: FakeClock, service: Service) -> None:
    r = await clock.drive(service.continue_())
    assert not r.ok and r.text == t("play.nothing_to_continue")


async def test_continue_uses_local_progress_when_fresh(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    await clock.drive(service.play("naruto"))
    await clock.run(125)  # two saves
    stopped = await service.stop()
    assert stopped.ok and service.tracker.state is State.IDLE
    pos = (await service.repo.last_progress("naruto")).position_s
    assert pos >= 120
    r = await clock.drive(service.continue_())
    assert r.ok and r.text.startswith("▶️ Продолжаю: Наруто, 1 серия, с ")
    assert service.tracker.session.start_s == pos - 5


async def test_continue_starts_the_current_episode_not_the_first(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    """▶ («продолжи») must not start episode 1 of an anime whose episode 7 is half watched.

    The site adapter chooses from the watched marks of the anime it is given and the service gave it the catalogue
    copy, which has none. Now the library's current-episode rule decides, after the page's marks were mirrored."""
    eps = onepiece(site).episodes()
    site.watched.update(e.id for e in eps[:2])  # watched on the site, this app never played them
    site.positions[eps[2].id] = (300, 1400)  # … and stopped in the third
    r = await clock.drive(service.play("onepiece"))  # «смотри ван пис»: the same resume point
    assert r.ok and service.tracker.session.episode.id == eps[2].id
    assert service.tracker.session.start_s == 295  # the site's position: the app had none
    await clock.run(125)
    await service.stop()
    await clock.run(700)  # the local position is no longer "fresh": the long way decides
    r = await clock.drive(service.continue_())
    assert r.ok and service.tracker.session.episode.id == eps[2].id
    assert service.tracker.session.start_s >= 295 + 120 - 5
    assert ("resume_point", "onepiece") not in site.calls


async def test_resume_point_is_the_first_unwatched_after_the_last_watched(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    eps = onepiece(site).episodes()
    site.watched.update({eps[0].id, eps[1].id, eps[3].id})  # the third was skipped
    r = await clock.drive(service.play("onepiece"))
    assert r.ok and service.tracker.session.episode.id == eps[4].id
    assert service.tracker.session.start_s == 0


async def test_resume_point_of_a_finished_anime_is_its_last_episode(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    eps = [e for e in onepiece(site).episodes() if e.kind != "film"]
    site.watched.update(e.id for e in eps)
    r = await clock.drive(service.play("onepiece"))
    assert r.ok and service.tracker.session.episode.id == eps[-1].id


async def test_next_and_prev(clock: FakeClock, service: Service) -> None:
    await clock.drive(service.play("naruto", episode=2))
    r = await clock.drive(service.next())
    assert r.ok and r.text == t("play.episode", title="Наруто", episode="3 серия")
    r = await clock.drive(service.next())
    assert not r.ok and r.text == t("play.no_next", title="Наруто")
    assert await service.repo.get_follow("naruto") is not None  # auto-follow
    r = await clock.drive(service.prev())
    assert r.ok and "2 серия" in r.text
    await clock.drive(service.play("naruto", episode=1))
    r = await clock.drive(service.prev())
    assert not r.ok and r.text == t("play.no_prev", title="Наруто")


async def test_next_without_session_uses_last_session_row(service: Service, clock: FakeClock) -> None:
    await clock.drive(service.play("naruto", episode=1))
    await service.stop()
    r = await clock.drive(service.next())
    assert r.ok and "2 серия" in r.text


async def test_next_nothing(clock: FakeClock, service: Service) -> None:
    assert not (await clock.drive(service.next())).ok


# --- stop / pause / resume ---------------------------------------------------------------------------------------


async def test_stop_pause_resume_replies(service: Service, clock: FakeClock) -> None:
    assert (await service.stop()).text == t("stop.nothing")
    assert (await service.pause()).text == t("pause.nothing")
    assert (await service.resume()).text == t("resume.nothing")
    await clock.drive(service.play("onepiece"))
    await clock.run(10)
    assert (await service.pause()).text == t("pause.done")
    assert (await service.resume()).text == t("resume.done")
    r = await service.stop()
    assert r.text.startswith("⏹ Остановил на 00:1")


# --- end of episode ------------------------------------------------------------------------------------------------


async def test_autoplay_default_is_silent(
    service: Service, players, notifier, clock: FakeClock, site
) -> None:
    assert service.rules.countdown_s == 0
    players["dlna"].duration_s = 100
    await clock.drive(service.play("onepiece"))
    sent_before = len(notifier.sent)
    await clock.run(105)
    await clock.run(20)
    assert service.tracker.state is State.PLAYING and service.tracker.session.episode.number == 2
    assert onepiece(site).episodes()[0].id in site.watched
    assert notifier.sent[sent_before:] == []  # no countdown message, no «Включаю…» reply


async def test_autoplay_failed_start_still_reports(
    service: Service, players, notifier, clock: FakeClock
) -> None:
    players["dlna"].duration_s = 100
    await clock.drive(service.play("onepiece"))
    players["dlna"].fail_open = True
    players["webos"].fail_open = True
    sent_before = len(notifier.sent)
    await clock.run(105)
    await clock.run(40)
    assert notifier.sent[sent_before:] == [t("error.player_failed", quality=1080)]
    assert notifier.sent_kinds[-1] == "autoplay_failed"
    assert notifier.dropped[-1][0] == "playback_failed"  # off by default: the channels would drop it


async def test_autoplay_countdown_message_and_next(
    service: Service, players, notifier, clock: FakeClock, site
) -> None:
    service.rules.countdown_s = 15
    players["dlna"].duration_s = 100
    await clock.drive(service.play("onepiece"))
    await clock.run(101)
    assert service.tracker.state is State.COUNTDOWN
    assert notifier.sent[-1] == t("end.countdown", next="2 серия", seconds=15)
    assert notifier.sent_kinds[-1] == "next_up"
    assert onepiece(site).episodes()[0].id in site.watched
    sent_before = len(notifier.sent)
    await clock.run(20)
    assert service.tracker.state is State.PLAYING and service.tracker.session.episode.number == 2
    assert notifier.sent[sent_before:] == []  # a start that worked sends no «Включаю…»


async def test_autoplay_off_asks(service: Service, players, notifier, clock: FakeClock) -> None:
    r = await service.set_settings(autoplay=False)
    assert r.text == t("autoplay.off") and not service.autoplay_enabled()
    players["dlna"].duration_s = 100
    await clock.drive(service.play("onepiece"))
    await clock.run(101)
    assert service.tracker.state is State.IDLE
    assert notifier.sent[-1] == t("end.ask", next="2 серия") and notifier.sent_kinds[-1] == "next_up"
    assert (await service.stop()).text == t("stop.nothing")


async def test_last_episode_message_and_auto_follow(
    service: Service, players, notifier, clock: FakeClock
) -> None:
    players["dlna"].duration_s = 100
    await clock.drive(service.play("naruto", episode=3))
    await clock.run(101)
    assert notifier.sent[-1] == t("end.last", title="Наруто") and notifier.sent_kinds[-1] == "series_end"
    assert await service.repo.get_follow("naruto") is not None


# --- TV-side playlist ----------------------------------------------------------------------------------------


def stream_token(url: str) -> str:
    return url.rsplit("/", 1)[1]


async def test_next_token_minted_and_queued_on_tv(
    service: Service, players, site: FakeSite, proxy, clock: FakeClock
) -> None:
    players["dlna"].supports_next_uri = True
    await clock.drive(service.play("onepiece"))
    await clock.run(0)
    s = service.tracker.session
    assert s is not None and s.state is State.PLAYING and s.next_url is not None
    eps = onepiece(site).episodes()
    assert ("sources", eps[1].id) in site.calls  # resolved right before SetNextAVTransportURI
    cur, nxt = stream_token(s.url), stream_token(s.next_url)
    assert s.tokens == {cur: eps[0], nxt: eps[1]}
    assert proxy.registry.pinned(cur) and proxy.registry.pinned(nxt)
    assert "q=1080" in proxy.registry.get(nxt).url and proxy.registry.get(nxt).refresh is not None
    assert players["dlna"].next_url == s.next_url and players["dlna"].calls[-1] == ("set_next", s.next_url)
    assert s.next_episode.id == eps[1].id and s.snapshot()["next_queued"]


async def test_tv_advance_saves_progress_rolls_session_and_releases_token(
    service: Service, players, site: FakeSite, proxy, notifier, clock: FakeClock, repo
) -> None:
    players["dlna"].supports_next_uri = True
    players["dlna"].duration_s = 600
    await clock.drive(service.play("onepiece"))
    await clock.run(30)
    s = service.tracker.session
    eps = onepiece(site).episodes()
    first_token = stream_token(s.url)
    assert players["dlna"].press_next()  # the remote
    await clock.run(5)
    assert s.episode.id == eps[1].id and s.state is State.PLAYING and s.position_s <= 6
    assert site.positions[eps[0].id][0] >= 30 and eps[0].id not in site.watched  # finalised, not watched
    assert proxy.registry.get(first_token) is None  # released
    assert stream_token(s.url) in s.tokens and stream_token(s.next_url) in s.tokens  # current + following
    assert players["dlna"].next_url == s.next_url and s.next_episode.id == eps[2].id
    now_playing = notifier.states[-1]["entities"]["now_playing"]
    assert now_playing["state"] == "playing" and now_playing["attributes"]["episode"] == 2
    row = await repo.last_session()
    assert row is not None and row.episode_id == eps[1].id
    assert (await service.status())["session"]["episode"] == 2


async def test_tv_natural_end_marks_watched_no_countdown(
    service: Service, players, site: FakeSite, notifier, clock: FakeClock
) -> None:
    players["dlna"].supports_next_uri = True
    players["dlna"].auto_advance = True
    players["dlna"].duration_s = 100
    await clock.drive(service.play("onepiece"))
    sent_before = len(notifier.sent)
    await clock.run(105)
    s = service.tracker.session
    eps = onepiece(site).episodes()
    assert s.episode.id == eps[1].id and s.state is State.PLAYING
    assert eps[0].id in site.watched and site.positions[eps[0].id][0] == 100
    assert notifier.sent[sent_before:] == []  # no countdown message, no "playing next" reply
    assert ("stop", None) not in players["dlna"].calls


async def test_stop_releases_both_tokens(service: Service, players, proxy, clock: FakeClock) -> None:
    players["dlna"].supports_next_uri = True
    await clock.drive(service.play("onepiece"))
    await clock.run(10)
    s = service.tracker.session
    tokens = list(s.tokens)
    assert len(tokens) == 2 and all(proxy.registry.pinned(tk) for tk in tokens)
    await service.stop()
    assert s.tokens == {} and [proxy.registry.get(tk) for tk in tokens] == [None, None]
    assert players["dlna"].next_url is None


async def test_autoplay_off_queues_nothing(
    service: Service, players, site: FakeSite, clock: FakeClock
) -> None:
    await service.set_settings(autoplay=False)
    players["dlna"].supports_next_uri = True
    await clock.drive(service.play("onepiece"))
    await clock.run(10)
    s = service.tracker.session
    assert s.next_url is None and len(s.tokens) == 1 and players["dlna"].next_url is None
    assert ("sources", onepiece(site).episodes()[1].id) not in site.calls


async def test_last_episode_queues_nothing(service: Service, players, notifier, clock: FakeClock) -> None:
    players["dlna"].supports_next_uri = True
    players["dlna"].duration_s = 100
    await clock.drive(service.play("naruto", episode=3))
    await clock.run(10)
    assert players["dlna"].next_url is None and len(service.tracker.session.tokens) == 1
    await clock.run(95)
    assert notifier.sent[-1] == t("end.last", title="Наруто")


async def test_next_source_error_falls_back_to_countdown(
    service: Service, players, site: FakeSite, notifier, clock: FakeClock
) -> None:
    service.rules.countdown_s = 15
    players["dlna"].supports_next_uri = True
    players["dlna"].duration_s = 100
    eps = onepiece(site).episodes()
    site.gated.add(eps[1].id)  # the next episode cannot be resolved now
    await clock.drive(service.play("onepiece"))
    await clock.run(10)
    assert players["dlna"].next_url is None and service.last_error and "placeholder" in service.last_error
    await clock.run(95)
    assert service.tracker.state is State.COUNTDOWN  # the existing flow (and its reply) still handles the end


async def test_expired_link_refresher_reresolves(
    service: Service, players, site: FakeSite, proxy, clock
) -> None:
    players["dlna"].supports_next_uri = True
    await clock.drive(service.play("onepiece"))
    await clock.run(0)
    s = service.tracker.session
    entry = proxy.registry.get(stream_token(s.next_url))
    old_url = entry.url
    site.sample_url = "https://cdn.invalid/resigned.mp4"  # the site hands out a newly signed link
    assert await entry.refresh() == old_url.replace(
        "https://www.w3schools.com/html/mov_bbb.mp4", site.sample_url
    )
    site.down = True
    assert await entry.refresh() is None and "fake site down" in (service.last_error or "")
    site.down, site.logged_in = False, False
    assert await entry.refresh() is None and service.login_required


async def test_stop_during_countdown(service: Service, players, clock: FakeClock) -> None:
    service.rules.countdown_s = 15
    players["dlna"].duration_s = 100
    await clock.drive(service.play("onepiece"))
    await clock.run(101)
    r = await service.stop()
    assert r.text == t("stop.countdown_cancelled")


# --- settings / quality / switch target ---------------------------------------------------------------------------


async def test_settings(service: Service, notifier) -> None:
    r = await service.set_settings(autoplay=True, quality=720, target="bedroom")
    assert r.ok and r.data["settings"]["autoplay"] is True and r.data["settings"]["target"] == "bedroom"
    assert r.data["settings"]["quality"] == 720
    assert "автовоспроизведение вкл" in r.text and "720p" in r.text
    assert not (await service.set_settings(quality=5)).ok
    assert not (await service.set_settings(target="garage")).ok
    assert notifier.states[-1]["settings"] == {
        "autoplay": True,
        "skip_opening": False,
        "skip_ending": False,
        "target": "bedroom",
    }
    assert (await service.set_settings()).ok


async def test_skip_settings_round_trip(service: Service, notifier, repo) -> None:
    """Both default off; each key is stored on its own, read live through the tracker hooks, mirrored to HA."""
    assert not service.skip_opening_enabled() and not service.skip_ending_enabled()
    assert (await service.settings())["skip_opening"] is False
    r = await service.set_settings(skip_opening=True)
    assert r.ok and "пропуск опенингов вкл" in r.text and r.data["settings"]["skip_opening"] is True
    assert service.skip_opening_enabled() and not service.skip_ending_enabled()
    assert notifier.states[-1]["settings"]["skip_opening"] is True
    assert notifier.states[-1]["settings"]["skip_ending"] is False
    r = await service.set_settings(skip_ending=True, skip_opening=False)
    assert "пропуск эндингов вкл" in r.text and "пропуск опенингов выкл" in r.text
    assert not service.skip_opening_enabled() and service.skip_ending_enabled()
    assert (await service.status())["settings"]["skip_ending"] is True
    assert (await repo.get_setting("skip_ending")) is True and (
        await repo.get_setting("skip_opening")
    ) is False
    await service.set_settings(autoplay=False)  # other settings do not touch them
    assert service.skip_ending_enabled() and not service.autoplay_enabled()
    service._skip_opening, service._skip_ending = False, False  # a restart reads them back from the database
    await service.start()
    assert service.skip_ending_enabled() and not service.skip_opening_enabled()


async def test_quality_restarts_from_position(service: Service, clock: FakeClock, players, proxy) -> None:
    assert not (await clock.drive(service.quality(123))).ok
    assert not (await clock.drive(service.quality(720))).ok  # nothing to apply to yet
    await clock.drive(service.play("onepiece"))
    await clock.run(30)
    r = await clock.drive(service.quality(480))
    assert r.text == t("quality.changed", quality=480)
    s = service.tracker.session
    assert 29 <= s.start_s <= 32 and s.quality == 480
    assert await service.repo.get_setting("quality:onepiece") == 480
    await service.stop()
    r = await clock.drive(service.quality(720))
    assert r.text == t("quality.saved", quality=720, title="Ван Пис")


async def test_switch_target_seek_and_no_seek(service: Service, clock: FakeClock, players) -> None:
    assert not (await clock.drive(service.switch_target("bedroom"))).ok
    assert not (await clock.drive(service.switch_target("attic"))).ok
    await clock.drive(service.play("onepiece"))
    await clock.run(40)
    assert (await clock.drive(service.switch_target("living_room"))).text == t(
        "play.switch_same", target="в гостиной"
    )
    r = await clock.drive(service.switch_target("bedroom"))
    assert r.ok and r.text.startswith("▶️ Продолжаю в спальне: Ван Пис, 1 серия, с 00:4")
    assert players["cast"].calls[0][0] == "open" and players["cast"].calls[0][1][1] >= 40
    # back to the living room through the webOS browser: no seek
    players["dlna"].fail_open = True
    r = await clock.drive(service.switch_target("living_room"))
    assert r.ok and r.text == t(
        "play.switch_no_seek", target="в гостиной", title="Ван Пис", episode="1 серия"
    )


# --- follow / lists ------------------------------------------------------------------------------------------------


async def test_follow_unfollow_following(service: Service) -> None:
    assert (await service.following()).text == t("follow.empty")
    r = await service.follow("фрирен")
    assert r.text == t("follow.done", title="Провожающая в последний путь Фрирен")
    assert (await service.follow("frieren")).text.startswith("Уже слежу")
    assert (await service.following()).text == "Слежу: Провожающая в последний путь Фрирен."
    assert not (await service.unfollow("nothing")).ok
    r = await service.unfollow("frieren")
    assert r.ok and r.text.startswith("Больше не слежу")
    assert not (await service.unfollow("frieren")).ok
    assert not (await service.follow("")).ok


async def test_watching_list_and_pick(service: Service, clock: FakeClock) -> None:
    assert (await service.watching("c1")).text == t("watching.empty")
    await clock.drive(service.play("onepiece"))
    await clock.run(70)
    await service.stop()
    await clock.drive(service.play("naruto", episode=2))
    await clock.run(70)
    await service.stop()
    r = await service.watching("c1")
    assert r.text.startswith("1. Наруто — 2 серия (") and "2. Ван Пис — 1 серия (" in r.text
    assert r.data["list"]
    r = await clock.drive(service.pick(2, "c1"))
    assert r.ok and "Ван Пис" in r.text and service.tracker.session.episode.anime_slug == "onepiece"
    assert (await clock.drive(service.pick(1, "c1"))).text == t("pick.expired")  # consumed


async def test_pick_errors(service: Service, clock: FakeClock, wall) -> None:
    assert (await clock.drive(service.pick(1, "c9"))).text == t("pick.expired")
    await service.search("ван", "c9")
    assert (await clock.drive(service.pick(7, "c9"))).text == t("pick.bad_number", number=7)
    clock.advance(601)  # TTL 10 min
    assert (await clock.drive(service.pick(1, "c9"))).text == t("pick.expired")


async def test_search(service: Service, site: FakeSite) -> None:
    r = await service.search("ван", "c1")
    assert r.ok and r.text.startswith("Нашёл: 1. Ван Пис") and r.data["items"][0]["slug"] == "onepiece"
    assert not (await service.search("zzz", "c1")).ok
    site.down = True
    assert (await service.search("ван", "c1")).text == t("error.site_down")


async def test_disambiguation_list(clock: FakeClock, service: Service, site: FakeSite) -> None:
    extra = demo_catalogue()[0]
    extra.slug, extra.title_ru, extra.aliases = "onepiece-film", "Ван Пис: фильмы", []
    site.catalogue.append(extra)
    r = await clock.drive(service.play("ван"))
    assert r.text.startswith("Что именно? 1. Ван Пис  2. Ван Пис: фильмы") and r.data["list"]
    r = await clock.drive(service.pick(2, ""))  # no chat id -> no pending list was stored
    assert r.text == t("pick.expired")
    r = await clock.drive(service.play("ван пис"))  # exact title match wins without asking
    assert r.ok and r.text.startswith("▶️ Ван Пис, 1 серия")


async def test_new_episodes_list(clock: FakeClock, service: Service, repo, site: FakeSite) -> None:
    assert (await service.new_episodes("c1")).text == t("new.empty")
    anime = onepiece(site)
    await repo.upsert_anime(anime)
    await repo.add_notification(anime.episodes()[4].id)
    r = await service.new_episodes("c1")
    assert r.text.startswith("Новое: 1. Ван Пис — 5 серия (")
    r = await clock.drive(service.pick(1, "c1"))
    assert r.ok and "5 серия" in r.text


# --- status / login ------------------------------------------------------------------------------------------------


async def test_status_and_health(service: Service, clock: FakeClock) -> None:
    st = await service.status()
    assert st["login"]["ok"] and st["session"] is None and st["tv"]["state"] == "idle"
    r = await service.status_reply()
    assert r.text == t("status.line", login="ок", tv="ничего не играет", last="ничего")
    await clock.drive(service.play("onepiece", episode=2))
    st = await service.status()
    assert st["session"]["state"] == "playing" and st["session"]["anime"] == "Ван Пис"
    assert (await service.status_reply()).text.startswith(
        "Сессия jut.su: ок. Телевизор: играет Ван Пис, 2 серия"
    )
    await service.pause()
    assert "пауза (" in (await service.status_reply()).text
    h = service.health()
    assert h["ok"] and h["version"] == VERSION and h["uptime_s"] >= 0 and h["state"] == "paused"


async def test_login_expired_flow(service: Service, site: FakeSite, notifier, clock: FakeClock) -> None:
    site.logged_in = False
    r = await clock.drive(service.play("onepiece"))
    assert not r.ok and r.text == t("login.expired")
    assert service.login_required and notifier.sent == [t("login.expired")]
    assert notifier.sent_kinds == ["login"]
    assert (await clock.drive(service.play("onepiece"))).text == t("login.expired")
    assert len(notifier.sent) == 1  # told once
    ls = await service.login_status()
    assert ls["logged_in"] is False
    site.logged_in = True
    ls = await service.login_status()
    assert ls["logged_in"] and not service.login_required and notifier.sent[-1] == t("login.restored")
    assert (await clock.drive(service.play("onepiece"))).ok


async def test_login_command_without_stored_credentials(
    clock: FakeClock, service: Service, site: FakeSite
) -> None:
    r = await clock.drive(service.login())
    assert not r.ok and r.text == t("login.no_credentials") and site.logins == []


async def test_progress_sync_errors_do_not_break_playback(service: Service, site: FakeSite, clock) -> None:
    await clock.drive(service.play("onepiece"))
    site.down = True
    await clock.run(65)
    assert service.tracker.state is State.PLAYING
    assert (await service.repo.last_progress("onepiece")).synced_at is None
    site.down = False
    site.logged_in = False
    await clock.run(65)
    assert service.login_required and service.tracker.state is State.PLAYING


# --- text command dispatch --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expect"),
    [
        ("смотри ван пис", "▶️ Ван Пис, 1 серия. Включаю в гостиной."),
        ("ван пис 2 серия", "▶️ Ван Пис, 2 серия. Включаю в гостиной."),
        ("помощь", t("help.text")),
        ("статус", "Сессия jut.su: ок."),
        ("за чем слежу", t("follow.empty")),
        ("следить за наруто", t("follow.done", title="Наруто")),
        ("найди фрирен", "Нашёл: 1. Провожающая"),
        ("что я смотрю", t("watching.empty")),
        ("новые серии", t("new.empty")),
        ("автоплей выкл", t("autoplay.off")),
        ("стоп", t("stop.nothing")),
        ("пауза", t("pause.nothing")),
        ("играй", t("resume.nothing")),
        ("продолжи", t("play.nothing_to_continue")),
        ("следующая", t("play.nothing_to_continue")),
        ("предыдущая", t("play.nothing_to_continue")),
        ("качество 720", t("play.nothing_to_continue")),
        ("залогинь аниме", t("login.no_credentials")),
        ("3", t("pick.expired")),
    ],
)
async def test_command_dispatch(clock: FakeClock, service: Service, text: str, expect: str) -> None:
    r = await clock.drive(service.command(text, "chat1", "telegram"))
    assert r.handled and r.text.startswith(expect)


async def test_command_falls_through(clock: FakeClock, service: Service) -> None:
    r = await clock.drive(service.command("привет как дела", "chat1", "telegram"))
    assert not r.handled and r.text == ""


async def test_command_bare_text_with_the_real_parser(clock: FakeClock, service: Service, players) -> None:
    """The parser returns kind="play", verb=None for any bare text: only a known anime may be played,
    everything else falls through to the AI assistant."""
    from custom_components.jutsu_tv.core import commands

    service.parse = commands.parse
    r = await clock.drive(service.command("привет как дела", "chat1", "telegram"))
    assert not r.handled and r.text == ""
    r = await clock.drive(service.command("ван пис", "chat1", "telegram"))
    assert not r.handled  # catalogue still empty: nothing known yet, no site search for bare text
    await clock.drive(service.search("ван пис", "chat1"))  # a command with a verb fills the local catalogue
    r = await clock.drive(service.command("ван пис", "chat1", "telegram"))
    assert r.handled and r.ok and r.text.startswith("▶️ Ван Пис") and players["dlna"].url
    r = await clock.drive(service.command("какая погода в спальне", "chat1", "telegram"))
    assert not r.handled


async def test_command_voice_sends_lists_to_telegram(clock: FakeClock, service: Service, notifier) -> None:
    r = await clock.drive(service.command("найди ван пис", "chat1", "voice"))
    assert r.text == t("voice.list_sent") and notifier.sent[-1].startswith("Нашёл:")


async def test_a_voice_list_no_channel_took_is_spoken_as_text(
    clock: FakeClock, service: Service, notifier
) -> None:
    notifier.kinds["voice_replies"] = False  # no channel wants the lists: nothing is sent
    r = await clock.drive(service.command("найди ван пис", "chat1", "voice"))
    assert r.text != t("voice.list_sent") and r.text.startswith("Нашёл:")
    assert "sent_to_telegram" not in r.data and notifier.sent == []


async def test_a_voice_list_with_failing_channels_is_spoken_as_text(
    clock: FakeClock, service: Service, notifier
) -> None:
    async def broken(*args, **kwargs):
        raise RuntimeError("every channel failed")

    notifier.send = broken
    r = await clock.drive(service.command("найди ван пис", "chat1", "voice"))
    assert r.text.startswith("Нашёл:") and "sent_to_telegram" not in r.data


async def test_a_chat_id_is_not_written_to_the_log(
    clock: FakeClock, service: Service, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    await clock.drive(service.command("найди ван пис", "-100123456", "telegram"))
    await clock.drive(service.callback("noop", "-100123456"))
    assert "100123456" not in caplog.text and "event=command " in caplog.text


async def test_command_target_words(service: Service, players, clock: FakeClock) -> None:
    r = await clock.drive(service.command("смотри наруто в спальне", "c", "telegram"))
    assert r.ok and players["cast"].url
    await clock.run(40)
    r = await clock.drive(service.command("в гостиной", "c", "telegram"))
    assert r.text.startswith("▶️ Продолжаю в гостиной: Наруто, 1 серия, с 00:4")
    r = await clock.drive(service.command("продолжи в спальне", "c", "telegram"))
    assert r.text.startswith("▶️ Продолжаю в спальне")


async def test_command_parser_crash_is_not_handled(clock: FakeClock, service: Service) -> None:
    def boom(text: str):
        raise RuntimeError("parser bug")

    service.parse = boom
    r = await clock.drive(service.command("x", "c", "telegram"))
    assert not r.handled


async def test_ha_state_payload(service: Service, cfg, clock: FakeClock, notifier) -> None:
    await clock.drive(service.play("onepiece", episode=2))
    await clock.run(10)
    state = await service.ha_state()
    now = state["entities"]["now_playing"]
    assert now["state"] == "playing"
    assert now["attributes"]["slug"] == "onepiece" and now["attributes"]["episode"] == 2
    assert now["attributes"]["poster"] == "http://127.0.0.1:8123/poster/onepiece"
    assert now["attributes"]["banner"] == "http://127.0.0.1:8123/artwork/onepiece?kind=banner"
    assert now["attributes"]["target"] == "living_room" and now["attributes"]["quality"] == 1080
    assert state["entities"]["login"]["state"] == "on"
    assert set(state["entities"]) == {"now_playing", "continue_watching", "new_episodes", "login", "player"}
    assert set(state) == {"entities", "settings", "following"}
    await service.stop()
    state = await service.ha_state()
    assert state["entities"]["now_playing"]["state"] == "idle"
    await clock.drive(service.play("onepiece", episode=2))
    await clock.run(70)
    await service.stop()
    state = await service.ha_state()
    cw = state["entities"]["continue_watching"]
    assert cw["state"] == 1 and cw["attributes"]["items"][0]["slug"] == "onepiece"
    assert cw["attributes"]["items"][0]["banner"].endswith("/artwork/onepiece?kind=banner")
    assert state["entities"]["now_playing"]["attributes"]["slug"] == "onepiece"


class StubArtwork:
    """Stands in for ``ArtworkResolver``: records calls, answers with a fixed cover + banner."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[str] = []
        self.fail = fail
        self.closed = False

    async def resolve(self, anime, *, force: bool = False):
        from custom_components.jutsu_tv.artwork.models import Artwork

        self.calls.append(anime.slug)
        if self.fail:
            raise RuntimeError("anilist down")
        return Artwork(anime.slug, "https://cdn/cover.jpg", "https://cdn/banner.jpg", "anilist")

    async def close(self) -> None:
        self.closed = True


async def test_artwork_is_warmed_in_the_background(service: Service, proxy, clock: FakeClock, notifier):
    stub = StubArtwork()
    service.artwork = stub
    await clock.drive(service.play("onepiece", episode=1))
    for _ in range(10):
        await asyncio.sleep(0)
    assert stub.calls == ["onepiece"]
    assert proxy.image_url("onepiece") == "https://cdn/cover.jpg"
    assert proxy.image_url("onepiece", "banner") == "https://cdn/banner.jpg"
    assert notifier.states[-1]["entities"]["now_playing"]["attributes"]["banner"].endswith(
        "/artwork/onepiece?kind=banner"
    )
    service.artwork = StubArtwork(fail=True)
    await clock.drive(service.play("naruto", episode=1))
    for _ in range(10):
        await asyncio.sleep(0)
    assert proxy.image_url("naruto") == "https://example.invalid/naruto.jpg"  # failure keeps the thumbnail
    await service.shutdown()
    assert service.artwork.closed


async def test_hooks_next_episode(service: Service, site: FakeSite) -> None:
    eps = onepiece(site).episodes()
    assert (await service.next_episode(eps[0])).id == eps[1].id
    assert await service.next_episode(eps[-1]) is None
    assert await service.next_episode(Episode("unknown", 1, "x", id=999)) is None


async def test_site_error_classes_importable() -> None:
    for exc in (LoginExpired, GatedError, SiteError):
        assert issubclass(exc, Exception)


async def test_default_parser_and_matcher_fall_back(cfg, repo, targets, notifier, site, proxy, clock) -> None:
    svc = Service(cfg, repo, None, targets, notifier, site=site, proxy=proxy, clock=clock)
    assert svc.parse("стоп").kind == "stop"
    assert svc.match("ван пис", site.catalogue)[0].anime.slug == "onepiece"


async def test_fake_player_without_seek_starts_from_zero(clock: FakeClock) -> None:
    p = FakePlayer("webos", supports_seek=False, clock=clock)
    await p.open("u", 100)
    assert (await p.position()).position_s == 0
    pr = FakePreparer()
    await pr.prepare()
    assert pr.calls == 1


# --- «Пропускать опенинги / эндинги»: the timecodes reach every episode the tracker plays --------------------------


async def test_skip_timecodes_reach_the_opened_and_the_queued_episode(
    service: Service, players, site: FakeSite, notifier, clock: FakeClock
) -> None:
    """The episode opened directly gets its timecodes from the page ``site.sources`` reads; the queued next one from
    ``next_stream`` (same call) — so the session that rolls to it already knows them."""
    eps = onepiece(site).episodes()
    site.timecodes[eps[0].id] = (0, 30, 80)  # opening 0 … 30 s, ending from 80 s of 100
    site.timecodes[eps[1].id] = (0, 20, 70)
    dlna = players["dlna"]
    dlna.supports_next_uri = True
    dlna.duration_s = 100
    await service.set_settings(skip_opening=True, skip_ending=True)
    await clock.drive(service.play("onepiece"))
    s = service.tracker.session
    assert s is not None and s.episode.id == eps[0].id
    assert (s.episode.intro_start_s, s.episode.intro_end_s, s.episode.outro_start_s) == (0, 30, 80)
    assert dlna.calls[0] == ("open", (s.url, 30)) and s.opening_done  # no visible opening, no extra seek
    await clock.run(10)
    queued = s.next_episode
    assert queued is not None and queued.id == eps[1].id and s.next_url is not None
    assert (queued.intro_start_s, queued.intro_end_s, queued.outro_start_s) == (0, 20, 70)
    sent_before = len(notifier.sent)
    await clock.run(50)  # the ending of the first episode starts at 80 s: the TV is told to switch
    assert ("next", None) in dlna.calls and ("stop", None) not in dlna.calls
    assert s.episode.id == eps[1].id and s.advanced == 1 and s.state is State.PLAYING
    assert eps[0].id in site.watched and site.positions[eps[0].id][0] == 100  # the end mark, full position
    assert not s.ending_done and ("seek", 20) in dlna.calls and s.opening_done  # the next one's own opening
    assert notifier.sent[sent_before:] == []  # no countdown, no «следующая» message
    await clock.run(60)  # and its ending (70 s) switches to the third episode
    assert s.episode.id == eps[2].id and s.advanced == 2 and eps[1].id in site.watched


async def test_skip_is_off_by_default(service: Service, players, site: FakeSite, clock: FakeClock) -> None:
    eps = onepiece(site).episodes()
    site.timecodes[eps[0].id] = (0, 30, 80)
    dlna = players["dlna"]
    dlna.duration_s = 100
    await clock.drive(service.play("onepiece"))
    s = service.tracker.session
    assert s is not None and dlna.calls[0] == ("open", (s.url, 0)) and not s.opening_done
    await clock.run(100)
    assert not [c for c in dlna.calls if c[0] in ("seek", "next")]


# --- playback notifications (off by default, so a channel has to ask for them) ----------------------------------------


async def test_playback_started_and_failed_are_sent_with_their_kinds(
    cfg, repo, targets, site, proxy, clock, wall, players
) -> None:
    from custom_components.jutsu_tv.fakes import FakeNotifier, simple_match
    from tests.unit.conftest import legacy_parse

    notifier = FakeNotifier({"playback_started": True, "playback_failed": True})
    svc = Service(
        cfg, repo, None, targets, notifier, site=site, proxy=proxy, parser=legacy_parse, matcher=simple_match,
        clock=clock, wall_clock=wall,
    )  # fmt: skip
    svc.tracker = Tracker(svc.rules, svc, clock=clock, sleep=clock.sleep)
    await svc.start()
    try:
        await clock.drive(svc.play("onepiece"))
        assert notifier.sent == [
            t("notify.playback_started", title="Ван Пис", episode="1 серия", target="в гостиной")
        ]
        assert notifier.sent_kinds == ["playback_started"] and svc.tracker.state is State.PLAYING
        await svc.stop()
        players["dlna"].fail_open = players["webos"].fail_open = True
        r = await clock.drive(svc.play("onepiece", target="living_room"))
        assert not r.ok
        assert notifier.sent_kinds == ["playback_started", "playback_failed"]
        assert notifier.sent[-1] == t("notify.playback_failed", text=r.text)
        refused = await clock.drive(svc.start_request(svc.play("zzzz")))  # the site knows nothing of it
        assert not refused.ok and notifier.sent_kinds[-1] == "playback_failed"
        assert notifier.sent[-1] == t("notify.playback_failed", text=refused.text)
    finally:
        await svc.shutdown()


async def test_the_playback_kinds_are_dropped_while_off(service: Service, notifier, clock: FakeClock) -> None:
    await clock.drive(service.play("onepiece"))
    assert notifier.sent == [] and [k for k, _ in notifier.dropped] == ["playback_started"]
