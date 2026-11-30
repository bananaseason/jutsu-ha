"""Credentials of the jut.su account and the re-login backoff state.

The store behind :class:`CredentialStore` is the integration's (the config entry); this module only defines the
interface, an in-memory store for tests and the backoff bookkeeping. Nothing here logs, prints or returns the password
outside :class:`Credentials`; the login is masked with :func:`mask_login` for logs and status replies.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

RELOGIN_BACKOFF_BASE_S = 30.0
RELOGIN_NOTIFY_AFTER = 3  # consecutive failures before the one notification


@dataclass(frozen=True)
class Credentials:
    login: str
    password: str

    def __repr__(self) -> str:  # never leak the password through repr/logging
        return f"Credentials(login={mask_login(self.login)!r})"

    @property
    def masked(self) -> str:
        return mask_login(self.login)


def mask_login(login: str) -> str:
    """``name@example.com`` -> ``na***``; never reveals more than two characters."""
    login = (login or "").strip()
    return (login[:2] + "***") if login else ""


class CredentialStore(Protocol):
    """Where the login and password live (the config entry's data in Home Assistant)."""

    async def load(self) -> Credentials | None: ...
    async def save(self, creds: Credentials) -> None: ...
    async def clear(self) -> None: ...


class MemoryCredentialStore:
    """A store that keeps the credentials in memory (tests, one-off tools)."""

    def __init__(self, creds: Credentials | None = None) -> None:
        self._creds = creds

    async def load(self) -> Credentials | None:
        return self._creds

    async def save(self, creds: Credentials) -> None:
        self._creds = creds

    async def clear(self) -> None:
        self._creds = None


@dataclass
class ReloginState:
    """Consecutive-failure counter with exponential backoff (30 s -> ``max_s``) and the one-notification latch."""

    max_s: float = 600.0
    base_s: float = RELOGIN_BACKOFF_BASE_S
    failures: int = 0
    next_attempt_at: float = 0.0
    notified: bool = False
    last_error: str | None = None

    def ready(self, now: float) -> bool:
        return now >= self.next_attempt_at

    def delay_s(self) -> float:
        """Delay after ``failures`` failures: base * 2^(failures-1), capped."""
        if self.failures <= 0:
            return 0.0
        return min(self.max_s, self.base_s * 2 ** (self.failures - 1))

    def record_failure(self, now: float, error: str) -> bool:
        """Count a failure; returns True exactly once, when the user should be told."""
        self.failures += 1
        self.last_error = error
        self.next_attempt_at = now + self.delay_s()
        if self.failures >= RELOGIN_NOTIFY_AFTER and not self.notified:
            self.notified = True
            return True
        return False

    def record_success(self) -> None:
        self.failures = 0
        self.next_attempt_at = 0.0
        self.notified = False
        self.last_error = None
