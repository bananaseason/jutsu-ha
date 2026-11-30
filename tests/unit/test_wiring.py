"""The site adapter delegates to the ``jutsu`` package; the runtime's loops and its service hook."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.jutsu_tv import runtime as runtime_mod
from custom_components.jutsu_tv.config import Config
from custom_components.jutsu_tv.core import site as site_mod
from custom_components.jutsu_tv.core.credentials import Credentials, MemoryCredentialStore
from custom_components.jutsu_tv.core.models import Anime, Episode, Home, QueueItem, Reply, Season, Source
from custom_components.jutsu_tv.core.site import JutsuSite, jutsu_available
from custom_components.jutsu_tv.db.repo import Repo
from custom_components.jutsu_tv.fakes import FakeNotifier, FakeSite, simple_match
from custom_components.jutsu_tv.jutsu import catalog, client, episode, progress
from custom_components.jutsu_tv.jutsu import site as jutsu_site
from custom_components.jutsu_tv.playback.base import Target
from custom_components.jutsu_tv.playback.proxy import StreamProxy
from custom_components.jutsu_tv.runtime import HassService, Loops
from custom_components.jutsu_tv.tracker.loop import Tracker
from custom_components.jutsu_tv.tracker.session import Session, State
from tests.unit.conftest import legacy_parse


class StubClient:
    def __init__(self, profile_dir: Path, *, user_agent: str, min_interval_s: float = 1.0) -> None:
        self.profile_dir, self.user_agent, self.min_interval_s = profile_dir, user_agent, min_interval_s
        self.login_hash: str | None = "abc"
        self.gets: list[str] = []

    async def get(self, path: str) -> str:
        self.gets.append(path)
        if self.login_hash == "":
            raise site_mod.LoginExpired("anonymous")
        return "<html>"

    def cookies(self) -> dict[str, str]:
        return {"PHPSESSID": "x", "dle_user_id": "u1"}


EP = Episode("onepiece", 1, "onepiece/episode-1.html", id=1)
ANIME = Anime("onepiece", "Ван Пис", seasons=[Season(number=None, kind="arc", episodes=[EP])])


@pytest.fixture
def site_calls(monkeypatch):
    calls: list = []

    async def search(c, q, *, limit=10):
        calls.append(("search", q, limit))
        return [ANIME]

    async def anime(c, slug):
        calls.append(("anime", slug))
        return ANIME

    async def sources(c, ep):
        calls.append(("sources", ep.id))
        return [Source(720, "http://cdn/x.mp4", episode_id=ep.id)]

    async def resume_point(c, a):
        calls.append(("resume_point", a.slug))
        return EP, 42

    async def save_position(c, ep, pos, dur):
        calls.append(("save_position", ep.id, pos, dur))

    async def mark_watched(c, ep):
        calls.append(("mark_watched", ep.id))

    monkeypatch.setattr(client, "JutsuClient", StubClient, raising=False)
    monkeypatch.setattr(catalog, "search", search, raising=False)
    monkeypatch.setattr(catalog, "anime", anime, raising=False)
    monkeypatch.setattr(episode, "sources", sources, raising=False)
    monkeypatch.setattr(progress, "resume_point", resume_point, raising=False)
    monkeypatch.setattr(progress, "save_position", save_position, raising=False)
    monkeypatch.setattr(progress, "mark_watched", mark_watched, raising=False)
    monkeypatch.setattr(jutsu_site, "BASE_URL", "https://site.invalid/", raising=False)
    return calls


async def test_jutsu_site_adapter_delegates(site_calls, tmp_path: Path) -> None:
    assert jutsu_available()
    c = StubClient(tmp_path, user_agent="UA")
    site = JutsuSite(c, referer="https://site.invalid/", user_agent="UA")
    assert await site.search("ван", limit=3) == [ANIME]
    assert (await site.anime("onepiece")).slug == "onepiece"
    assert (await site.sources(EP))[0].quality == 720
    assert await site.resume_point(ANIME) == (EP, 42)
    await site.save_position(EP, 10, 600)
    await site.mark_watched(EP)
    assert await site.check_login() and c.gets == ["/"]
    c.login_hash = ""
    assert not await site.check_login()
    c.login_hash = None
    assert not await site.check_login()
    assert site.stream_headers() == {
        "Referer": "https://site.invalid/",
        "User-Agent": "UA",
        "Cookie": "PHPSESSID=x; dle_user_id=u1",
    }
    assert [x[0] for x in site_calls] == [
        "search", "anime", "sources", "resume_point", "save_position", "mark_watched",
    ]  # fmt: skip


def test_jutsu_site_without_cookies(tmp_path: Path) -> None:
    class NoCookies(StubClient):
        def cookies(self):
            return {}

    site = JutsuSite(NoCookies(tmp_path, user_agent="UA"), referer="r", user_agent="UA")
    assert "Cookie" not in site.stream_headers()


def test_jutsu_adapter_is_wired() -> None:
    assert jutsu_available()


@pytest.fixture
def fast_loops(monkeypatch: pytest.MonkeyPatch, cfg: Config) -> Config:
    """Loops that pass every millisecond."""
    monkeypatch.setattr(runtime_mod, "LOGIN_POLL_S", 0.001)
    monkeypatch.setattr(runtime_mod, "HEARTBEAT_S", 0.001)
    cfg.notify.check_interval_min = 0.00002  # type: ignore[assignment] - about 1 ms between passes
    return cfg


async def run_for(seconds: float, *loops: object) -> None:
    tasks = [asyncio.create_task(loop) for loop in loops]  # type: ignore[arg-type]
    try:
        await asyncio.sleep(seconds)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_the_loops_call_the_service_and_survive_errors(
    fast_loops: Config, service, site: FakeSite, notifier: FakeNotifier
) -> None:
    calls = {"watch": 0}

    async def watcher() -> None:
        calls["watch"] += 1
        if calls["watch"] == 1:
            raise RuntimeError("boom")

    loops = Loops(fast_loops, service, watcher)
    site.logged_in = False
    service.login_required = True
    await run_for(0.05, loops.heartbeat(), loops.watch())
    assert calls["watch"] >= 2  # the failed pass did not stop the loop
    assert notifier.states  # the state was pushed
    assert ("check_login", None) in site.calls


async def test_the_watcher_loop_runs_the_daily_library_sync(
    fast_loops: Config, service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once a day from the library sync time; a failing run does not stop the loop."""
    fast_loops.library.sync_time = "00:00"
    calls = {"n": 0}

    async def fake_sync(**_kw: object) -> Reply:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        await service.repo.set_setting("library.last_sync", "2099-01-01")  # done today: not due again
        return Reply(True, "ok")

    monkeypatch.setattr(service, "sync_library", fake_sync)
    await run_for(0.1, Loops(fast_loops, service).watch())
    assert calls["n"] >= 2


async def test_the_sync_can_be_switched_off(
    fast_loops: Config, service, monkeypatch: pytest.MonkeyPatch
) -> None:
    fast_loops.library.sync_time = "00:00"

    async def never(**_kw: object) -> Reply:
        raise AssertionError("not asked")

    monkeypatch.setattr(service, "sync_library", never)
    await run_for(0.05, Loops(fast_loops, service, library_sync=False).watch())


async def test_the_front_page_is_read_at_start_and_every_30_minutes(
    fast_loops: Config, service, site: FakeSite
) -> None:
    site.home_page = Home(queue=[QueueItem("naruto", "naruto/episode-2.html", "Наруто", "2 серия", None, 2)])
    loops = Loops(fast_loops, service)
    await run_for(0.05, loops.watch())
    assert [q.slug for q in service.home.queue] == ["naruto"]
    assert sum(1 for c in site.calls if c[0] == "home") == 1  # many passes ran, the copy was fresh
    service._home_at -= 2000  # type: ignore[operator] - older than 30 minutes
    await run_for(0.05, loops.watch())
    assert sum(1 for c in site.calls if c[0] == "home") == 2


async def test_the_heartbeat_renews_the_session_before_a_command_fails(
    fast_loops: Config, service, site: FakeSite, notifier: FakeNotifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last fetch was anonymous and credentials exist: a silent sign-in."""
    monkeypatch.setattr(runtime_mod, "HEARTBEAT_S", 1000)
    service.credentials = MemoryCredentialStore(Credentials("user", "pw"))
    await service._refresh_credentials()
    site.accepts = ("user", "pw")
    site.logged_in = False
    assert service.credentials_stored() and not service.login_required
    await run_for(0.05, Loops(fast_loops, service).heartbeat())
    assert site.logins == ["user"] and site.logged_in and not service.login_required
    assert notifier.sent == []


async def test_the_watcher_loop_backfills_titles_on_every_pass_and_survives_errors(
    fast_loops: Config, service, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"n": 0}

    class Art:
        order = ("anilist", "jutsu")

        async def backfill_titles(self) -> int:
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("boom")  # a failing pass must not stop the loop
            return 0

        async def close(self) -> None:
            return None

    async def never() -> bool:
        return False

    service.artwork = Art()  # type: ignore[assignment]
    monkeypatch.setattr(service, "ratings_due", never)
    loops = Loops(fast_loops, service)
    task = asyncio.create_task(loops.watch())
    await asyncio.sleep(0.1)
    assert not task.done() and calls["n"] >= 3  # at start and on every pass
    service.artwork = SimpleNamespace(
        order=("jutsu",), backfill_titles=Art().backfill_titles, close=Art().close
    )  # type: ignore[assignment]
    seen = calls["n"]
    await asyncio.sleep(0.05)
    assert calls["n"] == seen  # no AniList in the provider order: never asked
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


# --- the service hook that lets a deferred reload run ----------------------------------------------------------------


@pytest.fixture
async def hass_service(
    cfg, repo: Repo, targets: dict[str, Target], notifier, site, proxy: StreamProxy, clock, wall
) -> AsyncIterator[HassService]:
    svc = HassService(
        cfg, repo, None, targets, notifier, site=site, proxy=proxy,
        parser=legacy_parse, matcher=simple_match, clock=clock, wall_clock=wall,
    )  # fmt: skip
    svc.tracker = Tracker(svc.rules, svc, clock=clock, sleep=clock.sleep)
    await svc.start()
    yield svc
    await svc.shutdown()


async def test_a_transition_that_leaves_nothing_playing_calls_the_idle_hook(
    hass_service: HassService,
) -> None:
    calls: list[str] = []
    hass_service.on_idle = lambda: calls.append("idle")
    session = Session(episode=EP, target="living_room", url="http://x", state=State.IDLE)
    await hass_service.on_transition(session, "stopped")
    assert calls == ["idle"]


async def test_a_transition_during_playback_does_not(
    hass_service: HassService, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    hass_service.on_idle = lambda: calls.append("idle")
    monkeypatch.setattr(Tracker, "is_active", lambda self: True)
    session = Session(episode=EP, target="living_room", url="http://x", state=State.PLAYING)
    await hass_service.on_transition(session, "started")
    assert calls == []


async def test_without_a_hook_a_transition_is_fine(hass_service: HassService) -> None:
    session = Session(episode=EP, target="living_room", url="http://x", state=State.IDLE)
    await hass_service.on_transition(session, "stopped")


async def test_the_public_poster_fallback_answers_from_the_database_only(tmp_path: Path) -> None:
    repo = await Repo.open(tmp_path / "state.db")
    try:
        await repo.upsert_anime(Anime(slug="stored-one", title_ru="Stored One"))
        resolve = runtime_mod._poster_resolver(repo)
        assert await resolve("stored-one") == jutsu_site.poster_url("stored-one")
        assert (
            await resolve("never-seen") is None
        )  # no request to the site for a slug the account never stored
    finally:
        await repo.close()
