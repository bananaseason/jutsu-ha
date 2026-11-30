"""The anime panel (custom_components/jutsu_tv/frontend/jutsu-tv-panel.js) loads in Chromium without errors and
drives Home Assistant through the integration's own services.

Headless Playwright on `panel/dev/index.html` with the fake `hass` (panel/dev/fake_hass.js); the network outside
127.0.0.1 is blocked, so the posters fall back to their placeholders and the test runs offline. Skipped when
Playwright's Chromium is not installed (`uv run playwright install chromium`).
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from custom_components.jutsu_tv.core import browse

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "panel" / "dev"))

sync_api = pytest.importorskip("playwright.sync_api")

from screenshot import page_errors, serve

P = "jutsu-tv-panel >> "
ENTRY = {
    "config_entry_id": "fake-entry"
}  # every `jutsu_tv.*` call names the config entry of the panel's config


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001 - no browser binary on this machine
            pytest.skip(f"Playwright Chromium is not installed: {exc}")
        yield b
        b.close()


@pytest.fixture(scope="module")
def base() -> Iterator[str]:
    with serve() as url:
        yield url


def open_panel(
    browser: Any, base: str, *, query: str = "", viewport: dict | None = None
) -> tuple[Any, Any, list]:
    ctx = browser.new_context(viewport=viewport or {"width": 390, "height": 844})
    page = ctx.new_page()
    page.route(
        "**/*", lambda route: route.continue_() if route.request.url.startswith(base) else route.abort()
    )
    errors = page_errors(page)
    page.goto(f"{base}/panel/dev/index.html{query}")
    page.wait_for_selector(P + "section[data-row='queue'] .tile")
    return ctx, page, errors


def calls(page: Any) -> list[list[Any]]:
    return page.evaluate("() => window.__hass().__calls")


def wait_call(page: Any, domain: str, service: str) -> dict[str, Any]:
    page.wait_for_function(
        "([d, s]) => window.__hass().__calls.some(c => c[0] === d && c[1] === s)",
        arg=[domain, service],
        timeout=5000,
    )
    return [c for c in calls(page) if c[0] == domain and c[1] == service][-1][2]


def test_panel_renders_without_errors(browser, base):
    ctx, page, errors = open_panel(browser, base)
    try:
        assert page.locator(P + ".tab").all_inner_texts() == ["Главная", "Каталог", "Настройки"]
        assert page.locator(P + ".search input").get_attribute("placeholder") == "Поиск аниме"
        assert page.locator(P + "section[data-row='queue'] .tile").count() == 8
        assert page.locator(P + "section[data-row='queue'] .label").inner_text() == "На очереди"
        for row in ("new", "foryou", "recs", "recent", "following", "library"):
            assert page.locator(P + f"section[data-row='{row}']").is_visible(), row
        assert (
            page.locator(P + "section[data-row='library'] .tile").count() == 0
        )  # «В библиотеке» starts folded
        assert page.locator(P + ".player .pl-title").inner_text() == "Ван Пис"
        assert page.locator(P + ".player input.seek").is_enabled()
        width = page.evaluate("() => document.documentElement.scrollWidth")
        assert width <= 390, "horizontal page scroll"
        assert errors == []
    finally:
        ctx.close()


def test_tap_opens_details_and_continue_plays_that_episode(browser, base):
    ctx, page, errors = open_panel(browser, base)
    try:
        page.locator(P + "section[data-row='queue'] .tile").first.click()
        opened = wait_call(page, "jutsu_tv", "select_anime")
        assert opened == {**ENTRY, "slug": "oneepiece", "episode_path": "oneepiece/episode-1177.html"}
        assert "anime=oneepiece" in page.url
        page.wait_for_selector(P + ".sheet .d-facts")
        assert page.locator(P + ".sheet h2").inner_text() == "Ван Пис"
        assert "Онгоинг" in page.locator(P + ".sheet .d-facts").inner_text()
        page.locator(P + "[data-act='d-continue']").click()
        played = wait_call(page, "jutsu_tv", "play")
        assert played == {**ENTRY, "episode_path": "oneepiece/episode-1177.html", "target": "living_room"}
        page.locator(P + "[data-act='d-eps']").click()
        page.locator(P + ".ep.c").click()  # the current episode chip plays exactly that episode
        assert set(wait_call(page, "jutsu_tv", "play")) == {"config_entry_id", "episode_id", "target"}
        page.locator(P + ".sheet .x").click()
        page.wait_for_function("() => !location.search.includes('anime=')")
        page.wait_for_function(
            "() => window.__hass().__calls.some(c => c[1] === 'select_anime' && c[2].slug === '')"
        )
        assert calls(page)[-1][:2] == ["jutsu_tv", "select_anime"]
        assert calls(page)[-1][2] == {**ENTRY, "slug": ""}
        assert errors == []
    finally:
        ctx.close()


def test_long_press_plays_at_once(browser, base):
    ctx, page, errors = open_panel(browser, base)
    try:
        tile = page.locator(P + "section[data-row='recs'] .tile").first
        tile.scroll_into_view_if_needed()
        box = tile.bounding_box()
        page.mouse.move(box["x"] + 30, box["y"] + 30)
        page.mouse.down()
        page.wait_for_timeout(750)
        page.mouse.up()
        played = wait_call(page, "jutsu_tv", "play")
        assert played == {**ENTRY, "anime": "re-zerou-kara", "target": "living_room"}
        assert not [c for c in calls(page) if c[1] == "select_anime"]  # the release is not a tap
        assert errors == []
    finally:
        ctx.close()


def test_player_bar_controls_and_seek(browser, base):
    ctx, page, errors = open_panel(browser, base)
    try:
        page.locator(P + "[data-act='pl-toggle']").click()
        assert wait_call(page, "media_player", "media_pause") == {"entity_id": "media_player.jutsu_tv"}
        page.locator(P + "[data-act='pl-next']").click()
        assert wait_call(page, "media_player", "media_next_track") == {"entity_id": "media_player.jutsu_tv"}
        page.locator(P + "[data-act='pl-prev']").click()
        wait_call(page, "media_player", "media_previous_track")
        page.locator(P + ".player input.seek").evaluate(
            "el => { el.value = 600; el.dispatchEvent(new Event('input')); el.dispatchEvent(new Event('change')); }"
        )
        assert wait_call(page, "media_player", "media_seek") == {
            "entity_id": "media_player.jutsu_tv",
            "seek_position": 600,
        }
        page.locator(P + "[data-act='tv-menu']").first.click()
        assert page.locator(P + ".pop button").all_inner_texts() == [
            "Гостиная",
            "Спальня",
        ]  # from `config.targets`
        page.locator(P + ".pop [data-tv='bedroom']").click()
        assert wait_call(page, "select", "select_option") == {
            "entity_id": "select.jutsu_tv_default_tv",
            "option": "Спальня",
        }
        assert wait_call(page, "jutsu_tv", "switch_target") == {**ENTRY, "target": "bedroom"}
        page.locator(P + "[data-act='pl-stop']").click()
        wait_call(page, "media_player", "media_stop")
        assert errors == []
    finally:
        ctx.close()


def test_a_start_is_shown_at_once_and_a_failed_one_says_why(browser, base):
    """HA cannot see the TV: the start takes a while and fails. The bar must show it at once (a spinner in place of
    ▶), refuse repeated presses, and say why it failed instead of staying on «Продолжить ▶» without a word."""
    ctx, page, errors = open_panel(browser, base, query="?player=idle&start=tv_off")
    try:
        bar = page.locator(P + ".player")
        assert "Продолжить" in bar.inner_text()
        text, spinner, play_button, toast = page.evaluate(
            """async () => {
              const r = document.querySelector('jutsu-tv-panel').shadowRoot;
              r.querySelector("[data-act='pl-resume']").click();
              await new Promise((f) => setTimeout(f, 80));  // well before the service's first word (300 ms)
              return [r.querySelector('.player').innerText, !!r.querySelector('.player .pl-busy'),
                      !!r.querySelector("[data-act='pl-resume']"), r.querySelector('.toast.show').innerText];
            }"""
        )
        assert "Запускаю…" in text and spinner and not play_button  # at once: a spinner in place of ▶
        assert "Запускаю «Ван Пис»" in toast
        # ▶ starts the anime the bar shows (the service's «продолжи» may mean another one) …
        # … with `jutsu_tv.play` and no `return_response`: the service answers at once and works in the
        # background, so a phone app put aside for a moment loses nothing
        assert wait_call(page, "jutsu_tv", "play") == {**ENTRY, "anime": "oneepiece", "target": "living_room"}

        page.wait_for_function(  # the service's own word replaces the local one
            "() => document.querySelector('jutsu-tv-panel').shadowRoot.querySelector('.player').innerText"
            ".includes('Включаю телевизор…')"
        )
        assert "7 серия" in bar.inner_text()
        page.evaluate(  # more presses for the same anime while it starts: refused, nothing is queued
            "() => { const p = document.querySelector('jutsu-tv-panel');"
            " p._play({ anime: 'oneepiece' }, 'Ван Пис'); p._play({ anime: 'oneepiece' }, 'Ван Пис'); }"
        )
        assert "Уже запускаю «Ван Пис»" in page.locator(P + ".toast.show").inner_text()
        assert len([c for c in calls(page) if c[1] == "play"]) == 1

        page.wait_for_selector(P + ".player .pl-err", timeout=6000)  # it gave up: the reason, in the bar …
        said = "Не запустилось. Телевизор не отозвался: Home Assistant не видит его включённым"
        assert page.locator(P + ".player .pl-err").inner_text() == said and "7 серия" in bar.inner_text()
        assert page.locator(P + ".toast.show.err").inner_text() == said  # … and as a toast
        page.locator(P + "[data-act='pl-resume']").click()  # ▶ tries that episode again
        page.wait_for_function("() => window.__hass().__calls.filter(c => c[1] === 'play').length === 2")
        again = [c for c in calls(page) if c[1] == "play"][-1][2]
        assert again == {**ENTRY, "episode_id": 7, "target": "living_room"}
        assert errors == []
    finally:
        ctx.close()


def test_a_start_in_the_tv_app_is_shown_as_such(browser, base):
    """An LG with the Jutsu app: the service hands the episode to the app, which plays and keeps the progress itself.
    The bar says so (no spinner, no error, no ▶ that would restart it) and the press is answered."""
    ctx, page, errors = open_panel(browser, base, query="?player=idle&start=app")
    try:
        page.locator(P + "[data-act='pl-resume']").click()
        wait_call(page, "jutsu_tv", "play")
        page.wait_for_function(
            "() => document.querySelector('jutsu-tv-panel').shadowRoot.querySelector('.player').innerText"
            ".includes('В приложении Jutsu на телевизоре')"
        )
        bar = page.locator(P + ".player")
        assert "7 серия" in bar.inner_text() and "Ван Пис" in bar.inner_text()
        assert page.locator(P + ".player .pl-busy").count() == 0
        assert page.locator(P + ".player .pl-err").count() == 0
        assert page.locator(P + ".player [data-act='pl-resume']").count() == 0
        assert page.evaluate("() => document.querySelector('jutsu-tv-panel')._pendingStart") is None
        page.wait_for_timeout(300)
        assert page.locator(P + ".toast.show.err").count() == 0
        # the app says what it plays: the bar follows it (progress) but offers no buttons that could not drive it
        page.wait_for_selector(P + ".player input.seek", timeout=3000)
        assert "В приложении Jutsu на телевизоре" in bar.inner_text() and "7 серия" in bar.inner_text()
        for act in ("pl-toggle", "pl-stop", "pl-next", "pl-prev"):
            assert page.locator(P + f".player [data-act='{act}']").count() == 0
        assert page.locator(P + ".player input.seek").is_disabled()
        assert errors == []
    finally:
        ctx.close()


def test_a_refused_start_and_a_start_nobody_answers(browser, base):
    """The panel does not wait for the service, so what became of a press comes from the sensor alone: a refusal
    (the site is down) is shown like any failed start; a press nothing answers ends with a word, not in silence."""
    ctx, page, errors = open_panel(browser, base, query="?player=idle&start=refused")
    try:
        page.locator(P + "[data-act='pl-resume']").click()
        page.wait_for_selector(P + ".player .pl-err", timeout=3000)
        said = "Не запустилось. jut.su не отвечает. Попробуй позже."
        assert page.locator(P + ".player .pl-err").inner_text() == said
        assert page.locator(P + ".toast.show.err").inner_text() == said
        assert page.locator(P + ".player .pl-busy").count() == 0
        assert errors == []
    finally:
        ctx.close()
    ctx, page, errors = open_panel(browser, base, query="?player=idle&start=silent")
    try:
        page.evaluate("() => { document.querySelector('jutsu-tv-panel')._pendingMs = 600; }")
        page.locator(P + "[data-act='pl-resume']").click()
        page.wait_for_selector(P + ".player .pl-busy", timeout=1000)
        page.wait_for_selector(P + ".toast.show.err", timeout=3000)
        assert page.locator(P + ".toast.show.err").inner_text() == "Запуск не начался: Jutsu TV не отвечает"
        assert page.locator(P + ".player .pl-busy").count() == 0  # the bar is back on «Продолжить ▶»
        assert page.locator(P + "[data-act='pl-resume']").count() == 1
        assert errors == []
    finally:
        ctx.close()


def test_search_calls_the_service_and_shows_results(browser, base):
    ctx, page, errors = open_panel(browser, base)
    try:
        page.locator(P + "[data-act='search-open']").click()
        page.locator(P + ".search input").fill("ван")
        assert wait_call(page, "jutsu_tv", "search") == {**ENTRY, "query": "ван"}
        page.wait_for_selector(P + "section[data-row='found'] .tile:not(.skeleton)")
        assert page.locator(P + "section[data-row='found'] .tile").count() >= 2
        assert errors == []
    finally:
        ctx.close()


def test_catalog_chips_and_settings(browser, base):
    ctx, page, errors = open_panel(browser, base, viewport={"width": 1440, "height": 900})
    try:
        page.locator(P + ".tab[data-tab='catalog']").click()
        assert "/jutsu-tv/catalog" in page.url
        first = wait_call(page, "jutsu_tv", "browse_catalog")  # nothing chosen yet: the top rated, at once
        assert first == {**ENTRY, "query": "sort=rating"}
        page.wait_for_selector(P + ".cat-results .tile:not(.skeleton)")
        page.locator(P + ".chip[data-kind='genre'][data-key='action']").click()
        page.wait_for_function(
            "() => window.__hass().__calls.some(c => c[2] && c[2].query === 'genre=action')", timeout=5000
        )
        page.wait_for_selector(P + ".chip.on[data-key='action']")
        page.locator(P + ".tab[data-tab='settings']").click()
        page.locator(P + "[data-act='autoplay']").click()
        assert wait_call(page, "switch", "toggle") == {"entity_id": "switch.jutsu_tv_autoplay"}
        page.locator(P + "[data-act='quality'][data-q='720']").click()
        assert wait_call(page, "jutsu_tv", "set_quality") == {**ENTRY, "quality": 720}
        assert errors == []
    finally:
        ctx.close()


def test_skip_switches_in_settings(browser, base):
    """«Пропускать опенинги / эндинги»: two switches right under «Автовоспроизведение», both off, each toggles its switch entity."""
    ctx, page, errors = open_panel(browser, base)
    try:
        page.locator(P + ".tab[data-tab='settings']").click()
        page.wait_for_selector(P + "[data-act='skip-opening']")
        acts = page.locator(P + "[data-card='playback'] button.switch").evaluate_all(
            "els => els.map(e => e.dataset.act)"
        )
        assert acts == ["autoplay", "skip-opening", "skip-ending"]
        card = page.locator(P + "[data-card='playback']").inner_text()
        assert "Пропускать опенинги" in card and "Сразу к серии, если на jut.su есть таймкоды" in card
        assert (
            "Пропускать эндинги" in card and "Серия засчитывается сразу, дальше — следующая или стоп" in card
        )
        opening, ending = (
            page.locator(P + "[data-act='skip-opening']"),
            page.locator(P + "[data-act='skip-ending']"),
        )
        assert (
            opening.get_attribute("aria-checked") == "false"
            and ending.get_attribute("aria-checked") == "false"
        )
        opening.click()
        assert wait_call(page, "switch", "toggle") == {"entity_id": "switch.jutsu_tv_skip_openings"}
        page.wait_for_function(  # the fake HA flips the switch and the row follows its state
            "() => document.querySelector('jutsu-tv-panel').shadowRoot"
            ".querySelector(\"[data-act='skip-opening']\").getAttribute('aria-checked') === 'true'"
        )
        assert ending.get_attribute("aria-checked") == "false"
        ending.click()
        page.wait_for_function(
            "() => window.__hass().__calls.some(c => c[2] && c[2].entity_id === 'switch.jutsu_tv_skip_endings')"
        )
        assert errors == []
    finally:
        ctx.close()


def test_settings_account_is_a_link_to_the_integration_and_buttons_press_entities(browser, base):
    """No credential fields in the panel: «Исправить вход» opens the integration's page in Home Assistant; the library
    buttons press the integration's button entities."""
    ctx, page, errors = open_panel(browser, base)
    try:
        page.locator(P + ".tab[data-tab='settings']").click()
        link = page.locator(P + "[data-card='account'] a[data-act='signin']")
        link.wait_for()
        assert link.inner_text() == "Исправить вход"
        assert link.get_attribute("href") == "/config/integrations/integration/jutsu_tv"
        assert page.locator(P + "input[type='password']").count() == 0
        assert "Вход на jut.su выполнен" in page.locator(P + "[data-card='account']").inner_text()
        page.locator(P + "[data-act='relogin']").click()
        assert wait_call(page, "button", "press") == {"entity_id": "button.jutsu_tv_refresh_sign_in"}
        page.locator(P + "[data-act='sync']").click()
        page.wait_for_function(
            "() => window.__hass().__calls.some(c => c[2].entity_id === 'button.jutsu_tv_sync_library')"
        )
        assert [c[2]["entity_id"] for c in calls(page) if c[0] == "button"] == [
            "button.jutsu_tv_refresh_sign_in",
            "button.jutsu_tv_sync_library",
        ]
        assert errors == []
    finally:
        ctx.close()


def test_follow_wish_and_continue_use_the_services(browser, base):
    ctx, page, errors = open_panel(browser, base)
    try:
        page.locator(P + "section[data-row='foryou'] .wish input").fill("исекай")
        assert wait_call(page, "jutsu_tv", "recommend") == {**ENTRY, "text": "исекай"}
        page.locator(P + "section[data-row='queue'] .tile").first.click()
        page.wait_for_selector(P + ".sheet [data-act='d-follow']")
        page.locator(P + "[data-act='d-follow']").click()
        assert wait_call(page, "jutsu_tv", "unfollow") == {
            **ENTRY,
            "anime": "oneepiece",
        }  # it is followed in the fake
        page.locator(P + ".sheet .x").click()
        page.wait_for_selector(P + ".sheet", state="detached")
        page.locator(P + "[data-act='pl-toggle']").click()  # pause …
        wait_call(page, "media_player", "media_pause")
        page.wait_for_selector(P + "[data-act='pl-toggle'][aria-label='Играть']")
        page.locator(P + "[data-act='pl-toggle']").click()  # … and ▶ continues on the TV in use
        assert wait_call(page, "jutsu_tv", "continue") == {**ENTRY, "target": "living_room"}
        assert errors == []
    finally:
        ctx.close()


def test_english_texts_follow_the_config_language(browser, base):
    ctx, page, errors = open_panel(browser, base, query="?lang=en")
    try:
        assert page.locator(P + ".tab").all_inner_texts() == ["Home", "Catalog", "Settings"]
        assert page.locator(P + "section[data-row='queue'] .label").inner_text() == "Up next"
        page.locator(P + ".tab[data-tab='settings']").click()
        assert page.locator(P + "[data-act='signin']").inner_text() == "Fix sign-in"
        assert errors == []
    finally:
        ctx.close()


def test_the_panel_names_no_entity_and_calls_no_helper_of_its_own():
    """Entity ids come from the panel config; the panel never calls scripts, rest commands or input helpers."""
    source = (REPO / "custom_components" / "jutsu_tv" / "frontend" / "jutsu-tv-panel.js").read_text("utf-8")
    entity = re.compile(
        r"\b(?:sensor|binary_sensor|switch|select|button|media_player|script|input_boolean|input_text|input_select)"
        r"\.[a-z0-9]+_[a-z0-9_]+"
    )
    assert entity.findall(source) == []
    for legacy in ('"script"', '"rest_command"', '"input_text"', '"input_select"', '"input_boolean"'):
        assert legacy not in source
    assert re.search(r"^\s*import\s", source, re.MULTILINE) is None  # one module, nothing to load


CASES = [
    ("", "genre", "action"),
    ("genre=action", "genre", "action"),
    ("genre=action;page=3", "genre", "comedy"),
    ("genre=action;year=2024", "year", "2015-2023"),
    ("sort=name", "sort", "name"),
    ("", "sort", "name"),
    ("genre=action;sort=count", "sort", "rating"),
    ("genre=action;sort=name;page=2", "page", "3"),
    ("genre=action", "page", "x"),
    ("genre=action;q=титаны", "type", "school"),
    ("genre=action;type=school", "reset", ""),
    ("genre=action", "genre", "Bad Key"),
    ("unknown", "year", "ongoing"),
]


def test_js_toggle_matches_core_browse(browser, base):
    ctx, page, errors = open_panel(browser, base)
    try:
        got = page.evaluate(
            "async (cases) => { const m = await import('/custom_components/jutsu_tv/frontend/jutsu-tv-panel.js');"
            " return cases.map(([q, k, v]) => m.toggleQuery(q, k, v)); }",
            CASES,
        )
        want = [browse.toggle(q if q != "unknown" else "", k, v) for q, k, v in CASES]
        assert got == want
        assert errors == []
    finally:
        ctx.close()


def test_home_points_a_new_user_to_the_integration_when_there_is_no_tv_or_no_session(browser, base):
    """No TV yet and a signed-out jut.su session are told on Home, each as a link to the integration's page."""
    ctx, page, errors = open_panel(browser, base, query="?tvs=none&login=off")
    try:
        notes = page.locator(P + ".home-note a.note")
        notes.first.wait_for()
        assert notes.all_inner_texts() == [
            "Телевизор ещё не добавлен. Добавьте его в настройках интеграции",
            "Нужен вход на jut.su",
        ]
        assert {a.get_attribute("href") for a in notes.element_handles()} == {
            "/config/integrations/integration/jutsu_tv"
        }
        assert errors == []
    finally:
        ctx.close()


def test_home_has_no_setup_hints_when_a_tv_exists_and_the_session_is_signed_in(browser, base):
    ctx, page, errors = open_panel(browser, base)
    try:
        assert page.locator(P + ".home-note a.note").count() == 0
        assert errors == []
    finally:
        ctx.close()
