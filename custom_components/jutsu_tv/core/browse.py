"""The catalogue: filter/result models, the compact query string and the words → filters resolver.

The site's catalogue (https://jut.su/anime/) filters by genre, «Тип» (a theme: Меха, Школа, …), release year and an
order. Everything that crosses a boundary (HA's ``input_text.jutsu_catalog_query``, ``GET /catalog``, Telegram's
callback data) uses one compact query string::

    genre=action,comedy;type=school;year=2024,2025;sort=name;page=2;q=титаны

Tokens are separated by ``;``, values by ``,``; every token is optional; ``sort=rating`` (the site's default order),
``page=1`` and empty tokens are dropped by :meth:`CatalogQuery.canonical`. Keys are the site's own ones (``fantasy``,
``2015-2023``, ``ongoing``, ``before2000``). :func:`toggle` is what a chip tap does (the HA script
``jutsu_catalog_toggle`` renders the same logic in Jinja). Pure functions, no I/O.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

KIND_GENRE = "genre"
KIND_TYPE = "type"
KIND_YEAR = "year"
KIND_SORT = "sort"
KIND_PAGE = "page"
KIND_TEXT = "q"
LIST_KINDS = (KIND_GENRE, KIND_TYPE, KIND_YEAR)
SORT_DEFAULT = "rating"
KEY_RE = re.compile(r"[a-z0-9-]{1,40}")
QUERY_MAX = 255  # input_text's own limit


@dataclass(frozen=True, slots=True)
class FilterOption:
    key: str
    label: str

    def as_dict(self) -> dict[str, str]:
        return {"key": self.key, "label": self.label}


@dataclass(slots=True)
class CatalogFilters:
    """What the site's «Выбрать категории» panel offers."""

    genres: list[FilterOption] = field(default_factory=list)
    types: list[FilterOption] = field(default_factory=list)
    years: list[FilterOption] = field(default_factory=list)
    sorts: list[FilterOption] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.genres or self.types or self.years or self.sorts)

    def options(self, kind: str) -> list[FilterOption]:
        return {
            KIND_GENRE: self.genres,
            KIND_TYPE: self.types,
            KIND_YEAR: self.years,
            KIND_SORT: self.sorts,
        }.get(kind, [])

    def label(self, kind: str, key: str) -> str:
        return next((o.label for o in self.options(kind) if o.key == key), key)

    def as_dict(self) -> dict[str, list[dict[str, str]]]:
        return {
            "genres": [o.as_dict() for o in self.genres],
            "types": [o.as_dict() for o in self.types],
            "years": [o.as_dict() for o in self.years],
            "sorts": [o.as_dict() for o in self.sorts],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CatalogFilters:
        def options(name: str) -> list[FilterOption]:
            return [FilterOption(str(o["key"]), str(o["label"])) for o in data.get(name) or []]

        return cls(options("genres"), options("types"), options("years"), options("sorts"))

    def sanitize(self, query: CatalogQuery) -> CatalogQuery:
        """The query without keys the site does not offer (a stale chip, a typo); no filters known = unchanged."""
        if not self:
            return query

        def keep(kind: str, keys: tuple[str, ...]) -> tuple[str, ...]:
            known = {o.key for o in self.options(kind)}
            return tuple(k for k in keys if k in known)

        sort = query.sort if query.sort == SORT_DEFAULT or query.sort in {o.key for o in self.sorts} else ""
        return CatalogQuery(
            genres=keep(KIND_GENRE, query.genres),
            types=keep(KIND_TYPE, query.types),
            years=keep(KIND_YEAR, query.years),
            sort=sort or SORT_DEFAULT,
            page=query.page,
            text=query.text,
        )


@dataclass(slots=True)
class CatalogCard:
    """One catalogue tile (the site's block: poster, title, counts; the year comes from its tooltip)."""

    slug: str
    title: str
    title_en: str | None = None
    poster_url: str | None = None
    year: int | None = None
    episodes_count: int | None = None
    films_count: int | None = None
    seasons_count: int | None = None
    kind: str = "tv"  # "tv" (episodes) | "film" (a films-only entry)
    ongoing: bool = False
    in_my_list: bool | None = None  # logged-in catalogue marks the user's «Мои аниме»


@dataclass(slots=True)
class CatalogPage:
    items: list[CatalogCard] = field(default_factory=list)
    page: int = 1  # the site's 1-based page (30 items)
    has_next: bool = False


@dataclass(frozen=True, slots=True)
class CatalogQuery:
    genres: tuple[str, ...] = ()
    types: tuple[str, ...] = ()
    years: tuple[str, ...] = ()
    sort: str = SORT_DEFAULT
    page: int = 1
    text: str = ""

    def canonical(self) -> str:
        parts: list[str] = []
        for kind, keys in ((KIND_GENRE, self.genres), (KIND_TYPE, self.types), (KIND_YEAR, self.years)):
            if keys:
                parts.append(f"{kind}={','.join(keys)}")
        if self.sort and self.sort != SORT_DEFAULT:
            parts.append(f"{KIND_SORT}={self.sort}")
        if self.page > 1:
            parts.append(f"{KIND_PAGE}={self.page}")
        if self.text:
            parts.append(f"{KIND_TEXT}={self.text}")
        return ";".join(parts)

    def with_page(self, page: int) -> CatalogQuery:
        return CatalogQuery(self.genres, self.types, self.years, self.sort, max(1, page), self.text)

    @property
    def filtered(self) -> bool:
        return bool(self.genres or self.types or self.years or self.text)


def clean_text(text: str) -> str:
    """Free text of a query: no separators, one line, at most 40 characters."""
    return " ".join(re.sub(r"[;=]", " ", text or "").split())[:40]


def keys(value: str) -> tuple[str, ...]:
    seen: list[str] = []
    for raw in value.split(","):
        key = raw.strip().lower()
        if KEY_RE.fullmatch(key) and key not in seen:
            seen.append(key)
    return tuple(seen)


def parse_query(text: str | None) -> CatalogQuery:
    """``"genre=action,comedy;year=2024;sort=name"`` → :class:`CatalogQuery`; unknown tokens are ignored."""
    values: dict[str, str] = {}
    for part in (text or "").split(";"):
        name, sep, value = part.partition("=")
        if sep:
            values[name.strip().lower()] = value.strip()
    sort = values.get(KIND_SORT, "").lower()
    try:
        page = max(1, int(values.get(KIND_PAGE, "1") or 1))
    except ValueError:
        page = 1
    return CatalogQuery(
        genres=keys(values.get(KIND_GENRE, "")),
        types=keys(values.get(KIND_TYPE, "")),
        years=keys(values.get(KIND_YEAR, "")),
        sort=sort if KEY_RE.fullmatch(sort) else SORT_DEFAULT,
        page=page,
        text=clean_text(values.get(KIND_TEXT, "")),
    )


def toggle(query: str | None, kind: str, key: str) -> str:
    """What a chip tap does to the helper's text: add/remove ``key`` in a list token (genre/type/year), set/clear
    ``sort`` (tapping the active one clears it), set ``page``; ``kind="reset"`` clears everything. Any change but a
    page change drops ``page`` (a new filter starts on page 1). Returns the canonical query string."""
    q = parse_query(query)
    if kind == "reset":
        return ""
    if kind == KIND_PAGE:
        try:
            page = int(key)
        except ValueError:
            return q.canonical()
        return q.with_page(page).canonical() if page > 0 else q.canonical()
    if kind not in (*LIST_KINDS, KIND_SORT) or not KEY_RE.fullmatch(key):
        return q.canonical()
    if kind == KIND_SORT:
        sort = SORT_DEFAULT if q.sort == key else key
        return CatalogQuery(q.genres, q.types, q.years, sort, 1, q.text).canonical()
    lists = {KIND_GENRE: q.genres, KIND_TYPE: q.types, KIND_YEAR: q.years}
    current = lists[kind]
    lists[kind] = tuple(k for k in current if k != key) if key in current else (*current, key)
    return CatalogQuery(lists[KIND_GENRE], lists[KIND_TYPE], lists[KIND_YEAR], q.sort, 1, q.text).canonical()


# --- words → filters (Telegram: «каталог боевик 2025 по алфавиту») ------------------------------------------------------
_SORT_PHRASES: tuple[tuple[str, str], ...] = (
    (r"по\s+дате\s+добавлени\w*|недавно\s+добавленн\w*|добавленн\w*", "add"),
    (r"по\s+алфавиту|алфавит\w*|по\s+названию", "name"),
    (r"по\s+количеству\s+серий|по\s+числу\s+серий|по\s+кол-?ву\s+серий|самые\s+длинные|длинные", "count"),
    (r"по\s+году(?:\s+выхода)?|по\s+дате(?:\s+выхода)?|свежие|новинки|новые|недавние", "date"),
    (r"по\s+рейтингу|рейтинг\w*|лучшие|топ|популярные", SORT_DEFAULT),
)
_STOP = frozenset(
    [
        "аниме",
        "сериал",
        "сериалы",
        "сериала",
        "жанр",
        "жанры",
        "жанра",
        "тема",
        "темы",
        "тип",
        "типа",
        "год",
        "года",
        "годы",
        "выпуска",
        "по",
        "в",
        "за",
        "и",
        "с",
        "на",
        "для",
        "до",
        "каталог",
        "каталоге",
        "каталога",
        "покажи",
        "показать",
        "найди",
        "хочу",
        "мне",
        "фильтр",
        "фильтры",
        "категории",
        "категория",
    ]
)
_ONGOING = frozenset(["онгоинг", "онгоинги", "ongoing", "выходящие", "идущие", "текущие"])
_ALIASES = {"фентези": "фэнтези", "фэнтэзи": "фэнтези", "ужастики": "ужасы", "ужастик": "ужасы"}
_YEAR_RE = re.compile(r"(?:19|20)\d{2}")


def _norm(text: str) -> str:
    return re.sub(r"[^\w\s-]", " ", (text or "").lower().replace("ё", "е"))


def _closeness(word: str, label: str) -> int:
    """Length of the common prefix when it is long enough to count as the same word (0 = no match)."""
    n = 0
    for a, b in zip(word, label, strict=False):
        if a != b:
            break
        n += 1
    return n if n >= max(4, min(len(word), len(label)) - 2) else 0


def _match_option(word: str, options: list[FilterOption]) -> FilterOption | None:
    best: tuple[int, FilterOption] | None = None
    for opt in options:
        if word == opt.key:
            return opt
        for part in _norm(opt.label).split():
            score = _closeness(word, part)
            if score and (best is None or score > best[0]):
                best = (score, opt)
    return best[1] if best else None


def _year_option(year: int, filters: CatalogFilters, *, before: bool) -> FilterOption | None:
    keys = {o.key: o for o in filters.years}
    if before and f"before{year}" in keys:
        return keys[f"before{year}"]
    if str(year) in keys:
        return keys[str(year)]
    for key, option in keys.items():
        m = re.fullmatch(r"(\d{4})-(\d{4})", key)
        if m and int(m.group(1)) <= year <= int(m.group(2)):
            return option
    if year < 2000 and "before2000" in keys:
        return keys["before2000"]
    return None


def resolve_words(text: str, filters: CatalogFilters) -> CatalogQuery:
    """Free words → a query: genre/«тип» names (stem match, Russian labels or the site's keys), years («2025»,
    «до 2000», «онгоинг»), an order phrase («по алфавиту»); the words nothing matched become the text search."""
    norm = " ".join(_norm(text).split())
    sort = SORT_DEFAULT
    for pattern, value in _SORT_PHRASES:
        m = re.search(rf"(?<!\w)(?:{pattern})(?!\w)", norm)
        if m:
            sort = value
            norm = " ".join((norm[: m.start()] + " " + norm[m.end() :]).split())
            break
    genres: list[str] = []
    types: list[str] = []
    years: list[str] = []
    rest: list[str] = []
    words = [_ALIASES.get(w, w) for w in norm.split()]
    for i, word in enumerate(words):
        if word in _STOP:
            continue
        if word in _ONGOING:
            if any(o.key == "ongoing" for o in filters.years):
                years.append("ongoing")
            continue
        if _YEAR_RE.fullmatch(word):
            opt = _year_option(int(word), filters, before=i > 0 and words[i - 1] == "до")
            if opt is not None:
                years.append(opt.key)
                continue
        genre = _match_option(word, filters.genres)
        theme = _match_option(word, filters.types)
        if genre is not None and (theme is None or _score(word, genre) >= _score(word, theme)):
            genres.append(genre.key)
        elif theme is not None:
            types.append(theme.key)
        else:
            rest.append(word)
    return CatalogQuery(
        genres=_unique(genres),
        types=_unique(types),
        years=_unique(years),
        sort=sort,
        text=clean_text(" ".join(rest)),
    )


def _score(word: str, option: FilterOption) -> int:
    if word == option.key:
        return 99
    return max((_closeness(word, p) for p in _norm(option.label).split()), default=0)


def _unique(keys: list[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(keys))


def describe(query: CatalogQuery, filters: CatalogFilters) -> str:
    """«Боевик, Комедия, 2024» — the chosen filters by their labels (the order is not part of it)."""
    names = [filters.label(KIND_GENRE, k) for k in query.genres]
    names += [filters.label(KIND_TYPE, k) for k in query.types]
    names += [filters.label(KIND_YEAR, k) for k in query.years]
    if query.text:
        names.append(f"«{query.text}»")
    return ", ".join(names)
