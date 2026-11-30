"""Use cases: play/continue/next/prev/stop/pause/resume/follow/unfollow/lists/settings/switch-target/command.

Owns the pending numbered lists (10-minute TTL), the login-required mode, the settings (autoplay, quality per
anime, last target/anime) and implements :class:`tracker.loop.TrackerHooks` so the tracker can ask for the next
episode, save progress and let the service send messages / push the entity state on every transition. The state is
pushed by logical key (``now_playing``, ``library``, ``search_results`` …); the last search / catalogue texts are kept
in the settings and re-run by :meth:`Service.restore_ui_state` after a start. All user-facing text goes through
:func:`i18n.t`.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import hashlib
import inspect
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from ..artwork import ArtworkResolver
from ..artwork.models import Artwork
from ..config import QUALITIES, Config, TargetConfig
from ..const import VERSION as __version__
from ..core import commands, lists
from ..core.catalog_service import SETTING_UI_CATALOG, CatalogueMixin
from ..core.commands import Command, Rooms, lone_play
from ..core.credentials import Credentials, CredentialStore, ReloginState
from ..core.details import details_stale, details_text
from ..core.library import Library, SyncResult, analyse, meta_fields
from ..core.library import ep_label as library_ep_label
from ..core.matching import names_only
from ..core.matching import normalize as normalize_title
from ..core.models import Anime, Episode, Home, PlaybackSession, QueueItem, Reply, Source
from ..core.recommend import Recommender
from ..core.recommend_flow import RecommendFlow
from ..core.resolve import LlmFn, SearchFn, TitleResolver
from ..core.site import AuthFailed, GatedError, LoginExpired, Site, SiteError
from ..db.repo import Repo
from ..i18n import human_duration, t
from ..jutsu.client import ParseError
from ..jutsu.site import RE_EPISODE_PATH
from ..log import event, get_logger
from ..playback.base import AppLauncher, AppStatus, PlayerError, Target, TargetError
from ..playback.proxy import StreamProxy, artwork_url, poster_url, stream_url
from ..tracker.loop import NextStream, SeekUnsupported, Tracker
from ..tracker.session import Rules, Session, State, resume_start

PENDING_TTL_S = 600
# a bare text left to the AI assistant is what a lone «в очередь» in the next message means, this long
BARE_TEXT_TTL_S = 300
CATALOG_TTL_S = 3600
PREPARE_MARGIN_S = 15
PUSH_STATE_TIMEOUT_S = 15
STRONG_SCORE = 0.85
STRONG_GAP = 0.15
LIST_SOURCES_VOICE = "voice"
WATCHING_LIMIT = 8
LIBRARY_PUSH_DELAY_S = 1.0  # debounce of the background library sensor push
RECENT_LIMIT = 8
HOME_REFRESH_S = 1800  # the account's jut.su front page is re-read every 30 minutes (watcher loop)
HOME_REFRESH_SLACK_S = 60  # a watcher pass that comes a minute early still refreshes
HOME_FRESH_S = 60  # a list command re-reads the page when the copy is older than this
HOME_AFTER_PLAY_DELAY_S = 2.0  # playback stopped/advanced: the site needs a moment to move the queue
APP_POLL_S = 10.0  # how often the TV is asked whether its Jutsu app is still in front, and what it plays
APP_STATUS_DRIFT_S = 5.0  # a position this far from the one the last report runs to is a jump: shown at once
APP_FRONT_WAIT_S = 90.0  # a launched app that never reached the front is given up after this
APP_WATCH_MAX_S = 6 * 3600.0  # an app left open all night: re-read the site anyway
HOME_REFRESH_TRANSITIONS = frozenset({"advanced", "idle", "cancelled", "no_next", "ended_ask", "countdown"})
NEW_EPISODES_LIMIT = 10
RATINGS_WARM_MAX = (
    60  # unrated titles a backfill run looks at (AniList itself is limited to 30 requests / minute)
)
SETTING_LAST_RATINGS = "artwork.last_backfill"  # local date (YYYY-MM-DD) of the last nightly ratings backfill
LAZY_CONCURRENCY = 2  # catalogue / search cards resolved at the same time
LAZY_WAIT_S = (
    3.0  # a catalogue / search answer waits this long for the ratings it asked for, then goes without
)
LAZY_REPUSH_S = 90.0  # ... and the search state is pushed again once they arrive (at most this long after)
SEARCH_MIN_CHARS = 2  # the library search field: shorter text clears the results
SEARCH_LOCAL_MAX = 12
SEARCH_ALIAS_MIN_CHARS = 4  # the alternative titles (AniList's names) are searched from this many characters
SEARCH_SITE_MAX = 12

SETTING_AUTOPLAY = "autoplay"
SETTING_SKIP_OPENING = "skip_opening"  # «Пропускать опенинги»: jut.su's timecodes, off by default
SETTING_SKIP_ENDING = "skip_ending"  # «Пропускать эндинги»
SETTING_LAST_TARGET = "last_target"
SETTING_LAST_ANIME = "last_anime"
SETTING_UI_SEARCH = "ui.search_query"  # the last text of the panel's search field, run again after a start
SETTING_UI_RECOMMEND = "ui.recommend_query"  # the last typed recommendation request
SETTING_QUALITY = "quality:"  # + slug
SETTING_LAST_SYNC = "library.last_sync"  # local date (YYYY-MM-DD) of the last full library sync
SETTING_SELECTED = "library.selected"  # slug open in the panel's details card
SETTING_SELECTED_PATH = (
    "library.selected_path"  # the queue / new-episode tile's episode the card's ▶ continues
)
FEATURE_SEEK = 2  # MediaPlayerEntityFeature.SEEK
DETAILS_JUST_READ_S = (
    300  # an anime page read this recently already brought the watched marks (no second read)
)
# the lists of anime inside pushed attributes (``with_https_images``)
HTTPS_IMAGE_LISTS = ("items", "queue", "recommendations", "new_episodes")
HTTPS_REFRESH_S = 600  # the remembered upstream artwork URLs are looked up again after this
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")
TOAST_MAX = 190  # a button toast is limited to 200 characters


def _chat_tag(chat_id: str) -> str:
    """A short stable tag of a chat id for the log (the id itself stays out of it)."""
    return hashlib.sha1(str(chat_id).encode(), usedforsecurity=False).hexdigest()[:8] if chat_id else ""


Parser = Callable[[str], Command]
Matcher = Callable[[str, list[Anime]], list[Any]]  # items have .anime and .score


class Notifier(Protocol):
    """Where messages and state go. Every message carries a notification ``kind`` (``const.KINDS``) or ``"reply"`` for
    a direct answer to a chat message; ``chat_id`` addresses that chat."""

    async def send(
        self,
        text: str,
        *,
        keyboard: lists.Keyboard | None = None,
        kind: str = "reply",
        chat_id: str | None = None,
    ) -> int:
        """Returns how many channels took the message (``0``: none wanted it); raises when every wanting channel
        failed."""
        ...

    async def push_state(self, state: dict) -> set[str] | None:
        """Hand the state payload (``{"entities": {key: {...}}, "settings": ..., "following": ...}``) to the entities."""
        ...


def default_parser(rooms: Rooms | None = None) -> Parser:
    return functools.partial(commands.parse, rooms=rooms)


def default_matcher() -> Matcher:
    from ..core import matching

    return matching.match


def _tried_since(match: Any, cutoff: datetime) -> bool:
    """True when a search for the title came up empty after ``cutoff`` (a stored decision is never 'tried')."""
    if match is None or match.anilist_id:
        return False
    try:
        at = datetime.fromisoformat(match.tried_at)
    except ValueError:
        return False
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return at >= cutoff


class Service(CatalogueMixin):
    def __init__(
        self,
        cfg: Config,
        repo: Repo,
        client: Any,
        targets: dict[str, Target],
        notifier: Notifier,
        *,
        site: Site,
        proxy: StreamProxy | None = None,
        artwork: ArtworkResolver | None = None,
        parser: Parser | None = None,
        matcher: Matcher | None = None,
        llm: LlmFn | None = None,
        resolver: TitleResolver | None = None,
        tracker: Tracker | None = None,
        credentials: CredentialStore | None = None,
        target_specs: Sequence[TargetConfig] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        log: logging.Logger | None = None,
    ) -> None:
        self.cfg = cfg
        self.repo = repo
        self.client = client
        self.targets = targets
        self.notifier = notifier
        self.site = site
        self.proxy = proxy or StreamProxy()
        self.credentials = credentials
        # the configured TVs (names, phrases, command words); ``targets`` holds their players
        self.target_specs: list[TargetConfig] = list(cfg.targets if target_specs is None else target_specs)
        self.rooms = Rooms.from_targets(self.target_specs)
        self.artwork = artwork  # None = jut.su thumbnails only (tests)
        self._background: set[asyncio.Task] = set()
        self._bare_text: dict[str, tuple[str, float]] = {}  # chat → (bare text the AI assistant got, when)
        self.parse = parser or default_parser(self.rooms)
        self.match = matcher or default_matcher()
        self.resolver = resolver or TitleResolver(repo, self.match, cfg.resolver, llm=llm)
        # AniList as the translator for the site's search, set by the wiring (core/alt_search.py)
        self.alt_search: SearchFn | None = None
        self.log = log or get_logger("service")
        self._clock = clock
        self._wall = wall_clock
        rules = Rules.from_config(
            cfg.tracker,
            open_timeout_s=cfg.playback.open_timeout_s,
            # the target preparer itself waits up to prepare_timeout_s for the TV (after its before-start script);
            # give the whole PREPARING step that long plus a margin before declaring the TV dead
            prepare_timeout_s=cfg.playback.prepare_timeout_s + PREPARE_MARGIN_S,
        )
        self.tracker = tracker or Tracker(rules, self, clock=clock)
        self._home = Home()  # the account's jut.su front page (queue / recommendations / new episodes)
        self._home_at: float | None = None
        self._home_reads = 0  # successful front-page reads: «re-read» vs «kept the old copy»
        self._home_lock = asyncio.Lock()
        self._home_task: asyncio.Task | None = None
        self._art_warmed: set[str] = set()
        self._rating_tried: set[str] = (
            set()
        )  # catalogue / search titles already resolved lazily in this process
        self._lazy_sem = asyncio.Semaphore(LAZY_CONCURRENCY)
        self._ratings_lock = asyncio.Lock()
        self._search_latest = ""
        self._init_catalogue()
        self.recs: RecommendFlow | None = None  # AI recommendations; ``enable_recommendations`` turns them on
        self.home_after_play_delay_s = HOME_AFTER_PLAY_DELAY_S
        self.library = Library(
            repo,
            images=self._image_urls,
            live_episode_id=self._live_episode_id,
            home=lambda: self._home,
            log=self.log,
        )
        self.rules = self.tracker.rules
        self.started_at = clock()
        self.last_error: str | None = None
        self.login_required = False
        self.login_checked_at: str | None = None
        self.login_ok: bool | None = None
        self._autoplay: bool = cfg.tracker.autoplay
        self._skip_opening: bool = cfg.tracker.skip_opening
        self._skip_ending: bool = cfg.tracker.skip_ending
        self._last_target: str = self.default_target
        self._last_anime: str | None = None
        # now_playing `start`: the start in progress / the failed one; `_start_seq` grows with every start the
        # tracker began or failed (`start_request` compares it)
        self._start_info: dict[str, Any] = {"phase": ""}
        self._start_seq = 0
        self._sleep = sleep
        self._app_watch: asyncio.Task | None = None  # watches the TV while its Jutsu app plays an episode
        self._app_slugs: set[str] = set()  # anime played in the TV app, re-read from the site when it closes
        self._app_target = ""  # the TV whose app plays
        self._app_status: AppStatus | None = None  # what the app said it plays, at ``_app_status_at``
        self._app_status_at: datetime | None = None
        self._session_row: PlaybackSession | None = None
        self._login_task: asyncio.Task | None = None
        self._errors: list[float] = []
        self._library_task: asyncio.Task | None = None
        self._library_dirty = False
        self._selected_slug: str | None = None
        self._selected_path: str | None = None  # the episode the details card's «▶ Продолжить» plays
        self._selected_digest: str | None = None  # last pushed ``selected_anime`` payload
        self._restoring = False  # ``restore_ui_state`` is running (a second trigger meanwhile is dropped)
        # called when the stored credentials are rejected (the integration starts its re-authentication)
        self.on_auth_failed: Callable[[], Awaitable[None] | None] | None = None
        # slug -> the upstream cover / banner URLs (with_https_images)
        self._https_known: dict[str, dict[str, str | None]] = {}
        self._https_at: float | None = None  # when _https_known was last refreshed as a whole
        self.library_push_delay_s = LIBRARY_PUSH_DELAY_S
        self._relogin = ReloginState(max_s=cfg.auth.relogin_backoff_max_s)
        self._relogin_lock = asyncio.Lock()  # heartbeat and a command must not post the form twice
        self._credentials_masked: str | None = None  # ``vi***`` when a login/password is stored

    # --- lifecycle ------------------------------------------------------------------------------------------

    async def start(self) -> None:
        self._autoplay = bool(await self.repo.get_setting(SETTING_AUTOPLAY, self.cfg.tracker.autoplay))
        self._skip_opening = bool(
            await self.repo.get_setting(SETTING_SKIP_OPENING, self.cfg.tracker.skip_opening)
        )
        self._skip_ending = bool(
            await self.repo.get_setting(SETTING_SKIP_ENDING, self.cfg.tracker.skip_ending)
        )
        stored = await self.repo.get_setting(SETTING_LAST_TARGET, self.default_target)
        self._last_target = stored if stored in self.targets else self.default_target
        self._last_anime = await self.repo.get_setting(SETTING_LAST_ANIME)
        self._selected_slug = await self.repo.get_setting(SETTING_SELECTED) or None
        self._selected_path = await self.repo.get_setting(SETTING_SELECTED_PATH) or None
        await self._refresh_credentials()
        await self.push_state()
        self._spawn(self.restore_ui_state("start"), "ui-restore")
        if self.artwork is not None:
            task = asyncio.create_task(self.warm_ratings(), name="ratings-warm")
            self._background.add(task)
            task.add_done_callback(self._background.discard)

    async def shutdown(self) -> None:
        await self.tracker.shutdown()
        for task in list(self._background):
            task.cancel()
        self._background.clear()
        if self.artwork is not None:
            await self.artwork.close()
        await self.proxy.close()

    # --- targets ---------------------------------------------------------------------------------------------

    @property
    def default_target(self) -> str:
        """Key of the TV a command without a room goes to; "" while no TV is configured."""
        for spec in self.target_specs:
            if spec.default and spec.key in self.targets:
                return spec.key
        for spec in self.target_specs:
            if spec.key in self.targets:
                return spec.key
        return next(iter(self.targets), "")

    def _spec(self, key: str) -> TargetConfig | None:
        return next((spec for spec in self.target_specs if spec.key == key), None)

    def target_name(self, key: str) -> str:
        """The TV's name as replies say it («Включаю на <name>»)."""
        spec = self._spec(key)
        return spec.name if spec else key

    def target_phrase(self, key: str) -> str:
        """The TV as «в гостиной» / "in the living room"."""
        spec = self._spec(key)
        if spec is None:
            return key
        return spec.in_phrase or t("target.on", name=spec.name)

    def _unknown_target(self, key: str) -> Reply:
        if not self.targets:
            return Reply(True, t("error.no_targets"), ok=False)
        names = ", ".join(self.target_name(k) for k in self.targets)
        return Reply(True, t("error.unknown_target", target=key, names=names), ok=False)

    def target_choices(self) -> list[dict[str, str]]:
        """``[{key, name}]`` of the configured TVs, the default first."""
        keys = sorted(self.targets, key=lambda k: k != self.default_target)
        return [{"key": k, "name": self.target_name(k)} for k in keys]

    # --- artwork ---------------------------------------------------------------------------------------------

    def _use_artwork(self, slug: str, cover_url: str | None, banner_url: str | None) -> None:
        """A resolved cover / banner: the proxy serves it, and the HTTPS twins of the next push are looked up again —
        else a rematch would keep showing the old cover until the ``HTTPS_REFRESH_S`` refresh."""
        self.proxy.register_artwork(slug, cover_url, banner_url)
        self._https_known.pop(slug, None)

    def _register_artwork(self, anime: Anime) -> None:
        """The jut.su thumbnail right away; the resolved cover/banner replace it in the background."""
        if anime.poster_url:
            self.proxy.register_poster(anime.slug, anime.poster_url)
        if self.artwork is not None:
            task = asyncio.create_task(self._warm_artwork(anime), name=f"artwork:{anime.slug}")
            self._background.add(task)
            task.add_done_callback(self._background.discard)

    async def _warm_artwork(self, anime: Anime) -> None:
        assert self.artwork is not None
        try:
            art = await self.artwork.resolve(anime)
        except Exception as e:  # noqa: BLE001 - artwork is cosmetic; playback must not notice
            event(self.log, "artwork.failed", level=logging.WARNING, slug=anime.slug, error=repr(e))
            return
        self._use_artwork(anime.slug, art.cover_url, art.banner_url)
        await self.push_state()  # the panel swaps the thumbnail for the real cover

    def enable_recommendations(self, providers: Any, llm: LlmFn | None = None) -> RecommendFlow:
        """Turn on «порекомендуй …» and the recommendations row: AniList discovery through ``providers`` (an
        ``HttpProviders``), the LLM for the request filter and the «почему» (None = keyword reading, plain reasons)."""

        async def search(query: str) -> list[Anime]:
            return await self.site.search(query, limit=8)

        async def adopt(anime: Anime, art: Any) -> None:
            if await self.repo.get_anime(anime.slug, with_episodes=False) is None:
                await self.repo.upsert_anime(
                    anime
                )  # a minimal row: ``anime(slug)`` fills in the rest when played
            if art is not None:
                self._use_artwork(anime.slug, art.cover_url, art.banner_url)
            elif anime.poster_url and self.proxy.image_url(anime.slug) is None:
                self.proxy.register_poster(anime.slug, anime.poster_url)

        def images(anime: Anime) -> dict[str, str | None]:
            base = self.cfg.service.public_url
            return {"poster": poster_url(base, anime.slug), "banner": artwork_url(base, anime.slug, "banner")}

        recommender = Recommender(
            self.repo,
            providers,
            matcher=self.match,
            resolver_cfg=self.cfg.resolver,
            cfg=self.cfg.recommend,
            search=search,
            llm=llm,
            queue_slugs=lambda: [q.slug for q in self._home.queue],
            images=images,
            adopt=adopt,
            now=self._wall,
            log=self.log,
        )
        self.recs = RecommendFlow(self, recommender)
        return self.recs

    async def recommend(self, text: str, chat_id: str = "") -> Reply:
        """«порекомендуй …» (chat, voice, ``/recommend``): picks with ▶ / скрыть / ещё buttons."""
        if self.recs is None:
            return Reply(True, t("recommend.disabled"), ok=False)
        return await self.recs.telegram(text, chat_id)

    async def recommend_api(self, text: str, limit: int | None = None) -> dict[str, Any]:
        """The picks for ``text`` (empty = the default request), also pushed as the ``recommendations`` row. A typed
        request is kept in the ``ui.recommend_query`` setting."""
        if self.recs is None:
            return {"ok": False, "reply": t("recommend.disabled"), "query": text, "items": []}
        if (text or "").strip():
            await self.repo.set_setting(SETTING_UI_RECOMMEND, " ".join(text.split()))
        return await self.recs.build(text, limit=limit)

    async def recommend_due(self) -> bool:
        """True when the recommendations row should be rebuilt now (never built, or older than ``refresh_hours``)."""
        return self.recs is not None and not self.login_required and await self.recs.due()

    async def refresh_recommendations(self) -> None:
        if self.recs is not None:
            await self.recs.refresh()

    async def warm_ratings(self, limit: int = RATINGS_WARM_MAX) -> int:
        """The ratings backfill (at start and nightly): library / queue / new-episode / recommended titles without an
        AniList entry, and those whose entry was picked before ``anilist_match`` existed (the old matcher took the
        newest season of a franchise — an unreleased one has no score), are matched again with every strategy
        (``artwork/anilist.py``), at most ``limit`` titles and ``[artwork] llm_per_run`` LLM questions per run; a title
        whose search found nothing is left alone for ``[artwork] retry_days``. A title the database does not know yet
        (a front-page row) has its page read and stored first. AniList's own pace (30 requests / minute) is the
        resolver's rate limiter. Returns how many titles were looked up; the library sensors are re-pushed when any
        was."""
        if self.artwork is None or self._ratings_lock.locked():
            return 0
        async with self._ratings_lock:
            home = (
                await self.ensure_home()
            )  # at start the front page is not read yet: its rows would be missed
            wanted = list(await self.repo.library_slugs())
            wanted += [q.slug for q in home.queue] + [n.slug for n in home.new_episodes]
            wanted += [c.slug for c in home.recommendations]
            wanted = list(dict.fromkeys(wanted))
            metas = await self.repo.get_metas(wanted)
            tried = await self.repo.get_anilist_matches(wanted)
            cutoff = self._wall() - timedelta(days=self.cfg.artwork.retry_days)

            def due(slug: str) -> bool:
                if slug in metas and metas[slug].anilist_id:
                    return slug not in tried  # an entry with no decision behind it: decided once more
                return not _tried_since(tried.get(slug), cutoff)

            todo = [s for s in wanted if due(s)]
            self.artwork.new_run()
            done = 0
            for slug in todo:
                if done >= limit:
                    break
                try:
                    anime = await self.repo.get_anime(slug, with_episodes=False)
                    anime = anime or await self._load_anime(slug)  # a front-page title: read and stored first
                    art = await self.artwork.resolve(anime, force=True)
                except Exception as e:  # noqa: BLE001 - ratings are cosmetic
                    event(self.log, "ratings.failed", level=logging.WARNING, slug=slug, error=repr(e))
                    continue
                done += 1
                self._use_artwork(slug, art.cover_url, art.banner_url)
            await self.repo.set_setting(SETTING_LAST_RATINGS, self._wall().astimezone().date().isoformat())
            if done:
                event(
                    self.log,
                    "ratings.warmed",
                    titles=done,
                    left=max(0, len(todo) - done),
                    llm_left=self.artwork.llm_budget.remaining,
                )
                self._queue_library_push()
            return done

    async def ratings_due(self) -> bool:
        """True once per local day, from ``[library] sync_time`` on (right after the nightly sync)."""
        if self.artwork is None:
            return False
        now = self._wall().astimezone()
        if now.strftime("%H:%M") < self.cfg.library.sync_time:
            return False
        return await self.repo.get_setting(SETTING_LAST_RATINGS) != now.date().isoformat()

    async def rematch_artwork(self, slug: str) -> dict[str, Any]:
        """Forget the stored AniList match of ``slug`` and decide again (all strategies,
        the LLM included). ``{"ok", "slug", ...}``; ``matched`` says whether AniList (or Kitsu) rated it afterwards."""
        slug = (slug or "").strip()
        if self.artwork is None:
            return {"ok": False, "slug": slug, "error": "artwork disabled"}
        anime = await self.repo.get_anime(slug, with_episodes=False) if slug else None
        if anime is None and slug and self.artwork.lookup is not None:
            try:
                anime = await self.artwork.lookup(slug)
            except Exception as e:  # noqa: BLE001 - an unknown slug / site down: answered below
                event(self.log, "artwork.lookup_failed", level=logging.INFO, slug=slug, error=repr(e))
        if anime is None:
            return {"ok": False, "slug": slug, "error": "unknown anime"}
        self.artwork.new_run()
        art = await self.artwork.resolve(anime, force=True, rematch=True)
        self._use_artwork(slug, art.cover_url, art.banner_url)
        self._queue_library_push()
        meta = art.meta
        return {
            "ok": True,
            "slug": slug,
            "matched": art.source in ("anilist", "kitsu"),
            "source": art.source,
            "strategy": art.strategy,  # None = nothing new was found and the previous row was kept
            "anilist_id": meta.anilist_id if meta is not None else None,
            "rating": meta.rating if meta is not None else None,
            "rating_source": art.rating_source,
        }

    # --- ratings on demand (catalogue grid, search) -----------------------------------------------------------

    async def _lazy_ratings(
        self, animes: list[Anime], *, years: dict[str, int | None] | None = None
    ) -> list[asyncio.Task]:
        """Resolve the titles of catalogue / search cards that have no rating yet, at most ``[artwork] lazy_max`` per
        call and ``LAZY_CONCURRENCY`` at a time (no LLM, no page reads: the card brings its own English title and
        year). Waits up to ``LAZY_WAIT_S`` for them; the tasks still running are returned, the caller pushes again
        when they finish. A title is tried once per process (a miss is also remembered in the database)."""
        if self.artwork is None or not animes:
            return []
        metas = await self.repo.get_metas([a.slug for a in animes])
        missing = [a for a in animes if a.slug not in metas and a.slug not in self._rating_tried]
        tasks: list[asyncio.Task] = []
        for anime in missing[: self.cfg.artwork.lazy_max]:
            self._rating_tried.add(anime.slug)
            year = (years or {}).get(anime.slug)
            task = asyncio.create_task(self._lazy_one(anime, year), name=f"rating:{anime.slug}")
            self._background.add(task)
            task.add_done_callback(self._background.discard)
            tasks.append(task)
        if not tasks:
            return []
        _, pending = await asyncio.wait(tasks, timeout=LAZY_WAIT_S)
        return list(pending)

    async def _lazy_one(self, anime: Anime, year: int | None) -> Artwork | None:
        assert self.artwork is not None
        async with self._lazy_sem:
            try:
                art = await self.artwork.resolve(
                    anime, allow_llm=False, enrich=False, years=[year] if year else ()
                )
            except Exception as e:  # noqa: BLE001 - a missing star must not break the grid
                event(self.log, "ratings.failed", level=logging.WARNING, slug=anime.slug, error=repr(e))
                return None
        self._use_artwork(anime.slug, art.cover_url, art.banner_url)
        return art

    async def _after_lazy(self, pending: list[asyncio.Task], again: Callable[[], Awaitable[Any]]) -> None:
        """Run ``again`` (push the sensor once more) when the lazy resolves that missed the deadline are done."""
        try:
            await asyncio.wait(pending, timeout=LAZY_REPUSH_S)
            await again()
        except Exception as e:  # noqa: BLE001 - cosmetic
            event(self.log, "ratings.repush_failed", level=logging.INFO, error=repr(e))

    def _spawn(self, coro: Awaitable[Any], name: str) -> None:
        task = asyncio.ensure_future(coro)
        task.set_name(name)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    # --- text commands ------------------------------------------------------------------------------------------

    async def command(self, text: str, chat_id: str, source: str) -> Reply:
        try:
            cmd = self.parse(text)
        except Exception as e:  # noqa: BLE001 - a parser bug must not take the bot down
            event(self.log, "command.parse_error", level=logging.ERROR, error=repr(e))
            return Reply(False, "")
        event(self.log, "command", kind=cmd.kind, query=cmd.query, source=source, chat=_chat_tag(chat_id))
        reply = None
        bare = self._bare_text.pop(chat_id, None) if chat_id else None
        if bare and self._clock() - bare[1] <= BARE_TEXT_TTL_S:
            reply = await self._follow_up(cmd, bare[0], chat_id)
        if reply is None:
            if cmd.kind == "none":
                return Reply(False, "")
            reply = await self._dispatch(cmd, chat_id)
        if source == LIST_SOURCES_VOICE and reply.handled:
            # Nobody can tap a button in a spoken answer: a list goes to the chat channels and «Sent the list» is
            # spoken; any other reply WITH buttons (the «↩ Undo» under an add) is spoken as it is and ALSO sent there.
            # ``sent_to_telegram``: the answer is in the chat already. A list no channel took is spoken as text.
            if reply.data.get("list"):
                if await self._deliver_to_chat(reply):
                    data = {**reply.data, "sent_to_telegram": True}
                    return Reply(True, t("voice.list_sent"), ok=reply.ok, data=data)
                return reply
            if reply.keyboard and await self._deliver_to_chat(reply):
                reply = replace(reply, data={**reply.data, "sent_to_telegram": True})
        return reply

    async def _deliver_to_chat(self, reply: Reply) -> bool:
        """Put a voice answer into the chat channels; whether at least one took it."""
        try:
            return (
                await self.notifier.send(reply.text, keyboard=reply.keyboard or None, kind="voice_replies")
                > 0
            )
        except Exception as e:  # noqa: BLE001 - the spoken answer must not be lost with the buttons
            event(self.log, "voice.buttons_failed", level=logging.WARNING, error=repr(e)[:200])
            return False

    async def _follow_up(self, cmd: Command, title: str, chat_id: str) -> Reply | None:
        """The message right after a bare text the service left to the AI assistant (``title``; only the very next one
        of that chat, ``BARE_TEXT_TTL_S``). For a title the catalogue does not know the assistant asks «включить на
        телевизоре в гостиной или в спальне или добавить в очередь?», and the service is the one that takes the short
        answers, so it has to know what they answer (else «В очередь» would get «Что добавить?»):

        - «в очередь», «очередь», «добавь», «добавить в очередь (на jut.su)» → «добавь аниме <title>»: the full
          resolver, added at once, several candidates → the «Что именно добавить?» list, nothing → «Не нашёл»;
        - «включи», «смотреть», «в спальне», «на телевизоре в гостиной», «включи в спальне» → plays it there when the
          resolver decides on one anime; several candidates → the numbered list; nothing found (the text was no
          title) → None: the words keep their usual meaning (go on with the last episode / move the running one).

        None = not an answer; the command is dispatched as usual."""
        if cmd.kind == "queue_add" and not cmd.query:
            event(self.log, "command.follow_up", kind="queue_add", query=title)
            return await self.queue_add(title, chat_id)
        if not lone_play(cmd):
            return None
        try:
            resolved = await self._resolve_anime(title, chat_id)
        except (LoginExpired, SiteError, GatedError) as e:
            self._record_error(e)
            return None
        if isinstance(resolved, Reply):
            return resolved if resolved.data.get("list") else None
        event(self.log, "command.follow_up", kind="play", query=title, slug=resolved.slug, target=cmd.target)
        return await self.play(resolved.slug, target=cmd.target, chat_id=chat_id)

    async def _dispatch(self, cmd: Command, chat_id: str) -> Reply:
        kind = cmd.kind
        if kind == "play":
            if cmd.query is None:
                if cmd.target and self.tracker.is_active():
                    return await self.switch_target(cmd.target)
                return await self.continue_(target=cmd.target)
            query = cmd.query
            if getattr(cmd, "verb", "") is None:
                # Bare text without a command word («ван пис», but also «привет как дела»): only a known
                # anime from the local catalogue counts, by its OWN titles (an AniList synonym such as «reborn»
                # needs a command word); everything else belongs to the AI assistant.
                # … and only when the text is nothing but its name: «<long title> это про что» scores 0.9 as a whole.
                local = await self._resolve_local(query, alt_titles=False)
                if local is not None and local.slug != query and not names_only(query, local):
                    event(self.log, "command.bare_not_a_name", query=query, slug=local.slug)
                    local = None
                if local is None:
                    if chat_id:
                        self._bare_text[chat_id] = (query, self._clock())
                    return Reply(False, "")
                query = local.slug
            elif not cmd.specific:
                # «запусти робот-пылесос»: a home verb with a text that does not say "anime". Only a title the
                # catalogue (or the alias cache) knows is ours: no resolver, no LLM, no site request, no alias written.
                # The text is NOT remembered for a short answer (unlike a bare title): «включи свет» → «Где?» → «в
                # спальне» would send «свет» through the full resolver.
                local = await self._known_locally(query)
                if local is None:
                    return self._not_ours(cmd)
                query = local.slug
            return await self.play(query, cmd.season, cmd.episode, cmd.quality, cmd.target, chat_id=chat_id)
        if kind == "continue":
            if cmd.verb == "target":
                # a lone «в спальне» that answered no remembered title (``_follow_up``) is never a command of its own:
                # it may answer the assistant's «Где включить свет?», also while an episode runs (it would move to that
                # TV). «продолжи в спальне» / «включи в спальне» move it.
                return self._not_ours(cmd)
            if cmd.target and self.tracker.is_active() and cmd.target != self._current_target():
                return await self.switch_target(cmd.target)
            return await self.continue_(target=cmd.target)
        if kind == "next":
            return await self.next()
        if kind == "prev":
            return await self.prev()
        if kind == "stop":
            return await self.stop()
        if kind == "pause":
            return await self.pause()
        if kind == "resume":
            return await self.resume()
        if kind == "seek":
            return await self.seek(cmd.number or 0, relative=cmd.relative)
        if kind == "quality":
            return await self.quality(cmd.quality)
        if kind == "watching":
            return await self.watching(chat_id)
        if kind == "recent":
            return await self.recent(chat_id)
        if kind == "episodes":
            return await self.episodes(cmd.query, chat_id)
        if kind == "new":
            return await self.new_episodes(chat_id)
        if kind == "catalog":
            return await self.catalog_command(cmd.query, chat_id)
        if kind == "genres":
            return await self.genres_command()
        if kind == "follow":
            return self._ours_or_not(cmd, await self.follow(cmd.query or ""))
        if kind == "unfollow":
            return self._ours_or_not(cmd, await self.unfollow(cmd.query or ""))
        if kind == "queue_add":
            return await self.queue_add(
                cmd.query or "",
                chat_id,
                marked=cmd.marked,
                specific=cmd.specific,
                home_words=cmd.home_words,
                number=cmd.number,
            )
        if kind == "following":
            return await self.following()
        if kind == "search":
            return self._ours_or_not(cmd, await self.search(cmd.query or "", chat_id))
        if kind == "status":
            return await self.status_reply()
        if kind == "recommend":
            return await self.recommend(cmd.query or "", chat_id)
        if kind == "help":
            return Reply(True, t("help.text") + "\n" + t("recommend.help"))
        if kind == "login":
            return await self.login()
        if kind == "pick":
            if cmd.bare:  # «22» may answer the assistant's question: ours only as a pick from a pending list
                pending = await self.repo.get_pending(chat_id, ttl_s=PENDING_TTL_S) if chat_id else None
                if pending is None or not 1 <= (cmd.number or 0) <= len(pending[1]):
                    return self._not_ours(cmd)
            return await self.pick(cmd.number or 0, chat_id, force_play=cmd.force_play)
        if kind == "autoplay":
            return await self.set_settings(autoplay=bool(cmd.on))
        return Reply(False, "")  # pragma: no cover - every kind above

    def _not_ours(self, cmd: Command) -> Reply:
        """The text is about the home: ``Reply(False, "")`` (the AI assistant answers it; it keeps the chat's context,
        so its own follow-up questions are its own). Nothing is asked of the site or the LLM, nothing is remembered."""
        event(self.log, "command.not_ours", kind=cmd.kind, verb=cmd.verb, query=cmd.query)
        return Reply(False, "")

    def _ours_or_not(self, cmd: Command, reply: Reply) -> Reply:
        """A «найди» / «следи» / «не следи» that found nothing: «Не нашёл» only when the text says "anime"."""
        if reply.data.get("not_found") and not cmd.specific:
            return self._not_ours(cmd)
        return reply

    # --- play & friends ---------------------------------------------------------------------------------------

    async def play(
        self,
        anime_query: str,
        season: int | None = None,
        episode: int | None = None,
        quality: int | None = None,
        target: str | None = None,
        *,
        chat_id: str = "",
        from_start: bool = False,
    ) -> Reply:
        """Play an anime: the episode named (at 0:00 on a stream, where the site left off in the TV app), else the
        resume point. ``from_start``: at 0:00 wherever it plays."""
        if quality is not None and quality not in QUALITIES:
            return Reply(True, t("quality.unknown", quality=quality), ok=False)
        if target is not None and target not in self.targets:
            return self._unknown_target(target)
        try:
            resolved = await self._resolve_anime(anime_query, chat_id)
            if isinstance(resolved, Reply):
                return resolved
            anime = await self._load_anime(resolved.slug)
            if episode is not None:
                ep = await self.repo.find_episode(anime.slug, season, episode)
                if ep is None:
                    label = self._label_numbers(season, episode)
                    return Reply(True, t("error.no_episode", title=anime.title, episode=label), ok=False)
                start_s = 0
            else:
                ep, start_s = await self._resume_point(anime)
                if from_start:
                    start_s = 0
            return await self._start(
                anime,
                ep,
                start_s,
                target or self._last_target,
                quality=quality,
                site_resume=episode is None and not from_start,
                from_start=from_start,
            )
        except (LoginExpired, SiteError, GatedError) as e:
            return await self._site_error(e)

    async def continue_(self, *, target: str | None = None) -> Reply:
        s = self.tracker.session
        if s is not None and s.state is State.PAUSED and target in (None, s.target):
            return await self.resume()  # ▶ on a paused episode (media player, «продолжи») resumes it in place
        try:
            anime = await self._last_anime_obj()
            if anime is None:
                return Reply(True, t("play.nothing_to_continue"), ok=False)
            ep, start_s = await self._resume_point(anime)
            return await self._start(
                anime, ep, start_s, target or self._last_target, reply_key="play.continue", site_resume=True
            )
        except (LoginExpired, SiteError, GatedError) as e:
            return await self._site_error(e)

    async def next(self) -> Reply:
        return await self._step(+1)

    async def prev(self) -> Reply:
        return await self._step(-1)

    async def _step(self, delta: int) -> Reply:
        try:
            current = await self._current_episode()
            if current is None:
                return Reply(True, t("play.nothing_to_continue"), ok=False)
            anime = await self._load_anime(current.anime_slug)
            episodes = anime.episodes()
            idx = next((i for i, e in enumerate(episodes) if e.id == current.id), None)
            if idx is None:
                return Reply(True, t("play.nothing_to_continue"), ok=False)
            j = idx + delta
            if j < 0:
                return Reply(True, t("play.no_prev", title=anime.title), ok=False)
            if j >= len(episodes):
                await self._auto_follow(anime)
                return Reply(True, t("play.no_next", title=anime.title), ok=False)
            target = self._current_target() or self._last_target
            return await self._start(anime, episodes[j], 0, target, reply_key="play.episode")
        except (LoginExpired, SiteError, GatedError) as e:
            return await self._site_error(e)

    async def stop(self) -> Reply:
        s = await self.tracker.stop()
        if s is None:
            return Reply(True, t("stop.nothing"), ok=False)
        if s.history and s.history[-1] is State.COUNTDOWN:
            return Reply(True, t("stop.countdown_cancelled"))
        return Reply(True, t("stop.done", position=human_duration(s.position_s)))

    async def pause(self) -> Reply:
        s = await self.tracker.pause()
        return Reply(True, t("pause.done")) if s else Reply(True, t("pause.nothing"), ok=False)

    async def resume(self) -> Reply:
        s = await self.tracker.resume()
        return Reply(True, t("resume.done")) if s else Reply(True, t("resume.nothing"), ok=False)

    async def seek(self, position_s: int, *, relative: bool = False) -> Reply:
        """The media player's seek bar, «перемотай на 10:00» /
        «вперёд 30» / «назад 30»: jump in the running episode (DLNA / cast); the webOS browser cannot."""
        try:
            s = await self.tracker.seek(position_s, relative=relative)
        except SeekUnsupported:
            return Reply(True, t("seek.unsupported"), ok=False)
        except Exception as e:  # noqa: BLE001 - the renderer refused (UPnP error, cast offline)
            event(self.log, "seek.failed", level=logging.WARNING, error=repr(e))
            return Reply(True, t("seek.failed"), ok=False)
        if s is None:
            return Reply(True, t("pause.nothing"), ok=False)
        return Reply(
            True, t("seek.done", position=human_duration(s.position_s)), data={"position_s": s.position_s}
        )

    async def quality(self, quality: int | None) -> Reply:
        if quality not in QUALITIES:
            return Reply(True, t("quality.unknown", quality=quality), ok=False)
        s = self.tracker.session
        if s is not None and s.state in (State.PLAYING, State.PAUSED):
            anime = await self._load_anime(s.episode.anime_slug)
            await self.repo.set_setting(SETTING_QUALITY + anime.slug, quality)
            pos = await self.tracker.current_position()
            try:
                reply = await self._start(
                    anime, s.episode, pos, s.target, quality=quality, reply_key="quality.changed"
                )
            except (LoginExpired, SiteError, GatedError) as e:
                return await self._site_error(e)
            return reply
        anime = await self._last_anime_obj()
        if anime is None:
            return Reply(True, t("play.nothing_to_continue"), ok=False)
        await self.repo.set_setting(SETTING_QUALITY + anime.slug, quality)
        return Reply(True, t("quality.saved", quality=quality, title=anime.title))

    async def switch_target(self, target: str) -> Reply:
        if target not in self.targets:
            return self._unknown_target(target)
        s = self.tracker.session
        if s is None or s.state not in (State.PLAYING, State.PAUSED, State.COUNTDOWN):
            return Reply(True, t("play.switch_nothing"), ok=False)
        if s.target == target:
            return Reply(True, t("play.switch_same", target=self.target_phrase(target)), ok=False)
        pos = await self.tracker.current_position()
        try:
            anime = await self._load_anime(s.episode.anime_slug)
            return await self._start(
                anime, s.episode, pos, target, quality=s.quality, reply_key="play.switch"
            )
        except (LoginExpired, SiteError, GatedError) as e:
            return await self._site_error(e)

    async def set_settings(
        self,
        *,
        autoplay: bool | None = None,
        quality: int | None = None,
        target: str | None = None,
        skip_opening: bool | None = None,
        skip_ending: bool | None = None,
    ) -> Reply:
        items: list[str] = []
        if autoplay is not None:
            self._autoplay = bool(autoplay)
            await self.repo.set_setting(SETTING_AUTOPLAY, self._autoplay)
            items.append(
                t(
                    "settings.item_autoplay",
                    value=t("settings.value_on" if autoplay else "settings.value_off"),
                )
            )
        if skip_opening is not None:  # read live by the tracker: a toggle mid-episode applies at once
            self._skip_opening = bool(skip_opening)
            await self.repo.set_setting(SETTING_SKIP_OPENING, self._skip_opening)
            items.append(
                t(
                    "settings.item_skip_opening",
                    value=t("settings.value_on" if skip_opening else "settings.value_off"),
                )
            )
        if skip_ending is not None:
            self._skip_ending = bool(skip_ending)
            await self.repo.set_setting(SETTING_SKIP_ENDING, self._skip_ending)
            items.append(
                t(
                    "settings.item_skip_ending",
                    value=t("settings.value_on" if skip_ending else "settings.value_off"),
                )
            )
        if quality is not None:
            if quality not in QUALITIES:
                return Reply(True, t("quality.unknown", quality=quality), ok=False)
            anime = await self._last_anime_obj()
            key = SETTING_QUALITY + (anime.slug if anime else "*")
            await self.repo.set_setting(key, quality)
            items.append(t("settings.item_quality", value=quality))
        if target is not None:
            if target not in self.targets:
                return self._unknown_target(target)
            self._last_target = target
            await self.repo.set_setting(SETTING_LAST_TARGET, target)
            items.append(t("settings.item_target", value=self.target_name(target)))
        await self.push_state()
        if autoplay is not None and len(items) == 1:
            text = t("autoplay.on" if autoplay else "autoplay.off")
        else:
            text = t("settings.saved", items=", ".join(items)) if items else t("settings.saved", items="—")
        return Reply(True, text, data={"settings": await self.settings()})

    async def settings(self) -> dict[str, Any]:
        anime = await self._last_anime_obj()
        return {
            "autoplay": self._autoplay,
            "skip_opening": self._skip_opening,
            "skip_ending": self._skip_ending,
            "target": self._last_target,
            "quality": await self._quality_for(anime.slug if anime else None, None),
            "last_anime": self._last_anime,
        }

    # --- follow / lists ---------------------------------------------------------------------------------------

    async def follow(self, query: str) -> Reply:
        try:
            resolved = await self._resolve_anime(query, "")
            if isinstance(resolved, Reply):
                return resolved
            anime = await self._load_anime(resolved.slug)
        except (LoginExpired, SiteError, GatedError) as e:
            return await self._site_error(e)
        episodes = anime.episodes()
        added = await self.repo.add_follow(
            anime.slug, last_seen_episode_id=episodes[-1].id if episodes else None
        )
        await self.push_state()
        return Reply(True, t("follow.done" if added else "follow.already", title=anime.title))

    async def unfollow(self, query: str) -> Reply:
        anime = await self._resolve_local(query)
        if anime is None:
            return Reply(True, t("error.not_found", query=query), ok=False, data={"not_found": True})
        removed = await self.repo.remove_follow(anime.slug)
        await self.push_state()
        return Reply(
            True, t("follow.undone" if removed else "follow.not_following", title=anime.title), ok=removed
        )

    async def following(self) -> Reply:
        titles = []
        for f in await self.repo.list_follows():
            a = await self.repo.get_anime(f.anime_slug, with_episodes=False)
            titles.append(a.title if a else f.anime_slug)
        if not titles:
            return Reply(True, t("follow.empty"))
        return Reply(True, t("follow.list", titles=", ".join(titles)), data={"list": True})

    async def watching(self, chat_id: str) -> Reply:
        """«что я смотрю»: unfinished episodes with their positions, then the next episode of every other started
        anime (derived from the site's watched marks), one «▶» button each."""
        await self.ensure_home()
        items = await self.library.watching(limit=WATCHING_LIMIT)
        if not items:
            return Reply(True, t("watching.empty"))
        lines = []
        for i, it in enumerate(items, 1):
            if it["source"] == "local":
                position = human_duration(it["position_s"])
                lines.append(
                    t("watching.item", n=i, title=it["title"], episode=it["episode_label"], position=position)
                )
            elif it["source"] == "queue" and it["progress_pct"]:
                lines.append(
                    t(
                        "watching.item_queue",
                        n=i,
                        title=it["title"],
                        episode=it["episode_label"],
                        progress=it["progress_pct"],
                    )
                )
            else:
                lines.append(t("watching.item_next", n=i, title=it["title"], episode=it["episode_label"]))
            lines[-1] += lists.rating_suffix(it)
        await self._set_pending(
            chat_id,
            [
                {
                    "slug": it["slug"],
                    "title": it["title"],
                    "season": it["season"],
                    "episode": it["episode"],
                    **({"episode_path": it["episode_path"]} if it.get("episode_path") else {}),
                }
                for it in items
            ],
        )
        queue = items[0]["source"] == "queue"
        return Reply(
            True,
            "  ".join(lines) + t("watching.footer"),
            data={"list": True},
            keyboard=lists.queue_keyboard(items) if queue else lists.play_keyboard(items, key="watching.btn"),
        )

    async def recent(self, chat_id: str) -> Reply:
        """«недавнее»: the last episodes watched or played here, with a «▶ продолжить» button for each."""
        items = await self.library.recent(limit=RECENT_LIMIT)
        if not items:
            return Reply(True, t("recent.empty"))
        lines = []
        for it in items:
            when = self._short_date(it["watched_at"])
            key = "recent.item_done" if it["watched"] else "recent.item"
            lines.append(
                t(key, title=it["title"], episode=it["episode_label"], progress=it["progress_pct"], when=when)
                + lists.rating_suffix(it)
            )
        return Reply(
            True,
            t("recent.header") + "  ".join(lines) + t("recent.footer"),
            data={"list": True},
            keyboard=lists.play_keyboard(items, key="recent.btn"),
        )

    @staticmethod
    def _short_date(stamp: str | None) -> str:
        try:
            return datetime.fromisoformat(stamp or "").strftime("%d.%m")
        except ValueError:
            return ""

    # --- the account's jut.su home ---------------------------------------------------------------------------

    @property
    def home(self) -> Home:
        """The last front page read from the site (``Home()`` until the first read)."""
        return self._home

    def home_due(self) -> bool:
        """True when the copy is older than ``HOME_REFRESH_S`` (the watcher loop asks every pass)."""
        if self.login_required:
            return False
        if self._home_at is None:
            return True
        return self._clock() - self._home_at >= HOME_REFRESH_S - HOME_REFRESH_SLACK_S

    async def ensure_home(self, max_age_s: float = HOME_FRESH_S) -> Home:
        """The cached page, re-read first when it was never read or is older than ``max_age_s``."""
        if self.login_required or (self._home_at is not None and self._clock() - self._home_at < max_age_s):
            return self._home
        return await self.refresh_home()

    async def refresh_home(self) -> Home:
        """Read the account's front page now and push the library state when it changed. An anonymous page or a site
        error keeps the previous copy (a login that expired must not blank the library)."""
        if self.login_required:
            return self._home
        async with self._home_lock:
            try:
                fresh = await self.site.home()
            except LoginExpired:
                await self._enter_login_required()
                return self._home
            except SiteError as e:
                self._record_error(e)
                return self._home
            if not fresh and self._site_anonymous():
                event(self.log, "home.anonymous", level=logging.WARNING)
                return self._home  # kept, and retried on the next pass (the heartbeat renews the login)
            changed = fresh != self._home
            self._home, self._home_at = fresh, self._clock()
            self._home_reads += 1
            event(
                self.log,
                "home.refreshed",
                queue=len(fresh.queue),
                recommendations=len(fresh.recommendations),
                new=len(fresh.new_episodes),
                changed=changed,
            )
        await self._register_home(fresh)
        if changed:
            self._queue_library_push()
        return fresh

    def schedule_home_refresh(self, delay_s: float | None = None) -> None:
        """Re-read the page in the background after playback moved on (the site updates the queue itself)."""
        if self.login_required or (self._home_task is not None and not self._home_task.done()):
            return
        wait = self.home_after_play_delay_s if delay_s is None else delay_s

        async def run() -> None:
            await asyncio.sleep(wait)
            try:
                await self.refresh_home()
            except Exception as e:  # noqa: BLE001 - cosmetic refresh; never break playback
                event(self.log, "home.refresh_failed", level=logging.WARNING, error=repr(e))

        self._home_task = asyncio.create_task(run(), name="home-refresh")
        self._background.add(self._home_task)
        self._home_task.add_done_callback(self._background.discard)

    async def library_home(self, *, refresh: bool = False) -> dict[str, Any]:
        """The three blocks of the account's front page."""
        if refresh:
            await self.refresh_home()
        else:
            await self.ensure_home(HOME_REFRESH_S)
        return await self.library.home_view()

    async def library_search(self, q: str) -> dict[str, Any]:
        """Matches of the panel's search field: the local catalogue first, then jut.su's quick search (anime the
        catalogue never saw get a minimal row and a registered thumbnail), pushed as the ``search_results`` state
        (attributes ``query`` and ``items``). The text is kept in the ``ui.search_query`` setting."""
        q = " ".join((q or "").split())
        await self.repo.set_setting(SETTING_UI_SEARCH, q)
        items: list[dict[str, Any]] = []
        if len(q) >= SEARCH_MIN_CHARS:
            found = self._local_matches(await self.repo.list_anime(), q)[:SEARCH_LOCAL_MAX]
            try:
                site_hits = await self.site.search(q, limit=SEARCH_SITE_MAX)
            except (LoginExpired, SiteError) as e:
                self._record_error(e)  # the local matches still answer
                site_hits = []
            local = {a.slug for a in found}
            seen = set(local)
            for a in site_hits:
                if a.slug in seen:
                    continue
                seen.add(a.slug)
                if await self.repo.get_anime(a.slug, with_episodes=False) is None:
                    await self.repo.upsert_anime(a)
                found.append(a)
            self._search_latest = q
            pending = await self._lazy_ratings(found)
            items = await self._search_items(found, local)
            if pending:
                self._spawn(
                    self._after_lazy(pending, lambda: self._repush_search(q, found, local)),
                    "search-repush",
                )
        await self._push_search(q, items)
        event(self.log, "library.search", q=q, found=len(items))
        return {"q": q, "items": items}

    async def _search_items(self, found: list[Anime], local: set[str]) -> list[dict[str, Any]]:
        follows = {f.anime_slug for f in await self.repo.list_follows()}
        metas = await self.repo.get_metas([a.slug for a in found])
        items: list[dict[str, Any]] = []
        for a in found:
            if a.poster_url and self.proxy.image_url(a.slug) is None:
                self.proxy.register_poster(a.slug, a.poster_url)
            items.append(
                {
                    "slug": a.slug,
                    "title": a.title,
                    "title_en": a.title_en or None,
                    **self._image_urls(a),
                    **meta_fields(metas.get(a.slug)),
                    "blurb": a.title_en or "",
                    "following": a.slug in follows,
                    "source": "local" if a.slug in local else "site",
                }
            )
        return items

    async def _push_search(self, q: str, items: list[dict[str, Any]]) -> None:
        payload = {"state": len(items), "attributes": {"query": q, "items": items}}
        try:
            await asyncio.wait_for(
                self.notifier.push_state(
                    await self.with_https_images({"entities": {"search_results": payload}})
                ),
                PUSH_STATE_TIMEOUT_S,
            )
        except Exception as e:  # noqa: BLE001 - the push is an extra: the next keystroke retries
            event(self.log, "push_search.failed", level=logging.WARNING, error=repr(e))

    async def _repush_search(self, q: str, found: list[Anime], local: set[str]) -> None:
        if self._search_latest == q:  # the text has not changed meanwhile
            await self._push_search(q, await self._search_items(found, local))

    @staticmethod
    def _local_matches(catalogue: list[Anime], q: str) -> list[Anime]:
        """Catalogue entries whose title, English title or slug contains ``q`` (case/ё-insensitive), titles that start
        with it first; then, for ``q`` of ``SEARCH_ALIAS_MIN_CHARS`` and more, those found by an alternative title only."""

        def norm(text: str) -> str:
            return text.lower().replace("ё", "е").strip()

        needle = norm(q)
        hits: list[tuple[bool, bool, str, Anime]] = []
        for a in catalogue:
            own = [norm(a.title_ru or ""), norm(a.title_en or ""), a.slug]
            own_hit = any(needle in n for n in own if n)
            alias_hit = len(needle) >= SEARCH_ALIAS_MIN_CHARS and any(needle in norm(x) for x in a.aliases)
            if own_hit or alias_hit:
                hits.append((not any(n.startswith(needle) for n in own[:2]), not own_hit, norm(a.title), a))
        hits.sort(key=lambda h: h[:3])
        return [h[3] for h in hits]

    async def _register_home(self, home: Home) -> None:
        """Make the page's anime show up with posters: an anime from the queue the catalogue has never seen gets a
        minimal row (slug, title, poster; ``anime(slug)`` fills in the rest on demand), the site's thumbnails are
        registered with the image proxy unless a better cover is already known, and the artwork resolver (AniList /
        Kitsu) warms up in the background."""
        cards: list[tuple[str, str, str | None]] = [(q.slug, q.title, q.poster_url) for q in home.queue]
        cards += [(c.slug, c.title, c.poster_url) for c in home.recommendations]
        for q in home.queue:
            if await self.repo.get_anime(q.slug, with_episodes=False) is None:
                await self.repo.upsert_anime(Anime(slug=q.slug, title_ru=q.title, poster_url=q.poster_url))
        for slug, _title, poster in cards:
            if poster and self.proxy.image_url(slug) is None:
                self.proxy.register_poster(slug, poster)
        todo = [c for c in cards if c[0] not in self._art_warmed]
        if self.artwork is None or not todo:
            return
        self._art_warmed.update(slug for slug, _t, _p in todo)
        task = asyncio.create_task(self._warm_home_artwork(todo), name="home-artwork")
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _warm_home_artwork(self, cards: list[tuple[str, str, str | None]]) -> None:
        assert self.artwork is not None
        for slug, title, poster in cards:
            try:
                art = await self.artwork.resolve(Anime(slug=slug, title_ru=title, poster_url=poster))
            except Exception as e:  # noqa: BLE001 - artwork is cosmetic
                event(self.log, "artwork.failed", level=logging.WARNING, slug=slug, error=repr(e))
                continue
            self._use_artwork(slug, art.cover_url, art.banner_url)

    async def _home_callback(self, kind: str, slug: str, chat_id: str) -> Reply:
        """Chat buttons of «что я смотрю» / «новые серии»: ▶ plays the queue entry's exact episode,
        «✓ просмотрено» / «скрыть» are the site's own widget actions (``anime_next_action.php``)."""
        if kind == "home_add":  # «➕ <title>» of the candidate list, «➕ Вернуть» after «↩ Убрать»
            return await self._queue_add_callback(slug)
        if kind == "home_undo":
            return await self._queue_undo(slug)
        if kind == "new_play":
            entry = next((n for n in self._home.new_episodes if n.slug == slug), None)
            if entry is None:
                return Reply(True, t("library.expired"), ok=False, toast=t("library.expired"))
            reply = await self.play_episode_path(entry.episode_path, chat_id=chat_id)
            reply.toast = reply.data.get("toast") or reply.text
            return reply
        item = self.library.queue_entry(slug)
        if item is None:
            return Reply(True, t("library.expired"), ok=False, toast=t("library.expired"))
        if kind == "home_play":
            reply = await self.play_episode_path(item.episode_path, chat_id=chat_id)
            reply.toast = reply.data.get("toast") or reply.text
            return reply
        action = "watched" if kind == "home_watched" else "dontshow"
        failure = await self.queue_action(item, action)
        if failure is not None:
            failure.toast = failure.text
            return failure
        done = t("watching.done_watched" if action == "watched" else "watching.done_hidden", title=item.title)
        reply = await self.watching(chat_id)
        reply.edit = True  # the list the button sits on loses the entry
        reply.toast = done
        return reply

    async def queue_action(
        self,
        item: QueueItem,
        action: str,
        *,
        on_error: Callable[[Exception], Awaitable[Reply]] | None = None,
    ) -> Reply | None:
        """«Просмотрено» / «Не показывать» on a queue entry, then re-read the page. None on success; a site error
        answers with ``on_error(e)`` (default: the generic ``_site_error``)."""
        ep = Episode(
            anime_slug=item.slug,
            number=item.number,
            path=item.episode_path,
            season=item.season,
            pview_id=item.pview_id,
            category=item.category,
        )
        known = await self.repo.get_episode_by_path(item.episode_path)
        if known is not None:
            ep.id = known.id
        try:
            await self.site.next_action(ep, action)  # type: ignore[arg-type]
        except (LoginExpired, SiteError, GatedError) as e:
            return await (on_error(e) if on_error is not None else self._site_error(e))
        if action == "watched" and known is not None and known.id is not None:
            await self.repo.mark_watched(known.id, synced=True)
        event(self.log, "home.queue_action", slug=item.slug, action=action)
        await self.refresh_home()
        return None

    # --- «добавь <аниме>»: put an anime into «На очереди» --------------------------------------------------------

    async def queue_add(
        self,
        query: str,
        chat_id: str = "",
        *,
        marked: bool = True,
        specific: bool = True,
        home_words: bool = False,
        number: int | None = None,
    ) -> Reply:
        """«добавь <аниме>» (chat, voice). The chat may be shared with an AI assistant, so what happens depends on what
        ``commands.parse_queue_add`` saw next to the title (the callers that are not the parser mean it: ``marked``
        and ``specific`` default to True):

        - an anime-specific marker («в «На очереди»», «аниме X», «в мои аниме», «в список просмотра», a slash): the
          full resolver, whatever words the title has (home words do not restrict it): alias cache, fuzzy match, LLM,
          the site's search, AniList; a decision adds, several candidates make the numbered list with «➕» buttons (its
          number adds, it does not play), nothing found answers «Не нашёл …»;
        - only a generic marker («в очередь», «на очередь», «to my queue»; it also fits «запиши меня в очередь к
          врачу»): :meth:`_queue_add_generic` — a title with a home word is added only when the local catalogue decides
          it; else the catalogue / alias cache add at once, else the site's search (with AniList) only ASKS (one hit)
          or offers buttons (several); nothing found is not ours. Never the resolver;
        - not marked (:meth:`_queue_add_unmarked`): cheap, and unable to add from a household text.

        ``number`` («добавь 2», «добавь второй»): item N of the pending numbered list, whatever that list was made
        for, when there is one that long; otherwise the number is a title like any other («добавь 86»)."""
        query = (query or "").strip()
        if not query:
            return Reply(True, t("queue_add.hint"), ok=False)
        if number is not None and (picked := await self._queue_add_pending(number, chat_id)) is not None:
            return picked
        if home_words and not specific:
            local = await self._resolve_local(query)  # no alias cache here: a learned alias is not a decision
            return await self.queue_add_slug(local.slug, local.title) if local else Reply(False, "")
        if not marked:
            return await self._queue_add_unmarked(query)
        if not specific:
            return await self._queue_add_generic(query)
        try:
            resolved = await self._resolve_anime(query, chat_id, intent="queue_add")
        except (LoginExpired, SiteError, GatedError) as e:
            return await self._queue_failure(e, "add", query)
        if isinstance(resolved, Reply):
            return resolved
        return await self.queue_add_slug(resolved.slug, resolved.title)

    async def _queue_add_pending(self, number: int, chat_id: str) -> Reply | None:
        """«добавь 2»: add item ``number`` of the pending numbered list (consumed); None when there is no such item."""
        pending = await self.repo.get_pending(chat_id, ttl_s=PENDING_TTL_S) if chat_id else None
        if pending is None or not 1 <= number <= len(pending[1]):
            return None
        item = pending[1][number - 1]
        await self.repo.clear_pending(chat_id)
        return await self.queue_add_slug(item["slug"], item.get("title"))

    async def _known_locally(self, query: str) -> Anime | None:
        """The anime ``query`` names with no network and no LLM: the catalogue (own and alternative titles) or an
        earlier learned decision (the alias cache; only read, never written here)."""
        local = await self._resolve_local(query)
        if local is None and (slug := await self.repo.get_alias(normalize_title(query))):
            local = await self.repo.get_anime(slug, with_episodes=False)
        return local

    async def _queue_add_unmarked(self, query: str) -> Reply:
        """«добавь X» with no queue marker. The text may be anything a conversational AI assistant would answer, so this is
        cheap and cannot add from a household text: a title the catalogue (or the alias cache) knows is added at once;
        otherwise exactly ONE quick search of jut.su — never the resolver (no LLM, no alias written), never AniList,
        never a pending list. One hit → «Добавить «X» в «На очереди»?» with a «➕ Добавить» button; none or several, or a
        site error → ``Reply(False, "")`` (the AI assistant gets the text); an expired login is still said."""
        local = await self._known_locally(query)
        if local is not None:
            return await self.queue_add_slug(local.slug, local.title)
        try:
            hits = await self.site.search(query)
        except LoginExpired as e:
            return await self._site_error(e)
        except (SiteError, GatedError) as e:
            self._record_error(e)
            return Reply(False, "")
        return await self._queue_ask(query, hits, several=False)

    async def _queue_add_generic(self, query: str) -> Reply:
        """«добавь X в очередь» / «запиши X в очередь» — a marker that also fits the home («в очередь к врачу»). The
        catalogue (own and alternative titles) or the alias cache add at once; otherwise the site's quick search with
        AniList as the translator (:meth:`_site_hits`) only asks: one hit → the «➕ Добавить» confirmation, several →
        «➕» buttons (no numbered list, nothing stored: a bare number does nothing); no hit or a site error → the AI
        assistant's text. Never the resolver (no LLM, no alias written); an expired login is still said."""
        local = await self._known_locally(query)
        if local is not None:
            return await self.queue_add_slug(local.slug, local.title)
        try:
            hits = await self._site_hits(query)
        except LoginExpired as e:
            return await self._site_error(e)
        except (SiteError, GatedError) as e:
            self._record_error(e)
            return Reply(False, "")
        return await self._queue_ask(query, hits, several=True)

    async def _queue_ask(self, query: str, hits: list[Anime], *, several: bool) -> Reply:
        """Nothing is added here: one hit → «Добавить «X» в «На очереди»?» + «➕ Добавить» (that hit, and only that one,
        is stored in the catalogue); several hits (``several=True``) → «➕ <title>» buttons; else ``Reply(False, "")``."""
        if len(hits) == 1:
            anime = hits[0]
            await self.repo.upsert_anime(anime)
            event(self.log, "queue_add.confirm", slug=anime.slug, query=query)
            return Reply(
                True,
                t("queue_add.confirm", title=anime.title),
                data={"list": True},  # from voice the question and its button go to the chat channels
                keyboard=lists.queue_confirm_keyboard(anime.slug),
            )
        if several and hits:
            keyboard = lists.queue_candidates_keyboard([{"slug": a.slug, "title": a.title} for a in hits])
            if keyboard:
                event(self.log, "queue_add.choose", query=query, hits=len(hits))
                return Reply(True, t("queue_add.which_buttons"), data={"list": True}, keyboard=keyboard)
        return Reply(False, "")

    async def queue_add_slug(self, slug: str, title: str | None = None) -> Reply:
        """Put ``slug`` into the account's «На очереди» the way the site does it: its anime page offers «Добавить в раздел
        «На очереди»» only for an anime the account has no record of (``Site.add_to_queue``). Already in the queue →
        say so (the site is not asked); added → the entry the site queued, read back from the front page; the site
        refuses → why, from what the library knows. Nothing here ever sends «Не показывать». ``title`` only words
        the failure texts."""
        if (login := self._login_reply()) is not None:
            return login
        try:
            await self.ensure_home()
            entry = self.library.queue_entry(slug)
            if entry is not None:
                return self._queue_present(entry)
            if await self.site.add_to_queue(slug) == "added":
                return await self._queue_added(slug)
            # the site has a record of it: the page may have had it all along (the first copy can be a minute old)
            await self.refresh_home()
            entry = self.library.queue_entry(slug)
            if entry is not None:
                return self._queue_present(entry)
            return await self._queue_known(slug)
        except (LoginExpired, SiteError, GatedError) as e:
            return await self._queue_failure(e, "add", await self._queue_title(slug, title), slug)

    def _login_reply(self) -> Reply | None:
        """The login message while the session is expired (nothing is asked of the site then), else None."""
        if not self.login_required:
            return None
        text = t("login.relogin_pending" if self.credentials_stored() else "login.expired")
        return Reply(True, text, ok=False, toast=text)

    async def _queue_title(self, slug: str, title: str | None) -> str:
        if title:
            return title
        local = await self.repo.get_anime(slug, with_episodes=False)
        return local.title if local else slug

    async def _queue_failure(self, e: Exception, what: str, title: str, slug: str = "") -> Reply:
        """A site error while adding (``what="add"``) or taking back (``"undo"``): the login path for an expired session,
        else a text of its own (the generic «попробую сам через 5 минут» is not true here); a ``ParseError`` (the
        button is there, the ids its script needs are not) says jut.su changed the page and logs an error."""
        if isinstance(e, LoginExpired):
            return await self._site_error(e)
        self._record_error(e)
        if isinstance(e, ParseError):
            event(self.log, f"queue_{what}.page_changed", level=logging.ERROR, slug=slug, error=repr(e))
            return Reply(True, t(f"queue_add.{what}_page_changed", title=title), ok=False)
        return Reply(True, t(f"queue_add.{what}_failed", title=title), ok=False)

    @staticmethod
    def _queue_present(entry: QueueItem) -> Reply:
        key = "queue_add.already_progress" if entry.progress_pct > 0 else "queue_add.already"
        return Reply(
            True,
            t(key, title=entry.title, episode=entry.episode_label, progress=entry.progress_pct),
            keyboard=lists.queue_entry_keyboard(entry.slug, entry.title, entry.episode_label),
            toast=t("queue_add.toast_already"),
        )

    async def _queue_added(self, slug: str) -> Reply:
        """The site said ok: read the front page back (it also pushes the new queue to the entities) and name the episode it queued."""
        reads = self._home_reads
        await self.refresh_home()
        entry = self.library.queue_entry(slug)
        if entry is None:  # the site's word against its own page: say so, never retry
            refreshed = self._home_reads != reads
            title = await self._queue_title(slug, None)
            event(self.log, "queue_add.not_on_home", level=logging.WARNING, slug=slug, refreshed=refreshed)
            key = "queue_add.not_on_home" if refreshed else "queue_add.unconfirmed"
            return Reply(True, t(key, title=title), ok=False, toast=t("queue_add.toast_unconfirmed"))
        event(self.log, "queue_add.added", slug=slug, path=entry.episode_path)
        return Reply(
            True,
            t("queue_add.added", title=entry.title, episode=entry.episode_label),
            keyboard=lists.queue_added_keyboard(slug),
            toast=t("queue_add.toast_added", title=entry.title),
        )

    async def _queue_known(self, slug: str) -> Reply:
        """The site has no button and the anime is not in «На очереди»: the account has a record of it. Say what the
        library knows — watched to the end (and whether new episodes will bring it back), or where to go on."""
        anime = await self._anime_now(slug)
        rows = (await self.repo.episodes_with_progress([slug])).get(slug, [])
        info = analyse(rows, self._live_episode_id(), self.library.queue_path(slug))
        done = info.total > 0 and info.watched >= info.total
        # the last listed episode is watched and only earlier ones are not (skipped fillers, test plays): caught up —
        # «Следующая: 1 серия» for a Ван Пис at 1173 of 1180 would be nonsense
        caught_up = not done and info.watched > 0 and info.current is None
        event(
            self.log,
            "queue_add.known",
            slug=slug,
            watched=info.watched,
            total=info.total,
            ongoing=anime.ongoing,
            caught_up=caught_up,
        )
        if done or caught_up:
            key = "queue_add.done" if done else "queue_add.caught_up"
            text = t(key, title=anime.title, watched=info.watched, total=info.total)
            text += t("queue_add.done_ongoing" if anime.ongoing else "queue_add.done_finished")
            return Reply(
                True, text, keyboard=lists.queue_start_keyboard(slug), toast=t("queue_add.toast_known")
            )
        nxt = info.current or next(  # nothing watched yet: the first episode
            (ep for ep, p in rows if ep.kind != "film" and not (p and p.watched)), None
        )
        if nxt is None:
            return Reply(
                True, t("queue_add.history_bare", title=anime.title), toast=t("queue_add.toast_known")
            )
        label = self.ep_label(nxt)
        key = "queue_add.history" if info.watched else "queue_add.history_new"
        play = {"title": anime.title, "episode_id": nxt.id, "episode_label": label}
        return Reply(
            True,
            t(key, title=anime.title, watched=info.watched, total=info.total, episode=label),
            keyboard=lists.play_keyboard([play], key="watching.btn"),
            toast=t("queue_add.toast_known"),
        )

    async def _anime_now(self, slug: str) -> Anime:
        """The anime page read right now, stored with its watched marks (``_load_anime`` may serve an hour-old copy;
        what «Убрать» and «уже досмотрено» say must not rest on that)."""
        fresh = await self.site.anime(slug)
        await self.repo.upsert_anime(fresh)
        fresh.ongoing = fresh.ongoing or bool(fresh.details and fresh.details.ongoing)
        return fresh

    async def _has_progress(self, slug: str) -> bool:
        """Any local progress row of the anime — a watched mark or a saved position, films included (the library's
        analysis leaves films out, and the site never flags a film button as watched)."""
        rows = (await self.repo.episodes_with_progress([slug])).get(slug, [])
        return any(p is not None and (p.watched or p.position_s > 0) for _ep, p in rows)

    async def _queue_add_callback(self, slug: str) -> Reply:
        """«➕ <title>» of the candidate list, «➕ Добавить» of the confirmation and «➕ Вернуть»: add that anime, the
        answer is a new message."""
        if not SLUG_RE.fullmatch(slug or ""):
            return Reply(True, t("library.expired"), ok=False, toast=t("library.expired"))
        reply = await self.queue_add_slug(slug)
        reply.toast = reply.toast or reply.text[:TOAST_MAX]
        return reply

    async def _queue_undo(self, slug: str) -> Reply:
        """«↩ Убрать» under «➕ Добавил …»: «Не показывать» on the entry, so the anime is as untouched as before. That
        action also drops an anime from the site's tracking of new episodes, so it is sent only while nothing was
        watched: the entry shows no progress, the freshly read anime page carries no watched mark and the library has
        no local progress row for the anime (films included). Anything else is refused (the list «что я смотрю» still
        has «скрыть»)."""
        if not SLUG_RE.fullmatch(slug or ""):
            return Reply(True, t("library.expired"), ok=False, toast=t("library.expired"))
        if (login := self._login_reply()) is not None:
            return login
        title = await self._queue_title(slug, None)
        try:
            reads = self._home_reads
            await self.refresh_home()  # the progress as it is now, not as it was when the message was sent
            if self._home_reads == reads:  # no fresh page: an old copy cannot vouch for «nothing watched»
                if (login := self._login_reply()) is not None:  # the refresh found the session expired
                    return login
                if self._site_anonymous():  # an anonymous front page is an expired session, not a dead site
                    login = await self._site_error(LoginExpired("anonymous front page"))
                    login.toast = login.text
                    return login
                text = t("queue_add.undo_failed", title=title)
                return Reply(True, text, ok=False, toast=text)
            entry = self.library.queue_entry(slug)
            if entry is None:
                return Reply(True, t("queue_add.undo_gone", title=title), toast=t("queue_add.toast_gone"))
            title = entry.title
            started = entry.progress_pct > 0 or entry.watched
            if not started:
                await self._anime_now(slug)
                started = await self._has_progress(slug)
            if started:
                event(self.log, "queue_add.undo_refused", level=logging.WARNING, slug=slug)
                return Reply(
                    True,
                    t("queue_add.undo_started", title=title),
                    ok=False,
                    toast=t("queue_add.toast_undo_refused"),
                )

            async def failed(e: Exception) -> Reply:
                return await self._queue_failure(e, "undo", title, slug)

            failure = await self.queue_action(entry, "dontshow", on_error=failed)
            if failure is None:
                event(self.log, "queue_add.undone", slug=slug)
                return Reply(
                    True,
                    t("queue_add.undone", title=title),
                    edit=True,  # the «➕ Добавил …» message turns into this one
                    keyboard=lists.queue_redo_keyboard(slug),
                    toast=t("queue_add.toast_undone"),
                )
        except (LoginExpired, SiteError, GatedError) as e:
            failure = await self._queue_failure(e, "undo", title, slug)
        failure.toast = failure.text
        return failure

    # --- library: episode lists, callbacks, sync -----------------------------------------------------------------

    async def episodes(self, query: str | None, chat_id: str) -> Reply:
        """«серии <аниме>» / «серии»: season buttons, or the episode page when there is a single group."""
        try:
            if query:
                resolved = await self._resolve_anime(query, chat_id)
                if isinstance(resolved, Reply):
                    return resolved
                slug = resolved.slug
            else:
                last = await self._last_anime_obj()
                if last is None:
                    return Reply(True, t("library.no_anime"), ok=False)
                slug = last.slug
            anime = await self._load_anime(slug)
        except (LoginExpired, SiteError, GatedError) as e:
            return await self._site_error(e)
        return await self._library_view(anime.slug, anime.title, None, None, edit=False)

    async def _library_view(
        self,
        slug: str,
        title: str,
        group_key: str | None,
        page: int | None,
        *,
        edit: bool,
        groups_page: int = 0,
    ) -> Reply:
        """The keyboard message for an anime: group picker, or one page of a group's episodes."""
        groups = await self.library.groups(slug)
        if not groups:
            return Reply(True, t("library.no_episodes", title=title), ok=False, edit=edit)
        info = await self.library.analysis(slug)
        current_id = info.current.id if info.current else None
        if group_key is None and len(groups) > 1:
            text, keyboard = lists.group_picker(slug, title, groups, groups_page)
            return Reply(True, text, keyboard=keyboard, edit=edit, data={"list": True})
        group = next((g for g in groups if g.key == group_key), groups[0] if group_key is None else None)
        if group is None:
            return Reply(True, t("library.expired"), ok=False, edit=False)
        if page is None:
            page = lists.page_with(group, current_id)
        back = groups.index(group) // lists.GROUPS_PER_PAGE if len(groups) > 1 else None
        text, keyboard = lists.episodes_page(slug, title, group, current_id, page, back_page=back)
        return Reply(True, text, keyboard=keyboard, edit=edit, data={"list": True})

    async def callback(self, data: str, chat_id: str = "", message_id: str | int | None = None) -> Reply:
        """An inline-button press from a chat: ``lib:…`` pages edit the
        message the button sits on, ``play:<episode_id>`` starts the episode. ``handled=False`` = not our data."""
        cb = lists.parse_callback(data)
        if cb is None:
            return Reply(False, "")
        event(self.log, "callback", kind=cb.kind, slug=cb.slug, chat=_chat_tag(chat_id))
        if cb.kind == "noop":
            return Reply(True, "")
        if cb.kind == "play":
            reply = await self.play_episode(cb.episode_id, chat_id=chat_id)
            reply.toast = reply.data.get("toast") or reply.text
            return reply
        if cb.kind == "info":  # lib:i: / rec:info: — the details card
            return await self.anime_info(cb.slug)
        if cb.kind in ("lib_play", "lib_start"):
            return await self._details_play(cb.slug, from_start=cb.kind == "lib_start", chat_id=chat_id)
        if cb.kind.startswith("rec_"):
            return await self._recommend_callback(cb.kind, cb.slug, chat_id)
        if cb.kind in ("home_play", "home_watched", "home_hide", "home_add", "home_undo", "new_play"):
            return await self._home_callback(cb.kind, cb.slug, chat_id)
        if cb.kind.startswith("cat_"):
            return await self.catalog_callback(cb, chat_id)
        anime = await self.repo.get_anime(cb.slug, with_episodes=False)
        if anime is None:
            return Reply(True, t("library.expired"), ok=False, toast=t("library.expired"))
        if cb.kind == "groups":
            return await self._library_view(
                anime.slug, anime.title, None, None, edit=True, groups_page=cb.page
            )
        if cb.kind == "group":
            return await self._library_view(anime.slug, anime.title, cb.key, None, edit=True)
        return await self._library_view(anime.slug, anime.title, cb.key, cb.page, edit=True)

    async def _recommend_callback(self, kind: str, slug: str, chat_id: str) -> Reply:
        """Buttons of a recommendation message: ▶ episode 1, «скрыть», «ещё»."""
        if self.recs is None:
            return Reply(True, t("recommend.disabled"), ok=False, toast=t("recommend.disabled"))
        if kind == "rec_play":
            return await self.recs.play(slug, chat_id)
        if kind == "rec_hide":
            return await self.recs.hide(slug, chat_id)
        return await self.recs.more(chat_id)

    async def play_episode(
        self,
        episode_id: int,
        *,
        target: str | None = None,
        quality: int | None = None,
        chat_id: str = "",
        from_start: bool = False,
    ) -> Reply:
        """Play one episode by its local id (library buttons, the panel): an unfinished one resumes where it was,
        unless ``from_start`` (the details card's «С начала»)."""
        ep = await self.repo.get_episode(episode_id)
        if ep is None:
            return Reply(True, t("library.episode_missing"), ok=False)
        return await self._play_known(ep, target=target, quality=quality, from_start=from_start)

    # --- details card (chat «ℹ подробнее») ---------------------------------
    async def anime_info(self, slug: str) -> Reply:
        """«ℹ подробнее» (``lib:i:`` / ``cat:i:`` / ``rec:info:``): the details card as a new message — full titles,
        «★ 8.7 · 2024 · 24 серии · Онгоинг», genres, the site's description, where the account is — with «▶
        продолжить» / «⏮ с начала» / «☰ серии». The anime page is read when its facts are missing or a week old."""
        if not SLUG_RE.fullmatch(slug or ""):
            return Reply(True, t("library.expired"), ok=False, toast=t("library.expired"))
        try:
            anime = await self._load_anime(slug)
        except (LoginExpired, SiteError, GatedError) as e:
            reply = await self._site_error(e)
            reply.toast = reply.text
            return reply
        await self._refresh_details(anime.slug)
        view = await self.library.anime_view(anime.slug)
        if view is None:
            return Reply(True, t("library.expired"), ok=False, toast=t("library.expired"))
        event(self.log, "details.telegram", slug=anime.slug, has_description=bool(view.get("description")))
        return Reply(
            True,
            details_text(view),
            keyboard=lists.details_keyboard(anime.slug, view),
            data={"list": True},
        )

    async def _refresh_details(self, slug: str) -> bool:
        """Read the anime page once more when its facts block is missing or older than a week (also refreshes the
        episode list and the watched marks: it is the same page). False when nothing was read."""
        if self.login_required or not details_stale(await self.repo.get_details(slug), self._wall()):
            return False
        try:
            await self.library.sync_anime(self.site, slug)
            return True
        except (LoginExpired, SiteError, GatedError) as e:
            self._record_error(e)
            return False

    async def _details_play(self, slug: str, *, from_start: bool, chat_id: str) -> Reply:
        """The card's «▶ продолжить» (``play(slug)``: resume / next unwatched) and «⏮ с начала» (episode 1, 0:00)."""
        if not SLUG_RE.fullmatch(slug or ""):
            return Reply(True, t("library.expired"), ok=False, toast=t("library.expired"))
        if not from_start:
            reply: Reply = await self.play(slug, chat_id=chat_id)
        else:
            try:
                await self._load_anime(slug)
            except (LoginExpired, SiteError, GatedError) as e:
                reply = await self._site_error(e)
                reply.toast = reply.text
                return reply
            view = await self.library.anime_view(slug)
            first = (view or {}).get("first_episode_id")
            if not first:
                return Reply(True, t("library.episode_missing"), ok=False, toast=t("library.episode_missing"))
            reply = await self.play_episode(first, chat_id=chat_id, from_start=True)
        reply.toast = reply.data.get("toast") or reply.text
        return reply

    async def play_episode_path(
        self,
        path: str,
        *,
        target: str | None = None,
        quality: int | None = None,
        chat_id: str = "",
        from_start: bool = False,
    ) -> Reply:
        """Play the exact episode at ``path`` (``slug/season-3/episode-4.html``): a «На очереди» tile of the account's
        jut.su home, which may belong to an anime the catalogue has never seen. The anime page is read when needed
        (and once more when the episode is newer than the stored list); an unfinished episode resumes where the
        site (or this app) saved it."""
        path = path.strip().removeprefix("https://jut.su").lstrip("/")
        m = RE_EPISODE_PATH.match(path)
        if m is None:
            return Reply(True, t("library.episode_missing"), ok=False)
        if target is not None and target not in self.targets:
            return self._unknown_target(target)
        try:
            ep = await self.repo.get_episode_by_path(path)
            if ep is None:
                await self._load_anime(m.group("slug"))
                ep = await self.repo.get_episode_by_path(path)
            if ep is None:  # newer than the stored list: one fresh read of the anime page
                await self.repo.upsert_anime(await self.site.anime(m.group("slug")))
                ep = await self.repo.get_episode_by_path(path)
            if ep is None:  # still not listed (a fresh release): the path itself says what it is
                ep = Episode(
                    anime_slug=m.group("slug"),
                    number=int(m.group("number")),
                    path=path,
                    season=int(m.group("season")) if m.group("season") else None,
                    kind="film" if m.group("kind") == "film" else "episode",
                )
                await self.repo.upsert_episodes(ep.anime_slug, [ep])
        except (LoginExpired, SiteError, GatedError) as e:
            return await self._site_error(e)
        return await self._play_known(
            ep, target=target, quality=quality, site_resume=not from_start, from_start=from_start
        )

    async def _play_known(
        self,
        ep: Episode,
        *,
        target: str | None,
        quality: int | None,
        site_resume: bool = False,
        from_start: bool = False,
    ) -> Reply:
        if target is not None and target not in self.targets:
            return self._unknown_target(target)
        try:
            anime = await self._load_anime(ep.anime_slug)
            prog = await self.repo.get_progress(ep.id)
            start_s = 0
            if prog is not None and not prog.watched and prog.position_s > 0 and not from_start:
                start_s = resume_start(prog.position_s, prog.duration_s or ep.duration_s, self.rules)
            where = target or self._current_target() or self._last_target
            reply = await self._start(
                anime,
                ep,
                start_s,
                where,
                quality=quality,
                reply_key="play.episode",
                site_resume=site_resume,
                from_start=from_start,
            )
        except (LoginExpired, SiteError, GatedError) as e:
            return await self._site_error(e)
        if reply.ok:
            reply.data["toast"] = t("library.toast_play", episode=library_ep_label(ep))
        return reply

    async def library_anime(self, slug: str, group: str | None = None) -> dict[str, Any] | None:
        """Seasons/episodes with watched marks; a slug not stored yet is fetched once."""
        if not await self.repo.list_episodes(slug) and SLUG_RE.fullmatch(slug):
            try:
                await self._load_anime(slug)
            except (LoginExpired, SiteError, GatedError) as e:
                self._record_error(e)
        return await self.library.anime_view(slug, group=group)

    async def select_anime(self, slug: str, episode_path: str | None = None) -> dict[str, Any]:
        """Open ``slug`` in the panel's details card (push the ``selected_anime`` state); an empty slug closes it. ``episode_path`` (a «На очереди» / «Новые серии»
        tile) is the episode the card's «▶ Продолжить» plays. The slug is remembered across restarts and the state
        is re-pushed with the library states when its episodes change.

        The anime page is read (at most once) when the anime was never synced — watched marks, arc groups — or its
        facts block (description, genres, ongoing) is missing or a week old; a page read moments ago by
        ``library_anime`` counts."""
        slug = (slug or "").strip()
        if slug and not SLUG_RE.fullmatch(slug):
            return {"ok": False, "slug": slug, "error": "bad slug"}
        path = _episode_path_of(slug, episode_path)
        view = await self.library_anime(slug) if slug else None
        if slug and view is None:
            # the card is already open and waits for this slug in the sensor: tell it, or it loads forever (and the
            # card selected before is closed, so the library push does not put it back over the error)
            self._selected_slug = self._selected_path = None
            await self.repo.set_setting(SETTING_SELECTED, "")
            await self.repo.set_setting(SETTING_SELECTED_PATH, "")
            await self._push_payload_selected(selected_error_payload(slug, t("library.open_failed")))
            return {"ok": False, "slug": slug, "error": "unknown anime"}
        if view is not None and not self.login_required:
            details = await self.repo.get_details(slug)
            unsynced = slug not in await self.repo.get_sync_state()
            if unsynced and not details_stale(details, self._wall(), DETAILS_JUST_READ_S):
                await self.repo.mark_synced(slug)  # library_anime just read the page: marks and facts are in
            elif unsynced or details_stale(details, self._wall()):
                try:
                    await self.library.sync_anime(self.site, slug)
                except (LoginExpired, SiteError, GatedError) as e:
                    self._record_error(e)
            view = await self.library.anime_view(slug) or view
        self._selected_slug = slug or None
        self._selected_path = path
        await self.repo.set_setting(SETTING_SELECTED, slug)
        await self.repo.set_setting(SETTING_SELECTED_PATH, path or "")
        event(self.log, "library.select", slug=slug or "-", path=path or "-")
        await self._push_selected(await self._with_resume(view))
        return {"ok": True, "slug": slug}

    async def _with_resume(self, view: dict[str, Any] | None) -> dict[str, Any] | None:
        """``view`` + ``resume``: what the card's «▶ Продолжить» plays — the tile's exact episode
        (``{episode_path, episode_label}``), else the anime's current episode (``{episode_id, episode_label}``),
        else ``None`` (never started: the button starts it)."""
        if view is None:
            return None
        resume: dict[str, Any] | None = None
        path = (
            self._selected_path if self._selected_path and view.get("slug") == self._selected_slug else None
        )
        if path:
            label = next(
                (
                    i.episode_label
                    for i in (*self._home.queue, *self._home.new_episodes)
                    if i.episode_path == path
                ),
                None,
            )
            if label is None and (ep := await self.repo.get_episode_by_path(path)) is not None:
                label = library_ep_label(ep)
            resume = {"episode_path": path, "episode_label": label or ""}
        elif view.get("current"):
            cur = view["current"]
            resume = {"episode_id": cur.get("episode_id"), "episode_label": cur.get("episode_label") or ""}
        return {**view, "resume": resume}

    async def _push_selected(self, view: dict[str, Any] | None, *, force: bool = True) -> None:
        await self._push_payload_selected(selected_payload(view), force=force)

    async def _push_payload_selected(self, payload: dict[str, Any], *, force: bool = True) -> None:
        digest = hashlib.sha1(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        if not force and digest == self._selected_digest:
            return
        try:
            await asyncio.wait_for(
                self.notifier.push_state(
                    await self.with_https_images({"entities": {"selected_anime": payload}})
                ),
                PUSH_STATE_TIMEOUT_S,
            )
            self._selected_digest = digest
        except Exception as e:  # noqa: BLE001 - the push is an extra: the next library push retries
            event(self.log, "push_selected.failed", level=logging.WARNING, error=repr(e))

    async def sync_anime(self, query: str) -> Reply:
        """Re-read the anime page with the account's session and mirror its watched marks."""
        if self.login_required:
            return Reply(True, t("sync.login"), ok=False)
        local = await self._resolve_local(query)
        slug = local.slug if local else (query if SLUG_RE.fullmatch(query or "") else "")
        if not slug:
            return Reply(True, t("error.not_found", query=query), ok=False)
        try:
            result = await self.library.sync_anime(self.site, slug)
        except (LoginExpired, SiteError) as e:
            return await self._site_error(e)
        anime = await self.repo.get_anime(slug, with_episodes=False)
        await self.push_state()
        return Reply(
            True,
            t("sync.one", title=anime.title if anime else slug, watched=result.watched, total=result.total,
              marked=result.marked),
            data={"synced": [_sync_view(result)]},
        )  # fmt: skip

    async def sync_library(self, *, max_anime: int | None = None) -> Reply:
        """The daily sync: refresh the "my anime" marks, then re-read up to ``[library] max_per_run`` anime pages
        (followed first, then recently played, then the rest) at the site client's request rate."""
        if self.login_required:
            return Reply(True, t("sync.login"), ok=False)
        cfg = self.cfg.library
        results: list[SyncResult] = []
        try:
            await self.library.refresh_mylist(self.site, cfg.mylist_pages)
        except LoginExpired as e:
            return await self._site_error(e)
        except SiteError as e:
            self._record_error(e)
        for slug in await self.library.sync_candidates(cfg.max_per_run if max_anime is None else max_anime):
            try:
                results.append(await self.library.sync_anime(self.site, slug))
            except LoginExpired as e:
                return await self._site_error(e)
            except SiteError as e:
                self._record_error(e)
                results.append(SyncResult(slug, ok=False, error=str(e)))
        await self.repo.set_setting(SETTING_LAST_SYNC, self._wall().astimezone().date().isoformat())
        await self.push_state()
        marked = sum(r.marked for r in results)
        done = [r for r in results if r.ok]
        if not results:
            return Reply(True, t("sync.nothing"), data={"synced": []})
        return Reply(
            True,
            t("sync.all", count=len(done), marked=marked),
            data={"synced": [_sync_view(r) for r in results]},
        )

    async def library_sync_due(self) -> bool:
        """True once per local day, from ``[library] sync_time`` on (a late service start catches up)."""
        if self.login_required:
            return False
        now = self._wall().astimezone()
        if now.strftime("%H:%M") < self.cfg.library.sync_time:
            return False
        return await self.repo.get_setting(SETTING_LAST_SYNC) != now.date().isoformat()

    async def new_episodes(self, chat_id: str) -> Reply:
        """«новые серии»: the «Новые серии» block of the account's jut.su home; without it (site down, anonymous) the
        episodes of the followed anime this app already announced."""
        await self.ensure_home()
        fresh = await self.library.new_episode_items(NEW_EPISODES_LIMIT)
        if fresh:
            lines = [
                t("new.item_site", n=i, title=it["title"], episode=it["episode_label"])
                + lists.rating_suffix(it)
                for i, it in enumerate(fresh, 1)
            ]
            await self._set_pending(
                chat_id,
                [
                    {
                        "slug": it["slug"],
                        "title": it["title"],
                        "season": None,
                        "episode": None,
                        "episode_path": it["episode_path"],
                    }
                    for it in fresh
                ],
            )
            return Reply(
                True,
                t("new.header") + "  ".join(lines) + t("new.footer"),
                data={"list": True},
                keyboard=lists.new_keyboard(fresh),
            )
        rows = await self.repo.new_episodes(limit=10)
        if not rows:
            return Reply(True, t("new.empty"))
        lines = [
            t("new.item", n=i, title=a.title, episode=self.ep_label(ep), when=(ep.published_at or sent)[:10])
            for i, (a, ep, sent) in enumerate(rows, 1)
        ]
        await self._set_pending(chat_id, [self._pending_item(a, ep) for a, ep, _ in rows])
        return Reply(True, t("new.header") + "  ".join(lines) + t("new.footer"), data={"list": True})

    async def search(self, query: str, chat_id: str) -> Reply:
        try:
            results = await self.site.search(query)
        except (LoginExpired, SiteError) as e:
            return await self._site_error(e)
        for a in results:
            await self.repo.upsert_anime(a)
        if not results:
            return Reply(True, t("search.empty", query=query), ok=False, data={"not_found": True})
        lines = []
        metas = await self.repo.get_metas([a.slug for a in results])
        for i, a in enumerate(results, 1):
            count = a.episode_count or len(a.episodes()) or None
            key = "search.item" if count else "search.item_nocount"
            meta = metas.get(a.slug)
            lines.append(
                t(key, n=i, title=a.title, count=count)
                + lists.rating_suffix({"rating": meta and meta.rating})
            )
        await self._set_pending(chat_id, [self._pending_item(a, None) for a in results])
        items = [
            {
                "slug": a.slug,
                "title": a.title,
                "episode_count": a.episode_count,
                "rating": (metas[a.slug].rating if a.slug in metas else None),
            }
            for a in results
        ]
        return Reply(
            True,
            t("search.header") + "  ".join(lines) + t("search.footer"),
            data={"list": True, "items": items},
        )

    async def pick(self, number: int, chat_id: str, *, force_play: bool = False) -> Reply:
        """A number from the pending list does what the list was made for (plays; adds after «добавь …»); a play verb
        («смотри 2», «включи 2») plays it whatever the list was."""
        pending = await self.repo.get_pending(chat_id, ttl_s=PENDING_TTL_S)
        if pending is None:
            return Reply(True, t("pick.expired"), ok=False)
        kind, items = pending
        if force_play:
            kind = "pick"
        if not 1 <= number <= len(items):
            return Reply(True, t("pick.bad_number", number=number), ok=False)
        item = items[number - 1]
        await self.repo.clear_pending(chat_id)
        if kind == "queue_add":  # the list came from «добавь <аниме>»: the number adds, it does not play
            return await self.queue_add_slug(item["slug"])
        if item.get("episode_path"):  # a queue / new-episode entry: that exact episode
            return await self.play_episode_path(item["episode_path"], target=item.get("target"))
        return await self.play(
            item["slug"], item.get("season"), item.get("episode"), target=item.get("target")
        )

    async def login(self) -> Reply:
        """«залогинь» in a chat: log in again with the stored credentials."""
        return await self.relogin()

    async def relogin(self) -> Reply:
        """Log in now with the stored credentials, ignoring the backoff (the «Log in again» button)."""
        if not self.credentials_stored():
            return Reply(True, t("login.no_credentials"), ok=False)
        async with self._relogin_lock:
            self._relogin.next_attempt_at = 0.0
            ok = await self._relogin_locked()
        if ok:
            await self.check_login()  # leaves the login-required mode and pushes the state
        else:
            await self.push_state()
        return Reply(True, t("login.relogin_ok" if ok else "login.relogin_now_failed"), ok=ok)

    # --- status -------------------------------------------------------------------------------------------

    async def status(self) -> dict[str, Any]:
        s = self.tracker.session
        session = await self._session_view(s) if s else None
        cont = self._cont_with_session(
            [await self._continue_item(it) for it in await self.repo.continue_watching(limit=6)],
            s,
            session or {},
        )
        new = [
            {"title": a.title, "slug": a.slug, "episode": ep.number, "season": ep.season,
             "episode_label": self.ep_label(ep), "published_at": ep.published_at or sent}
            for a, ep, sent in await self.repo.new_episodes(limit=10)
        ]  # fmt: skip
        following = []
        for f in await self.repo.list_follows():
            a = await self.repo.get_anime(f.anime_slug, with_episodes=False)
            following.append(
                {"slug": f.anime_slug, "title": a.title if a else f.anime_slug, "since": f.since}
            )
        return {
            "login": {"ok": not self.login_required, "checked_at": self.login_checked_at},
            "tv": {"target": self._current_target() or self._last_target, "state": self._tv_state()},
            "session": session,
            "continue": cont,
            "new_episodes": new,
            "following": following,
            "settings": await self.settings(),
        }

    async def status_reply(self) -> Reply:
        s = self.tracker.session
        st = await self.status()
        login = t("status.login_expired") if self.login_required else t("status.login_ok")
        if s and s.state in (State.PLAYING, State.PAUSED):
            what = await self._what(s.episode)
            tv = t("status.tv_playing" if s.state is State.PLAYING else "status.tv_paused", what=what)
        elif s and s.state is State.COUNTDOWN:
            tv = t("status.tv_countdown")
        else:
            tv = t("status.tv_idle")
        last = t("status.last_none")
        if st["continue"]:
            c = st["continue"][0]
            last = t("status.last", title=c["title"], episode=c["episode_label"])
        return Reply(True, t("status.line", login=login, tv=tv, last=last), data={"status": st})

    async def login_status(self) -> dict[str, Any]:
        ok = await self.check_login()
        return {
            "ok": True,
            "logged_in": ok,
            "login_hash_present": ok,
            "checked_at": self.login_checked_at,
            "auto": self.credentials_stored(),
        }

    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "version": __version__,
            "uptime_s": int(self._clock() - self.started_at),
            "last_error": self.last_error,
            "login_required": self.login_required,
            "state": str(self.tracker.state),
            "credentials_stored": self.credentials_stored(),
            "relogin_failures": self._relogin.failures,
        }

    # --- login mode -----------------------------------------------------------------------------------------

    async def check_login(self) -> bool:
        """Live session check; with stored credentials an anonymous session is renewed here (backoff applies)."""
        try:
            ok = await self.site.check_login()
        except SiteError as e:
            self._record_error(e)
            return not self.login_required
        told = self._relogin.notified  # told about the failures -> also told about the recovery
        if not ok and self.credentials_stored():
            ok = await self._try_relogin()
        self.login_checked_at = self._wall().isoformat(timespec="seconds")
        self.login_ok = ok
        if ok and self.login_required:
            self.login_required = False
            event(self.log, "login.restored", auto=self.credentials_stored())
            if told or not self.credentials_stored():
                await self._tell("login", t("login.restored"))
            await self.push_state()
        elif not ok and not self.login_required:
            await self._enter_login_required()
        return ok

    def needs_login_check(self) -> bool:
        """Expiry pre-emption for the heartbeat: the last page fetch was anonymous and we can re-login."""
        return self.credentials_stored() and self._site_anonymous()

    def _site_anonymous(self) -> bool:
        probe = getattr(self.site, "last_fetch_anonymous", None)
        return bool(probe()) if callable(probe) else False

    async def _enter_login_required(self) -> None:
        if self.login_required:
            return
        if self.credentials_stored() and await self._try_relogin():
            return  # renewed silently; the caller retries or continues
        self.login_required = True
        self.login_ok = False
        event(self.log, "login.expired", level=logging.WARNING, auto=self.credentials_stored())
        if not self.credentials_stored():  # no credentials: the user has to log in again in the integration
            await self._tell("login", t("login.expired"))
        await self.push_state()

    async def _auth_failed(self) -> None:
        """The site rejected the stored credentials: tell the integration (it asks the user to log in again)."""
        hook = self.on_auth_failed
        if hook is None:
            return
        try:
            result = hook()
            if inspect.isawaitable(result):
                await result
        except Exception as e:  # noqa: BLE001 - the hook must not break the login attempt
            event(self.log, "login.auth_hook_failed", level=logging.WARNING, error=repr(e))

    async def _try_relogin(self) -> bool:
        """One programmatic login attempt if the backoff allows it; one message after 3 failures in a row."""
        async with self._relogin_lock:
            return await self._relogin_locked()

    async def _relogin_locked(self) -> bool:
        now = self._clock()
        if not self._relogin.ready(now):
            return False
        creds = await self._load_credentials()
        if creds is None:
            self._credentials_masked = None
            return False
        try:
            await self.site.login(creds.login, creds.password)
        except (AuthFailed, SiteError) as e:
            if isinstance(e, AuthFailed):
                await self._auth_failed()
            error = f"{type(e).__name__}: {e}"
            notify = self._relogin.record_failure(now, error)
            event(
                self.log,
                "relogin.failed",
                level=logging.WARNING,
                login=creds.masked,
                failures=self._relogin.failures,
                retry_in_s=int(self._relogin.delay_s()),
                error=error,
            )
            if notify:
                await self._tell("login", t("login.relogin_failed"))
            return False
        self._relogin.record_success()
        event(self.log, "relogin", result="ok", login=creds.masked)
        return True

    # --- credentials ------------------------------------------------------------------------------------------

    def credentials_stored(self) -> bool:
        return self._credentials_masked is not None

    def credentials_status(self) -> dict[str, Any]:
        return {"ok": True, **self._credentials_data()}

    def _credentials_data(self) -> dict[str, Any]:
        return {"stored": self.credentials_stored(), "login_masked": self._credentials_masked or ""}

    async def _refresh_credentials(self) -> Credentials | None:
        creds = await self._load_credentials()
        self._credentials_masked = creds.masked if creds else None
        return creds

    async def _load_credentials(self) -> Credentials | None:
        if self.credentials is None:
            return None
        try:
            return await self.credentials.load()
        except Exception as e:  # noqa: BLE001 - a broken store must not take the service down
            event(self.log, "credentials.load_failed", level=logging.WARNING, error=repr(e))
            return None

    async def _site_error(self, e: Exception) -> Reply:
        self._record_error(e)
        if isinstance(e, LoginExpired):
            await self._enter_login_required()
            if not self.login_required:
                return Reply(True, t("login.relogin_retry"), ok=False)
            key = "login.relogin_pending" if self.credentials_stored() else "login.expired"
            return Reply(True, t(key), ok=False)
        if isinstance(e, GatedError):
            return Reply(True, t("error.gated"), ok=False)
        return Reply(True, t("error.site_down"), ok=False)

    def _record_error(self, e: Exception) -> None:
        self.last_error = f"{type(e).__name__}: {e}"
        event(self.log, "error", level=logging.WARNING, error=self.last_error)

    # --- internals: resolving ---------------------------------------------------------------------------------

    async def _resolve_anime(self, query: str, chat_id: str, *, intent: str = "pick") -> Anime | Reply:
        """Catalogue entry for a spoken/typed title: alias cache, fuzzy match, LLM choice, the site's search
        (:class:`jutsu_tv.core.resolve.TitleResolver`); several plausible entries → the numbered list. ``intent`` is
        what a number picked from that list does: ``"pick"`` plays it, ``"queue_add"`` («добавь <аниме>») adds it
        to «На очереди» (and the list comes with one «➕ <title>» button per candidate)."""
        query = (query or "").strip()
        if not query:
            return Reply(True, t("error.not_found", query=query), ok=False, data={"not_found": True})
        res = await self.resolver.resolve(query, search=self._site_candidates)
        if res.slug is not None:
            anime = next((a for a in res.candidates if a.slug == res.slug), None)
            return (
                anime
                or await self.repo.get_anime(res.slug, with_episodes=False)
                or await self.site.anime(res.slug)
            )
        if not res.candidates:
            return Reply(True, t("error.not_found", query=query), ok=False, data={"not_found": True})
        pending = [self._pending_item(a, None) for a in res.candidates]
        await self._set_pending(chat_id, pending, kind=intent)
        items = "  ".join(t("search.which_item", n=i, title=a.title) for i, a in enumerate(res.candidates, 1))
        if intent == "queue_add":
            return Reply(
                True,
                t("queue_add.which", items=items),
                data={"list": True},
                keyboard=lists.queue_candidates_keyboard(pending),
            )
        return Reply(True, t("search.which", items=items), data={"list": True})

    async def _site_hits(self, query: str) -> list[Anime]:
        """What the site knows under ``query``: the slug of a deep link, else its quick search, else AniList as
        the translator for English titles and fan names. Reads only: nothing is written to the catalogue."""
        if SLUG_RE.fullmatch(query):  # the panel and deep links pass the slug itself
            try:
                anime = await self.site.anime(query)
            except SiteError:
                anime = None
            if anime is not None:
                return [anime]
        results = await self.site.search(query)
        if not results and self.alt_search is not None:
            results = await self.alt_search(query)  # an English title / a fan name: only AniList knows it
        return results

    async def _site_candidates(self, query: str) -> list[Anime]:
        """The resolver's last resort: :meth:`_site_hits`, kept in the DB."""
        results = await self._site_hits(query)
        for a in results:
            await self.repo.upsert_anime(a)
        return results

    async def resolve(self, query: str, *, use_cache: bool = True) -> Reply:
        """Debug view of the title resolution: same pipeline as a command, nothing is played."""
        try:
            res = await self.resolver.resolve(query, search=self._site_candidates, use_cache=use_cache)
        except (LoginExpired, SiteError) as e:
            return await self._site_error(e)
        return Reply(True, "", data=res.as_dict())

    async def _resolve_local(self, query: str, *, alt_titles: bool = True) -> Anime | None:
        """The catalogue entry ``query`` strongly names, no network and no LLM. ``alt_titles=False`` looks at the anime's
        own titles only (what a bare word without a command word is decided on: «reborn» must not start an anime
        whose AniList synonym it is)."""
        catalogue = await self.repo.list_anime(alt_titles=alt_titles)
        for a in catalogue:
            if a.slug == query:
                return a
        return self._strong(self.match(query, catalogue)) if catalogue else None

    @staticmethod
    def _strong(matches: list[Any]) -> Anime | None:
        if not matches:
            return None
        best = matches[0]
        runner = matches[1].score if len(matches) > 1 else 0.0
        if best.score >= STRONG_SCORE and best.score - runner >= STRONG_GAP:
            return best.anime
        if best.score >= 0.99:
            return best.anime
        return None

    async def _load_anime(self, slug: str) -> Anime:
        """Catalogue entry with episodes; refreshed from the site when missing or older than CATALOG_TTL_S."""
        local = await self.repo.get_anime(slug)
        if local and local.episodes() and not self._stale(local.updated_at):
            return local
        try:
            fresh = await self.site.anime(slug)
        except LoginExpired, SiteError:
            if local and local.episodes():
                return local
            raise
        await self.repo.upsert_anime(fresh)
        return await self.repo.get_anime(slug) or fresh

    def _stale(self, updated_at: str | None) -> bool:
        if not updated_at:
            return True
        try:
            age = (self._wall() - datetime.fromisoformat(updated_at)).total_seconds()
        except ValueError:
            return True
        return age > CATALOG_TTL_S

    async def _resume_point(self, anime: Anime) -> tuple[Episode, int]:
        """The episode «продолжи» / ▶ / «смотри <аниме>» starts and the position: the library's *current* episode,
        the one the panel, the lists and the details card show (``library.analyse``).

        A position saved here less than 10 min ago is taken as it is (no site request). Otherwise the anime page is
        read for the account's watched marks first (they are mirrored into ``progress``), then the same rule decides:
        the unfinished episode of the newest activity, else the first unwatched one after the last watched; a never
        started anime starts at its first episode, a finished one at its last. The position is the app's own; the
        callers pass ``site_resume=True`` so ``_start`` takes the site's when the app has none.

        The catalogue copy of an anime carries no watched marks, so deciding from it would always give the first
        episode: the anime page's marks are mirrored first.
        """
        local = await self.repo.last_progress(anime.slug)
        if (
            local
            and not local.watched
            and local.position_s > 0
            and not self._stale_progress(local.updated_at)
        ):
            ep = await self.repo.get_episode(local.episode_id)
            if ep is not None:
                return ep, resume_start(local.position_s, local.duration_s or ep.duration_s, self.rules)
        await self.library.sync_anime(self.site, anime.slug)
        rows = (await self.repo.episodes_with_progress([anime.slug])).get(anime.slug, [])
        info = analyse(rows, self._live_episode_id(), self.library.queue_path(anime.slug))
        current, prog = info.current, info.current_progress
        if current is None:  # never started, or everything is watched
            listed = [e for e, _ in rows if e.kind != "film"] or [e for e, _ in rows]
            if not listed:
                raise SiteError(f"anime {anime.slug!r}: no episodes")
            current, prog = (listed[-1] if info.watched else listed[0]), None
        start_s = 0
        if prog is not None and not prog.watched and prog.position_s > 0:
            start_s = resume_start(prog.position_s, prog.duration_s or current.duration_s, self.rules)
        return current, start_s

    async def _remember_site_ids(self, ep: Episode) -> None:
        """Persist the site's player ids (filled in by the adapter when it fetched the episode page)."""
        if ep.id is not None and (ep.pview_id is not None or ep.category is not None):
            await self.repo.set_episode_site_ids(ep.id, ep.pview_id, ep.category)

    def _stale_progress(self, updated_at: str) -> bool:
        try:
            return (self._wall() - datetime.fromisoformat(updated_at)).total_seconds() > 600
        except ValueError:
            return True

    async def _last_anime_obj(self) -> Anime | None:
        slug = self._last_anime
        if slug is None:
            items = await self.repo.continue_watching(limit=1)
            slug = items[0].anime.slug if items else None
        if slug is None:
            return None
        return await self._load_anime(slug)

    async def _current_episode(self) -> Episode | None:
        s = self.tracker.session
        if s is not None:
            return s.episode
        row = await self.repo.last_session()
        if row is not None:
            return await self.repo.get_episode(row.episode_id)
        anime = await self._last_anime_obj()
        if anime is None:
            return None
        ep, _ = await self._resume_point(anime)
        return ep

    def _current_target(self) -> str | None:
        s = self.tracker.session
        return s.target if s and (s.active or s.state is State.COUNTDOWN) else None

    # --- internals: starting playback -------------------------------------------------------------------------

    async def _quality_for(self, slug: str | None, requested: int | None) -> int:
        if requested:
            return requested
        if slug:
            per_anime = await self.repo.get_setting(SETTING_QUALITY + slug)
            if per_anime:
                return int(per_anime)
        glob = await self.repo.get_setting(SETTING_QUALITY + "*")
        return int(glob) if glob else self.cfg.jutsu.default_quality

    @staticmethod
    def pick_source(sources: list[Source], wanted: int) -> Source | None:
        """Highest quality ≤ wanted, else the highest available (fallback down the list)."""
        if not sources:
            return None
        ordered = sorted(sources, key=lambda s: s.quality, reverse=True)
        for s in ordered:
            if s.quality <= wanted:
                return s
        return ordered[0]

    async def _start(
        self,
        anime: Anime,
        ep: Episode,
        start_s: int,
        target_name: str,
        *,
        quality: int | None = None,
        reply_key: str = "play.started",
        site_resume: bool = False,
        from_start: bool = False,
    ) -> Reply:
        target = self.targets.get(target_name)
        if target is None:
            return self._unknown_target(target_name)
        cur = self.tracker.session
        if (
            cur is not None
            and self.tracker.is_active()
            and cur.episode.id == ep.id
            and cur.target == target_name
            and (quality is None or quality == cur.quality)
            and (
                cur.state in (State.PREPARING, State.OPENING)
                or (cur.state is State.PLAYING and self._clock() - cur.started_at < 90)
            )
        ):
            # a double tap / queued duplicate must not restart the episode that is already starting
            self.log.info(
                "event=play.duplicate_ignored slug=%s episode=%s state=%s",
                ep.anime_slug,
                ep.id,
                cur.state.value,
            )
            return Reply(True, t("play.already"), ok=True)
        if target.app is not None and reply_key != "quality.changed":
            in_app = await self._start_in_app(
                anime, ep, target_name, target.app, target, from_start=from_start
            )
            if in_app is not None:
                return in_app
        wanted = await self._quality_for(anime.slug, quality)
        if ep.id is None:
            await self.repo.upsert_episodes(anime.slug, [ep])
        sources = [replace(s, episode_id=ep.id) for s in await self.site.sources(ep)]
        await self._remember_site_ids(
            ep
        )  # sources() fetched the episode page: pview_id/category are known now
        if site_resume and not start_s and ep.resume_s:  # the episode page carries the site's saved position
            start_s = resume_start(ep.resume_s, ep.duration_s, self.rules)
        source = self.pick_source(sources, wanted)
        if source is None:
            return Reply(True, t("error.no_sources"), ok=False)
        await self.repo.cache_sources(sources)
        url, tokens = self._stream_for(ep, source, wanted)
        self._register_artwork(anime)

        previous = self.tracker.session
        replaced = previous.episode if previous and self.tracker.is_active() else None
        session = await self.tracker.play(
            ep,
            target,
            url,
            start_s=start_s,
            quality=source.quality,
            tokens=tokens,
            display_title=f"{anime.title} — {self.ep_label(ep)}",
            poster_url=poster_url(self.cfg.service.public_url, ep.anime_slug) if anime.poster_url else None,
        )
        self._last_anime, self._last_target = anime.slug, target_name
        await self.repo.set_setting(SETTING_LAST_ANIME, anime.slug)
        await self.repo.set_setting(SETTING_LAST_TARGET, target_name)

        if session.state is not State.PLAYING:
            if session.fail_reason == "tv":
                return Reply(
                    True, t("error.tv_off"), ok=False, data={"episode": self._episode_view(anime, ep)}
                )
            return Reply(
                True, t("error.player_failed", quality=source.quality), ok=False,
                data={"episode": self._episode_view(anime, ep)},
            )  # fmt: skip
        text = self._started_text(anime, ep, session, reply_key)
        if replaced is not None and replaced.id != ep.id and reply_key == "play.started":
            old = await self.repo.get_anime(replaced.anime_slug, with_episodes=False)
            text = (
                t("play.replaced", old=old.title if old else replaced.anime_slug, new=anime.title)
                + " "
                + text
            )
        return Reply(
            True, text, data={"episode": self._episode_view(anime, ep), "session": session.snapshot()}
        )

    async def _start_in_app(
        self,
        anime: Anime,
        ep: Episode,
        target_name: str,
        app: AppLauncher,
        target: Target,
        *,
        from_start: bool = False,
    ) -> Reply | None:
        """Hand the episode to the Jutsu app on the TV (LG webOS) in place of a stream from Home Assistant.

        The app plays it with the account signed in on the TV, resumes from the site's saved position and writes the
        progress to jut.su itself, so no tracker session runs: a running one is stopped first (it saves its
        position), and the anime is re-read from the site once the app leaves the screen. ``start`` of the
        now-playing sensor says ``app`` meanwhile. None = the TV has no app or refused to launch it: the caller
        streams as usual (the TV is on by then). ``from_start`` with an app too old to start at 0:00 still plays in the
        app (a TV with the app never streams): it resumes, and the reply and ``start.from_start`` say so."""
        if ep.id is None:
            await self.repo.upsert_episodes(anime.slug, [ep])
        self._start_seq += 1
        info: dict[str, Any] = {
            "phase": "starting",
            "step": "tv",
            "slug": anime.slug,
            "anime": anime.title,
            "episode_id": ep.id,
            "episode_label": self.ep_label(ep),
            "target": target_name,
            "poster": self._image_urls(anime)["poster"],
            "since": self._wall().isoformat(timespec="seconds"),
        }
        self._start_info = info
        await self.push_state()
        if self.tracker.is_active():
            await self.tracker.stop()
        try:
            if target.preparer is not None:
                await target.preparer.prepare()
        except TargetError as e:
            event(self.log, "play.app_tv_off", level=logging.WARNING, target=target_name, error=str(e))
            failed = {k: v for k, v in info.items() if k != "step"}
            failed.update(
                phase="failed",
                error="tv",
                text=t("error.tv_off"),
                at=self._wall().isoformat(timespec="seconds"),
            )
            self._start_info = failed
            await self.push_state()
            await self._tell("playback_failed", t("notify.playback_failed", text=t("error.tv_off")))
            return Reply(True, t("error.tv_off"), ok=False, data={"episode": self._episode_view(anime, ep)})
        try:
            if not await app.installed():
                event(self.log, "play.app_absent", target=target_name)
                self._start_info = {"phase": ""}
                return None
            # a TV with the app plays in the app; one too old to start at 0:00 resumes where the site left off, and
            # the reply and ``start.from_start`` say so
            over = from_start and app.can_start_over()
            if from_start and not over:
                event(self.log, "play.app_cannot_start_over", target=target_name)
            await app.play(ep.path, slug=anime.slug, title=anime.title, from_start=over)
        except PlayerError as e:
            event(self.log, "play.app_failed", level=logging.WARNING, target=target_name, error=str(e))
            self._start_info = {"phase": ""}
            return None
        event(
            self.log, "play.app", slug=anime.slug, episode=ep.code, target=target_name, from_start=from_start
        )
        self._last_anime, self._last_target = anime.slug, target_name
        await self.repo.set_setting(SETTING_LAST_ANIME, anime.slug)
        await self.repo.set_setting(SETTING_LAST_TARGET, target_name)
        info = {k: v for k, v in info.items() if k != "step"}
        info.update(phase="app", via="app", at=self._wall().isoformat(timespec="seconds"))
        if from_start:
            info["from_start"] = "yes" if over else "not_supported"
        self._start_info = info
        await self.push_state()
        await self._tell(
            "playback_started",
            t(
                "notify.playback_started",
                title=anime.title,
                episode=self.ep_label(ep),
                target=self.target_phrase(target_name),
            ),
        )
        self._app_slugs.add(anime.slug)
        self._app_target, self._app_status, self._app_status_at = target_name, None, None
        self._watch_app(target_name, app)
        text = t(
            "play.app",
            title=anime.title,
            episode=self.ep_label(ep),
            target=self.target_phrase(target_name),
        )
        if from_start and not over:
            text += " " + t("play.app_no_start_over")
        return Reply(
            True,
            text,
            data={
                "episode": self._episode_view(anime, ep),
                "via": "app",
                "from_start": info.get("from_start"),
            },
        )

    def _watch_app(self, target_name: str, app: AppLauncher) -> None:
        """Follow the TV until the app leaves the screen (another app, the TV off), then re-read the site."""
        if self._app_watch is not None and not self._app_watch.done():
            self._app_watch.cancel()  # the newer start watches the same app; its slugs stay in ``_app_slugs``
        self._app_watch = asyncio.create_task(
            self._app_watch_run(target_name, app), name=f"app-watch:{target_name}"
        )
        self._background.add(self._app_watch)
        self._app_watch.add_done_callback(self._background.discard)

    async def _app_watch_run(self, target_name: str, app: AppLauncher) -> None:
        seq = self._start_seq
        began = self._clock()
        seen = False
        while self._clock() - began < APP_WATCH_MAX_S:
            await self._sleep(APP_POLL_S)
            try:
                front = await app.in_front()
            except Exception as e:  # noqa: BLE001 - Home Assistant busy: ask again on the next round
                event(self.log, "app.state_failed", level=logging.INFO, error=repr(e)[:200])
                continue
            if front:
                seen = True
                await self._read_app(app)
            elif seen or self._clock() - began >= APP_FRONT_WAIT_S:
                break
        event(self.log, "app.closed", target=target_name, seen=seen, after_s=int(self._clock() - began))
        ended = self._app_status is not None
        self._app_status = self._app_status_at = None
        if self._start_seq == seq and self._start_info.get("phase") == "app":
            self._start_info = {"phase": ""}
            ended = True
        if ended:
            await self.push_state()
        slugs, self._app_slugs = sorted(self._app_slugs), set()
        for slug in slugs:  # the app wrote the progress to jut.su: mirror it, then the front page's queue
            try:
                await self.sync_anime(slug)
            except Exception as e:  # noqa: BLE001 - the daily sync catches up
                event(self.log, "app.sync_failed", level=logging.WARNING, slug=slug, error=repr(e)[:200])
        try:
            await self.refresh_home()
        except Exception as e:  # noqa: BLE001 - cosmetic
            event(self.log, "home.refresh_failed", level=logging.WARNING, error=repr(e)[:200])

    async def _read_app(self, app: AppLauncher) -> None:
        """Ask the app what it plays and show it when that changed: another episode (its autoplay, «next episode»),
        a pause, a jump. A steady position is not pushed: the player entity runs it on from the last report."""
        try:
            status = await app.status()
        except Exception as e:  # noqa: BLE001 - the app's status is an extra: the watch goes on
            event(self.log, "app.status_failed", level=logging.INFO, error=repr(e)[:200])
            return
        if status is not None and status.slug:
            self._app_slugs.add(status.slug)  # an episode the app moved on to by itself is mirrored as well
        if not self._app_status_changed(status):
            return
        old = self._app_status
        if status is not None and (old is None or old.path != status.path):
            event(self.log, "app.episode", slug=status.slug, path=status.path, state=status.state)
        self._app_status, self._app_status_at = status, self._wall()
        await self.push_state()

    def _app_status_changed(self, status: AppStatus | None) -> bool:
        old, at = self._app_status, self._app_status_at
        if old is None or status is None or at is None:
            return (old is None) != (status is None)
        if (old.state, old.path, old.quality) != (status.state, status.path, status.quality):
            return True
        ran = (self._wall() - at).total_seconds() if old.state == "playing" else 0.0
        return (
            abs(status.position_s - (old.position_s + ran)) > APP_STATUS_DRIFT_S
            or abs(status.duration_s - old.duration_s) > 1
        )

    async def _app_view(self, status: AppStatus) -> dict[str, Any]:
        """The now-playing attributes of an episode the TV app plays (as :meth:`_session_view` for a stream)."""
        anime = await self.repo.get_anime(status.slug, with_episodes=False) if status.slug else None
        ep = await self.repo.get_episode_by_path(status.path) if status.path else None
        if ep is not None:
            label = self.ep_label(ep)
        elif status.episode is not None:
            label = self._label_numbers(status.season, status.episode)
        else:
            label = ""
        at = self._app_status_at or self._wall()
        return {
            "state": "paused" if status.state == "paused" else "playing",
            "slug": status.slug or (ep.anime_slug if ep else ""),
            "anime": (anime.title if anime else "") or status.anime_title or status.slug,
            "title": (anime.title if anime else "") or status.anime_title or status.slug,
            "episode_id": ep.id if ep else None,
            "season": ep.season if ep else status.season,
            "episode": ep.number if ep else status.episode,
            "episode_label": label,
            "episode_title": status.title or (ep.title if ep else "") or "",
            "target": self._app_target,
            "player": "app",
            "via": "app",
            "quality": status.quality,
            "position_s": int(status.position_s),
            "duration_s": int(status.duration_s),
            "progress_pct": round(status.position_s * 100 / status.duration_s) if status.duration_s else 0,
            "position_updated_at": at.isoformat(timespec="seconds"),
            **self._image_urls(anime),
        }

    def _stream_for(self, ep: Episode, source: Source, wanted: int) -> tuple[str, dict[str, Episode]]:
        """The URL the TV plays for ``source`` and the stream tokens it holds (pinned until the session ends).

        The jut.su links are signed and expire: the proxy entry carries a refresher that re-resolves the
        episode's sources on an upstream 403.
        """
        if self.cfg.playback.stream_mode != "proxy":
            return source.url, {}
        token = self.proxy.registry.register(
            source.url, self.site.stream_headers(), refresh=self._refresher(ep, wanted), pin=True
        )
        return stream_url(self.cfg.service.public_url, token), {token: ep}

    def _refresher(self, ep: Episode, wanted: int) -> Callable[[], Awaitable[str | None]]:
        async def refresh() -> str | None:
            try:
                sources = [replace(s, episode_id=ep.id) for s in await self.site.sources(ep)]
            except LoginExpired:
                await self._enter_login_required()
                return None
            except (SiteError, GatedError) as e:
                self._record_error(e)
                return None
            source = self.pick_source(sources, wanted)
            if source is None:
                return None
            await self.repo.cache_sources(sources)
            event(self.log, "stream.reresolved", slug=ep.anime_slug, episode=ep.code, quality=source.quality)
            return source.url

        return refresh

    def _release_tokens(self, session: Session, *, keep: set[int | None] = frozenset()) -> None:
        """Drop the session's stream pins except those of the episodes in ``keep`` (by local id)."""
        for token, ep in list(session.tokens.items()):
            if ep.id in keep:
                continue
            self.proxy.registry.release(token)
            del session.tokens[token]

    def _started_text(self, anime: Anime, ep: Episode, s: Session, key: str) -> str:
        label = self.ep_label(ep)
        pos = human_duration(s.start_s)
        resumed = s.start_s > 0 and s.seek_honoured
        if key == "play.switch":
            where = self.target_phrase(s.target)
            if s.start_s > 0 and not s.seek_honoured:
                return t("play.switch_no_seek", target=where, title=anime.title, episode=label)
            return t("play.switch", target=where, title=anime.title, episode=label, position=pos)
        if key == "quality.changed":
            return t("quality.changed", quality=s.quality)
        if key == "play.continue":
            k = "play.continue" if resumed else "play.continue_from_start"
            return t(k, title=anime.title, episode=label, position=pos)
        if key == "play.episode":
            k = "play.episode_resume" if resumed else "play.episode"
            return t(k, title=anime.title, episode=label, position=pos)
        k = "play.started" if resumed else "play.started_from_start"
        return t(k, title=anime.title, episode=label, position=pos, target=self.target_phrase(s.target))

    # --- TrackerHooks ------------------------------------------------------------------------------------------

    def autoplay_enabled(self) -> bool:
        return self._autoplay

    def skip_opening_enabled(self) -> bool:
        return self._skip_opening

    def skip_ending_enabled(self) -> bool:
        return self._skip_ending

    async def next_episode(self, ep: Episode) -> Episode | None:
        try:
            anime = await self._load_anime(ep.anime_slug)
        except (LoginExpired, SiteError) as e:
            self._record_error(e)
            anime = await self.repo.get_anime(ep.anime_slug)
            if anime is None:
                return None
        episodes = anime.episodes()
        for i, e in enumerate(episodes):
            if e.id == ep.id:
                return episodes[i + 1] if i + 1 < len(episodes) else None
        return None

    async def next_stream(self, session: Session, ep: Episode) -> NextStream | None:
        """Resolve the next episode's sources right now (signed links expire) and mint its stream token."""
        anime = await self.repo.get_anime(ep.anime_slug, with_episodes=False)
        slug = anime.slug if anime else ep.anime_slug
        wanted = await self._quality_for(slug, None)
        try:
            if ep.id is None:
                await self.repo.upsert_episodes(slug, [ep])
            sources = [replace(s, episode_id=ep.id) for s in await self.site.sources(ep)]
        except LoginExpired:
            await self._enter_login_required()
            return None
        except (SiteError, GatedError) as e:
            self._record_error(e)
            return None
        await self._remember_site_ids(ep)
        source = self.pick_source(sources, wanted)
        if source is None:
            return None
        await self.repo.cache_sources(sources)
        url, tokens = self._stream_for(ep, source, wanted)
        session.tokens.update(tokens)
        prog = await self.repo.get_progress(ep.id) if ep.id is not None else None
        duration = (prog.duration_s if prog else None) or ep.duration_s
        title = f"{anime.title if anime else slug} — {self.ep_label(ep)}"
        return NextStream(url, duration_s=duration, title=title, quality=source.quality)

    async def save_progress(self, ep: Episode, position_s: int, duration_s: int | None) -> None:
        await self.repo.set_progress(ep.id, position_s, duration_s)
        if duration_s:
            await self.repo.set_episode_duration(ep.id, duration_s)
        if self.login_required:
            return
        try:
            await self.site.save_position(ep, position_s, duration_s or 0)
            await self.repo.set_progress(ep.id, position_s, duration_s, synced=True)
        except LoginExpired:
            await self._enter_login_required()
        except SiteError as e:
            self._record_error(e)

    async def mark_watched(self, ep: Episode) -> None:
        await self.repo.mark_watched(ep.id)
        if self.login_required:
            return
        try:
            await self.site.mark_watched(ep)
            await self.repo.mark_watched(ep.id, synced=True)
        except LoginExpired:
            await self._enter_login_required()
        except SiteError as e:
            self._record_error(e)

    async def on_transition(self, session: Session, name: str) -> None:
        event(self.log, "session", state=str(session.state), transition=name, pos=session.position_s)
        await self._persist_session(session)
        await self._note_start(session, name)
        if name == "advanced":  # the TV moved on: the previous episode's stream is no longer needed
            self._release_tokens(session, keep={session.episode.id})
            if session.episode.anime_slug != self._last_anime:
                self._last_anime = session.episode.anime_slug
                await self.repo.set_setting(SETTING_LAST_ANIME, self._last_anime)
        elif session.state in (State.IDLE, State.FAILED):
            self._release_tokens(session)
        if name in ("ended_ask", "no_next") or (name == "countdown" and self.rules.countdown_s > 0):
            anime = await self.repo.get_anime(session.episode.anime_slug, with_episodes=False)
            title = anime.title if anime else session.episode.anime_slug
            if name == "no_next":
                if anime:
                    await self._auto_follow(anime)
                await self._tell("series_end", t("end.last", title=title))
            else:
                nxt = self.ep_label(session.next_episode) if session.next_episode else ""
                key = "end.countdown" if name == "countdown" else "end.ask"
                await self._tell("next_up", t(key, next=nxt, seconds=int(self.rules.countdown_s)))
        elif name == "failed":
            self.last_error = f"playback failed: {session.fail_reason}"
        if name in HOME_REFRESH_TRANSITIONS:
            self.schedule_home_refresh()  # the site moved the queue with the position it just got
        await self.push_state()

    async def start_request(self, request: Awaitable[Reply]) -> Reply:
        """Run a start asked by a service call (``play``, ``continue``: the panel, scripts, voice) and, when it was
        refused before the tracker began (the site is down, nothing found, no such episode, nothing to continue),
        say so in ``start`` of the now-playing sensor: ``failed`` with ``error`` = ``refused`` and the reply line.

        Those callers drop the reply (the panel does not wait for a service call), so the sensor is the only word a
        screen gets. A start the tracker gave up on is already there."""
        seq = self._start_seq
        reply = await request
        if not reply.ok and self._start_seq == seq and self._start_info.get("phase") != "starting":
            ep = reply.data.get("episode") if isinstance(reply.data, dict) else None
            info: dict[str, Any] = {
                "phase": "failed",
                "error": "refused",
                "text": reply.text,
                "at": self._wall().isoformat(timespec="seconds"),
            }
            if isinstance(ep, dict) and ep.get("slug"):
                info.update(
                    slug=ep["slug"],
                    anime=ep.get("title") or ep["slug"],
                    episode_id=ep.get("id"),
                    episode_label=ep.get("episode_label") or "",
                    poster=ep.get("poster"),
                )
            self._start_seq += 1
            self._start_info = info
            await self.push_state()
            await self._tell("playback_failed", t("notify.playback_failed", text=reply.text))
        return reply

    async def _note_start(self, session: Session, name: str) -> None:
        """Keep ``start`` of the now-playing sensor: what a screen shows between the press and the picture.

        ``phase`` = ``starting`` from PREPARING until the episode plays (``step`` = ``tv``: the TV is being woken,
        ``video``: the player opens the stream), ``failed`` after a start that did not make it (``error`` = the
        tracker's reason ``tv`` | ``player``, ``text`` = the line for the user, ``at`` = when), else ``""``.
        A failure stays until the next start: the panel decides how long it is news. Without it a press showed
        nothing for the 35 s the TV was waited for and nothing when it gave up."""
        if name in ("preparing", "failed"):
            self._start_seq += 1
        if name in ("preparing", "opening", "opening_alt"):
            if name == "preparing" or self._start_info.get("phase") != "starting":
                anime = await self.repo.get_anime(session.episode.anime_slug, with_episodes=False)
                self._start_info = {
                    "phase": "starting",
                    "slug": session.episode.anime_slug,
                    "anime": anime.title if anime else session.episode.anime_slug,
                    "episode_id": session.episode.id,
                    "episode_label": self.ep_label(session.episode),
                    "target": session.target,
                    "poster": self._image_urls(anime)["poster"],
                    "since": self._wall().isoformat(timespec="seconds"),
                }
            self._start_info["step"] = "tv" if name == "preparing" else "video"
        elif name == "failed":
            info = dict(self._start_info) if self._start_info.get("phase") == "starting" else {}
            info.pop("step", None)
            text = (
                t("error.tv_off")
                if session.fail_reason == "tv"
                else t("error.player_failed", quality=session.quality or self.cfg.jutsu.default_quality)
            )
            info.update(
                phase="failed",
                error=session.fail_reason or "",
                text=text,
                at=self._wall().isoformat(timespec="seconds"),
            )
            self._start_info = info
            await self._tell("playback_failed", t("notify.playback_failed", text=text))
        elif self._start_info.get("phase") == "starting":
            started = self._start_info
            self._start_info = {"phase": ""}  # it plays, or the start was called off
            if name == "playing":
                await self._tell(
                    "playback_started",
                    t(
                        "notify.playback_started",
                        title=started.get("anime") or started.get("slug") or "",
                        episode=started.get("episode_label") or "",
                        target=self.target_phrase(str(started.get("target") or session.target)),
                    ),
                )

    async def _tell(self, kind: str, text: str) -> None:
        """Send a notification; a failing channel must not break playback."""
        try:
            await self.notifier.send(text, kind=kind)
        except Exception as e:  # noqa: BLE001 - notifications are extras
            event(self.log, "notify.failed", level=logging.WARNING, kind=kind, error=repr(e)[:200])

    async def play_next(self, ep: Episode, target: str) -> None:
        anime = await self._load_anime(ep.anime_slug)
        reply = await self._start(anime, ep, 0, target, reply_key="play.episode")
        if not reply.ok:  # a start that worked is silent, like the TV-side playlist's `advanced`
            await self._tell("autoplay_failed", reply.text)

    # --- entity state push -------------------------------------------------------------------------------------------

    async def push_state(self) -> None:
        try:
            # the playback path: no extra database round trip, only what the background pushes already looked up
            state = await self.with_https_images(await self.ha_state(), lookup=False)
            await asyncio.wait_for(self.notifier.push_state(state), PUSH_STATE_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001 - a slow or failing push must not break playback
            event(self.log, "push_state.failed", level=logging.WARNING, error=repr(e))
        self._queue_library_push()

    async def restore_ui_state(self, reason: str = "") -> None:
        """Fill the on-demand states after a start: the catalogue filters (from memory or the stored copy, never a site
        request), the catalogue results and the search results for the last texts kept in the settings (the page cache
        answers), and the details card of the open anime. (The library rows, with the stored recommendations, are
        pushed by the background library push every ``push_state`` queues.) Every
        step stands alone: one failure does not stop the others. One ``ui.restore`` line says which steps ran. Runs in
        the background (``_spawn``)."""
        if self._restoring:
            return
        steps: list[tuple[str, Callable[[], Awaitable[bool]]]] = [
            ("catalog_filters", self.restore_catalog_filters),
            ("catalog_results", lambda: self._rerun_setting(SETTING_UI_CATALOG, self.catalog_query)),
            ("search_results", lambda: self._rerun_setting(SETTING_UI_SEARCH, self.library_search)),
        ]
        if self._selected_slug:
            steps.append(("selected_anime", lambda: self._push_selected_card(force=True)))
        pushed: list[str] = []
        skipped: list[str] = []
        failed: list[str] = []
        self._restoring = True
        try:
            for name, run in steps:
                try:
                    (pushed if await run() else skipped).append(name)
                except Exception as e:  # noqa: BLE001 - one state must not stop the others
                    failed.append(name)
                    event(self.log, "ui.restore_failed", level=logging.WARNING, step=name, error=repr(e))
        finally:
            self._restoring = False
        event(
            self.log,
            "ui.restore",
            level=logging.WARNING if failed else logging.INFO,
            reason=reason,
            pushed=",".join(pushed) or "-",
            skipped=",".join(skipped) or None,
            failed=",".join(failed) or None,
        )

    async def _rerun_setting(self, key: str, run: Callable[[str], Awaitable[Any]]) -> bool:
        """``run(text)`` for the text kept in the setting ``key``; False (skipped) when there is none."""
        text = str(await self.repo.get_setting(key) or "").strip()
        if not text:
            return False
        await run(text)
        return True

    def _queue_library_push(self) -> None:
        """The library sensors are recomputed in the background (a second after the last change), not on the
        playback path: they read the whole library, the transition handlers must not wait for that."""
        if self._library_task is not None and not self._library_task.done():
            self._library_dirty = True
            return
        task = asyncio.create_task(self._library_push_loop(), name="library-push")
        self._library_task = task
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _library_push_loop(self) -> None:
        while True:
            await asyncio.sleep(self.library_push_delay_s)
            self._library_dirty = False
            await self.push_library()
            if not self._library_dirty:
                return

    async def push_library(self) -> None:
        """Push the ``library``, ``recent`` and ``recommendations`` states now."""
        entities: dict[str, Any] = {}
        await self._library_entities(entities)
        if entities:
            try:
                payload = await self.with_https_images({"entities": entities})
                await asyncio.wait_for(self.notifier.push_state(payload), PUSH_STATE_TIMEOUT_S)
            except Exception as e:  # noqa: BLE001
                event(self.log, "push_library.failed", level=logging.WARNING, error=repr(e))
        await self._push_selected_card(force=False)  # only when the episodes/marks changed

    async def _push_selected_card(self, *, force: bool) -> bool:
        """Push the ``selected_anime`` state for the remembered slug from the local library (no site request);
        ``force=False`` skips an unchanged payload, ``force=True`` pushes it anyway. False when there is no open card
        (or its view could not be built)."""
        if not self._selected_slug:
            return False
        try:
            view = await self._with_resume(await self.library.anime_view(self._selected_slug))
        except Exception as e:  # noqa: BLE001 - the episode browser is an extra
            event(self.log, "library.selected_failed", level=logging.WARNING, error=repr(e))
            return False
        await self._push_selected(view, force=force)
        return True

    async def with_https_images(self, payload: dict[str, Any], *, lookup: bool = True) -> dict[str, Any]:
        """A copy of a ``push_state`` payload where every pushed anime (an entity whose attributes carry a ``slug``, and
        every element of its ``items`` / ``queue`` / ``recommendations`` / ``new_episodes``) also has ``poster_https``
        and ``banner_https``: the upstream HTTPS artwork (AniList / Kitsu / gen.jut.su) next to the ``poster`` /
        ``banner`` proxy URLs, so the panel shows images when Home Assistant is opened over HTTPS, where the
        plain-http proxy URLs are mixed content. Known URLs only (artwork cache, the anime row's thumbnail, the
        proxy's registry); the panel falls back to the proxy URL without them. ``lookup=False`` (the playback push)
        reads only what earlier lookups remembered and the proxy's registry — no database round trip. Never raises."""
        rows: list[dict[str, Any]] = []
        try:
            out = copy.deepcopy(payload)
            for ent in (out.get("entities") or {}).values():
                attrs = ent.get("attributes") if isinstance(ent, dict) else None
                if not isinstance(attrs, dict):
                    continue
                if isinstance(attrs.get("slug"), str) and attrs["slug"]:
                    rows.append(attrs)
                start = attrs.get("start")  # the now-playing sensor's start in progress / failed start
                if isinstance(start, dict) and start.get("slug"):
                    rows.append(start)
                for key in HTTPS_IMAGE_LISTS:
                    rows += [it for it in attrs.get(key) or [] if isinstance(it, dict) and it.get("slug")]
            if not rows:
                return out
            if lookup:
                # one query for slugs never looked up, everything again every HTTPS_REFRESH_S (new AniList artwork)
                slugs = list(dict.fromkeys(str(r["slug"]) for r in rows))
                stale = self._https_at is None or self._clock() - self._https_at > HTTPS_REFRESH_S
                wanted = slugs if stale else [s for s in slugs if s not in self._https_known]
                if wanted:
                    found = await self.repo.image_urls(wanted)
                    self._https_known.update({s: found.get(s, {}) for s in wanted})
                    if stale:
                        self._https_at = self._clock()
        except Exception as e:  # noqa: BLE001 - the HTTPS twins are an extra; the push itself must go out
            event(self.log, "https_images.failed", level=logging.WARNING, error=repr(e))
            return payload
        for row in rows:
            slug = str(row["slug"])
            db = self._https_known.get(slug, {})
            cover = _https(db.get("cover")) or _https(self.proxy.image_url(slug, "cover"))
            banner = _https(db.get("banner")) or _https(self.proxy.image_url(slug, "banner")) or cover
            if cover:
                row["poster_https"] = cover
            if banner:
                row["banner_https"] = banner
        return out

    async def ha_state(self) -> dict[str, Any]:
        """The payload of ``Notifier.push_state``: ``{"entities": {key: {"state", "attributes"}}, "settings": {...},
        "following": [...]}`` with the keys ``now_playing``, ``continue_watching``, ``new_episodes``, ``login`` and
        ``player`` (the library, search, catalogue and details keys are pushed on their own)."""
        s = self.tracker.session
        now_state = "idle"
        attrs: dict[str, Any] = {}
        if s is not None and s.state in (State.PLAYING, State.PAUSED, State.COUNTDOWN):
            now_state = "paused" if s.state is State.PAUSED else "playing"
            attrs = await self._session_view(s)
            attrs["position_updated_at"] = self._position_updated_at(s.updated_at)
        elif self._app_status is not None:
            attrs = await self._app_view(self._app_status)
            now_state = attrs["state"]
        else:
            items = await self.repo.continue_watching(limit=1)
            if items:
                attrs = await self._continue_item(items[0])
                attrs.update({"anime": attrs["title"], "target": self._last_target,
                              "position_s": items[0].progress.position_s,
                              "duration_s": items[0].progress.duration_s,
                              "position_updated_at": items[0].progress.updated_at})  # fmt: skip
        cont = self._cont_with_session(
            [await self._continue_item(it) for it in await self.repo.continue_watching(limit=6)], s, attrs
        )
        new = [
            {"title": a.title, "slug": a.slug, "episode": ep.number, "season": ep.season,
             "published_at": ep.published_at or sent}
            for a, ep, sent in await self.repo.new_episodes(limit=10)
        ]  # fmt: skip
        following = []
        for f in await self.repo.list_follows():
            a = await self.repo.get_anime(f.anime_slug, with_episodes=False)
            following.append({"slug": f.anime_slug, "title": a.title if a else f.anime_slug})
        state: dict[str, Any] = {
            "entities": {
                "now_playing": {
                    "state": now_state,
                    "attributes": {**attrs, "start": dict(self._start_info)},
                },
                "continue_watching": {"state": len(cont), "attributes": {"items": cont}},
                "new_episodes": {"state": len(new), "attributes": {"items": new}},
                "login": {"state": "off" if self.login_required else "on", "attributes": {}},
                "player": self._player_entity(now_state, attrs),
            },
            "settings": {
                "autoplay": self._autoplay,
                "skip_opening": self._skip_opening,
                "skip_ending": self._skip_ending,
                "target": self._last_target,
            },
            "following": following,
        }
        return state

    def _position_updated_at(self, monotonic_at: float) -> str:
        """Wall-clock ISO time of a tracker poll (``Session.updated_at`` is on the monotonic clock)."""
        age = max(0.0, self._clock() - monotonic_at) if monotonic_at else 0.0
        return (self._wall() - timedelta(seconds=age)).isoformat(timespec="seconds")

    def _can_seek(self) -> bool:
        """The running episode's player can jump (the media card's progress bar is draggable then)."""
        s, player = self.tracker.session, self.tracker.player
        return (
            s is not None
            and s.state in (State.PLAYING, State.PAUSED)
            and player is not None
            and player.supports_seek
        )

    def _player_entity(self, state: str, attrs: dict[str, Any]) -> dict[str, Any]:
        """The ``player`` payload the media player entity reads: title, artwork, position and whether the player can
        seek (``supported_features``)."""
        if not attrs:
            return {"state": "off", "attributes": {"supported_features": 0}}
        banner = attrs.get("banner") if self.cfg.artwork.prefer_banner_for_hero else None
        anime = attrs.get("anime") or attrs.get("title") or attrs.get("slug")
        out: dict[str, Any] = {
            "supported_features": FEATURE_SEEK if self._can_seek() else 0,
            "media_content_type": "tvshow",
            # Home Assistant's TV-show fields: the episode, its show, season and number
            "media_title": attrs.get("episode_title") or attrs.get("episode_label") or anime,
            "media_series_title": anime,
            "media_artist": attrs.get("episode_label") or "",
            "entity_picture": banner or attrs.get("poster"),
            "poster": attrs.get("poster"),
            "banner": attrs.get("banner"),
            "slug": attrs.get("slug"),
            "target": attrs.get("target"),
        }
        if attrs.get("via"):
            out["via"] = attrs["via"]
        if attrs.get("episode") is not None:
            out["media_episode"] = str(attrs["episode"])
            if attrs.get("season") is not None:
                out["media_season"] = str(attrs["season"])
        if attrs.get("duration_s"):
            out["media_duration"] = attrs["duration_s"]
            out["media_position"] = attrs.get("position_s") or 0
            out["media_position_updated_at"] = attrs.get("position_updated_at") or self._wall().isoformat(
                timespec="seconds"
            )
        return {"state": state, "attributes": out}

    async def _library_entities(self, entities: dict[str, Any]) -> None:
        """The ``library``, ``recommendations`` and ``recent`` states."""
        try:
            items = await self.library.items()
            entities["library"] = {
                "state": len(items),
                "attributes": {
                    "items": items,
                    "queue": await self.library.queue_items(),
                    "recommendations": await self.library.recommendation_items(),
                    "new_episodes": await self.library.new_episode_items(),
                },
            }
            if self.recs is not None:
                row = await self.recs.sensor()
                if row is not None:
                    entities["recommendations"] = row
            keep = ("slug", "title", "poster", "rating", "episode_label", "progress_pct", "watched_at")
            recent = [{k: it[k] for k in keep} for it in await self.library.recent(limit=10)]
            entities["recent"] = {"state": len(recent), "attributes": {"items": recent}}
        except Exception as e:  # noqa: BLE001 - the library states are extras; the player state must still go out
            event(self.log, "library.state_failed", level=logging.WARNING, error=repr(e))

    # --- views ------------------------------------------------------------------------------------------------

    def ep_label(self, ep: Episode) -> str:
        return library_ep_label(ep)

    def _live_episode_id(self) -> int | None:
        s = self.tracker.session
        return (
            s.episode.id
            if s is not None and s.state in (State.PLAYING, State.PAUSED, State.COUNTDOWN)
            else None
        )

    def _label_numbers(self, season: int | None, number: int) -> str:
        return (
            t("episode.label_season", season=season, number=number)
            if season
            else t("episode.label", number=number)
        )

    async def _what(self, ep: Episode) -> str:
        a = await self.repo.get_anime(ep.anime_slug, with_episodes=False)
        return f"{a.title if a else ep.anime_slug}, {self.ep_label(ep)}"

    def _episode_view(self, anime: Anime, ep: Episode) -> dict[str, Any]:
        return {
            "id": ep.id,
            "slug": anime.slug,
            "title": anime.title,
            "season": ep.season,
            "episode": ep.number,
            "episode_label": self.ep_label(ep),
            "path": ep.path,
            **self._image_urls(anime),
        }

    def _image_urls(self, anime: Anime | None) -> dict[str, str | None]:
        """``poster`` (portrait cover) and ``banner`` (wide, falls back to the cover) proxy URLs."""
        if anime is None or not anime.poster_url:
            return {"poster": None, "banner": None}
        base = self.cfg.service.public_url
        return {"poster": poster_url(base, anime.slug), "banner": artwork_url(base, anime.slug, "banner")}

    async def _session_view(self, s: Session) -> dict[str, Any]:
        anime = await self.repo.get_anime(s.episode.anime_slug, with_episodes=False)
        view = s.snapshot()
        view.update(
            {
                "anime": anime.title if anime else s.episode.anime_slug,
                "episode_label": self.ep_label(s.episode),
                "episode_title": s.episode.title or "",
                **self._image_urls(anime),
                "next_available": s.next_episode is not None if s.state is not State.PLAYING else None,
            }
        )
        return view

    def _cont_with_session(
        self, cont: list[dict[str, Any]], s: Session | None, view: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Put the live session first in the continue-watching list (the DB row lags behind by a save interval)."""
        if s is None or s.state not in (State.PLAYING, State.PAUSED, State.COUNTDOWN) or not view:
            return cont
        dur = s.duration_s or 0
        item = {
            "title": view.get("anime"),
            "slug": s.episode.anime_slug,
            "season": s.episode.season,
            "episode": s.episode.number,
            "episode_label": view.get("episode_label"),
            "poster": view.get("poster"),
            "banner": view.get("banner"),
            "progress_pct": round(s.position_s * 100 / dur) if dur else 0,
        }
        return [item] + [c for c in cont if c.get("slug") != item["slug"]]

    async def _continue_item(self, it: Any) -> dict[str, Any]:
        return {
            "title": it.anime.title,
            "slug": it.anime.slug,
            "season": it.episode.season,
            "episode": it.episode.number,
            "episode_label": self.ep_label(it.episode),
            **self._image_urls(it.anime),
            "progress_pct": round(it.progress.ratio * 100),
        }

    def _tv_state(self) -> str:
        s = self.tracker.session
        if s is None:
            return "idle"
        return str(s.state)

    def _pending_item(self, anime: Anime, ep: Episode | None) -> dict[str, Any]:
        return {
            "slug": anime.slug,
            "title": anime.title,
            "season": ep.season if ep else None,
            "episode": ep.number if ep else None,
        }

    async def _set_pending(self, chat_id: str, items: list[dict[str, Any]], kind: str = "pick") -> None:
        """The numbered list a bare «2» answers; ``kind`` says what the number does (``pick`` plays, ``queue_add`` adds)."""
        if chat_id:
            await self.repo.set_pending(chat_id, kind, items)

    async def _auto_follow(self, anime: Anime) -> None:
        episodes = anime.episodes()
        if await self.repo.add_follow(anime.slug, last_seen_episode_id=episodes[-1].id if episodes else None):
            event(self.log, "follow.auto", slug=anime.slug)

    async def _persist_session(self, s: Session) -> None:
        row = self._session_row
        if row is None or row.episode_id != s.episode.id or s.db_id == 0:
            row = PlaybackSession(
                id=0, episode_id=s.episode.id, target=s.target, player=s.player_name,
                started_at=self._wall().isoformat(timespec="seconds"), state=str(s.state),
            )  # fmt: skip
        row.state, row.last_position_s, row.duration_s = str(s.state), s.position_s, s.duration_s
        row.player, row.target = s.player_name, s.target
        s.db_id = await self.repo.save_session(row)
        self._session_row = row


def selected_payload(view: dict[str, Any] | None) -> dict[str, Any]:
    """The ``selected_anime`` state: the state is the slug ("" = closed);
    episodes are compact (falsy flags dropped, ``label`` only for films) so a 1000-episode anime stays ~40 KB."""
    if view is None:
        return {"state": "", "attributes": {"slug": "", "seasons": []}}
    seasons = []
    for group in view.get("seasons") or []:
        films = group.get("kind") == "films"
        episodes = []
        for ep in group.get("episodes") or []:
            item: dict[str, Any] = {"id": ep["id"], "number": ep["number"]}
            for key in ("watched", "current"):
                if ep.get(key):
                    item[key] = True
            if ep.get("progress_pct") and not ep.get("watched"):
                item["progress_pct"] = ep["progress_pct"]
            if films:
                item["label"] = ep.get("label")
            episodes.append(item)
        seasons.append({"key": group.get("key"), "label": group.get("label"), "episodes": episodes})
    attrs = {k: view.get(k) for k in SELECTED_KEYS}
    attrs["current"] = view.get("current")
    attrs["seasons"] = seasons
    return {"state": view["slug"], "attributes": attrs}


def selected_error_payload(slug: str, error: str) -> dict[str, Any]:
    """The ``selected_anime`` state for a card that could not be opened (the anime page was not read): the state
    is the slug the panel waits for, ``error`` the line it shows instead of the loading skeleton."""
    return {"state": slug, "attributes": {"slug": slug, "seasons": [], "error": error}}


# the details card's facts (core/details.py) next to the episode browser's fields
SELECTED_KEYS = (
    "slug",
    "title",
    "title_en",
    "title_orig",
    "poster",
    "banner",
    "following",
    "count",
    "watched",
    "rating",
    "year",
    "episodes_count",
    "status",
    "genres",
    "age_rating",
    "facts",
    "description",
    "description_lang",
    "first_episode_id",
    "resume",
)


def _https(url: Any) -> str | None:
    return url if isinstance(url, str) and url.startswith("https://") else None


def _episode_path_of(slug: str, path: str | None) -> str | None:
    """A queue / new-episode tile's ``episode_path`` when it belongs to ``slug`` (``slug/…/episode-N.html``)."""
    path = (path or "").strip().removeprefix("https://jut.su").lstrip("/")
    m = RE_EPISODE_PATH.match(path) if slug and path else None
    return path if m is not None and m.group("slug") == slug else None


# Convenience for the API layer: an awaitable factory type the app can inject for the watcher scheduler.
def _sync_view(r: SyncResult) -> dict[str, Any]:
    return {"slug": r.slug, "ok": r.ok, "marked": r.marked, "watched": r.watched, "total": r.total}


WatcherFn = Callable[[], Awaitable[Any]]
