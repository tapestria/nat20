"""Rulings: what the assistant decides when the rules engine can't.

They are a last resort. The server rolls their dice, limits how many a fight
takes, marks each one in the story and keeps it, so players see them and whoever
runs the server learns which rules are missing.
"""

from __future__ import annotations

import random
import re
import textwrap
from typing import Literal, get_args

from dnd5e_engine.events import DamageType

from glitnir_mcp import fights, npcs, srd
from glitnir_mcp.campaign import MAX_LIVING, Campaign, Character, Npc, RulingNote
from glitnir_mcp.dice import roll
from glitnir_mcp.errors import GameError

MAX_IN_A_FIGHT = 5
MAX_KEPT = 100
MAX_DICE = 20
MIN_REASON = 10
# Characters of what a house rule allows that the campaign keeps: the sheet has the rest.
_FACTS = 300

Kind = Literal["damage", "healing", "condition", "end_condition", "revive"]
# Not Exhaustion, which has levels, nor Grappled, which needs a grappler.
Condition = Literal[
    "blinded",
    "charmed",
    "deafened",
    "frightened",
    "incapacitated",
    "invisible",
    "paralyzed",
    "petrified",
    "poisoned",
    "prone",
    "restrained",
    "stunned",
    "unconscious",
]

_DICE = re.compile(r"(\d{1,2})d(?:4|6|8|10|12)(?:\+\d{1,2})?")


async def make(
    campaign: Campaign,
    *,
    target: str,
    kind: Kind,
    reason: str,
    rule: str | None,
    dice: str | None,
    damage_type: str | None,
    condition: Condition | None,
    rng: random.Random,
) -> str:
    why = in_a_sentence(reason)
    missing = _entry(rule) if rule else None
    if kind == "revive":
        text = _revive(campaign, target, why)
    else:
        amount, rolled = _rolled(dice, rng) if kind in ("damage", "healing") else (0, "")
        if kind == "damage" and damage_type not in get_args(DamageType):
            raise GameError(f"Name the damage_type: {', '.join(get_args(DamageType))}.")
        if kind in ("condition", "end_condition") and condition is None:
            raise GameError("Name the condition.")
        decided = {
            "kind": kind,
            "reason": f"{why}{rolled}",
            "amount": amount,
            "damage_type": damage_type if kind == "damage" else None,
            "condition": condition if kind in ("condition", "end_condition") else None,
        }
        text = await fights.rule(campaign, target, decided, most=MAX_IN_A_FIGHT)
    change = condition if condition and "condition" in kind else dice or ""
    what = " ".join(filter(None, [kind.replace("_", " "), change]))
    keep(campaign, RulingNote(text=f"{target}, {what}: {why}", rule=missing))
    return (
        f"{text}\nTell the players that this was your ruling, not a result of the rules, and why."
    )


def in_a_sentence(reason: str) -> str:
    why = " ".join(reason.split())
    if len(why) < MIN_REASON:
        raise GameError("Give the reason in a sentence: the players read it.")
    return why


def keep(campaign: Campaign, note: RulingNote) -> None:
    campaign.rulings = [*campaign.rulings, note][-MAX_KEPT:]


def allow(campaign: Campaign, character: Character, rule: str, facts: str) -> str:
    """Keep the house rule that allows ``facts`` where every player sees it."""
    facts = textwrap.shorten(facts, _FACTS, placeholder=" …")
    text = f"{character.name}, house rule: {rule} (against the rules: {facts})"
    keep(campaign, RulingNote(text=text, allows=character.id))
    return f"Kept as a house rule, for all to see in get_campaign. Against the rules: {facts}."


def _entry(name: str) -> str:
    for category in get_args(srd.Category):
        try:
            slug = srd.find(category, name)
        except GameError:
            continue
        return f"{'homebrew' if srd.is_own(category, slug) else category}/{slug}"
    raise GameError(
        f"No SRD entry {name[:60]!r}. Name the spell, item, feature, monster or rule whose text "
        "the server didn't apply, or leave `rule` out when no rule covers this."
    )


def _rolled(dice: str | None, rng: random.Random) -> tuple[int, str]:
    found = _DICE.fullmatch((dice or "").replace(" ", ""))
    if dice is None or found is None or not 1 <= int(found[1]) <= MAX_DICE:
        raise GameError(
            f"Give dice for the server to roll, such as 2d6 or 1d8+3: at most {MAX_DICE} dice."
        )
    result = roll(dice, rng)
    return result.total, f" (rolled {result.total}: {result.working})"


def _revive(campaign: Campaign, name: str, why: str) -> str:
    if campaign.fight is not None:
        raise GameError("A fight is running. The dead can come back once it is over.")
    character = campaign.someone(name)
    if not character.dead:
        raise GameError(f"{character.name} isn't dead.")
    if isinstance(character, Npc):
        npcs.revive(character)
    elif len(campaign.living()) >= MAX_LIVING:
        raise GameError(
            f"A campaign holds {MAX_LIVING} living characters, and this one has that many, so "
            f"{character.name} can't come back."
        )
    else:
        character.dead, character.hp = False, 1
    return (
        f"RULING on {character.name}, not from the rules engine: {why}\n"
        f"{character.name} is alive again with 1 HP."
    )


def listed(notes: list[RulingNote]) -> str:
    return "\n".join(
        f"- {note.text}" + (f" [not applied by the server: {note.rule}]" if note.rule else "")
        for note in notes
    )


__all__ = ["MAX_IN_A_FIGHT", "Condition", "Kind", "in_a_sentence", "keep", "listed", "make"]
