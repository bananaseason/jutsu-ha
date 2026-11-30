"""``fetch_home()``: the user's jut.su front page — «На очереди» (queue), «Рекомендации», «Новые серии».

The logged-in ``https://jut.su/`` *is* the user's "continue watching" page: its first block lists the exact next
episode of every anime in progress, in the site's own order, with the share already watched. Everything is read
from that one page (``site.RE_HOME_*``); an anonymous session gets an empty :class:`Home` and a log line, never an
error (the integration renews the login on its own).
"""

from __future__ import annotations

import html as html_lib
import logging
import re

from ..core.models import AnimeCard, Home, NewEpisodeItem, QueueItem
from ..jutsu import site
from ..jutsu.client import JutsuClient

log = logging.getLogger(__name__)

__all__ = ["AnimeCard", "Home", "NewEpisodeItem", "QueueItem", "fetch_home", "parse_home"]

_WS = re.compile(r"\s+")
_SEASON_IN_LABEL = re.compile(r"\((\d+)\s*сезон")


def _clean(text: str) -> str:
    return _WS.sub(" ", html_lib.unescape(text)).strip()


async def fetch_home(client: JutsuClient) -> Home:
    """GET the front page with the user's session. Anonymous (empty ``dle_login_hash``) → empty Home + a warning."""
    body = await client.get(site.FRONT_PAGE)
    if client.login_hash == "":
        log.warning("event=home_anonymous reason=empty_login_hash")
        return Home()
    home = parse_home(body)
    if not home.queue:
        log.info(
            "event=home_queue_empty recommendations=%d new=%d",
            len(home.recommendations),
            len(home.new_episodes),
        )
    return home


def parse_home(body: str) -> Home:
    """Pure part of :func:`fetch_home`: the three blocks of the page, each in document order, duplicates dropped."""
    return Home(
        queue=parse_queue(body),
        recommendations=parse_recommendations(body),
        new_episodes=parse_new_episodes(body),
    )


def parse_queue(body: str) -> list[QueueItem]:
    items: list[QueueItem] = []
    seen: set[str] = set()
    for block in site.RE_HOME_QUEUE_BLOCK.findall(body):
        href = site.RE_HOME_QUEUE_HREF.search(block)
        parsed = site.RE_EPISODE_PATH.match(href.group(1)) if href else None
        if parsed is None:
            continue
        path = href.group(1)  # type: ignore[union-attr]
        if path in seen:
            continue
        seen.add(path)
        slug = parsed.group("slug")
        title = site.RE_HOME_QUEUE_TITLE.search(block)
        label = site.RE_HOME_QUEUE_EPISODE.search(block)
        image = site.RE_HOME_QUEUE_IMAGE.search(block)
        progress = site.RE_HOME_QUEUE_PROGRESS.search(block)
        ids = site.RE_HOME_QUEUE_IDS.search(block)
        mark = site.RE_HOME_QUEUE_WATCHED.search(block)
        label_text = _clean(label.group(1)) if label else ""
        season = int(parsed.group("season")) if parsed.group("season") else _season_from_label(label_text)
        items.append(
            QueueItem(
                slug=slug,
                episode_path=path,
                title=_clean(title.group(1)) if title else slug,
                episode_label=label_text,
                season=season if parsed.group("kind") == "episode" else None,
                number=int(parsed.group("number")),
                poster_url=image.group(1) if image else site.poster_url(slug),
                progress_pct=max(0, min(100, int(progress.group(1)))) if progress else 0,
                watched=bool(mark and (mark.group(1).strip() or mark.group(2).strip())),
                pview_id=ids.group(1) if ids else None,
                category=ids.group(2) if ids else None,
            )
        )
    return items


def _season_from_label(label: str) -> int | None:
    """ "4 серия (3 сезон)" → 3, for the (unseen) case of a season label without ``season-K`` in the path."""
    m = _SEASON_IN_LABEL.search(label)
    return int(m.group(1)) if m else None


def parse_recommendations(body: str) -> list[AnimeCard]:
    cards: list[AnimeCard] = []
    seen: set[str] = set()
    for slug, poster, title, blurb in site.RE_HOME_REC_ITEM.findall(body):
        if slug in seen:
            continue
        seen.add(slug)
        cards.append(AnimeCard(slug, _clean(title), poster or site.poster_url(slug), _clean(blurb or "")))
    return cards


def parse_new_episodes(body: str) -> list[NewEpisodeItem]:
    items: list[NewEpisodeItem] = []
    seen: set[str] = set()
    for title, path, preview, label in site.RE_HOME_NEW_ITEM.findall(body):
        parsed = site.RE_EPISODE_PATH.match(path)
        if parsed is None or path in seen:
            continue
        seen.add(path)
        items.append(
            NewEpisodeItem(parsed.group("slug"), _clean(title), _clean(label), path, preview or None)
        )
    return items
