"""The details card of an anime (Telegram «ℹ подробнее», the panel's details sheet): what one tap on a tile shows
before anything plays — full titles, «★ 8.7 · 2024 · 24 серии · Онгоинг», genres, the description.

Pure functions over what is already stored: the catalogue row (:class:`Anime`), the facts block of the jut.su anime
page (:class:`AnimeDetails`, migration 5, Russian) and AniList's metadata (:class:`AnimeMeta`, migration 4, English).
The site's own Russian text wins; AniList fills what the page did not give (rating, year, status, synopsis).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..artwork.models import AnimeMeta
from ..core.models import Anime, AnimeDetails
from ..i18n import get_locale, plural_form, t

DETAILS_TTL_S = (
    7 * 86400
)  # the anime page's facts are re-read weekly when the card is opened (ongoing → finished)
DESCRIPTION_MAX = 1500  # characters pushed to HA / sent to Telegram (the site's texts are 300-900)
TELEGRAM_DESCRIPTION_MAX = 700
GENRES_MAX = 8  # genre + theme chips on the card
STATUS_ONGOING = "ongoing"
STATUS_FINISHED = "finished"
_ANILIST_STATUS = {"RELEASING": STATUS_ONGOING, "FINISHED": STATUS_FINISHED, "CANCELLED": STATUS_FINISHED}


def details_stale(details: AnimeDetails | None, now: datetime, ttl_s: int = DETAILS_TTL_S) -> bool:
    """True when the anime page should be read (again) for the card: never read, or older than ``ttl_s``."""
    if details is None or not details.fetched_at:
        return True
    try:
        return (now - datetime.fromisoformat(details.fetched_at)).total_seconds() > ttl_s
    except ValueError:
        return True


def _cut(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > limit // 2 else cut).rstrip(" ,.;:—-") + "…"


def details_fields(
    anime: Anime | None,
    details: AnimeDetails | None,
    meta: AnimeMeta | None,
    *,
    episodes: int | None = None,
) -> dict[str, Any]:
    """The card's facts: ``title_orig`` (the page's «Оригинальное название»), ``rating`` (AniList, else jut.su's
    own), ``year``, ``episodes_count`` (the site's episode list — ``episodes`` when the caller counted it — else
    AniList's), ``status`` (``ongoing`` / ``finished`` / ``None``), ``genres`` (the page's genres then themes, in
    Russian, capitalised; AniList's English ones when the page was never read), ``description`` (jut.su's Russian
    text, AniList's English synopsis as the fallback, ``description_lang``), ``age_rating`` («16+») and ``facts``
    (the one line «★ 8.7 · 2024 · 24 серии · Онгоинг»)."""
    rating = meta.rating if meta is not None and meta.rating else None
    rating_source = meta.source if rating is not None and meta is not None else None
    if rating is None and details is not None and details.site_rating:
        rating, rating_source = round(details.site_rating, 1), "jutsu"
    year = details.year if details is not None and details.year else None
    if year is None and meta is not None:
        year = meta.season_year
    count = episodes or (anime.episode_count if anime is not None else None) or None
    if not count and meta is not None:
        count = meta.episodes
    status: str | None = None
    if details is not None:
        status = STATUS_ONGOING if details.ongoing else STATUS_FINISHED
    elif anime is not None and anime.ongoing:
        status = STATUS_ONGOING
    elif meta is not None and meta.status:
        status = _ANILIST_STATUS.get(meta.status)
    genres: list[str] = []
    if details is not None and (details.genres or details.themes):
        genres = [tag.label[:1].upper() + tag.label[1:] for tag in (*details.genres, *details.themes)]
    elif meta is not None:
        genres = list(meta.genres)
    description, lang = "", None
    if details is not None and details.description:
        description, lang = _cut(details.description, DESCRIPTION_MAX), "ru"
    elif meta is not None and meta.description:
        description, lang = _cut(meta.description, DESCRIPTION_MAX), "en"
    fields: dict[str, Any] = {
        "title_orig": (details.original_title if details is not None else None) or None,
        "rating": rating,
        "rating_source": rating_source,  # anilist | kitsu | jutsu (the site's own vote average) | None
        "year": year,
        "episodes_count": count,
        "status": status,
        "genres": genres[:GENRES_MAX],
        "description": description,
        "description_lang": lang,
        "age_rating": f"{details.age_rating}+" if details is not None and details.age_rating else None,
    }
    fields["facts"] = facts_line(fields)
    return fields


def episodes_text(count: int | None) -> str:
    """«24 серии» / «1 серия» / «1180 серий» (the locale decides the forms)."""
    if not count:
        return ""
    return t(f"details.episodes_{plural_form(count, get_locale())}", count=count)


def facts_line(fields: dict[str, Any]) -> str:
    """«★ 8.7 · 2024 · 24 серии · Онгоинг» — the parts that are known, in this order."""
    parts: list[str] = []
    if fields.get("rating"):
        parts.append(t("rating.badge", rating=f"{float(fields['rating']):.1f}"))
    if fields.get("year"):
        parts.append(str(fields["year"]))
    if eps := episodes_text(fields.get("episodes_count")):
        parts.append(eps)
    if fields.get("status") in (STATUS_ONGOING, STATUS_FINISHED):
        parts.append(t(f"details.status_{fields['status']}"))
    return " · ".join(parts)


def details_text(view: dict[str, Any]) -> str:
    """The Telegram «ℹ подробнее» message: titles, the facts line (+ age rating), genres, the description and where
    the user is in it. ``view`` = ``Library.anime_view`` (which carries :func:`details_fields`)."""
    title = view.get("title") or view.get("slug") or ""
    other = view.get("title_orig") or view.get("title_en")
    lines = [t("details.title", title=title) + (t("details.title_other", other=other) if other else "")]
    facts = view.get("facts") or ""
    if view.get("age_rating"):
        facts = f"{facts} · {view['age_rating']}" if facts else view["age_rating"]
    if facts:
        lines.append(facts)
    if view.get("genres"):
        lines.append(t("details.genres", genres=", ".join(g.lower() for g in view["genres"])))
    if view.get("description"):
        lines.append("")
        lines.append(_cut(view["description"], TELEGRAM_DESCRIPTION_MAX))
    progress = []
    if view.get("count"):
        progress.append(t("details.watched", watched=view.get("watched") or 0, count=view["count"]))
    current = view.get("current") or {}
    if current.get("episode_label"):
        progress.append(t("details.current", episode=current["episode_label"]))
    if progress:
        lines.append("")
        lines.append(" · ".join(progress))
    return "\n".join(lines)


__all__ = [
    "DETAILS_TTL_S",
    "STATUS_FINISHED",
    "STATUS_ONGOING",
    "details_fields",
    "details_stale",
    "details_text",
    "episodes_text",
    "facts_line",
]
