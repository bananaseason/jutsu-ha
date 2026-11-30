"""Credentials masking, the in-memory credential store and the re-login backoff state."""

from __future__ import annotations

from custom_components.jutsu_tv.core.credentials import (
    RELOGIN_NOTIFY_AFTER,
    Credentials,
    CredentialStore,
    MemoryCredentialStore,
    ReloginState,
    mask_login,
)

LOGIN, PASSWORD = "user@example.com", "s3cret-pass"


def test_mask_and_repr_never_show_the_password() -> None:
    creds = Credentials(LOGIN, PASSWORD)
    assert creds.masked == "us***" and mask_login("x") == "x***" and mask_login("") == ""
    assert PASSWORD not in repr(creds) and LOGIN not in repr(creds) and "us***" in repr(creds)


async def test_memory_store_roundtrip() -> None:
    store: CredentialStore = MemoryCredentialStore()
    assert await store.load() is None
    await store.save(Credentials(LOGIN, PASSWORD))
    assert await store.load() == Credentials(LOGIN, PASSWORD)
    await store.save(Credentials("other@example.com", "pw2"))  # a new login replaces the old one
    assert await store.load() == Credentials("other@example.com", "pw2")
    await store.clear()
    assert await store.load() is None
    assert await MemoryCredentialStore(Credentials(LOGIN, PASSWORD)).load() is not None


def test_relogin_state_backoff_and_single_notification() -> None:
    st = ReloginState(max_s=600)
    assert st.ready(0) and st.delay_s() == 0
    told = []
    expected = [30, 60, 120, 240, 480, 600, 600]
    now = 1000.0
    for i, delay in enumerate(expected, start=1):
        assert st.ready(now)
        told.append(st.record_failure(now, "AuthFailed: nope"))
        assert st.failures == i and st.delay_s() == delay
        assert not st.ready(now + delay - 1) and st.ready(now + delay)
        now += delay
    assert told == [False, False, True, False, False, False, False]
    assert told.index(True) == RELOGIN_NOTIFY_AFTER - 1 and st.last_error == "AuthFailed: nope"
    st.record_success()
    assert st.failures == 0 and st.ready(now) and not st.notified and st.last_error is None
    # after a success the latch is armed again
    for _ in range(RELOGIN_NOTIFY_AFTER - 1):
        assert st.record_failure(now, "x") is False
    assert st.record_failure(now, "x") is True
