"""Automatic re-login in the service: silent renewal, 3 failures -> one message, backoff, the auth-failed hook."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from custom_components.jutsu_tv.core.credentials import Credentials, MemoryCredentialStore
from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.fakes import FakeClock, FakeNotifier, FakeSite, simple_match
from custom_components.jutsu_tv.i18n import t
from custom_components.jutsu_tv.tracker.loop import Tracker
from custom_components.jutsu_tv.tracker.session import State
from tests.unit.conftest import legacy_parse

LOGIN, PASSWORD = "user@example.com", "s3cret-pass"


class FailingStore(MemoryCredentialStore):
    async def load(self) -> Credentials | None:
        raise OSError("storage unavailable")


def build(cfg, repo, targets, notifier, site, proxy, clock, wall, *, store) -> Service:
    svc = Service(
        cfg, repo, None, targets, notifier, site=site, proxy=proxy, parser=legacy_parse,
        matcher=simple_match, clock=clock, wall_clock=wall, credentials=store,
    )  # fmt: skip
    svc.tracker = Tracker(svc.rules, svc, clock=clock, sleep=clock.sleep)
    return svc


@pytest.fixture
def store() -> MemoryCredentialStore:
    return MemoryCredentialStore(Credentials(LOGIN, PASSWORD))


@pytest.fixture
async def svc(cfg, repo, targets, notifier, site, proxy, clock, wall, store) -> AsyncIterator[Service]:
    s = build(cfg, repo, targets, notifier, site, proxy, clock, wall, store=store)
    await s.start()
    yield s
    await s.shutdown()


# --- silent renewal -----------------------------------------------------------------------------------------------


async def test_start_reads_the_store(svc: Service) -> None:
    assert svc.credentials_stored() and svc.credentials_status() == {
        "ok": True, "stored": True, "login_masked": "us***",
    }  # fmt: skip
    assert svc.health()["credentials_stored"] is True and svc.health()["relogin_failures"] == 0


async def test_expired_session_is_renewed_silently(
    svc: Service, site: FakeSite, notifier: FakeNotifier, clock: FakeClock
) -> None:
    site.accepts = (LOGIN, PASSWORD)
    site.logged_in = False
    assert svc.needs_login_check()
    assert await svc.check_login() is True
    assert site.logins == [LOGIN] and site.logged_in and not svc.login_required
    assert notifier.sent == []  # no message
    assert not svc.needs_login_check()
    # a command that trips LoginExpired mid-way renews too and asks for a retry
    site.logged_in = False
    r = await clock.drive(svc.play("onepiece"))
    assert not r.ok and r.text == t("login.relogin_retry")
    assert site.logins == [LOGIN, LOGIN] and not svc.login_required and notifier.sent == []
    assert (await clock.drive(svc.play("onepiece"))).ok


async def test_progress_sync_relogins_without_losing_playback(svc: Service, site: FakeSite, clock) -> None:
    site.accepts = (LOGIN, PASSWORD)
    await clock.drive(svc.play("onepiece"))
    site.logged_in = False
    await clock.run(65)  # the 60 s progress save hits LoginExpired -> renewed in place
    assert site.logins == [LOGIN] and svc.tracker.state is State.PLAYING and not svc.login_required


# --- failures, notification, backoff -----------------------------------------------------------------------------


async def test_three_failures_one_message_then_backoff(
    svc: Service, site: FakeSite, notifier: FakeNotifier, clock: FakeClock
) -> None:
    site.accepts = (LOGIN, "changed-on-the-site")
    site.logged_in = False
    assert await svc.check_login() is False  # attempt 1 at t=1000
    assert svc.login_required and notifier.sent == []
    assert svc.health()["relogin_failures"] == 1
    clock.advance(10)
    await svc.check_login()  # inside the 30 s backoff: no attempt
    assert site.logins == [LOGIN]
    clock.advance(20)
    await svc.check_login()  # attempt 2 at +30 s
    assert len(site.logins) == 2 and notifier.sent == []
    clock.advance(60)
    await svc.check_login()  # attempt 3 at +90 s -> the one message
    assert len(site.logins) == 3 and notifier.sent == [t("login.relogin_failed")]
    clock.advance(120)
    await svc.check_login()  # attempt 4: still failing, no second message
    assert len(site.logins) == 4 and notifier.sent == [t("login.relogin_failed")]
    assert svc._relogin.delay_s() == 240
    r = await clock.drive(svc.play("onepiece"))
    assert not r.ok and r.text == t("login.relogin_pending")
    # the password is fixed on the site: the next allowed attempt succeeds and says so (the user was told of trouble)
    site.accepts = (LOGIN, PASSWORD)
    clock.advance(240)
    assert await svc.check_login() is True
    assert not svc.login_required and notifier.sent[-1] == t("login.restored")
    assert svc.health()["relogin_failures"] == 0 and (await clock.drive(svc.play("onepiece"))).ok


async def test_backoff_is_capped_by_config(svc: Service, site: FakeSite, clock: FakeClock) -> None:
    site.accepts = None
    site.logged_in = False
    for _ in range(8):
        await svc.check_login()
        clock.advance(svc._relogin.delay_s())
    assert svc._relogin.delay_s() == svc.cfg.auth.relogin_backoff_max_s == 600
    assert len(site.logins) == 8


async def test_site_down_counts_as_a_failure(
    svc: Service, site: FakeSite, notifier: FakeNotifier, clock: FakeClock
) -> None:
    site.accepts = (LOGIN, PASSWORD)
    site.logged_in = False
    site.down = True  # the form post itself fails (SiteError)
    assert await svc.check_login() is False
    assert svc._relogin.failures == 1 and svc.login_required
    assert notifier.sent == [] and site.logins == [LOGIN]
    site.down = False
    clock.advance(30)
    assert await svc.check_login() is True and not svc.login_required and notifier.sent == []


async def test_without_credentials_the_user_is_told_once(
    cfg, repo, targets, notifier, site, proxy, clock, wall
) -> None:
    svc = build(cfg, repo, targets, notifier, site, proxy, clock, wall, store=MemoryCredentialStore())
    await svc.start()
    try:
        assert not svc.credentials_stored() and not svc.needs_login_check()
        site.accepts = (LOGIN, PASSWORD)
        site.logged_in = False
        assert await svc.check_login() is False
        assert (
            svc.login_required and notifier.sent == [t("login.expired")] and notifier.sent_kinds == ["login"]
        )
        assert site.logins == []
    finally:
        await svc.shutdown()


async def test_credentials_removed_behind_our_back(
    svc: Service, site: FakeSite, store: MemoryCredentialStore
) -> None:
    await store.clear()  # removed from the entry
    site.logged_in = False
    assert await svc.check_login() is False
    assert not svc.credentials_stored() and svc.login_required and site.logins == []


# --- «Войти заново» ------------------------------------------------------------------------------


async def test_relogin_now_ignores_the_backoff(svc: Service, site: FakeSite, clock: FakeClock) -> None:
    site.accepts = (LOGIN, "changed-on-the-site")
    site.logged_in = False
    assert await svc.check_login() is False and svc.login_required
    r = await svc.relogin()  # inside the 30 s backoff, still tried at once
    assert not r.ok and r.text == t("login.relogin_now_failed") and len(site.logins) == 2
    site.accepts = (LOGIN, PASSWORD)
    r = await svc.relogin()
    assert r.ok and r.text == t("login.relogin_ok") and not svc.login_required and len(site.logins) == 3


async def test_relogin_without_credentials_says_so(
    cfg, repo, targets, notifier, site, proxy, clock, wall
) -> None:
    s = build(cfg, repo, targets, notifier, site, proxy, clock, wall, store=MemoryCredentialStore())
    await s.start()
    try:
        r = await s.relogin()
        assert not r.ok and r.text == t("login.no_credentials") and site.logins == []
    finally:
        await s.shutdown()


async def test_rejected_credentials_call_the_auth_hook(
    svc: Service, site: FakeSite, clock: FakeClock
) -> None:
    calls: list[str] = []

    async def hook() -> None:
        calls.append("auth")

    svc.on_auth_failed = hook
    site.accepts = (LOGIN, "changed-on-the-site")
    site.logged_in = False
    await svc.check_login()
    assert calls == ["auth"]
    site.down = True  # a site that is down is not a rejected password
    clock.advance(60)
    await svc.check_login()
    assert calls == ["auth"]
    site.down = False

    def broken() -> None:
        raise RuntimeError("hook failed")

    svc.on_auth_failed = broken  # a failing hook must not break the login attempt
    clock.advance(600)
    assert await svc.check_login() is False


async def test_a_failing_store_means_no_credentials(
    cfg, repo, targets, notifier, site, proxy, clock, wall
) -> None:
    s = build(cfg, repo, targets, notifier, site, proxy, clock, wall, store=FailingStore())
    await s.start()
    try:
        assert not s.credentials_stored()
    finally:
        await s.shutdown()
