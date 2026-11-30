"""The recommendation flows of the service: chat cards with buttons, the recommendations row, the panel request.

:class:`RecommendFlow` sits between :class:`Service` and :class:`Recommender`:

* **Chat** «порекомендуй …» / «что посмотреть …» / ``/recommend``: up to ``recommend.limit`` picks as one message
  (title ★ rating · year · N серий, the one-line reason) with a «▶ title» button per pick (callback ``rec:play:<slug>``
  starts episode 1, or resumes), «скрыть» (``rec:hide:<slug>``: never again, the message loses the card) and one «ещё»
  (``rec:more``: the next picks, a new message). What a chat was shown (request, parsed filter, slugs) is kept in the
  setting ``recommend.chat:<chat_id>`` for a day.
* **Row**: the ``recommendations`` state (the «Для тебя» row) holds the last row recommendation, rebuilt daily with
  the default request, after a chat recommendation or hide (so hidden titles disappear), and for a request typed into
  the panel. It is stored in the setting ``recommend.ha`` and pushed again with the library states, so it survives a
  restart.
* ``build(text)`` computes and returns the picks for a typed request, and pushes them to the row.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..core import lists
from ..core.models import Reply
from ..core.recommend import (
    RecFilter,
    RecItem,
    Recommendation,
    Recommender,
    RecommendError,
    card_text,
    next_refresh_due,
)
from ..core.site import GatedError, LoginExpired, SiteError
from ..i18n import t
from ..log import event

if TYPE_CHECKING:
    from ..core.service import Service

SETTING_CHAT = "recommend.chat:"  # + chat id -> {request, filter, shown, page, at}
SETTING_HA = "recommend.ha"  # {query, items, at}: what the recommendations row shows
CHAT_TTL = timedelta(hours=24)
HA_ATTR_BUDGET = 15000  # bytes of JSON in the state attributes (Home Assistant stores at most 16 KiB of them)


class RecommendFlow:
    def __init__(self, service: Service, recommender: Recommender) -> None:
        self.service = service
        self.recommender = recommender
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()  # two recommendations at once would race on the lookups' rate limit

    @property
    def cfg(self) -> Any:
        return self.service.cfg.recommend

    @property
    def log(self) -> logging.Logger:
        return self.service.log

    # --- chat ----------------------------------------------------------------------------------------------------

    async def telegram(self, query: str, chat_id: str) -> Reply:
        """«порекомендуй …»: the first page of picks as one message with buttons."""
        request = " ".join((query or "").split())
        async with self._lock:
            try:
                rec = await self.recommender.recommend(request, limit=self.cfg.limit)
            except RecommendError as e:
                event(self.log, "recommend.unavailable", level=logging.WARNING, error=str(e)[:200])
                return Reply(True, t("recommend.unavailable"), ok=False)
        if not rec.items:
            return Reply(True, t("recommend.empty"), ok=False)
        await self._save_chat(chat_id, rec, shown=[i.slug for i in rec.items], page=rec.items)
        self.schedule_refresh()
        return self._page_reply(rec.request, rec.items, edit=False)

    async def more(self, chat_id: str) -> Reply:
        """«ещё»: the next picks for the same request (the shown ones and the hidden ones are skipped)."""
        state = await self._chat(chat_id)
        if state is None:
            return self._expired()
        async with self._lock:
            try:
                rec = await self.recommender.recommend(
                    state["request"],
                    limit=self.cfg.limit,
                    exclude=state.get("shown") or [],
                    flt=RecFilter.from_dict(state.get("filter") or {}),
                )
            except RecommendError:
                return Reply(True, t("recommend.unavailable"), ok=False, toast=t("recommend.unavailable"))
        if not rec.items:
            return Reply(True, t("recommend.more_empty"), ok=False, toast=t("recommend.more_empty"))
        shown = [*(state.get("shown") or []), *(i.slug for i in rec.items)]
        await self._save_chat(chat_id, rec, shown=shown, page=rec.items, flt=state.get("filter"))
        return self._page_reply(state["request"], rec.items, edit=False)

    async def hide(self, slug: str, chat_id: str) -> Reply:
        """«скрыть»: remember it, take the card off the message; the dashboard row loses it too."""
        state = await self._chat(chat_id)
        page = [RecItem.from_dict(d) for d in (state or {}).get("page") or []]
        title = next((i.title for i in page if i.slug == slug), None)
        if title is None:
            anime = await self.service.repo.get_anime(slug, with_episodes=False)
            title = anime.title if anime else slug
        await self.recommender.hide(slug)
        await self._drop_from_row(slug)
        toast = t("recommend.toast_hidden")
        rest = [i for i in page if i.slug != slug]
        if state is not None:
            state["page"] = [i.as_dict() for i in rest]
            await self.service.repo.set_setting(SETTING_CHAT + chat_id, state)
        event(self.log, "recommend.hide", slug=slug)
        if not rest:
            return Reply(True, t("recommend.hidden", title=title), edit=True, toast=toast)
        reply = self._page_reply((state or {}).get("request", ""), rest, edit=True)
        reply.toast = toast
        return reply

    async def play(self, slug: str, chat_id: str) -> Reply:
        """«▶»: episode 1 of the pick (an episode already started resumes where it stopped)."""
        svc = self.service
        try:
            anime = await svc._load_anime(slug)
            episodes = anime.episodes() or anime.films()
            if not episodes:
                return Reply(True, t("recommend.unknown", title=anime.title), ok=False)
            reply = await svc._play_known(episodes[0], target=None, quality=None)
        except (LoginExpired, SiteError, GatedError) as e:
            reply = await svc._site_error(e)
        reply.toast = reply.data.get("toast") or reply.text
        return reply

    def _page_reply(self, request: str, items: list[RecItem], *, edit: bool) -> Reply:
        default = " ".join(request.split()) in ("", self.cfg.default_query)
        header = t("recommend.header_default") if default else t("recommend.header", request=request)
        body = "\n\n".join(card_text(n, item) for n, item in enumerate(items, 1))
        text = f"{header}\n\n{body}\n\n{t('recommend.footer')}"
        return Reply(
            True,
            text,
            edit=edit,
            keyboard=lists.recommend_keyboard([i.as_dict() for i in items]),
            data={"list": True, "items": [i.as_dict() for i in items]},
        )

    @staticmethod
    def _expired() -> Reply:
        return Reply(True, t("library.expired"), ok=False, toast=t("library.expired"))

    async def _save_chat(
        self,
        chat_id: str,
        rec: Recommendation,
        *,
        shown: list[str],
        page: list[RecItem],
        flt: dict[str, Any] | None = None,
    ) -> None:
        state = {
            "request": rec.request,
            "filter": flt or rec.filter.as_dict(),
            "shown": shown,
            "page": [i.as_dict() for i in page],
            "at": self.service._wall().isoformat(timespec="seconds"),
        }
        await self.service.repo.set_setting(SETTING_CHAT + chat_id, state)

    async def _chat(self, chat_id: str) -> dict[str, Any] | None:
        state = await self.service.repo.get_setting(SETTING_CHAT + chat_id)
        if not isinstance(state, dict) or not state.get("request"):
            return None
        try:
            at = datetime.fromisoformat(state.get("at") or "")
        except ValueError:
            return None
        if at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        return state if self.service._wall() - at <= CHAT_TTL else None

    # --- the row -------------------------------------------------------------------------------------------

    async def build(self, request: str = "", *, limit: int | None = None) -> dict[str, Any]:
        """Recommend for ``request`` (empty = the default one), store and push the row."""
        request = " ".join((request or "").split()) or self.cfg.default_query
        async with self._lock:
            try:
                rec = await self.recommender.recommend(request, limit=limit or self.cfg.ha_limit)
            except RecommendError as e:
                event(self.log, "recommend.unavailable", level=logging.WARNING, error=str(e)[:200])
                return {"ok": False, "reply": t("recommend.unavailable"), "query": request, "items": []}
        items = await self._row_items(rec.items)
        await self._store_row(rec.request, items)
        reply = t(
            "recommend.header_default" if request == self.cfg.default_query else "recommend.header",
            request=request,
        )
        return {
            "ok": bool(items),
            "reply": reply if items else t("recommend.empty"),
            "query": rec.request,
            "filter": rec.filter.as_dict(),
            "items": items,
        }

    async def refresh(self) -> None:
        """The daily / after-a-chat-recommendation rebuild of the row with the default request."""
        result = await self.build(self.cfg.default_query)
        event(self.log, "recommend.row", ok=result["ok"], items=len(result["items"]))

    def schedule_refresh(self) -> None:
        """Rebuild the row in the background (a chat recommendation or hide changed what is unseen / hidden)."""
        if self._task is not None and not self._task.done():
            return

        async def run() -> None:
            try:
                await self.refresh()
            except Exception as e:  # noqa: BLE001 - the row is an extra; never break a reply
                event(self.log, "recommend.row_failed", level=logging.WARNING, error=repr(e)[:200])

        self._task = asyncio.create_task(run(), name="recommend-row")
        self.service._background.add(self._task)
        self._task.add_done_callback(self.service._background.discard)

    async def due(self) -> bool:
        stored = await self.service.repo.get_setting(SETTING_HA) or {}
        return next_refresh_due(stored.get("at"), self.service._wall(), self.cfg.refresh_hours)

    async def sensor(self) -> dict[str, Any] | None:
        """``{state, attributes}`` of the ``recommendations`` state from the stored row; None before the first one."""
        stored = await self.service.repo.get_setting(SETTING_HA)
        if not isinstance(stored, dict) or "items" not in stored:
            return None
        items = list(stored["items"])
        while items and len(json.dumps(items, ensure_ascii=False)) > HA_ATTR_BUDGET:
            items.pop()
        return {
            "state": len(items),
            "attributes": {
                "query": stored.get("query", ""),
                "items": items,
                "updated_at": stored.get("at", ""),
            },
        }

    async def _row_items(self, items: list[RecItem]) -> list[dict[str, Any]]:
        """Picks as row tiles: the pick plus ``blurb`` (the tile's second line) and ``following``."""
        follows = {f.anime_slug for f in await self.service.repo.list_follows()}
        return [{**i.as_dict(), "blurb": i.why, "following": i.slug in follows} for i in items]

    async def _store_row(self, query: str, items: list[dict[str, Any]]) -> None:
        at = self.service._wall().isoformat(timespec="seconds")
        await self.service.repo.set_setting(SETTING_HA, {"query": query, "items": items, "at": at})
        self.service._queue_library_push()

    async def _drop_from_row(self, slug: str) -> None:
        stored = await self.service.repo.get_setting(SETTING_HA)
        if isinstance(stored, dict) and any(i.get("slug") == slug for i in stored.get("items") or []):
            stored["items"] = [i for i in stored["items"] if i.get("slug") != slug]
            await self.service.repo.set_setting(SETTING_HA, stored)
            self.service._queue_library_push()
