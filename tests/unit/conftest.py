"""Shared fixtures for the unit tests.

Fixture-file loaders, ``FakeTransport`` (httpx mock for the jut.su client), ``StepClock`` / ``make_client``, the
configuration built with two neutral TVs, in-memory repo, fake site / players / notifier, virtual ``FakeClock``,
``FakeHa`` (in-memory Home Assistant) and ``FakeSleep``.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest

from custom_components.jutsu_tv import config as config_mod
from custom_components.jutsu_tv.config import Config
from custom_components.jutsu_tv.core.commands import Rooms
from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.db.repo import Repo
from custom_components.jutsu_tv.fakes import (
    FakeClock,
    FakeNotifier,
    FakePlayer,
    FakePreparer,
    FakeSite,
    simple_match,
    simple_parse,
)
from custom_components.jutsu_tv.i18n import set_locale
from custom_components.jutsu_tv.jutsu import site as jutsu_site
from custom_components.jutsu_tv.jutsu.client import JutsuClient
from custom_components.jutsu_tv.playback.base import Target
from custom_components.jutsu_tv.playback.proxy import StreamProxy, StreamRegistry
from custom_components.jutsu_tv.tracker.loop import Tracker
from custom_components.jutsu_tv.tracker.session import Rules

REPO_ROOT = Path(__file__).resolve().parents[2]
REPO = REPO_ROOT
FIXTURES = Path(__file__).parent / "fixtures" / "jutsu"
USER_AGENT = "Mozilla/5.0 (test) jutsu-tv"
LOGIN_HASH = "0123456789ab"  # placeholder hash for logged-in pages
REAL_MP4 = "https://example.invalid/v/{q}.mp4"

# Two neutral TVs the parser and service tests keep their meaning with: a DLNA renderer (webOS, browser fallback) and
# a cast device whose power comes from a remote entity.
LEGACY_TARGETS: list[dict[str, Any]] = [
    {
        "key": "living_room",
        "name": "Living room TV",
        "in_phrase": "в гостиной",
        "words": ["гостиной", "зал", "living room"],
        "media_player": "media_player.tv_one",
        "platform": "webostv",
        "dlna_udn": "uuid:living-room",
        "default": True,
    },
    {
        "key": "bedroom",
        "name": "Bedroom TV",
        "in_phrase": "в спальне",
        "words": ["спальне", "bedroom"],
        "media_player": "media_player.tv_two",
        "platform": "cast",
        "power_entity": "remote.tv_two",
    },
]
LEGACY_ROOMS = Rooms((t["key"], t["words"]) for t in LEGACY_TARGETS)
legacy_parse = partial(simple_parse, rooms=LEGACY_ROOMS)


@pytest.fixture(autouse=True)
def _locale_ru() -> None:
    set_locale("ru")


# ----------------------------------------------------------------------------- jut.su fixtures
def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fixture_text(name: str) -> str:
    return fixture_bytes(name).decode(jutsu_site.ENCODING)


def logged_in_page(html: str, *, resume_s: int | None = None, real_sources: bool = True) -> str:
    """Turn an anonymous fixture into what a logged-in Jutsu+ page is expected to look like."""
    html = html.replace("var dle_login_hash = '';", f"var dle_login_hash = '{LOGIN_HASH}';")
    html = html.replace("var the_login_hash = '';", f"var the_login_hash = '{LOGIN_HASH}';")
    if real_sources:
        for q in jutsu_site.QUALITIES:
            html = html.replace(
                f"https://gen.jut.su{jutsu_site.PLACEHOLDER_SOURCE_MARK}?{q}", REAL_MP4.format(q=q)
            )
        html = html.replace(jutsu_site.GATED_MARK, 'class="tab_need_plus_gone"')
    if resume_s is not None:
        html = html.replace('pview_id = "685";', f'pview_id = "685"; episode_logged_start = {resume_s};')
    return html


def logged_in_anime_page(html: str, watched: Callable[[str], bool] | set[int] | None = None) -> str:
    """Flag episode buttons of an anonymous anime page as the logged-in site does (``site.WATCHED_BUTTON_MARK``).

    ``watched`` is a set of episode numbers (any season) or a predicate over the episode path.
    """
    if watched is None:
        return html
    pred = watched if callable(watched) else (lambda path: _path_number(path) in watched)

    def mark(m: re.Match[str]) -> str:
        path = m.group(1)
        if "film-" in path or not pred(path):
            return m.group(0)
        return m.group(0).replace(m.group(2), m.group(2) + " " + jutsu_site.WATCHED_BUTTON_MARK, 1)

    return re.sub(r'<a href="/([^"]+\.html)" class="(short-btn [^"]*video[^"]*)">', mark, html)


def _path_number(path: str) -> int:
    m = re.search(r"episode-(\d+)\.html$", path)
    return int(m.group(1)) if m else -1


def logged_in_catalog(html: str, slugs: set[str]) -> str:
    """Flag catalogue items as "in my anime" like the logged-in catalogue does (``site.CATALOG_VIEWED_CLASS``)."""
    for slug in slugs:
        html = re.sub(
            rf'<div class="(all_anime_global[^"]*)" (id="anime_fs_\d+"><a href="/{re.escape(slug)}/">)',
            rf'<div class="\1 {jutsu_site.CATALOG_VIEWED_CLASS}" \2',
            html,
        )
    return html


Responder = Callable[[httpx.Request], httpx.Response] | tuple[int, str | bytes] | str | bytes


class FakeTransport:
    """``httpx.MockTransport`` backed by a path → response table; records every request."""

    def __init__(self, routes: dict[str, Responder] | None = None) -> None:
        self.routes: dict[str, Responder] = dict(routes or {})
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        responder = self.routes.get(request.url.path)
        if responder is None:
            return httpx.Response(404, content=b"not found")
        if callable(responder):
            return responder(request)
        status, body = responder if isinstance(responder, tuple) else (200, responder)
        content = body.encode(jutsu_site.ENCODING) if isinstance(body, str) else body
        return httpx.Response(
            status, content=content, headers={"content-type": f"text/html; charset={jutsu_site.ENCODING}"}
        )

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


class StepClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def write_cookies(profile_dir: Path, cookies: list[dict[str, Any]]) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    (profile_dir / "cookies.json").write_text(json.dumps(cookies), "utf-8")


LOGIN_COOKIES = [
    {"name": jutsu_site.COOKIE_USER_ID, "value": "u42", "domain": ".jut.su", "path": "/"},
    {"name": jutsu_site.COOKIE_PASSWORD, "value": "hash", "domain": ".jut.su", "path": "/"},
]


@pytest.fixture
def fake_site() -> FakeTransport:
    return FakeTransport()


@pytest.fixture
def step_clock() -> StepClock:
    return StepClock()


@pytest.fixture
def make_client(tmp_path: Path, fake_site: FakeTransport, step_clock: StepClock):
    """Factory: ``make_client(cookies=[...], **client_kwargs)`` → JutsuClient wired to ``fake_site``."""

    def factory(cookies: list[dict[str, Any]] | None = None, **kwargs: Any) -> JutsuClient:
        profile = tmp_path / "profile"
        if cookies is not None:
            write_cookies(profile, cookies)
        kwargs.setdefault("min_interval_s", 1.0)
        kwargs.setdefault("backoff_s", 0.5)
        return JutsuClient(
            profile,
            user_agent=USER_AGENT,
            transport=fake_site.transport(),
            sleep=step_clock.sleep,
            clock=step_clock,
            **kwargs,
        )

    return factory


# ----------------------------------------------------------------------------- service fixtures


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def wall(clock: FakeClock):
    """Wall clock derived from the fake monotonic clock (UTC)."""
    base = datetime(2026, 10, 24, 12, 0, tzinfo=UTC)

    def now() -> datetime:
        return base + timedelta(seconds=clock.now - 1000.0)

    return now


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    data: dict[str, Any] = {
        "service": {"db_file": str(tmp_path / "state.db"), "public_url": "http://127.0.0.1:8123"},
        "jutsu": {"profile_dir": str(tmp_path / "profile")},
        "tracker": {"poll_interval_s": 5, "save_interval_s": 60},
        "targets": copy.deepcopy(LEGACY_TARGETS),
    }
    return config_mod.from_dict(data)


@pytest.fixture
def rules(cfg: Config) -> Rules:
    return Rules.from_config(
        cfg.tracker,
        open_timeout_s=cfg.playback.open_timeout_s,
        prepare_timeout_s=cfg.playback.prepare_timeout_s,
    )


@pytest.fixture
async def repo(wall) -> AsyncIterator[Repo]:
    r = await Repo.open(":memory:", clock=wall)
    yield r
    await r.close()


@pytest.fixture
def site() -> FakeSite:
    return FakeSite()


@pytest.fixture
def notifier() -> FakeNotifier:
    return FakeNotifier()


@pytest.fixture
def players(clock: FakeClock) -> dict[str, FakePlayer]:
    return {
        "dlna": FakePlayer("dlna", supports_seek=True, clock=clock),
        "webos": FakePlayer("webos", supports_seek=False, clock=clock),
        "cast": FakePlayer("cast", supports_seek=True, clock=clock),
    }


@pytest.fixture
def preparers() -> dict[str, FakePreparer]:
    return {"living_room": FakePreparer(), "bedroom": FakePreparer()}


@pytest.fixture
def targets(players: dict[str, FakePlayer], preparers: dict[str, FakePreparer]) -> dict[str, Target]:
    return {
        "living_room": Target("living_room", [players["dlna"], players["webos"]], preparers["living_room"]),
        "bedroom": Target("bedroom", [players["cast"]], preparers["bedroom"]),
    }


@pytest.fixture
def proxy() -> StreamProxy:
    return StreamProxy(StreamRegistry())


@pytest.fixture
async def service(cfg, repo, targets, notifier, site, proxy, clock, wall) -> AsyncIterator[Service]:
    svc = Service(
        cfg,
        repo,
        None,
        targets,
        notifier,
        site=site,
        proxy=proxy,
        parser=legacy_parse,
        matcher=simple_match,
        clock=clock,
        wall_clock=wall,
    )
    svc.tracker = Tracker(svc.rules, svc, clock=clock, sleep=clock.sleep)
    await svc.start()
    yield svc
    await svc.shutdown()


# ----------------------------------------------------------------------------- fake HA
class FakeHa:
    """In-memory Home Assistant with the bridge's interface (``ha.bridge.HassBridge``).

    ``states`` = {entity_id: {"state", "attributes"}}, ``calls`` = [(domain, service, data)]; ``service_hook`` may
    answer or raise for a call (``callable(domain, service, data) -> response | None``).
    """

    def __init__(self, states: dict[str, dict[str, Any]] | None = None) -> None:
        self.states: dict[str, dict[str, Any]] = {}
        for entity_id, st in (states or {}).items():
            self.set(entity_id, st.get("state", "unknown"), st.get("attributes"))
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.service_hook = None

    def set(self, entity_id: str, state: str, attributes: dict[str, Any] | None = None) -> None:
        self.states[entity_id] = {"entity_id": entity_id, "state": state, "attributes": attributes or {}}

    def service_calls(self, domain: str, service: str | None = None) -> list[dict[str, Any]]:
        return [d for dom, svc, d in self.calls if dom == domain and (service is None or svc == service)]

    async def get_state(self, entity_id: str) -> dict[str, Any] | None:
        st = self.states.get(entity_id)
        return None if st is None else copy.deepcopy(st)

    async def get_states(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(st) for st in self.states.values()]

    async def state_of(self, entity_id: str) -> str:
        st = self.states.get(entity_id)
        return "unknown" if st is None else str(st.get("state", "unknown"))

    async def call_service(
        self,
        domain: str,
        service: str,
        data: dict[str, Any] | None = None,
        *,
        return_response: bool = False,
    ) -> Any:
        self.calls.append((domain, service, copy.deepcopy(data or {})))
        if self.service_hook is not None:
            hook = self.service_hook(domain, service, data or {})
            if hook is not None:
                return hook
        return None

    async def wait_for_state(
        self,
        entity_id: str,
        predicate: Callable[[dict[str, Any] | None], bool],
        *,
        timeout_s: float,
        poll_s: float = 1.0,
        sleep: Callable[[float], Any] = asyncio.sleep,
        clock: Callable[[], float] | None = None,
    ) -> dict[str, Any] | None:
        clock = clock or asyncio.get_event_loop().time
        deadline = clock() + timeout_s
        while True:
            st = await self.get_state(entity_id)
            if predicate(st):
                return st
            if clock() >= deadline:
                return None
            await sleep(poll_s)


@pytest.fixture
def fake_ha() -> FakeHa:
    return FakeHa()


class FakeSleep:
    """Collects sleep calls instead of sleeping; optional callback runs after each call (to advance fakes)."""

    def __init__(self, on_sleep=None) -> None:
        self.total = 0.0
        self.calls: list[float] = []
        self.on_sleep = on_sleep

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        self.total += seconds
        if self.on_sleep is not None:
            self.on_sleep()


@pytest.fixture
def fake_sleep() -> FakeSleep:
    return FakeSleep()


# ----------------------------------------------------------------------------- HA test harness, unit tier
# The unit tests drive the runtime (site client, tracker, players, proxy) without a ``hass``. pytest-homeassistant's
# autouse fixtures are tuned for HA tests: they turn on event-loop debug (slow thread hand-offs break the virtual
# clock), fail on background tasks a fake clock leaves parked, and block every socket. Here: no loop debug, parked
# tasks are cancelled instead of failing the test, and sockets may open but only reach 127.0.0.1 (the aiohttp test
# servers of the proxy tests). ``tests/ha`` keeps the strict defaults.
@pytest.fixture(autouse=True)
def enable_event_loop_debug() -> None:
    """Override: keep the loop out of debug mode."""


@pytest.fixture
def expected_lingering_tasks() -> bool:
    return True


@pytest.fixture
def expected_lingering_timers() -> bool:
    return True


@pytest.fixture(autouse=True)
def _loopback_sockets(socket_enabled: None) -> None:
    """Allow sockets for the loopback test servers, IPv4 and IPv6 ("localhost" may resolve to either)."""
    import pytest_socket

    pytest_socket.socket_allow_hosts(["127.0.0.1", "::1"])


@pytest.fixture(autouse=True)
def verify_cleanup() -> Iterator[None]:
    """Override: the unit tier has its own fakes and threads (aiosqlite); see the harness note above."""
    yield


@pytest.fixture(autouse=True)
def _sqlite_in_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run aiosqlite's queries inline in the unit tier.

    aiosqlite answers from a worker thread. The virtual clock (``FakeClock``) cannot see that work, so on a slow
    machine it moved time on while a query was still in flight (a quality switch restarted 6 s later than played).
    Inline queries make every await the clock waits for visible to it; the HA tier keeps the real threading.
    """
    import aiosqlite
    from aiosqlite import core

    real_connect = core.connect

    def connect(database: Any, **kwargs: Any) -> Any:
        kwargs.setdefault("check_same_thread", False)
        return real_connect(database, **kwargs)

    async def _execute(self: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
        if not self._running or not self._connection:
            raise ValueError("Connection closed")
        return fn(*args, **kwargs)

    monkeypatch.setattr(core, "connect", connect)
    monkeypatch.setattr(aiosqlite, "connect", connect)
    monkeypatch.setattr(core.Connection, "_execute", _execute)
