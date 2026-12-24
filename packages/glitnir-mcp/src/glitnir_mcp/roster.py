"""Characters between fights: their numbers, checks, Hit Points and rests."""

from __future__ import annotations

import random
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, Literal, get_args

from dnd5e_engine import (
    BuildRefusedError,
    CharacterBuildSpec,
    CheckSpec,
    DerivedSheet,
    HitDicePool,
    PartyMemberSpec,
    RecoveryPeriod,
    derive_sheet,
    recover_feature_uses,
    recover_item_uses,
    recover_slotless_casts,
    resolve_check,
    resolve_short_rest,
)
from dnd5e_engine.events import DamageType
from dnd5e_engine.rest import (
    FEATURE_USE_COUNTER_PREFIX,
    ITEM_USE_COUNTER_PREFIX,
    SLOTLESS_CAST_COUNTER_PREFIX,
)
from dnd5e_engine.rules.skills import SKILL_ABILITIES
from nat20_bridge.models import ABILITY_ALIASES, BuildRequest, full_ability
from nat20_bridge.sheet import derive_sheet as build_member

from glitnir_mcp import gear, grants, picks, srd
from glitnir_mcp.campaign import Character
from glitnir_mcp.dice import roll
from glitnir_mcp.errors import GameError
from glitnir_mcp.prose import signed

_SHORT_REST: tuple[RecoveryPeriod, ...] = ("sr",)
# A Long Rest is a night: the uses that come back at a time of day come too.
_LONG_REST: tuple[RecoveryPeriod, ...] = ("lr", "sr", "day", "dawn", "dusk")


def _spec(build: BuildRequest) -> CharacterBuildSpec:
    """The engine's build spec. This reads no rules data, so whatever is wrong,
    such as a level above 20, is wrong with the build."""
    try:
        return build.to_build_spec()
    except ValueError as exc:
        raise BuildRefusedError(str(exc)) from exc


def derive(build: BuildRequest) -> DerivedSheet:
    """The numbers the rules derive from a build and its gear."""
    return gear.dressed(derive_sheet(_spec(build), loader=srd.library()), build)


def sheet_of(character: Character) -> DerivedSheet:
    """The numbers the rules derive from the character's choices and gear."""
    with _explained(character):
        for spell in (
            *character.spells,
            *character.spellbook,
            *picks.spells(character.picks),
        ):
            if srd.lookup("spells", spell) is None:
                raise BuildRefusedError(f"unknown spell: {spell!r}")
        sheet = derive(character.build)
    # Elemental Affinity: "You have Resistance to that damage type".
    given = picks.named(character.picks, "affinity")
    abilities = grants.spell_abilities(character.build, character.picks, sheet)
    return sheet.model_copy(
        update={
            "damage_resistances": tuple(dict.fromkeys([*sheet.damage_resistances, *given])),
            "spell_abilities": abilities,
        }
    )


@contextmanager
def _explained(character: Character) -> Iterator[None]:
    """A saved character can become one the rules refuse: an update may check a
    choice that nothing checked before. Say who, why, and how to repair it. Any
    other error is the server's: a broken data file is not the player's mistake."""
    try:
        yield
    except BuildRefusedError as exc:
        raise GameError(
            f"The rules don't accept {character.name} as saved: {exc}. To repair the character, "
            "call add_character with everything get_campaign shows for them, corrected, and "
            f"`replaces`: {character.name!r}. Leave `equipment` out, and they keep what they own. "
            "Give it only to correct what they carry or are attuned to, and then without what is "
            "in the pack."
        ) from exc


def refusal(character: Character) -> str | None:
    """Why the rules refuse the saved character and how to repair it, or ``None``."""
    try:
        sheet_of(character)
    except GameError as exc:
        return str(exc)
    return None


# ── spells a character has ───────────────────────────────────────────────────


def always_prepared(character: Character) -> list[str]:
    """The spells that come with the class, subclass, species, a feat or a
    feature, on top of the ones prepared."""
    sheet = derive(character.build)
    given = grants.prepared(character.build, character.picks, sheet)
    return list(dict.fromkeys([*given, *sheet.spell_abilities]))


def castable(character: Character) -> list[str]:
    """Every spell the character has prepared."""
    with _explained(character):
        return list(dict.fromkeys([*character.spells, *always_prepared(character)]))


def without_a_slot(character: Character) -> dict[str, tuple[int, int]]:
    """The spells cast without a slot: how many casts are left until a rest, and of
    how many. The ones cast at will have none to count."""
    sheet = derive(character.build)
    totals = grants.without_a_slot(character.build, character.picks, sheet)
    at_will = dict.fromkeys(grants.at_will(character.picks, sheet), (0, 0))
    counted = {
        spell: (max(0, total - _spent(character, spell)), total) for spell, total in totals.items()
    }
    return {**counted, **at_will}


def _spent(character: Character, spell: str) -> int:
    return character.counters.get(SLOTLESS_CAST_COUNTER_PREFIX + spell, {}).get("spent", 0)


def spellbook(character: Character) -> list[str]:
    """What is in a Wizard's book: at least the spells prepared from it. With another
    class that prepares spells, which of them came from the book isn't known."""
    classes = character.build.classes or {}
    if "wizard" not in classes:
        return []
    if any(
        srd.lookup("classes", slug).spellcasting.ability for slug in classes if slug != "wizard"
    ):
        return list(character.spellbook)
    return list(dict.fromkeys([*character.spellbook, *leveled(character.spells)]))


def leveled(spells: Iterable[str]) -> list[str]:
    """The spells that aren't cantrips."""
    return [spell for spell in spells if srd.lookup("spells", spell).level]


def settled(character: Character) -> Character:
    """The character with each spell in one place: one that is always prepared
    doesn't take up a place among the prepared ones, and stays in the book."""
    always = always_prepared(character)
    return character.model_copy(
        update={
            "spells": [spell for spell in character.spells if spell not in always],
            "spellbook": spellbook(character),
        }
    )


def member_spec(
    character: Character, *, zone_id: str, is_surprised: bool = False
) -> PartyMemberSpec:
    """The character as it enters a fight, with what it has left."""
    with _explained(character):
        member = build_member(
            _spec(character.build),
            name=character.name,
            entity_id=character.id,
            loader=srd.library(),
            hp_current=character.hp,
            spells_known=castable(character),
            zone_id=zone_id,
            initiative=None,
        )
    sheet = sheet_of(character)
    return member.model_copy(
        update={
            **sheet.ability_scores.model_dump(),
            "hp_max": sheet.hp_max,
            "ac": sheet.ac,
            "base_speed": sheet.base_speed,
            "senses": sheet.senses,
            "movement_modes": sheet.movement_modes,
            "damage_resistances": list(sheet.damage_resistances),
            "damage_immunities": list(sheet.damage_immunities),
            "condition_immunities": list(sheet.condition_immunities),
            "is_surprised": is_surprised,
            "spell_abilities": dict(sheet.spell_abilities),
            "slotless_casts": tuple(
                grants.without_a_slot(character.build, character.picks, sheet).elements()
            ),
            "at_will_casts": tuple(grants.at_will(character.picks, sheet)),
            "spell_slots": dict(character.spell_slots),
            "pact_slots": dict(character.pact_slots),
            "custom_counters": {key: dict(value) for key, value in character.counters.items()},
        }
    )


# ── writing a character out ──────────────────────────────────────────────────


def summary(character: Character) -> str:
    """One line: who it is and how it stands. It never fails, so that a fight
    can close and a campaign can be shown with a character the rules refuse."""
    classes = " / ".join(
        f"{title('classes', slug)} {level}"
        for slug, level in (character.build.classes or {}).items()
    )
    who = f"{character.name}: {title('species', character.build.species_slug)}, {classes}."
    if character.dead:
        return f"{who} Dead."
    try:
        sheet = sheet_of(character)
    except GameError as exc:
        return f"{who} {character.hp} HP. {exc}"
    parts = [f"{character.hp}/{sheet.hp_max} HP", f"AC {sheet.ac}", *_resources(character, sheet)]
    return f"{who} {', '.join(parts)}."


def title(category: srd.Category, slug: str) -> str:
    """The entry's name, or the slug of one the SRD no longer has."""
    entry = srd.lookup(category, slug)
    return slug if entry is None else str(entry.name)


def _resources(character: Character, sheet: DerivedSheet) -> list[str]:
    slots = [
        f"level {level}: {character.spell_slots.get(level, 0)}/{total}"
        for level, total in sorted(sheet.spell_slots.items())
        if total
    ]
    pact = [
        f"{character.pact_slots.get(level, 0)}/{total} at level {level}"
        for level, total in sorted(sheet.pact_slots.items())
        if total
    ]
    dice = " + ".join(
        f"{character.hit_dice.get(size, 0)}/{total} d{size}"
        for size, total in sorted(sheet.hit_dice.items(), reverse=True)
    )
    spent = [
        f"{key.partition(':')[2]} ({count['spent']} spent)"
        for key, count in character.counters.items()
        if count.get("spent")
    ]
    return [
        f"Hit Point Dice {dice}",
        *([f"spell slots {', '.join(slots)}"] if slots else []),
        *([f"Pact Magic slots {', '.join(pact)}"] if pact else []),
        *([f"used: {', '.join(spent)}"] if spent else []),
    ]


def counted(slugs: Iterable[str]) -> str:
    """ "javelin x4, rope": each thing once, with how many there are."""
    return ", ".join(
        f"{srd.marked(slug)} x{count}" if count > 1 else srd.marked(slug)
        for slug, count in Counter(slugs).items()
    )


# ── checks ───────────────────────────────────────────────────────────────────


def check(
    character: Character,
    *,
    kind: Literal["skill", "ability", "saving_throw"],
    name: str,
    dc: int | None,
    advantage: bool,
    disadvantage: bool,
    rng: random.Random,
) -> str:
    """Roll a check or a saving throw with the character's own numbers."""
    if character.dead:
        raise GameError(f"{character.name} is dead.")
    asked = _check_name(kind, name)
    sheet = sheet_of(character)
    clumsy = sheet.stealth_disadvantage and asked == "stealth"
    result = resolve_check(
        CheckSpec(
            kind=kind,
            ability_scores=sheet.ability_scores.model_dump(),
            proficient_skills=tuple(sheet.skill_proficiencies),
            proficient_saves=tuple(full_ability(s) for s in sheet.save_proficiencies),
            proficiency_bonus=sheet.proficiency_bonus,
            skill=asked if kind == "skill" else None,
            ability=None if kind == "skill" else asked,
            dc=dc,
            advantage=advantage,
            disadvantage=disadvantage or clumsy,
            expertise_skills=tuple(sheet.skill_expertise),
            jack_of_all_trades=sheet.jack_of_all_trades,
            reliable_talent=sheet.reliable_talent,
            active_effects=gear.check_bonuses(character.id, character.build),
            rng=rng,
        )
    )
    label = asked.replace("_", " ").title()
    what = {"skill": "check", "ability": "check", "saving_throw": "saving throw"}[kind]
    if kind == "skill":
        label = f"{SKILL_ABILITIES[asked].title()} ({label})"
    text = (
        f"{character.name}, {label} {what}: {result.roll_total} "
        f"(d20 {result.natural_roll} {signed(result.modifier)}"
        f"{_edge(advantage, disadvantage or clumsy)})"
    )
    if dc is None:
        text += ". No DC was given: compare it with your own."
    else:
        text += f", {'success' if result.success else 'failure'} against DC {dc}."
    return f"{text} Their armor gives Disadvantage on Stealth." if clumsy else text


def _edge(advantage: bool, disadvantage: bool) -> str:
    if advantage == disadvantage:
        return ", Advantage and Disadvantage cancel out" if advantage else ""
    return ", with Advantage" if advantage else ", with Disadvantage"


def _check_name(kind: str, name: str) -> str:
    key = re.sub(r"[\s-]+", "_", name.strip().lower())
    if kind == "skill":
        if key not in SKILL_ABILITIES:
            raise GameError(
                f"No skill called {name[:40]!r}. Skills: {', '.join(sorted(SKILL_ABILITIES))}. "
                "For a plain ability check use kind 'ability'."
            )
        return key
    ability = full_ability(key)
    if ability not in ABILITY_ALIASES.values():
        raise GameError(f"No ability called {name[:40]!r}. Use strength, dexterity and so on.")
    return ability


# ── Hit Points ───────────────────────────────────────────────────────────────


def change_hp(
    character: Character,
    *,
    kind: Literal["damage", "healing"],
    amount: str,
    damage_type: str | None,
    rng: random.Random,
) -> str:
    if character.dead:
        raise GameError(
            f"{character.name} is dead. Healing doesn't bring back the dead. If "
            "magic in the story does, use make_ruling with kind revive."
        )
    if damage_type is not None and damage_type not in get_args(DamageType):
        raise GameError(
            f"No damage type {damage_type[:40]!r}. Types: {', '.join(get_args(DamageType))}."
        )
    rolled = roll(amount, rng)
    total = max(0, rolled.total)
    top = sheet_of(character).hp_max
    before = character.hp
    if kind == "healing":
        character.hp = min(top, before + total)
        return (
            f"{character.name} regains {character.hp - before} HP (rolled {total}: "
            f"{rolled.working}). Now {character.hp}/{top} HP."
        )
    taken, why = _after_defenses(character, total, damage_type)
    text = f"{character.name} takes {taken} {damage_type or ''}".rstrip()
    text += f" damage (rolled {total}: {rolled.working}{why})."
    return f"{text} {_take(character, taken, top)}"


def _after_defenses(character: Character, amount: int, damage_type: str | None) -> tuple[int, str]:
    sheet = sheet_of(character)
    if damage_type in sheet.damage_immunities:
        return 0, ", Immunity"
    if damage_type in sheet.damage_resistances:
        return amount // 2, ", halved by Resistance"
    return amount, ""


def _take(character: Character, taken: int, top: int) -> str:
    before = character.hp
    character.hp = max(0, before - taken)
    if character.hp:
        return f"Now {character.hp}/{top} HP."
    if taken - before >= top:
        character.dead = True
        return f"The damage left over reaches their {top} HP maximum: {character.name} dies."
    if before == 0 and taken:
        return (
            f"{character.name} was already at 0 HP, so this is one failed Death Saving Throw, "
            "or two if it was a Critical Hit."
        )
    return f"{character.name} drops to 0 HP and falls Unconscious." if taken else "Now 0 HP."


# ── spells and items between fights ──────────────────────────────────────────


def cast(character: Character, spell: str, slot_level: int | None) -> str:
    """Spend the slot of a spell cast outside a fight, and give its text."""
    slug = srd.find("spells", spell)
    if slug not in castable(character):
        known = ", ".join(castable(character)) or "none"
        raise GameError(f"{character.name} doesn't have {slug} prepared. Known: {known}.")
    level = srd.lookup("spells", slug).level
    if level == 0:
        spent = "a cantrip, so no slot is spent"
    elif slot_level in (None, level) and (free := _cast_free(character, slug)):
        spent = free
    else:
        spent = _spend_slot(character, slug, level, slot_level)
    text = f"{character.name} casts {slug}: {spent}.\n{srd.text_of('spells', slug)}"
    if srd.lookup("spells", slug).duration.units == "inst":
        return text
    return (
        f"{text}\nThe sheet doesn't show what lasts, and a fight starts without it: keep track of "
        "it yourself. To count in a fight, the spell has to be cast there."
    )


def _cast_free(character: Character, slug: str) -> str:
    """Cast without a slot if a feature allows it, and say so, or ""."""
    free = without_a_slot(character)
    if slug not in free:
        return ""
    left, total = free[slug]
    if total and not left:
        return ""
    spent = _spent(character, slug) + 1
    if total:
        character.counters[SLOTLESS_CAST_COUNTER_PREFIX + slug] = {"spent": spent}
    return grants.slotless(character.picks, slug, total, spent)


def _spend_slot(character: Character, slug: str, level: int, wanted: int | None) -> str:
    if wanted is not None and wanted < level:
        raise GameError(f"{slug} needs a slot of level {level} or higher.")
    for kind, slots in (("Pact Magic", character.pact_slots), ("spell", character.spell_slots)):
        for size in sorted(slots):
            if slots[size] and (size == wanted if wanted else size >= level):
                slots[size] -= 1
                return f"one level {size} {kind} slot spent, {slots[size]} left"
    raise GameError(
        f"{character.name} has no slot {f'of level {wanted}' if wanted else f'for {slug}'} left."
    )


def use_item(character: Character, item: str) -> str:
    """Use up one potion, or one charge, outside a fight, and give the item's text."""
    slug = srd.find("items", item)
    copies = character.build.equipment.count(slug)
    if not copies:
        carried = counted(character.build.equipment) or "nothing"
        raise GameError(f"{character.name} doesn't carry {slug}. They carry: {carried}.")
    uses = srd.lookup("items", slug).uses
    if uses is None or not uses.max.strip().isdigit():
        left = "it isn't used up"
    else:
        key = ITEM_USE_COUNTER_PREFIX + slug
        spent = character.counters.get(key, {}).get("spent", 0) + 1
        remaining = int(uses.max) * (copies if uses.auto_destroy else 1) - spent
        if remaining < 0:
            raise GameError(f"{slug} has no uses left. A rest may bring them back.")
        character.counters[key] = {"spent": spent}
        discard_used_up(character)
        left = f"{remaining} left"
    return f"{character.name} uses {srd.marked(slug)}: {left}.\n{srd.text_of('items', slug)}"


# ── rests ────────────────────────────────────────────────────────────────────


def rest(
    character: Character,
    *,
    kind: Literal["short", "long"],
    dice: int,
    rng: random.Random,
) -> str:
    if character.dead:
        raise GameError(f"{character.name} is dead and can't rest.")
    if character.hp == 0:
        raise GameError(
            f"{character.name} is at 0 HP, and a rest needs at least 1. "
            "Heal them first. A Stable creature regains 1 HP after 1d4 hours."
        )
    sheet = sheet_of(character)
    if kind == "long":
        character.hp = sheet.hp_max
        character.hit_dice = dict(sheet.hit_dice)
        character.spell_slots = dict(sheet.spell_slots)
        _recover(character, _LONG_REST, rng)
        text = "all HP, Hit Point Dice and spell slots back"
    else:
        text = _spend_hit_dice(character, sheet, dice, rng)
        _recover(character, _SHORT_REST, rng)
    character.pact_slots = dict(sheet.pact_slots)
    return f"{character.name}: {text}.\n  {summary(character)}"


def _spend_hit_dice(
    character: Character, sheet: DerivedSheet, dice: int, rng: random.Random
) -> str:
    """Spend ``dice`` Hit Point Dice, the largest first."""
    left = sum(character.hit_dice.values())
    if dice > left:
        raise GameError(f"{character.name} has {left} Hit Point Dice left, not {dice}.")
    rolls: list[int] = []
    healed, wanted = 0, dice
    for size in sorted(character.hit_dice, reverse=True):
        available = character.hit_dice[size]
        spend = min(wanted, available)
        outcome = resolve_short_rest(
            HitDicePool(size, available, sheet.hit_dice[size]),
            spend,
            sheet.ability_modifiers["constitution"],
            rng=rng,
        )
        character.hit_dice[size] = outcome.dice_remaining
        healed += outcome.healed
        rolls += outcome.rolls
        wanted -= spend
    before = character.hp
    character.hp = min(sheet.hp_max, before + healed)
    if not dice:
        return "rested without spending Hit Point Dice"
    return (
        f"spent {dice} Hit Point Dice for {character.hp - before} HP "
        f"(each die with Constitution: {', '.join(map(str, rolls))})"
    )


def _recover(character: Character, periods: tuple[RecoveryPeriod, ...], rng: random.Random) -> None:
    """Give back the feature uses, item charges and slotless casts a rest restores."""
    counters = character.counters
    features = _recovery_rules(counters, FEATURE_USE_COUNTER_PREFIX, "features")
    items = _recovery_rules(counters, ITEM_USE_COUNTER_PREFIX, "items")
    for period in periods:
        for prefix, spent in (
            (FEATURE_USE_COUNTER_PREFIX, recover_feature_uses(counters, period, features, rng=rng)),
            (ITEM_USE_COUNTER_PREFIX, recover_item_uses(counters, period, items, rng=rng)),
            (SLOTLESS_CAST_COUNTER_PREFIX, recover_slotless_casts(counters, period)),
        ):
            for slug, count in spent.items():
                counters[prefix + slug]["spent"] = count
    for spell in picks.named(character.picks, "signature-spell"):
        counters.pop(SLOTLESS_CAST_COUNTER_PREFIX + spell, None)  # back after any rest
    character.counters = {key: count for key, count in counters.items() if any(count.values())}


def _recovery_rules(
    counters: dict[str, dict[str, int]], prefix: str, category: srd.Category
) -> dict[str, Any]:
    slugs = [key.removeprefix(prefix) for key in counters if key.startswith(prefix)]
    entries = {slug: srd.lookup(category, slug) for slug in slugs}
    return {
        slug: entry.uses.recovery
        for slug, entry in entries.items()
        if entry is not None and entry.uses is not None
    }


def discard_used_up(character: Character) -> list[str]:
    """Take the potions and other single-use items that were used out of the
    character's equipment. Returns their slugs, one for each copy."""
    gone: list[str] = []
    for key, count in list(character.counters.items()):
        if not key.startswith(ITEM_USE_COUNTER_PREFIX):
            continue
        slug = key.removeprefix(ITEM_USE_COUNTER_PREFIX)
        entry = srd.lookup("items", slug)
        uses = None if entry is None else entry.uses
        if uses is None or not uses.auto_destroy or not uses.max.strip().isdigit():
            continue
        copies, left = divmod(count.get("spent", 0), int(uses.max))
        gone += [slug] * copies
        character.counters[key] = {"spent": left}
    carried = list(character.build.equipment)
    for slug in gone:
        carried.remove(slug)
    character.build = character.build.model_copy(update={"equipment": tuple(carried)})
    return gone


__all__ = [
    "always_prepared",
    "cast",
    "castable",
    "change_hp",
    "check",
    "counted",
    "derive",
    "discard_used_up",
    "leveled",
    "member_spec",
    "refusal",
    "rest",
    "settled",
    "sheet_of",
    "spellbook",
    "summary",
    "title",
    "use_item",
    "without_a_slot",
]
