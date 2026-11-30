"""Plain data for the artwork package: the cached result and a provider search hit."""

from __future__ import annotations

from dataclasses import dataclass, field

PROVIDERS = ("anilist", "kitsu", "jutsu")
MAX_TAGS = 12  # stored per anime: the highest-ranked non-spoiler tags
DESCRIPTION_MAX = 320  # chars of AniList's synopsis kept for the recommender's prompt


@dataclass(slots=True)
class AnimeMeta:
    """What AniList knows about an anime beyond its pictures: scores, genres, tags, a short synopsis.

    Stored in the ``anime_meta`` table (migration 4) next to the artwork row of the same slug. Scores are AniList's
    0..100 integers; :attr:`rating` is the 0..10 figure shown on tiles and in Telegram lists.
    """

    anilist_id: int | None = None
    average_score: int | None = None  # AniList ``averageScore`` (weighted, 0..100)
    mean_score: int | None = None  # AniList ``meanScore`` (plain mean, 0..100)
    popularity: int | None = None  # users who have it on a list
    genres: list[str] = field(default_factory=list)  # AniList genres: Action, Comedy, ...
    tags: list[dict] = field(default_factory=list)  # [{"name": "Isekai", "rank": 92}], best first
    episodes: int | None = None
    season_year: int | None = None
    status: str | None = None  # FINISHED | RELEASING | NOT_YET_RELEASED | CANCELLED | HIATUS
    description: str = ""
    fetched_at: str | None = None  # ISO-8601 UTC, set by the store

    @property
    def source(self) -> str | None:
        """``anilist`` for an AniList entry, ``kitsu`` for a community rating that only Kitsu had, None = no score."""
        if not self.rating:
            return None
        return "anilist" if self.anilist_id else "kitsu"

    @property
    def rating(self) -> float | None:
        """0..10, one decimal: ``averageScore / 10`` (``meanScore`` when the weighted one is missing)."""
        score = self.average_score or self.mean_score
        return round(score / 10, 1) if score else None

    def tag_names(self, min_rank: int = 0) -> list[str]:
        return [str(t["name"]) for t in self.tags if int(t.get("rank") or 0) >= min_rank]


@dataclass(slots=True)
class Artwork:
    """Resolved artwork of one anime (one row of the ``artwork`` table)."""

    slug: str
    cover_url: str  # portrait poster: AniList ``coverImage.extraLarge`` / Kitsu ``posterImage`` / jut.su
    banner_url: str | None = None  # wide image for the hero tile; None when the provider has none
    source: str = "jutsu"  # anilist | kitsu | jutsu
    fetched_at: str | None = None  # ISO-8601 UTC, set by the store
    meta: AnimeMeta | None = None  # AniList scores/genres of the matched entry (None for Kitsu / jut.su rows)
    # how the AniList entry was found (artwork.anilist.STRATEGIES); transient, not part of the row or of ==
    strategy: str | None = field(default=None, compare=False)

    @property
    def rating_source(self) -> str | None:
        """Where the score of :attr:`meta` came from: ``anilist`` | ``kitsu`` | None (no score)."""
        return self.meta.source if self.meta is not None and self.meta.rating else None

    @property
    def hero_url(self) -> str:
        return self.banner_url or self.cover_url


@dataclass(slots=True)
class Candidate:
    """One search hit of a provider, before matching."""

    source: str
    id: str
    titles: list[str] = field(default_factory=list)  # official titles first, then ``synonyms``
    synonyms: list[str] = field(default_factory=list)  # AniList ``synonyms`` (often Russian / fan titles)
    cover_url: str | None = None
    banner_url: str | None = None
    year: int | None = None
    episodes: int | None = None
    format: str | None = None  # TV | MOVIE | OVA | ... (provider vocabulary, informational)
    rank: int = 0  # position in the provider's result list (0 = best)
    meta: AnimeMeta | None = None  # AniList only: scores, genres, tags, synopsis
