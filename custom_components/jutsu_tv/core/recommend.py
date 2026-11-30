"""AI recommendations: «порекомендуй исекай с хорошим рейтингом, который я не смотрел» → picks on jut.su.

Pipeline of :meth:`Recommender.recommend`:

1. **Filter.** ONE LLM call turns the request into a :class:`RecFilter` (AniList genres / tags, minimum score, years,
   episode count, mood words, ``exclude_watched``); the answer is validated against the AniList vocabulary. When the
   LLM is off, slow or talks nonsense, :func:`fallback_filter` reads the common Russian words (исекай, сёнэн,
   романтика, «с хорошим рейтингом» → 7.5, «короткое» → ≤ 13 серий, «новое» → the last two years). Whatever the LLM
   left empty is filled in from the fallback, so «с хорошим рейтингом» never gets lost.
2. **Candidates.** AniList ``Page(media(type: ANIME, genre_in / tag_in, averageScore_greater, …, sort: SCORE_DESC))``,
   two pages of 25 at most (two requests, rate limited like the artwork lookups); the entries come with scores,
   genres and tags, so no further AniList request is needed. The rest of the filter (every genre/tag, not just the
   first, the year range, the episode count) is applied locally.
3. **jut.su.** Each candidate, best score first, is mapped to a jut.su slug: the cache ``anilist_slug`` (positive and
   negative answers), else the title resolver (alias cache, local catalogue, jut.su's quick search; no LLM) with
   a short form of the romaji title («Re Zero»: the site's search is a punctuation-blind substring match and lists every
   show's original title) and of a Russian synonym, season markers dropped (one search serves all seasons of a
   franchise), and the pick verified against the AniList titles (whole-string similarity ≥ 88, so a spin-off or a
   similarly named show is not taken for the title). Anything not on jut.su, already in the user's library (progress, follows, «my anime»), in the «На
   очереди» queue, hidden by the user («скрыть») or shown before in this conversation is dropped; two AniList
   entries that land on one slug (seasons) count once. The walk stops as soon as ``limit`` picks are found.
4. **Why.** One more LLM call writes a one-line Russian «почему» for all picks (JSON out); a failure leaves a plain
   «жанры · рейтинг» line, never an error.

Requests per recommendation: 2 AniList pages + at most ``max_site_lookups`` jut.su searches (cached afterwards) + 2 LLM
calls. The LLM is the same plain ``async (prompt) -> text`` function as in :mod:`jutsu_tv.core.resolve`.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from rapidfuzz import fuzz

from ..artwork.match import normalize, queries
from ..artwork.models import Artwork, Candidate
from ..artwork.providers import FILM_FORMATS, DiscoverQuery, HttpProviders, ProviderError
from ..config import RecommendConfig, ResolverConfig
from ..core.models import Anime
from ..core.resolve import LlmFn, MatcherFn, SearchFn, TitleResolver
from ..db.repo import Repo
from ..i18n import get_locale, plural_form, t
from ..log import event, get_logger

SETTING_HIDDEN = "recommend.hidden"  # JSON list of slugs the user chose «скрыть» for
NEGATIVE_TTL = timedelta(days=30)  # «AniList entry X is not on jut.su» is asked again after this
REQUEST_MAX = 300  # chars of the request that reach the LLM
WHY_MAX = 140  # chars of one «почему»
VERIFY_SCORE = (
    88.0  # title score (0..100) a jut.su entry needs against the AniList titles: a spin-off scores ~85
)
TAG_MIN_RANK = 40  # an AniList tag counts as «the anime has it» from this rank (0..100)
FILTER_WORDS_MAX = 8
MAX_QUERIES = 2  # title strings tried per candidate on jut.su

# AniList vocabulary the filter is validated against (genres are a closed list; tags are the common ones)
GENRES = (
    "Action", "Adventure", "Comedy", "Drama", "Ecchi", "Fantasy", "Horror", "Mahou Shoujo", "Mecha", "Music",
    "Mystery", "Psychological", "Romance", "Sci-Fi", "Slice of Life", "Sports", "Supernatural", "Thriller",
)  # fmt: skip
TAGS = (
    "Isekai", "Shounen", "Seinen", "Shoujo", "Josei", "School", "Military", "Time Travel", "Time Loop",
    "Reincarnation", "Survival", "Super Power", "Magic", "Samurai", "Vampire", "Gore", "Harem", "Reverse Harem",
    "Iyashikei", "Post-Apocalyptic", "Cyberpunk", "Space", "Martial Arts", "Detective", "Parody", "Slapstick",
    "Love Triangle", "Coming of Age", "Video Games", "Cute Girls Doing Cute Things", "War", "Politics",
    "Philosophy", "Tragedy", "Pirates", "Ninja", "Demons", "Gods", "Dragons", "Monster Girl", "Mythology",
    "Superhero", "Steampunk", "Dystopian", "Alternate Universe", "Anti-Hero", "Boys' Love", "Yuri", "Food",
    "Work", "Music", "Idol", "Band", "Medicine", "Law", "Police", "Crime", "Espionage", "Cultural", "Historical",
    "Heist", "Wuxia", "Kids", "Family Life", "Ghost", "Zombie", "Robots", "Aliens", "Artificial Intelligence",
    "Virtual World", "Swordplay", "Archery", "Youkai", "Male Protagonist", "Female Protagonist",
    "Anachronism", "Chuunibyou", "Tsundere", "Maids", "Elf", "Witch", "Angels", "Conspiracy", "Revenge",
    "Bullying", "Rural", "Travel", "Environmental", "Primarily Adult Cast", "Primarily Child Cast",
)  # fmt: skip
_GENRE_BY_LOWER = {g.lower(): g for g in GENRES}
_TAG_BY_LOWER = {g.lower(): g for g in TAGS}

# --- the fallback parser (Russian words → filter) ----------------------------------------------------------------------

_GENRE_WORDS: tuple[tuple[str, str], ...] = (
    (r"боевик|экшен|экшн|action", "Action"),
    (r"приключен|adventure", "Adventure"),
    (r"комеди|смешн|юмор|comedy", "Comedy"),
    (r"драм[аыеу]|драматич|drama", "Drama"),
    (r"романт|романс|любов|romance", "Romance"),
    (r"ужас|хоррор|страшн|horror", "Horror"),
    (r"фэнтези|фентези|фантази|fantasy", "Fantasy"),
    (r"фантастик|sci-?fi|научн", "Sci-Fi"),
    (r"детектив|мистик|загадочн|mystery", "Mystery"),
    (r"психолог|psycholog", "Psychological"),
    (r"триллер|thriller", "Thriller"),
    (r"спорт|sports?\b", "Sports"),
    (r"меха\b|мехи\b|роботы|mecha", "Mecha"),
    (r"повседневн|slice of life", "Slice of Life"),
    (r"сверхъестеств|supernatural", "Supernatural"),
    (r"махо|магическ\w* девочк|mahou", "Mahou Shoujo"),
    (r"эччи|ecchi", "Ecchi"),
    (r"музыкальн|music", "Music"),
)
_TAG_WORDS: tuple[tuple[str, str], ...] = (
    (r"исекай|исэкай|исекаи|isekai|другой мир|другом мире|попаданц|попаданец", "Isekai"),
    (r"сенен|сёнен|шонен|шонэн|сёнэн|сенэн|shou?nen", "Shounen"),
    (r"сейнен|сэйнэн|сейнэн|seinen", "Seinen"),
    (r"седзе|сёдзе|сёдзё|сэндзе|сёдзо|shou?jo", "Shoujo"),
    (r"дзёсей|дзесей|josei", "Josei"),
    (r"школ|school", "School"),
    (r"вампир|vampire", "Vampire"),
    (r"самура|samurai", "Samurai"),
    (r"постапокалип|пост-апокалип|post-apocal", "Post-Apocalyptic"),
    (r"киберпанк|cyberpunk", "Cyberpunk"),
    (r"гарем|harem", "Harem"),
    (r"военн|войн[аеуы]|military", "Military"),
    (r"реинкарнац|перерожден|reincarnation", "Reincarnation"),
    (r"путешеств\w* во времен|петл\w* времен|time travel|time loop", "Time Travel"),
    (r"выживан|survival", "Survival"),
    (r"магия|магичес(?!\w* девочк)|волшебств", "Magic"),
    (r"боев\w* искусств|martial arts", "Martial Arts"),
    (r"космос|космическ|space", "Space"),
    (r"пират|pirate", "Pirates"),
    (r"ниндзя|ninja", "Ninja"),
    (r"видеоигр|виртуальн\w* мир|mmo|video games?", "Video Games"),
    (r"антиутоп|dystopia", "Dystopian"),
    (r"иясикэй|ийасикэй|iyashikei", "Iyashikei"),
    (r"\bгор[ея]\b|кровав|gore", "Gore"),
    (r"юри\b|yuri", "Yuri"),
    (r"про еду|кулинар|еда\b", "Food"),
    (r"супергерои|superhero", "Superhero"),
    (r"зомби|zombie", "Zombie"),
    (r"идол|idol", "Idol"),
)
_MOODS: tuple[tuple[str, str], ...] = (
    (r"грустн|печальн|слезо|поплакать", "sad"),
    (r"весел|смешн|поржать|позитивн", "funny"),
    (r"уютн|расслабл|спокойн|тепл|лёгк|легк", "cozy"),
    (r"мрачн|тёмн|темн|жестк|жёстк", "dark"),
    (r"эпичн|масштабн", "epic"),
    (r"захватыва|динамичн|напряжен|напряжён", "thrilling"),
    (r"романтичн", "romantic"),
    (r"умн|глубок|философск", "thoughtful"),
)
_RE_GOOD_RATING = re.compile(
    r"(?:хорош|высок|годн)\w*\s+(?:рейтинг|оценк)\w*|рейтинг\w*\s+(?:хорош|высок)\w*|годнот|годн\w+|топов|\bтоп\b"
    r"|лучш|популярн|не плох"
)
_RE_GREAT_RATING = re.compile(r"очень\s+(?:хорош|высок)\w*|шедевр|культов|легендарн|самы\w+\s+лучш")
_RE_NUMERIC_RATING = re.compile(
    r"(?:рейтинг\w*|оценк\w*|выше|больше|не ниже|более|от|>=?)\s*(\d{1,2}(?:[.,]\d)?)(?:\s*(?:\+|балл\w*|из 10))?"
    r"|(\d{1,2}(?:[.,]\d)?)\s*\+"
)
_RE_SHORT = re.compile(r"коротк|небольш|недлинн|на вечер|на пару вечеров|быстр\w* посмотр|мини-?сериал")
_RE_LONG = re.compile(r"длинн|долг\w* сериал|много серий|надолго|на месяц")
_RE_MOVIE = re.compile(r"полнометраж|фильм|movie|кино")
_RE_MAX_EPS = re.compile(r"(?:до|не больше|не длиннее|максимум|меньше)\s*(\d{1,3})\s*сер")
_RE_MIN_EPS = re.compile(r"(?:от|не меньше|минимум|больше)\s*(\d{1,3})\s*сер")
_RE_NEW = re.compile(r"нов(?:ое|ый|ая|ую|ые|ых|инк)|свеж|недавн|последн\w* (?:год|лет)|современн|этого года")
_RE_OLD = re.compile(r"стар(?:ое|ый|ые|ых|ье)|классик|ретро|олдскул")
_RE_DECADE = re.compile(r"(?:\b(19[6-9]|20[0-2])0-?х\b|девяност|нулев)")
_RE_YEAR = re.compile(r"\b(19[6-9]\d|20[0-3]\d)\b")
_RE_FROM_YEAR = re.compile(r"(?:с|после|от)\s+(19[6-9]\d|20[0-3]\d)")
_RE_TO_YEAR = re.compile(r"(?:до|раньше)\s+(19[6-9]\d|20[0-3]\d)")
_RE_REWATCH = re.compile(r"пересмотр|заново|ещё раз|еще раз|снова|любое|неважно смотрел")


@dataclass(slots=True)
class RecFilter:
    """What the user asked for, in AniList's terms. Empty fields mean «don't care»."""

    genres: list[str] = field(default_factory=list)  # all of them
    tags: list[str] = field(default_factory=list)  # all of them
    min_score: float | None = None  # 0..10, compared with the rating
    year_from: int | None = None
    year_to: int | None = None
    min_episodes: int | None = None
    max_episodes: int | None = None
    mood: list[str] = field(default_factory=list)  # free keywords, only used to word the «почему»
    exclude_watched: bool = True  # drop everything already in the user's library / queue

    def as_dict(self) -> dict[str, Any]:
        return {
            "genres": list(self.genres),
            "tags": list(self.tags),
            "min_score": self.min_score,
            "year_from": self.year_from,
            "year_to": self.year_to,
            "min_episodes": self.min_episodes,
            "max_episodes": self.max_episodes,
            "mood": list(self.mood),
            "exclude_watched": self.exclude_watched,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RecFilter:
        flt = cls()
        flt.genres = [g for g in data.get("genres") or [] if isinstance(g, str)]
        flt.tags = [g for g in data.get("tags") or [] if isinstance(g, str)]
        flt.min_score = _num(data.get("min_score"))
        flt.year_from, flt.year_to = _year(data.get("year_from")), _year(data.get("year_to"))
        flt.min_episodes, flt.max_episodes = (
            _count(data.get("min_episodes")),
            _count(data.get("max_episodes")),
        )
        flt.mood = [m for m in data.get("mood") or [] if isinstance(m, str)][:FILTER_WORDS_MAX]
        flt.exclude_watched = data.get("exclude_watched") is not False
        return flt

    def discover_query(self) -> DiscoverQuery:
        """The AniList request: any-of lists, so the first genre / tag only; the rest is checked locally."""
        return DiscoverQuery(
            genres=self.genres[:1],
            tags=self.tags[:1],
            min_score=max(0, round(self.min_score * 10) - 1) if self.min_score else None,
            start_after=self.year_from - 1 if self.year_from else None,
            start_before=self.year_to,
            min_episodes=self.min_episodes,
            max_episodes=self.max_episodes,
            formats=list(FILM_FORMATS)
            if self.max_episodes == 1
            else [],  # series unless a film was asked for
        )


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if value > 10:  # AniList's own 0..100 scale slipped in
        value /= 10
    return round(value, 1) if 0 < value <= 10 else None


def _year(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 1950 <= value <= 2100 else None


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 5000 else None


def fallback_filter(text: str, *, today: date | None = None) -> RecFilter:
    """The deterministic reading of a request: genres, tags, rating, years, length and mood from Russian / English
    keywords. No network, no LLM; also fills in whatever an LLM answer left empty."""
    today = today or datetime.now(UTC).date()
    low = " ".join((text or "").lower().replace("ё", "е").split())
    flt = RecFilter()
    flt.genres = _words(low, _GENRE_WORDS)
    flt.tags = _words(low, _TAG_WORDS)
    flt.mood = _words(low, _MOODS)
    if m := _RE_NUMERIC_RATING.search(low):
        value = _num(float((m.group(1) or m.group(2)).replace(",", ".")))
        if value is not None and value >= 5:  # «от 3 серий» is not a rating
            flt.min_score = value
    if flt.min_score is None:
        if _RE_GREAT_RATING.search(low):
            flt.min_score = 8.0
        elif _RE_GOOD_RATING.search(low):
            flt.min_score = 7.5
    if m := _RE_MAX_EPS.search(low):
        flt.max_episodes = _count(int(m.group(1)))
    elif _RE_SHORT.search(low):
        flt.max_episodes = 13
    elif _RE_MOVIE.search(low) and "сериал" not in low:
        flt.min_episodes, flt.max_episodes = 1, 1
    if m := _RE_MIN_EPS.search(low):
        flt.min_episodes = _count(int(m.group(1)))
    elif _RE_LONG.search(low) and flt.max_episodes is None:
        flt.min_episodes = 24
    _years(low, flt, today)
    flt.exclude_watched = not _RE_REWATCH.search(low)
    return flt


def _words(low: str, table: tuple[tuple[str, str], ...]) -> list[str]:
    out: list[str] = []
    for pattern, value in table:
        if value not in out and re.search(pattern, low):
            out.append(value)
    return out


def _years(low: str, flt: RecFilter, today: date) -> None:
    if m := _RE_FROM_YEAR.search(low):
        flt.year_from = int(m.group(1))
    if m := _RE_TO_YEAR.search(low):
        flt.year_to = int(m.group(1))
    if flt.year_from or flt.year_to:
        return
    if "девяност" in low or re.search(r"\b90-?х\b", low):
        flt.year_from, flt.year_to = 1990, 1999
    elif "нулев" in low or re.search(r"\b2000-?х\b", low):
        flt.year_from, flt.year_to = 2000, 2009
    elif re.search(r"\b2010-?х\b", low):
        flt.year_from, flt.year_to = 2010, 2019
    elif re.search(r"\b2020-?х\b", low):
        flt.year_from, flt.year_to = 2020, today.year
    elif m := _RE_YEAR.search(low):
        flt.year_from = flt.year_to = int(m.group(1))
    elif _RE_NEW.search(low):
        flt.year_from = today.year - 2
    elif _RE_OLD.search(low):
        flt.year_to = 2009


# --- the LLM filter ------------------------------------------------------------------------------------------------------

FILTER_PROMPT = (
    "You turn a viewer's request for anime recommendations into a search filter for the AniList database. You are "
    "a JSON converter, not a home assistant: do not use any tools, do not control any devices. The request is in "
    "Russian (or English) and may be vague.\n"
    "Answer with JSON only and nothing else, in this shape:\n"
    '{{"genres": [], "tags": [], "min_score": null, "year_from": null, "year_to": null, "min_episodes": null, '
    '"max_episodes": null, "mood": [], "exclude_watched": true}}\n'
    "- genres: only from this list: {genres}.\n"
    "- tags: AniList tag names, e.g. {tags}.\n"
    "- min_score: 0-10; 7.5 for «good rating», 8 for «very high»; null when no rating is asked for.\n"
    "- year_from / year_to: release years; «new» means since {recent}; null when not asked.\n"
    "- min_episodes / max_episodes: «short» is at most 13 episodes, «long» at least 24; null when not asked.\n"
    "- mood: up to {words} short English keywords (cozy, dark, funny, sad, epic, ...).\n"
    "- exclude_watched: true unless the viewer explicitly wants titles they already watched.\n"
    "Leave a field empty or null when the request says nothing about it; never invent preferences.\n"
    'Request: "{request}"\n'
)

_RE_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def build_filter_prompt(request: str, today: date) -> str:
    return FILTER_PROMPT.format(
        genres=", ".join(GENRES),
        tags=", ".join(TAGS[:24]),
        recent=today.year - 2,
        words=FILTER_WORDS_MAX,
        request=request.replace('"', "'")[:REQUEST_MAX],
    )


def _json_object(text: str) -> dict[str, Any] | None:
    """The first JSON object in an LLM answer (code fences, ``<think>`` blocks and prose around it are fine)."""
    text = _RE_THINK.sub(" ", text or "")
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start : i + 1])
                    except ValueError:
                        break
                    if isinstance(obj, dict):
                        return obj
                    break
        start = text.find("{", start + 1)
    return None


def parse_filter_answer(text: str) -> RecFilter | None:
    """An LLM answer → a validated filter (genres and tags kept only when AniList knows them); None when unusable."""
    obj = _json_object(text)
    if obj is None:
        return None
    flt = RecFilter.from_dict(obj)
    flt.genres = _vocab(flt.genres, _GENRE_BY_LOWER)
    flt.tags = _vocab(flt.tags, _TAG_BY_LOWER)
    # a model that files a tag under genres (or the other way round) is forgiven
    for raw in obj.get("genres") or []:
        if (
            isinstance(raw, str)
            and raw.lower() in _TAG_BY_LOWER
            and _TAG_BY_LOWER[raw.lower()] not in flt.tags
        ):
            flt.tags.append(_TAG_BY_LOWER[raw.lower()])
    for raw in obj.get("tags") or []:
        if (
            isinstance(raw, str)
            and raw.lower() in _GENRE_BY_LOWER
            and _GENRE_BY_LOWER[raw.lower()] not in flt.genres
        ):
            flt.genres.append(_GENRE_BY_LOWER[raw.lower()])
    if flt.year_from and flt.year_to and flt.year_from > flt.year_to:
        flt.year_from, flt.year_to = flt.year_to, flt.year_from
    if flt.min_episodes and flt.max_episodes and flt.min_episodes > flt.max_episodes:
        flt.min_episodes = None
    return flt


def _vocab(values: list[str], table: dict[str, str]) -> list[str]:
    out: list[str] = []
    for value in values:
        known = table.get(value.strip().lower())
        if known and known not in out:
            out.append(known)
    return out


def merge_filters(llm: RecFilter, fallback: RecFilter) -> RecFilter:
    """The LLM's filter, with every field it left empty taken from the keyword reading."""
    return RecFilter(
        genres=llm.genres or fallback.genres,
        tags=llm.tags or fallback.tags,
        min_score=llm.min_score if llm.min_score is not None else fallback.min_score,
        year_from=llm.year_from if llm.year_from is not None else fallback.year_from,
        year_to=llm.year_to if llm.year_to is not None else fallback.year_to,
        min_episodes=llm.min_episodes if llm.min_episodes is not None else fallback.min_episodes,
        max_episodes=llm.max_episodes if llm.max_episodes is not None else fallback.max_episodes,
        mood=llm.mood or fallback.mood,
        exclude_watched=llm.exclude_watched and fallback.exclude_watched,
    )


# --- candidates --------------------------------------------------------------------------------------------------------


def _has(meta_genres: list[str], meta_tags: list[dict[str, Any]], name: str) -> bool:
    low = name.lower()
    if any(g.lower() == low for g in meta_genres):
        return True
    return any(
        str(t_["name"]).lower() == low and int(t_.get("rank") or 0) >= TAG_MIN_RANK for t_ in meta_tags
    )


def filter_candidates(cands: list[Candidate], flt: RecFilter) -> list[Candidate]:
    """Candidates that satisfy every part of the filter, in AniList's order (best score first), then — after
    them — the ones that satisfy the numbers but only some of the genres / tags."""
    strict: list[Candidate] = []
    partial: list[Candidate] = []
    wanted = [*flt.genres, *flt.tags]
    for cand in cands:
        meta = cand.meta
        if meta is None:
            continue
        rating = meta.rating
        if flt.min_score and (rating is None or rating < flt.min_score):
            continue
        year = meta.season_year or cand.year
        if flt.year_from and (year is None or year < flt.year_from):
            continue
        if flt.year_to and (year is None or year > flt.year_to):
            continue
        eps = meta.episodes or cand.episodes
        if flt.max_episodes and (eps is None or eps > flt.max_episodes):
            continue
        if flt.min_episodes and eps is not None and eps < flt.min_episodes:
            continue
        hits = sum(1 for name in wanted if _has(meta.genres, meta.tags, name))
        if hits == len(wanted):
            strict.append(cand)
        elif hits:
            partial.append(cand)
    return strict + partial


_RE_SEASON_TAIL = re.compile(
    r"(?:\s*[-:–,]\s*|\s+)(?:\d+(?:st|nd|rd|th)?\s+season|season\s+\d+|part\s+\d+|cour\s+\d+|\d+\s+сезон|сезон\s+\d+"
    r"|часть\s+\d+|[ivx]{1,4}|\d{1,2})\s*$",
    re.IGNORECASE,
)


def strip_season(title: str) -> str:
    """«Re:Zero … 2nd Season» / «… 2» → the franchise's title: jut.su keeps all seasons of a series on one page."""
    stripped = _RE_SEASON_TAIL.sub("", title).strip(" -:–,")
    return stripped if len(stripped) >= 3 else title


_RE_WORD = re.compile(r"\w+")
_RE_LATIN_WORD = re.compile(r"[A-Za-z0-9]+")


def short_query(title: str) -> str:
    """The distinctive start of a title as jut.su's quick search likes it: punctuation gone, up to two words longer
    than two letters («Re Zero kara», «Mushoku Tensei», «Tate no Yuusha», «Реинкарнация безработного») — short words
    around them («no», «с») stay, the substring has to match. The site's search is a punctuation-blind substring match
    over its own Russian and original titles, so a long exact title («Re:ZERO – Жизнь с нуля в альтернативном мире»)
    finds nothing where «Re Zero» finds the show. Latin words inside a Russian title are dropped."""
    words = _RE_WORD.findall(strip_season(title).replace("'", "").replace("’", ""))
    if re.search("[а-яё]", title.lower()):
        words = [w for w in words if not _RE_LATIN_WORD.fullmatch(w)] or words
    out: list[str] = []
    long = 0
    for word in words:
        out.append(word)
        if len(word) > 2:
            long += 1
            if long == 2:
                break
    return " ".join(out)


def _title_variants(titles: list[str]) -> set[str]:
    """Normalized forms of AniList titles to compare with a jut.su page: the title without its season marker and the
    franchise part before a colon («Kimetsu no Yaiba: Yuukaku-hen» → «kimetsu no yaiba»)."""
    out: set[str] = set()
    for title in titles:
        for part in (title, re.split(r"\s*[:：]\s*", title, maxsplit=1)[0]):
            key = normalize(strip_season(part))
            if len(key) >= 4:
                out.add(key)
    return out


def match_score(anime: Anime, cand: Candidate) -> float:
    """How well a jut.su page's titles (Russian, the original one the site lists, aliases) match an AniList entry's
    (romaji, English, synonyms), 0..100: whole-string similarity, so «Tensura Nikki: Tensei shitara Slime Datta Ken» is
    not «Tensei shitara Slime Datta Ken» although it contains it. There is no episode-count penalty: AniList entries are
    single seasons, a jut.su page holds all of them («Slime»: 12 + 12 + 24 episodes on one page)."""
    wanted = _title_variants(cand.titles)
    best = 0.0
    for query in queries(anime):
        key = normalize(query)
        for variant in wanted:
            best = max(best, float(fuzz.ratio(key, variant)))
    return best


def candidate_queries(cand: Candidate) -> list[str]:
    """Search strings for jut.su, best first: the romaji title (the site lists the original title of every show), then a
    Russian synonym AniList carries; both shortened (:func:`short_query`), season markers dropped — jut.su keeps all
    seasons of a series on one page, so «2nd Season» and «Part 2» entries search the same string. At most ``MAX_QUERIES``."""
    cyrillic = [t_ for t_ in cand.titles if re.search("[а-яё]", t_.lower())]
    latin = [t_ for t_ in cand.titles if t_ not in cyrillic and re.search("[a-z]", t_.lower())]
    out: list[str] = []
    seen: set[str] = set()
    for title in [*latin[:1], *cyrillic[:1], *latin[1:2]]:
        query = short_query(title)
        key = normalize(query)
        if len(key) >= 3 and key not in seen:
            seen.add(key)
            out.append(query)
    return out[:MAX_QUERIES]


# --- results -------------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class RecItem:
    """One pick: a jut.su anime with AniList's numbers and a one-line reason."""

    slug: str
    title: str
    title_en: str | None = None
    rating: float | None = None
    genres: list[str] = field(default_factory=list)
    year: int | None = None
    episodes: int | None = None
    why: str = ""
    poster: str | None = None
    banner: str | None = None
    anilist_id: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "title": self.title,
            "title_en": self.title_en,
            "rating": self.rating,
            "genres": list(self.genres),
            "year": self.year,
            "episodes": self.episodes,
            "why": self.why,
            "poster": self.poster,
            "banner": self.banner,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RecItem:
        return cls(
            slug=str(data["slug"]),
            title=str(data.get("title") or data["slug"]),
            title_en=data.get("title_en"),
            rating=data.get("rating"),
            genres=list(data.get("genres") or []),
            year=data.get("year"),
            episodes=data.get("episodes"),
            why=str(data.get("why") or ""),
            poster=data.get("poster"),
            banner=data.get("banner"),
        )


@dataclass(slots=True)
class Recommendation:
    request: str
    filter: RecFilter
    items: list[RecItem] = field(default_factory=list)
    candidates: int = 0  # AniList entries that passed the filter (before jut.su)
    lookups: int = 0  # jut.su searches this run needed (0 = everything came from the cache)
    llm_filter: bool = False  # the filter came from the LLM (False = keyword reading)


class RecommendError(Exception):
    """AniList could not be asked (network, rate limit): nothing to recommend from."""


Images = Callable[[Anime], dict[str, str | None]]
Adopt = Callable[[Anime, Artwork | None], Awaitable[None]]


@dataclass(slots=True)
class _Run:
    """Counters of one recommend() call."""

    lookups: int = 0
    site_down: bool = False
    exhausted: bool = False
    memo: dict[str, list[Anime]] = field(
        default_factory=dict
    )  # normalized query -> the site's answer (seasons share one)


class Recommender:
    """``recommend(request, limit)`` → :class:`Recommendation`; see the module docstring for the pipeline."""

    def __init__(
        self,
        repo: Repo,
        providers: HttpProviders,
        *,
        matcher: MatcherFn,
        resolver_cfg: ResolverConfig,
        cfg: RecommendConfig,
        search: SearchFn,
        llm: LlmFn | None = None,
        library_slugs: Callable[[], Awaitable[Iterable[str]]] | None = None,
        queue_slugs: Callable[[], Iterable[str]] = lambda: (),
        images: Images | None = None,
        adopt: Adopt | None = None,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        log: logging.Logger | None = None,
    ) -> None:
        self.repo = repo
        self.providers = providers
        self.cfg = cfg
        self.llm = llm
        self.titles = TitleResolver(
            repo, matcher, resolver_cfg, llm=None
        )  # the resolver without the LLM step
        self._search = search
        self._library_slugs = library_slugs or repo.library_slugs
        self._queue_slugs = queue_slugs
        self._images = images or (lambda _a: {"poster": None, "banner": None})
        self._adopt = adopt
        self._today = today
        self._now = now
        self.log = log or get_logger("recommend")

    # --- public ------------------------------------------------------------------------------------------------------

    async def recommend(
        self, request: str, limit: int = 5, *, exclude: Iterable[str] = (), flt: RecFilter | None = None
    ) -> Recommendation:
        """Up to ``limit`` picks for ``request``; ``exclude`` = slugs already shown, ``flt`` = a filter parsed before
        (the «ещё» button reuses it). Raises :class:`RecommendError` when AniList cannot be reached."""
        started = time.monotonic()
        request = " ".join((request or "").split())[:REQUEST_MAX] or self.cfg.default_query
        from_llm = False
        if flt is None:
            flt, from_llm = await self.parse_request(request)
        try:
            raw = await self.providers.discover(flt.discover_query())
        except ProviderError as e:
            raise RecommendError(str(e)) from e
        cands = filter_candidates(raw, flt)
        skip = await self._excluded(flt, exclude)
        run = _Run()
        picks = await self._pick(cands, skip, max(1, limit), run)
        await self.adopt(picks)
        items = [self._item(anime, cand) for anime, cand in picks]
        await self.explain(request, flt, items, [cand for _a, cand in picks])
        rec = Recommendation(request, flt, items, len(cands), run.lookups, from_llm)
        event(
            self.log,
            "recommend",
            request=request,
            llm_filter=from_llm,
            fetched=len(raw),
            candidates=len(cands),
            picks=len(items),
            lookups=run.lookups,
            ms=round((time.monotonic() - started) * 1000),
        )
        return rec

    async def parse_request(self, request: str) -> tuple[RecFilter, bool]:
        """``(filter, from_llm)``: one LLM call, validated and merged with the keyword reading; the keyword reading
        alone when there is no LLM or it failed."""
        today = self._today()
        keyword = fallback_filter(request, today=today)
        if self.llm is None:
            return keyword, False
        try:
            text = await self.llm(build_filter_prompt(request, today))
            parsed = parse_filter_answer(text)
        except Exception as e:  # noqa: BLE001 - timeouts, HA/HTTP errors: the keyword reading is the fallback
            event(self.log, "recommend.filter_failed", level=logging.WARNING, error=repr(e)[:200])
            return keyword, False
        if parsed is None:
            event(self.log, "recommend.filter_unparsable", level=logging.WARNING)
            return keyword, False
        return merge_filters(parsed, keyword), True

    async def explain(
        self, request: str, flt: RecFilter, items: list[RecItem], cands: list[Candidate]
    ) -> None:
        """Fill ``why`` of every item: one LLM call for all, a plain line for what the LLM did not cover."""
        if not items:
            return
        answers: dict[str, str] = {}
        if self.llm is not None:
            try:
                text = await self.llm(build_why_prompt(request, flt, items, cands))
                answers = parse_why(text, [it.slug for it in items])
            except Exception as e:  # noqa: BLE001
                event(self.log, "recommend.why_failed", level=logging.WARNING, error=repr(e)[:200])
        for item in items:
            item.why = answers.get(item.slug) or default_why(item)

    # --- hiding ------------------------------------------------------------------------------------------------------

    async def hidden(self) -> list[str]:
        return [str(s) for s in await self.repo.get_setting(SETTING_HIDDEN, []) or []]

    async def hide(self, slug: str) -> bool:
        """«скрыть»: never recommend ``slug`` again. False when it was hidden already."""
        hidden = await self.hidden()
        if slug in hidden:
            return False
        await self.repo.set_setting(SETTING_HIDDEN, [*hidden, slug])
        return True

    async def unhide(self, slug: str) -> bool:
        hidden = await self.hidden()
        if slug not in hidden:
            return False
        await self.repo.set_setting(SETTING_HIDDEN, [s for s in hidden if s != slug])
        return True

    # --- internals ---------------------------------------------------------------------------------------------------

    async def _excluded(self, flt: RecFilter, exclude: Iterable[str]) -> set[str]:
        skip = set(exclude) | set(await self.hidden())
        if flt.exclude_watched:
            skip |= set(await self._library_slugs())
            skip |= set(self._queue_slugs())
        return skip

    async def _pick(
        self, cands: list[Candidate], skip: set[str], limit: int, run: _Run
    ) -> list[tuple[Anime, Candidate]]:
        picks: list[tuple[Anime, Candidate]] = []
        taken = set(skip)
        for cand in cands:
            if len(picks) >= limit:
                break
            slug, anime = await self._resolve(cand, run)
            if slug is None or slug in taken:
                continue  # seasons of one franchise land on one slug: the best-rated entry wins
            if anime is None:  # mapped earlier, but the catalogue row is gone: find it again
                anime = await self._lookup(cand, run)
                if anime is None:
                    continue
            taken.add(slug)
            picks.append((anime, cand))
        return picks

    async def _resolve(self, cand: Candidate, run: _Run) -> tuple[str | None, Anime | None]:
        """``(slug, anime)`` of an AniList candidate on jut.su: from the cache, else titles → resolver / site search →
        verified. ``anime`` is None when only the cached slug is known (no catalogue row); ``(None, None)`` = not there
        (or not looked up: the budget is spent / the site is down)."""
        try:
            anilist_id = int(cand.id)
        except ValueError:
            return None, None
        known, slug, checked = await self.repo.get_anilist_slug(anilist_id)
        if known and slug:
            return slug, await self.repo.get_anime(slug, with_episodes=False)
        if known and not self._stale(checked):
            return None, None
        if run.site_down or run.exhausted:
            return None, None
        anime = await self._lookup(cand, run)
        if run.site_down or (anime is None and run.exhausted):
            return (
                (anime.slug, anime) if anime else (None, None)
            )  # a half-answered lookup is not a «not on jut.su»
        await self.repo.set_anilist_slug(anilist_id, anime.slug if anime else None)
        return (anime.slug, anime) if anime else (None, None)

    def _stale(self, checked_at: str | None) -> bool:
        try:
            stamp = datetime.fromisoformat(checked_at or "")
        except ValueError:
            return True
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        return self._now() - stamp > NEGATIVE_TTL

    async def _lookup(self, cand: Candidate, run: _Run) -> Anime | None:
        async def search(query: str) -> list[Anime]:
            key = normalize(query)
            if key in run.memo:
                return run.memo[key]
            if run.lookups >= self.cfg.max_site_lookups:
                run.exhausted = True
                return []
            run.lookups += 1
            try:
                run.memo[key] = await self._search(query)
            except Exception as e:  # noqa: BLE001 - LoginExpired / SiteError / anything: stop asking the site
                run.site_down = True
                event(self.log, "recommend.site_failed", level=logging.WARNING, error=repr(e)[:200])
                return []
            return run.memo[key]

        def best_of(animes: list[Anime]) -> Anime | None:
            best = max(animes, key=lambda a: match_score(a, cand), default=None)
            return best if best is not None and match_score(best, cand) >= VERIFY_SCORE else None

        for query in candidate_queries(cand):
            result = await self.titles.resolve(query, search=search)
            if run.site_down:
                return None
            found = best_of(list(result.candidates))
            if (
                found is None and result.slug is not None
            ):  # a «sure» local match that is not this title: ask the site too
                found = best_of(await search(query))
            if found is not None:
                return found
            if run.exhausted:
                return None
        return None

    def _item(self, anime: Anime, cand: Candidate) -> RecItem:
        meta = cand.meta
        images = self._images(anime)
        return RecItem(
            slug=anime.slug,
            title=anime.title,
            title_en=anime.title_en or None,
            rating=meta.rating if meta else None,
            genres=list(meta.genres[:4]) if meta else [],
            year=(meta.season_year if meta else None) or cand.year,
            episodes=(meta.episodes if meta else None) or cand.episodes or anime.episode_count,
            poster=images.get("poster"),
            banner=images.get("banner"),
            anilist_id=int(cand.id) if cand.id.isdigit() else None,
        )

    async def adopt(self, picks: list[tuple[Anime, Candidate]]) -> None:
        """Make the picks first-class: AniList's scores (so the tiles show «★ 8.7»), the AniList cover when no artwork
        row exists yet, and whatever the service wants to do with a new catalogue entry (``adopt`` callback)."""
        for anime, cand in picks:
            art = None
            if cand.meta is not None:
                await self.repo.set_meta(anime.slug, cand.meta)
                if cand.cover_url and await self.repo.get_artwork(anime.slug) is None:
                    art = await self.repo.set_artwork(
                        Artwork(anime.slug, cand.cover_url, cand.banner_url, "anilist", meta=cand.meta)
                    )
            if self._adopt is not None:
                await self._adopt(anime, art)


# --- the «почему» --------------------------------------------------------------------------------------------------------

WHY_PROMPT = (
    "You recommend anime to a friend. You are a JSON writer, not a home assistant: do not use any tools, do not "
    "control any devices. For EVERY title below write ONE short sentence in Russian (at most {max} characters) "
    "saying why it fits the request: mention the genre, the mood or what it is about; no spoilers, no markdown, no "
    "quotation marks around the title, do not repeat the rating.\n"
    "Answer with JSON only and nothing else: an object whose keys are the slugs and whose values are the "
    'sentences, e.g. {{"slug-one": "…", "slug-two": "…"}}.\n'
    'Request: "{request}"\nMood hints: {mood}\nTitles:\n{titles}\n'
)


def build_why_prompt(request: str, flt: RecFilter, items: list[RecItem], cands: list[Candidate]) -> str:
    lines = []
    for n, (item, cand) in enumerate(zip(items, cands, strict=False), 1):
        meta = cand.meta
        parts = [f"{n}. slug={item.slug}", f"title: {item.title}"]
        if item.title_en:
            parts.append(f"en: {item.title_en}")
        if item.year:
            parts.append(f"year: {item.year}")
        if item.episodes:
            parts.append(f"episodes: {item.episodes}")
        if item.rating:
            parts.append(f"score: {item.rating}")
        if item.genres:
            parts.append("genres: " + ", ".join(item.genres))
        if meta is not None and meta.tags:
            parts.append("tags: " + ", ".join(meta.tag_names(TAG_MIN_RANK)[:6]))
        if meta is not None and meta.description:
            parts.append("synopsis: " + meta.description)
        lines.append(" | ".join(parts))
    return WHY_PROMPT.format(
        max=WHY_MAX,
        request=request.replace('"', "'")[:REQUEST_MAX],
        mood=", ".join(flt.mood) or "none",
        titles="\n".join(lines),
    )


def parse_why(text: str, slugs: list[str]) -> dict[str, str]:
    """``{slug: sentence}`` out of the LLM's JSON (unknown keys and empty values ignored); ``{}`` when unusable."""
    obj = _json_object(text)
    if obj is None:
        return {}
    known = {s.lower(): s for s in slugs}
    out: dict[str, str] = {}
    for key, value in obj.items():
        slug = known.get(str(key).strip().lower())
        if slug is None or not isinstance(value, str):
            continue
        line = " ".join(value.split()).strip("\"'«» ")
        if line:
            out[slug] = line if len(line) <= WHY_MAX else line[: WHY_MAX - 1].rstrip() + "…"
    return out


def default_why(item: RecItem) -> str:
    """The reason when the LLM gave none: the genres, from AniList."""
    return t("recommend.why_default", genres=", ".join(item.genres)) if item.genres else ""


# --- text of a card ------------------------------------------------------------------------------------------------------


def episodes_text(count: int | None) -> str:
    """«24 серии» / «1 серия» / «12 серий» (the locale decides the forms)."""
    if not count:
        return ""
    return t(f"recommend.episodes_{plural_form(count, get_locale())}", count=count)


def card_text(n: int, item: dict[str, Any] | RecItem) -> str:
    """One pick as a Telegram text block: ``1. Title ★ 8.7 · 2021 · 24 серии`` and the reason under it."""
    data = item.as_dict() if isinstance(item, RecItem) else item
    facts = []
    if data.get("rating"):
        facts.append(t("rating.badge", rating=f"{data['rating']:.1f}"))
    if data.get("year"):
        facts.append(str(data["year"]))
    if eps := episodes_text(data.get("episodes")):
        facts.append(eps)
    head = t("recommend.card", n=n, title=data["title"], facts=" · ".join(facts))
    return head + ("\n" + data["why"] if data.get("why") else "")


def next_refresh_due(last_iso: str | None, now: datetime, hours: int) -> bool:
    """True when the dashboard row was never refreshed or is older than ``hours``."""
    try:
        last = datetime.fromisoformat(last_iso or "")
    except ValueError:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    return now - last >= timedelta(hours=hours)
