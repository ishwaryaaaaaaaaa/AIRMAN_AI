"""Injectable time.

now() is the domain time used for evidence age and approvals. monotonic() and
sleep() drive budgets and retry waits. Tests use FixedClock, where sleeping only
moves the fake time forward.
"""

import time
from datetime import datetime, timedelta, timezone
from typing import Protocol

IST = timezone(timedelta(hours=5, minutes=30))
FIXTURE_NOW = datetime(2026, 12, 1, 10, 30, tzinfo=IST)


class Clock(Protocol):
    def now(self) -> datetime: ...
    def monotonic(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    """Production time."""

    def now(self) -> datetime:
        return datetime.now(IST)

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class ScenarioClock(SystemClock):
    """Starts at the fixture time and then runs at real speed, for local demos."""

    def __init__(self, start: datetime = FIXTURE_NOW):
        self._start = start
        self._began = time.monotonic()

    def now(self) -> datetime:
        return self._start + timedelta(seconds=time.monotonic() - self._began)


class FixedClock:
    def __init__(self, start: datetime = FIXTURE_NOW):
        if start.tzinfo is None:
            raise ValueError("clock time must be offset-aware")
        self._now = start
        self._elapsed = 0.0
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._elapsed

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.advance(seconds=seconds)

    def advance(self, **delta: float) -> None:
        step = timedelta(**delta)
        self._now += step
        self._elapsed += step.total_seconds()
