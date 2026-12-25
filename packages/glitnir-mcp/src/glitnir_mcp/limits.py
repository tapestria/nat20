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


class _Windows:
    """A window for each key, forgotten after a quiet minute."""

    def __init__(self, most: int) -> None:
        self._most = most
        self._by_key: dict[str, _Window] = {}

    def take(self, key: str, now: float) -> bool:
        if key not in self._by_key:
            for old, window in list(self._by_key.items()):
                window.forget(now)
                if not window.calls:
                    del self._by_key[old]
            self._by_key[key] = _Window(self._most, _MINUTE)
        return self._by_key[key].take(now)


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
        self._clock = clock
        self._callers = _Windows(calls_per_minute) if calls_per_minute is not None else None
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
        if self._callers is not None and not self._callers.take(key, self._clock()):
            raise GameError(f"Too many calls for this {kind}. Try again in a minute.")


class Viewers:
    """How often the pages of fights are asked for, apart from the tools' calls. A viewer asks
    20 times a minute at most, so one page takes 300 of them, and all together 1,000."""

    def __init__(
        self, *, of_a_page: int = 6_000, together: int = 20_000, for_none: int = 2_000
    ) -> None:
        self._pages, self._owners = _Windows(of_a_page), _Windows(of_a_page)
        self._together = _Window(together, _MINUTE)
        self._for_none = _Window(for_none, _MINUTE)

    def look(self, page: str, *, owns: bool = False) -> bool:
        """Whether one more request fits for this page, which exists. Its owner's are counted by
        themselves: no crowd may keep them from making the page private."""
        now = time.monotonic()
        if owns:
            return self._owners.take(page, now)
        return self._pages.take(page, now) and self._together.take(now)

    def guess(self) -> bool:
        """Whether one more fits for a page that doesn't exist. These are counted by
        themselves, so that whoever makes up codes closes no page."""
        return self._for_none.take(time.monotonic())


__all__ = ["Limits", "Viewers"]
