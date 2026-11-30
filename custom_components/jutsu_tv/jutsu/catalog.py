"""search() and anime() -> Anime with seasons and episodes."""

from __future__ import annotations

import html as html_lib
import re

from ..core.browse import CatalogCard, CatalogFilters, CatalogPage, FilterOption
from ..core.models import Anime, AnimeDetails, Episode, Season, Tag
from ..jutsu import site
from ..jutsu.client import JutsuClient, ParseError

_WS = re.compile(r"\s+")


def _clean(text: str) -> str:
    return _WS.sub(" ", html_lib.unescape(text)).strip()


# --- public API ------------------------------------------------------------------------------------------------------
async def search(client: JutsuClient, query: str, *, limit: int = 10) -> list[Anime]:
    """Site-side search (the catalogue's ajax "quick search"); anonymous, one request."""
    query = query.strip()
    if not query:
        return []
    body = await client.post(site.SEARCH_PATH, site.search_form(query))
    if body.strip() == site.SEARCH_EMPTY:
        return []
    return parse_catalog_items(body)[:limit]


async def filters(client: JutsuClient) -> CatalogFilters:
    """The catalogue's genres, «Тип» themes, release years and orders (one anonymous GET of ``/anime/``)."""
    return parse_filters(await client.get(site.CATALOG_PATH))


async def browse(
    client: JutsuClient,
    *,
    genres: tuple[str, ...] | list[str] = (),
    types: tuple[str, ...] | list[str] = (),
    years: tuple[str, ...] | list[str] = (),
    sort: str = site.SORT_RATING,
    text: str = "",
    page: int = 1,
) -> CatalogPage:
    """One page (30 items) of the catalogue under the given filters — the request the site's filter panel makes:
    the same ajax POST as the quick search, to ``/anime/<genres>/<years>/order-by-<sort>/`` with ``start_from_page``.
    ``genres`` and ``types`` share the site's single genre list; ``text`` is the quick-search box."""
    path = site.browse_path([*genres, *types], list(years), sort)
    page = max(1, page)
    body = await client.post(path, site.search_form(text.strip(), page))
    if body.strip() == site.SEARCH_EMPTY:
        return CatalogPage([], page, False)
    cards = parse_catalog_cards(body)
    return CatalogPage(cards, page, len(cards) >= site.CATALOG_PAGE_SIZE)


async def anime(client: JutsuClient, slug: str) -> Anime:
    """The anime page: titles, poster, ongoing flag and the full season/episode list. A franchise hub (/naruuto/)
    has its section pages read too (one request each) and merged into one anime."""
    body = await client.get(site.anime_path(slug))
    sections = [path for path, _image in site.RE_HUB_SECTION.findall(body)]
    if not sections or not site.RE_HUB_H1.search(body):
        return parse_anime_page(body, slug)
    pages = {path: await client.get(f"/{path}/") for path in sections}
    return parse_hub_page(body, slug, pages)


async def catalog_page(client: JutsuClient, page: int = 1) -> tuple[list[Anime], int | None]:
    """One page of the full catalogue; returns the items and the next page number (None on the last page)."""
    body = await client.get(site.catalog_path(page))
    return parse_catalog_items(body), parse_next_page(body)


async def catalog(client: JutsuClient, *, max_pages: int | None = None) -> list[Anime]:
    """The whole catalogue (one request per page, rate-limited by the client). Used to build the local index."""
    items: list[Anime] = []
    page: int | None = 1
    fetched = 0
    while page is not None and (max_pages is None or fetched < max_pages):
        chunk, page = await catalog_page(client, page)
        items.extend(chunk)
        fetched += 1
    return items


async def my_list(client: JutsuClient, *, max_pages: int = 3) -> list[Anime]:
    """The user's "Мои аниме" entries found on the first ``max_pages`` catalogue pages (logged-in session).

    jut.su has no page that lists the personal list on its own: the catalogue marks the items in it
    (``site.CATALOG_VIEWED_CLASS``), so this walks the catalogue — one request per page, rate-limited by the
    client — and keeps the marked ones. Anonymous sessions find nothing.
    """
    found: list[Anime] = []
    page: int | None = 1
    for _ in range(max(0, max_pages)):
        if page is None:
            break
        chunk, page = await catalog_page(client, page)
        found.extend(a for a in chunk if a.in_my_list)
    return found


# --- parsers (pure) ----------------------------------------------------------------------------------------------------
def parse_catalog_items(body: str) -> list[Anime]:
    """Catalogue / search result blocks → Anime (without episodes)."""
    items: list[Anime] = []
    for item_class, category_id, slug, block in site.RE_CATALOG_ITEM.findall(body):
        name_m = site.RE_ITEM_NAME.search(block)
        if not name_m:
            continue
        title_ru = _clean(name_m.group(1))
        title_en: str | None = None
        titles = site.RE_ITEM_TOOLTIP_TITLES.search(block)
        if titles:
            title_en = _clean(titles.group(2)) or None
        image = site.RE_ITEM_IMAGE.search(block)
        lines = site.RE_ITEM_LINES.search(block)
        lines_text = _clean(lines.group(1)) if lines else ""
        items.append(
            Anime(
                slug=slug,
                title_ru=title_ru,
                title_en=title_en,
                poster_url=image.group(1) if image else site.poster_url(slug),
                category_id=int(category_id),
                ongoing=bool(site.RE_ITEM_ONGOING.search(block)),
                seasons_count=_count(site.RE_COUNT_SEASONS, lines_text),
                episode_count=_count(site.RE_COUNT_EPISODES, lines_text),
                films_count=_count(site.RE_COUNT_FILMS, lines_text),
                in_my_list=True if site.CATALOG_VIEWED_CLASS in item_class.split() else None,
            )
        )
    return items


def parse_filters(body: str) -> CatalogFilters:
    """The filter panel of ``/anime/`` → :class:`CatalogFilters` (raises ``ParseError`` when it is gone)."""
    result = CatalogFilters()
    for classes, key, label in site.RE_FILTER_OPTION.findall(body):
        option = FilterOption(key, _clean(label))
        flags = classes.split()
        if site.FILTER_CLASS_ORDER in flags:
            option = FilterOption(site.SORT_RATING if key == site.ORDER_DEFAULT else key, option.label)
            result.sorts.append(option)
        elif site.FILTER_CLASS_YEAR in flags:
            result.years.append(option)
        elif site.FILTER_CLASS_TYPE in flags:
            result.types.append(option)
        else:
            result.genres.append(option)
    if not (result.genres and result.years and result.sorts):
        raise ParseError("catalogue filters not found on /anime/")
    return result


def parse_catalog_cards(body: str) -> list[CatalogCard]:
    """Catalogue / ajax-browse blocks → :class:`CatalogCard` (slug, titles, poster, first release year, counts)."""
    cards: list[CatalogCard] = []
    by_slug = {a.slug: a for a in parse_catalog_items(body)}
    for _cls, _category, slug, block in site.RE_CATALOG_ITEM.findall(body):
        a = by_slug.get(slug)
        if a is None:
            continue
        year = site.RE_ITEM_YEAR.search(block)
        cards.append(
            CatalogCard(
                slug=slug,
                title=a.title_ru,
                title_en=a.title_en,
                poster_url=a.poster_url,
                year=int(year.group(1)) if year else None,
                episodes_count=a.episode_count,
                films_count=a.films_count,
                seasons_count=a.seasons_count,
                kind="film" if not a.episode_count and a.films_count else "tv",
                ongoing=a.ongoing,
                in_my_list=a.in_my_list,
            )
        )
    return cards


def parse_next_page(body: str) -> int | None:
    m = site.RE_CATALOG_NEXT_PAGE.search(body)
    return int(m.group(1)) if m else None


def parse_anime_page(body: str, slug: str) -> Anime:
    if site.RE_ANIME_NOT_FOUND.search(body):
        raise ParseError(f"anime {slug!r}: not found page")
    name = site.RE_ANIME_NAME.search(body)
    h1 = site.RE_ANIME_H1.search(body)
    if not name and not h1:
        raise ParseError(f"anime {slug!r}: no title found")
    title_ru = _clean(name.group(1) if name else h1.group(1))  # type: ignore[union-attr]
    alt = site.RE_ANIME_ALT_NAME.search(body) or site.RE_ANIME_ORIGINAL.search(body)
    poster = site.RE_ANIME_POSTER.search(body)
    result = Anime(
        slug=slug,
        title_ru=title_ru,
        title_en=_clean(alt.group(1)) or None if alt else None,
        poster_url=poster.group(1) if poster else site.poster_url(slug),
        ongoing=bool(site.RE_ANIME_ONGOING.search(body)),
        seasons=parse_episode_list(body, slug),
        details=parse_anime_details(body),
    )
    result.seasons_count = sum(1 for s in result.seasons if s.kind == "season") or None
    result.episode_count = len(result.episodes())
    result.films_count = len(result.films()) or None
    return result


def parse_hub_page(body: str, slug: str, pages: dict[str, str]) -> Anime:
    """A franchise hub (``site.RE_HUB_H1``) and its section pages (``{"naruuto/season-1": body, ...}``) → one anime:
    the hub's title and first tile, one numbered season per season page (its arcs kept as the episodes' ``group``),
    the films, and the facts of the first season page (its original title is what AniList knows the franchise by)."""
    h1 = site.RE_HUB_H1.search(body)
    tiles = site.RE_HUB_SECTION.findall(body)
    if not h1 or not tiles:
        raise ParseError(f"anime {slug!r}: not a hub page")
    seasons: list[Season] = []
    first: str | None = None
    for path, _image in tiles:
        page = pages.get(path)
        if page is None:
            raise ParseError(f"anime {slug!r}: hub section {path!r} not read")
        name = site.RE_SECTION_H1.search(page)
        title = _clean(name.group(1)) if name else None
        section = site.RE_SEASON_PATH.match(path + "/")
        if section is not None:
            first = first or page
            episodes = [ep for arc in parse_episode_list(page, slug) for ep in arc.episodes]
            number = int(section.group("season"))
            seasons.append(
                Season(number=number, title=title, path=path + "/", kind="season", episodes=episodes)
            )
            continue
        films = [
            Episode(
                anime_slug=slug,
                number=int(site.RE_EPISODE_PATH.match(film).group("number")),  # type: ignore[union-attr]
                path=film,
                kind="film",
                label=_clean(label),
                group=title,
            )
            for film, label in site.RE_SECTION_FILM.findall(page)
            if site.RE_EPISODE_PATH.match(film)
        ]
        if films:
            seasons.append(Season(number=None, title=title, path=None, kind="films", episodes=films))
    if first is None:
        raise ParseError(f"anime {slug!r}: hub without a season page")
    details = parse_anime_details(first)
    details.ongoing = any(site.RE_ANIME_ONGOING.search(p) for p in (body, *pages.values()))
    result = Anime(
        slug=slug,
        title_ru=_clean(h1.group(1)),
        title_en=details.original_title,
        poster_url=tiles[0][1],
        ongoing=details.ongoing,
        seasons=seasons,
        details=details,
    )
    result.seasons_count = sum(1 for s in seasons if s.kind == "season") or None
    result.episode_count = len(result.episodes())
    result.films_count = len(result.films()) or None
    return result


def parse_anime_details(body: str) -> AnimeDetails:
    """The facts block under the episode list: genres, themes, years, original title, age rating, the Russian
    description (hidden SEO words removed) and the site's own rating. Missing parts stay empty — never raises."""
    facts_m = site.RE_ANIME_FACTS.search(body)
    facts = facts_m.group(1) if facts_m else ""

    def tags(line_re: re.Pattern[str]) -> list[Tag]:
        line = line_re.search(facts)
        if not line:
            return []
        return [Tag(key, _clean(label)) for key, label in site.RE_ANIME_FACT_LINK.findall(line.group(1))]

    years = sorted({int(t.label) for t in tags(site.RE_ANIME_YEARS_LINE) if t.label.isdigit()})
    original = site.RE_ANIME_ORIGINAL.search(facts)
    age = site.RE_ANIME_AGE.search(facts)
    rating = site.RE_ANIME_SITE_RATING.search(body)
    votes = site.RE_ANIME_SITE_VOTES.search(body)
    return AnimeDetails(
        description=parse_description(body),
        genres=tags(site.RE_ANIME_GENRES_LINE),
        themes=tags(site.RE_ANIME_THEMES_LINE),
        years=years,
        original_title=_clean(original.group(1)) or None if original else None,
        age_rating=int(age.group(1)) if age else None,
        site_rating=float(rating.group(1)) if rating else None,
        site_votes=int(votes.group(1)) if votes else None,
        ongoing=bool(site.RE_ANIME_ONGOING.search(body)),
    )


_TAG = re.compile(r"<[^>]+>")
_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)


def parse_description(body: str) -> str:
    """The synopsis paragraph as plain text: ``<i>`` noise and the «обзор» link dropped, ``<br>`` → line breaks."""
    m = site.RE_ANIME_DESCRIPTION.search(body)
    if not m:
        return ""
    text = site.RE_DESCRIPTION_NOISE.sub("", m.group(1))
    text = _TAG.sub("", _BR.sub("\n", text))
    lines = [_clean(line) for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def parse_episode_list(body: str, slug: str) -> list[Season]:
    """Walk the episode block in document order: season links, headings and episode buttons."""
    start = body.find(site.EPISODE_LIST_START)
    end = body.find(site.EPISODE_LIST_END, max(start, 0))
    if start < 0:
        raise ParseError(f"anime {slug!r}: episode list not found")
    section = body[start : end if end > start else len(body)]
    seasons: list[Season] = []
    current: Season | None = None
    pending_path: str | None = None
    for m in site.RE_LIST_TOKEN.finditer(section):
        if m.group(1) is not None:  # season link (precedes the heading of a numbered season)
            pending_path = m.group(1).rstrip("/") + "/"  # group 2 = link text, unused
            continue
        if m.group(3) is not None:  # heading
            classes, text = m.group(3), _clean(m.group(5))  # group 4 = original (English) arc name, unused
            if site.FILMS_HEADING_CLASS in classes.split():
                current = Season(number=None, title=text, path=None, kind="films")
            else:
                number = _season_number(pending_path, text)
                current = Season(
                    number=number,
                    title=text,
                    path=pending_path if number is not None else None,
                    kind="season" if number is not None else "arc",
                )
            pending_path = None
            seasons.append(current)
            continue
        path, prefix, text = m.group(6), m.group(7), m.group(8)
        progress = _progress_mark(m.group(9))
        parsed = site.RE_EPISODE_PATH.match(path)
        if not parsed or parsed.group("slug") != slug:
            continue
        if current is None:  # episodes without any heading (single-season anime without arcs)
            current = Season(number=None, title=None, path=None, kind="arc")
            seasons.append(current)
        season_no = int(parsed.group("season")) if parsed.group("season") else None
        current.episodes.append(
            Episode(
                anime_slug=slug,
                number=int(parsed.group("number")),
                path=path,
                season=season_no if parsed.group("kind") == "episode" else None,
                kind="film" if parsed.group("kind") == "film" else "episode",
                label=_clean(prefix + text),
                group=current.title,
                watched=None if progress is not None else _watched_mark(m.group(0)),
                progress_pct=progress,
            )
        )
    return [s for s in seasons if s.episodes]


def _season_number(path: str | None, heading: str) -> int | None:
    if path:
        m = site.RE_SEASON_PATH.match(path)
        if m:
            return int(m.group("season"))
    m = site.RE_SEASON_HEADING_NUMBER.search(heading)
    return int(m.group(1)) if m else None


def _watched_mark(button_html: str) -> bool | None:
    """True when the logged-in anime page flags the episode button as watched; None = no mark (or anonymous)."""
    classes = re.search(r'class="([^"]*)"', button_html)
    if not classes:
        return None
    return True if site.WATCHED_BUTTON_MARK in classes.group(1).split() else None


def _progress_mark(width: str | None) -> int | None:
    """The progress line of a started episode as 0..100; None when the button has no line."""
    if width is None:
        return None
    return max(0, min(100, round(float(width))))


def _count(pattern: re.Pattern[str], text: str) -> int | None:
    m = pattern.search(text)
    return int(m.group(1)) if m else None
