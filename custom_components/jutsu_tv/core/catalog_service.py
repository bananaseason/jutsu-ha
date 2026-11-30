"""The catalogue use cases of :class:`Service`: filters, browse, the entity state and the chat pages. A mixin, so
``service.py`` only wires it in; everything here goes through ``self.site`` / ``self.repo`` / ``self.library`` /
``self.notifier``.

* ``catalog_filters()``: the site's genres/themes/years/orders, read once a day (kept in memory and in the
  ``catalog.filters`` setting, so a restart or a site hiccup does not empty the panel's chips).
* ``catalog_browse(query)``: one site page (30 items) under a :class:`CatalogQuery`, cached an hour per query, with
  the account's local marks (watched / in progress / following) merged into every known anime.
* ``restore_catalog_filters()``: push the known filters again (no site request), after a start.
* ``catalog_query(text)``: the panel's path: browse and push the ``catalog_results`` state (the same pattern as the
  library search); the text is kept in the ``ui.catalog_query`` setting so a restart can run it again.
* ``catalog_command`` / ``genres_command`` / ``catalog_callback``: chat «каталог …», «жанры» and the ``cat:``
  buttons (5 titles per message, «▶ смотреть», «ℹ подробнее» = the details card, «◀ ещё ▶»).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Any

from ..core.browse import (
    CatalogCard,
    CatalogFilters,
    CatalogPage,
    CatalogQuery,
    describe,
    parse_query,
    resolve_words,
)
from ..core.library import meta_fields
from ..core.lists import Callback
from ..core.models import Anime, Reply
from ..core.site import GatedError, LoginExpired, SiteError
from ..i18n import t
from ..jutsu import site as jutsu_site
from ..log import event

SETTING_CATALOG_FILTERS = "catalog.filters"
SETTING_CATALOG_QUERIES = "catalog.queries"
SETTING_UI_CATALOG = (
    "ui.catalog_query"  # the last text of the panel's catalogue view, run again after a start
)
CATALOG_FILTERS_TTL_S = 86400  # the panel is read once a day
CATALOG_FILTERS_RETRY_S = 900  # after a failed read the stale copy serves for this long
CATALOG_FILTERS_SLACK_S = 300  # the watcher pass that comes a few minutes early still refreshes
CATALOG_PAGE_TTL_S = 3600  # one site request per query and hour
CATALOG_CACHE_MAX = 64
CATALOG_CHAT_PAGE = 5  # titles per chat message
CATALOG_QUERIES_MAX = 40  # remembered queries behind the ``cat:p:<id>:<page>`` buttons
CATALOG_BUTTON_ROW = 3  # genre buttons per row
CATALOG_BUTTON_TITLE = 18
HA_ATTR_BUDGET = 15000
PUSH_TIMEOUT_S = 15


class CatalogueMixin:
    """Mixed into ``Service``; ``_init_catalogue()`` is called from its constructor."""

    # these come from Service
    cfg: Any
    repo: Any
    site: Any
    library: Any
    proxy: Any
    notifier: Any
    log: logging.Logger
    _clock: Any
    _wall: Any
    _record_error: Any
    _site_error: Any
    _image_urls: Any
    _lazy_ratings: Any
    _after_lazy: Any
    _spawn: Any
    with_https_images: Any
    _load_anime: Any
    anime_info: Any
    play: Any

    def _init_catalogue(self) -> None:
        self._cat_filters: CatalogFilters | None = None
        self._cat_filters_at: float | None = None
        self._cat_cache: dict[str, tuple[float, CatalogPage]] = {}
        self._cat_queries: dict[str, str] | None = (
            None  # id -> canonical query (loaded from the setting on use)
        )
        self._cat_latest = (
            ""  # text of the last ``catalog_query`` (a late push must not overwrite a newer one)
        )

    # --- filters (once a day) ----------------------------------------------------------------------------------------
    def catalog_filters_due(self) -> bool:
        """True when the panel was never read in this run or is (nearly) a day old; the watcher loop asks."""
        if self._cat_filters is None or self._cat_filters_at is None:
            return True
        return self._clock() - self._cat_filters_at >= CATALOG_FILTERS_TTL_S - CATALOG_FILTERS_SLACK_S

    async def catalog_filters(self) -> CatalogFilters:
        """Genres, themes, years and orders of the site's catalogue (cached for a day; a stored copy covers a restart
        and a failed read). Raises ``SiteError`` / ``LoginExpired`` only when there is nothing to fall back on."""
        now = self._clock()
        if (
            self._cat_filters is not None
            and self._cat_filters_at is not None
            and now - self._cat_filters_at < CATALOG_FILTERS_TTL_S
        ):
            return self._cat_filters
        stored, stored_at = await self._stored_filters()
        if self._cat_filters is None and stored is not None and stored_at is not None:
            age = self._wall().timestamp() - stored_at
            if 0 <= age < CATALOG_FILTERS_TTL_S:  # a restart within the day: no site request
                self._cat_filters, self._cat_filters_at = stored, now - age
                await self._push_catalog_filters(stored)
                return stored
        try:
            fresh = await self.site.catalog_filters()
        except (LoginExpired, SiteError) as e:
            fallback = self._cat_filters or stored
            if fallback is None:
                raise
            self._record_error(e)
            self._cat_filters = fallback
            self._cat_filters_at = now - CATALOG_FILTERS_TTL_S + CATALOG_FILTERS_RETRY_S
            return fallback
        self._cat_filters, self._cat_filters_at = fresh, now
        await self.repo.set_setting(
            SETTING_CATALOG_FILTERS, {"at": self._wall().timestamp(), "filters": fresh.as_dict()}
        )
        event(
            self.log,
            "catalog.filters",
            genres=len(fresh.genres),
            types=len(fresh.types),
            years=len(fresh.years),
        )
        await self._push_catalog_filters(fresh)
        return fresh

    async def restore_catalog_filters(self) -> bool:
        """Push the ``catalog_filters`` state again from memory or the stored copy; never a site request. With no copy at
        all the watcher's read (due while nothing is known) pushes them. False = none known."""
        filters = self._cat_filters or (await self._stored_filters())[0]
        if filters is None:
            return False
        await self._push_catalog_filters(filters)
        return True

    async def _stored_filters(self) -> tuple[CatalogFilters | None, float | None]:
        data = await self.repo.get_setting(SETTING_CATALOG_FILTERS)
        try:
            filters = CatalogFilters.from_dict(data["filters"])
            return (filters, float(data["at"])) if filters else (None, None)
        except KeyError, TypeError, ValueError:
            return None, None

    async def _push_catalog_filters(self, filters: CatalogFilters) -> None:
        count = len(filters.genres) + len(filters.types) + len(filters.years)
        await self._push_entity(
            "catalog_filters", {"state": count, "attributes": filters.as_dict()}, "catalog_filters"
        )

    async def _push_entity(self, key: str, payload: dict[str, Any], what: str) -> None:
        try:
            state = await self.with_https_images({"entities": {key: payload}})
            await asyncio.wait_for(self.notifier.push_state(state), PUSH_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001 - the push is an extra: the next change pushes again
            event(self.log, f"push_{what}.failed", level=logging.WARNING, error=repr(e))

    # --- browse -----------------------------------------------------------------------------------------------------
    async def catalog_page(self, query: CatalogQuery) -> tuple[CatalogQuery, CatalogPage]:
        """The site page for ``query`` (unknown filter keys dropped), from the one-hour cache or one site request."""
        filters = await self.catalog_filters()
        query = filters.sanitize(query)
        key = query.canonical() or "-"
        now = self._clock()
        hit = self._cat_cache.get(key)
        if hit is not None and now - hit[0] < CATALOG_PAGE_TTL_S:
            return query, hit[1]
        page = await self.site.browse(query)
        self._cat_cache.pop(key, None)
        self._cat_cache[key] = (now, page)
        while len(self._cat_cache) > CATALOG_CACHE_MAX:
            self._cat_cache.pop(next(iter(self._cat_cache)))
        event(self.log, "catalog.browse", query=key, count=len(page.items), has_next=page.has_next)
        return query, page

    async def catalog_browse(
        self, query: CatalogQuery, *, pending: list[asyncio.Task] | None = None
    ) -> dict[str, Any]:
        """``{query, page, has_next, items}`` with the account's local marks on every known anime.
        Cards without a rating get theirs resolved on demand; the lazy resolves still running after the short wait are
        appended to ``pending`` (a caller that pushes a sensor pushes again when they are done)."""
        query, page = await self.catalog_page(query)
        return {
            "query": query.canonical(),
            "page": query.page,
            "has_next": page.has_next,
            "items": await self._catalog_items(page.items, pending=pending),
        }

    async def catalog_query(self, text: str) -> dict[str, Any]:
        """Browse for the panel's text and push the ``catalog_results`` state (attributes ``query`` = the text as
        sent, ``page``, ``has_next``, ``items``; ``error`` when the site did not answer)."""
        raw = (text or "").strip()
        self._cat_latest = raw
        await self.repo.set_setting(SETTING_UI_CATALOG, raw)
        error = False
        pending: list[asyncio.Task] = []
        try:
            result = await self.catalog_browse(parse_query(raw), pending=pending)
        except (LoginExpired, SiteError) as e:
            self._record_error(e)
            error = True
            query = parse_query(raw)
            result = {"query": query.canonical(), "page": query.page, "has_next": False, "items": []}
        await self._push_catalog_result(raw, result, error)
        if pending:  # some ratings are still on their way: the grid gets its stars as soon as they are in
            self._spawn(self._after_lazy(pending, lambda: self._repush_catalog(raw)), "catalog-repush")
        event(self.log, "catalog.query", q=raw, found=len(result["items"]), error=error)
        return {**result, "q": raw, **({"error": True} if error else {})}

    async def _push_catalog_result(self, raw: str, result: dict[str, Any], error: bool = False) -> None:
        items = [_ha_item(i) for i in result["items"]]
        while items and len(json.dumps(items, ensure_ascii=False)) > HA_ATTR_BUDGET:
            items.pop()
        attrs: dict[str, Any] = {
            "query": raw,
            "page": result["page"],
            "has_next": result["has_next"],
            "items": items,
        }
        if error:
            attrs["error"] = True
        await self._push_entity(
            "catalog_results", {"state": len(items), "attributes": attrs}, "catalog_results"
        )

    async def _repush_catalog(self, raw: str) -> None:
        if self._cat_latest != raw:  # the text changed meanwhile: that query's own push is the newer one
            return
        try:
            result = await self.catalog_browse(parse_query(raw))  # the page is cached: no site request
        except LoginExpired, SiteError:
            return
        if self._cat_latest == raw:
            await self._push_catalog_result(raw, result)

    async def _catalog_items(
        self, cards: list[CatalogCard], *, pending: list[asyncio.Task] | None = None
    ) -> list[dict[str, Any]]:
        marks = await self.library.marks([c.slug for c in cards])
        cat_anime = [
            Anime(
                slug=c.slug,
                title_ru=c.title,
                title_en=c.title_en,
                poster_url=c.poster_url,
                ongoing=c.ongoing,
                episode_count=c.episodes_count,
            )
            for c in cards
        ]
        late = await self._lazy_ratings(cat_anime, years={c.slug: c.year for c in cards})
        if pending is not None:
            pending.extend(late)
        metas = await self.repo.get_metas([c.slug for c in cards])  # the ★ badge, where AniList rated it
        follows = {f.anime_slug for f in await self.repo.list_follows()}
        items: list[dict[str, Any]] = []
        for c, anime in zip(cards, cat_anime, strict=True):
            if c.poster_url and self.proxy.image_url(c.slug) is None:
                self.proxy.register_poster(c.slug, c.poster_url)
            known = marks.get(c.slug)
            items.append(
                {
                    "slug": c.slug,
                    "title": c.title,
                    "title_en": c.title_en,
                    **self._image_urls(anime),
                    **meta_fields(metas.get(c.slug)),
                    "year": c.year,
                    "episodes": c.episodes_count,
                    "films": c.films_count,
                    "kind": c.kind,
                    "ongoing": c.ongoing,
                    "blurb": _blurb(c),
                    "following": c.slug in follows,
                    "in_my_list": bool(c.in_my_list),
                    "known": known is not None,
                    "seasons": known["seasons"] if known else [],
                    "current": known["current"] if known else None,
                    "watching": known["watching"] if known else False,
                }
            )
        return items

    # --- chat -------------------------------------------------------------------------------------------------
    async def catalog_command(self, text: str | None, chat_id: str) -> Reply:
        """«каталог исекай», «каталог 2024 сериалы», «жанр боевик»: free words → filters → the first page of 5."""
        try:
            filters = await self.catalog_filters()
            return await self._catalog_message(resolve_words(text or "", filters), 0, edit=False)
        except (LoginExpired, SiteError, GatedError) as e:
            return await self._site_error(e)

    async def genres_command(self) -> Reply:
        """«жанры»: the genres and themes as buttons; a tap shows that selection."""
        try:
            filters = await self.catalog_filters()
        except (LoginExpired, SiteError, GatedError) as e:
            return await self._site_error(e)
        buttons = [[o.label, f"cat:g:{o.key}"] for o in (*filters.genres, *filters.types)]
        rows = [buttons[i : i + CATALOG_BUTTON_ROW] for i in range(0, len(buttons), CATALOG_BUTTON_ROW)]
        return Reply(True, t("catalog.genres_header"), keyboard=rows, data={"list": True})

    async def _catalog_message(self, query: CatalogQuery, index: int, *, edit: bool) -> Reply:
        """Page ``index`` (0-based, 5 titles) of the selection ``query`` (its own ``page`` is ignored)."""
        per_site = jutsu_site.CATALOG_PAGE_SIZE
        site_page = index * CATALOG_CHAT_PAGE // per_site + 1
        offset = index * CATALOG_CHAT_PAGE % per_site
        query, page = await self.catalog_page(query.with_page(site_page))
        filters = await self.catalog_filters()
        what = describe(query, filters) or t("catalog.all")
        chunk = page.items[offset : offset + CATALOG_CHAT_PAGE]
        if not chunk:
            return Reply(True, t("catalog.empty", what=what), ok=False, edit=edit)
        has_next = page.has_next if offset + CATALOG_CHAT_PAGE >= len(page.items) else True
        order = filters.label("sort", query.sort)
        lines = [t("catalog.header", what=what, order=order, page=index + 1)]
        rows: list[list[list[str]]] = []
        for n, card in enumerate(chunk, index * CATALOG_CHAT_PAGE + 1):
            blurb = _blurb(card)
            lines.append(
                t("catalog.item", n=n, title=card.title, blurb=blurb) if blurb else f"{n}. {card.title}"
            )
            rows.append(
                [
                    [t("catalog.btn_watch", title=_short(card.title)), f"cat:w:{card.slug}"],
                    [t("catalog.btn_info"), f"cat:i:{card.slug}"],
                ]
            )
        qid = await self._remember_query(query.with_page(1))
        nav: list[list[str]] = []
        if index > 0:
            nav.append([t("library.btn_prev"), f"cat:p:{qid}:{index - 1}"])
        nav.append([t("catalog.btn_page", page=index + 1), "cat:n"])
        if has_next:
            nav.append([t("library.btn_next"), f"cat:p:{qid}:{index + 1}"])
        rows.append(nav)
        return Reply(True, "\n".join(lines), keyboard=rows, edit=edit, data={"list": True})

    async def _remember_query(self, query: CatalogQuery) -> str:
        """Short id of a selection for callback data (64 bytes cannot hold a long query); kept in a setting."""
        canonical = query.canonical()
        qid = hashlib.sha1(canonical.encode()).hexdigest()[:8]
        known = await self._stored_queries()
        if known.get(qid) != canonical:
            known.pop(qid, None)
            known[qid] = canonical
            while len(known) > CATALOG_QUERIES_MAX:
                known.pop(next(iter(known)))
            await self.repo.set_setting(SETTING_CATALOG_QUERIES, known)
        return qid

    async def _stored_queries(self) -> dict[str, str]:
        if self._cat_queries is None:
            data = await self.repo.get_setting(SETTING_CATALOG_QUERIES, {})
            self._cat_queries = {str(k): str(v) for k, v in dict(data or {}).items()}
        return self._cat_queries

    async def catalog_callback(self, cb: Callback, chat_id: str) -> Reply:
        """``cat:p:<id>:<page>`` edits the list in place; ``cat:g:<key>`` shows a genre/theme; ``cat:w:<slug>`` starts the
        anime on the TV; ``cat:i:<slug>`` sends its details card (``Service.anime_info``)."""
        expired = Reply(True, t("library.expired"), ok=False, toast=t("library.expired"))
        try:
            if cb.kind == "cat_page":
                canonical = (await self._stored_queries()).get(cb.key)
                if canonical is None:
                    return expired
                return await self._catalog_message(parse_query(canonical), max(0, cb.page), edit=True)
            if cb.kind == "cat_pick":
                filters = await self.catalog_filters()
                if any(o.key == cb.key for o in filters.genres):
                    query = CatalogQuery(genres=(cb.key,))
                elif any(o.key == cb.key for o in filters.types):
                    query = CatalogQuery(types=(cb.key,))
                else:
                    return expired
                return await self._catalog_message(query, 0, edit=False)
            if cb.kind == "cat_play":
                reply: Reply = await self.play(cb.slug, chat_id=chat_id)
                reply.toast = reply.data.get("toast") or reply.text
                return reply
            if cb.kind == "cat_info":
                return await self.anime_info(cb.slug)
        except (LoginExpired, SiteError, GatedError) as e:
            reply = await self._site_error(e)
            reply.toast = reply.text
            return reply
        return Reply(False, "")


def _short(text: str, limit: int = CATALOG_BUTTON_TITLE) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _blurb(card: CatalogCard) -> str:
    """«2013 · 89 серий · онгоинг»: the one line under a title."""
    parts: list[str] = []
    if card.year:
        parts.append(str(card.year))
    if card.episodes_count:
        parts.append(t("catalog.blurb_episodes", count=card.episodes_count))
    elif card.films_count:
        parts.append(t("catalog.blurb_films", count=card.films_count))
    if card.ongoing:
        parts.append(t("catalog.ongoing"))
    return " · ".join(parts)


_HA_KEYS = ("slug", "title", "poster", "blurb", "rating", "following", "seasons", "current", "watching")


def _ha_item(item: dict[str, Any]) -> dict[str, Any]:
    """The tile fields of the ``catalog_results`` state (the panel's tile reads exactly these)."""
    return {k: item[k] for k in _HA_KEYS if k in item}


__all__ = ["CatalogueMixin"]
