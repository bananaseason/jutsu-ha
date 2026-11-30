"""The user's library: seasons/episodes with watched marks, recent plays, the "continue watching" lists and the
watched-marks sync with jut.su.

Everything is derived from the local database (``anime``/``episode``/``progress`` plus the ``arcs:<slug>``,
``library.mylist`` and ``library.sync_state`` settings), so the views cost no site request. The only site
traffic is :meth:`Library.sync_anime` (one anime page fetch with the user's session: the page flags the watched
episodes) and :meth:`Library.refresh_mylist` (a few catalogue pages).

Groups. An anime page lists episodes under numbered seasons (``Атака титанов``), under named arcs without a season
(``Ван Пис``: 50 arcs, episode numbers run through) and a films block. ``seasons()`` mirrors that: one group per
numbered season, one per arc (titles come from the ``arcs:<slug>`` setting written by ``Repo.upsert_anime``), one
for films. Group keys are stable strings used in callback data: ``"2"`` (season 2), ``"a7"`` (the 8th arc), ``"a"``
(arc-less episodes), ``"f"`` (films).

"Current" episode of an anime: the live session's episode; else the in-progress episode when it is the most recent
activity; else the first unwatched episode *after the last watched one* (so a few skipped episodes in the middle of
a long run do not become "current"); ``None`` for an anime that was never started or is caught up.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..artwork.models import AnimeMeta
from ..core.details import details_fields
from ..core.models import Anime, Episode, Home, QueueItem
from ..db.repo import Progress, Repo
from ..i18n import t
from ..log import event, get_logger

HA_ITEMS_MAX = 60  # anime in sensor.jutsu_library
HA_ATTR_BUDGET = 15000  # bytes of JSON in the attribute (HA's recorder drops attributes above 16 KiB)
HA_QUEUE_MAX = 40  # «На очереди» entries in sensor.jutsu_library.queue
HA_RECOMMENDATIONS_MAX = 20
HA_NEW_EPISODES_MAX = 20
GENRES_MAX = 4  # genres listed on an item (the tiles and lists only need a hint)
KEY_FILMS = "f"
KEY_ARC_REST = "a"

Rows = list[tuple[Episode, Progress | None]]
HomeSource = Callable[[], Home]
Images = Callable[[Anime | None], dict[str, str | None]]


# --- ratings -------------------------------------------------------------------------------------------------------------
def meta_fields(meta: AnimeMeta | None) -> dict[str, Any]:
    """``rating`` (0..10 from AniList's ``averageScore``, ``None`` while unknown), where it came from
    (``rating_source``: ``anilist`` | ``kitsu``, ``None`` while unknown) and ``genres`` of an item."""
    if meta is None:
        return {"rating": None, "rating_source": None, "genres": []}
    return {"rating": meta.rating, "rating_source": meta.source, "genres": meta.genres[:GENRES_MAX]}


# --- labels ------------------------------------------------------------------------------------------------------------
def ep_label(ep: Episode) -> str:
    """Full label: ``2 сезон, 5 серия`` / ``13 серия`` / ``фильм 2``."""
    if ep.kind == "film":
        return t("episode.label_film", number=ep.number)
    if ep.season:
        return t("episode.label_season", season=ep.season, number=ep.number)
    return t("episode.label", number=ep.number)


def short_label(ep: Episode) -> str:
    """Label inside its group: ``5 серия`` / ``фильм 2``."""
    if ep.kind == "film":
        return t("episode.label_film", number=ep.number)
    return t("episode.label", number=ep.number)


def percent(ep: Episode, p: Progress | None) -> int:
    if p is None:
        return 0
    if p.watched:
        return 100
    duration = p.duration_s or ep.duration_s
    if not duration or p.position_s <= 0:
        return p.site_pct or 0  # a started episode the site's page shows with a progress line only
    return max(0, min(100, round(p.position_s * 100 / duration)))


# --- groups ------------------------------------------------------------------------------------------------------------
@dataclass(slots=True)
class Group:
    key: str
    label: str
    kind: str  # season | arc | films
    season: int | None = None
    rows: Rows = field(default_factory=list)

    @property
    def watched(self) -> int:
        return sum(1 for _, p in self.rows if p is not None and p.watched)

    @property
    def count(self) -> int:
        return len(self.rows)


def split_groups(rows: Rows, arcs: list[dict[str, Any]] | None = None) -> list[Group]:
    """Group the episodes of one anime (repo order: seasons, arc-less, films) as the anime page does."""
    arcs = arcs or []
    groups: dict[str, Group] = {}
    for ep, progress in rows:
        if ep.kind == "film":
            group = groups.setdefault(KEY_FILMS, Group(KEY_FILMS, t("library.films"), "films"))
        elif ep.season:
            group = groups.setdefault(
                str(ep.season),
                Group(str(ep.season), t("library.season", number=ep.season), "season", ep.season),
            )
        else:
            index = next((i for i, a in enumerate(arcs) if a["from"] <= ep.number <= a["to"]), None)
            if index is None:
                group = groups.setdefault(KEY_ARC_REST, Group(KEY_ARC_REST, t("library.episodes"), "arc"))
            else:
                key = f"a{index}"
                group = groups.setdefault(key, Group(key, str(arcs[index]["title"]), "arc"))
        group.rows.append((ep, progress))
    return list(groups.values())


@dataclass(slots=True)
class Analysis:
    """What the library knows about one anime's viewing state."""

    current: Episode | None = None
    current_progress: Progress | None = None
    watched: int = 0
    total: int = 0
    started: bool = False
    last_watched_at: str | None = None  # newest known watch time (never the site-mirrored rows)

    @property
    def watching(self) -> bool:
        return self.started and self.current is not None


def is_site_started(p: Progress | None) -> bool:
    """True for a row that only mirrors the anime page's progress line (nothing played here, not finished)."""
    return p is not None and not p.watched and p.position_s <= 0 and bool(p.site_pct)


def analyse(rows: Rows, live_episode_id: int | None = None, queue_path: str | None = None) -> Analysis:
    """Watched counts and the *current* episode. Order: the live session, the newest activity known here, the
    episode the site's «На очереди» names (``queue_path``: where the site's own player continues), the furthest
    started episode after the last finished one, the first unwatched one after the last finished one."""
    episodes = [(ep, p) for ep, p in rows if ep.kind != "film"]
    result = Analysis(total=len(episodes))
    last_watched_idx = -1
    latest: tuple[str, int] | None = None  # (updated_at, index) of the newest real activity
    for i, (_ep, p) in enumerate(episodes):
        if p is None:
            continue
        if p.watched:
            result.watched += 1
            last_watched_idx = i
        if (p.watched or p.position_s > 0) and p.time_known and (latest is None or p.updated_at >= latest[0]):
            latest = (p.updated_at, i)
    # films count as watched activity for last_watched_at only
    for ep, p in rows:
        active = p is not None and (p.watched or p.position_s > 0) and p.time_known
        if ep.kind == "film" and p is not None and active and (latest is None or p.updated_at > latest[0]):
            latest = (p.updated_at, -1)
    in_progress = [i for i, (_ep, p) in enumerate(episodes) if is_site_started(p)]
    result.started = result.watched > 0 or latest is not None or bool(in_progress)
    result.last_watched_at = latest[0] if latest else None
    live = next(
        ((ep, p) for ep, p in episodes if live_episode_id is not None and ep.id == live_episode_id), None
    )
    if live is not None:
        result.current, result.current_progress = live
        return result
    if latest is not None and latest[1] >= 0:
        ep, p = episodes[latest[1]]
        if p is not None and not p.watched and p.position_s > 0:
            result.current, result.current_progress = ep, p
            return result
    if queue_path:
        queued = next(((ep, p) for ep, p in episodes if ep.path == queue_path), None)
        if queued is not None and not (queued[1] is not None and queued[1].watched):
            result.current, result.current_progress = queued
            return result
    # The anime page's progress lines carry no time: the furthest started episode after the last finished one.
    ahead = [i for i in in_progress if i > last_watched_idx]
    if ahead:
        result.current, result.current_progress = episodes[ahead[-1]]
        return result
    if last_watched_idx >= 0:
        for ep, p in episodes[last_watched_idx + 1 :]:
            if p is None or not p.watched:
                result.current, result.current_progress = ep, p
                break
    return result


# --- the library ----------------------------------------------------------------------------------------------------------
@dataclass(slots=True)
class SyncResult:
    slug: str
    ok: bool = True
    marked: int = 0  # episodes that became watched here
    watched: int = 0
    total: int = 0
    error: str = ""


class Library:
    def __init__(
        self,
        repo: Repo,
        *,
        images: Images,
        live_episode_id: Callable[[], int | None] = lambda: None,
        home: HomeSource = Home,
        log: logging.Logger | None = None,
    ) -> None:
        self.repo = repo
        self._images = images
        self._live = live_episode_id
        self._home = home  # the last front page the service fetched (``Home()`` until the first fetch)
        self.log = log or get_logger("library")

    # --- one anime -------------------------------------------------------------------------------------------------
    async def groups(self, slug: str) -> list[Group]:
        rows = (await self.repo.episodes_with_progress([slug])).get(slug, [])
        return split_groups(rows, await self.repo.get_arcs(slug))

    async def analysis(self, slug: str) -> Analysis:
        rows = (await self.repo.episodes_with_progress([slug])).get(slug, [])
        return analyse(rows, self._live(), self.queue_path(slug))

    async def seasons(self, slug: str, *, group: str | None = None) -> list[dict[str, Any]]:
        """``[{key, label, kind, season, count, watched, episodes: [{id, number, label, watched, progress_pct,
        current}]}]``; ``group`` limits the answer to one group key."""
        rows = (await self.repo.episodes_with_progress([slug])).get(slug, [])
        current = analyse(rows, self._live(), self.queue_path(slug)).current
        out: list[dict[str, Any]] = []
        for g in split_groups(rows, await self.repo.get_arcs(slug)):
            if group is not None and g.key != group:
                continue
            out.append(
                {
                    "key": g.key,
                    "label": g.label,
                    "kind": g.kind,
                    "season": g.season,
                    "count": g.count,
                    "watched": g.watched,
                    "episodes": [
                        {
                            "id": ep.id,
                            "number": ep.number,
                            "label": short_label(ep),
                            "watched": bool(p and p.watched),
                            "progress_pct": percent(ep, p),
                            "current": current is not None and ep.id == current.id,
                        }
                        for ep, p in g.rows
                    ],
                }
            )
        return out

    async def anime_view(self, slug: str, *, group: str | None = None) -> dict[str, Any] | None:
        """``GET /library/{slug}``: the anime header plus ``seasons()``; None when the anime is unknown."""
        anime = await self.repo.get_anime(slug, with_episodes=False)
        if anime is None:
            return None
        rows = (await self.repo.episodes_with_progress([slug])).get(slug, [])
        info = analyse(rows, self._live(), self.queue_path(slug))
        meta = await self.repo.get_meta(slug)
        facts = details_fields(anime, await self.repo.get_details(slug), meta, episodes=info.total)
        first = next((ep for ep, _ in rows if ep.kind != "film"), rows[0][0] if rows else None)
        view = {
            "slug": slug,
            "title": anime.title,
            "title_en": anime.title_en or None,
            **self._images(anime),
            **meta_fields(meta),
            **facts,  # the details card: rating (AniList, else jut.su), the page's Russian genres, description …
            "following": await self.repo.get_follow(slug) is not None,
            "watching": info.watching,
            "last_watched_at": info.last_watched_at,
            "current": self._current(info),
            "count": info.total,
            "watched": info.watched,
            "first_episode_id": first.id if first is not None else None,
            "seasons": await self.seasons(slug, group=group),
        }
        return view

    def _current(self, info: Analysis, *, ha: bool = False) -> dict[str, Any] | None:
        if info.current is None:
            return None
        base: dict[str, Any] = {
            "episode_label": ep_label(info.current),
            "progress_pct": percent(info.current, info.current_progress),
        }
        if not ha:
            base["episode_id"] = info.current.id
        return base

    # --- HA payload --------------------------------------------------------------------------------------------------
    async def items(self, limit: int = HA_ITEMS_MAX, budget: int = HA_ATTR_BUDGET) -> list[dict[str, Any]]:
        """``sensor.jutsu_library`` items: no episode lists, size-capped."""
        slugs = await self.repo.library_slugs()
        bulk = await self.repo.episodes_with_progress(slugs)
        follows = {f.anime_slug for f in await self.repo.list_follows()}
        metas = await self.repo.get_metas(slugs)
        live = self._live()
        entries: list[dict[str, Any]] = []
        for slug in slugs:
            anime = await self.repo.get_anime(slug, with_episodes=False)
            if anime is None:
                continue
            rows = bulk.get(slug, [])
            info = analyse(rows, live, self.queue_path(slug))
            entries.append(
                {
                    "slug": slug,
                    "title": anime.title,
                    "title_en": anime.title_en or None,
                    **self._images(anime),
                    **meta_fields(metas.get(slug)),
                    "seasons": ha_seasons(split_groups(rows, await self.repo.get_arcs(slug))),
                    "current": self._current(info, ha=True),
                    "watching": info.watching,
                    "following": slug in follows,
                    "last_watched_at": info.last_watched_at,
                }
            )
        entries.sort(key=lambda e: e["title"])
        entries.sort(key=lambda e: not e["following"])
        entries.sort(key=lambda e: e["last_watched_at"] or "", reverse=True)
        entries.sort(key=lambda e: not e["watching"])
        entries = entries[:limit]
        while entries and len(json.dumps(entries, ensure_ascii=False)) > budget:
            entries.pop()
        return entries

    async def marks(self, slugs: list[str]) -> dict[str, dict[str, Any]]:
        """Viewing state of the given anime the library knows (progress, a follow or «Мои аниме»); the others are
        absent. ``{slug: {seasons, current, watching}}`` — what a catalogue tile needs for its ✓ / % marks."""
        wanted = set(slugs)
        known = [s for s in await self.repo.library_slugs() if s in wanted]
        if not known:
            return {}
        bulk = await self.repo.episodes_with_progress(known)
        live = self._live()
        out: dict[str, dict[str, Any]] = {}
        for slug in known:
            rows = bulk.get(slug, [])
            info = analyse(rows, live, self.queue_path(slug))
            out[slug] = {
                "seasons": ha_seasons(split_groups(rows, await self.repo.get_arcs(slug))),
                "current": self._current(info, ha=True),
                "watching": info.watching,
            }
        return out

    # --- recent / watching ---------------------------------------------------------------------------------------
    async def recent(self, limit: int = 10, *, per_anime: bool = True) -> list[dict[str, Any]]:
        """Last watched/played episodes, newest first: ``{slug, title, poster, banner, episode_id, episode_label,
        progress_pct, position_s, watched, watched_at, resume_episode_id}`` (``resume_episode_id`` = the same
        episode while unfinished, else the next one)."""
        out: list[dict[str, Any]] = []
        rows = await self.repo.recent_progress(limit, per_anime=per_anime)
        metas = await self.repo.get_metas([ep.anime_slug for ep, _ in rows])
        for ep, p in rows:
            anime = await self.repo.get_anime(ep.anime_slug, with_episodes=False)
            if anime is None:
                continue
            out.append(
                {
                    "slug": anime.slug,
                    "title": anime.title,
                    **self._images(anime),
                    **meta_fields(metas.get(anime.slug)),
                    "episode_id": ep.id,
                    "episode_label": ep_label(ep),
                    "progress_pct": percent(ep, p),
                    "position_s": p.position_s,
                    "watched": p.watched,
                    "watched_at": p.updated_at,
                    "resume_episode_id": await self._resume_id(ep, p),
                }
            )
        return out

    async def _resume_id(self, ep: Episode, p: Progress) -> int | None:
        if not p.watched:
            return ep.id
        rows = (await self.repo.episodes_with_progress([ep.anime_slug])).get(ep.anime_slug, [])
        flat = [e for e, _ in rows if e.kind == ep.kind]
        for i, e in enumerate(flat):
            if e.id == ep.id and i + 1 < len(flat):
                return flat[i + 1].id
        return ep.id

    async def site_watching_list(self, limit: int = 30) -> list[dict[str, Any]]:
        """The "continue watching" list the site's marks give: started anime with a next unwatched episode.

        jut.su has no page for it; it is derived from the watched marks synced into ``progress`` (see
        :meth:`sync_anime`) over the followed / recently played / "my anime" titles. Newest activity first, the
        ones without a known time last.
        """
        slugs = await self.repo.library_slugs()
        bulk = await self.repo.episodes_with_progress(slugs)
        metas = await self.repo.get_metas(slugs)
        out: list[dict[str, Any]] = []
        for slug in slugs:
            info = analyse(bulk.get(slug, []), self._live(), self.queue_path(slug))
            anime = await self.repo.get_anime(slug, with_episodes=False)
            if anime is None or not info.watching or info.current is None:
                continue
            out.append({**self._watching_item(anime, info, source="site"), **meta_fields(metas.get(slug))})
        out.sort(key=lambda i: i["title"])
        out.sort(key=lambda i: i["last_watched_at"] or "", reverse=True)
        return out[:limit]

    async def watching(self, limit: int = 10) -> list[dict[str, Any]]:
        """The user's real «На очереди» list in the site's order (``source: "queue"``); only when the site gave
        nothing: local in-progress episodes first (exact positions), then the list derived from the watched marks."""
        queue = await self.queue_items(limit)
        if queue:
            return queue
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        items = await self.repo.continue_watching(limit=limit)
        metas = await self.repo.get_metas([it.anime.slug for it in items])
        for it in items:
            out.append(
                {
                    "slug": it.anime.slug,
                    "title": it.anime.title,
                    **self._images(it.anime),
                    **meta_fields(metas.get(it.anime.slug)),
                    "episode_id": it.episode.id,
                    "season": it.episode.season,
                    "episode": it.episode.number,
                    "episode_label": ep_label(it.episode),
                    "progress_pct": percent(it.episode, it.progress),
                    "position_s": it.progress.position_s,
                    "last_watched_at": it.progress.updated_at if it.progress.time_known else None,
                    "source": "local",
                }
            )
            seen.add(it.anime.slug)
        for item in await self.site_watching_list(limit=limit * 3):
            if item["slug"] not in seen:
                out.append(item)
        return out[:limit]

    # --- the site's front page ----------------------------------------------------------------------------
    def queue_entry(self, slug: str) -> QueueItem | None:
        return next((q for q in self._home().queue if q.slug == slug), None)

    def queue_path(self, slug: str) -> str | None:
        """The episode the site's «На очереди» continues ``slug`` with (None when it is not queued)."""
        entry = self.queue_entry(slug)
        return entry.episode_path if entry is not None else None

    async def queue_items(self, limit: int = HA_QUEUE_MAX) -> list[dict[str, Any]]:
        """«На очереди», site order: the ``items`` shape (what the dashboard's tile template reads) plus
        ``episode_label`` (the site's wording), ``episode_path``, ``progress_pct`` and ``watched``; also the
        ``watching`` item keys (``episode_id`` when the episode is known locally, ``season``, ``episode``)."""
        follows = {f.anime_slug for f in await self.repo.list_follows()}
        queue = self._home().queue[: max(0, limit)]
        metas = await self.repo.get_metas([q.slug for q in queue])
        out: list[dict[str, Any]] = []
        for q in queue:
            anime = await self.repo.get_anime(q.slug, with_episodes=False)
            known = await self.repo.get_episode_by_path(q.episode_path)
            progress = await self.repo.get_progress(known.id) if known is not None and known.id else None
            out.append(
                {
                    "slug": q.slug,
                    "title": q.title,
                    "title_en": (anime.title_en if anime else None) or None,
                    **self._card_images(q.slug, q.title, q.poster_url, anime),
                    **meta_fields(metas.get(q.slug)),
                    "seasons": [],
                    "current": {"episode_label": q.episode_label, "progress_pct": q.progress_pct},
                    "watching": True,
                    "following": q.slug in follows,
                    "last_watched_at": None,
                    "episode_label": q.episode_label,
                    "episode_path": q.episode_path,
                    "progress_pct": q.progress_pct,
                    "watched": q.watched,
                    "episode_id": known.id if known is not None else None,
                    "season": q.season,
                    "episode": q.number,
                    "position_s": progress.position_s if progress else 0,
                    "source": "queue",
                }
            )
        return out

    async def recommendation_items(self, limit: int = HA_RECOMMENDATIONS_MAX) -> list[dict[str, Any]]:
        """«Рекомендации»: ``{slug, title, poster, banner, blurb, following}``, site order."""
        follows = {f.anime_slug for f in await self.repo.list_follows()}
        cards = self._home().recommendations[: max(0, limit)]
        metas = await self.repo.get_metas([c.slug for c in cards])
        return [
            {
                "slug": c.slug,
                "title": c.title,
                **self._card_images(c.slug, c.title, c.poster_url, None),
                **meta_fields(metas.get(c.slug)),
                "blurb": c.blurb,
                "following": c.slug in follows,
            }
            for c in cards
        ]

    async def new_episode_items(self, limit: int = HA_NEW_EPISODES_MAX) -> list[dict[str, Any]]:
        """«Новые серии»: ``{slug, title, poster, banner, episode_label, episode_path, preview}``, site order. The
        poster is the anime's portrait cover; the page's own picture is a wide preview frame, kept as ``preview``."""
        out: list[dict[str, Any]] = []
        fresh = self._home().new_episodes[: max(0, limit)]
        metas = await self.repo.get_metas([n.slug for n in fresh])
        for n in fresh:
            anime = await self.repo.get_anime(n.slug, with_episodes=False)
            out.append(
                {
                    "slug": n.slug,
                    "title": n.title,
                    **self._card_images(
                        n.slug, n.title, (anime.poster_url if anime else None) or n.poster_url, anime
                    ),
                    **meta_fields(metas.get(n.slug)),
                    "episode_label": n.episode_label,
                    "episode_path": n.episode_path,
                    "preview": n.poster_url,
                }
            )
        return out

    async def home_view(self) -> dict[str, Any]:
        """``GET /library/home``: the three blocks of the user's front page."""
        return {
            "queue": await self.queue_items(),
            "recommendations": await self.recommendation_items(),
            "new_episodes": await self.new_episode_items(),
        }

    def _card_images(
        self, slug: str, title: str, poster: str | None, anime: Anime | None
    ) -> dict[str, str | None]:
        """``poster`` / ``banner`` proxy URLs of a tile; an anime the catalogue does not know still gets them (the
        service registers the site's thumbnail for it with the proxy, see ``Service._register_home``)."""
        if anime is not None and anime.poster_url:
            return self._images(anime)
        return self._images(Anime(slug=slug, title_ru=title, poster_url=poster))

    def _watching_item(self, anime: Anime, info: Analysis, *, source: str) -> dict[str, Any]:
        ep = info.current
        assert ep is not None
        return {
            "slug": anime.slug,
            "title": anime.title,
            **self._images(anime),
            "episode_id": ep.id,
            "season": ep.season,
            "episode": ep.number,
            "episode_label": ep_label(ep),
            "progress_pct": percent(ep, info.current_progress),
            "position_s": info.current_progress.position_s if info.current_progress else 0,
            "last_watched_at": info.last_watched_at,
            "source": source,
        }

    # --- site sync ------------------------------------------------------------------------------------------------
    async def sync_anime(self, site: Any, slug: str) -> SyncResult:
        """Fetch the anime page with the user's session and mirror its watched marks into ``progress``.

        The marks only ever add: a local position newer than the site mark is kept (``Repo.mirror_site_watched``).
        Raises the site's errors (``LoginExpired``, ``SiteError``); the caller decides what to tell the user.
        """
        anime = await site.anime(slug)
        before = await self._watched_count(slug)
        await self.repo.upsert_anime(anime)  # mirrors the marks, refreshes episodes/arcs
        await self.repo.mark_synced(slug)
        after = await self._watched_count(slug)
        total = len(anime.episodes())
        result = SyncResult(slug, marked=max(0, after - before), watched=after, total=total)
        event(self.log, "library.synced", slug=slug, marked=result.marked, watched=after, total=total)
        return result

    async def _watched_count(self, slug: str) -> int:
        rows = (await self.repo.episodes_with_progress([slug])).get(slug, [])
        return sum(1 for ep, p in rows if ep.kind != "film" and p is not None and p.watched)

    async def refresh_mylist(self, site: Any, max_pages: int) -> list[str]:
        """Add the anime the catalogue marks as "in my anime" to the library (never removes)."""
        if max_pages <= 0:
            return []
        found = await site.my_list(max_pages=max_pages)
        for anime in found:
            await self.repo.upsert_anime(anime)  # titles/posters; no episode list on catalogue blocks
        merged = sorted(set(await self.repo.get_mylist()) | {a.slug for a in found})
        await self.repo.set_mylist(merged)
        return [a.slug for a in found]

    async def sync_candidates(self, limit: int) -> list[str]:
        """Who to sync next: followed first, then recently played, then the rest of "my anime"; inside a tier the
        never-synced and longest-unsynced titles come first."""
        state = await self.repo.get_sync_state()
        tiers: list[list[str]] = [
            [f.anime_slug for f in await self.repo.list_follows()],
            [ep.anime_slug for ep, _ in await self.repo.recent_progress(10)],
            await self.repo.get_mylist(),
        ]
        out: list[str] = []
        known = set(await self.repo.library_slugs()) | {a.slug for a in await self.repo.list_anime()}
        for tier in tiers:
            fresh = sorted(
                {s for s in tier if s in known and s not in out}, key=lambda s: (state.get(s, ""), s)
            )
            out.extend(fresh)
        return out[: max(0, limit)]


def ha_seasons(groups: list[Group]) -> list[dict[str, Any]]:
    """Compact group list for HA attributes: numbered seasons, all arcs as one group, films."""
    out: list[dict[str, Any]] = []
    arc: dict[str, Any] | None = None
    for g in groups:
        if g.kind == "arc":
            if arc is None:
                arc = {"label": t("library.episodes"), "count": 0, "watched": 0}
                out.append(arc)
            arc["count"] += g.count
            arc["watched"] += g.watched
        else:
            out.append({"label": g.label, "count": g.count, "watched": g.watched})
    return out
