"""The jut.su cookie export helper, and the capture tool tested with a fake ``playwright.async_api`` (no browser)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import stat
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from custom_components.jutsu_tv.jutsu import login, site

CAPTURE_PATH = Path(__file__).resolve().parents[2] / "script" / "capture.py"
_spec = importlib.util.spec_from_file_location("jutsu_capture_script", CAPTURE_PATH)
capture_tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(capture_tool)


class FakeRequest:
    def __init__(self, url: str, method: str = "GET", post_data: str | None = None) -> None:
        self.url, self.method, self.post_data = url, method, post_data
        self.headers = {"Cookie": "secret", "Referer": "https://jut.su/"}


class FakeResponse:
    def __init__(self, url: str, status: int = 200, body: bytes = b"ok", fail: bool = False) -> None:
        self.url, self.status, self._body, self._fail = url, status, body, fail
        self.headers = {"set-cookie": "x", "content-type": "text/html"}

    async def text(self) -> str:
        if self._fail:
            raise RuntimeError("body gone")
        return self._body.decode()

    async def body(self) -> bytes:
        return self._body


class FakePage:
    def __init__(self, bodies: dict[str, bytes] | None = None) -> None:
        self.handlers: dict[str, Any] = {}
        self.visited: list[str] = []
        self.bodies = bodies or {}

    def on(self, event: str, handler: Any) -> None:
        self.handlers[event] = handler

    async def goto(self, url: str) -> FakeResponse | None:
        self.visited.append(url)
        if url.endswith("/none"):
            return None
        return FakeResponse(url, body=self.bodies.get(url, b"<html>" + url.encode() + b"</html>"))


class FakeContext:
    """A browser context that reports itself closed right after a ``close`` handler is registered."""

    def __init__(self, *, pages: int = 1) -> None:
        self.pages = [FakePage() for _ in range(pages)]
        self._close_handlers: list[Any] = []
        self.closed = False

    def on(self, event: str, handler: Any) -> None:
        if event == "close":
            self._close_handlers.append(handler)
            asyncio.get_running_loop().call_soon(self._fire)

    def _fire(self) -> None:
        self.closed = True
        for handler in self._close_handlers:
            handler(self)

    async def new_page(self) -> FakePage:
        page = FakePage()
        self.pages.append(page)
        return page

    async def close(self) -> None:
        if self.closed:
            raise RuntimeError("already closed")
        self.closed = True


class FakePlaywright:
    def __init__(self, context: FakeContext) -> None:
        self.context = context
        self.launch_kwargs: dict[str, Any] = {}
        self.user_data: str | None = None
        self.stopped = False
        self.chromium = self

    async def start(self) -> FakePlaywright:
        return self

    async def launch_persistent_context(self, user_data: str, **kwargs: Any) -> FakeContext:
        self.user_data, self.launch_kwargs = user_data, kwargs
        return self.context

    async def stop(self) -> None:
        self.stopped = True


@pytest.fixture
def fake_playwright(monkeypatch: pytest.MonkeyPatch):
    """Install a fake ``playwright.async_api`` module; returns a factory to set the context it will hand out."""
    holder: dict[str, FakePlaywright] = {}

    def async_playwright() -> FakePlaywright:
        return holder["pw"]

    module = types.ModuleType("playwright.async_api")
    module.async_playwright = async_playwright  # type: ignore[attr-defined]
    package = types.ModuleType("playwright")
    package.async_api = module  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright", package)
    monkeypatch.setitem(sys.modules, "playwright.async_api", module)

    def install(context: FakeContext) -> FakePlaywright:
        holder["pw"] = FakePlaywright(context)
        return holder["pw"]

    return install


def test_write_cookie_export(tmp_path: Path) -> None:
    path = login.write_cookie_export(tmp_path / "profile", [{"name": "a", "value": "б"}])
    assert path == tmp_path / "profile" / "cookies.json"
    assert json.loads(path.read_text("utf-8")) == [{"name": "a", "value": "б"}]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not path.with_suffix(".json.tmp").exists()


def test_is_interesting() -> None:
    assert capture_tool.is_interesting("https://jut.su/engine/ajax/previously_viewed.php?x=1")
    assert capture_tool.is_interesting("https://cdn.jut.su/v/1.mp4?sig=abc")
    assert not capture_tool.is_interesting("https://jut.su/oneepiece/")


async def test_network_recorder(tmp_path: Path) -> None:
    recorder = capture_tool.NetworkRecorder(tmp_path / "net.jsonl")
    recorder.on_request(FakeRequest("https://jut.su/oneepiece/"))  # ignored
    recorder.on_request(FakeRequest("https://jut.su/engine/ajax/previously_viewed.php?a=1", "GET"))
    await recorder.on_response(
        FakeResponse("https://jut.su/engine/ajax/previously_viewed.php?a=1", body=b"ok")
    )
    await recorder.on_response(FakeResponse("https://jut.su/engine/ajax/x.php", fail=True))
    await recorder.on_response(FakeResponse("https://cdn/v.mp4", status=206, body=b"binary"))
    recorder.close()
    lines = [json.loads(line) for line in (tmp_path / "net.jsonl").read_text("utf-8").splitlines()]
    assert recorder.count == 4 and len(lines) == 4
    assert (
        lines[0]["kind"] == "request"
        and "Cookie" not in lines[0]["headers"]
        and lines[0]["headers"]["Referer"]
    )
    assert lines[1]["body"] == "ok" and "set-cookie" not in lines[1]["headers"]
    assert "body_error" in lines[2]
    assert "body" not in lines[3] and lines[3]["status"] == 206


async def test_capture(tmp_path: Path, fake_playwright) -> None:
    context = FakeContext()
    pw = fake_playwright(context)
    out = tmp_path / "out"
    await capture_tool.capture(tmp_path / "profile", out, "/oneepiece/episode-1.html", user_agent="UA")
    page = context.pages[0]
    assert page.visited == [
        site.BASE_URL + "/anime/",
        site.BASE_URL + "/oneepiece/",
        site.BASE_URL + "/oneepiece/episode-1.html",
    ]
    assert set(page.handlers) == {"request", "response"}
    assert (out / "README.md").read_text("utf-8").startswith("# Logged-in captures")
    assert (out / "catalog.html").read_bytes().startswith(b"<html>")
    assert (out / "anime_oneepiece.html").exists()
    assert (out / "episode_oneepiece_1.html").exists()
    assert (out / capture_tool.NETWORK_LOG).exists()
    assert pw.user_data == str(tmp_path / "profile" / capture_tool.CHROMIUM_DIRNAME)
    assert pw.launch_kwargs["headless"] is False and pw.launch_kwargs["user_agent"] == "UA"
    assert context.closed and pw.stopped


async def test_capture_unparseable_path(tmp_path: Path, fake_playwright) -> None:
    fake_playwright(FakeContext())
    await capture_tool.capture(tmp_path / "profile", tmp_path / "out", "weird")
    assert (tmp_path / "out" / "episode_weird_x.html").exists()


async def test_save_document_without_response(tmp_path: Path) -> None:
    await capture_tool._save_document(FakePage(), "/none", tmp_path / "x.html")
    assert not (tmp_path / "x.html").exists()


async def test_close_quietly_tolerates_errors() -> None:
    context = FakeContext()
    await context.close()
    context._capture_playwright = FakePlaywright(context)  # type: ignore[attr-defined]

    async def failing_stop() -> None:
        raise RuntimeError("gone")

    context._capture_playwright.stop = failing_stop  # type: ignore[attr-defined]
    await capture_tool._close_quietly(context)  # closing twice + failing stop must not raise
