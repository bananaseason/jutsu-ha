"""JutsuClient: httpx session over the stored jut.su cookies, windows-1251 decoding, rate limit,
LoginExpired / GatedError / SiteError.

Cookies live in ``<profile_dir>/cookies.json`` (the Playwright ``context.cookies()`` format), written by
``jutsu.login`` after every programmatic login; this client reads that file. ``reload_cookies()`` picks up a fresh
export without restarting.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Self

import httpx

from ..jutsu import site

log = logging.getLogger(__name__)

COOKIES_FILE = "cookies.json"
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


class SiteError(Exception):
    """5xx / Cloudflare / network error that survived the retries."""


class NotFound(SiteError):
    """The site answered 404 (unknown anime slug or episode path)."""


class ParseError(SiteError):
    """The page did not contain what the regexes in ``site.py`` expect (site changed?)."""


class LoginExpired(Exception):
    """``dle_login_hash`` is empty (anonymous session) for a call that needs the user's account."""


class GatedError(Exception):
    """The episode only offers placeholder sources (``pixel.png``): Jutsu+ is required for it."""


class AuthFailed(Exception):
    """The login form was answered with an anonymous page (wrong login/password, or the form changed)."""


class JutsuClient:
    """Thin async HTTP session for jut.su with the user's cookies, a request-rate limit and retries."""

    def __init__(
        self,
        profile_dir: Path,
        *,
        user_agent: str,
        min_interval_s: float = 1.0,
        base_url: str = site.BASE_URL,
        timeout_s: float = 20.0,
        retries: int = 3,
        backoff_s: float = 1.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.profile_dir = Path(profile_dir)
        self.base_url = base_url.rstrip("/")
        self.min_interval_s = min_interval_s
        self.retries = max(1, retries)
        self.backoff_s = backoff_s
        self._sleep = sleep
        self._clock = clock
        self._lock = asyncio.Lock()
        self._last_request_at: float | None = None
        self._login_hash: str | None = None
        self._player_hash: str | None = None  # ``the_login_hash`` seen on an episode page
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            headers={
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                "Accept-Language": "ru,en;q=0.8",
                "Referer": self.base_url + "/",
            },
            timeout=timeout_s,
            follow_redirects=True,
            transport=transport,
        )
        self.reload_cookies()

    # --- session -----------------------------------------------------------------------------------------------------
    @property
    def login_hash(self) -> str | None:
        """``dle_login_hash`` from the last fetched page; ``""`` means anonymous, ``None`` means no page seen yet."""
        return self._login_hash

    @property
    def cookies_path(self) -> Path:
        return self.profile_dir / COOKIES_FILE

    def reload_cookies(self) -> int:
        """(Re)load ``cookies.json`` exported by ``jutsu.login``; returns the number of cookies loaded."""
        self._http.cookies.clear()
        count = 0
        for cookie in load_cookie_export(self.cookies_path):
            self._http.cookies.set(
                cookie["name"], cookie["value"], domain=cookie["domain"], path=cookie["path"]
            )
            count += 1
        return count

    def cookies(self) -> dict[str, str]:
        """Current cookie jar as a flat name → value dict (for the stream proxy)."""
        return {cookie.name: cookie.value for cookie in self._http.cookies.jar}

    def has_login_cookies(self) -> bool:
        names = self.cookies()
        return site.COOKIE_USER_ID in names and site.COOKIE_PASSWORD in names

    def cookie_export(self) -> list[dict[str, Any]]:
        """The jar in the Playwright ``context.cookies()`` shape ``jutsu.login`` writes (for ``jutsu.auth``)."""
        out: list[dict[str, Any]] = []
        for c in self._http.cookies.jar:
            out.append(
                {
                    "name": c.name,
                    "value": c.value,
                    "domain": c.domain,
                    "path": c.path or "/",
                    "expires": float(c.expires) if c.expires else -1,
                    "httpOnly": c.has_nonstandard_attr("HttpOnly"),
                    "secure": bool(c.secure),
                    "sameSite": "Lax",
                }
            )
        return out

    def forget_login_hashes(self) -> None:
        """Drop the remembered page hashes (a fresh login invalidates them)."""
        self._login_hash = None
        self._player_hash = None

    async def ensure_login_hash(self) -> str:
        """Return the hash the ajax endpoints accept: ``the_login_hash`` from the last episode page when
        seen (the progress endpoints reject ``dle_login_hash`` with "Error"), else a non-empty ``dle_login_hash``,
        fetching the front page if none was seen yet."""
        if self._player_hash:
            return self._player_hash
        if self._login_hash is None:
            await self.get(site.FRONT_PAGE if hasattr(site, "FRONT_PAGE") else "/")
        if self._player_hash:
            return self._player_hash
        if not self._login_hash:
            raise LoginExpired("dle_login_hash is empty: the jut.su session is anonymous")
        return self._login_hash

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # --- requests ----------------------------------------------------------------------------------------------------
    async def get(
        self, path: str, *, params: dict[str, str] | None = None, require_login: bool = False
    ) -> str:
        """GET ``path`` and return the decoded page. Raises LoginExpired (when ``require_login``) / SiteError."""
        return await self._request("GET", path, params=params, require_login=require_login)

    async def post(
        self, path: str, data: dict[str, str], *, require_login: bool = False, ajax: bool = True
    ) -> str:
        """POST a form; ``ajax=False`` sends it as a plain browser form post (no ``X-Requested-With``)."""
        return await self._request("POST", path, data=data, require_login=require_login, ajax=ajax)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        require_login: bool,
        ajax: bool = True,
    ) -> str:
        url = path if path.startswith("/") else "/" + path
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            await self._throttle()
            try:
                response = await self._http.request(
                    method,
                    url,
                    params=params,
                    data=data,
                    headers={"X-Requested-With": "XMLHttpRequest"} if data is not None and ajax else None,
                )
            except httpx.HTTPError as exc:  # network / timeout
                last_error = exc
                log.warning(
                    "event=site_request_failed method=%s path=%s attempt=%d error=%r",
                    method,
                    url,
                    attempt,
                    exc,
                )
            else:
                if response.status_code == 404:
                    raise NotFound(f"{method} {url} -> 404")
                text = decode_body(response)
                if response.status_code in RETRY_STATUSES or (
                    response.status_code == 403 and site.RE_CLOUDFLARE.search(text)
                ):
                    last_error = SiteError(f"{method} {url} -> {response.status_code}")
                    log.warning(
                        "event=site_bad_status method=%s path=%s status=%d", method, url, response.status_code
                    )
                elif site.RE_CLOUDFLARE.search(text):
                    last_error = SiteError(f"{method} {url} -> Cloudflare challenge")
                    log.warning("event=site_cloudflare method=%s path=%s", method, url)
                elif response.status_code >= 400:
                    raise SiteError(f"{method} {url} -> {response.status_code}")
                else:
                    self._note_login_hash(text)
                    if require_login and self._login_hash == "":
                        raise LoginExpired(f"{method} {url}: dle_login_hash is empty")
                    return text
            if attempt < self.retries:
                await self._sleep(self.backoff_s * 2 ** (attempt - 1))
        raise SiteError(f"{method} {url} failed after {self.retries} attempts: {last_error}") from last_error

    async def _throttle(self) -> None:
        async with self._lock:
            now = self._clock()
            if self._last_request_at is not None:
                wait = self.min_interval_s - (now - self._last_request_at)
                if wait > 0:
                    await self._sleep(wait)
            self._last_request_at = self._clock()

    def _note_login_hash(self, text: str) -> None:
        m = site.RE_LOGIN_HASH.search(text)
        if m:
            self._login_hash = m.group(1)
        pm = site.RE_PLAYER_HASH.search(text)
        if pm:
            self._player_hash = pm.group(1)


def decode_body(response: httpx.Response) -> str:
    """Decode a jut.su response: the declared charset when present, else windows-1251."""
    charset = response.charset_encoding or site.ENCODING
    try:
        return response.content.decode(charset, errors="replace")
    except LookupError:
        return response.content.decode(site.ENCODING, errors="replace")


def load_cookie_export(path: Path) -> list[dict[str, Any]]:
    """Read a Playwright ``context.cookies()`` JSON export; unknown / foreign-domain entries are skipped."""
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("event=cookies_unreadable path=%s error=%r", path, exc)
        return []
    cookies: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or "name" not in item or "value" not in item:
            continue
        domain = str(item.get("domain") or site.COOKIE_DOMAIN)
        if not domain.lstrip(".").endswith(site.COOKIE_DOMAIN.lstrip(".")):
            continue
        cookies.append(
            {
                "name": str(item["name"]),
                "value": str(item["value"]),
                "domain": domain,
                "path": str(item.get("path") or "/"),
            }
        )
    return cookies
