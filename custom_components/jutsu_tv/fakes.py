"""In-memory fakes for the site, parser, matcher, players, target preparer and notifier contracts.

Used by the unit tests so the service runs end to end without a network or a TV. Everything here is deterministic
and clock-injectable.
"""

from __future__ import annotations

import asyncio
import heapq
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, Literal

from .const import KINDS
from .core.browse import (
    CatalogCard,
    CatalogFilters,
    CatalogPage,
    CatalogQuery,
    FilterOption,
)
from .core.commands import NO_ROOMS, Command, Rooms
from .core.models import (
    Anime,
    AnimeDetails,
    Episode,
    Home,
    QueueAdd,
    QueueItem,
    Season,
    Source,
    Tag,
)
from .core.site import AuthFailed, GatedError, LoginExpired, SiteError
from .playback.base import PlayerError, PositionInfo, TargetError

SAMPLE_MP4 = "https://www.w3schools.com/html/mov_bbb.mp4"  # public 10 s clip

# --- site --------------------------------------------------------------------------------------------------------


def demo_catalogue() -> list[Anime]:
    def show(slug: str, ru: str, en: str, n: int, aliases: list[str], *, seasons: int = 1) -> Anime:
        base = abs(hash(slug)) % 10_000 * 100
        out: list[Season] = []
        eid = base
        for s in range(1, seasons + 1):
            eps = []
            for i in range(1, n + 1):
                eid += 1
                path = f"{slug}/season-{s}/episode-{i}.html" if seasons > 1 else f"{slug}/episode-{i}.html"
                eps.append(
                    Episode(id=eid, anime_slug=slug, number=i, path=path, season=s if seasons > 1 else None)
                )
            out.append(Season(number=s if seasons > 1 else None, episodes=eps))
        return Anime(
            slug, ru, en, poster_url=f"https://example.invalid/{slug}.jpg", aliases=aliases, seasons=out
        )

    onepiece = show("onepiece", "Ван Пис", "One Piece", 5, ["ванпис", "one piece"])
    onepiece.ongoing = True
    onepiece.details = AnimeDetails(
        description="Монки Д. Луффи мечтает найти сокровище Короля Пиратов.\nПриключения его команды.",
        genres=[Tag("adventure", "приключения"), Tag("action", "боевик"), Tag("comedy", "комедия")],
        themes=[Tag("shonen", "сёнен")],
        years=[1999],
        original_title="One Piece",
        age_rating=16,
        site_rating=8.7,
        site_votes=89569,
        ongoing=True,
    )
    frieren = show(
        "frieren", "Провожающая в последний путь Фрирен", "Frieren", 2, ["фрирен", "frieren"], seasons=2
    )
    frieren.details = AnimeDetails(
        description="Эльфийка-волшебница Фрирен после победы над Королём демонов.",
        genres=[Tag("adventure", "приключения"), Tag("drama", "драма"), Tag("fantasy", "фэнтези")],
        years=[2023],
        original_title="Sousou no Frieren",
        age_rating=12,
        site_rating=9.1,
    )
    return [onepiece, show("naruto", "Наруто", "Naruto", 3, ["наруто"]), frieren]


def demo_filters() -> CatalogFilters:
    def opts(*pairs: tuple[str, str]) -> list[FilterOption]:
        return [FilterOption(k, v) for k, v in pairs]

    return CatalogFilters(
        genres=opts(
            ("adventure", "Приключения"), ("action", "Боевик"), ("comedy", "Комедия"), ("fantasy", "Фэнтези")
        ),
        types=opts(("mecha", "Меха"), ("school", "Школа")),
        years=opts(("ongoing", "Онгоинг"), ("2025", "2025"), ("2024", "2024"), ("2015-2023", "2015-2023")),
        sorts=opts(
            ("rating", "По рейтингу"),
            ("name", "По алфавиту"),
            ("count", "По кол-ву серий"),
            ("date", "По году выхода"),
        ),
    )


class FakeSite:
    """Implements :class:`core.site.Site` over an in-memory catalogue with simulated progress."""

    def __init__(
        self,
        catalogue: list[Anime] | None = None,
        *,
        sample_url: str = SAMPLE_MP4,
        qualities: tuple[int, ...] = (1080, 720, 480),
        duration_s: int = 600,
        logged_in: bool = True,
    ) -> None:
        self.catalogue = catalogue if catalogue is not None else demo_catalogue()
        self.sample_url = sample_url
        self.qualities = qualities
        self.duration_s = duration_s
        self.logged_in = logged_in
        self.gated: set[int] = set()
        self.down = False
        self.positions: dict[int, tuple[int, int]] = {}  # episode_id -> (position_s, duration_s)
        self.watched: set[int] = set()
        self.my_list_slugs: set[str] = set()  # anime "in my list" on the fake site
        self.home_page = Home()  # the account's front page (queue / recommendations / new episodes)
        self.next_actions: list[tuple[str, str]] = []  # (episode path, "watched" | "dontshow")
        self.history: set[str] = (
            set()
        )  # slugs the fake account has a record of: no «На очереди» button for them
        self.queue_adds: list[str] = []  # slugs added with the anime page's button
        self.filters = demo_filters()
        self.tags: dict[
            str, set[str]
        ] = {}  # slug -> genre/type/year keys the fake catalogue puts on an anime
        self.years: dict[str, int] = {}  # slug -> release year shown on its catalogue card
        # episode id -> (intro start, intro end, outro start): what the real episode page's blob carries
        self.timecodes: dict[int, tuple[int | None, int | None, int | None]] = {}
        self.calls: list[tuple[str, Any]] = []
        self.accepts: tuple[str, str] | None = None  # (login, password) the fake login form accepts
        self.logins: list[str] = []  # logins attempted (never the password)

    def _check(self) -> None:
        if self.down:
            raise SiteError("fake site down")
        if not self.logged_in:
            raise LoginExpired("dle_login_hash empty")

    def _find(self, slug: str) -> Anime:
        for a in self.catalogue:
            if a.slug == slug:
                return a
        raise SiteError(f"unknown anime {slug}")

    async def search(self, query: str, *, limit: int = 10) -> list[Anime]:
        self.calls.append(("search", query))
        if self.down:
            raise SiteError("fake site down")
        q = query.lower().strip()
        hits = [
            a
            for a in self.catalogue
            if q in a.title_ru.lower()
            or q in a.title_en.lower()
            or q == a.slug
            or any(q in al.lower() for al in a.aliases)
        ]
        return hits[:limit]

    async def anime(self, slug: str) -> Anime:
        self.calls.append(("anime", slug))
        if self.down:
            raise SiteError("fake site down")
        anime = self._find(slug)
        for ep in anime.episodes():  # a logged-in page flags what the account watched
            if ep.id in self.watched:
                ep.watched = True
        return anime

    async def my_list(self, *, max_pages: int = 3) -> list[Anime]:
        self.calls.append(("my_list", max_pages))
        self._check()
        return [a for a in self.catalogue if a.slug in self.my_list_slugs]

    async def sources(self, ep: Episode) -> list[Source]:
        self.calls.append(("sources", ep.id))
        self._check()
        if ep.id in self.gated:
            raise GatedError("placeholder sources")
        if ep.id in self.timecodes:  # the adapter merges the episode page's facts into the Episode like this
            ep.intro_start_s, ep.intro_end_s, ep.outro_start_s = self.timecodes[ep.id]
        if ep.id in self.positions and ep.id not in self.watched:  # … and the position the site saved
            ep.resume_s = self.positions[ep.id][0]
        return [Source(q, f"{self.sample_url}?ep={ep.id}&q={q}", episode_id=ep.id) for q in self.qualities]

    async def resume_point(self, anime: Anime) -> tuple[Episode, int]:
        """Like the real adapter: decides from the watched marks of the anime it is *given* (``anime()`` sets them,
        a catalogue copy has none), never from what the fake knows. The service decides through
        ``Service._resume_point``; answering from the fake's own ``watched`` set would hide a bug there."""
        from .jutsu.progress import choose_candidate

        self.calls.append(("resume_point", anime.slug))
        self._check()
        ep = choose_candidate(anime.episodes(), {})
        pos, _dur = self.positions.get(ep.id, (0, 0))
        return ep, pos

    async def save_position(self, ep: Episode, position_s: int, duration_s: int) -> None:
        self.calls.append(("save_position", (ep.id, position_s, duration_s)))
        self._check()
        self.positions[ep.id] = (position_s, duration_s)

    async def mark_watched(self, ep: Episode) -> None:
        self.calls.append(("mark_watched", ep.id))
        self._check()
        self.watched.add(ep.id)

    async def next_action(self, ep: Episode, action: Literal["watched", "dontshow"]) -> None:
        self.calls.append(("next_action", (ep.path, action)))
        self._check()
        self.next_actions.append((ep.path, action))
        self.home_page = replace(
            self.home_page, queue=[q for q in self.home_page.queue if q.slug != ep.anime_slug]
        )
        if action == "watched" and ep.id is not None:
            self.watched.add(ep.id)

    async def add_to_queue(self, slug: str) -> QueueAdd:
        """Like the site: the button exists only for an anime the account has no record of (not in ``history``, not in
        the queue, no episode watched and no position saved); it puts the first episode at the top of «На очереди»."""
        self.calls.append(("add_to_queue", slug))
        self._check()
        anime = self._find(slug)
        episodes = anime.episodes()
        touched = any(ep.id in self.watched or ep.id in self.positions for ep in (*episodes, *anime.films()))
        if (
            not episodes
            or touched
            or slug in self.history
            or any(q.slug == slug for q in self.home_page.queue)
        ):
            return "unavailable"
        first = episodes[0]
        item = QueueItem(
            slug=slug,
            episode_path=first.path,
            title=anime.title,
            episode_label=f"{first.number} серия" + (f" ({first.season} сезон)" if first.season else ""),
            season=first.season,
            number=first.number,
            pview_id=str(first.id or first.number),
            category=str(anime.category_id or 0),
        )
        self.home_page = replace(self.home_page, queue=[item, *self.home_page.queue])
        self.queue_adds.append(slug)
        return "added"

    async def home(self) -> Home:
        """Anonymous sessions get an empty page, like the real client (no error)."""
        self.calls.append(("home", None))
        if self.down:
            raise SiteError("fake site down")
        return self.home_page if self.logged_in else Home()

    async def catalog_filters(self) -> CatalogFilters:
        self.calls.append(("catalog_filters", None))
        if self.down:
            raise SiteError("fake site down")
        return self.filters

    async def browse(self, query: CatalogQuery) -> CatalogPage:
        """The fake catalogue under the query: every selected genre/type must be among the anime's ``tags``, a year
        filter keeps the anime tagged with any of the years, ``text`` is a title substring; 30 per page, A-Z unless
        ``sort`` is ``count`` (most episodes first)."""
        self.calls.append(("browse", query.canonical()))
        if self.down:
            raise SiteError("fake site down")
        needle = query.text.lower()
        hits = [
            a
            for a in self.catalogue
            if all(k in self.tags.get(a.slug, set()) for k in (*query.genres, *query.types))
            and (not query.years or any(y in self.tags.get(a.slug, set()) for y in query.years))
            and (not needle or needle in a.title_ru.lower() or needle in a.title_en.lower())
        ]
        if query.sort == "count":
            hits.sort(key=lambda a: -len(a.episodes()))
        else:
            hits.sort(key=lambda a: a.title_ru)
        size = 30
        chunk = hits[(query.page - 1) * size : query.page * size]
        cards = [
            CatalogCard(
                slug=a.slug,
                title=a.title_ru,
                title_en=a.title_en,
                poster_url=a.poster_url,
                year=self.years.get(a.slug),
                episodes_count=len(a.episodes()) or None,
                ongoing=a.ongoing,
            )
            for a in chunk
        ]
        return CatalogPage(cards, query.page, len(hits) > query.page * size)

    async def check_login(self) -> bool:
        self.calls.append(("check_login", None))
        return self.logged_in

    def stream_headers(self) -> dict[str, str]:
        return {"Referer": "https://example.invalid/", "Cookie": "fake=1"}

    async def login(self, login: str, password: str) -> bool:
        self.logins.append(login)
        if self.down:
            raise SiteError("fake site down")
        if self.accepts is None or (login, password) != self.accepts:
            raise AuthFailed("fake login rejected")
        self.logged_in = True
        return True

    def last_fetch_anonymous(self) -> bool:
        return not self.logged_in


# --- parser / matcher fallbacks ------------------------------------------------------------------------------------

_NUM_WORDS = {
    "одна": 1, "одну": 1, "первая": 1, "первую": 1, "два": 2, "две": 2, "вторая": 2, "три": 3, "третья": 3,
    "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10,
}  # fmt: skip
_PLAY_VERBS = ("смотри", "смотреть", "включи", "включить", "запусти", "watch", "play")
_SIMPLE: list[tuple[tuple[str, ...], str]] = [
    (("продолжи", "продолжить", "дальше", "continue", "resume"), "continue"),
    (("следующая", "следующую", "некст", "next"), "next"),
    (("предыдущая", "предыдущую", "prev", "previous"), "prev"),
    (("стоп", "выключи", "хватит", "stop"), "stop"),
    (("пауза", "pause"), "pause"),
    (("играй", "go on"), "resume"),
    (("что я смотрю", "что смотрю", "watching"), "watching"),
    (("недавнее", "недавно", "recent"), "recent"),
    (("новые серии", "что нового", "new episodes", "what's new"), "new"),
    (("за чем слежу", "подписки", "following"), "following"),
    (("статус", "что с аниме", "status"), "status"),
    (("помощь", "команды", "help"), "help"),
    (("залогинь", "логин", "login"), "login"),
]


def _clean(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s+]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _strip_target(text: str, rooms: Rooms) -> tuple[str, str | None]:
    if (hit := rooms.find(text)) is None:
        return text, None
    key, start, end = hit
    return _clean(text[:start] + " " + text[end:]), key


def _num(tok: str) -> int | None:
    if tok.isdigit():
        return int(tok)
    return _NUM_WORDS.get(tok)


def simple_parse(text: str, rooms: Rooms | None = None) -> Command:
    """A deliberately small parser of the chat grammar; ``core.commands.parse`` is the real one."""
    raw = _clean(text)
    body, target = _strip_target(raw, rooms or NO_ROOMS)
    if not body:
        return Command("continue", target=target) if target else Command("none")
    if body.isdigit():
        return Command("pick", number=int(body))
    m = re.fullmatch(r"(?:автоплей|autoplay)\s*(вкл|выкл|on|off)", body)
    if m:
        return Command("autoplay", on=m.group(1) in ("вкл", "on"))
    m = re.fullmatch(r"(?:качество|quality)\s*(\d{3,4})p?", body)
    if m:
        return Command("quality", quality=int(m.group(1)))
    for words, kind in _SIMPLE:
        if body in words or any(body.startswith(w + " ") for w in words):
            return Command(kind, target=target)
    m = re.fullmatch(r"(?:серии|episodes)(?:\s+(.+))?", body)
    if m:
        return Command("episodes", query=m.group(1))
    m = re.fullmatch(r"(?:не следить за|отпишись от|unfollow)\s+(.+)", body)
    if m:
        return Command("unfollow", query=m.group(1), specific=True)
    m = re.fullmatch(r"(?:следить за|подпишись на|follow)\s+(.+)", body)
    if m:
        return Command("follow", query=m.group(1), specific=True)
    m = re.fullmatch(r"(?:найди|есть ли|search|find)\s+(.+)", body)
    if m:
        return Command("search", query=m.group(1), specific=True)
    for verb in _PLAY_VERBS:
        if body.startswith(verb + " "):
            body = body[len(verb) + 1 :]
            break
    else:
        verb = ""
    # trailing episode spec: "15", "15 серия", "2 сезон 3 серия", "s2e3"
    season = episode = None
    m = re.search(r"\s+s(\d+)e(\d+)$", body)
    if m:
        season, episode = int(m.group(1)), int(m.group(2))
        body = body[: m.start()]
    m = re.search(r"\s+(\d+|\w+)\s+сезон\s+(\d+|\w+)\s+сери[яю]$", body)
    if m and _num(m.group(1)) and _num(m.group(2)):
        season, episode = _num(m.group(1)), _num(m.group(2))
        body = body[: m.start()]
    m = re.search(r"\s+(\d+|\w+)(?:\s+сери[яю]|\s+episode)?$", body)
    if m and episode is None and _num(m.group(1)):
        episode = _num(m.group(1))
        body = body[: m.start()]
    body = body.strip()
    if not body:
        return Command("none")
    if verb or episode is not None or season is not None:
        return Command(
            "play",
            query=body,
            season=season,
            episode=episode,
            target=target,
            verb=verb or "episode",
            specific=True,  # this stand-in has no home words: every text is an anime request
        )
    return Command("none")  # bare text: only the catalogue-aware parser may treat it as a title


@dataclass(slots=True)
class Match:
    anime: Anime
    score: float


def simple_match(query: str, catalogue: list[Anime]) -> list[Match]:
    """rapidfuzz over titles and aliases; scores in 0..1 sorted desc (``core.matching.match`` is the real one)."""
    from rapidfuzz import fuzz

    q = _clean(query)
    out: list[Match] = []
    for a in catalogue:
        names = [a.title_ru, a.title_en, *a.aliases, a.slug]
        best = max((fuzz.WRatio(q, _clean(n)) for n in names if n), default=0)
        if best > 0:
            out.append(Match(a, best / 100))
    out.sort(key=lambda m: m.score, reverse=True)
    return out


# --- playback ----------------------------------------------------------------------------------------------------


class FakePlayer:
    """A TV player that "plays" at wall speed on the injected clock, or reports whatever the test sets.

    TV-side playlist (``supports_next_uri``): ``set_next`` queues ``next_url``; ``press_next()`` switches to
    it like the remote's Next button, and with ``auto_advance`` the fake switches by itself when the current
    item reaches its duration (what a renderer does after ``SetNextAVTransportURI``). ``position()`` reports the
    current ``url`` as ``track_uri`` unless ``track_uri`` is overridden.
    """

    def __init__(
        self,
        name: str = "fake",
        *,
        supports_seek: bool = True,
        supports_next_uri: bool = False,
        auto_advance: bool = False,
        fail_set_next: bool = False,
        fail_skip_next: bool = False,
        ignore_next: bool = False,
        clock: Callable[[], float] = time.monotonic,
        duration_s: int | None = 600,
        fail_open: bool = False,
        never_plays: bool = False,
        hang_open: bool = False,
    ) -> None:
        self.name = name
        self.supports_seek = supports_seek
        self.supports_next_uri = supports_next_uri
        self.auto_advance = auto_advance
        self.fail_set_next = fail_set_next
        self.fail_skip_next = fail_skip_next  # the renderer refuses the Next action
        self.ignore_next = ignore_next  # ... or answers it and stays on the current item
        self._clock = clock
        self.duration_s = duration_s
        self.fail_open = fail_open
        self.never_plays = never_plays
        self.hang_open = hang_open
        self.url: str | None = None
        self.next_url: str | None = None
        self.track_uri: str | None = None  # override for position().track_uri (default: the current url)
        self.state: str = "stopped"
        self.manual: PositionInfo | None = None  # when set, position() returns it verbatim
        self.position_error = False
        self._t0 = 0.0
        self._base = 0
        self.calls: list[tuple[str, Any]] = []

    async def open(self, url: str, start_s: int = 0) -> None:
        self.calls.append(("open", (url, start_s)))
        if self.hang_open:
            await asyncio.Event().wait()
        if self.fail_open:
            raise PlayerError(f"{self.name} cannot open")
        self.url = url
        self.next_url = None
        self._base = start_s if self.supports_seek else 0
        self._t0 = self._clock()
        self.state = "stopped" if self.never_plays else "playing"

    async def set_next(
        self, url: str, *, size: int | None = None, duration_s: int | None = None, title: str = ""
    ) -> None:
        self.calls.append(("set_next", url))
        if self.fail_set_next:
            raise PlayerError(f"{self.name} refused SetNextAVTransportURI")
        if self.supports_next_uri:
            self.next_url = url

    async def clear_next(self) -> None:
        self.calls.append(("clear_next", None))
        self.next_url = None

    async def skip_to_next(self) -> None:
        """The ``Next`` action of the tracker's ending skip (same switch as the remote's button)."""
        self.calls.append(("next", None))
        if self.fail_skip_next or not self.supports_next_uri:
            raise PlayerError(f"{self.name} refused Next")
        if not self.ignore_next and not self.press_next():
            raise PlayerError(f"{self.name}: nothing queued")

    def press_next(self) -> bool:
        """The remote's Next button: switch to the queued item (False when nothing is queued)."""
        if self.next_url is None:
            return False
        self.url, self.next_url = self.next_url, None
        self._base, self._t0, self.state = 0, self._clock(), "playing"
        return True

    def press_previous(self) -> None:
        """The remote's Previous button: restarts the current item, the URI does not change."""
        self._base, self._t0 = 0, self._clock()

    async def seek(self, position_s: int) -> None:
        self.calls.append(("seek", position_s))
        self._base, self._t0 = position_s, self._clock()

    async def pause(self) -> None:
        self.calls.append(("pause", None))
        self._base, self._t0, self.state = self._pos(), self._clock(), "paused"

    async def resume(self) -> None:
        self.calls.append(("resume", None))
        self._t0, self.state = self._clock(), "playing"

    async def stop(self) -> None:
        self.calls.append(("stop", None))
        self._base, self.state = self._pos(), "stopped"

    def _pos(self) -> int:
        if self.state != "playing":
            return self._base
        pos = self._base + int(self._clock() - self._t0)
        if self.duration_s and pos >= self.duration_s:
            if self.auto_advance and self.next_url is not None:  # the renderer moved on to the queued item
                overshoot = pos - self.duration_s
                self.press_next()
                self._t0 -= overshoot
                return self._pos()
            return self.duration_s
        return pos

    async def position(self) -> PositionInfo | None:
        if self.position_error:
            raise PlayerError("position unavailable")
        if self.manual is not None:
            return self.manual
        if self.url is None:
            return None
        pos = self._pos()
        return PositionInfo(pos, self.duration_s, self.state, track_uri=self.track_uri or self.url)  # type: ignore[arg-type]

    async def is_playing(self) -> bool:
        return self.state == "playing"


class FakePreparer:
    def __init__(self, *, fail: bool = False, hang: bool = False, on: bool = True) -> None:
        self.fail, self.hang, self.calls = fail, hang, 0
        self.on = on  # what Home Assistant reports for the TV (a test turns it off like the remote)

    async def tv_on(self) -> bool:
        return self.on

    async def prepare(self) -> None:
        self.calls += 1
        if self.hang:
            await asyncio.Event().wait()
        if self.fail:
            raise TargetError("tv did not wake up")


class FakeNotifier:
    """Records what the service sends. Like the notification channels it drops the kinds that are off by default
    (``const.KINDS``) unless ``kinds`` says otherwise: those land in ``dropped`` instead of ``sent``."""

    def __init__(self, kinds: dict[str, bool] | None = None) -> None:
        self.kinds = dict(KINDS if kinds is None else kinds)
        self.sent: list[str] = []
        self.keyboards: list[list[list[list[str]]] | None] = []
        self.sent_kinds: list[str] = []
        self.chat_ids: list[str | None] = []
        self.dropped: list[tuple[str, str]] = []  # (kind, text) of messages whose kind is off
        self.states: list[dict] = []

    async def send(
        self,
        text: str,
        *,
        keyboard: list[list[list[str]]] | None = None,
        kind: str = "reply",
        chat_id: str | None = None,
        bot_entry_id: str | None = None,
    ) -> int:
        if not self.kinds.get(kind, True):
            self.dropped.append((kind, text))
            return 0
        self.sent.append(text)
        self.keyboards.append(keyboard)
        self.sent_kinds.append(kind)
        self.chat_ids.append(chat_id)
        return 1

    async def push_state(self, state: dict) -> set[str] | None:
        self.states.append(state)
        return None


class FakeClock:
    """Virtual monotonic time for tests.

    ``sleep`` parks the caller until the test moves time with :meth:`run` (advance by N seconds, waking sleepers
    in order and letting tasks settle) or :meth:`drive` (run one coroutine to completion, advancing time only
    as far as its sleeps need). Time never moves by itself, so DB awaits or thread hops cannot skew it.
    """

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now
        self.sleeps: list[float] = []
        self._waiters: list[tuple[float, int, asyncio.Future[None]]] = []
        self._seq = 0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        """Move the reading without waking anyone (e.g. "42 s passed" before a position read)."""
        self.now += seconds

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        if seconds <= 0:
            await asyncio.sleep(0)
            return
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._seq += 1
        heapq.heappush(self._waiters, (self.now + seconds, self._seq, fut))
        await fut

    async def _settle(self) -> None:
        for _ in range(8):
            await asyncio.sleep(0)
        await asyncio.sleep(0.0005)  # let thread-backed awaits (aiosqlite) deliver their results

    def _prune(self) -> float | None:
        """Drop cancelled sleepers; return the next wake-up time or None."""
        while self._waiters and self._waiters[0][2].done():
            heapq.heappop(self._waiters)
        return self._waiters[0][0] if self._waiters else None

    def _wake_next(self) -> None:
        wake_at, _, fut = heapq.heappop(self._waiters)
        self.now = max(self.now, wake_at)
        fut.set_result(None)

    async def run(self, seconds: float) -> None:
        """Advance virtual time by ``seconds``, running every sleeper that wakes up on the way."""
        target = self.now + seconds
        while True:
            for _ in range(3):
                await self._settle()
                nxt = self._prune()
                if nxt is not None and nxt <= target:
                    break
            else:
                break
            self._wake_next()
        self.now = target
        await self._settle()

    async def drive(self, aw: Any, *, max_steps: int = 10_000) -> Any:
        """Run ``aw`` to completion, advancing time only when it (or a background task) is sleeping."""
        task = asyncio.ensure_future(aw)
        for _ in range(max_steps):
            await self._settle()
            if task.done():
                return task.result()
            if self._prune() is not None:
                self._wake_next()
        raise TimeoutError("drive(): coroutine did not finish")
