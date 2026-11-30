"""Seeking in the running episode: POST /seek, the universal player's media_seek, «перемотай на 10:00» / «вперёд 30» /
«назад 30», the TV's own seeks pushed at once (the media card must not keep extrapolating an old position)."""

from __future__ import annotations

import pytest

from custom_components.jutsu_tv.core.commands import parse
from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.fakes import FakeClock, FakeNotifier
from custom_components.jutsu_tv.i18n import t

PLAYER = "player"


def last_entity(notifier: FakeNotifier, entity: str) -> dict:
    return next(s["entities"][entity] for s in reversed(notifier.states) if entity in s.get("entities", {}))


@pytest.mark.parametrize(
    ("text", "number", "relative"),
    [
        ("перемотай на 10:00", 600, False),
        ("Перемотай на 1:02:03", 3723, False),
        ("вперёд 30", 30, True),
        ("назад 30", -30, True),
        ("назад 2 минуты", -120, True),
        ("перемотай вперёд на 1:30", 90, True),
        ("отмотай на 30 секунд", -30, True),
        ("промотай 2 минуты", 120, True),
        ("перемотай на тридцать секунд", 30, True),
    ],
)
def test_seek_grammar(text: str, number: int, relative: bool) -> None:
    cmd = parse(text)
    assert (cmd.kind, cmd.number, cmd.relative) == ("seek", number, relative)


def test_not_a_seek() -> None:
    assert parse("назад").kind == "prev" and parse("30").kind == "pick" and parse("ван пис 30").kind == "play"


async def test_seek_on_dlna_and_cast_pushes_the_new_position(
    service: Service, clock: FakeClock, notifier: FakeNotifier
) -> None:
    assert (await service.seek(600)).text == t("pause.nothing")  # nothing plays
    await clock.drive(service.play("onepiece"))
    dlna = service.targets["living_room"].players[0]
    await clock.run(10)  # a couple of polls: the duration (600 s here) is known
    r = await service.seek(300)
    assert r.ok and r.text == t("seek.done", position="05:00") and ("seek", 300) in dlna.calls
    child = last_entity(notifier, PLAYER)["attributes"]
    assert child["media_position"] == 300 and child["supported_features"] == 2  # pushed at once, draggable
    r = await service._dispatch(parse("назад 30"), "c1")  # the real grammar → the dispatch
    assert r.ok and dlna.calls[-1] == ("seek", 270)
    r = await service._dispatch(parse("перемотай на 9:59:00"), "c1")  # clamped before the end
    assert r.ok and dlna.calls[-1][1] == service.tracker.session.duration_s - 5
    await service.stop()
    await clock.drive(service.play("naruto", target="bedroom"))
    cast = service.targets["bedroom"].players[0]
    assert (await service.seek(174)).ok and cast.calls[-1] == ("seek", 174)


async def test_seek_unsupported_or_refused(
    service: Service, clock: FakeClock, notifier: FakeNotifier
) -> None:
    await clock.drive(service.play("onepiece"))
    player = service.tracker.player
    player.supports_seek = False  # the LG browser launch
    r = await service.seek(600)
    assert not r.ok and r.text == t("seek.unsupported")
    await service.push_state()
    assert last_entity(notifier, PLAYER)["attributes"]["supported_features"] == 0  # the bar is not draggable
    player.supports_seek = True

    async def broken(position_s: int) -> None:
        raise RuntimeError("UPnP 711")

    player.seek = broken
    r = await service.seek(600)
    assert not r.ok and r.text == t("seek.failed")


async def test_a_seek_on_the_tv_itself_is_pushed_on_the_next_poll(
    service: Service, clock: FakeClock, notifier: FakeNotifier
) -> None:
    await clock.drive(service.play("onepiece"))
    dlna = service.targets["living_room"].players[0]
    await clock.run(10)
    pushes = len(notifier.states)
    await clock.run(5)
    assert len(notifier.states) == pushes  # an ordinary poll pushes nothing
    await dlna.seek(400)  # the remote / the cast app jumped
    await clock.run(5)
    assert len(notifier.states) > pushes
    assert last_entity(notifier, PLAYER)["attributes"]["media_position"] >= 400
