"""Typed repository over the tables in schema.sql (aiosqlite); migrations via ``PRAGMA user_version``.

Every method is a small, explicit query; the service never writes SQL. Timestamps are ISO-8601 UTC strings
produced by the injectable ``clock`` so tests are deterministic.

Episodes are keyed by ``path`` (the stable site-side identity); ``episode.id`` is a local integer assigned on
first insert and written back into the :class:`Episode` objects passed to :meth:`Repo.upsert_episodes`, so the
service, tracker and watcher can reference progress/sessions/notifications by ``Episode.id``. The site's
``pview_id``/``category`` are remembered once an episode page was fetched.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from ..artwork.models import AnimeMeta, Artwork
from ..core.matching import MIN_ALIAS_CHARS, compact_length, normalize
from ..core.models import Anime, AnimeDetails, Episode, PlaybackSession, Season, Source, Tag
from ..notify.watcher import FollowEntry, QueuedNotification

SCHEMA_DIR = Path(__file__).parent
MIGRATIONS = [  # index i applies when user_version == i
    SCHEMA_DIR / "schema.sql",
    SCHEMA_DIR / "schema_002_artwork.sql",
    SCHEMA_DIR / "schema_003_alias.sql",
    SCHEMA_DIR / "schema_004_anime_meta.sql",
    SCHEMA_DIR / "schema_005_anime_details.sql",
    SCHEMA_DIR / "schema_006_anilist_match.sql",
    SCHEMA_DIR / "schema_007_anime_titles.sql",
    SCHEMA_DIR / "schema_008_site_progress.sql",
]


UNKNOWN_TIME = (
    "1970-01-01T00:00:00+00:00"  # progress.updated_at of rows learned from the site (when is unknown)
)
SETTING_ARCS = "arcs:"  # + slug -> [{"title", "from", "to"}]: arc headings of an arc-structured anime page
SETTING_MYLIST = "library.mylist"  # JSON list of slugs the catalogue marks as "in my anime"
SETTING_SYNC_STATE = "library.sync_state"  # JSON {slug: iso time of the last watched-marks sync}


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


@dataclass(slots=True)
class Progress:
    episode_id: int
    position_s: int
    duration_s: int | None
    watched: bool
    updated_at: str
    synced_at: str | None = None
    site_pct: int | None = None  # the anime page's progress line of a started episode (no position behind it)

    @property
    def ratio(self) -> float:
        if not self.duration_s:
            return 0.0
        return min(1.0, self.position_s / self.duration_s)

    @property
    def time_known(self) -> bool:
        """False for rows mirrored from the site's watched marks: they carry no real watch time."""
        return self.updated_at > UNKNOWN_TIME


@dataclass(slots=True)
class AnilistMatch:
    """One row of ``anilist_match`` (migration 6)."""

    slug: str
    anilist_id: int | None
    strategy: str | None
    score: float | None
    matched_at: str | None
    tried_at: str


@dataclass(slots=True)
class Follow:
    anime_slug: str
    since: str
    last_seen_episode_id: int | None
    notify: bool = True


@dataclass(slots=True)
class ContinueItem:
    anime: Anime
    episode: Episode
    progress: Progress


class Repo:
    def __init__(self, db: aiosqlite.Connection, *, clock: Callable[[], datetime] = utcnow) -> None:
        self._db = db
        self._clock = clock

    # --- lifecycle ------------------------------------------------------------------------------------------

    @classmethod
    async def open(cls, path: Path | str, *, clock: Callable[[], datetime] = utcnow) -> Repo:
        p = str(path)
        if p != ":memory:":
            Path(p).expanduser().parent.mkdir(parents=True, exist_ok=True)
            p = str(Path(p).expanduser())
        db = await aiosqlite.connect(p)
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA foreign_keys = ON")
        await db.execute("PRAGMA journal_mode = WAL")
        repo = cls(db, clock=clock)
        await repo.migrate()
        return repo

    async def close(self) -> None:
        await self._db.close()

    async def migrate(self) -> int:
        cur = await self._db.execute("PRAGMA user_version")
        row = await cur.fetchone()
        version = int(row[0]) if row else 0
        while version < len(MIGRATIONS):
            script = await asyncio.to_thread(MIGRATIONS[version].read_text, encoding="utf-8")
            await self._db.executescript(script)
            version += 1
        await self._db.commit()
        return version

    def _now(self) -> str:
        return iso(self._clock())

    # --- anime / episodes ------------------------------------------------------------------------------------

    async def upsert_anime(self, anime: Anime) -> None:
        await self._db.execute(
            """INSERT INTO anime(slug, title_ru, title_en, poster_url, kind, aliases, episode_count, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(slug) DO UPDATE SET title_ru=excluded.title_ru,
                 title_en=CASE WHEN excluded.title_en != '' THEN excluded.title_en ELSE anime.title_en END,
                 poster_url=excluded.poster_url, kind=excluded.kind, aliases=excluded.aliases,
                 episode_count=excluded.episode_count, updated_at=excluded.updated_at""",
            (
                anime.slug,
                anime.title_ru,
                anime.title_en or "",
                anime.poster_url or "",
                anime.kind,
                json.dumps(anime.aliases, ensure_ascii=False),
                anime.episode_count if anime.episode_count is not None else (len(anime.episodes()) or None),
                self._now(),
            ),
        )
        if anime.seasons:
            await self.upsert_episodes(anime.slug, anime.episodes() + anime.films())
            await self.set_setting(SETTING_ARCS + anime.slug, _arc_ranges(anime))
        if anime.details is not None:
            await self._write_details(anime.slug, anime.details)
        await self._db.commit()

    # --- anime page facts (migration 5) ----------------------------------------------------------------------

    async def _write_details(self, slug: str, d: AnimeDetails) -> None:
        d.fetched_at = self._now()
        await self._db.execute(
            """INSERT INTO anime_details(slug, description, genres, themes, years, original_title, age_rating,
                                         site_rating, site_votes, ongoing, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(slug) DO UPDATE SET description=excluded.description, genres=excluded.genres,
                 themes=excluded.themes, years=excluded.years, original_title=excluded.original_title,
                 age_rating=excluded.age_rating, site_rating=excluded.site_rating, site_votes=excluded.site_votes,
                 ongoing=excluded.ongoing, fetched_at=excluded.fetched_at""",
            (
                slug,
                d.description,
                _tags_json(d.genres),
                _tags_json(d.themes),
                json.dumps(d.years),
                d.original_title,
                d.age_rating,
                d.site_rating,
                d.site_votes,
                int(d.ongoing),
                d.fetched_at,
            ),
        )
        await self._write_titles(slug, "jutsu", [d.original_title or ""])

    async def get_details(self, slug: str) -> AnimeDetails | None:
        """The anime page's facts as last read (None until the page was read once since migration 5)."""
        cur = await self._db.execute("SELECT * FROM anime_details WHERE slug = ?", (slug,))
        row = await cur.fetchone()
        if row is None:
            return None
        return AnimeDetails(
            description=row["description"] or "",
            genres=_tags_of(row["genres"]),
            themes=_tags_of(row["themes"]),
            years=[int(y) for y in json.loads(row["years"] or "[]")],
            original_title=row["original_title"],
            age_rating=row["age_rating"],
            site_rating=row["site_rating"],
            site_votes=row["site_votes"],
            ongoing=bool(row["ongoing"]),
            fetched_at=row["fetched_at"],
        )

    async def upsert_episodes(self, slug: str, episodes: list[Episode]) -> None:
        """Insert/refresh by ``path``; writes the local ``id`` back into every passed Episode.

        An Episode that already carries an ``id`` keeps it when its path is new (fakes build their own ids);
        for a known path the stored id wins.

        A site-side ``watched`` mark (anime page, logged in) is mirrored into ``progress`` as synced
        (:meth:`mirror_site_watched`: no watch time is invented and a local position is never overwritten).
        """
        await self._db.executemany(
            """INSERT INTO episode(id, anime_slug, season, number, kind, title, path, pview_id, category,
                                   duration_s, published_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(path) DO UPDATE SET anime_slug=excluded.anime_slug, season=excluded.season,
                 number=excluded.number, kind=excluded.kind,
                 title=CASE WHEN excluded.title != '' THEN excluded.title ELSE episode.title END,
                 pview_id=COALESCE(excluded.pview_id, episode.pview_id),
                 category=COALESCE(excluded.category, episode.category),
                 duration_s=COALESCE(excluded.duration_s, episode.duration_s),
                 published_at=COALESCE(excluded.published_at, episode.published_at)""",
            [_episode_row(slug, e) for e in episodes],
        )
        await self._db.commit()
        for e in episodes:
            cur = await self._db.execute("SELECT id FROM episode WHERE path = ?", (e.path,))
            row = await cur.fetchone()
            e.id = int(row["id"]) if row else None
        await self.mirror_site_watched([e.id for e in episodes if e.watched is True and e.id is not None])
        await self.mirror_site_progress(
            {e.id: e.progress_pct for e in episodes if e.progress_pct is not None and e.id is not None}
        )

    async def mirror_site_watched(self, episode_ids: list[int]) -> int:
        """Record the site's "watched" marks; returns how many episodes became watched here.

        A missing progress row is created with ``updated_at = UNKNOWN_TIME`` (the site does not say when), an
        existing row without position just gets ``watched``; a row with a local position (the episode is being
        watched or was re-watched here) is left alone: the local position is newer than any site mark.
        """
        now = self._now()
        changed = 0
        for eid in episode_ids:
            current = await self.get_progress(eid)
            if current is None:
                await self._db.execute(
                    """INSERT INTO progress(episode_id, position_s, duration_s, watched, updated_at, synced_at)
                       VALUES (?, 0, NULL, 1, ?, ?)""",
                    (eid, UNKNOWN_TIME, now),
                )
            elif current.watched or current.position_s > 0:
                continue
            else:
                await self._db.execute(
                    "UPDATE progress SET watched = 1, site_pct = NULL, synced_at = ? WHERE episode_id = ?",
                    (now, eid),
                )
            changed += 1
        await self._db.commit()
        return changed

    async def mirror_site_progress(self, percents: dict[int, int]) -> int:
        """Record the progress lines of the site's anime page (``{episode_id: percent}``); returns the rows changed.

        The site shows a share, not a position: a missing progress row is created with ``position_s = 0`` and
        ``updated_at = UNKNOWN_TIME``, an existing one without a position or a watched mark only gets ``site_pct``.
        A row with a local position or a watched mark is left alone: what was played here is newer than the page.
        """
        now = self._now()
        changed = 0
        for eid, pct in percents.items():
            current = await self.get_progress(eid)
            if current is None:
                await self._db.execute(
                    """INSERT INTO progress(episode_id, position_s, duration_s, watched, updated_at, synced_at,
                                            site_pct)
                       VALUES (?, 0, NULL, 0, ?, ?, ?)""",
                    (eid, UNKNOWN_TIME, now, pct),
                )
            elif current.watched or current.position_s > 0 or current.site_pct == pct:
                continue
            else:
                await self._db.execute(
                    "UPDATE progress SET site_pct = ?, synced_at = ? WHERE episode_id = ?", (pct, now, eid)
                )
            changed += 1
        await self._db.commit()
        return changed

    async def set_episode_site_ids(self, episode_id: int, pview_id: str | None, category: str | None) -> None:
        """Remember the site's player ids once an episode page was fetched."""
        await self._db.execute(
            """UPDATE episode SET pview_id = COALESCE(?, pview_id), category = COALESCE(?, category)
               WHERE id = ?""",
            (pview_id, category, episode_id),
        )
        await self._db.commit()

    async def get_episode_by_path(self, path: str) -> Episode | None:
        cur = await self._db.execute("SELECT * FROM episode WHERE path = ?", (path.lstrip("/"),))
        row = await cur.fetchone()
        return _episode(row) if row else None

    async def get_anime(self, slug: str, *, with_episodes: bool = True) -> Anime | None:
        cur = await self._db.execute("SELECT * FROM anime WHERE slug = ?", (slug,))
        row = await cur.fetchone()
        if row is None:
            return None
        anime = self._anime(row)
        if with_episodes:
            anime.seasons = _group_seasons(await self.list_episodes(slug))
        return anime

    async def list_anime(self, *, alt_titles: bool = True) -> list[Anime]:
        """The catalogue the matcher reads: every anime with its alternative titles (``anime_title``) appended to
        ``aliases``. A title that is already the Russian / English title of the anime is dropped, and so is one that
        is the own title of *another* anime: «Bleach» as a synonym of the sequel must not make «bleach» ambiguous.
        ``alt_titles=False`` is the catalogue as it was before the alternative titles: the anime's own titles and
        the aliases of its row only (a bare word the user types, no command word, is decided on those alone)."""
        cur = await self._db.execute("SELECT * FROM anime ORDER BY title_ru")
        animes = [self._anime(r) for r in await cur.fetchall()]
        extra = await self._alt_titles() if alt_titles else {}
        if not extra:
            return animes
        owners: dict[str, set[str]] = {}
        for a in animes:
            for own in (a.title_ru, a.title_en or ""):
                if norm := normalize(own):
                    owners.setdefault(norm, set()).add(a.slug)
        for a in animes:
            known = {normalize(x) for x in (a.title_ru, a.title_en or "", *a.aliases)}
            for norm, title in extra.get(a.slug, ()):
                if norm in known or owners.get(norm, set()) - {a.slug}:
                    continue
                known.add(norm)
                a.aliases.append(title)
        return animes

    async def list_episodes(self, slug: str) -> list[Episode]:
        cur = await self._db.execute(
            """SELECT * FROM episode WHERE anime_slug = ?
               ORDER BY kind = 'film', COALESCE(season, 0), number""",
            (slug,),
        )
        return [_episode(r) for r in await cur.fetchall()]

    async def get_episode(self, episode_id: int) -> Episode | None:
        cur = await self._db.execute("SELECT * FROM episode WHERE id = ?", (episode_id,))
        row = await cur.fetchone()
        return _episode(row) if row else None

    async def find_episode(self, slug: str, season: int | None, number: int) -> Episode | None:
        if season is None:
            cur = await self._db.execute(
                """SELECT * FROM episode WHERE anime_slug = ? AND number = ? AND kind = 'episode'
                   ORDER BY COALESCE(season, 0) LIMIT 1""",
                (slug, number),
            )
        else:
            cur = await self._db.execute(
                "SELECT * FROM episode WHERE anime_slug = ? AND season = ? AND number = ? AND kind = 'episode'",
                (slug, season, number),
            )
        row = await cur.fetchone()
        return _episode(row) if row else None

    async def set_episode_duration(self, episode_id: int, duration_s: int) -> None:
        await self._db.execute("UPDATE episode SET duration_s = ? WHERE id = ?", (duration_s, episode_id))
        await self._db.commit()

    # --- sources (short-lived cache) ---------------------------------------------------------------------------

    async def cache_sources(self, sources: list[Source]) -> None:
        now = self._now()
        await self._db.executemany(
            """INSERT INTO source(episode_id, quality, url, fetched_at, expires_at) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(episode_id, quality) DO UPDATE SET url=excluded.url, fetched_at=excluded.fetched_at,
                 expires_at=excluded.expires_at""",
            [
                (s.episode_id, s.quality, s.url, s.fetched_at or now, s.expires_at)
                for s in sources
                if s.episode_id is not None
            ],
        )
        await self._db.commit()

    async def get_sources(self, episode_id: int) -> list[Source]:
        cur = await self._db.execute(
            "SELECT * FROM source WHERE episode_id = ? ORDER BY quality DESC", (episode_id,)
        )
        return [
            Source(
                r["quality"],
                r["url"],
                episode_id=r["episode_id"],
                fetched_at=r["fetched_at"],
                expires_at=r["expires_at"],
            )
            for r in await cur.fetchall()
        ]

    async def clear_sources(self, episode_id: int) -> None:
        await self._db.execute("DELETE FROM source WHERE episode_id = ?", (episode_id,))
        await self._db.commit()

    # --- progress -------------------------------------------------------------------------------------------

    async def get_progress(self, episode_id: int) -> Progress | None:
        cur = await self._db.execute("SELECT * FROM progress WHERE episode_id = ?", (episode_id,))
        row = await cur.fetchone()
        return _progress(row) if row else None

    async def set_progress(
        self,
        episode_id: int,
        position_s: int,
        duration_s: int | None,
        *,
        watched: bool | None = None,
        synced: bool = False,
    ) -> Progress:
        now = self._now()
        current = await self.get_progress(episode_id)
        if watched is None:
            watched = current.watched if current else False
        if duration_s is None and current:
            duration_s = current.duration_s
        synced_at = now if synced else (current.synced_at if current else None)
        await self._db.execute(
            """INSERT INTO progress(episode_id, position_s, duration_s, watched, updated_at, synced_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(episode_id) DO UPDATE SET position_s=excluded.position_s, duration_s=excluded.duration_s,
                 watched=excluded.watched, updated_at=excluded.updated_at, synced_at=excluded.synced_at""",
            (episode_id, int(position_s), duration_s, int(bool(watched)), now, synced_at),
        )
        await self._db.commit()
        return Progress(episode_id, int(position_s), duration_s, bool(watched), now, synced_at)

    async def mark_watched(self, episode_id: int, *, synced: bool = False) -> None:
        current = await self.get_progress(episode_id)
        pos = current.position_s if current else 0
        dur = current.duration_s if current else None
        await self.set_progress(episode_id, pos, dur, watched=True, synced=synced)

    async def list_progress(self, slug: str) -> dict[int, Progress]:
        cur = await self._db.execute(
            "SELECT p.* FROM progress p JOIN episode e ON e.id = p.episode_id WHERE e.anime_slug = ?", (slug,)
        )
        return {r["episode_id"]: _progress(r) for r in await cur.fetchall()}

    async def continue_watching(self, limit: int = 6) -> list[ContinueItem]:
        """Most recently touched unwatched in-progress episode per anime, newest first."""
        cur = await self._db.execute(
            """SELECT p.*, e.anime_slug FROM progress p JOIN episode e ON e.id = p.episode_id
               WHERE p.watched = 0 AND p.position_s > 0 ORDER BY p.updated_at DESC"""
        )
        items: list[ContinueItem] = []
        seen: set[str] = set()
        for row in await cur.fetchall():
            slug = row["anime_slug"]
            if slug in seen:
                continue
            seen.add(slug)
            anime = await self.get_anime(slug, with_episodes=False)
            episode = await self.get_episode(row["episode_id"])
            if anime and episode:
                items.append(ContinueItem(anime, episode, _progress(row)))
            if len(items) >= limit:
                break
        return items

    async def last_progress(self, slug: str) -> Progress | None:
        cur = await self._db.execute(
            """SELECT p.* FROM progress p JOIN episode e ON e.id = p.episode_id
               WHERE e.anime_slug = ? ORDER BY p.updated_at DESC LIMIT 1""",
            (slug,),
        )
        row = await cur.fetchone()
        return _progress(row) if row else None

    async def recent_progress(
        self, limit: int = 10, *, per_anime: bool = True
    ) -> list[tuple[Episode, Progress]]:
        """Episodes watched or played here, newest first (rows without a real watch time are skipped).

        ``per_anime`` keeps only the latest episode of every anime.
        """
        cur = await self._db.execute(
            """SELECT p.*, e.anime_slug FROM progress p JOIN episode e ON e.id = p.episode_id
               WHERE p.updated_at > ? AND (p.watched = 1 OR p.position_s > 0)
               ORDER BY p.updated_at DESC, p.episode_id DESC""",
            (UNKNOWN_TIME,),
        )
        out: list[tuple[Episode, Progress]] = []
        seen: set[str] = set()
        for row in await cur.fetchall():
            if per_anime and row["anime_slug"] in seen:
                continue
            seen.add(row["anime_slug"])
            ep = await self.get_episode(row["episode_id"])
            if ep is not None:
                out.append((ep, _progress(row)))
            if len(out) >= limit:
                break
        return out

    async def episodes_with_progress(
        self, slugs: list[str]
    ) -> dict[str, list[tuple[Episode, Progress | None]]]:
        """Bulk read for the library views: every episode of ``slugs`` (site order) with its progress row."""
        out: dict[str, list[tuple[Episode, Progress | None]]] = {slug: [] for slug in slugs}
        if not slugs:
            return out
        marks = ",".join("?" for _ in slugs)
        cur = await self._db.execute(
            f"""SELECT e.*, p.position_s AS p_position_s, p.duration_s AS p_duration_s, p.watched AS p_watched,
                       p.updated_at AS p_updated_at, p.synced_at AS p_synced_at, p.site_pct AS p_site_pct,
                       p.episode_id AS p_episode_id
                FROM episode e LEFT JOIN progress p ON p.episode_id = e.id
                WHERE e.anime_slug IN ({marks})
                ORDER BY e.anime_slug, e.kind = 'film', COALESCE(e.season, 0), e.number""",
            slugs,
        )
        for row in await cur.fetchall():
            progress = None
            if row["p_episode_id"] is not None:
                progress = Progress(
                    episode_id=row["p_episode_id"],
                    position_s=row["p_position_s"],
                    duration_s=row["p_duration_s"],
                    watched=bool(row["p_watched"]),
                    updated_at=row["p_updated_at"],
                    synced_at=row["p_synced_at"],
                    site_pct=row["p_site_pct"],
                )
            out[row["anime_slug"]].append((_episode(row), progress))
        return out

    async def library_slugs(self) -> list[str]:
        """Anime the user has a relation with: any progress, a follow, or an entry in the site's "my anime"."""
        cur = await self._db.execute(
            """SELECT slug FROM anime WHERE slug IN (
                   SELECT e.anime_slug FROM progress p JOIN episode e ON e.id = p.episode_id
                   UNION SELECT anime_slug FROM follow)"""
        )
        slugs = {r["slug"] for r in await cur.fetchall()}
        mine = await self.get_mylist()
        if mine:
            marks = ",".join("?" for _ in mine)
            cur = await self._db.execute(f"SELECT slug FROM anime WHERE slug IN ({marks})", mine)
            slugs.update(r["slug"] for r in await cur.fetchall())
        return sorted(slugs)

    async def get_arcs(self, slug: str) -> list[dict[str, Any]]:
        return list(await self.get_setting(SETTING_ARCS + slug, []) or [])

    async def get_mylist(self) -> list[str]:
        return list(await self.get_setting(SETTING_MYLIST, []) or [])

    async def set_mylist(self, slugs: list[str]) -> None:
        await self.set_setting(SETTING_MYLIST, sorted(set(slugs)))

    async def get_sync_state(self) -> dict[str, str]:
        return dict(await self.get_setting(SETTING_SYNC_STATE, {}) or {})

    async def mark_synced(self, slug: str) -> None:
        state = await self.get_sync_state()
        state[slug] = self._now()
        await self.set_setting(SETTING_SYNC_STATE, state)

    # --- follow ---------------------------------------------------------------------------------------------

    async def add_follow(self, slug: str, *, last_seen_episode_id: int | None = None) -> bool:
        """Returns False if already following."""
        if await self.get_follow(slug):
            return False
        await self._db.execute(
            "INSERT INTO follow(anime_slug, since, last_seen_episode_id, notify) VALUES (?, ?, ?, 1)",
            (slug, self._now(), last_seen_episode_id),
        )
        await self._db.commit()
        return True

    async def remove_follow(self, slug: str) -> bool:
        cur = await self._db.execute("DELETE FROM follow WHERE anime_slug = ?", (slug,))
        await self._db.commit()
        return cur.rowcount > 0

    async def get_follow(self, slug: str) -> Follow | None:
        cur = await self._db.execute("SELECT * FROM follow WHERE anime_slug = ?", (slug,))
        row = await cur.fetchone()
        return _follow(row) if row else None

    async def list_follows(self) -> list[Follow]:
        cur = await self._db.execute("SELECT * FROM follow ORDER BY since")
        return [_follow(r) for r in await cur.fetchall()]

    async def set_last_seen(self, slug: str, episode_id: int) -> None:
        await self._db.execute(
            "UPDATE follow SET last_seen_episode_id = ? WHERE anime_slug = ?", (episode_id, slug)
        )
        await self._db.commit()

    async def follows(self) -> list[FollowEntry]:
        """The watcher's view of the follow list (``notify.watcher.WatcherRepo``)."""
        cur = await self._db.execute(
            """SELECT f.anime_slug, f.last_seen_episode_id, f.notify, a.title_ru, a.title_en
               FROM follow f LEFT JOIN anime a ON a.slug = f.anime_slug ORDER BY f.since"""
        )
        return [
            FollowEntry(
                slug=r["anime_slug"],
                title=r["title_ru"] or r["title_en"] or r["anime_slug"],
                last_seen_episode_id=r["last_seen_episode_id"],
                notify=bool(r["notify"]),
            )
            for r in await cur.fetchall()
        ]

    # --- notifications (dedup; queued during quiet hours, flushed as a digest) ---------------------------------

    async def notification_exists(self, episode_id: int) -> bool:
        cur = await self._db.execute("SELECT 1 FROM notification WHERE episode_id = ?", (episode_id,))
        return await cur.fetchone() is not None

    async def add_notification(
        self, episode_id: int, *, kind: str = "instant", sent_at: datetime | str | None | bool = True
    ) -> bool:
        """Insert once; returns False when a notification for this episode already exists.

        ``sent_at=None`` records a queued (quiet-hours) notification; ``True`` (default) means "now".
        """
        if sent_at is True:
            stamp: str | None = self._now()
        elif isinstance(sent_at, datetime):
            stamp = iso(sent_at)
        else:
            stamp = sent_at or None
        cur = await self._db.execute(
            "INSERT OR IGNORE INTO notification(episode_id, sent_at, kind) VALUES (?, ?, ?)",
            (episode_id, stamp, kind),
        )
        await self._db.commit()
        return cur.rowcount > 0

    async def queued_notifications(self) -> list[QueuedNotification]:
        cur = await self._db.execute(
            """SELECT n.episode_id, e.anime_slug, e.number, e.season, a.title_ru, a.title_en
               FROM notification n JOIN episode e ON e.id = n.episode_id
               LEFT JOIN anime a ON a.slug = e.anime_slug
               WHERE n.sent_at IS NULL ORDER BY n.episode_id"""
        )
        return [
            QueuedNotification(
                episode_id=r["episode_id"],
                slug=r["anime_slug"],
                title=r["title_ru"] or r["title_en"] or r["anime_slug"],
                number=r["number"],
                season=r["season"],
            )
            for r in await cur.fetchall()
        ]

    async def mark_sent(self, episode_ids: list[int], *, sent_at: datetime | None = None, kind: str) -> None:
        stamp = iso(sent_at) if sent_at else self._now()
        await self._db.executemany(
            "UPDATE notification SET sent_at = ?, kind = ? WHERE episode_id = ?",
            [(stamp, kind, eid) for eid in episode_ids],
        )
        await self._db.commit()

    async def new_episodes(self, limit: int = 10) -> list[tuple[Anime, Episode, str]]:
        """Notified (sent) episodes not yet watched: (anime, episode, sent_at), newest first."""
        cur = await self._db.execute(
            """SELECT n.episode_id, n.sent_at FROM notification n
               LEFT JOIN progress p ON p.episode_id = n.episode_id
               WHERE n.sent_at IS NOT NULL AND COALESCE(p.watched, 0) = 0
               ORDER BY n.sent_at DESC, n.episode_id DESC LIMIT ?""",
            (limit,),
        )
        out: list[tuple[Anime, Episode, str]] = []
        for row in await cur.fetchall():
            ep = await self.get_episode(row["episode_id"])
            if ep is None:
                continue
            anime = await self.get_anime(ep.anime_slug, with_episodes=False)
            if anime:
                out.append((anime, ep, row["sent_at"]))
        return out

    # --- pending numbered lists --------------------------------------------------------------------------------

    async def set_pending(self, chat_id: str, kind: str, items: list[dict[str, Any]]) -> None:
        await self._db.execute(
            """INSERT INTO pending_list(chat_id, kind, items_json, created_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(chat_id) DO UPDATE SET kind=excluded.kind, items_json=excluded.items_json,
                 created_at=excluded.created_at""",
            (chat_id, kind, json.dumps(items, ensure_ascii=False), self._now()),
        )
        await self._db.commit()

    async def get_pending(self, chat_id: str, *, ttl_s: int) -> tuple[str, list[dict[str, Any]]] | None:
        cur = await self._db.execute("SELECT * FROM pending_list WHERE chat_id = ?", (chat_id,))
        row = await cur.fetchone()
        if row is None:
            return None
        created = datetime.fromisoformat(row["created_at"])
        if (self._clock() - created).total_seconds() > ttl_s:
            await self.clear_pending(chat_id)
            return None
        return row["kind"], json.loads(row["items_json"])

    async def clear_pending(self, chat_id: str) -> None:
        await self._db.execute("DELETE FROM pending_list WHERE chat_id = ?", (chat_id,))
        await self._db.commit()

    # --- settings -------------------------------------------------------------------------------------------

    async def get_setting(self, key: str, default: Any = None) -> Any:
        cur = await self._db.execute("SELECT value FROM setting WHERE key = ?", (key,))
        row = await cur.fetchone()
        return json.loads(row["value"]) if row else default

    async def set_setting(self, key: str, value: Any) -> None:
        await self._db.execute(
            "INSERT INTO setting(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        await self._db.commit()

    # --- artwork cache (jutsu_tv.artwork.ArtworkStore) -------------------------------------------------------

    async def get_artwork(self, slug: str) -> Artwork | None:
        cur = await self._db.execute("SELECT * FROM artwork WHERE slug = ?", (slug,))
        row = await cur.fetchone()
        if row is None:
            return None
        return Artwork(
            slug=row["slug"],
            cover_url=row["cover_url"],
            banner_url=row["banner_url"],
            source=row["source"],
            fetched_at=row["fetched_at"],
            meta=await self.get_meta(slug),
        )

    async def image_urls(self, slugs: list[str]) -> dict[str, dict[str, str | None]]:
        """``{slug: {"cover", "banner"}}``: the upstream image URLs known for ``slugs`` (the artwork cache's AniList /
        Kitsu cover and banner, else the anime row's jut.su thumbnail as the cover). Two queries for any number of
        slugs; slugs with nothing known are left out."""
        out: dict[str, dict[str, str | None]] = {}
        unique = list(dict.fromkeys(s for s in slugs if s))
        for i in range(0, len(unique), 500):
            chunk = unique[i : i + 500]
            marks = ",".join("?" * len(chunk))
            cur = await self._db.execute(f"SELECT slug, poster_url FROM anime WHERE slug IN ({marks})", chunk)
            for row in await cur.fetchall():
                if row["poster_url"]:
                    out[row["slug"]] = {"cover": row["poster_url"], "banner": None}
            cur = await self._db.execute(
                f"SELECT slug, cover_url, banner_url FROM artwork WHERE slug IN ({marks})", chunk
            )
            for row in await cur.fetchall():
                known = out.setdefault(row["slug"], {"cover": None, "banner": None})
                known["cover"] = row["cover_url"] or known["cover"]
                known["banner"] = row["banner_url"] or None
        return out

    async def set_artwork(self, art: Artwork) -> Artwork:
        """Insert/replace the row (and the AniList metadata when the artwork carries it); ``fetched_at`` is stamped
        by the repo clock and written back."""
        art.fetched_at = self._now()
        await self._db.execute(
            """INSERT INTO artwork(slug, cover_url, banner_url, source, fetched_at) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(slug) DO UPDATE SET cover_url=excluded.cover_url, banner_url=excluded.banner_url,
                 source=excluded.source, fetched_at=excluded.fetched_at""",
            (art.slug, art.cover_url or "", art.banner_url or None, art.source, art.fetched_at),
        )
        if art.meta is not None:
            keep = art.source == "kitsu" and ((await self.get_meta(art.slug)) or AnimeMeta()).anilist_id
            if not keep:  # Kitsu only knows a rating: it never replaces what AniList said (genres, tags)
                await self._write_meta(art.slug, art.meta)
        await self._db.commit()
        return art

    # --- AniList metadata: ratings, genres, tags (jutsu_tv.artwork, core.recommend) ---------------------------

    async def _write_meta(self, slug: str, meta: AnimeMeta) -> None:
        meta.fetched_at = self._now()
        await self._db.execute(
            """INSERT INTO anime_meta(slug, anilist_id, average_score, mean_score, popularity, genres, tags,
                                      episodes, season_year, status, description, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(slug) DO UPDATE SET anilist_id=excluded.anilist_id, average_score=excluded.average_score,
                 mean_score=excluded.mean_score, popularity=excluded.popularity, genres=excluded.genres,
                 tags=excluded.tags, episodes=excluded.episodes, season_year=excluded.season_year,
                 status=excluded.status, description=excluded.description, fetched_at=excluded.fetched_at""",
            (
                slug,
                meta.anilist_id,
                meta.average_score,
                meta.mean_score,
                meta.popularity,
                json.dumps(meta.genres, ensure_ascii=False),
                json.dumps(meta.tags, ensure_ascii=False),
                meta.episodes,
                meta.season_year,
                meta.status,
                meta.description or "",
                meta.fetched_at,
            ),
        )

    @staticmethod
    def _meta_of(row: aiosqlite.Row) -> AnimeMeta:
        return AnimeMeta(
            anilist_id=row["anilist_id"],
            average_score=row["average_score"],
            mean_score=row["mean_score"],
            popularity=row["popularity"],
            genres=json.loads(row["genres"] or "[]"),
            tags=json.loads(row["tags"] or "[]"),
            episodes=row["episodes"],
            season_year=row["season_year"],
            status=row["status"],
            description=row["description"] or "",
            fetched_at=row["fetched_at"],
        )

    async def get_meta(self, slug: str) -> AnimeMeta | None:
        cur = await self._db.execute("SELECT * FROM anime_meta WHERE slug = ?", (slug,))
        row = await cur.fetchone()
        return self._meta_of(row) if row else None

    async def get_metas(self, slugs: list[str]) -> dict[str, AnimeMeta]:
        """``{slug: AnimeMeta}`` for the slugs that have a row (one query; the library payload asks for hundreds)."""
        out: dict[str, AnimeMeta] = {}
        unique = list(dict.fromkeys(slugs))
        for i in range(0, len(unique), 500):
            chunk = unique[i : i + 500]
            marks = ",".join("?" * len(chunk))
            cur = await self._db.execute(f"SELECT * FROM anime_meta WHERE slug IN ({marks})", chunk)
            for row in await cur.fetchall():
                out[row["slug"]] = self._meta_of(row)
        return out

    async def set_meta(self, slug: str, meta: AnimeMeta) -> None:
        await self._write_meta(slug, meta)
        await self._db.commit()

    async def get_anilist_slug(self, anilist_id: int) -> tuple[bool, str | None, str | None]:
        """``(known, slug, checked_at)`` of an AniList entry: known with ``slug=None`` = looked for, not on jut.su."""
        cur = await self._db.execute(
            "SELECT slug, checked_at FROM anilist_slug WHERE anilist_id = ?", (anilist_id,)
        )
        row = await cur.fetchone()
        return (True, row["slug"], row["checked_at"]) if row else (False, None, None)

    async def set_anilist_slug(self, anilist_id: int, slug: str | None) -> None:
        await self._db.execute(
            """INSERT INTO anilist_slug(anilist_id, slug, checked_at) VALUES (?, ?, ?)
               ON CONFLICT(anilist_id) DO UPDATE SET slug=excluded.slug, checked_at=excluded.checked_at""",
            (anilist_id, slug, self._now()),
        )
        await self._db.commit()

    # --- AniList match decisions (migration 6, jutsu_tv.artwork.anilist) ----------------------------------------

    async def get_anilist_match(self, slug: str) -> AnilistMatch | None:
        """The stored decision for ``slug`` (None = never matched; ``anilist_id`` None = only an attempt)."""
        cur = await self._db.execute("SELECT * FROM anilist_match WHERE slug = ?", (slug,))
        row = await cur.fetchone()
        return self._match_of(row) if row else None

    async def get_anilist_matches(self, slugs: list[str]) -> dict[str, AnilistMatch]:
        out: dict[str, AnilistMatch] = {}
        unique = list(dict.fromkeys(slugs))
        for i in range(0, len(unique), 500):
            chunk = unique[i : i + 500]
            marks = ",".join("?" * len(chunk))
            cur = await self._db.execute(f"SELECT * FROM anilist_match WHERE slug IN ({marks})", chunk)
            for row in await cur.fetchall():
                out[row["slug"]] = self._match_of(row)
        return out

    @staticmethod
    def _match_of(row: aiosqlite.Row) -> AnilistMatch:
        return AnilistMatch(
            slug=row["slug"],
            anilist_id=row["anilist_id"],
            strategy=row["strategy"],
            score=row["score"],
            matched_at=row["matched_at"],
            tried_at=row["tried_at"],
        )

    async def set_anilist_match(self, slug: str, anilist_id: int, strategy: str, score: float | None) -> None:
        now = self._now()
        await self._db.execute(
            """INSERT INTO anilist_match(slug, anilist_id, strategy, score, matched_at, tried_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(slug) DO UPDATE SET anilist_id=excluded.anilist_id, strategy=excluded.strategy,
                 score=excluded.score, matched_at=excluded.matched_at, tried_at=excluded.tried_at""",
            (slug, anilist_id, strategy, score, now, now),
        )
        await self._db.commit()

    async def note_anilist_attempt(self, slug: str) -> None:
        """A search for ``slug`` found nothing: remember only *when* (a stored match is left untouched)."""
        await self._db.execute(
            """INSERT INTO anilist_match(slug, tried_at) VALUES (?, ?)
               ON CONFLICT(slug) DO UPDATE SET tried_at=excluded.tried_at""",
            (slug, self._now()),
        )
        await self._db.commit()

    async def delete_anilist_match(self, slug: str) -> bool:
        """Forget the decision, and with it the titles of the entry it named (they would describe the wrong anime)."""
        cur = await self._db.execute("DELETE FROM anilist_match WHERE slug = ?", (slug,))
        await self._db.execute("DELETE FROM anime_title WHERE slug = ? AND source = 'anilist'", (slug,))
        await self._db.execute("DELETE FROM anime_title_sync WHERE slug = ? AND source = 'anilist'", (slug,))
        await self._db.commit()
        return cur.rowcount > 0

    # --- alternative titles (migration 7) -------------------------------------------------------------------------

    async def replace_titles(
        self, slug: str, source: str, titles: Sequence[str], *, ref: int | None = None
    ) -> int:
        """Make ``titles`` the whole set ``source`` knows for ``slug`` (the old rows of that source are dropped);
        returns how many were kept. Titles with fewer than ``MIN_ALIAS_CHARS`` letters and duplicates (after
        normalising) are skipped. ``ref`` is what they came from (the AniList id) - see :meth:`anilist_titles_due`.
        An empty list is a valid answer: «fetched, nothing to keep»."""
        kept = await self._write_titles(slug, source, titles, ref=ref)
        await self._db.commit()
        return kept

    async def _write_titles(
        self, slug: str, source: str, titles: Sequence[str], *, ref: int | None = None
    ) -> int:
        rows: list[tuple[str, str, str, str, int]] = []
        seen: set[str] = set()
        for title in titles:
            title = " ".join((title or "").split())
            norm = normalize(title)
            if compact_length(norm) < MIN_ALIAS_CHARS or norm in seen:
                continue
            seen.add(norm)
            rows.append((slug, source, norm, title, len(rows)))
        await self._db.execute("DELETE FROM anime_title WHERE slug = ? AND source = ?", (slug, source))
        await self._db.executemany(
            "INSERT INTO anime_title(slug, source, norm, title, pos) VALUES (?, ?, ?, ?, ?)", rows
        )
        await self._db.execute(
            """INSERT INTO anime_title_sync(slug, source, ref, synced_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(slug, source) DO UPDATE SET ref=excluded.ref, synced_at=excluded.synced_at""",
            (slug, source, ref, self._now()),
        )
        return len(rows)

    async def get_titles(self, slugs: Sequence[str]) -> dict[str, list[str]]:
        """``{slug: [title, ...]}`` of the alternative titles (all sources, the writers' order, one per normalised
        form) for the slugs that have any; one query per 500 slugs."""
        out: dict[str, list[str]] = {}
        unique = list(dict.fromkeys(slugs))
        for i in range(0, len(unique), 500):
            chunk = unique[i : i + 500]
            marks = ",".join("?" * len(chunk))
            cur = await self._db.execute(
                f"SELECT slug, norm, title FROM anime_title WHERE slug IN ({marks}) ORDER BY slug, source, pos",
                chunk,
            )
            for slug, titles in _group_titles(await cur.fetchall()).items():
                out[slug] = [title for _, title in titles]
        return out

    async def _alt_titles(self) -> dict[str, list[tuple[str, str]]]:
        """``{slug: [(norm, title), ...]}`` of the whole table (the catalogue read asks for everything at once)."""
        cur = await self._db.execute("SELECT slug, norm, title FROM anime_title ORDER BY slug, source, pos")
        return _group_titles(await cur.fetchall())

    async def anilist_titles_due(self) -> list[tuple[str, int]]:
        """``(slug, anilist_id)`` of the matched anime whose AniList titles are not stored for the matched entry yet
        (never fetched, or the match changed since). Once :meth:`replace_titles` was called with ``ref=anilist_id``
        the slug is not due any more, whatever AniList answered."""
        cur = await self._db.execute(
            """SELECT m.slug, m.anilist_id FROM anilist_match m
               LEFT JOIN anime_title_sync s ON s.slug = m.slug AND s.source = 'anilist'
               WHERE m.anilist_id IS NOT NULL AND (s.ref IS NULL OR s.ref != m.anilist_id)
               ORDER BY m.slug"""
        )
        return [(row["slug"], int(row["anilist_id"])) for row in await cur.fetchall()]

    async def find_slug_by_anilist(self, anilist_id: int) -> str | None:
        """The jut.su slug an AniList entry is known to be: a stored match first, else the recommender's mapping."""
        cur = await self._db.execute(
            "SELECT slug FROM anilist_match WHERE anilist_id = ? ORDER BY matched_at DESC LIMIT 1",
            (anilist_id,),
        )
        row = await cur.fetchone()
        if row is not None:
            return row["slug"]
        cur = await self._db.execute(
            "SELECT slug FROM anilist_slug WHERE anilist_id = ? AND slug IS NOT NULL", (anilist_id,)
        )
        row = await cur.fetchone()
        return row["slug"] if row else None

    # --- title aliases (jutsu_tv.core.resolve) ---------------------------------------------------------------

    async def get_alias(self, query_norm: str) -> str | None:
        """The slug a normalised query was resolved to earlier, or None."""
        cur = await self._db.execute("SELECT slug FROM title_alias WHERE query_norm = ?", (query_norm,))
        row = await cur.fetchone()
        return row["slug"] if row else None

    async def set_alias(self, query_norm: str, slug: str, source: str = "llm") -> None:
        await self._db.execute(
            """INSERT INTO title_alias(query_norm, slug, source, created_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(query_norm) DO UPDATE SET slug=excluded.slug, source=excluded.source,
                 created_at=excluded.created_at""",
            (query_norm, slug, source, self._now()),
        )
        await self._db.commit()

    async def delete_alias(self, query_norm: str) -> bool:
        cur = await self._db.execute("DELETE FROM title_alias WHERE query_norm = ?", (query_norm,))
        await self._db.commit()
        return cur.rowcount > 0

    # --- sessions -------------------------------------------------------------------------------------------

    async def save_session(self, s: PlaybackSession) -> int:
        now = self._now()
        if s.id:
            await self._db.execute(
                """UPDATE session SET state=?, last_position_s=?, duration_s=?, player=?, target=?, updated_at=?
                   WHERE id=?""",
                (s.state, s.last_position_s, s.duration_s, s.player, s.target, now, s.id),
            )
            await self._db.commit()
            return s.id
        cur = await self._db.execute(
            """INSERT INTO session(episode_id, target, player, started_at, state, last_position_s, duration_s, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                s.episode_id,
                s.target,
                s.player,
                s.started_at or now,
                s.state,
                s.last_position_s,
                s.duration_s,
                now,
            ),
        )
        await self._db.commit()
        s.id = int(cur.lastrowid or 0)
        return s.id

    async def last_session(self) -> PlaybackSession | None:
        cur = await self._db.execute("SELECT * FROM session ORDER BY id DESC LIMIT 1")
        row = await cur.fetchone()
        if row is None:
            return None
        return PlaybackSession(
            id=row["id"],
            episode_id=row["episode_id"],
            target=row["target"],
            player=row["player"],
            started_at=row["started_at"],
            state=row["state"],
            last_position_s=row["last_position_s"],
            duration_s=row["duration_s"],
            updated_at=row["updated_at"],
        )

    # --- row mappers ----------------------------------------------------------------------------------------

    @staticmethod
    def _anime(row: aiosqlite.Row) -> Anime:
        return Anime(
            slug=row["slug"],
            title_ru=row["title_ru"],
            title_en=row["title_en"],
            poster_url=row["poster_url"],
            kind=row["kind"],
            aliases=json.loads(row["aliases"] or "[]"),
            episode_count=row["episode_count"],
            updated_at=row["updated_at"],
        )


def _group_titles(rows: Sequence[aiosqlite.Row]) -> dict[str, list[tuple[str, str]]]:
    """``anime_title`` rows (ordered by slug, source, pos) → ``{slug: [(norm, title)]}``, one entry per norm."""
    out: dict[str, list[tuple[str, str]]] = {}
    for row in rows:
        titles = out.setdefault(row["slug"], [])
        if all(norm != row["norm"] for norm, _ in titles):
            titles.append((row["norm"], row["title"]))
    return out


def _tags_json(tags: list[Tag]) -> str:
    return json.dumps([{"key": t.key, "label": t.label} for t in tags], ensure_ascii=False)


def _tags_of(raw: str | None) -> list[Tag]:
    return [Tag(str(t["key"]), str(t["label"])) for t in json.loads(raw or "[]")]


def _arc_ranges(anime: Anime) -> list[dict[str, Any]]:
    """Arc headings of an anime page as ``[{"title", "from", "to"}]`` over the (global) episode numbers."""
    return [
        {"title": s.title, "from": s.episodes[0].number, "to": s.episodes[-1].number}
        for s in anime.seasons
        if s.kind == "arc" and s.title and s.episodes
    ]


def _episode_row(slug: str, e: Episode) -> tuple[Any, ...]:
    """Insert row; a caller-provided ``id`` is kept for a *new* path (fakes/tests), NULL lets SQLite assign one."""
    return (
        e.id,
        slug,
        e.season,
        e.number,
        e.kind,
        e.title or "",
        e.path,
        e.pview_id,
        e.category,
        e.duration_s,
        e.published_at,
    )


def _site_id(value: Any) -> str | None:
    """The INTEGER columns ``pview_id`` / ``category`` keep "685" as 685 and "n1115" as text: back to the site's string."""
    return None if value is None else str(value)


def _episode(row: aiosqlite.Row) -> Episode:
    return Episode(
        id=row["id"],
        anime_slug=row["anime_slug"],
        number=row["number"],
        path=row["path"],
        season=row["season"],
        kind=row["kind"],
        pview_id=_site_id(row["pview_id"]),
        category=_site_id(row["category"]),
        title=row["title"] or None,
        duration_s=row["duration_s"],
        published_at=row["published_at"],
    )


def _progress(row: aiosqlite.Row) -> Progress:
    return Progress(
        episode_id=row["episode_id"],
        position_s=row["position_s"],
        duration_s=row["duration_s"],
        watched=bool(row["watched"]),
        updated_at=row["updated_at"],
        synced_at=row["synced_at"],
        site_pct=row["site_pct"],
    )


def _follow(row: aiosqlite.Row) -> Follow:
    return Follow(row["anime_slug"], row["since"], row["last_seen_episode_id"], bool(row["notify"]))


def _group_seasons(episodes: list[Episode]) -> list[Season]:
    """Rebuild the season list from rows: numbered seasons in order, unnumbered episodes as an arc, films last."""
    seasons: dict[int | None, Season] = {}
    films = Season(number=None, kind="films")
    for ep in episodes:
        if ep.kind == "film":
            films.episodes.append(ep)
            continue
        kind = "season" if ep.season is not None else "arc"
        seasons.setdefault(ep.season, Season(number=ep.season, kind=kind)).episodes.append(ep)
    out = [seasons[k] for k in sorted(seasons, key=lambda x: x or 0)]
    if films.episodes:
        out.append(films)
    return out
