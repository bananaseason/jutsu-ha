"""check_new_episodes(): per followed anime, newest episode vs last seen, dedup, quiet hours; the digest.

`check_new_episodes(client, repo, notifier, *, now) -> list[Episode]`. The repo side is the small `WatcherRepo`
protocol below (`db.repo` implements it over the `follow`, `notification`, `episode` and `anime` tables);
`newest_episode` is `jutsu.follow.newest_episode` and is injectable for tests. Episodes are duck-typed: `.id`,
`.number`, `.season` (optional). Messages are sent with the notification kinds ``new_episode`` and ``digest``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from ..i18n import t
from ..notify.quiet_hours import QuietHours

log = logging.getLogger(__name__)

KIND_INSTANT = "instant"
KIND_QUEUED = "queued"
KIND_DIGEST = "digest"
KIND_NEW_EPISODE = "new_episode"  # notification kinds of the messages (``const.KINDS``)
KIND_DIGEST_MESSAGE = "digest"


@dataclass
class FollowEntry:
    slug: str
    title: str
    last_seen_episode_id: int | None = None
    notify: bool = True


@dataclass
class QueuedNotification:
    episode_id: int
    slug: str
    title: str
    number: int
    season: int | None = None


class WatcherRepo(Protocol):
    async def follows(self) -> list[FollowEntry]: ...
    async def notification_exists(self, episode_id: int) -> bool: ...
    async def add_notification(self, episode_id: int, *, kind: str, sent_at: datetime | None) -> None: ...
    async def set_last_seen(self, slug: str, episode_id: int) -> None: ...
    async def queued_notifications(self) -> list[QueuedNotification]: ...
    async def mark_sent(self, episode_ids: list[int], *, sent_at: datetime, kind: str) -> None: ...


class Sender(Protocol):
    async def send(self, text: str, *, kind: str = "reply") -> Any:
        """Deliver ``text``. Raises when channels wanted it and every one failed; returning (even ``0``, no channel
        wants this kind) means the message is dealt with."""
        ...


NewestEpisodeFn = Callable[[Any, str], Awaitable[Any]]


def _default_newest_episode() -> NewestEpisodeFn:
    from ..jutsu.follow import newest_episode

    return newest_episode


def episode_message(title: str, slug: str, ep: Any, *, lang: str | None = None) -> str:
    season = getattr(ep, "season", None)
    number = int(ep.number)
    if season:
        return t("notify.new_episode_season", lang, title=title, slug=slug, season=season, episode=number)
    return t("notify.new_episode", lang, title=title, slug=slug, episode=number)


async def check_new_episodes(
    client: Any,
    repo: WatcherRepo,
    notifier: Sender,
    *,
    now: datetime,
    quiet_hours: QuietHours | None = None,
    newest_episode: NewestEpisodeFn | None = None,
    lang: str | None = None,
) -> list[Any]:
    """One pass over the follow list. Returns the episodes that are new since the last check.

    A follow without `last_seen_episode_id` only gets its baseline recorded (no message). Each episode is
    notified at most once (`notification` row, written after the message was delivered or when no channel wants it, so
    a failed pass is retried); inside quiet hours it is queued for `send_digest()`.
    """
    newest = newest_episode or _default_newest_episode()
    found: list[Any] = []
    for follow in await repo.follows():
        try:
            ep = await newest(client, follow.slug)
        except Exception as exc:  # noqa: BLE001 - one bad page must not stop the loop
            log.warning("event=watch_check_failed slug=%s err=%s", follow.slug, exc)
            continue
        ep_id = int(ep.id)
        if follow.last_seen_episode_id is None:
            await repo.set_last_seen(follow.slug, ep_id)
            continue
        if ep_id <= follow.last_seen_episode_id:
            continue
        found.append(ep)
        if not follow.notify or await repo.notification_exists(ep_id):
            await repo.set_last_seen(follow.slug, ep_id)
            continue
        if quiet_hours is not None and quiet_hours.contains(now):
            await repo.add_notification(ep_id, kind=KIND_QUEUED, sent_at=None)
            log.info("event=new_episode_queued slug=%s episode_id=%s", follow.slug, ep_id)
        else:
            try:
                await notifier.send(
                    episode_message(follow.title, follow.slug, ep, lang=lang), kind=KIND_NEW_EPISODE
                )
            except Exception as exc:  # noqa: BLE001 - recorded only after a delivery, so the next pass retries
                log.warning(
                    "event=new_episode_undelivered slug=%s episode_id=%s err=%s", follow.slug, ep_id, exc
                )
                found.pop()
                continue
            await repo.add_notification(ep_id, kind=KIND_INSTANT, sent_at=now)
            log.info("event=new_episode_sent slug=%s episode_id=%s", follow.slug, ep_id)
        await repo.set_last_seen(follow.slug, ep_id)
    return found


def digest_text(items: list[QueuedNotification], *, lang: str | None = None) -> str:
    lines = [t("notify.digest_header", lang)]
    for n, item in enumerate(items, start=1):
        lines.append(
            t("notify.digest_line", lang, n=n, title=item.title, slug=item.slug, episode=item.number)
        )
    return "\n".join(lines)


async def send_digest(repo: WatcherRepo, notifier: Sender, *, now: datetime, lang: str | None = None) -> int:
    """Send everything queued during quiet hours as one message; returns the number of items."""
    queued = await repo.queued_notifications()
    if not queued:
        return 0
    try:
        await notifier.send(digest_text(queued, lang=lang), kind=KIND_DIGEST_MESSAGE)
    except Exception as exc:  # noqa: BLE001 - stays queued; the next pass sends it again
        log.warning("event=digest_undelivered count=%s err=%s", len(queued), exc)
        return 0
    await repo.mark_sent([q.episode_id for q in queued], sent_at=now, kind=KIND_DIGEST)
    log.info("event=digest_sent count=%s", len(queued))
    return len(queued)


async def run_watcher(
    client: Any,
    repo: WatcherRepo,
    notifier: Sender,
    *,
    interval_s: float,
    quiet_hours: QuietHours | None,
    now: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    newest_episode: NewestEpisodeFn | None = None,
    lang: str | None = None,
    max_iterations: int | None = None,
) -> None:
    """Scheduler loop injected into the service: check every `interval_s`, flush the digest once quiet hours end."""
    iterations = 0
    while max_iterations is None or iterations < max_iterations:
        iterations += 1
        current = now()
        try:
            await check_new_episodes(
                client,
                repo,
                notifier,
                now=current,
                quiet_hours=quiet_hours,
                newest_episode=newest_episode,
                lang=lang,
            )
            if quiet_hours is None or not quiet_hours.contains(current):
                await send_digest(repo, notifier, now=current, lang=lang)
        except Exception:
            log.exception("event=watcher_iteration_failed")
        await sleep(interval_s)
