"""resume_point(), save_position(), mark_watched() via the site ajax endpoints; exact parameters of the site's own player.

What the site's own player does (read from ``custom_player.js``):

* every 37 s: ``GET previously_viewed_time.php?the_login_hash&pview_id&pview_category&pview_id_seconds=N
  &mark_as_viewed=no&mark_as_restart=no`` — position only; once two intervals passed it sends the same query to
  ``previously_viewed.php`` with ``mark_as_viewed=yes`` (the episode enters the account's "continue watching");
* at the end: ``GET previously_viewed.php?the_login_hash&pview_id&pview_category&mark_as_restart=yes
  &is_shareplay=no[&vid_dur_mark=N]`` — the "watched / restart from 0 next time" mark;
* the saved position comes back on the episode page as ``episode_logged_start`` (logged-in sessions);
* ``POST anime_next_action.php {the_login_hash, pview_id, pview_category, an_action: watched|dontshow}`` is the
  "continue watching" widget's manual action; exposed here as ``next_action``;
* on an anime's main page the account has no record of, the button «Добавить в раздел «На очереди»» (custom.js,
  ``add_to_the_next_anime``): ``POST anime_next_action.php {the_login_hash, pview_id: 1 (n1 on the
  /naruuto/ hub), pview_category: pall_category, pview_season: 0, an_action: add_to}``, success iff the reply is
  exactly ``ok``; exposed here as ``add_to_queue``.

The server replies ``ok``.
"""

from __future__ import annotations

import logging
from typing import Literal
from urllib.parse import unquote

from ..core.models import Anime, Episode, QueueAdd
from ..jutsu import site
from ..jutsu.client import JutsuClient, ParseError, SiteError
from ..jutsu.episode import _merge, episode

log = logging.getLogger(__name__)

MIN_SAVE_POSITION_S = 10  # the site player never reports positions ≤ 10 s


async def resume_point(client: JutsuClient, anime: Anime) -> tuple[Episode, int]:
    """Next unwatched or in-progress episode of ``anime`` and the position (seconds) to start from.

    Needs ``anime`` from ``catalog.anime()`` (with its episode list). Watched marks on the anime page come from
    ``site.WATCHED_BUTTON_MARK``; the browser's ``player[currenttime]`` cookie
    and the episode page's ``episode_logged_start`` give the position. Raises LoginExpired when anonymous.
    """
    episodes = anime.episodes()
    if not episodes:
        raise ParseError(f"anime {anime.slug!r}: no episodes")
    hints = position_hints(client.cookies())
    candidate = choose_candidate(episodes, hints)
    fresh = await episode(client, candidate.path)
    _merge(candidate, fresh)
    await client.ensure_login_hash()
    position = candidate.resume_s
    if position is None and candidate.pview_id is not None:
        position = hints.get(candidate.pview_id)
    candidate.resume_s = position or 0
    return candidate, candidate.resume_s


def choose_candidate(episodes: list[Episode], hints: dict[str, int]) -> Episode:
    """Pure part of ``resume_point``.

    A saved position wins (the player's cookie names the episode); then the furthest episode the anime page shows
    with a progress line after the last finished one; then the first unwatched after the last finished one; an
    anime without any mark starts at its first episode, a finished one at its last.
    """
    in_progress = [
        ep for ep in episodes if ep.pview_id is not None and ep.pview_id in hints and ep.watched is not True
    ]
    if in_progress:
        return in_progress[-1]
    last_finished = max((i for i, ep in enumerate(episodes) if ep.watched), default=-1)
    started = [i for i, ep in enumerate(episodes) if ep.progress_pct and i > last_finished]
    if started:
        return episodes[started[-1]]
    if last_finished >= 0:
        for ep in episodes[last_finished + 1 :]:
            if not ep.watched:
                return ep
        return episodes[-1]
    return episodes[0]


async def save_position(client: JutsuClient, ep: Episode, position_s: int, duration_s: int) -> None:
    """Save the playback position on jut.su exactly like the site player's periodic call."""
    if position_s <= MIN_SAVE_POSITION_S:
        log.debug("event=progress_skip episode=%s position_s=%d", ep.path, position_s)
        return
    pview_id, category = await _ids(client, ep)  # may fetch the episode page, which also yields the hash
    login_hash = await client.ensure_login_hash()
    # After the end mark the site player keeps saving with mark_as_restart=yes (its ``the_ending_mark``) and
    # the plain time file. A save with "no" there re-opens the episode: it stayed in «На очереди» at 100 %
    # (two calls like the player's removed it at once).
    viewed = position_s >= site.VIEWED_AFTER_S and not ep.end_marked
    params = site.previously_viewed_time_params(
        login_hash, pview_id, category, position_s, mark_as_viewed=viewed, ending=ep.end_marked
    )
    path = site.AJAX_PREVIOUSLY_VIEWED if viewed else site.AJAX_PREVIOUSLY_VIEWED_TIME
    body = await client.get(path, params=params)
    _check_ok(body, "save_position", ep)
    ep.resume_s = position_s
    if duration_s:
        ep.duration_s = duration_s


async def mark_watched(client: JutsuClient, ep: Episode) -> None:
    """The site player's end-of-episode mark (next start from 0; episode counted as watched)."""
    pview_id, category = await _ids(client, ep)  # may fetch the episode page, which also yields the hash
    login_hash = await client.ensure_login_hash()
    params = site.previously_viewed_end_params(login_hash, pview_id, category, duration_s=ep.duration_s)
    body = await client.get(site.AJAX_PREVIOUSLY_VIEWED, params=params)
    _check_ok(body, "mark_watched", ep)
    # Like the site player: the end mark, then saves with mark_as_restart=yes (see save_position) — that is
    # what takes the episode out of «На очереди». The queue's «Просмотрено» (next_action) is not part of it:
    # on the last released episode it answers "okend" and leaves the tile at 100 %.
    ep.end_marked = True
    ep.watched = True


async def next_action(client: JutsuClient, ep: Episode, action: Literal["watched", "dontshow"]) -> None:
    """Manual "continue watching" widget action (``anime_next_action.php``)."""
    pview_id, category = await _ids(client, ep)  # may fetch the episode page, which also yields the hash
    login_hash = await client.ensure_login_hash()
    body = await client.post(
        site.AJAX_NEXT_ACTION, site.next_action_form(login_hash, pview_id, category, action)
    )
    # The site's own widget takes any "ok…" for «Просмотрено»: "okend" = no next episode yet (the tile stays
    # at 100 % in «На очереди»), "oknext|…" = the queue moved to the next episode (``custom.js``).
    if not (action == "watched" and body.strip().startswith(site.AJAX_OK)):
        _check_ok(body, f"next_action:{action}", ep)
    if action == "watched":
        ep.watched = True


async def add_to_queue(client: JutsuClient, slug: str) -> QueueAdd:
    """The anime page's «Добавить в раздел «На очереди»» button (``anime_next_action.php``, ``an_action=add_to``).

    One logged-in GET of the anime's main page; the button is rendered only while the account has no record of the
    anime (not in the queue, never watched), so no button → ``"unavailable"`` and nothing is changed. With the button
    the site's own request is sent, with the ``the_login_hash`` of that very page; ``"added"`` only when the site
    answers exactly ``ok`` (anything else raises ``SiteError``). Raises LoginExpired when anonymous, ParseError when
    the page shows the button but not the ids its script needs.
    """
    page = await client.get(site.anime_path(slug), require_login=True)
    if not site.RE_QUEUE_ADD_BUTTON.search(page):
        log.info("event=queue_add_unavailable slug=%s", slug)
        return "unavailable"
    category = site.RE_PALL_CATEGORY.search(page)
    login_hash = site.RE_PLAYER_HASH.search(page)
    if category is None or login_hash is None:
        raise ParseError(
            f"anime {slug!r}: the «На очереди» button is there, but pall_category / the_login_hash is not"
        )
    season = site.RE_PALL_SEASON.search(page)
    form = site.queue_add_form(login_hash.group(1), category.group(1), season.group(1) if season else 0)
    body = await client.post(site.AJAX_NEXT_ACTION, form)
    if body.strip() != site.AJAX_OK:
        log.warning(
            "event=queue_add_refused slug=%s category=%s season=%s reply=%r",
            slug,
            form["pview_category"],
            form["pview_season"],
            body[:80],
        )
        raise SiteError(
            f"anime {slug!r}: «На очереди» was answered {body.strip()[:80]!r}, not {site.AJAX_OK!r}"
        )
    log.info("event=queue_add slug=%s category=%s", slug, form["pview_category"])
    return "added"


def position_hints(cookies: dict[str, str]) -> dict[str, int]:
    """Positions the site player keeps in the browser cookies: {pview_id: seconds}."""
    hints: dict[str, int] = {}
    for name, value in cookies.items():
        name, value = unquote(name), unquote(value)
        if name == site.COOKIE_ANIME_NEXT:
            hints.update(site.parse_anime_next_cookie(value))
    for name, value in cookies.items():
        name, value = unquote(name), unquote(value)
        if name == site.COOKIE_CURRENT_TIME:  # the live position wins over the "next" list
            hints.update(site.parse_current_time_cookie(value))
    return hints


async def _ids(client: JutsuClient, ep: Episode) -> tuple[str, str]:
    if ep.pview_id is None or ep.category is None:
        _merge(ep, await episode(client, ep.path))
    if ep.pview_id is None or ep.category is None:
        raise ParseError(f"episode {ep.path!r}: pview_id / pview_category not found")
    return ep.pview_id, ep.category


def _check_ok(body: str, what: str, ep: Episode) -> None:
    if body.strip() != site.AJAX_OK:
        log.warning("event=progress_unexpected_reply call=%s episode=%s reply=%r", what, ep.path, body[:80])
