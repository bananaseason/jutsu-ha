"""Opening the state database inside Home Assistant reads no file in the event loop."""

from __future__ import annotations

import asyncio
from pathlib import Path

from homeassistant.core import HomeAssistant

from custom_components.jutsu_tv.db.repo import Repo


async def test_migrations_are_read_off_the_event_loop(
    hass: HomeAssistant, tmp_path: Path, monkeypatch
) -> None:
    in_loop: list[str] = []
    original = Path.read_text

    def read_text(self: Path, *args, **kwargs) -> str:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass  # a worker thread: fine
        else:
            in_loop.append(self.name)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    repo = await Repo.open(tmp_path / "state.db")
    await repo.close()
    assert in_loop == []
