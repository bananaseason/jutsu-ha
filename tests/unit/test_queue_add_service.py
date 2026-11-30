"""«добавь <аниме>» through the service: the title is resolved like «смотри …», the site's own «На очереди» button
(``Site.add_to_queue``) adds it, the answer names the queued episode with «▶ Смотреть» / «↩ Убрать»; an anime already
queued, one the site refuses to queue (the account has a record of it), the numbered list with «➕» buttons, the inline
callbacks with the «↩ Убрать» guard, site errors and the rule that «Не показывать» is never sent for a watched anime."""

from __future__ import annotations

import logging
from functools import partial

import pytest

from custom_components.jutsu_tv.core import commands, lists
from custom_components.jutsu_tv.core.models import Anime, Home, QueueItem
from custom_components.jutsu_tv.core.service import BARE_TEXT_TTL_S, Service
from custom_components.jutsu_tv.core.site import SiteError
from custom_components.jutsu_tv.fakes import FakeClock, FakeNotifier, FakeSite, demo_catalogue
from custom_components.jutsu_tv.i18n import t
from tests.unit.conftest import LEGACY_ROOMS
from tests.unit.test_library_service import datas, episode_of, texts

parse = partial(commands.parse, rooms=LEGACY_ROOMS)


@pytest.fixture(autouse=True)
def real_parser(service: Service) -> None:
    """The ``service`` fixture runs the small fake parser; these tests drive the real grammar."""
    service.parse = parse


def dontshow_sent(site: FakeSite) -> list[tuple[str, str]]:
    return [call for call in site.next_actions if call[1] == "dontshow"]


def watch_all(site: FakeSite, slug: str, upto: int | None = None) -> None:
    for ep in next(a for a in site.catalogue if a.slug == slug).episodes()[:upto]:
        site.watched.add(ep.id)


class Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def text(self, level: int = logging.WARNING) -> str:
        return "\n".join(r.getMessage() for r in self.records if r.levelno >= level)


@pytest.fixture
def logs(service: Service) -> Records:
    handler = Records()
    service.log.addHandler(handler)
    return handler


def queue_item(slug: str, title: str, path: str, label: str, pct: int = 0) -> QueueItem:
    number = int(path.rsplit("episode-", 1)[1].removesuffix(".html"))
    return QueueItem(slug, path, title, label, None, number, None, pct)


# --- added -------------------------------------------------------------------------------------------------------------


async def test_add_puts_the_anime_into_the_queue_and_names_the_episode(
    service: Service, site: FakeSite
) -> None:
    r = await service.command("добавь аниме наруто", "c1", "telegram")
    assert r.handled and r.ok
    assert r.text == t("queue_add.added", title="Наруто", episode="1 серия")
    assert r.text == "➕ Добавил «Наруто» в «На очереди»: 1 серия."
    assert site.queue_adds == ["naruto"] and ("add_to_queue", "naruto") in site.calls
    assert texts(r.keyboard) == [["▶ Смотреть", "↩ Убрать"]]
    assert datas(r.keyboard) == [["home:p:naruto", "home:u:naruto"]]
    assert not r.edit and r.toast == t("queue_add.toast_added", title="Наруто")
    queued = service.library.queue_entry("naruto")  # read back from the front page, not assumed
    assert queued is not None and queued.episode_path == "naruto/episode-1.html"
    assert [q.slug for q in service.home.queue] == ["naruto"]


async def test_add_a_seasoned_anime_names_the_episode_as_the_site_words_it(
    service: Service, site: FakeSite
) -> None:
    r = await service.queue_add("фрирен", "c1")
    assert r.text == "➕ Добавил «Провожающая в последний путь Фрирен» в «На очереди»: 1 серия (1 сезон)."


@pytest.mark.parametrize(
    "text",
    [
        "добавь ван пис в «На очереди»",
        "добавить ван пис в «На очереди»",
        "добавь в «На очереди» ван пис",
        "добавь ван пис в раздел «На очереди»",
        "добавь аниме ван пис",
        "добавь ван пис в мои аниме",
        "добавь ван пис в список аниме",
        "добавь ван пис в мой список просмотра",
        "добавь ван пис 3 серия в «На очереди»",  # a season / episode spec is dropped: the site queues the whole anime
        "/add one piece",
        "/queue one piece",
        "/добавь ван пис",
    ],
)
async def test_every_specific_marker_adds_at_once(service: Service, site: FakeSite, text: str) -> None:
    r = await service.command(text, "c1", "telegram")
    assert r.ok and r.text == t("queue_add.added", title="Ван Пис", episode="1 серия")
    assert site.queue_adds == ["onepiece"]


async def test_add_refreshes_the_home_and_pushes_the_new_queue_to_ha_once(
    service: Service, site: FakeSite, notifier: FakeNotifier
) -> None:
    service.library_push_delay_s = 0
    await service.ensure_home()  # a page already read: the add must still re-read it
    reads = sum(1 for c in site.calls if c[0] == "home")
    await service.queue_add("наруто", "c1")
    assert sum(1 for c in site.calls if c[0] == "home") == reads + 1
    if service._library_task is not None:
        await service._library_task
    library = "library"
    pushes = [s for s in notifier.states if library in s.get("entities", {})]
    assert len(pushes) == 1  # refresh_home pushes the library by itself; the command adds no second push
    assert [q["slug"] for q in pushes[0]["entities"][library]["attributes"]["queue"]] == ["naruto"]


async def test_add_has_no_hidden_side_effects(service: Service, site: FakeSite) -> None:
    await service.queue_add("наруто", "c1")
    assert await service.repo.list_follows() == []  # no local follow
    assert site.next_actions == [] and not any(c[0] in ("mark_watched", "save_position") for c in site.calls)
    assert service.tracker.session is None  # nothing started playing


async def test_the_watch_button_plays_the_entry_the_site_queued(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    await service.queue_add("наруто", "c1")
    play = await clock.drive(service.callback("home:p:naruto", "c1"))
    assert play.ok and service.tracker.session.episode.path == "naruto/episode-1.html"


# --- already in «На очереди» ----------------------------------------------------------------------------------------


async def test_already_in_the_queue_says_so_with_progress_and_never_asks_the_site(
    service: Service, site: FakeSite
) -> None:
    site.home_page = Home(queue=[queue_item("naruto", "Наруто", "naruto/episode-2.html", "2 серия", 37)])
    r = await service.queue_add("наруто", "c1")
    assert r.ok and r.text == "«Наруто» уже в «На очереди»: 2 серия (37%)."
    assert texts(r.keyboard) == [["▶ Наруто · 2 серия"]] and datas(r.keyboard) == [["home:p:naruto"]]
    assert not any(c[0] == "add_to_queue" for c in site.calls) and site.queue_adds == []


async def test_already_in_the_queue_without_progress(service: Service, site: FakeSite) -> None:
    site.home_page = Home(queue=[queue_item("naruto", "Наруто", "naruto/episode-1.html", "1 серия")])
    r = await service.queue_add("наруто", "c1")
    assert r.text == t("queue_add.already", title="Наруто", episode="1 серия")
    assert "%" not in r.text


async def test_the_already_queued_play_button_plays_that_entry(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    site.home_page = Home(queue=[queue_item("naruto", "Наруто", "naruto/episode-2.html", "2 серия", 37)])
    r = await service.queue_add("наруто", "c1")
    play = await clock.drive(service.callback(r.keyboard[0][0][1], "c1"))
    assert play.ok and service.tracker.session.episode.path == "naruto/episode-2.html"


async def test_a_copy_of_the_page_that_is_a_minute_old_does_not_hide_a_queued_anime(
    service: Service, site: FakeSite
) -> None:
    await service.refresh_home()  # the copy: an empty queue
    site.home_page = Home(queue=[queue_item("naruto", "Наруто", "naruto/episode-2.html", "2 серия", 10)])
    r = await service.queue_add("наруто", "c1")  # the site refuses (it is queued): the page is read again
    assert r.text == t("queue_add.already_progress", title="Наруто", episode="2 серия", progress=10)
    assert site.queue_adds == [] and not dontshow_sent(site)


# --- the site refuses: the account has a record of the anime ---------------------------------------------------------


async def test_finished_and_fully_watched(service: Service, site: FakeSite) -> None:
    site.history.add("naruto")
    watch_all(site, "naruto")
    r = await service.queue_add("наруто", "c1")
    assert r.ok
    assert r.text == (
        "«Наруто» уже досмотрено (3 из 3 серий). "
        "jut.su хранит историю просмотра, поэтому кнопку «На очереди» для него не даёт."
    )
    assert datas(r.keyboard) == [["lib:1:naruto"]]  # nothing left to continue: «⏮ с начала»
    assert site.queue_adds == [] and site.next_actions == []


async def test_airing_and_fully_watched_comes_back_by_itself(service: Service, site: FakeSite) -> None:
    site.history.add("onepiece")
    watch_all(site, "onepiece")
    r = await service.queue_add("ван пис", "c1")
    assert r.text == (
        "«Ван Пис» уже досмотрено (5 из 5 серий). Когда выйдет новая серия, jut.su сам вернёт его в «На очереди»."
    )
    assert t("queue_add.done_ongoing") in r.text and t("queue_add.done_finished") not in r.text
    assert site.next_actions == [] and service.home.queue == []


async def test_partly_watched_offers_the_next_unwatched_episode(service: Service, site: FakeSite) -> None:
    site.history.add("onepiece")
    watch_all(site, "onepiece", upto=2)
    r = await service.queue_add("ван пис", "c1")
    assert r.ok and r.text == (
        "«Ван Пис» уже есть в твоей истории на jut.su (просмотрено 2 из 5), "
        "поэтому сайт не даёт добавить его в «На очереди». Следующая: 3 серия."
    )
    third = episode_of(site, "onepiece", 3)
    assert texts(r.keyboard) == [["▶ Ван Пис · 3 серия"]] and datas(r.keyboard) == [[f"play:{third.id}"]]
    assert site.next_actions == []


async def test_watched_up_to_the_last_episode_with_gaps_is_caught_up(
    service: Service, site: FakeSite
) -> None:
    site.history.add("onepiece")
    for n in (2, 3, 4, 5):  # episode 1 skipped, the newest one watched
        site.watched.add(episode_of(site, "onepiece", n).id)
    r = await service.queue_add("ван пис", "c1")
    assert r.text == (
        "«Ван Пис» досмотрено до последней вышедшей серии (отмечено 4 из 5: часть серий пропущена)."
        " Когда выйдет новая серия, jut.su сам вернёт его в «На очереди»."
    )
    assert "Следующая" not in r.text and site.next_actions == []


async def test_a_record_without_watched_episodes_starts_at_the_first(
    service: Service, site: FakeSite
) -> None:
    site.history.add("naruto")
    r = await service.queue_add("наруто", "c1")
    assert r.text == t("queue_add.history_new", title="Наруто", episode="1 серия")
    assert datas(r.keyboard) == [[f"play:{episode_of(site, 'naruto', 1).id}"]]


async def test_a_season_anime_names_the_season_of_the_next_episode(service: Service, site: FakeSite) -> None:
    site.history.add("frieren")
    for n in (1, 2):
        site.watched.add(episode_of(site, "frieren", n, 1).id)
    r = await service.queue_add("фрирен", "c1")
    assert "Следующая: 2 сезон, 1 серия." in r.text
    assert datas(r.keyboard) == [[f"play:{episode_of(site, 'frieren', 1, 2).id}"]]


async def test_the_play_button_of_a_refused_add_plays_that_episode(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    site.history.add("onepiece")
    watch_all(site, "onepiece", upto=2)
    r = await service.queue_add("ван пис", "c1")
    play = await clock.drive(service.callback(r.keyboard[0][0][1], "c1"))
    assert play.ok and service.tracker.session.episode.number == 3


async def test_the_refused_add_reads_the_site_marks_now_not_an_hour_old_copy(
    service: Service, site: FakeSite
) -> None:
    onepiece = next(a for a in site.catalogue if a.slug == "onepiece")
    await service.repo.upsert_anime(onepiece)  # stored with no marks
    site.history.add("onepiece")
    watch_all(site, "onepiece")  # watched on the phone since
    r = await service.queue_add("ван пис", "c1")
    assert r.text.startswith("«Ван Пис» уже досмотрено (5 из 5 серий).")


# --- the site said ok, the page disagrees ---------------------------------------------------------------------------


async def test_ok_from_the_site_but_not_on_the_front_page(
    service: Service, site: FakeSite, logs: Records
) -> None:
    async def ok_but_nothing(slug: str) -> str:
        site.calls.append(("add_to_queue", slug))
        return "added"

    site.add_to_queue = ok_but_nothing  # type: ignore[method-assign]
    r = await service.queue_add("наруто", "c1")
    assert not r.ok
    assert r.text == (
        "jut.su ответил «ок», но на главной «Наруто» в «На очереди» не появилось. "
        "Загляни на сайт — повторять я ничего не стал."
    )
    assert "queue_add.not_on_home" in logs.text() and "refreshed=True" in logs.text()
    assert sum(1 for c in site.calls if c == ("add_to_queue", "naruto")) == 1  # no retry
    assert not r.keyboard


async def test_ok_from_the_site_and_the_page_cannot_be_read_back(
    service: Service, site: FakeSite, logs: Records
) -> None:
    await service.ensure_home()
    real_add = site.add_to_queue

    async def add_then_break(slug: str) -> str:
        result = await real_add(slug)
        site.down = True  # the front page fails right after the add
        return result

    site.add_to_queue = add_then_break  # type: ignore[method-assign]

    r = await service.queue_add("наруто", "c1")
    assert not r.ok and r.text == t("queue_add.unconfirmed", title="Наруто")
    assert "refreshed=False" in logs.text()
    assert not dontshow_sent(site)


# --- ambiguity: the number and the buttons add, not play -------------------------------------------------------------


def with_two_one_pieces(site: FakeSite) -> None:
    extra = demo_catalogue()[0]
    extra.slug, extra.title_ru, extra.aliases = "onepiece-film", "Ван Пис: фильмы", []
    site.catalogue.append(extra)


async def test_several_candidates_make_a_list_that_carries_the_intent(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    with_two_one_pieces(site)
    r = await service.command("добавь аниме ван", "c1", "telegram")
    assert r.ok and r.data["list"]
    assert r.text == ("Что именно добавить? 1. Ван Пис  2. Ван Пис: фильмы  Жми кнопку или напиши номер.")
    assert texts(r.keyboard) == [["➕ Ван Пис"], ["➕ Ван Пис: фильмы"]]
    assert datas(r.keyboard) == [["home:a:onepiece"], ["home:a:onepiece-film"]]
    kind, items = await service.repo.get_pending("c1", ttl_s=600)
    assert kind == "queue_add" and [i["slug"] for i in items] == ["onepiece", "onepiece-film"]
    assert site.queue_adds == []  # nothing is added until a pick

    picked = await clock.drive(service.command("2", "c1", "telegram"))  # the existing «pick»
    assert picked.ok and picked.text.startswith("➕ Добавил «Ван Пис: фильмы» в «На очереди»")
    assert site.queue_adds == ["onepiece-film"] and service.tracker.session is None  # added, not played
    assert (await service.repo.get_pending("c1", ttl_s=600)) is None  # consumed
    again = await service.command("2", "c1", "telegram")
    assert not again.handled  # a lone number with no list is the assistant's


async def test_the_candidate_buttons_add_that_title(service: Service, site: FakeSite) -> None:
    with_two_one_pieces(site)
    listing = await service.command("добавь аниме ван", "c1", "telegram")
    r = await service.callback(listing.keyboard[1][0][1], "c1", 77)
    assert r.ok and not r.edit and r.text.startswith("➕ Добавил «Ван Пис: фильмы»")
    assert r.toast == t("queue_add.toast_added", title="Ван Пис: фильмы") and site.queue_adds == [
        "onepiece-film"
    ]
    twice = await service.callback("home:a:onepiece-film", "c1", 77)  # a second tap is harmless
    assert twice.ok and twice.text.startswith("«Ван Пис: фильмы» уже в «На очереди»")
    assert site.queue_adds == ["onepiece-film"]


async def test_a_plain_play_list_still_plays_on_a_number(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    with_two_one_pieces(site)
    r = await clock.drive(service.command("смотри ван", "c1", "telegram"))
    assert r.text.startswith("Что именно? 1. Ван Пис") and not r.keyboard
    played = await clock.drive(service.command("1", "c1", "telegram"))
    assert played.ok and service.tracker.session is not None and site.queue_adds == []


async def test_without_a_chat_the_buttons_still_work(service: Service, site: FakeSite) -> None:
    with_two_one_pieces(site)
    r = await service.queue_add("ван", "")
    assert datas(r.keyboard) == [["home:a:onepiece"], ["home:a:onepiece-film"]]
    assert (await service.pick(1, "")).text == t("pick.expired")  # no list was stored: only the buttons work


async def test_voice_sends_the_candidate_list_to_telegram_and_reads_a_confirmation(
    service: Service, site: FakeSite, notifier: FakeNotifier
) -> None:
    with_two_one_pieces(site)
    r = await service.command("добавь аниме ван", "c1", "voice")
    assert r.text == t("voice.list_sent") and notifier.sent[0].startswith("Что именно добавить?")
    assert datas(notifier.keyboards[0]) == [["home:a:onepiece"], ["home:a:onepiece-film"]]
    assert (
        r.data.get("sent_to_telegram") is True
    )  # the list is the answer; HA keeps the assistant's line to itself
    notifier.sent.clear()
    done = await service.command(
        "добавь аниме наруто", "c1", "voice"
    )  # spoken as it is, its buttons go to Telegram
    added = t("queue_add.added", title="Наруто", episode="1 серия")
    assert done.text == added and notifier.sent == [added]
    assert datas(notifier.keyboards[-1]) == [["home:p:naruto", "home:u:naruto"]]


async def test_voice_add_is_spoken_as_it_is_and_its_buttons_go_to_telegram(
    service: Service, site: FakeSite, notifier: FakeNotifier
) -> None:
    """The HA script ``jutsu_queue_add`` (Assist) sends exactly this: the «аниме» form, source voice, no chat."""
    r = await service.command("добавь аниме Наруто", "", "voice")
    added = t("queue_add.added", title="Наруто", episode="1 серия")
    assert r.handled and r.ok and r.text == added  # not «Отправил список в Телеграм»
    assert notifier.sent == [added]
    assert texts(notifier.keyboards[0]) == [["▶ Смотреть", "↩ Убрать"]]
    assert datas(notifier.keyboards[0]) == [["home:p:naruto", "home:u:naruto"]]
    assert site.queue_adds == ["naruto"]
    assert r.data.get("sent_to_telegram") is True  # so that the chat automation does not answer a second time


async def test_only_an_answer_that_went_to_telegram_is_marked_so(
    service: Service, site: FakeSite, notifier: FakeNotifier
) -> None:
    typed = await service.command("добавь аниме Наруто", "c1", "telegram")  # HA sends this reply itself
    assert typed.ok and "sent_to_telegram" not in typed.data and notifier.sent == []


async def test_voice_reply_without_buttons_sends_nothing_to_telegram(
    service: Service, site: FakeSite, notifier: FakeNotifier
) -> None:
    r = await service.command("добавь аниме зззз", "", "voice")
    assert r.handled and not r.ok and r.text and notifier.sent == [] and site.queue_adds == []
    assert "sent_to_telegram" not in r.data  # «Не нашёл …» is the assistant's to say


async def test_voice_add_survives_a_telegram_failure(
    service: Service, site: FakeSite, notifier: FakeNotifier, logs: Records
) -> None:
    async def boom(text: str, *, chat_id: str | None = None, keyboard=None) -> None:
        raise RuntimeError("telegram down")

    notifier.send = boom  # type: ignore[method-assign]
    r = await service.command("добавь аниме Наруто", "", "voice")
    assert r.ok and r.text == t("queue_add.added", title="Наруто", episode="1 серия")
    assert "voice.buttons_failed" in logs.text(logging.WARNING)
    assert "sent_to_telegram" not in r.data  # nothing arrived there: the assistant's line is the only answer


# --- nothing to add / nothing found -------------------------------------------------------------------------------------


async def test_a_bare_command_asks_what_to_add(service: Service, site: FakeSite) -> None:
    for text in ("добавь", "добавь в очередь", "add"):
        r = await service.command(text, "c1", "telegram")
        assert r.handled and not r.ok and r.text == "Что добавить? Например: добавь Фрирен"
    assert not any(c[0] in ("search", "add_to_queue") for c in site.calls)


async def test_unknown_title_with_a_marker_says_so(service: Service, site: FakeSite) -> None:
    for text in (
        "добавь зззз в «На очереди»",
        "добавь аниме зззз",
        "добавь зззз в мой список аниме",
        "/добавь зззз",
    ):
        r = await service.command(text, "c1", "telegram")
        assert r.handled and not r.ok and r.text == t("error.not_found", query="зззз"), text
    assert site.queue_adds == []


async def test_unknown_title_after_only_a_generic_marker_is_not_ours(
    service: Service, site: FakeSite
) -> None:
    # «запиши меня в очередь к врачу», «поставь стирку в очередь»: «в очередь» alone also fits the home
    for text in (
        "добавь зззз в очередь",
        "поставь стирку в очередь",
        "запиши меня в очередь к врачу",
        "в очередь зззз",
    ):
        r = await service.command(text, "c1", "telegram")
        assert not r.handled and r.text == "", text
    assert site.queue_adds == []


async def test_not_an_anime_list_is_left_to_the_assistant(service: Service) -> None:
    r = await service.command("добавь молоко в список покупок", "c1", "telegram")
    assert not r.handled


async def test_help_lists_the_command(service: Service) -> None:
    r = await service.command("помощь", "c1", "telegram")
    assert "• добавь <аниме> — в «На очереди» на jut.su" in r.text


# --- site errors -----------------------------------------------------------------------------------------------------------


async def test_site_down_while_resolving(service: Service, site: FakeSite) -> None:
    site.down = True
    r = await service.command("добавь аниме наруто", "c1", "telegram")
    assert not r.ok and r.text == t("queue_add.add_failed", title="наруто")
    assert r.text == "Не получилось добавить «наруто»: jut.su не ответил. Попробуй ещё раз чуть позже."


async def test_site_error_from_the_add_itself(service: Service, site: FakeSite) -> None:
    async def boom(slug: str) -> str:
        raise SiteError("503")

    site.add_to_queue = boom  # type: ignore[method-assign]
    r = await service.queue_add("наруто", "c1")
    assert not r.ok and r.text == t("queue_add.add_failed", title="Наруто") and site.queue_adds == []
    assert r.text != t("error.site_down")  # «попробую сам через 5 минут» would be a lie here
    assert service.last_error and "503" in service.last_error


async def test_login_expired(service: Service, site: FakeSite, notifier: FakeNotifier) -> None:
    site.logged_in = False
    r = await service.queue_add("наруто", "c1")
    assert not r.ok and r.text == t("login.expired") and service.login_required


async def test_site_error_in_the_picked_add(service: Service, site: FakeSite) -> None:
    with_two_one_pieces(site)
    await service.queue_add("ван", "c1")
    site.down = True
    r = await service.pick(1, "c1")
    assert not r.ok and r.text == t("queue_add.add_failed", title="Ван Пис")


async def test_site_error_in_a_candidate_button_is_an_alert(service: Service, site: FakeSite) -> None:
    site.down = True
    r = await service.callback("home:a:naruto", "c1")
    failed = t(
        "queue_add.add_failed", title="naruto"
    )  # the catalogue does not know the slug: it names the slug
    assert not r.ok and r.text == failed and r.toast == failed


async def test_site_error_while_explaining_a_refusal(service: Service, site: FakeSite) -> None:
    site.history.add("naruto")
    await service.ensure_home()
    real_anime = site.anime

    async def broken(slug: str):
        raise SiteError("page")

    site.anime = broken  # type: ignore[method-assign]
    r = await service.queue_add_slug("naruto", "Наруто")
    assert not r.ok and r.text == t("queue_add.add_failed", title="Наруто") and not dontshow_sent(site)
    site.anime = real_anime  # type: ignore[method-assign]


# --- «↩ Убрать» -----------------------------------------------------------------------------------------------------------


async def test_undo_sends_dontshow_for_an_untouched_entry(service: Service, site: FakeSite) -> None:
    await service.queue_add("наруто", "c1")
    r = await service.callback("home:u:naruto", "c1", 55)
    assert r.ok and r.edit and r.text == "↩ Убрал «Наруто» из «На очереди»."
    assert r.toast == t("queue_add.toast_undone")
    assert site.next_actions == [("naruto/episode-1.html", "dontshow")]
    assert service.home.queue == []
    assert texts(r.keyboard) == [["➕ Вернуть"]] and datas(r.keyboard) == [["home:a:naruto"]]
    back = await service.callback("home:a:naruto", "c1", 55)  # «Вернуть» adds it again
    assert back.ok and site.queue_adds == ["naruto", "naruto"]


async def test_undo_uses_the_widgets_ids_of_the_entry(service: Service, site: FakeSite) -> None:
    seen = []
    real = site.next_action

    async def spy(ep, action):
        seen.append((ep.anime_slug, ep.number, ep.pview_id, ep.category, action))
        await real(ep, action)

    site.next_action = spy  # type: ignore[method-assign]
    await service.queue_add("наруто", "c1")
    await service.callback("home:u:naruto", "c1")
    entry_id = str(episode_of(site, "naruto", 1).id)
    assert seen == [("naruto", 1, entry_id, "0", "dontshow")]


async def test_undo_refuses_when_the_entry_has_progress(service: Service, site: FakeSite) -> None:
    await service.queue_add("наруто", "c1")
    site.home_page = Home(queue=[queue_item("naruto", "Наруто", "naruto/episode-1.html", "1 серия", 12)])
    r = await service.callback("home:u:naruto", "c1")
    assert not r.ok and not r.edit and r.text.startswith("Не убираю «Наруто»")
    assert r.toast == t("queue_add.toast_undo_refused")
    assert not dontshow_sent(site) and [q.slug for q in service.home.queue] == ["naruto"]


async def test_undo_refuses_when_the_first_episode_was_watched_and_the_queue_moved_on(
    service: Service, site: FakeSite
) -> None:
    await service.queue_add("наруто", "c1")
    site.watched.add(episode_of(site, "naruto", 1).id)  # watched elsewhere: the entry is now episode 2 at 0 %
    site.home_page = Home(queue=[queue_item("naruto", "Наруто", "naruto/episode-2.html", "2 серия", 0)])
    r = await service.callback("home:u:naruto", "c1")
    assert not r.ok and r.text.startswith("Не убираю") and not dontshow_sent(site)


async def test_undo_refuses_when_a_mark_exists_even_if_the_entry_shows_zero(
    service: Service, site: FakeSite
) -> None:
    await service.queue_add("наруто", "c1")
    site.watched.add(episode_of(site, "naruto", 1).id)  # the entry still says «1 серия, 0 %»
    r = await service.callback("home:u:naruto", "c1")
    assert not r.ok and not dontshow_sent(site)


async def test_undo_refuses_when_the_library_has_local_progress(service: Service, site: FakeSite) -> None:
    await service.queue_add("наруто", "c1")
    await service.repo.upsert_anime(next(a for a in site.catalogue if a.slug == "naruto"))
    await service.repo.set_progress(episode_of(site, "naruto", 1).id, 120, 600)
    r = await service.callback("home:u:naruto", "c1")
    assert not r.ok and not dontshow_sent(site)


async def test_undo_when_the_entry_is_already_gone(service: Service, site: FakeSite) -> None:
    await service.queue_add("наруто", "c1")
    site.home_page = Home()
    r = await service.callback("home:u:naruto", "c1")
    assert r.ok and r.text == t("queue_add.undo_gone", title="Наруто") and not dontshow_sent(site)


async def test_undo_does_not_rest_on_an_old_copy_of_the_page(service: Service, site: FakeSite) -> None:
    await service.queue_add("наруто", "c1")
    site.home_page = Home(queue=[queue_item("naruto", "Наруто", "naruto/episode-1.html", "1 серия", 30)])
    # the service's copy still says 0 %: the guard re-reads the page first
    assert service.library.queue_entry("naruto").progress_pct == 0
    r = await service.callback("home:u:naruto", "c1")
    assert not r.ok and not dontshow_sent(site)


async def test_undo_with_the_site_down_does_nothing(service: Service, site: FakeSite) -> None:
    await service.queue_add("наруто", "c1")
    site.down = True
    r = await service.callback("home:u:naruto", "c1")
    failed = t("queue_add.undo_failed", title="Наруто")
    assert r.text == "Не получилось убрать «Наруто»: jut.su не ответил. Попробуй ещё раз чуть позже."
    assert not r.ok and r.text == failed and r.toast == failed and not dontshow_sent(site)
    assert [q.slug for q in service.home.queue] == ["naruto"]


async def test_undo_failure_of_the_dontshow_call_is_an_alert(service: Service, site: FakeSite) -> None:
    await service.queue_add("наруто", "c1")
    real = site.next_action

    async def boom(ep, action):
        raise SiteError("nope")

    site.next_action = boom  # type: ignore[method-assign]
    r = await service.callback("home:u:naruto", "c1")
    failed = t("queue_add.undo_failed", title="Наруто")
    assert not r.ok and r.text == failed and r.toast == failed and not r.edit
    site.next_action = real  # type: ignore[method-assign]


# --- dontshow is never sent anywhere else --------------------------------------------------------------------------------


async def test_no_path_of_the_add_command_ever_sends_dontshow(service: Service, site: FakeSite) -> None:
    site.history.update({"naruto", "onepiece"})
    watch_all(site, "naruto")
    watch_all(site, "onepiece", upto=2)
    for query in ("наруто", "ван пис", "фрирен", "наруто", "фрирен"):
        await service.queue_add(query, "c1")
    site.home_page = Home(
        queue=[queue_item("frieren", "Фрирен", "frieren/season-1/episode-1.html", "1 серия")]
    )
    await service.queue_add("фрирен", "c1")
    assert site.next_actions == [] and not any(c[0] == "next_action" for c in site.calls)


# --- parsing of the callback data and the keyboards -----------------------------------------------------------------


def test_callback_data_of_the_new_buttons() -> None:
    assert lists.parse_callback("home:a:naruto") == lists.Callback("home_add", slug="naruto")
    assert lists.parse_callback("home:u:naruto") == lists.Callback("home_undo", slug="naruto")
    assert lists.parse_callback("home:p:naruto") == lists.Callback("home_play", slug="naruto")
    assert lists.parse_callback("home:a:") is None and lists.parse_callback("home:x:naruto") is None


async def test_bad_slugs_in_the_new_callbacks_are_stale_buttons(service: Service, site: FakeSite) -> None:
    for data in ("home:a:Bad", "home:u:Bad", "home:a:-x"):
        r = await service.callback(data, "c1")
        assert not r.ok and r.toast == t("library.expired")
    assert site.queue_adds == [] and not any(c[0] in ("add_to_queue", "next_action") for c in site.calls)


def test_keyboards_respect_telegrams_64_byte_limit() -> None:
    long_slug = "a" * 58  # "home:a:" + 58 = 65 bytes: no button, and no crash
    items = [
        {"slug": "naruto", "title": "Наруто"},
        {"slug": long_slug, "title": "Очень длинное название " * 4},
    ]
    keyboard = lists.queue_candidates_keyboard(items)
    assert datas(keyboard) == [["home:a:naruto"]]
    longest_ok = "b" * 57
    assert datas(lists.queue_candidates_keyboard([{"slug": longest_ok, "title": "x"}])) == [
        [f"home:a:{longest_ok}"]
    ]
    assert lists.queue_added_keyboard(long_slug) == []
    assert lists.queue_entry_keyboard(long_slug, "x", "1 серия") == []
    assert lists.queue_redo_keyboard(long_slug) == [] and lists.queue_start_keyboard("c" * 62) == []
    for row in lists.queue_added_keyboard("d" * 57):
        assert all(len(data.encode()) <= 64 for _text, data in row)


# --- the Telegram chat is shared with a conversational AI assistant: «добавь …» without a queue marker -------------------


def anime_of(site: FakeSite, slug: str):
    return next(a for a in site.catalogue if a.slug == slug)


async def test_without_a_marker_a_title_known_locally_is_added_at_once(
    service: Service, site: FakeSite
) -> None:
    await service.repo.upsert_anime(anime_of(site, "naruto"))
    site.calls.clear()
    r = await service.command("добавь наруто", "c1", "telegram")
    assert r.ok and r.text == t("queue_add.added", title="Наруто", episode="1 серия")
    assert site.queue_adds == ["naruto"] and not any(
        c[0] == "search" for c in site.calls
    )  # no network lookup


async def test_without_a_marker_an_alternative_title_counts_as_known_locally(
    service: Service, site: FakeSite
) -> None:
    await service.repo.upsert_anime(anime_of(site, "naruto"))
    await service.repo.replace_titles("naruto", "anilist", ["Narutimate Hero Chronicles"])
    site.calls.clear()
    r = await service.command("добавь narutimate hero chronicles", "c1", "telegram")
    assert r.ok and r.text.startswith("➕ Добавил «Наруто»") and site.queue_adds == ["naruto"]
    assert not any(c[0] == "search" for c in site.calls)


async def test_without_a_marker_a_learned_alias_is_added_at_once(service: Service, site: FakeSite) -> None:
    from custom_components.jutsu_tv.core.matching import normalize

    await service.repo.upsert_anime(anime_of(site, "frieren"))
    await service.repo.set_alias(normalize("эльфийка волшебница"), "frieren", "llm")
    site.calls.clear()
    r = await service.command("добавь эльфийка волшебница", "c1", "telegram")
    assert r.ok and r.text.startswith("➕ Добавил «Провожающая в последний путь Фрирен»")
    assert site.queue_adds == ["frieren"] and not any(c[0] == "search" for c in site.calls)


async def test_without_a_marker_a_title_the_resolver_found_only_asks(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    assert await service.repo.list_anime() == []  # the catalogue does not know it: one quick search, one hit
    r = await service.command("добавь наруто", "c1", "telegram")
    assert r.handled and r.ok and r.text == "Добавить «Наруто» в «На очереди»?"
    assert [c for c in site.calls if c[0] == "search"] == [("search", "наруто")]
    assert await service.repo.get_pending("c1", ttl_s=600) is None  # no list: only the button knows the anime
    assert texts(r.keyboard) == [["➕ Добавить"]] and datas(r.keyboard) == [["home:a:naruto"]]
    assert r.data["list"] and site.queue_adds == [] and not any(c[0] == "add_to_queue" for c in site.calls)
    assert service.home.queue == []
    added = await service.callback("home:a:naruto", "c1", 9)  # the button adds
    assert added.ok and added.text == t("queue_add.added", title="Наруто", episode="1 серия")
    assert site.queue_adds == ["naruto"]


async def test_the_confirmation_of_an_unmarked_add_goes_to_telegram_from_voice(
    service: Service, site: FakeSite, notifier: FakeNotifier
) -> None:
    r = await service.command("добавь наруто", "c1", "voice")
    assert r.text == t("voice.list_sent") and notifier.sent == ["Добавить «Наруто» в «На очереди»?"]
    assert datas(notifier.keyboards[0]) == [["home:a:naruto"]] and site.queue_adds == []


async def test_without_a_marker_nothing_found_is_not_ours(service: Service, site: FakeSite) -> None:
    r = await service.command("добавь зззз", "c1", "telegram")
    assert not r.handled and r.text == "" and site.queue_adds == []  # no «Не нашёл»: the AI assistant answers


async def test_without_a_marker_a_site_error_hands_the_text_over(service: Service, site: FakeSite) -> None:
    site.down = True
    r = await service.command("добавь наруто", "c1", "telegram")
    assert not r.handled and r.text == "" and service.last_error


async def test_without_a_marker_an_expired_login_is_still_said(service: Service, site: FakeSite) -> None:
    from custom_components.jutsu_tv.core.site import LoginExpired

    async def expired(query: str, *, limit: int = 10):
        raise LoginExpired("dle_login_hash empty")

    site.search = expired  # type: ignore[method-assign]
    r = await service.command("добавь наруто", "c1", "telegram")
    assert r.handled and not r.ok and r.text == t("login.expired")


@pytest.mark.parametrize(
    "text",
    [
        "добавь свет",
        "добавь звук в гостиной",
        "добавь громкость",
        "добавь песню в очередь",
        "добавь фрирен в спальне",
    ],
)
async def test_home_words_and_rooms_never_reach_the_site(service: Service, site: FakeSite, text: str) -> None:
    r = await service.command(text, "c1", "telegram")
    assert not r.handled
    assert site.calls == [] and site.queue_adds == []


async def test_with_a_marker_the_full_resolver_runs_and_adds(service: Service, site: FakeSite) -> None:
    assert await service.repo.list_anime() == []
    r = await service.command("добавь аниме наруто", "c1", "telegram")
    assert r.ok and r.text == t("queue_add.added", title="Наруто", episode="1 серия")


# --- numbers: «добавь 2» adds, a play verb plays ------------------------------------------------------------------------


async def test_add_two_adds_that_candidate_of_any_pending_list(service: Service, site: FakeSite) -> None:
    with_two_one_pieces(site)
    await service.search("ван", "c1")  # a plain list: a bare number would play it
    r = await service.command("добавь 2", "c1", "telegram")
    assert r.ok and r.text.startswith("➕ Добавил «Ван Пис: фильмы»") and site.queue_adds == ["onepiece-film"]
    assert await service.repo.get_pending("c1", ttl_s=600) is None  # consumed
    await service.search("ван", "c1")
    second = await service.command("добавь первый", "c1", "telegram")
    assert second.ok and site.queue_adds == ["onepiece-film", "onepiece"]


async def test_add_a_number_without_a_list_is_a_title(service: Service, site: FakeSite) -> None:
    r = await service.command("добавь 86", "c1", "telegram")
    assert ("search", "86") in site.calls and not r.handled  # nothing found: the AI assistant's
    with_two_one_pieces(site)
    await service.search("ван", "c1")
    short = await service.command("добавь 5", "c1", "telegram")  # the list has two items
    assert ("search", "5") in site.calls and not short.handled
    assert await service.repo.get_pending("c1", ttl_s=600) is not None  # not consumed


async def test_a_play_verb_plays_a_number_of_the_add_list(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    with_two_one_pieces(site)
    for text in ("смотри 2", "включи 2", "запусти 2", "хочу посмотреть 2", "play 2"):
        await service.queue_add("ван", "c1")  # a list made for «добавь»
        r = await clock.drive(service.command(text, "c1", "telegram"))
        assert r.ok and r.text.startswith("▶️ Ван Пис"), text
        assert service.tracker.session is not None and site.queue_adds == []
        await service.stop()


async def test_a_bare_number_follows_the_kind_of_the_list(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    with_two_one_pieces(site)
    await service.queue_add("ван", "c1")
    assert (await service.command("2", "c1", "telegram")).text.startswith("➕ Добавил")
    await service.search("ван", "c1")
    played = await clock.drive(service.command("2", "c1", "telegram"))
    assert played.text.startswith("▶️") and site.queue_adds == ["onepiece-film"]


# --- the «↩ Убрать» guard looks at films too ----------------------------------------------------------------------------


def give_a_film(site: FakeSite, slug: str = "naruto"):
    from custom_components.jutsu_tv.core.models import Episode, Season

    film = Episode(anime_slug=slug, number=1, path=f"{slug}/film-1.html", kind="film", id=990001)
    anime_of(site, slug).seasons.append(Season(number=None, kind="films", episodes=[film]))
    return film


@pytest.mark.parametrize("how", ["position", "watched", "mirrored"])
async def test_undo_refuses_when_only_a_film_has_local_progress(
    service: Service, site: FakeSite, how: str
) -> None:
    film = give_a_film(site)
    await service.queue_add("наруто", "c1")
    await service.repo.upsert_anime(anime_of(site, "naruto"))  # the film row exists now
    if how == "position":
        await service.repo.set_progress(film.id, 90, 5400)
    elif how == "watched":
        await service.repo.mark_watched(film.id)
    else:  # a mark with no known time (what a site mirror writes): the library's analysis does not see it
        await service.repo.mirror_site_watched([film.id])
        assert not (await service.library.analysis("naruto")).started
    r = await service.callback("home:u:naruto", "c1")
    assert not r.ok and r.text.startswith("Не убираю «Наруто»") and not dontshow_sent(site)


async def test_undo_still_works_when_the_film_was_never_touched(service: Service, site: FakeSite) -> None:
    give_a_film(site)
    await service.queue_add("наруто", "c1")
    r = await service.callback("home:u:naruto", "c1")
    assert r.ok and r.edit and dontshow_sent(site) == [("naruto/episode-1.html", "dontshow")]


# --- failures: texts of their own, the login path, a changed page ---------------------------------------------------------


async def test_add_failure_text_is_not_the_generic_site_down(service: Service, site: FakeSite) -> None:
    site.down = True
    r = await service.queue_add_slug("naruto", "Наруто")
    assert r.text == "Не получилось добавить «Наруто»: jut.su не ответил. Попробуй ещё раз чуть позже."
    assert "5 минут" not in r.text and "продолжи" not in r.text


async def test_a_changed_anime_page_is_said_and_logged_as_an_error(
    service: Service, site: FakeSite, logs: Records
) -> None:
    from custom_components.jutsu_tv.jutsu.client import ParseError

    async def no_ids(slug: str) -> str:
        raise ParseError("anime 'naruto': the «На очереди» button is there, but pall_category is not")

    site.add_to_queue = no_ids  # type: ignore[method-assign]
    r = await service.queue_add("наруто", "c1")
    assert not r.ok and r.text == t("queue_add.add_page_changed", title="Наруто")
    assert "поменял страницу аниме" in r.text and r.text != t("queue_add.add_failed", title="Наруто")
    assert "queue_add.page_changed" in logs.text(logging.ERROR) and "slug=naruto" in logs.text(logging.ERROR)


async def test_a_changed_page_while_taking_back_is_said_and_logged(
    service: Service, site: FakeSite, logs: Records
) -> None:
    from custom_components.jutsu_tv.jutsu.client import ParseError

    await service.queue_add("наруто", "c1")

    async def no_ids(ep, action):
        raise ParseError("episode: pview_id / pview_category not found")

    site.next_action = no_ids  # type: ignore[method-assign]
    r = await service.callback("home:u:naruto", "c1")
    assert not r.ok and r.text == t("queue_add.undo_page_changed", title="Наруто") and r.toast == r.text
    assert "queue_undo.page_changed" in logs.text(logging.ERROR)


async def test_undo_with_an_expired_session_says_so_instead_of_site_down(
    service: Service, site: FakeSite
) -> None:
    await service.queue_add("наруто", "c1")
    service.login_required = True
    site.calls.clear()
    r = await service.callback("home:u:naruto", "c1")
    assert not r.ok and r.text == t("login.expired") and r.toast == t("login.expired")
    assert site.calls == [] and not dontshow_sent(site)  # nothing is asked of the site
    service.credentials_stored = lambda: True  # type: ignore[method-assign]
    again = await service.callback("home:u:naruto", "c1")
    assert again.text == t("login.relogin_pending")


async def test_add_with_an_expired_session_says_so_before_asking_the_site(
    service: Service, site: FakeSite
) -> None:
    service.login_required = True
    r = await service.queue_add_slug("naruto")
    assert not r.ok and r.text == t("login.expired") and site.calls == []


async def test_undo_when_the_session_expires_during_the_check(service: Service, site: FakeSite) -> None:
    await service.queue_add("наруто", "c1")
    site.logged_in = False  # the page comes back anonymous
    r = await service.callback("home:u:naruto", "c1")
    assert (
        not r.ok and r.text == t("login.expired") and r.toast == r.text
    )  # an expired session, not a dead site
    assert service.login_required and not dontshow_sent(site)


# --- wording ---------------------------------------------------------------------------------------------------------------


async def test_the_start_hint_keeps_the_label_nominative(service: Service, site: FakeSite) -> None:
    site.history.add("frieren")
    r = await service.queue_add("фрирен", "c1")
    assert r.text.endswith("Можно начать: 1 сезон, 1 серия.") and "Начать можно с" not in r.text


# --- bare text decides on the anime's own titles only -----------------------------------------------------------------------


async def seed_alt_title(service: Service, site: FakeSite) -> None:
    await service.repo.upsert_anime(anime_of(site, "onepiece"))
    await service.repo.replace_titles("onepiece", "anilist", ["Sirius Chronicles"])


async def test_bare_text_never_starts_an_anime_by_an_alternative_title(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    await seed_alt_title(service, site)
    bare = await clock.drive(service.command("sirius chronicles", "c1", "telegram"))
    assert not bare.handled and service.tracker.session is None  # an AniList synonym is not a command
    own = await clock.drive(service.command("one piece", "c1", "telegram"))
    assert own.handled and own.text.startswith("▶️ Ван Пис")  # the anime's own title still plays bare
    await service.stop()


async def test_a_verb_keeps_the_alternative_titles(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    await seed_alt_title(service, site)
    r = await clock.drive(service.command("смотри sirius chronicles", "c1", "telegram"))
    assert r.handled and r.text.startswith("▶️ Ван Пис")
    await service.stop()


async def test_add_with_an_alternative_title_and_no_marker_is_known_locally(
    service: Service, site: FakeSite
) -> None:
    await seed_alt_title(service, site)
    added = await service.command("добавь sirius chronicles", "c1", "telegram")
    assert added.ok and added.text.startswith("➕ Добавил «Ван Пис»") and site.queue_adds == ["onepiece"]


async def test_unfollow_with_a_verb_keeps_the_alternative_titles(service: Service, site: FakeSite) -> None:
    await seed_alt_title(service, site)
    await service.repo.add_follow("onepiece")
    r = await service.command("не следить за sirius chronicles", "c1", "telegram")
    assert r.ok and await service.repo.list_follows() == []


async def test_the_repo_catalogue_without_alternative_titles(service: Service, site: FakeSite) -> None:
    await seed_alt_title(service, site)
    with_alt = {a.slug: a.aliases for a in await service.repo.list_anime()}
    without = {a.slug: a.aliases for a in await service.repo.list_anime(alt_titles=False)}
    assert "Sirius Chronicles" in with_alt["onepiece"] and "Sirius Chronicles" not in without["onepiece"]


# --- the fake account: no button after any watching ----------------------------------------------------------------------------


async def test_the_fake_site_offers_no_button_after_any_watching(site: FakeSite) -> None:
    naruto = anime_of(site, "naruto")
    first, second = naruto.episodes()[:2]
    site.watched.add(second.id)
    assert await site.add_to_queue("naruto") == "unavailable"
    site.watched.clear()
    site.positions[first.id] = (30, 600)  # a saved position alone is enough
    assert await site.add_to_queue("naruto") == "unavailable"
    site.positions.clear()
    assert await site.add_to_queue("naruto") == "added"
    assert await site.add_to_queue("naruto") == "unavailable"  # now it is in the queue
    film = give_a_film(site, "onepiece")
    site.positions[film.id] = (10, 5400)
    assert await site.add_to_queue("onepiece") == "unavailable"  # a film counts too
    assert site.queue_adds == ["naruto"]


# --- the unmarked path is cheap and cannot add from a household text (review round 2) -------------------------------------


@pytest.fixture
def no_resolver(service: Service) -> list[str]:
    """The unmarked path must never reach the resolver (the only place that writes ``title_alias`` and asks an LLM)."""
    reached: list[str] = []

    async def boom(query: str, **kwargs):
        reached.append(query)
        raise AssertionError(f"the resolver was asked about {query!r}")

    service.resolver.resolve = boom  # type: ignore[method-assign]
    return reached


def searches(site: FakeSite) -> list[tuple[str, object]]:
    return [c for c in site.calls if c[0] == "search"]


def two_hits_for_anything(site: FakeSite) -> None:
    async def search(query: str, *, limit: int = 10):
        site.calls.append(("search", query))
        return site.catalogue[:2]

    site.search = search  # type: ignore[method-assign]


def make_anime(site: FakeSite, slug: str, title: str, base_id: int):
    from custom_components.jutsu_tv.core.models import Anime, Episode, Season

    eps = [
        Episode(anime_slug=slug, number=n, path=f"{slug}/episode-{n}.html", id=base_id + n) for n in (1, 2)
    ]
    anime = Anime(slug, title, "", seasons=[Season(number=None, episodes=eps)])
    site.catalogue.append(anime)
    return anime


async def test_a_household_text_with_an_llm_never_adds_and_never_asks_it(
    service: Service, site: FakeSite
) -> None:
    from custom_components.jutsu_tv.core.matching import normalize
    from custom_components.jutsu_tv.core.resolve import TitleResolver

    asked: list[str] = []

    async def llm(prompt: str) -> str:
        asked.append(prompt)
        return '{"slug": "onepiece"}'  # the old flow would have picked, cached and added this

    service.resolver = TitleResolver(service.repo, service.match, service.cfg.resolver, llm=llm)
    assert service.resolver.llm is llm  # the resolver is armed: any path that reaches it asks the LLM
    two_hits_for_anything(site)
    for _ in range(2):
        r = await service.command("добавь яйца", "c1", "telegram")
        assert not r.handled and r.text == ""
    assert asked == [] and site.queue_adds == []
    assert await service.repo.get_alias(normalize("яйца")) is None  # nothing learned
    assert await service.repo.get_pending("c1", ttl_s=600) is None


async def test_a_household_text_with_two_hits_leaves_no_list_behind(service: Service, site: FakeSite) -> None:
    two_hits_for_anything(site)
    r = await service.command("добавь яйца", "c1", "telegram")
    assert not r.handled and r.text == "" and not r.keyboard
    assert await service.repo.get_pending("c1", ttl_s=600) is None
    after = await service.command("2", "c1", "telegram")  # a following number has nothing to pick
    assert not after.handled and site.queue_adds == []
    added = await service.command("добавь 2", "c1", "telegram")  # nor does «добавь 2»: it is a title
    assert not added.handled and site.queue_adds == []


async def test_a_household_text_costs_exactly_one_site_request(
    service: Service, site: FakeSite, no_resolver: list[str]
) -> None:
    r = await service.command("добавь молоко", "c1", "telegram")
    assert not r.handled and r.text == ""
    assert site.calls == [("search", "молоко")]  # no anime page, no home, no second search
    assert no_resolver == [] and await service.repo.get_pending("c1", ttl_s=600) is None


async def test_one_site_hit_asks_for_a_confirmation_and_stores_nothing(
    service: Service, site: FakeSite, no_resolver: list[str]
) -> None:
    from custom_components.jutsu_tv.core.matching import normalize

    r = await service.command("добавь фрирен", "c1", "telegram")
    assert r.handled and r.ok and r.text == "Добавить «Провожающая в последний путь Фрирен» в «На очереди»?"
    assert datas(r.keyboard) == [["home:a:frieren"]] and r.data["list"]
    assert searches(site) == [("search", "фрирен")] and not any(c[0] == "add_to_queue" for c in site.calls)
    assert site.queue_adds == [] and no_resolver == []
    assert await service.repo.get_pending("c1", ttl_s=600) is None
    assert await service.repo.get_alias(normalize("фрирен")) is None


async def test_unmarked_with_several_hits_is_the_assistants(
    service: Service, site: FakeSite, no_resolver: list[str]
) -> None:
    with_two_one_pieces(site)
    r = await service.command("добавь ван", "c1", "telegram")
    assert not r.handled and r.text == "" and len(searches(site)) == 1 and no_resolver == []
    assert await service.repo.get_pending("c1", ttl_s=600) is None


async def test_unmarked_site_error_costs_one_request_and_is_the_assistants(
    service: Service, site: FakeSite, no_resolver: list[str]
) -> None:
    site.down = True
    r = await service.command("добавь молоко", "c1", "telegram")
    assert not r.handled and len(searches(site)) == 1 and no_resolver == []


async def test_unmarked_known_locally_makes_no_site_request_at_all(
    service: Service, site: FakeSite, no_resolver: list[str]
) -> None:
    await service.repo.upsert_anime(anime_of(site, "naruto"))
    site.calls.clear()
    r = await service.command("добавь наруто", "c1", "telegram")
    assert r.ok and r.text.startswith("➕ Добавил «Наруто»") and no_resolver == []
    assert searches(site) == []


# --- a home word with a marker: only a title the catalogue decides is added ---------------------------------------------


async def test_a_title_with_a_home_word_is_added_when_the_catalogue_decides_it(
    service: Service, site: FakeSite
) -> None:
    for slug, title, base in (
        ("night-owls", "Песнь ночных сов", 880000),
        ("clean-sound", "Чистый звук", 881000),
    ):
        await service.repo.upsert_anime(make_anime(site, slug, title, base))
    site.calls.clear()
    owls = await service.command("добавь песнь ночных сов в очередь", "c1", "telegram")
    assert owls.ok and owls.text == "➕ Добавил «Песнь ночных сов» в «На очереди»: 1 серия."
    sound = await service.command("добавь чистый звук в очередь", "c1", "telegram")
    assert sound.ok and sound.text.startswith("➕ Добавил «Чистый звук»")
    assert (
        site.queue_adds == ["night-owls", "clean-sound"] and searches(site) == []
    )  # decided locally: no network


async def test_a_home_word_with_a_marker_and_no_local_title_is_the_assistants(
    service: Service, site: FakeSite
) -> None:
    from custom_components.jutsu_tv.core.matching import normalize

    await service.repo.upsert_anime(anime_of(site, "frieren"))
    await service.repo.set_alias(
        normalize("песню"), "frieren", "llm"
    )  # a learned alias is not a decision here
    site.calls.clear()
    for text in (
        "поставь песню в очередь",
        "добавь песню в очередь",
        "добавь музыку в мою очередь",
        "поставь музыку в очередь",
        "add song to queue",
    ):
        r = await service.command(text, "c1", "telegram")
        assert not r.handled and r.text == "", text
    assert site.calls == [] and site.queue_adds == []  # no network at all


async def test_the_home_word_text_with_a_room_and_no_marker_never_reaches_the_service(
    service: Service, site: FakeSite
) -> None:
    for text in ("добавь свет в спальне", "добавь фрирен в гостиной", "добавь громкость"):
        assert not (await service.command(text, "c1", "telegram")).handled
    assert site.calls == []


# --- markers: anime-specific or generic ------------------------------------------------------------------------------------


async def test_a_specific_marker_still_says_not_found_and_a_generic_one_stays_quiet(
    service: Service, site: FakeSite
) -> None:
    specific = await service.command("добавь ххх в «На очереди»", "c1", "telegram")
    assert specific.handled and not specific.ok and specific.text == t("error.not_found", query="ххх")
    generic = await service.command("добавь ххх в очередь", "c1", "telegram")
    assert not generic.handled
    chore = await service.command("поставь стирку в очередь", "c1", "telegram")
    assert not chore.handled and chore.text == ""


async def test_a_view_list_marker_adds_the_clean_title(service: Service, site: FakeSite) -> None:
    for text in ("добавь наруто в мой список просмотра", "добавь наруто в список просмотра"):
        site.queue_adds.clear()
        site.home_page = Home()
        service._home_at = None
        r = await service.command(text, "c1", "telegram")
        assert r.ok and r.text == t("queue_add.added", title="Наруто", episode="1 серия"), text
        assert site.queue_adds == ["naruto"]


# --- «давай 2» after a «Что именно добавить?» list adds --------------------------------------------------------------------


async def test_other_verbs_follow_the_kind_of_the_add_list(service: Service, site: FakeSite) -> None:
    with_two_one_pieces(site)
    for text in ("давай 2", "покажи 2", "поставь 2", "2"):
        site.queue_adds.clear()
        site.home_page = Home()
        service._home_at = None
        await service.queue_add("ван", "c1")  # the list made for «добавь»
        r = await service.command(text, "c1", "telegram")
        assert r.ok and r.text.startswith("➕ Добавил «Ван Пис: фильмы»"), text
        assert site.queue_adds == ["onepiece-film"] and service.tracker.session is None, text


# --- round 3: a generic marker only asks, a specific one runs the full resolver, the unmarked path writes only the hit it asks about


def site_hits(site: FakeSite, animes: list) -> None:
    """The site's quick search answers ``animes`` whatever is typed (the reviewer's substring hits)."""

    async def search(query: str, *, limit: int = 10):
        site.calls.append(("search", query))
        return list(animes)

    site.search = search  # type: ignore[method-assign]


async def catalogue_slugs(service: Service) -> list[str]:
    return sorted(a.slug for a in await service.repo.list_anime())


async def test_a_specific_marker_ignores_home_words_and_runs_the_full_resolver(
    service: Service, site: FakeSite
) -> None:
    make_anime(site, "clean-sound", "Чистый звук", 881000)  # on the site, not in the local catalogue
    make_anime(site, "night-owls", "Песнь ночных сов", 880000)
    assert await service.repo.list_anime() == []
    r = await service.command("добавь аниме чистый звук", "c1", "telegram")
    assert r.ok and r.text == "➕ Добавил «Чистый звук» в «На очереди»: 1 серия."
    assert ("search", "чистый звук") in site.calls and site.queue_adds == ["clean-sound"]
    for text in ("добавь песнь ночных сов в «На очереди»", "добавь песнь ночных сов в мои аниме"):
        site.queue_adds.clear()
        site.home_page = Home()
        service._home_at = None
        again = await service.command(text, "c1", "telegram")
        assert again.ok and site.queue_adds == ["night-owls"], text


async def test_a_specific_marker_with_a_home_word_still_gets_the_numbered_list_and_not_found(
    service: Service, site: FakeSite
) -> None:
    make_anime(site, "sound-a", "Звук тишины", 882000)
    make_anime(site, "sound-b", "Звук сердца", 883000)
    listing = await service.command("добавь аниме звук", "c1", "telegram")
    assert listing.text.startswith("Что именно добавить? 1. Звук") and "напиши номер" in listing.text
    kind, items = await service.repo.get_pending("c1", ttl_s=600)
    assert kind == "queue_add" and len(items) == 2
    picked = await service.command("2", "c1", "telegram")
    assert picked.ok and picked.text.startswith("➕ Добавил") and len(site.queue_adds) == 1
    nothing = await service.command("добавь аниме песнь ххх", "c1", "telegram")
    assert nothing.handled and not nothing.ok and nothing.text == t("error.not_found", query="песнь ххх")


@pytest.mark.parametrize("text", ["запиши маму в очередь", "добавь маму в очередь", "в очередь мама"])
async def test_a_generic_marker_with_one_site_hit_asks_instead_of_adding(
    service: Service, site: FakeSite, no_resolver: list[str], text: str
) -> None:
    adashima = make_anime(site, "adashima", "Адачи и Шимамура", 400000)
    site_hits(site, [adashima])
    r = await service.command(text, "c1", "telegram")
    assert r.handled and r.text == "Добавить «Адачи и Шимамура» в «На очереди»?"
    assert datas(r.keyboard) == [["home:a:adashima"]] and r.data["list"]
    assert site.queue_adds == [] and no_resolver == [] and not any(c[0] == "add_to_queue" for c in site.calls)
    assert await service.repo.get_pending("c1", ttl_s=600) is None
    pressed = await service.callback("home:a:adashima", "c1", 4)  # only a click adds
    assert pressed.ok and site.queue_adds == ["adashima"]


async def test_a_generic_marker_with_several_hits_offers_buttons_and_stores_nothing(
    service: Service, site: FakeSite, no_resolver: list[str]
) -> None:
    films = [
        make_anime(site, "op-film", "Ван Пис: фильм", 410000),
        make_anime(site, "nar-film", "Наруто: фильм", 420000),
    ]
    site_hits(site, films)
    r = await service.command("добавь фильм в очередь", "c1", "telegram")
    assert r.handled and r.text == t("queue_add.which_buttons") and "номер" not in r.text
    assert texts(r.keyboard) == [["➕ Ван Пис: фильм"], ["➕ Наруто: фильм"]]
    assert datas(r.keyboard) == [["home:a:op-film"], ["home:a:nar-film"]]
    assert (
        await service.repo.get_pending("c1", ttl_s=600) is None
    )  # nothing stored: a bare number has nothing to pick
    after = await service.command("2", "c1", "telegram")
    assert not after.handled and site.queue_adds == [] and no_resolver == []
    assert (await service.command("добавь 2", "c1", "telegram")).handled is False
    button = await service.callback("home:a:nar-film", "c1", 5)
    assert button.ok and site.queue_adds == ["nar-film"]
    assert await catalogue_slugs(service) == [
        "nar-film"
    ]  # no row for the hits nobody chose (the added one is not ours to list)


async def test_a_generic_marker_known_locally_adds_at_once(
    service: Service, site: FakeSite, no_resolver: list[str]
) -> None:
    from custom_components.jutsu_tv.core.matching import normalize

    await service.repo.upsert_anime(anime_of(site, "naruto"))
    await service.repo.upsert_anime(anime_of(site, "frieren"))
    await service.repo.replace_titles("naruto", "anilist", ["Narutimate Hero Chronicles"])
    await service.repo.set_alias(normalize("эльфийка волшебница"), "frieren", "llm")
    site.calls.clear()
    for text, slug in (
        ("добавь наруто в очередь", "naruto"),
        ("добавь narutimate hero chronicles в очередь", "naruto"),
        ("добавь эльфийка волшебница в очередь", "frieren"),
    ):
        site.queue_adds.clear()
        site.home_page = Home()
        service._home_at = None
        r = await service.command(text, "c1", "telegram")
        assert r.ok and r.text.startswith("➕ Добавил"), text
        assert site.queue_adds == [slug], text
    assert searches(site) == [] and no_resolver == []


async def test_a_generic_marker_never_asks_the_llm_and_learns_nothing(
    service: Service, site: FakeSite
) -> None:
    from custom_components.jutsu_tv.core.matching import normalize
    from custom_components.jutsu_tv.core.resolve import TitleResolver

    asked: list[str] = []

    async def llm(prompt: str) -> str:
        asked.append(prompt)
        return '{"slug": "onepiece"}'

    service.resolver = TitleResolver(service.repo, service.match, service.cfg.resolver, llm=llm)
    assert service.resolver.llm is llm
    site_hits(site, site.catalogue[:2])
    for _ in range(2):
        r = await service.command("запиши маму в очередь", "c1", "telegram")
        assert r.handled and r.text == t("queue_add.which_buttons")
    assert asked == [] and site.queue_adds == []
    assert await service.repo.get_alias(normalize("маму")) is None
    assert await service.repo.get_pending("c1", ttl_s=600) is None


async def test_a_generic_marker_with_nothing_found_or_an_error_is_the_assistants(
    service: Service, site: FakeSite
) -> None:
    for text in ("запиши меня в очередь к врачу", "поставь стирку в очередь", "добавь ххх в очередь"):
        r = await service.command(text, "c1", "telegram")
        assert not r.handled and r.text == "", text
    site.down = True
    down = await service.command("добавь наруто в очередь", "c1", "telegram")
    assert not down.handled and service.last_error
    from custom_components.jutsu_tv.core.site import LoginExpired

    async def expired(query: str, *, limit: int = 10):
        raise LoginExpired("dle_login_hash empty")

    site.down = False
    site.search = expired  # type: ignore[method-assign]
    said = await service.command("добавь наруто в очередь", "c1", "telegram")
    assert said.handled and not said.ok and said.text == t("login.expired")


async def test_a_generic_marker_asks_anilist_through_the_translator_when_the_site_has_nothing(
    service: Service, site: FakeSite, no_resolver: list[str]
) -> None:
    translated: list[str] = []

    async def alt(query: str):
        translated.append(query)
        return [anime_of(site, "frieren")]

    service.alt_search = alt  # type: ignore[assignment]
    r = await service.command("добавь sousou no frieren в очередь", "c1", "telegram")
    assert r.handled and r.text == "Добавить «Провожающая в последний путь Фрирен» в «На очереди»?"
    assert translated == ["sousou no frieren"] and searches(site) == [("search", "sousou no frieren")]
    assert site.queue_adds == [] and no_resolver == []


async def test_the_unmarked_path_never_asks_anilist(
    service: Service, site: FakeSite, no_resolver: list[str]
) -> None:
    translated: list[str] = []

    async def alt(query: str):
        translated.append(query)
        return [anime_of(site, "frieren")]

    service.alt_search = alt  # type: ignore[assignment]
    r = await service.command("добавь sousou no frieren", "c1", "telegram")
    assert not r.handled and translated == [] and no_resolver == []
    assert searches(site) == [("search", "sousou no frieren")] and await catalogue_slugs(service) == []


async def test_home_words_with_only_a_generic_marker_stay_local(service: Service, site: FakeSite) -> None:
    make_anime(site, "clean-sound", "Чистый звук", 881000)  # on the site only
    site.calls.clear()
    r = await service.command("добавь чистый звук в очередь", "c1", "telegram")
    assert not r.handled and site.calls == []  # the tip: «добавь аниме чистый звук» runs the full resolver


async def test_the_unmarked_path_writes_only_the_hit_it_asks_about(
    service: Service, site: FakeSite, no_resolver: list[str]
) -> None:
    rice = [make_anime(site, "ra1", "Аристократ рис", 300000), make_anime(site, "ra2", "Пристанище", 310000)]
    site_hits(site, rice)
    r = await service.command("добавь рис", "c1", "telegram")
    assert not r.handled and r.text == ""
    assert await catalogue_slugs(service) == []  # two hits, an answer of Reply(False): nothing written
    site_hits(site, [])
    assert not (await service.command("добавь рис", "c1", "telegram")).handled
    assert await catalogue_slugs(service) == []
    site_hits(site, rice[:1])  # exactly one hit: it gets the confirmation, and only it is stored
    asked = await service.command("добавь рис", "c1", "telegram")
    assert asked.handled and asked.text == "Добавить «Аристократ рис» в «На очереди»?"
    assert await catalogue_slugs(service) == ["ra1"] and no_resolver == []


async def test_the_unmarked_path_stores_nothing_when_the_site_fails(service: Service, site: FakeSite) -> None:
    site.down = True
    assert not (await service.command("добавь рис", "c1", "telegram")).handled
    assert await catalogue_slugs(service) == []


async def test_the_resolvers_site_search_still_keeps_every_hit(service: Service, site: FakeSite) -> None:
    hits = await service._site_hits("ван")
    assert [a.slug for a in hits] == ["onepiece"] and await catalogue_slugs(service) == []  # read only
    kept = await service._site_candidates("ван")
    assert [a.slug for a in kept] == ["onepiece"] and await catalogue_slugs(service) == ["onepiece"]


async def test_voice_sends_the_generic_buttons_to_telegram(
    service: Service, site: FakeSite, notifier: FakeNotifier
) -> None:
    films = [
        make_anime(site, "op-film", "Ван Пис: фильм", 410000),
        make_anime(site, "nar-film", "Наруто: фильм", 420000),
    ]
    site_hits(site, films)
    r = await service.command("добавь фильм в очередь", "c1", "voice")
    assert r.text == t("voice.list_sent") and notifier.sent == [t("queue_add.which_buttons")]
    assert datas(notifier.keyboards[0]) == [["home:a:op-film"], ["home:a:nar-film"]]


# --- «<title> в очередь» queues and never plays; a bare text plays only when it is nothing but the name ------


@pytest.mark.parametrize(
    "text", ["наруто в очередь", "Наруто В очередь", "добаь наруто в очередь", "давай наруто в очередь"]
)
async def test_a_closing_queue_phrase_queues_and_never_plays(
    service: Service, site: FakeSite, text: str
) -> None:
    await service.repo.upsert_anime(anime_of(site, "naruto"))
    r = await service.command(text, "c1", "telegram")
    assert r.ok and r.text == t("queue_add.added", title="Наруто", episode="1 серия"), text
    assert site.queue_adds == ["naruto"]
    assert service.tracker.session is None


LONG_TITLE = "Благоухающий цветок расцветает с достоинством"


async def test_bare_text_with_words_of_its_own_never_starts_the_tv(service: Service) -> None:
    await service.repo.upsert_anime(Anime(slug="kaoru-wa-rin", title_ru=LONG_TITLE, title_en="Kaoru Hana"))
    for text in (f"{LONG_TITLE} это про что", f"что такое {LONG_TITLE}"):
        # the whole-string match alone says «that anime» (0.90 / 0.91): the long title drowns the foreign words
        assert (await service._resolve_local(text, alt_titles=False)).slug == "kaoru-wa-rin"
        r = await service.command(text, "c1", "telegram")
        assert not r.handled and r.text == "", text  # the AI assistant's
    assert service.tracker.session is None


HINT = "Что добавить? Например: добавь Фрирен"


# «Наруто» is not in the local catalogue yet: the AI assistant gets it and asks «включить в гостиной или в спальне или
# добавить в очередь?». The service takes the short answers, so they mean that title
@pytest.mark.parametrize(
    "answer",
    ["В очередь", "очередь", "добавь", "Добавить", "добавить в очередь на jut.su", "в очередь пожалуйста"],
)
async def test_a_lone_queue_answer_adds_the_bare_title_right_before_it(
    service: Service, site: FakeSite, answer: str
) -> None:
    assert not (await service.command("наруто", "c1", "telegram")).handled
    r = await service.command(answer, "c1", "telegram")
    assert r.ok and r.text == t("queue_add.added", title="Наруто", episode="1 серия"), answer
    assert site.queue_adds == ["naruto"] and service.tracker.session is None
    # used up: the next lone phrase has nothing to answer
    assert (await service.command("в очередь", "c1", "telegram")).text == HINT


@pytest.mark.parametrize(
    ("answer", "target"),
    [
        ("включи", "living_room"),
        ("Смотреть", "living_room"),
        ("в спальне", "bedroom"),
        ("на телевизоре в гостиной", "living_room"),
        ("включи в спальне", "bedroom"),
    ],
)
async def test_a_lone_play_answer_plays_the_bare_title_right_before_it(
    service: Service, site: FakeSite, clock: FakeClock, answer: str, target: str
) -> None:
    assert not (await service.command("наруто", "c1", "telegram")).handled
    r = await clock.drive(service.command(answer, "c1", "telegram"))
    assert r.ok and r.text.startswith("▶️ Наруто, 1 серия"), (answer, r.text)
    assert service.tracker.session.episode.anime_slug == "naruto" and service._current_target() == target
    assert site.queue_adds == []
    await service.stop()


async def test_play_words_keep_their_usual_meaning_when_the_bare_text_was_no_title(
    service: Service, clock: FakeClock
) -> None:
    usual = await clock.drive(service.command("включи", "c2", "telegram"))  # nothing was said before it
    for answer in ("включи", "в спальне"):
        assert not (await service.command("привет как дела", "c1", "telegram")).handled
        r = await clock.drive(service.command(answer, "c1", "telegram"))
        assert service.tracker.session is None or service.tracker.session.episode.anime_slug != "naruto"
        assert "Не нашёл" not in r.text, (answer, r.text)
    assert (await clock.drive(service.command("включи", "c1", "telegram"))).text == usual.text


async def test_continue_words_are_never_an_answer(service: Service, clock: FakeClock) -> None:
    usual = await clock.drive(service.command("продолжи", "c2", "telegram"))
    await service.command("наруто", "c1", "telegram")
    r = await clock.drive(service.command("продолжи", "c1", "telegram"))
    assert (
        r.text == usual.text and service.tracker.session is None
    )  # «продолжи» = the last episode, never that title


async def test_the_bare_title_is_kept_for_the_very_next_message_of_that_chat_only(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    await service.command("наруто", "c1", "telegram")
    assert (await service.command("в очередь", "c2", "telegram")).text == HINT  # another chat
    await service.command("помощь", "c1", "telegram")  # anything in between drops it
    assert (await service.command("в очередь", "c1", "telegram")).text == HINT
    await service.command("наруто", "c1", "telegram")
    clock.advance(BARE_TEXT_TTL_S + 1)
    assert (await service.command("добавь", "c1", "telegram")).text == HINT  # too old
    assert site.queue_adds == []
    await service.command("наруто", "c1", "telegram")
    await service.command("статус", "", "voice")  # the AI assistant's own tool call is not that chat
    r = await service.command("добавь", "c1", "telegram")
    assert r.text == t("queue_add.added", title="Наруто", episode="1 серия") and site.queue_adds == ["naruto"]
