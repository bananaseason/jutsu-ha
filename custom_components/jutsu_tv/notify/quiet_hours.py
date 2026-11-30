"""Quiet-hours window (default 00:00–08:00) and the morning-digest decision."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta


def parse_time(value: str) -> time:
    hh, mm = value.strip().split(":")
    return time(int(hh), int(mm))


@dataclass(frozen=True)
class QuietHours:
    start: time
    end: time

    @classmethod
    def parse(cls, window: list[str] | tuple[str, str] | None) -> QuietHours | None:
        if not window or len(window) != 2:
            return None
        start, end = parse_time(window[0]), parse_time(window[1])
        if start == end:
            return None
        return cls(start, end)

    def contains(self, now: datetime) -> bool:
        t = now.time().replace(second=0, microsecond=0)
        if self.start < self.end:
            return self.start <= t < self.end
        return t >= self.start or t < self.end  # window wraps over midnight

    def end_after(self, now: datetime) -> datetime:
        """The next moment the quiet window ends at or after `now`."""
        end_today = datetime.combine(now.date(), self.end, tzinfo=now.tzinfo)
        return end_today if end_today > now else end_today + timedelta(days=1)


def is_digest_due(now: datetime, digest_time: time, last_digest_on: date | None) -> bool:
    """True once per day, at or after `digest_time`, when no digest was sent today."""
    if last_digest_on is not None and last_digest_on >= now.date():
        return False
    return now.time() >= digest_time
