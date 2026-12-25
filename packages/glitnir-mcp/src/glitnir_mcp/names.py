"""Finding a creature by its name: one rule for every tool."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

from glitnir_mcp.errors import GameError
from glitnir_mcp.srd import key


def matching(wanted: str, names: Mapping[str, str], *, part: bool = True) -> list[str]:
    """The ids of those whom ``wanted`` fits, given everyone's name by id. An exact name or
    id comes first. Then "goblin" is any numbered Goblin, and with ``part``, "Brenna" is
    Brenna Ironvow: first by how a name starts, then by any words of it."""
    said, words = wanted.strip().casefold(), key(wanted)
    if not words:
        return []
    ways: list[Callable[[str, str], bool]] = [
        lambda _, name: name.casefold() == said,
        lambda one, _: one.casefold() == said,
        lambda _, name: key(name) == words,
        lambda _, name: re.sub(r" \d+$", "", key(name)) == words,
    ]
    if part:
        ways += [
            lambda _, name: key(name).startswith(f"{words} "),
            lambda _, name: f" {words} " in f" {key(name)} ",
        ]
    for fits in ways:
        if found := [one for one, name in names.items() if fits(one, name)]:
            return found
    return []


def several(wanted: str, names: list[str]) -> GameError:
    return GameError(
        f"More than one creature is called {wanted[:60]!r}: {', '.join(names)}. Give the full name."
    )


__all__ = ["matching", "several"]
