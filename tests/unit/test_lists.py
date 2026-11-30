"""core/lists.py: inline keyboards (pagination edge pages, marks, group picker) and callback data parsing."""

from __future__ import annotations

import pytest

from custom_components.jutsu_tv.core import lists
from custom_components.jutsu_tv.core.library import Group, split_groups
from custom_components.jutsu_tv.core.models import Episode
from custom_components.jutsu_tv.db.repo import Progress
from custom_components.jutsu_tv.i18n import t


def make_group(count: int, *, key: str = "1", watched: int = 0, label: str = "1 сезон") -> Group:
    rows = []
    for n in range(1, count + 1):
        ep = Episode("x", n, f"x/season-1/episode-{n}.html", season=1, id=100 + n)
        p = Progress(ep.id, 0, None, True, "2030-01-15T12:00:00+00:00") if n <= watched else None
        rows.append((ep, p))
    return Group(key, label, "season", 1, rows)


def texts(keyboard):
    return [[b[0] for b in row] for row in keyboard]


def datas(keyboard):
    return [[b[1] for b in row] for row in keyboard]


def test_first_middle_and_last_page_navigation() -> None:
    g = make_group(25, watched=12)
    _, first = lists.episodes_page("x", "Икс", g, 113, 0, back_page=None)
    assert texts(first)[-1] == ["1/3", "ещё ▶"]  # no «◀» on the first page
    assert datas(first)[-1] == ["lib:n", "lib:p:x:1:1"]
    _, mid = lists.episodes_page("x", "Икс", g, 113, 1, back_page=None)
    assert texts(mid)[-1] == ["◀ назад", "2/3", "ещё ▶"]
    assert datas(mid)[-1] == ["lib:p:x:1:0", "lib:n", "lib:p:x:1:2"]
    _, last = lists.episodes_page("x", "Икс", g, 113, 2, back_page=None)
    assert texts(last)[-1] == ["◀ назад", "3/3"]  # no «ещё ▶» on the last page
    assert [len(r) for r in last[:-1]] == [5]  # 5 episodes on the last page, in one row


def test_episode_buttons_have_marks_and_play_data() -> None:
    g = make_group(12, watched=3)
    text, kb = lists.episodes_page("x", "Икс", g, 105, 0, back_page=None)
    assert texts(kb)[0] == ["✓ 1", "✓ 2", "✓ 3", "4", "▶ 5"]  # 3 watched, 5 = current
    assert texts(kb)[1] == ["6", "7", "8", "9", "10"]
    assert datas(kb)[0][0] == "play:101" and datas(kb)[1][4] == "play:110"
    assert "серии 1–10 из 12" in text and "Икс" in text and "1 сезон" in text


def test_single_page_has_no_navigation_and_back_button_is_optional() -> None:
    g = make_group(4)
    _, kb = lists.episodes_page("x", "Икс", g, None, 0, back_page=None)
    assert len(kb) == 1 and len(kb[0]) == 4
    _, kb = lists.episodes_page("x", "Икс", g, None, 0, back_page=2)
    assert texts(kb)[-1] == [t("library.btn_groups")] and datas(kb)[-1] == ["lib:g:x:2"]


def test_page_numbers_are_clamped() -> None:
    g = make_group(25)
    text, kb = lists.episodes_page("x", "Икс", g, None, 99, back_page=None)
    assert "серии 21–25 из 25" in text and texts(kb)[-1] == ["◀ назад", "3/3"]
    text, _ = lists.episodes_page("x", "Икс", g, None, -4, back_page=None)
    assert "серии 1–10" in text
    assert lists.pages(0) == 1 and lists.pages(10) == 1 and lists.pages(11) == 2
    assert lists.page_with(g, 111) == 1 and lists.page_with(g, 5) == 0 and lists.page_with(g, None) == 0


def test_group_picker_pages_and_labels() -> None:
    groups = [make_group(3, key=str(i), watched=3 if i == 1 else 1, label=f"{i} сезон") for i in range(1, 4)]
    text, kb = lists.group_picker("x", "Икс", groups)
    assert texts(kb) == [["✓ 1 сезон", "2 сезон · 1/3"], ["3 сезон · 1/3"], ["ℹ подробнее"]]
    assert datas(kb)[-1] == ["lib:i:x"]
    assert datas(kb)[0] == ["lib:s:x:1", "lib:s:x:2"]
    assert "Икс" in text and "5 из 9" in text and "сезон" in text
    many = [make_group(2, key=f"a{i}", label=f"Арка {i}") for i in range(20)]
    for g in many:
        g.kind = "arc"
    text, kb = lists.group_picker("op", "Ван Пис", many, 0)
    assert len([b for row in kb[:-2] for b in row]) == lists.GROUPS_PER_PAGE and "арку" in text
    assert texts(kb)[-2] == ["1/3", "ещё ▶"] and datas(kb)[-2] == ["lib:n", "lib:g:op:1"]
    assert datas(kb)[-1] == ["lib:i:op"]  # «ℹ подробнее» under the pager
    _, kb = lists.group_picker("op", "Ван Пис", many, 2)  # last page: 4 groups, back only
    assert len([b for row in kb[:-2] for b in row]) == 4 and texts(kb)[-2] == ["◀ назад", "3/3"]
    _, kb = lists.group_picker("op", "Ван Пис", many, 50)  # clamped to the last page
    assert datas(kb)[-2][0] == "lib:g:op:1"


def test_film_buttons_are_prefixed() -> None:
    films = Group("f", "Фильмы", "films", rows=[(Episode("x", 2, "x/film-2.html", kind="film", id=7), None)])
    _, kb = lists.episodes_page("x", "Икс", films, None, 0, back_page=None)
    assert texts(kb) == [["F2"]] and datas(kb) == [["play:7"]]


def test_callback_data_fits_telegram_limit_for_long_slugs() -> None:
    slug = "a" * 40
    g = make_group(500, key="a49")
    _, kb = lists.episodes_page(slug, "Икс", g, None, 33, back_page=1)
    assert all(len(b[1].encode()) <= lists.MAX_DATA_BYTES for row in kb for b in row)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ("lib:s:onepiece:a3", lists.Callback("group", slug="onepiece", key="a3")),
        ("lib:p:onepiece:a3:2", lists.Callback("page", slug="onepiece", key="a3", page=2)),
        ("lib:g:onepiece:1", lists.Callback("groups", slug="onepiece", page=1)),
        ("lib:n", lists.Callback("noop")),
        ("play:685", lists.Callback("play", episode_id=685)),
        ("/play:685", lists.Callback("play", episode_id=685)),  # HA's string form keeps the slash
        ("lib:p:x:1:two", None),
        ("lib:p:x:1", None),
        ("lib:s::1", None),
        ("lib:z:x:1", None),
        ("play:abc", None),
        ("other:1", None),
        ("", None),
    ],
)
def test_parse_callback(data: str, expected) -> None:
    assert lists.parse_callback(data) == expected


def test_play_keyboard_uses_resume_target_and_shortens_titles() -> None:
    items = [
        {"title": "Короткое", "episode_label": "5 серия", "episode_id": 1, "resume_episode_id": 2},
        {
            "title": "Очень длинное название аниме про всякое разное",
            "episode_label": "1 серия",
            "episode_id": 3,
        },
        {"title": "Без серии", "episode_label": "", "episode_id": None},
    ]
    kb = lists.play_keyboard(items, key="recent.btn")
    assert datas(kb) == [["play:2"], ["play:3"]]
    assert texts(kb)[0] == ["▶ продолжить: Короткое"]
    assert texts(kb)[1][0].endswith("…") and len(texts(kb)[1][0]) < 50
    assert texts(lists.play_keyboard(items[:1], key="watching.btn")) == [["▶ Короткое · 5 серия"]]


def test_groups_split_from_library_rows_feed_the_picker() -> None:
    rows = make_group(3).rows + [(Episode("x", 1, "x/film-1.html", kind="film", id=9), None)]
    groups = split_groups(rows)
    text, kb = lists.group_picker("x", "Икс", groups)
    assert len(kb[0]) == 2 and "3 серий" in text  # films do not count into the header
