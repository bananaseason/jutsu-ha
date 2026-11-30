"""match(query, catalogue) -> list[Match] with rapidfuzz over titles, aliases and transliterations."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from rapidfuzz import fuzz

from ..core.models import Anime

EXACT_SCORE = 1.0  # the query equals a title/alias: act even when a longer title contains it
STRONG_SCORE = 0.85  # one strong match → act
STRONG_GAP = 0.15  # ... and ≥ 0.15 above the runner-up
PLAUSIBLE_SCORE = 0.6  # below this a candidate is not even offered
WEAK_CANDIDATE_FACTOR = 0.97  # transliterated forms rank a hair below the real titles
MIN_ALIAS_CHARS = 3  # an alias with fewer letters/digits (spaces not counted) is noise: never used
EXACT_ONLY_MAX = 4  # aliases up to this long («AoT», «FMAB», «ОПМ») count only when the query *is* the alias
# a longer alias counts from this fuzzy score: «love lies» is not «solo leveling» at 0.6
ALIAS_MIN_SCORE = 0.75
WORD_SCORE = 75  # ``names_only``: a query word is (a typo of) a title word from this ratio up («нарута» ~ «наруто» = 83)
# A spoken title reaches us as speech-to-text heard it («Хоримия» may come as «Харими Наджуцу»):
SOUND_FACTOR = (
    0.85  # a match of the *sound keys* (unstressed vowels merged) counts this much of a spelled one ...
)
SOUND_MAX = (
    STRONG_SCORE - 0.01
)  # ... and never alone decides: it adds a candidate for the LLM, no automatic pick
SPAN_FACTOR = 0.8  # per query word left out, only when the whole query finds nothing (``match``)
MAX_SPAN_WORDS = 6  # longer queries are not cut into spans
MIN_SPAN_CHARS = 4  # a span shorter than this (letters only) says nothing


@dataclass(slots=True)
class Match:
    anime: Anime
    score: float  # 0..1


_RE_JUNK = re.compile(r"[^\w\s]", re.UNICODE)
_RE_WS = re.compile(r"\s+")


def normalize(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = _RE_JUNK.sub(" ", text)
    return _RE_WS.sub(" ", text).strip()


# --- transliteration (both directions; good enough for fuzzy comparison, not for display) ---------------------------
_RU_TO_LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k",
    "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh",
    "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}  # fmt: skip
_LAT_TO_RU = [  # longest first
    ("shch", "щ"), ("sch", "щ"), ("tsu", "цу"), ("chi", "чи"), ("shi", "ши"), ("tch", "ч"),
    ("kh", "х"), ("zh", "ж"), ("ch", "ч"), ("sh", "ш"), ("ts", "ц"), ("ya", "я"), ("yu", "ю"), ("yo", "ё"),
    ("ja", "дзя"), ("ju", "дзю"), ("jo", "дзё"), ("ee", "и"), ("oo", "у"), ("ou", "о"), ("ph", "ф"), ("th", "т"),
    ("a", "а"), ("b", "б"), ("c", "к"), ("d", "д"), ("e", "е"), ("f", "ф"), ("g", "г"), ("h", "х"), ("i", "и"),
    ("j", "дж"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"), ("p", "п"), ("q", "к"), ("r", "р"),
    ("s", "с"), ("t", "т"), ("u", "у"), ("v", "в"), ("w", "в"), ("x", "кс"), ("y", "й"), ("z", "з"),
]  # fmt: skip


def translit_ru_to_lat(text: str) -> str:
    return "".join(_RU_TO_LAT.get(ch, ch) for ch in text)


def translit_lat_to_ru(text: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(text):
        for src, dst in _LAT_TO_RU:
            if text.startswith(src, i):
                out.append(dst)
                i += len(src)
                break
        else:
            out.append(text[i])
            i += 1
    return "".join(out).replace("ё", "е")


# --- sound: how a Russian title sounds, the way speech-to-text spells it -------------------------------------------------
# Unstressed «о» is said «а», «е»/«э»/«я» drift to «и»/«а», «ы» to «и»; doubled letters are one sound. Both the query and
# the titles are reduced the same way, so «харими» meets «хоримия» (0.92) where the spelling gives 0.77.
_SOUND = str.maketrans(
    {"о": "а", "е": "и", "э": "и", "я": "а", "ю": "у", "ы": "и", "й": "и", "ь": None, "ъ": None}
)
_RE_DOUBLE = re.compile(r"(\w)\1+")


def sound_key(norm: str) -> str:
    """A normalised Russian string as it sounds (Latin letters stay as they are)."""
    return _RE_DOUBLE.sub(r"\1", norm.translate(_SOUND))


def spans(norm: str) -> list[tuple[str, float]]:
    """For 2..``MAX_SPAN_WORDS`` words every shorter run of the words of ``norm``, with ``SPAN_FACTOR`` per word left
    out: «харими наджуцу» → «харими» (0.8), «наджуцу» (0.8)."""
    words = norm.split()
    out: list[tuple[str, float]] = []
    if not 2 <= len(words) <= MAX_SPAN_WORDS:
        return out
    for size in range(len(words) - 1, 0, -1):
        for start in range(len(words) - size + 1):
            part = " ".join(words[start : start + size])
            if compact_length(part) >= MIN_SPAN_CHARS:
                out.append((part, SPAN_FACTOR ** (len(words) - size)))
    return out


# --- scoring ----------------------------------------------------------------------------------------------------------
def compact_length(norm: str) -> int:
    """Letters and digits of a normalised string, spaces not counted."""
    return len(norm.replace(" ", ""))


@lru_cache(maxsize=8192)
def _prepared(title_ru: str, title_en: str, aliases: tuple[str, ...]) -> tuple[tuple[str, float, float], ...]:
    """``(normalised string, weight, floor)`` an anime can be found by. Cached: a catalogue of ~600 titles with a few
    aliases each is normalised and transliterated once, not on every query.

    ``floor`` is the lowest fuzzy score (0..1) the string may count with. The Russian / English titles have none: a
    typo or a half-remembered title still finds them. Aliases (the ``aliases`` column, the names AniList knows,
    in every language) are noisier: ``ALIAS_MIN_SCORE``, and those up to ``EXACT_ONLY_MAX`` characters («SnK», «OP»,
    «ОПМ») count only when the query *is* the alias (floor 1.0); under ``MIN_ALIAS_CHARS`` they are dropped."""
    out: list[tuple[str, float, float]] = []
    seen: set[str] = set()

    def add(norm: str, weight: float, floor: float) -> None:
        if norm and norm not in seen:
            seen.add(norm)
            out.append((norm, weight, floor))

    ru, en = normalize(title_ru), normalize(title_en)
    for norm in (ru, en):
        add(norm, 1.0, 0.0)
    kept: list[tuple[str, float]] = []  # alias, floor
    for alias in aliases:
        norm = normalize(alias)
        length = compact_length(norm)
        if length < MIN_ALIAS_CHARS:
            continue
        floor = 1.0 if length <= EXACT_ONLY_MAX else ALIAS_MIN_SCORE
        kept.append((norm, floor))
        add(norm, 1.0, floor)
    add(translit_ru_to_lat(ru), WEAK_CANDIDATE_FACTOR, 0.0)
    for norm, floor in kept:
        add(translit_ru_to_lat(norm), WEAK_CANDIDATE_FACTOR, floor)
    if en:
        add(translit_lat_to_ru(en), WEAK_CANDIDATE_FACTOR, 0.0)
    return tuple(out)


def candidates(anime: Anime) -> list[tuple[str, float]]:
    """Normalised strings an anime can be found by, with a weight (1.0 real titles, lower for transliterations)."""
    return [
        (norm, weight)
        for norm, weight, _ in _prepared(anime.title_ru, anime.title_en or "", tuple(anime.aliases))
    ]


def names_only(query: str, anime: Anime) -> bool:
    """True when ``query`` is nothing but the anime's name: one of its strings (spaces aside), or every word of it is (a
    typo of) a word of one of them. «ван пис», «ванпис», «нарута» pass; «<title> в очередь», «<title> это про что» do
    not. The whole-string similarity lets a long title drown two or three foreign words (0.91 ≥ ``STRONG_SCORE``) —
    fine after a command word, wrong for a bare text in a chat shared with the AI assistant: it started the TV."""
    norm = normalize(query)
    words = norm.split()
    if not words:
        return False
    compact = norm.replace(" ", "")
    for text, _weight in candidates(anime):
        if compact == text.replace(" ", ""):
            return True
        tokens = text.split()
        if all(any(fuzz.ratio(word, token) >= WORD_SCORE for token in tokens) for word in words):
            return True
    return False


def score(query: str, candidate: str) -> float:
    """Similarity 0..1 of a normalised query to one normalised candidate string."""
    if not query or not candidate:
        return 0.0
    if query == candidate:
        return 1.0
    q_compact, c_compact = query.replace(" ", ""), candidate.replace(" ", "")
    if q_compact == c_compact:
        return 1.0
    best = max(fuzz.ratio(query, candidate), fuzz.ratio(q_compact, c_compact))
    q_tokens, c_tokens = set(query.split()), candidate.split()
    if len(q_compact) >= 4 and c_tokens:
        covered = sum(1 for t in c_tokens if t in q_tokens) / len(c_tokens)
        if q_tokens and q_tokens <= set(c_tokens):  # every query word is a title word ("фрирен", "ван пис")
            best = max(best, 100 * (0.72 + 0.15 * covered))
        else:  # typo-tolerant partial: "нарута" inside "наруто ураганные хроники"
            partial = fuzz.partial_ratio(query, candidate) if len(query) < len(candidate) else 0
            best = max(best, partial * (0.72 + 0.18 * covered), fuzz.token_set_ratio(query, candidate) * 0.78)
    return min(best, 100) / 100


@lru_cache(maxsize=65536)
def _sound_of(text: str) -> str:
    return sound_key(text)


def match(query: str, catalogue: list[Anime], *, limit: int = 10) -> list[Match]:
    """Fuzzy-match ``query`` against titles (ru/en), aliases and transliterations; best first. Also by sound
    (``SOUND_FACTOR``), and when the whole query finds nothing, by the runs of its words (``spans``): a spoken title
    comes as speech-to-text heard it, sometimes with a misheard extra word («Харими Наджуцу» for «Хоримия»)."""
    norm = normalize(query)
    if not norm:
        return []
    results = _match_variants(norm, [(norm, 1.0, sound_key(norm))], catalogue)
    if not results:
        results = _match_variants(norm, [(p, f, sound_key(p)) for p, f in spans(norm)], catalogue)
    results.sort(key=lambda m: (-m.score, len(m.anime.title_ru)))
    return results[:limit]


def _match_variants(norm: str, variants: list[tuple[str, float, str]], catalogue: list[Anime]) -> list[Match]:
    compact = norm.replace(" ", "")
    results: list[Match] = []
    for anime in catalogue:
        best = 0.0
        for text, weight, floor in _prepared(anime.title_ru, anime.title_en or "", tuple(anime.aliases)):
            if floor >= 1.0:  # exact only: no fuzzy scoring at all
                value = weight if norm == text or compact == text.replace(" ", "") else 0.0
            else:
                sound = _sound_of(text)
                value = 0.0
                for part, factor, part_sound in variants:
                    spelled = score(part, text)
                    heard = score(part_sound, sound)
                    if spelled >= floor:
                        value = max(value, spelled * weight * factor)
                    if heard >= floor:
                        value = max(value, min(heard * SOUND_FACTOR, SOUND_MAX) * weight * factor)
            best = max(best, value)
        if best >= PLAUSIBLE_SCORE:
            results.append(Match(anime=anime, score=round(best, 4)))
    return results


def choose(matches: list[Match]) -> tuple[str, list[Match]]:
    """Apply the disambiguation rules: ``("pick", [best])`` / ``("ask", plausible)`` / ``("none", [])``.

    A lone plausible candidate (nothing else close) is also picked: asking «Что именно? 1. Фрирен» helps nobody.
    """
    if not matches:
        return "none", []
    best = matches[0]
    runner_up = matches[1].score if len(matches) > 1 else 0.0
    if best.score >= EXACT_SCORE > runner_up:  # the query *is* a title or alias
        return "pick", [best]
    if best.score >= STRONG_SCORE and best.score - runner_up >= STRONG_GAP:
        return "pick", [best]
    plausible = [m for m in matches if m.score >= PLAUSIBLE_SCORE]
    if len(plausible) == 1:
        return "pick", plausible
    return "ask", plausible
