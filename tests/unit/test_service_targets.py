"""The service with a configurable set of TVs: room words from the specs, names and phrases in replies, unknown and
missing targets, the default and the last used TV."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from custom_components.jutsu_tv import config as config_mod
from custom_components.jutsu_tv.config import Config, TargetConfig
from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.fakes import FakeClock, FakePlayer, FakePreparer, simple_match
from custom_components.jutsu_tv.i18n import t
from custom_components.jutsu_tv.playback.base import Target
from custom_components.jutsu_tv.tracker.loop import Tracker
from custom_components.jutsu_tv.tracker.session import State

SPECS: list[dict[str, Any]] = [
    {
        "key": "lounge",
        "name": "Lounge",
        "media_player": "media_player.lounge",
        "words": ["лаундже", "lounge"],
    },
    {
        "key": "kitchen",
        "name": "Kitchen TV",
        "in_phrase": "на кухне",
        "words": ["кухне", "kitchen"],
        "media_player": "media_player.kitchen",
        "default": True,
    },
    {
        "key": "study",
        "name": "Study",
        "in_phrase": "in the study",
        "words": ["кабинете", "study"],
        "media_player": "media_player.study",
    },
]


def build(
    cfg: Config, repo, notifier, site, proxy, clock, wall, specs: list[TargetConfig], **kw: Any
) -> Service:
    targets = {
        s.key: Target(s.key, [FakePlayer(f"p_{s.key}", supports_seek=True, clock=clock)], FakePreparer())
        for s in specs
    }
    svc = Service(
        cfg, repo, None, targets, notifier, site=site, proxy=proxy, matcher=simple_match,
        clock=clock, wall_clock=wall, target_specs=specs, **kw,
    )  # fmt: skip
    svc.tracker = Tracker(svc.rules, svc, clock=clock, sleep=clock.sleep)
    return svc


@pytest.fixture
def specs() -> list[TargetConfig]:
    return config_mod.from_dict({"targets": SPECS}).targets


@pytest.fixture
async def svc(cfg, repo, notifier, site, proxy, clock, wall, specs) -> AsyncIterator[Service]:
    s = build(cfg, repo, notifier, site, proxy, clock, wall, specs)
    await s.start()
    yield s
    await s.shutdown()


def player(svc: Service, key: str) -> FakePlayer:
    return svc.targets[key].players[0]


# --- the TVs ---------------------------------------------------------------------------------------------------------


async def test_the_default_target_is_the_marked_one_and_names_come_from_the_specs(svc: Service) -> None:
    assert svc.default_target == "kitchen" and svc._last_target == "kitchen"
    assert svc.target_name("study") == "Study" and svc.target_name("gone") == "gone"
    assert svc.target_phrase("kitchen") == "на кухне" and svc.target_phrase("study") == "in the study"
    assert svc.target_phrase("lounge") == t("target.on", name="Lounge")  # no phrase of its own
    assert svc.target_choices() == [
        {"key": "kitchen", "name": "Kitchen TV"},
        {"key": "lounge", "name": "Lounge"},
        {"key": "study", "name": "Study"},
    ]


async def test_the_specs_come_from_the_config_unless_given(
    cfg, repo, notifier, site, proxy, clock, wall
) -> None:
    targets = {s.key: Target(s.key, [FakePlayer("p", clock=clock)], FakePreparer()) for s in cfg.targets}
    s = Service(cfg, repo, None, targets, notifier, site=site, proxy=proxy, clock=clock, wall_clock=wall)
    assert [x.key for x in s.target_specs] == ["living_room", "bedroom"] and s.default_target == "living_room"
    assert s.rooms.find("в спальне")[0] == "bedroom"


async def test_a_text_command_with_a_room_plays_on_that_tv(svc: Service, clock: FakeClock) -> None:
    r = await clock.drive(svc.command("смотри ван пис на кухне", "c", "telegram"))
    assert r.ok and r.text == t(
        "play.started_from_start", title="Ван Пис", episode="1 серия", target="на кухне"
    )
    assert player(svc, "kitchen").url and not player(svc, "study").url
    assert svc.tracker.session.target == "kitchen"
    r = await clock.drive(svc.command("смотри наруто в кабинете", "c", "telegram"))
    assert r.ok and "in the study" in r.text and player(svc, "study").url


async def test_a_lone_room_moves_the_running_episode(svc: Service, clock: FakeClock) -> None:
    await clock.drive(svc.play("onepiece", target="lounge"))
    # a lone «на кухне» alone is no command (it may answer the assistant); «продолжи на кухне» moves the episode
    r = await clock.drive(svc.command("продолжи на кухне", "c", "telegram"))
    assert r.ok and r.text.startswith("▶️ Продолжаю на кухне") and svc.tracker.session.target == "kitchen"


async def test_switch_target_between_three_tvs(svc: Service, clock: FakeClock) -> None:
    await clock.drive(svc.play("onepiece", target="lounge"))
    r = await clock.drive(svc.switch_target("study"))
    assert r.ok and r.text.startswith("▶️ Продолжаю in the study:") and svc.tracker.session.target == "study"
    r = await clock.drive(svc.switch_target("study"))
    assert not r.ok and r.text == t("play.switch_same", target="in the study")
    r = await clock.drive(svc.switch_target("kitchen"))
    assert r.ok and svc.tracker.session.target == "kitchen"
    assert svc._last_target == "kitchen" and await svc.repo.get_setting("last_target") == "kitchen"


async def test_an_unknown_target_lists_the_names(svc: Service, clock: FakeClock) -> None:
    expected = t("error.unknown_target", target="garage", names="Lounge, Kitchen TV, Study")
    for call in (
        svc.play("onepiece", target="garage"),
        svc.switch_target("garage"),
        svc.set_settings(target="garage"),
        svc.play_episode_path("onepiece/episode-1.html", target="garage"),
    ):
        r = await clock.drive(call)
        assert not r.ok and r.text == expected
    assert "Kitchen TV" in expected and not svc.tracker.is_active()


async def test_settings_remember_the_chosen_tv_by_name(svc: Service) -> None:
    r = await svc.set_settings(target="study")
    assert r.ok and r.text == t("settings.saved", items=t("settings.item_target", value="Study"))
    assert svc._last_target == "study" and (await svc.settings())["target"] == "study"
    state = await svc.ha_state()
    assert state["settings"]["target"] == "study"


async def test_a_stored_tv_that_no_longer_exists_falls_back_to_the_default(
    cfg, repo, notifier, site, proxy, clock, wall, specs
) -> None:
    await repo.set_setting("last_target", "removed")
    s = build(cfg, repo, notifier, site, proxy, clock, wall, specs)
    await s.start()
    try:
        assert s._last_target == "kitchen"
    finally:
        await s.shutdown()
    await repo.set_setting("last_target", "study")
    s = build(cfg, repo, notifier, site, proxy, clock, wall, specs)
    await s.start()
    try:
        assert s._last_target == "study"
    finally:
        await s.shutdown()


async def test_without_a_tv_the_user_is_told_to_add_one(
    cfg, repo, notifier, site, proxy, clock, wall
) -> None:
    s = build(cfg, repo, notifier, site, proxy, clock, wall, [])
    await s.start()
    try:
        assert s.default_target == "" and s.target_choices() == [] and s.rooms.find("в спальне") is None
        r = await clock.drive(s.play("onepiece"))
        assert not r.ok and r.text == t("error.no_targets")
        r = await clock.drive(s.play("onepiece", target="x"))
        assert r.text == t("error.no_targets") and s.tracker.state is State.IDLE
    finally:
        await s.shutdown()


async def test_the_started_notification_names_the_tv(cfg, repo, site, proxy, clock, wall, specs) -> None:
    from custom_components.jutsu_tv.fakes import FakeNotifier

    notifier = FakeNotifier({"playback_started": True, "playback_failed": True})
    s = build(cfg, repo, notifier, site, proxy, clock, wall, specs)
    await s.start()
    try:
        await clock.drive(s.play("onepiece", target="study"))
        assert notifier.sent == [
            t("notify.playback_started", title="Ван Пис", episode="1 серия", target="in the study")
        ]
        assert notifier.sent_kinds == ["playback_started"]
    finally:
        await s.shutdown()
