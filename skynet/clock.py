"""Injectable time. Production uses SystemClock; tests use FixedClock."""

from datetime import datetime, timedelta, timezone
from typing import Protocol

IST = timezone(timedelta(hours=5, minutes=30))
FIXTURE_NOW = datetime(2026, 12, 1, 10, 30, tzinfo=IST)


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(IST)


class FixedClock:
    def __init__(self, start: datetime = FIXTURE_NOW):
        if start.tzinfo is None:
            raise ValueError("clock time must be offset-aware")
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, **delta: float) -> None:
        self._now += timedelta(**delta)
