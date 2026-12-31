"""Per-request counters shared with the database thread via its copied context."""

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import perf_counter


@dataclass
class Elapsed:
    intervals: list[tuple[float, float | None]] = field(default_factory=list)

    def measure[**P, T](self, call: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        start = perf_counter()
        self.intervals.append((start, None))
        try:
            return call(*args, **kwargs)
        finally:
            self.intervals[-1] = (start, perf_counter())

    def milliseconds(self, end: float) -> float:
        # Cancellation can stop the request while the database thread is still busy.
        return 1000 * sum(
            min(stop, end) - start if stop is not None else end - start
            for start, stop in self.intervals.copy() if start < end
        )


@dataclass
class KeyCheckTiming:
    acquire: Elapsed = field(default_factory=Elapsed)
    query: Elapsed = field(default_factory=Elapsed)
    key_prefix: str | None = None


current_key_check = ContextVar[KeyCheckTiming | None]("current_key_check", default=None)
