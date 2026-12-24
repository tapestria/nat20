"""What a stat block's actions are made of: one action's own activities, and a
Multiattack's text read into the acts it allows.

A Multiattack carries no data but its sentence, in which Foundry's ``[[/item …]]``
tokens name the block's other actions by name, by label or by a mnemonic id::

    makes three [[/item Rend]] attacks. It can replace one attack with a use of
    [[/item .mmSleepBreath000]] or …

``read_multiattack`` turns it into ways to act, each a sequence of steps, and the
swaps its later sentences allow. Which of them a creature takes is
``monster_choice``'s to say.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, NamedTuple

from dnd5e_srd_data.schema.common import (
    AttackActivity,
    CastActivity,
    DamageActivity,
    SaveActivity,
)
from dnd5e_srd_data.schema.monster import MonsterActionKind

if TYPE_CHECKING:
    from dnd5e_srd_data.schema.common import Activity
    from dnd5e_srd_data.schema.monster import Monster, MonsterAction

_LOGGER = logging.getLogger(__name__)

MULTIATTACK_SLUG = "multiattack"


class Option(NamedTuple):
    """One action a Multiattack names, by slug, and the spell to cast with it: the
    id of the action's cast activity or the spell's name."""

    slug: str
    spell: str | None = None


class Step(NamedTuple):
    """``times`` times one of ``options``: "two attacks, using Slam or Force Bolt in
    any combination", "uses Roar"."""

    options: tuple[Option, ...]
    times: int
    #: An attack it "makes", which a swap can replace, not an action it "uses".
    attack: bool


class Swap(NamedTuple):
    """ "It can replace one attack with a use of …"."""

    options: tuple[Option, ...]
    #: How many attacks it takes the place of; ``None`` when any number of them
    #: can each be replaced.
    gives_up: int | None
    #: The slug of the only attack it can replace: "replace the Claw attack".
    only: str | None = None


class Multiattack(NamedTuple):
    ways: tuple[tuple[Step, ...], ...]
    swaps: tuple[Swap, ...] = ()


def resolved_activities(action: MonsterAction) -> list[Activity]:
    """What of ``action`` resolves when it is taken.

    Foundry's 2024 actions ship one attack as several ``AttackActivity`` variants
    (a base attack and an "Attack with Advantage"): modes to choose between, of which
    the first is taken. What follows the attack or save happens later or on a
    condition (the save a hit forces, a second failure, an escape check):
    ``MonsterAction.outcome`` says which of it the engine resolves, so none of it is
    kept here."""
    for at, activity in enumerate(action.activities):
        if isinstance(activity, (AttackActivity, SaveActivity)):
            return action.activities[: at + 1]
    return list(action.activities)


def multiattack_count(monster: Monster) -> int:
    """How many attacks ``monster``'s Multiattack makes, the actions it uses
    included; 1 for a monster without one."""
    action = next((a for a in monster.actions if a.slug == MULTIATTACK_SLUG), None)
    if action is None:
        return 1
    return sum(step.times for step in read_multiattack(monster, action).ways[0])


# ── Reading a Multiattack ───────────────────────────────────────────────────

_NUMBER_WORDS = ("one", "two", "three", "four", "five", "six", "seven", "eight")

# The corpus is not consistently spaced ("attacks.It can replace…"), so a period
# followed by whitespace or a capital letter ends a sentence, unless it sits inside
# an item token, whose id starts with one.
_SENTENCE_BREAK_RE = re.compile(r"\.(?:\s+|(?=[A-Z])|$)(?![^\[\]]*\]\])")

_ITEM = r"\[\[/item\s+(?P<ref>[^\]]*)\]\](?:\{(?P<label>[^}]*)\})?"

# What a clause is read by; every other word is skipped.
_WORD_RE = re.compile(
    rf"{_ITEM}|\b(?P<plain>Spellcasting)\b"
    r"|to cast (?P<spell>[A-Z][^(\[.]*?)(?= \(|\.|$| or \()"
    rf"|\b(?:(?P<uses>uses?)|(?P<twice>twice)|(?P<number>{'|'.join(_NUMBER_WORDS)}|\d+))\b",
    re.IGNORECASE,
)

# "…, or it makes two Hurl Flame attacks", "… or uses Holy Burst twice": another way
# to act, where "uses Reel or Fling" is a choice within one.
_OTHER_WAY_RE = re.compile(r",? or (?=it makes |uses )")

_REPLACES_RE = re.compile(
    r"replace (?:(?P<many>one|two|three|any) attacks?"
    rf"|the (?:{_ITEM}|(?P<plain>[\w ]+?)) attack) with (?P<rest>.*)",
    re.IGNORECASE,
)

# "makes as many Bite attacks as it has heads", beside the trait "The hydra has five
# heads".
_AS_MANY_RE = re.compile(r"\bas many\b.*\bas it has (?P<parts>\w+)")

# Foundry's mnemonic ids: ``mmRottingFist000`` is "Rotting Fist". An id that is a
# random key names nothing.
_MNEMONIC_ID_RE = re.compile(r"^\.?mm([A-Za-z]+?)0*$")
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z])(?=[A-Z])")
_CAST_ACTIVITY_RE = re.compile(r"^\.\w+\.Activity\.(\w+)$")

# The clause's "Hand Crossbow" is the wererat's "Hand Crossbow (Humanoid or Hybrid
# Form Only)".
_FORM_QUALIFIER_RE = re.compile(r"\s*\([^)]*\)\s*$")


def read_multiattack(monster: Monster, action: MonsterAction) -> Multiattack:
    """The ways ``action``'s text lets ``monster`` act and the swaps it allows.
    ``action`` is its Multiattack, or a Legendary Action that takes one of the
    block's own ("it makes one Rend attack").

    A text that names none of the block's actions ("makes two attacks") means any of
    its attacks that isn't limited; so does a name that isn't one of them."""
    by_name = {
        _FORM_QUALIFIER_RE.sub("", each.name).casefold(): each.slug
        for each in monster.actions
        if each.slug != MULTIATTACK_SLUG
    }
    main, *riders = _SENTENCE_BREAK_RE.split(action.description)
    ways = [
        steps
        for part in _OTHER_WAY_RE.split(main)
        # SRD 5.2 Clay Golem: "or it makes three Slam attacks if it used Hasten this
        # turn". The engine doesn't take Hasten.
        if " if it used " not in part and (steps := _read_steps(part, by_name))
    ]
    if (many := _AS_MANY_RE.search(main)) and ways:
        ways = [(ways[0][0]._replace(times=_count_of(monster, many["parts"])),)]
    if not ways and action.slug == MULTIATTACK_SLUG:
        _LOGGER.warning(
            "multiattack_names_no_action monster=%s description=%r",
            monster.slug,
            action.description,
        )
        number = next((m["number"] for m in _WORD_RE.finditer(main) if m["number"]), "one")
        ways = [(Step(_unlimited_attacks(monster), _number(number), True),)]
    swaps = [swap for rider in riders if (swap := _read_swap(rider, by_name)) is not None]
    return Multiattack(tuple(ways), tuple(swaps))


def _read_steps(clause: str, by_name: dict[str, str]) -> tuple[Step, ...]:
    """A number or "uses" opens a step; the actions named until the next one are its
    options."""
    steps: list[Step] = []
    for word in _WORD_RE.finditer(clause):
        if word["number"]:
            steps.append(Step((), _number(word["number"]), True))
        elif word["uses"]:
            steps.append(Step((), 1, False))
        elif not steps:
            steps.append(Step((), 1, True))
        if word["twice"]:
            steps[-1] = steps[-1]._replace(times=2)
        elif word["spell"] or word["ref"] or word["plain"]:
            steps[-1] = steps[-1]._replace(options=_with(steps[-1].options, word, by_name))
    return tuple(step for step in steps if step.options)


def _with(
    options: tuple[Option, ...], word: re.Match[str], by_name: dict[str, str]
) -> tuple[Option, ...]:
    """``options`` and the action ``word`` names, or the spell to cast with the last
    of them."""
    activity = _CAST_ACTIVITY_RE.match(word["ref"] or "")
    spell = activity[1] if activity else word["spell"]
    if spell:
        return (*options[:-1], options[-1]._replace(spell=spell.strip())) if options else ()
    slug = by_name.get(_name(word).casefold())
    return (*options, Option(slug)) if slug else options


def _name(word: re.Match[str]) -> str:
    named: str = word["label"] or word["plain"] or word["ref"]
    mnemonic = _MNEMONIC_ID_RE.match(named)
    return " ".join(_CAMEL_BOUNDARY_RE.split(mnemonic[1])) if mnemonic else named.strip()


def _read_swap(sentence: str, by_name: dict[str, str]) -> Swap | None:
    match = _REPLACES_RE.search(sentence)
    if match is None:
        return None
    # "(A) Weakening Breath or (B) Spellcasting to cast …", "a Tail attack": one act.
    options = tuple(o for step in _read_steps(match["rest"], by_name) for o in step.options)
    if not options:
        return None
    if match["many"]:
        many = match["many"].lower()
        return Swap(options, None if many == "any" else _number(many))
    return Swap(options, 1, by_name.get(_name(match).casefold()))


def _number(word: str) -> int:
    return int(word) if word.isdigit() else _NUMBER_WORDS.index(word.lower()) + 1


def _count_of(monster: Monster, parts: str) -> int:
    numbers = "|".join(_NUMBER_WORDS)
    for trait in monster.special_abilities:
        if found := re.search(rf"\bhas ({numbers}) {parts}\b", trait.description):
            return _number(found[1])
    return 1


def _unlimited_attacks(monster: Monster) -> tuple[Option, ...]:
    return tuple(
        Option(action.slug)
        for action in monster.actions
        if action.kind == MonsterActionKind.ACTION
        and not action.recharge
        and not action.uses_per_day
        and is_offensive(action.activities)
    )


def is_offensive(activities: Sequence[Activity]) -> bool:
    """Whether they attack, force a save or deal damage."""
    return any(isinstance(a, (AttackActivity, SaveActivity, DamageActivity)) for a in activities)


def is_spellcasting(action: MonsterAction) -> bool:
    """Whether all ``action`` does is cast one of its spells."""
    return bool(action.activities) and all(isinstance(a, CastActivity) for a in action.activities)
