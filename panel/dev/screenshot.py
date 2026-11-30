"""Render the "Anime" panel with the fake `hass` and save screenshots (phone 390×844, desktop 1440×900).

    uv run python panel/dev/screenshot.py            # → panel/dev/out/*.png
    uv run python panel/dev/screenshot.py --show     # also print the console log

Serves `panel/` over a local HTTP server (ES modules do not load from file://), opens `dev/index.html` in Playwright's
Chromium and walks the main states: Главная (top and scrolled), the details sheet, Каталог, Настройки. Posters come from
AniList / jut.su over the network; offline they fall back to the gradient placeholders. Exit code 1 when the page logged
an error (tests/panel/test_panel.py runs the same checks headless).
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import http.server
import socketserver
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

PANEL_DIR = Path(__file__).resolve().parents[1]
OUT = Path(__file__).resolve().parent / "out"
PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1440, "height": 900}


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


@contextlib.contextmanager
def serve(directory: Path = PANEL_DIR.parent) -> Iterator[str]:
    """`panel/` on http://127.0.0.1:<free port>; yields the base URL."""
    handler = functools.partial(_Quiet, directory=str(directory))
    with socketserver.TCPServer(("127.0.0.1", 0), handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_address[1]}"
        finally:
            httpd.shutdown()


def page_errors(page: Page) -> list[str]:
    """Collects uncaught exceptions and console errors (failed image loads are network noise, not page errors)."""
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))

    def on_console(msg) -> None:
        if msg.type == "error" and "Failed to load resource" not in msg.text:
            errors.append(f"console: {msg.text}")

    page.on("console", on_console)
    return errors


def settle(page: Page, ms: int = 900) -> None:
    page.wait_for_timeout(ms)
    with contextlib.suppress(Exception):
        page.wait_for_load_state("networkidle", timeout=8000)


def shoot(base: str, out: Path = OUT, *, verbose: bool = False) -> tuple[list[Path], list[str]]:
    out.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for name, viewport, scale in (("phone", PHONE, 1), ("desktop", DESKTOP, 1)):
            ctx = browser.new_context(viewport=viewport, device_scale_factor=scale, color_scheme="dark",
                                      has_touch=name == "phone", is_mobile=name == "phone")  # fmt: skip
            page = ctx.new_page()
            errors += page_errors(page)
            if verbose:
                page.on("console", lambda m: print(f"[{m.type}] {m.text}"))

            def snap(label: str, page: Page = page, name: str = name) -> None:
                path = out / f"{name}-{label}.png"
                page.screenshot(path=str(path))
                saved.append(path)

            page.goto(f"{base}/panel/dev/index.html")
            page.wait_for_selector("jutsu-tv-panel >> .tile")
            settle(page, 1500)
            snap("home")
            # further down: «Для тебя» with its wish field, then the rest of the rows
            page.locator('jutsu-tv-panel >> section[data-row="foryou"]').evaluate(
                "el => el.scrollIntoView({block: 'start'})"
            )
            settle(page, 600)
            snap("home-scrolled")
            page.locator("jutsu-tv-panel >> .scroller").evaluate("el => el.scrollTo(0, 0)")
            # the details sheet: tap the first «На очереди» tile, wait for the pushed card
            page.locator('jutsu-tv-panel >> section[data-row="queue"] .tile').first.click()
            page.wait_for_selector("jutsu-tv-panel >> .sheet .d-facts")
            settle(page, 900)
            snap("details")
            page.locator('jutsu-tv-panel >> [data-act="d-eps"]').click()
            settle(page, 400)
            page.locator("jutsu-tv-panel >> .sheet").evaluate("el => el.scrollTo(0, el.scrollHeight)")
            settle(page, 500)
            snap("details-episodes")
            page.locator('jutsu-tv-panel >> .sheet [data-act="sheet-close"].x').click()
            settle(page, 500)
            page.locator('jutsu-tv-panel >> .tab[data-tab="catalog"]').click()
            page.wait_for_selector("jutsu-tv-panel >> .cat-results .tile:not(.skeleton)")
            settle(page, 1200)
            snap("catalog")
            page.locator('jutsu-tv-panel >> .tab[data-tab="settings"]').click()
            settle(page, 500)
            snap("settings")
            if name == "phone":
                # search: open the field, type, wait for the pushed results
                page.locator('jutsu-tv-panel >> .tab[data-tab="home"]').click()
                page.locator('jutsu-tv-panel >> [data-act="search-open"]').click()
                page.locator("jutsu-tv-panel >> .search input").fill("ван")
                page.wait_for_selector('jutsu-tv-panel >> section[data-row="found"] .tile:not(.skeleton)')
                settle(page, 900)
                snap("search")
                # nothing playing: the small idle bar; the light theme to check the HA variables
                page.goto(f"{base}/panel/dev/index.html?player=off&theme=light")
                page.wait_for_selector("jutsu-tv-panel >> .tile")
                settle(page, 1500)
                snap("idle-light")
            ctx.close()
        browser.close()
    return saved, errors


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--show", action="store_true", help="print the page's console")
    args = p.parse_args(argv)
    with serve() as base:
        saved, errors = shoot(base, verbose=args.show)
    for path in saved:
        print(f"saved {path.relative_to(PANEL_DIR.parent)}")
    for err in errors:
        print(err, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
