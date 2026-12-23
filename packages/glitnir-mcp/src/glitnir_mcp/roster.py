"""Characters between fights: making them, checks, Hit Points and rests."""

from __future__ import annotations

import random
import re
from collections import Counter
from collections.abc import Iterable
from typing import Any, Literal, get_args

from dnd5e_engine import (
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
from nat20_bridge.encounter import sanitize_name
from nat20_bridge.models import ABILITY_ALIASES, BuildRequest, full_ability, slugify
from nat20_bridge.sheet import derive_sheet as build_member

from glitnir_mcp import gear, srd
from glitnir_mcp.campaign import Campaign, Character
from glitnir_mcp.dice import roll
from glitnir_mcp.errors import GameError
from glitnir_mcp.prose import coins, signed

MAX_LIVING = 6
MAX_CHARACTERS = 20

_SHORT_REST: tuple[RecoveryPeriod, ...] = ("sr",)
# A Long Rest is a night: the uses that come back at a time of day come too.
_LONG_REST: tuple[RecoveryPeriod, ...] = ("lr", "sr", "day", "dawn", "dusk")


def _sheet(build: BuildRequest) -> DerivedSheet:
    return gear.dressed(derive_sheet(build.to_build_spec(), loader=srd.library()), build)


def sheet_of(character: Character) -> DerivedSheet:
    """The numbers the rules derive from the character's choices and gear."""
    return _sheet(character.build)


# ── making a character ───────────────────────────────────────────────────────


def resolve_build(
    *,
    species: str,
    class_levels: dict[str, int],
    ability_scores: Any,
    subclass: str | None,
    background: str | None,
    equipment: list[str],
    attuned_items: list[str],
    choices: list[str],
) -> BuildRequest:
    """A build with every name turned into the slug the rules data uses."""
    return BuildRequest(
        species_slug=srd.find("species", species),
        classes={srd.find("classes", name): level for name, level in class_levels.items()},
        subclass_slug=srd.find("subclasses", subclass) if subclass else None,
        ability_scores=ability_scores,
        background_slug=srd.find("backgrounds", background) if background else None,
        equipment=tuple(srd.find("items", item) for item in equipment),
        attuned_items=tuple(srd.find("items", item) for item in attuned_items),
        selected_choices=tuple(choices),
    )


def add(
    campaign: Campaign,
    *,
    name: str,
    build: BuildRequest,
    spells: list[str],
    replaces: str | None = None,
) -> Character:
    """Put a new character in the campaign, at full strength."""
    if campaign.fight is not None:
        raise GameError("A fight is running. Finish it, or close it with end_fight, first.")
    shown = sanitize_name(name)
    if not slugify(shown):
        raise GameError("Give the character a name with letters in it.")
    old = campaign.character(replaces) if replaces else None
    others = [c for c in campaign.characters if c is not old]
    if any(c.name.casefold() == shown.casefold() for c in others):
        raise GameError(
            f"{shown} is already in this campaign. To correct that character, call "
            "add_character again with `replaces`."
        )
    if len([c for c in others if not c.dead]) >= MAX_LIVING or len(others) >= MAX_CHARACTERS:
        raise GameError(
            f"A campaign holds {MAX_LIVING} living characters and {MAX_CHARACTERS} in all. "
            "Use `replaces` to change one."
        )
    known = [srd.find("spells", spell) for spell in spells]
    if old is not None and not build.equipment:
        build = build.model_copy(
            update={
                "equipment": old.build.equipment,
                "attuned_items": build.attuned_items or old.build.attuned_items,
            }
        )
    try:
        sheet = _sheet(build)
    except ValueError as exc:
        raise GameError(f"The rules refuse this character: {exc}") from exc
    character = Character(
        id=old.id if old else _free_id(shown, others),
        name=shown,
        build=build,
        spells=list(dict.fromkeys(known)),
        hp=sheet.hp_max,
        spell_slots=dict(sheet.spell_slots),
        pact_slots=dict(sheet.pact_slots),
        hit_dice=dict(sheet.hit_dice),
        stowed=old.stowed if old else [],
        copper=old.copper if old else 0,
    )
    campaign.characters = [character if c is old else c for c in campaign.characters]
    if old is None:
        campaign.characters.append(character)
    return character


def _free_id(name: str, others: list[Character]) -> str:
    base = f"char:{slugify(name)}"
    taken = {c.id for c in others}
    numbered = (f"{base}-{n}" for n in range(2, MAX_CHARACTERS + 3))
    return base if base not in taken else next(i for i in numbered if i not in taken)


def member_spec(
    character: Character, *, zone_id: str, is_surprised: bool = False
) -> PartyMemberSpec:
    """The character as it enters a fight, with what it has left."""
    member = build_member(
        character.build.to_build_spec(),
        name=character.name,
        entity_id=character.id,
        loader=srd.library(),
        hp_current=character.hp,
        spells_known=character.spells,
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
            "spell_slots": dict(character.spell_slots),
            "pact_slots": dict(character.pact_slots),
            "custom_counters": {key: dict(value) for key, value in character.counters.items()},
        }
    )


# ── writing a character out ──────────────────────────────────────────────────


def summary(character: Character) -> str:
    """One line: who it is and how it stands."""
    sheet = sheet_of(character)
    classes = " / ".join(
        f"{srd.lookup('classes', slug).name} {level}"
        for slug, level in (character.build.classes or {}).items()
    )
    species = srd.lookup("species", character.build.species_slug).name
    if character.dead:
        return f"{character.name}: {species}, {classes}. Dead."
    parts = [f"{character.hp}/{sheet.hp_max} HP", f"AC {sheet.ac}", *_resources(character, sheet)]
    return f"{character.name}: {species}, {classes}. {', '.join(parts)}."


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


def full_sheet(character: Character) -> str:
    """Everything the assistant needs to run the character."""
    sheet = sheet_of(character)
    scores = ", ".join(
        f"{ability.title()} {getattr(sheet.ability_scores, ability)} ({signed(modifier)})"
        for ability, modifier in sheet.ability_modifiers.items()
    )
    skills = [
        f"{skill.replace('_', ' ')}{' (Expertise)' if skill in sheet.skill_expertise else ''}"
        for skill in sorted(sheet.skill_proficiencies)
    ]
    rows = {
        "Abilities": scores,
        "Proficiency Bonus": signed(sheet.proficiency_bonus),
        "Speed": f"{sheet.base_speed} ft",
        "Passive Perception": str(sheet.passive_perception),
        "Saving throws": ", ".join(full_ability(s) for s in sorted(sheet.save_proficiencies)),
        "Skills": ", ".join(skills),
        "Resistant to": ", ".join(sheet.damage_resistances),
        "Immune to": ", ".join([*sheet.damage_immunities, *sheet.condition_immunities]),
        "Features": ", ".join(sheet.features),
        "Feats": ", ".join(sheet.feats),
        "Spells": ", ".join(character.spells),
    }
    lines = [f"  {name}: {value}" for name, value in rows.items() if value]
    return "\n".join([summary(character), *lines, _owned(character)])


def _owned(character: Character) -> str:
    rows = {
        "Carries": counted(character.build.equipment) or "nothing",
        "In the pack, not worn": counted(character.stowed),
        "Attuned to": ", ".join(character.build.attuned_items),
        "Money": coins(character.copper),
    }
    return "\n".join(f"  {name}: {value}" for name, value in rows.items() if value)


def belongings(character: Character) -> str:
    """How the character stands and what it owns."""
    return f"{summary(character)}\n{_owned(character)}"


def counted(slugs: Iterable[str]) -> str:
    """ "javelin x4, rope": each thing once, with how many there are."""
    return ", ".join(
        f"{slug} x{count}" if count > 1 else slug for slug, count in Counter(slugs).items()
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
    if slug not in character.spells:
        known = ", ".join(character.spells) or "none"
        raise GameError(f"{character.name} doesn't have {slug} prepared. Known: {known}.")
    level = srd.lookup("spells", slug).level
    if level == 0:
        spent = "a cantrip, so no slot is spent"
    else:
        spent = _spend_slot(character, slug, level, slot_level)
    return f"{character.name} casts {slug}: {spent}.\n{srd.text_of('spells', slug)}"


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
        carried = ", ".join(character.build.equipment) or "nothing"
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
    return f"{character.name} uses {slug}: {left}.\n{srd.text_of('items', slug)}"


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
        uses = srd.lookup("items", slug).uses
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
    "MAX_CHARACTERS",
    "MAX_LIVING",
    "add",
    "belongings",
    "cast",
    "change_hp",
    "check",
    "counted",
    "discard_used_up",
    "full_sheet",
    "member_spec",
    "resolve_build",
    "rest",
    "sheet_of",
    "summary",
    "use_item",
]
