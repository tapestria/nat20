"""How many calls a public server takes. One player's own server has no limits."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Literal

from glitnir_mcp.errors import GameError

_MINUTE = 60.0


class _Window:
    """At most ``most`` calls in any ``seconds``."""

    def __init__(self, most: int, seconds: float) -> None:
        self.most = most
        self.seconds = seconds
        self.calls: deque[float] = deque()

    def take(self, now: float) -> bool:
        self.forget(now)
        if len(self.calls) >= self.most:
            return False
        self.calls.append(now)
        return True

    def forget(self, now: float) -> None:
        while self.calls and self.calls[0] <= now - self.seconds:
            self.calls.popleft()


class Limits:
    """Counts in memory, for one server process: calls for each account, or for each
    campaign without accounts, and new campaigns for everyone together."""

    def __init__(
        self,
        *,
        calls_per_minute: int | None,
        campaigns_per_minute: int | None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._calls_per_minute = calls_per_minute
        self._clock = clock
        self._callers: dict[str, _Window] = {}
        self._new = (
            _Window(campaigns_per_minute, _MINUTE) if campaigns_per_minute is not None else None
        )

    @classmethod
    def none(cls) -> Limits:
        return cls(calls_per_minute=None, campaigns_per_minute=None)

    def new_campaign(self) -> None:
        if self._new is not None and not self._new.take(self._clock()):
            raise GameError("Too many new campaigns right now. Try again in a minute.")

    def call(self, kind: Literal["account", "campaign"], key: str) -> None:
        if self._calls_per_minute is None:
            return
        now = self._clock()
        if key not in self._callers:
            self._drop_quiet(now)
            self._callers[key] = _Window(self._calls_per_minute, _MINUTE)
        if not self._callers[key].take(now):
            raise GameError(f"Too many calls for this {kind}. Try again in a minute.")

    def _drop_quiet(self, now: float) -> None:
        """Forget those with no call in the last minute."""
        for key, window in list(self._callers.items()):
            window.forget(now)
            if not window.calls:
                del self._callers[key]


__all__ = ["Limits"]
