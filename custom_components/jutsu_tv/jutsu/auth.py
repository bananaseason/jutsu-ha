"""Programmatic jut.su login (DataLife Engine form post) for the automatic re-login.

``login(client, login, password)`` posts ``main_login_form`` (fields from ``site.login_form``), verifies the
session by fetching the front page (``dle_login_hash`` non-empty and the ``dle_user_id`` cookie present) and
writes the resulting jar to ``<profile>/cookies.json`` (the Playwright ``context.cookies()`` shape), which the
client reads back.

The password only travels inside the form body; nothing here logs or returns it. The login is masked in logs.
"""

from __future__ import annotations

import asyncio
import logging

from ..jutsu import site
from ..jutsu.client import AuthFailed, JutsuClient, LoginExpired, SiteError
from ..jutsu.login import write_cookie_export

log = logging.getLogger(__name__)


def mask_login(login: str) -> str:
    """``viewer@example.com`` -> ``vi***``; never reveals more than two characters."""
    login = (login or "").strip()
    return (login[:2] + "***") if login else ""


async def login(client: JutsuClient, login: str, password: str) -> bool:
    """Log the client in; returns True and persists the cookies on success. Raises AuthFailed / SiteError."""
    if not login or not password:
        raise AuthFailed("empty login or password")
    masked = mask_login(login)
    client.forget_login_hashes()
    try:
        await client.post(site.LOGIN_FORM_ACTION, site.login_form(login, password), ajax=False)
    except LoginExpired:  # pragma: no cover - require_login is off for the form post
        pass
    try:
        await client.get(site.LOGIN_PATH)
    except LoginExpired:
        raise AuthFailed(f"login {masked}: page still anonymous after the form post") from None
    if not client.login_hash:
        log.warning("event=auth.failed login=%s reason=empty_hash", masked)
        raise AuthFailed(f"login {masked}: dle_login_hash is empty after the form post")
    if not client.has_login_cookies():
        log.warning("event=auth.failed login=%s reason=no_login_cookies", masked)
        raise AuthFailed(f"login {masked}: {site.COOKIE_USER_ID} cookie missing after the form post")
    # file IO: off the event loop
    path = await asyncio.to_thread(write_cookie_export, client.profile_dir, client.cookie_export())
    log.info("event=auth.ok login=%s cookies=%s", masked, path)
    return True


__all__ = ["AuthFailed", "SiteError", "login", "mask_login"]
