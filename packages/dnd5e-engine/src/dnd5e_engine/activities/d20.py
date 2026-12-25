"""F2 — the single SRD 5.2 D20 Test primitive (attack, save, check).

SRD 5.2 "Advantage and Disadvantage": when a roll is affected by any number
of advantage sources and any number of disadvantage sources at once, they
cancel out — the roll is made normally, regardless of how many of each kind
apply. Multiple sources of the *same* kind never stack.

Foundry parity: ``module/dice/d20-roll.mjs`` (``advantageMode`` selects
``kh``/``kl`` on a 2d20 formula rather than branching on separate rolls).

Purity boundary: this module imports nothing from
``orchestrator`` — it is a pure function of an RNG, a modifier, and a typed
set of advantage/disadvantage sources.

Draw discipline: normal mode consumes exactly one ``rng.randint(1, 20)``
call so pre-F2 seeded combat scenarios stay byte-identical; only
advantage/disadvantage mode consumes two. ``forced_natural`` (fumble/crit
test scaffolding, future rules hooks) consumes zero draws.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from dnd5e_engine.events import AdvantageMode, AdvantageSource


@dataclass(frozen=True)
class AdvantageSources:
    """The typed provenance of every advantage/disadvantage contribution
    feeding a single D20 Test. Order is not meaningful; presence is. ``causes``
    names them for a reader (``AttackRolled.causes``)."""

    advantage: tuple[AdvantageSource, ...] = ()
    disadvantage: tuple[AdvantageSource, ...] = ()
    causes: tuple[str, ...] = ()


@dataclass(frozen=True)
class D20Result:
    """The outcome of a single SRD 5.2 D20 Test.

    ``first`` is the FIRST d20 drawn (the only one in ``normal`` mode);
    ``kept`` is the face actually used for the total once
    advantage/disadvantage resolution has picked higher/lower. The two are
    equal in ``normal`` mode and whenever ``forced_natural`` is supplied.

    The field is deliberately NOT called ``natural``: ``AttackRolled.natural``
    is the KEPT die (the die the natural-20 crit / natural-1 fumble test
    reads), and two same-named fields meaning different things is a footgun.

    ``dice`` is every d20 drawn, in draw order: one in ``normal`` mode, two
    under advantage or disadvantage (the kept and the discarded one), none
    when ``forced_natural`` was supplied.
    """

    first: int
    kept: int
    modifier: int
    total: int
    mode: AdvantageMode
    sources: tuple[AdvantageSource, ...]
    dice: tuple[int, ...] = ()
    causes: tuple[str, ...] = ()


def resolve_mode(s: AdvantageSources) -> AdvantageMode:
    """SRD 5.2 "Advantage and Disadvantage": any advantage + any
    disadvantage cancel to normal, regardless of how many of each apply."""
    if s.advantage and s.disadvantage:
        return "normal"
    if s.advantage:
        return "advantage"
    if s.disadvantage:
        return "disadvantage"
    return "normal"


def roll_d20_test(
    rng: random.Random,
    modifier: int,
    sources: AdvantageSources,
    *,
    forced_natural: int | None = None,
) -> D20Result:
    """Resolve one SRD 5.2 D20 Test.

    Normal mode draws exactly one d20; advantage/disadvantage draws
    exactly two and keeps the higher/lower. ``forced_natural`` bypasses
    the RNG entirely (zero draws) and is used by callers that need to
    pin the natural roll (e.g. deterministic crit/fumble scaffolding).
    """
    mode = resolve_mode(sources)
    applied = sources.advantage + sources.disadvantage
    if forced_natural is not None:
        kept = first = int(forced_natural)
        dice: tuple[int, ...] = ()
    elif mode == "normal":
        kept = first = rng.randint(1, 20)
        dice = (first,)
    else:
        first, second = rng.randint(1, 20), rng.randint(1, 20)
        kept = max(first, second) if mode == "advantage" else min(first, second)
        dice = (first, second)
    total = kept + modifier
    return D20Result(first, kept, modifier, total, mode, applied, dice, sources.causes)
