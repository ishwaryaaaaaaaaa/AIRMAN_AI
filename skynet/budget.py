"""Shared planning limits and bounded retries."""

from collections.abc import Callable
from typing import TypeVar

from skynet.clock import Clock
from skynet.models import Policy

T = TypeVar("T")

RETRYABLE_STATUS = {429, 503}


class Stop(Exception):
    """Planning must end now. `code` is a safe, stable diagnostic."""

    def __init__(self, state: str, code: str):
        super().__init__(code)
        self.state = state
        self.code = code


class ProviderError(Exception):
    """A failed call to the model provider or a dependency."""

    def __init__(
        self,
        kind: str,  # "http" | "timeout" | "malformed"
        status: int | None = None,
        retry_after: float | None = None,
        code: str | None = None,  # provider's short error code, never its text
    ):
        super().__init__(" ".join(str(p) for p in (kind, status, code) if p))
        self.code = code
        self.kind = kind
        self.status = status
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        return self.kind == "timeout" or (
            self.kind == "http" and self.status in RETRYABLE_STATUS
        )


class Budget:
    """One instance per run; every role draws from the same counters."""

    def __init__(self, policy: Policy, clock: Clock, seconds: float | None = None):
        self.policy = policy
        self.clock = clock
        self.model_calls = 0
        self.tool_calls = 0
        if seconds is None:
            seconds = policy.max_planning_seconds
        self._deadline = clock.monotonic() + seconds

    def remaining(self) -> float:
        return self._deadline - self.clock.monotonic()

    def check_deadline(self) -> None:
        if self.remaining() <= 0:
            raise Stop("failed", "DEADLINE_EXCEEDED")

    def use_model_call(self) -> None:
        self.check_deadline()
        if self.model_calls >= self.policy.max_model_calls:
            raise Stop("failed", "MODEL_BUDGET_EXHAUSTED")
        self.model_calls += 1

    def use_tool_call(self) -> None:
        self.check_deadline()
        if self.tool_calls >= self.policy.max_read_validation_tool_calls:
            raise Stop("failed", "TOOL_BUDGET_EXHAUSTED")
        self.tool_calls += 1

    def with_retries(
        self,
        call: Callable[[float], T],
        *,
        charge: Callable[[], None],
        on_attempt: Callable[[int, ProviderError | None], None],
    ) -> T:
        """Run call(timeout). Every attempt is charged; Retry-After is honoured."""
        for attempt in range(1, self.policy.max_retries_per_operation + 2):
            charge()
            try:
                result = call(self.remaining())
            except ProviderError as error:
                on_attempt(attempt, error)
                if not error.retryable or attempt > self.policy.max_retries_per_operation:
                    raise
                wait = error.retry_after
                if wait is None:
                    wait = float(attempt)
                if wait >= self.remaining():
                    raise Stop("failed", "DEADLINE_EXCEEDED") from error
                self.clock.sleep(wait)
            else:
                on_attempt(attempt, None)
                self.check_deadline()  # a late answer is not accepted
                return result
        raise AssertionError("unreachable")
