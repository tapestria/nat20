"""Dice expressions a player types: ``2d6+3``, ``d20``, ``4d6kh3``, ``1d8+1d6-1``.

The engine's own parser has no limit on the number of dice and does not report
the faces, so a public server needs this one.
"""

from __future__ import annotations

import random
import re
import secrets
from dataclasses import dataclass

from glitnir_mcp.errors import GameError

MAX_DICE = 100
MAX_SIDES = 1000
MAX_NUMBER = 1_000_000

_TERM_RE = re.compile(r"([+-]?)(?:(\d{0,4})d(\d{1,5})(?:(kh|kl)(\d{1,4}))?|(\d{1,7}))")


@dataclass(frozen=True)
class Roll:
    """A rolled expression: its total and the working, dice faces included."""

    total: int
    working: str


def new_rng() -> random.Random:
    """A generator nobody can predict: seeded from the system's randomness."""
    return random.Random(secrets.randbits(64))


def roll(expression: str, rng: random.Random) -> Roll:
    """Roll ``expression``. Raises ``GameError`` for one it can't read or that
    is over the limits, before any die is rolled."""
    terms = _parse(expression)
    total = 0
    working: list[str] = []
    for sign, count, sides, keep, kept, number in terms:
        if sides is None:
            value, text = number, str(number)
        else:
            value, text = _roll_dice(count, sides, keep, kept, rng)
        total += -value if sign == "-" else value
        working.append(f"{sign} {text}" if working or sign == "-" else text)
    return Roll(total=total, working=" ".join(working))


_Term = tuple[str, int, int | None, str, int, int]


def _parse(expression: str) -> list[_Term]:
    if re.search(r"\d\s+\d", expression):  # Run together they would read as another number.
        raise GameError(f"{expression[:60]!r} is several rolls. Make one call for each.")
    text = re.sub(r"\s+", "", expression.lower())
    terms: list[_Term] = []
    position = 0
    while position < len(text):
        match = _TERM_RE.match(text, position)
        if match is None or (terms and not match[1]):
            raise GameError(
                f"Can't read the dice {expression[:60]!r}. Write it like 2d6+3 or 4d6kh3."
            )
        terms.append(_term(match))
        position = match.end()
    if not terms:
        raise GameError("No dice given. Write them like 2d6+3 or d20.")
    if sum(count for _, count, sides, *_ in terms if sides is not None) > MAX_DICE:
        raise GameError(f"At most {MAX_DICE} dice in one roll.")
    return terms


def _term(match: re.Match[str]) -> _Term:
    sign = match[1] or "+"
    if match[3] is None:
        number = int(match[6])
        if number > MAX_NUMBER:
            raise GameError(f"Numbers go up to {MAX_NUMBER}.")
        return sign, 0, None, "", 0, number
    count, sides = int(match[2] or 1), int(match[3])
    kept = int(match[5]) if match[4] else count
    if count < 1 or not 1 <= sides <= MAX_SIDES or not 1 <= kept <= count:
        raise GameError(
            f"Can't roll {match[0]}: use at least one die, 1 to {MAX_SIDES} sides, "
            "and keep no more dice than are rolled."
        )
    return sign, count, sides, match[4] or "", kept, 0


def _roll_dice(count: int, sides: int, keep: str, kept: int, rng: random.Random) -> tuple[int, str]:
    faces = [rng.randint(1, sides) for _ in range(count)]
    counted = faces
    if keep:
        counted = sorted(faces, reverse=keep == "kh")[:kept]
    label = f"{count}d{sides}{f'{keep}{kept}' if keep else ''}"
    return sum(counted), f"{label} ({', '.join(map(str, faces))})"


__all__ = ["MAX_DICE", "Roll", "new_rng", "roll"]
