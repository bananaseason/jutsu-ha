"""newest_episode() for new-episode detection of followed anime."""

from __future__ import annotations

from ..core.models import Anime, Episode
from ..jutsu import catalog
from ..jutsu.client import JutsuClient, ParseError
from ..jutsu.episode import _merge, episode


async def newest_episode(client: JutsuClient, slug: str, *, with_id: bool = True) -> Episode:
    """The last listed (non-film) episode of ``slug``; with ``with_id`` its page is fetched too for ``pview_id``.

    Two anonymous requests at most (anime page + episode page); no account needed.
    """
    info = await catalog.anime(client, slug)
    newest = newest_in(info)
    if newest is None:
        raise ParseError(f"anime {slug!r}: no episodes listed")
    if with_id:
        _merge(newest, await episode(client, newest.path))
    return newest


def newest_in(anime: Anime) -> Episode | None:
    """Pure: the last episode in site order (highest season, highest number)."""
    episodes = anime.episodes()
    return episodes[-1] if episodes else None


def episodes_after(anime: Anime, last_seen_path: str | None) -> list[Episode]:
    """Pure: episodes listed after ``last_seen_path`` (all of them when the path is unknown / None)."""
    episodes = anime.episodes()
    if last_seen_path is None:
        return episodes
    for i, ep in enumerate(episodes):
        if ep.path == last_seen_path:
            return episodes[i + 1 :]
    return episodes
