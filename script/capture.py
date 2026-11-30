"""Developer tool: capture logged-in jut.su pages and the player's network calls as test fixtures.

Opens a headed Chromium on a persistent profile, saves the catalogue page, an anime page and an episode page, and
records every ``/engine/ajax/`` and media request the player makes while you play, seek, pause and let the episode
end. Log in yourself in the window; nothing here reads or stores credentials. Returns when the window is closed.

    uv run --extra dev python script/capture.py --profile-dir ~/.jutsu-capture --out tests/fixtures/jutsu/private \
        --episode <slug>/episode-1.html

Playwright (and its Chromium) must be installed; it is imported lazily. See ``CAPTURE_README`` for what may be
committed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.jutsu_tv.jutsu import site

log = logging.getLogger("capture")

CHROMIUM_DIRNAME = "chromium"  # Chromium user-data-dir inside the profile dir
CHROMIUM_ARGS = ["--disable-blink-features=AutomationControlled"]
NETWORK_LOG = "network.jsonl"
MEDIA_MARKS = (".mp4", ".m3u8", ".ts?")
AJAX_MARK = "/engine/ajax/"
CAPTURE_README = """# Logged-in captures (made by `script/capture.py`)

Files in this directory come from a logged-in session. What may be committed:

* `anime_<slug>.html`, `catalog.html`: yes once the account's name, avatar, user id and login hashes are replaced by
  placeholders (they show the watched marks the parser needs).
* `episode_<slug>_<n>.html`: only after replacing the mp4 URLs in `<source src=...>` / `data-player-*` with
  `https://example.invalid/<quality>.mp4`; they may carry signed, expiring tokens.
* `network.jsonl`: only after the same replacement of mp4 URLs; `the_login_hash=` values must be blanked too.

The directory is gitignored (`tests/fixtures/jutsu/private/`); copy redacted files up one level and reference
them from `tests/unit/test_site_contract.py` to make them part of the contract.
"""


async def capture(
    profile_dir: Path,
    out_dir: Path,
    episode_path: str,
    *,
    user_agent: str | None = None,
) -> None:
    """Save logged-in fixtures and the player's network log while the window stays open."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "README.md").write_text(CAPTURE_README, "utf-8")
    recorder = NetworkRecorder(out_dir / NETWORK_LOG)
    episode_path = episode_path.strip("/")
    parsed = site.RE_EPISODE_PATH.match(episode_path)
    slug = parsed.group("slug") if parsed else episode_path.split("/")[0]
    context = await _launch(profile_dir, user_agent)
    try:
        page = context.pages[0] if context.pages else await context.new_page()
        page.on("request", recorder.on_request)
        page.on("response", recorder.on_response)
        await _save_document(page, site.catalog_path(), out_dir / "catalog.html")
        await _save_document(page, site.anime_path(slug), out_dir / f"anime_{slug}.html")
        name = f"episode_{slug}_{parsed.group('number') if parsed else 'x'}.html"
        await _save_document(page, "/" + episode_path, out_dir / name)
        log.info("capture ready in %s: play 2 min, seek, pause, let it end, close the window", out_dir)
        await _wait_closed(context)
    finally:
        await _close_quietly(context)
        recorder.close()
    log.info("capture done in %s: %d requests", out_dir, recorder.count)


def is_interesting(url: str) -> bool:
    """Requests worth logging: site ajax calls and media files."""
    return AJAX_MARK in url or any(mark in url for mark in MEDIA_MARKS)


class NetworkRecorder:
    """Appends one JSON line per interesting request/response (bodies only for small ajax replies)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.count = 0
        self._file = path.open("a", encoding="utf-8")

    def on_request(self, request: Any) -> None:
        if not is_interesting(request.url):
            return
        self._write(
            {
                "t": time.time(),
                "kind": "request",
                "method": request.method,
                "url": request.url,
                "headers": _safe_headers(request.headers),
                "post_data": request.post_data,
            }
        )

    async def on_response(self, response: Any) -> None:
        if not is_interesting(response.url):
            return
        record: dict[str, Any] = {
            "t": time.time(),
            "kind": "response",
            "url": response.url,
            "status": response.status,
            "headers": _safe_headers(response.headers),
        }
        if AJAX_MARK in response.url:
            try:
                record["body"] = (await response.text())[:2000]
            except Exception as exc:  # noqa: BLE001 - the body may be gone (redirect, aborted); keep recording
                record["body_error"] = repr(exc)
        self._write(record)

    def _write(self, record: dict[str, Any]) -> None:
        self._file.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._file.flush()
        self.count += 1

    def close(self) -> None:
        self._file.close()


def _safe_headers(headers: dict[str, str]) -> dict[str, str]:
    """Drop the cookie headers; everything else (Referer, Range, Content-Type) is kept."""
    return {k: v for k, v in headers.items() if k.lower() not in {"cookie", "set-cookie"}}


async def _launch(profile_dir: Path, user_agent: str | None) -> Any:
    from playwright.async_api import async_playwright

    user_data = Path(profile_dir) / CHROMIUM_DIRNAME
    user_data.mkdir(parents=True, exist_ok=True)
    pw = await async_playwright().start()
    kwargs: dict[str, Any] = {"headless": False, "viewport": None, "args": CHROMIUM_ARGS}
    if user_agent:
        kwargs["user_agent"] = user_agent
    context = await pw.chromium.launch_persistent_context(str(user_data), **kwargs)
    context._capture_playwright = pw  # keep the driver alive until the context is closed
    return context


async def _save_document(page: Any, path: str, target: Path) -> None:
    response = await page.goto(site.BASE_URL + path)
    if response is None:
        return
    target.write_bytes(await response.body())


async def _wait_closed(context: Any) -> None:
    closed = asyncio.Event()
    context.on("close", lambda _ctx: closed.set())
    await closed.wait()


async def _close_quietly(context: Any) -> None:
    pw = getattr(context, "_capture_playwright", None)
    try:
        await context.close()
    except Exception as exc:  # noqa: BLE001 - already closed by the user
        log.debug("context close ignored: %r", exc)
    if pw is not None:
        try:
            await pw.stop()
        except Exception as exc:  # noqa: BLE001 - driver already gone
            log.debug("playwright stop ignored: %r", exc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--profile-dir", type=Path, required=True, help="persistent browser profile directory"
    )
    parser.add_argument("--out", type=Path, default=Path("tests/fixtures/jutsu/private"))
    parser.add_argument("--episode", required=True, help="episode path, e.g. some-anime/episode-1.html")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    asyncio.run(capture(args.profile_dir.expanduser(), args.out, args.episode))
    print(f"saved to {args.out}; see CAPTURE_README in this script for what may be committed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
