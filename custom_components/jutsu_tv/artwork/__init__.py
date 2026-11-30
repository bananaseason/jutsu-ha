"""High-quality artwork for an anime: AniList (GraphQL) first, Kitsu as fallback, jut.su's thumbnail last.

``ArtworkResolver.resolve(anime)`` returns an :class:`Artwork` (portrait ``cover_url`` + wide ``banner_url``)
matched by ``anilist.AniListMatcher`` (the original title of the site's facts block, the slug, the Russian title
against AniList's synonyms, finally an LLM pick; fuzzy via rapidfuzz, verified against release years and the episode
count; the decision is kept in ``anilist_match``) and cached in SQLite (``artwork`` table, ``[artwork] cache_days`` TTL). Provider order, TTL and
the hero preference come from ``[artwork]`` in the config. AniList is rate limited well below its official
90 req/min and retried on 429 with ``Retry-After``.
"""

from ..artwork.anilist import STRATEGIES, AniListMatcher, LlmBudget, MatchResult
from ..artwork.match import MIN_SCORE, best_match, queries
from ..artwork.models import PROVIDERS, AnimeMeta, Artwork, Candidate
from ..artwork.providers import HttpProviders, ProviderError, RateLimiter
from ..artwork.resolver import ArtworkResolver, ArtworkStore

__all__ = [
    "MIN_SCORE",
    "PROVIDERS",
    "STRATEGIES",
    "AniListMatcher",
    "AnimeMeta",
    "Artwork",
    "ArtworkResolver",
    "ArtworkStore",
    "Candidate",
    "HttpProviders",
    "LlmBudget",
    "MatchResult",
    "ProviderError",
    "RateLimiter",
    "best_match",
    "queries",
]
