"""``jutsu.home``: the user's jut.su front page («На очереди», «Рекомендации», «Новые серии») from a synthetic
logged-in fixture."""

from __future__ import annotations

import logging

import pytest

from custom_components.jutsu_tv.core.models import Home, QueueItem
from custom_components.jutsu_tv.jutsu import home as home_mod
from custom_components.jutsu_tv.jutsu import site
from tests.unit.conftest import FakeTransport, fixture_text

HOME = "home_logged_in.html"


def test_parse_queue_in_site_order() -> None:
    queue = home_mod.parse_queue(fixture_text(HOME))
    assert [q.slug for q in queue] == ["sample-quest", "sample-pirates", "sample-detective"]
    quest, pirates, detective = queue
    assert quest == QueueItem(
        slug="sample-quest",
        episode_path="sample-quest/season-3/episode-4.html",
        title="Пример: Поход героев",
        episode_label="4 серия (3 сезон)",
        season=3,
        number=4,
        poster_url="https://gen.jut.su/uploads/animethumbs/anime_sample-quest.jpg",
        progress_pct=0,
        watched=False,
        pview_id="9001",
        category="501",
    )
    assert (pirates.season, pirates.number, pirates.progress_pct) == (None, 6, 11)
    assert pirates.poster_url.endswith(
        "anime_samplepirates.jpg"
    )  # the thumbnail is taken from the block, not the slug
    assert (detective.season, detective.number, detective.progress_pct) == (1, 2, 57)


def test_parse_recommendations() -> None:
    cards = home_mod.parse_recommendations(fixture_text(HOME))
    assert [(c.slug, c.title) for c in cards] == [
        ("sample-isekai", "Пример: Другой мир"),
        ("sample-sports", "Пример: Команда"),
    ]
    assert cards[0].poster_url == "https://gen.jut.su/uploads/animethumbs/anime_sample-isekai.jpg"
    assert cards[1].blurb == "Школьники играют в мяч & побеждают"  # entities decoded


def test_parse_new_episodes_skips_manga() -> None:
    items = home_mod.parse_new_episodes(fixture_text(HOME))
    assert [(n.slug, n.title, n.episode_label, n.episode_path) for n in items] == [
        (
            "sample-quest",
            "Пример: Новое поколение",
            "293 серия: Разлука",
            "sample-quest/season-3/episode-293.html",
        ),
        (
            "sample-detective",
            "Пример: Детектив",
            "14 серия (2 сезон)",
            "sample-detective/season-2/episode-14.html",
        ),
    ]  # the block title is the series name, not the anime page's; the manga chapter is not an episode
    assert items[0].poster_url == "https://gen.jut.su/uploads/previews/9991/3/293.jpg"


def test_watched_flag_and_duplicates() -> None:
    page = fixture_text(HOME)
    first_marker = '<div class="anime_next_image_watched"></div>'
    flagged = page.replace(
        first_marker, '<div class="anime_next_image_watched anime_next_is_watched"></div>', 1
    )
    assert [q.watched for q in home_mod.parse_queue(flagged)] == [True, False, False]
    assert not any(q.watched for q in home_mod.parse_queue(page))  # the marker is on every entry, empty
    doubled = page.replace(
        '<span class="clr"',
        page[page.index('<div class="anime_next_block">') : page.index('<span class="clr"')]
        + '<span class="clr"',
        1,
    )
    assert len(home_mod.parse_queue(doubled)) == 3  # same episode twice: once


def test_parse_home_of_an_unrelated_page_is_empty() -> None:
    home = home_mod.parse_home("<html><body>nothing here</body></html>")
    assert home == Home() and not home


async def test_fetch_home_logged_in(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes[site.FRONT_PAGE] = fixture_text(HOME)
    client = make_client()
    home = await home_mod.fetch_home(client)
    assert len(home.queue) == 3 and len(home.recommendations) == 2 and len(home.new_episodes) == 2
    assert fake_site.paths() == ["/"] and fake_site.requests[0].method == "GET"


async def test_fetch_home_anonymous_is_empty_and_warns(
    fake_site: FakeTransport, make_client, caplog: pytest.LogCaptureFixture
) -> None:
    anonymous = fixture_text(HOME).replace("0123456789ab", "", 1)  # dle_login_hash = ''
    fake_site.routes[site.FRONT_PAGE] = anonymous
    client = make_client()
    with caplog.at_level(logging.WARNING):
        home = await home_mod.fetch_home(client)
    assert home == Home()
    assert any("home_anonymous" in r.getMessage() for r in caplog.records)
