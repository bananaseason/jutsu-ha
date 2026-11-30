"""Dataclasses shared by all packages: Anime (+ AnimeDetails), Season, Episode, Source, Home (+ its items),
PlaybackSession, Reply.

Plain data, no I/O. Notes:

* ``Episode.id`` is the **local** key (SQLite ``episode.id``, assigned by ``db.repo`` on upsert) that progress,
  sessions, follows and notifications reference. The site's player id (``pview_id``) is a separate field —
  the anime page lists episodes without it, only the episode page reveals it, so it cannot be the primary key.
  Episodes that never went through the repo have ``id=None``.
* ``Episode.path`` (``oneepiece/episode-1.html``) is the stable identity on the site side.
* ``Command`` lives in ``core/commands.py`` (the parser's own dataclass); ``Match`` in ``core/matching.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

EpisodeKind = Literal["episode", "film"]
SeasonKind = Literal["season", "arc", "films"]
# the anime page's «Добавить в раздел «На очереди»»: "added" = the site said ok; "unavailable" = the page offers no
# such button (the account already has a record of the anime: in the queue, watched before, or a watch history)
QueueAdd = Literal["added", "unavailable"]


@dataclass(frozen=True, slots=True)
class Source:
    """One playable file of an episode (``<source>`` tag of the site player)."""

    quality: int  # 1080 / 720 / 480 / 360
    url: str
    lang: str = "ru"
    episode_id: int | None = None  # local Episode.id, set by the service before caching
    fetched_at: str | None = None
    expires_at: str | None = None


@dataclass(slots=True)
class Episode:
    """An episode or film of an anime.

    Fields that only the episode *page* knows (``pview_id``, ``category`` = ``pview_category``, ``title``,
    ``duration_s``, ``next_path``, ``resume_s``, the ``intro_*`` / ``outro_*`` timecodes) are ``None`` until ``jutsu.episode.episode()`` fetched that page.
    """

    anime_slug: str
    number: int
    path: str  # "oneepiece/episode-1.html" — relative, no leading slash
    season: int | None = None
    kind: EpisodeKind = "episode"
    id: int | None = None  # local db id (see module docstring)
    pview_id: str | None = None  # the site's player id: "685", or "n1115" on the /naruuto/ hub's episodes
    category: str | None = None  # pview_category (the anime's DLE id: "3"; "n" for the Naruto hub)
    title: str | None = None  # episode title, e.g. "Я - Луффи! Я стану Королём Пиратов!"
    label: str = ""  # button text on the anime page, e.g. "Ван Пис 1 серия"
    group: str | None = None  # arc / season heading the episode is listed under
    duration_s: int | None = None
    published_at: str | None = None  # ISO date/time as the site reports it (unknown today)
    next_path: str | None = None  # path of the next episode as linked on the episode page
    resume_s: int | None = None  # site-side saved position (``episode_logged_start``), logged-in pages only
    watched: bool | None = (
        None  # site-side "watched" mark from the anime page (finished); None = unknown / not finished
    )
    progress_pct: int | None = (
        None  # the anime page's progress line of a started episode (0..100); None = no line
    )
    end_marked: bool = False  # this playback sent the end mark: later saves carry mark_as_restart=yes
    # the player's timecodes from the episode page (``video_intro_start/end``, ``video_outro_start`` in the pview
    # blob), seconds; None = the page has none / they make no sense. Only the episode page knows them, like pview_id.
    intro_start_s: int | None = None
    intro_end_s: int | None = None
    outro_start_s: int | None = None

    @property
    def is_film(self) -> bool:
        return self.kind == "film"

    @property
    def code(self) -> str:
        """Machine label for logs, e.g. ``s2e3`` / ``e13`` / ``f2``."""
        if self.kind == "film":
            return f"f{self.number}"
        return f"s{self.season}e{self.number}" if self.season else f"e{self.number}"


@dataclass(slots=True)
class Season:
    """A group of episodes on the anime page: a numbered season, a named arc (no number) or the films block."""

    number: int | None
    title: str | None = None
    path: str | None = None  # "shingekii-no-kyojin/season-1/" for numbered seasons, else None
    kind: SeasonKind = "season"
    episodes: list[Episode] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Tag:
    """A genre / theme / year link of the anime page: the catalogue filter ``key`` and the site's Russian ``label``."""

    key: str
    label: str


@dataclass(slots=True)
class AnimeDetails:
    """The facts block of the anime page (details card, «ℹ подробнее»): only the page itself knows them.

    ``genres`` / ``themes`` keys are the catalogue's filter keys (``action``, ``shonen``); ``description`` is the
    site's Russian synopsis with the hidden SEO words removed; ``site_rating`` is jut.su's own 1..10 vote average
    (AniList's score is the one on the tiles, this is the fallback)."""

    description: str = ""
    genres: list[Tag] = field(default_factory=list)
    themes: list[Tag] = field(default_factory=list)
    years: list[int] = field(default_factory=list)  # release years listed on the page, oldest first
    original_title: str | None = None  # «Оригинальное название» (romaji)
    age_rating: int | None = None  # 16 for «16+»
    site_rating: float | None = None
    site_votes: int | None = None
    ongoing: bool = False
    fetched_at: str | None = None  # set by the store

    @property
    def year(self) -> int | None:
        return self.years[0] if self.years else None


@dataclass(slots=True)
class Anime:
    slug: str
    title_ru: str
    title_en: str | None = None
    poster_url: str | None = None
    kind: str = "tv"
    category_id: int | None = None  # the site's numeric id (``anime_fs_<id>``, ``pview_category``)
    ongoing: bool = False
    seasons_count: int | None = None
    episode_count: int | None = None
    films_count: int | None = None
    aliases: list[str] = field(default_factory=list)
    seasons: list[Season] = field(default_factory=list)
    updated_at: str | None = None  # when the local catalogue row was refreshed
    in_my_list: bool | None = (
        None  # logged-in catalogue/search block says "in my anime"; None = unknown/no mark
    )
    details: AnimeDetails | None = None  # the anime page's facts block; None when not read from the page

    @property
    def title(self) -> str:
        return self.title_ru or self.title_en or self.slug

    def episodes(self) -> list[Episode]:
        """All non-film episodes in site order (season by season)."""
        return [ep for season in self.seasons if season.kind != "films" for ep in season.episodes]

    def films(self) -> list[Episode]:
        return [ep for season in self.seasons if season.kind == "films" for ep in season.episodes]

    @property
    def has_seasons(self) -> bool:
        return any(season.kind == "season" for season in self.seasons)

    def find_episode(self, number: int, season: int | None = None) -> Episode | None:
        """Episode by number (and season). Without a season the first season listing that number wins."""
        for ep in self.episodes():
            if ep.number == number and (season is None or ep.season == season):
                return ep
        return None

    def neighbour(self, ep: Episode, step: int) -> Episode | None:
        """The episode ``step`` positions after (``+1``) or before (``-1``) ``ep`` in site order, or None."""
        episodes = self.episodes()
        for i, candidate in enumerate(episodes):
            if candidate.path == ep.path:
                j = i + step
                return episodes[j] if 0 <= j < len(episodes) else None
        return None


@dataclass(slots=True)
class QueueItem:
    """One entry of the account's «На очереди» block on jut.su's front page: the exact episode to continue with."""

    slug: str
    episode_path: str  # "sample-quest/season-3/episode-4.html"
    title: str
    episode_label: str  # as the site words it: "4 серия (3 сезон)"
    season: int | None = None
    number: int = 0
    poster_url: str | None = None
    progress_pct: int = 0  # share of the episode already watched (the entry's progress line)
    watched: bool = False
    pview_id: str | None = None  # the widget's ``indabid`` (what the dontshow/watched actions take)
    category: str | None = None  # the widget's ``indabcat``


@dataclass(slots=True)
class AnimeCard:
    """A site-recommended anime («Рекомендации»)."""

    slug: str
    title: str
    poster_url: str | None = None
    blurb: str = ""  # the one-line teaser under the title


@dataclass(slots=True)
class NewEpisodeItem:
    """A freshly released episode of the «Новые серии» block."""

    slug: str
    title: str
    episode_label: str  # "14 серия (2 сезон)"
    episode_path: str
    poster_url: str | None = None  # the episode's preview frame (wide), not the portrait cover


@dataclass(slots=True)
class Home:
    """The account's jut.su front page, in the site's order (``Home()`` = anonymous / nothing parsed)."""

    queue: list[QueueItem] = field(default_factory=list)
    recommendations: list[AnimeCard] = field(default_factory=list)
    new_episodes: list[NewEpisodeItem] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.queue or self.recommendations or self.new_episodes)


@dataclass(slots=True)
class Reply:
    """A localized answer to a command. `text` is the line shown to the user."""

    handled: bool
    text: str
    ok: bool = True
    data: dict = field(default_factory=dict)
    keyboard: list[list[list[str]]] | None = None  # Telegram inline keyboard: rows of [text, callback_data]
    edit: bool = False  # callbacks: edit the message the button sits on instead of sending a new one
    toast: str = ""  # callbacks: short text for answer_callback_query


@dataclass(slots=True)
class PlaybackSession:
    """Snapshot of the current playback session (persisted in the `session` table, pushed to the entities)."""

    id: int
    episode_id: int
    target: str
    player: str
    started_at: str
    state: str
    last_position_s: int = 0
    duration_s: int | None = None
    updated_at: str | None = None
