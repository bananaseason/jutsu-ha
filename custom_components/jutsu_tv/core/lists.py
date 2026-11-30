"""Telegram inline keyboards for the library lists and the callback data they carry.

A keyboard is ``list[list[[text, callback_data]]]`` (rows of buttons) — what HA's ``telegram_bot.send_message`` /
``edit_message`` accept as ``inline_keyboard``. Callback data (≤ 64 bytes, Telegram's limit):

``lib:g:<slug>:<page>``          group picker (seasons/arcs), page ``page`` of ``GROUPS_PER_PAGE`` buttons
``lib:s:<slug>:<key>``           a group chosen: opens the page of ``PAGE_SIZE`` episodes that holds the current one
``lib:p:<slug>:<key>:<page>``    page ``page`` (0-based) of the episodes of group ``key``
``lib:n``                        the page counter button: does nothing
``lib:i:<slug>``                 «ℹ подробнее»: the details card as text (titles, ★ · year · episodes · status,
                                 genres, description) with «▶ продолжить» / «⏮ с начала» / «☰ серии»
``lib:w:<slug>`` / ``lib:1:<slug>``   the card's «▶ продолжить» (continue, like «смотри …») / «⏮ с начала» (episode 1
                                 from 0:00)
``play:<episode_id>``            play that episode on the current target (resumes an unfinished one)
``home:p:<slug>``                play the exact episode of that «На очереди» entry of the user's jut.su home
``home:w:<slug>`` / ``home:d:<slug>``   the entry's «✓ просмотрено» / «скрыть» (the site's own widget actions)
``home:n:<slug>``                play that «Новые серии» entry
``home:a:<slug>``                «➕ <title>» / «➕ Добавить» / «➕ Вернуть»: put that anime into «На очереди» (a candidate
                                 of «добавь <аниме>», its «Добавить «X» в «На очереди»?» confirmation, or the undo's redo)
``home:u:<slug>``                «↩ Убрать» under «➕ Добавил …»: «Не показывать» on the entry just added (only while the
                                 anime is still untouched)
``cat:p:<id>:<page>``            catalogue: page ``page`` (0-based, 5 titles) of the remembered selection ``id``
``cat:g:<key>``                  a genre / theme button of «жанры»: the first page of that selection
``cat:w:<slug>`` / ``cat:i:<slug>``   «▶ смотреть» (continue or episode 1) / «ℹ подробнее» (the details card)
``cat:n``                        the page counter button: does nothing
``rec:play:<slug>``              recommendation: start episode 1 (an unfinished episode resumes)
``rec:hide:<slug>`` / ``rec:more``   recommendation: «скрыть» (never suggest it again) / «ещё» (next picks)
``rec:info:<slug>``              recommendation: «ℹ» — the details card

Group keys are those of :mod:`jutsu_tv.core.library` (``"2"`` season 2, ``"a7"`` arc, ``"f"`` films).
"""

from __future__ import annotations

from dataclasses import dataclass

from ..core.library import Group
from ..i18n import t

PAGE_SIZE = 10
ROW_SIZE = 5
GROUPS_PER_PAGE = 8
GROUP_ROW_SIZE = 2
MAX_DATA_BYTES = 64

Keyboard = list[list[list[str]]]


def _button(text: str, data: str) -> list[str]:
    assert len(data.encode()) <= MAX_DATA_BYTES, data
    return [text, data]


def pages(count: int, size: int = PAGE_SIZE) -> int:
    return max(1, -(-count // size))


def clamp(page: int, count: int, size: int = PAGE_SIZE) -> int:
    return max(0, min(page, pages(count, size) - 1))


def page_with(group: Group, episode_id: int | None) -> int:
    """The page of ``group`` that holds the episode (0 when it is not in the group)."""
    for i, (ep, _p) in enumerate(group.rows):
        if ep.id == episode_id:
            return i // PAGE_SIZE
    return 0


# --- keyboards ---------------------------------------------------------------------------------------------------------
def group_picker(slug: str, title: str, groups: list[Group], page: int = 0) -> tuple[str, Keyboard]:
    page = clamp(page, len(groups), GROUPS_PER_PAGE)
    chunk = groups[page * GROUPS_PER_PAGE : (page + 1) * GROUPS_PER_PAGE]
    buttons = []
    for g in chunk:
        text = (
            t("library.group_done", label=g.label)
            if g.count and g.watched == g.count
            else t("library.group_button", label=g.label, watched=g.watched, count=g.count)
        )
        buttons.append(_button(text, f"lib:s:{slug}:{g.key}"))
    rows = [buttons[i : i + GROUP_ROW_SIZE] for i in range(0, len(buttons), GROUP_ROW_SIZE)]
    nav = _nav(len(groups), page, GROUPS_PER_PAGE, lambda p: f"lib:g:{slug}:{p}")
    if nav:
        rows.append(nav)
    rows.append([_button(t("details.btn_info"), f"lib:i:{slug}")])
    total = sum(g.count for g in groups if g.kind != "films")
    watched = sum(g.watched for g in groups if g.kind != "films")
    arcs = all(g.kind != "season" for g in groups if g.kind != "films")
    key = "library.groups_header_arcs" if arcs else "library.groups_header"
    return t(key, title=title, watched=watched, total=total), rows


def episodes_page(
    slug: str, title: str, group: Group, current_id: int | None, page: int, *, back_page: int | None
) -> tuple[str, Keyboard]:
    """One page of episode buttons («✓ 1», «▶ 2», «3») with «◀ назад · 2/3 · ещё ▶» and «↩ сезоны»."""
    page = clamp(page, group.count)
    chunk = group.rows[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    buttons = []
    for ep, p in chunk:
        if ep.id == current_id:
            key = "library.mark_current"
        elif p is not None and p.watched:
            key = "library.mark_watched"
        else:
            key = "library.mark_plain"
        label = t(key, number=ep.number) if ep.kind != "film" else t(key, number=f"F{ep.number}")
        buttons.append(_button(label, f"play:{ep.id}"))
    rows = [buttons[i : i + ROW_SIZE] for i in range(0, len(buttons), ROW_SIZE)]
    nav = _nav(group.count, page, PAGE_SIZE, lambda p: f"lib:p:{slug}:{group.key}:{p}")
    if nav:
        rows.append(nav)
    if back_page is not None:
        rows.append([_button(t("library.btn_groups"), f"lib:g:{slug}:{back_page}")])
    first = page * PAGE_SIZE + 1
    text = t(
        "library.page_header",
        title=title,
        label=group.label,
        first=first,
        last=first + len(chunk) - 1,
        count=group.count,
    )
    return text, rows


def _nav(count: int, page: int, size: int, data_for) -> list[list[str]]:
    total = pages(count, size)
    if total <= 1:
        return []
    row: list[list[str]] = []
    if page > 0:
        row.append(_button(t("library.btn_prev"), data_for(page - 1)))
    row.append(_button(t("library.btn_page", page=page + 1, pages=total), "lib:n"))
    if page < total - 1:
        row.append(_button(t("library.btn_next"), data_for(page + 1)))
    return row


def play_keyboard(items: list[dict], *, key: str) -> Keyboard:
    """One «▶ …» button per list item (recent / watching), each starting that item's episode."""
    rows: Keyboard = []
    for item in items:
        episode_id = item.get("resume_episode_id") or item.get("episode_id")
        if episode_id is None:
            continue
        label = t(key, title=_short(item["title"]), episode=item.get("episode_label", ""))
        rows.append([_button(label, f"play:{episode_id}")])
    return rows


def queue_keyboard(items: list[dict]) -> Keyboard:
    """«что я смотрю» (the real queue): per entry a «▶ title · episode» row, then «✓ просмотрено» and «скрыть»."""
    rows: Keyboard = []
    for item in items:
        slug = item["slug"]
        label = t("watching.btn", title=_short(item["title"]), episode=item.get("episode_label", ""))
        rows.append([_button(label, f"home:p:{slug}")])
        rows.append(
            [
                _button(t("watching.btn_watched"), f"home:w:{slug}"),
                _button(t("watching.btn_hide"), f"home:d:{slug}"),
                _button(t("details.btn_info_short"), f"lib:i:{slug}"),
            ]
        )
    return rows


def _fits(data: str) -> bool:
    return len(data.encode()) <= MAX_DATA_BYTES


def queue_candidates_keyboard(items: list[dict]) -> Keyboard:
    """«добавь <аниме>» met several titles: one «➕ <title>» button per candidate (``home:a:<slug>``). A slug too long for
    Telegram's 64 bytes gets no button; the numbered list in the text still reaches it."""
    return [
        [_button(t("queue_add.btn_candidate", title=_short(item["title"], 36)), f"home:a:{item['slug']}")]
        for item in items
        if _fits(f"home:a:{item['slug']}")
    ]


def queue_confirm_keyboard(slug: str) -> Keyboard:
    """«Добавить «X» в «На очереди»?» (a «добавь X» with no queue marker): the one «➕ Добавить» button (``home:a:``)."""
    return [[_button(t("queue_add.btn_confirm"), f"home:a:{slug}")]] if _fits(f"home:a:{slug}") else []


def queue_added_keyboard(slug: str) -> Keyboard:
    """Under «➕ Добавил …»: «▶ Смотреть» plays the entry just added, «↩ Убрать» takes it back (``home:p:`` / ``home:u:``)."""
    if not _fits(f"home:u:{slug}"):
        return []
    return [
        [
            _button(t("queue_add.btn_watch"), f"home:p:{slug}"),
            _button(t("queue_add.btn_undo"), f"home:u:{slug}"),
        ]
    ]


def queue_redo_keyboard(slug: str) -> Keyboard:
    """After «↩ Убрать»: «➕ Вернуть» puts the anime back (``home:a:``)."""
    return [[_button(t("queue_add.btn_redo"), f"home:a:{slug}")]] if _fits(f"home:a:{slug}") else []


def queue_entry_keyboard(slug: str, title: str, episode_label: str) -> Keyboard:
    """«уже в «На очереди»»: the entry's own «▶ <title> · <episode>» (``home:p:``)."""
    if not _fits(f"home:p:{slug}"):
        return []
    return [[_button(t("watching.btn", title=_short(title), episode=episode_label), f"home:p:{slug}")]]


def queue_start_keyboard(slug: str) -> Keyboard:
    """A finished anime the site will not queue: «⏮ с начала» (``lib:1:<slug>``, episode 1 from 0:00)."""
    return [[_button(t("details.btn_start"), f"lib:1:{slug}")]] if _fits(f"lib:1:{slug}") else []


def new_keyboard(items: list[dict]) -> Keyboard:
    """«новые серии» (the site's block): one «▶ title · episode» button per entry."""
    return [
        [
            _button(
                t("watching.btn", title=_short(item["title"]), episode=item.get("episode_label", "")),
                f"home:n:{item['slug']}",
            )
        ]
        for item in items
    ]


def recommend_keyboard(items: list[dict], *, more: bool = True) -> Keyboard:
    """Recommendations: a row «▶ title» + «ℹ» + «скрыть» per pick, then «ещё»."""
    rows: Keyboard = []
    for item in items:
        slug = item["slug"]
        rows.append(
            [
                _button(t("recommend.btn_watch", title=_short(item["title"], 24)), f"rec:play:{slug}"),
                _button(t("details.btn_info_short"), f"rec:info:{slug}"),
                _button(t("recommend.btn_hide"), f"rec:hide:{slug}"),
            ]
        )
    if more:
        rows.append([_button(t("recommend.btn_more"), "rec:more")])
    return rows


def details_keyboard(slug: str, view: dict) -> Keyboard:
    """«ℹ подробнее»: «▶ продолжить · <episode>» (or «▶ смотреть» for an anime never started), «⏮ с начала» and
    «☰ серии» (the season / episode buttons)."""
    current = (view.get("current") or {}).get("episode_label")
    play = t("details.btn_continue_ep", episode=_short(current, 20)) if current else t("details.btn_watch")
    rows: Keyboard = [[_button(play, f"lib:w:{slug}")]]
    second = []
    if view.get("first_episode_id"):
        second.append(_button(t("details.btn_start"), f"lib:1:{slug}"))
    if view.get("seasons"):
        second.append(_button(t("details.btn_episodes"), f"lib:g:{slug}:0"))
    if second:
        rows.append(second)
    return rows


def rating_text(rating: float | None) -> str:
    """«★ 8.7» for a known rating, ``""`` otherwise."""
    return t("rating.badge", rating=f"{rating:.1f}") if rating else ""


def rating_suffix(item: dict) -> str:
    """The rating of a list item as a suffix for its text line: ``" ★ 8.7"`` or nothing."""
    text = rating_text(item.get("rating"))
    return " " + text if text else ""


def _short(text: str, limit: int = 28) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


# --- callback data ----------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Callback:
    kind: str  # groups | group | page | noop | play | info | lib_play | lib_start | home_* | new_play | cat_* | rec_*
    slug: str = ""
    key: str = ""
    page: int = 0
    episode_id: int = 0


def parse_callback(data: str) -> Callback | None:
    """``lib:…`` / ``play:…`` / ``home:…`` callback data → :class:`Callback`; None when it is not ours or malformed."""
    data = (data or "").strip().lstrip("/")
    parts = data.split(":")
    try:
        if parts[0] == "play" and len(parts) == 2:
            return Callback("play", episode_id=int(parts[1]))
        if parts[0] == "rec":
            if parts == ["rec", "more"]:
                return Callback("rec_more")
            kind = (
                {"play": "rec_play", "hide": "rec_hide", "info": "info"}.get(parts[1])
                if len(parts) == 3
                else None
            )
            return Callback(kind, slug=parts[2]) if kind and parts[2] else None
        if parts[0] == "home" and len(parts) == 3 and parts[2]:
            kind = {
                "p": "home_play",
                "w": "home_watched",
                "d": "home_hide",
                "n": "new_play",
                "a": "home_add",
                "u": "home_undo",
            }.get(parts[1])
            return Callback(kind, slug=parts[2]) if kind else None
        if parts[0] == "cat":
            if parts == ["cat", "n"]:
                return Callback("noop")
            if parts[1] == "p" and len(parts) == 4 and parts[2]:
                return Callback("cat_page", key=parts[2], page=int(parts[3]))
            if len(parts) == 3 and parts[2]:
                kind = {"g": "cat_pick", "w": "cat_play", "i": "cat_info"}.get(parts[1])
                if kind == "cat_pick":
                    return Callback(kind, key=parts[2])
                return Callback(kind, slug=parts[2]) if kind else None
            return None
        if parts[0] != "lib":
            return None
        if parts == ["lib", "n"]:
            return Callback("noop")
        if parts[1] in ("i", "w", "1") and len(parts) == 3 and parts[2]:
            return Callback({"i": "info", "w": "lib_play", "1": "lib_start"}[parts[1]], slug=parts[2])
        if parts[1] == "g" and len(parts) == 4 and parts[2]:
            return Callback("groups", slug=parts[2], page=int(parts[3]))
        if parts[1] == "s" and len(parts) == 4 and parts[2] and parts[3]:
            return Callback("group", slug=parts[2], key=parts[3])
        if parts[1] == "p" and len(parts) == 5 and parts[2] and parts[3]:
            return Callback("page", slug=parts[2], key=parts[3], page=int(parts[4]))
    except ValueError, IndexError:
        return None
    return None


__all__ = [
    "GROUPS_PER_PAGE",
    "PAGE_SIZE",
    "Callback",
    "Keyboard",
    "clamp",
    "details_keyboard",
    "episodes_page",
    "group_picker",
    "new_keyboard",
    "page_with",
    "pages",
    "parse_callback",
    "play_keyboard",
    "queue_added_keyboard",
    "queue_candidates_keyboard",
    "queue_confirm_keyboard",
    "queue_entry_keyboard",
    "queue_keyboard",
    "queue_redo_keyboard",
    "queue_start_keyboard",
    "rating_suffix",
    "rating_text",
    "recommend_keyboard",
]
