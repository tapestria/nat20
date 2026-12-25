"""A character written out in full."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from dnd5e_engine import DerivedSheet, resolved_feature_activities
from dnd5e_engine.events import Ability
from dnd5e_engine.rest import FEATURE_USE_COUNTER_PREFIX
from dnd5e_engine.rules.character import ABILITY_NAME_BY_CODE
from nat20_bridge.models import full_ability

from glitnir_mcp import gear, grants, picks, srd
from glitnir_mcp.campaign import Character
from glitnir_mcp.owed import still_to_choose
from glitnir_mcp.prose import coins, signed
from glitnir_mcp.roster import (
    always_prepared,
    counted,
    refusal,
    sheet_of,
    spellbook,
    summary,
    title,
    without_a_slot,
)


def full_sheet(character: Character) -> str:
    """Everything the assistant needs to run the character, or to repair it."""
    if refusal(character):
        return "\n".join([summary(character), *_labeled(_saved(character)), _owned(character)])
    sheet, build = sheet_of(character), character.build
    scores = ", ".join(
        f"{ability.title()} {getattr(sheet.ability_scores, ability)} ({signed(modifier)})"
        for ability, modifier in sheet.ability_modifiers.items()
    )
    skills = [
        f"{skill.replace('_', ' ')}{' (Expertise)' if skill in sheet.skill_expertise else ''}"
        for skill in sorted(sheet.skill_proficiencies)
    ]
    rows = {
        "Subclass": title("subclasses", build.subclass_slug) if build.subclass_slug else "",
        "Background": title("backgrounds", build.background_slug) if build.background_slug else "",
        "Abilities": scores,
        "Proficiency Bonus": signed(sheet.proficiency_bonus),
        "Speed": ", ".join([f"{sheet.base_speed} ft", *_feet(sheet.movement_modes)]),
        "Senses": ", ".join(_feet(sheet.senses)),
        "Passive Perception": str(sheet.passive_perception),
        "Saving throws": ", ".join(full_ability(s) for s in sorted(sheet.save_proficiencies)),
        "Skills": ", ".join(skills),
        "Armor training": _armor_training(character, sheet),
        "Weapon proficiencies": ", ".join(_weapons(sheet.weapon_proficiencies)),
        "Resistant to": ", ".join(sheet.damage_resistances),
        "Immune to": ", ".join([*sheet.damage_immunities, *sheet.condition_immunities]),
        "Features": ", ".join(sheet.features),
        "Feats": ", ".join(sheet.feats),
        **_feature_uses(character, sheet),
        "Spellcasting": "; ".join(_spellcasting(character, sheet)),
        "Spells": ", ".join(character.spells),
        "Always prepared": ", ".join(always_prepared(character)),
        "Cast without a slot": _slotless(character),
        "Spellbook": ", ".join(spellbook(character)),
        "Weapon mastery": ", ".join(sheet.weapon_masteries),
        **picks.rows(character.picks),
        **_made_of(character),
        "Taken off the sheet": taken_off(character),
        "Still to choose": "; ".join(still_to_choose(character)),
    }
    return "\n".join([summary(character), *_labeled(rows), _owned(character)])


def taken_off(character: Character) -> str:
    """What the SRD turned out not to have, and what to do about it, or ""."""
    if not character.taken_off:
        return ""
    return (
        f"{', '.join(character.taken_off)} isn't in the SRD 5.2, so this server no longer has it. "
        "Tell the player, who chooses another spell for its place at the next level_up, or now: "
        f"call add_character with `replaces`: {character.name!r} and the new spell"
    )


def _made_of(character: Character) -> dict[str, str]:
    """The choices behind the numbers, as add_character takes them."""
    build = character.build
    scores = ", ".join(
        f"{ability} {score}"
        for ability, score in build.ability_scores.model_dump(by_alias=True).items()
    )
    method = f" ({character.score_method})" if character.score_method else ""
    choices = ", ".join(f"`{choice}`" for choice in (*build.selected_choices, *character.picks))
    return {
        "Ability scores before increases": f"{scores}{method}",
        "Choices": choices,
        "Hit Points by level": _hit_points(character),
        "House rule": character.house_rule,
    }


def _hit_points(character: Character) -> str:
    build = character.build
    if sum((build.classes or {}).values()) < 2:
        return ""
    if build.hp_mode == "fixed":
        return "the fixed value after level 1"
    results = "; ".join(
        f"{slug} {', '.join(map(str, rolls))}"
        for slug, rolls in (build.hp_rolls or {}).items()
        if rolls
    )
    return f"Hit Point Dice after level 1: {results}"


def _saved(character: Character) -> dict[str, str]:
    """What add_character was given, for a character it has to be called for again."""
    return {
        "Subclass": character.build.subclass_slug or "",
        "Background": character.build.background_slug or "",
        **_made_of(character),
        "Spells": ", ".join(character.spells),
        "Spellbook": ", ".join(character.spellbook),
    }


def _feet(measures: Any) -> list[str]:
    """ "darkvision 60 ft" for each sense or way to move there is."""
    return [f"{name} {feet} ft" for name, feet in measures if feet and not isinstance(feet, bool)]


def _armor_training(character: Character, sheet: DerivedSheet) -> str:
    trained = [
        kind for kind in ("light", "medium", "heavy", "shield") if kind in sheet.armor_training
    ]
    worn = [
        f"{srd.marked(slug)} is worn {lacking}"
        for slug in character.build.equipment
        if (lacking := gear.without_training(slug, sheet.armor_training))
    ]
    return "; ".join([", ".join(trained) or "none", *worn])


def _weapons(proficiencies: Iterable[str]) -> list[str]:
    """ "simple", where both the Melee and the Ranged ones are meant."""
    names = set(proficiencies)
    whole = []
    for kind in ("simple", "martial"):
        both = {f"{kind}_melee", f"{kind}_ranged"}
        if both <= names:
            names -= both
            whole.append(f"{kind} weapons")
    return [*whole, *sorted(name.replace("_", " ") for name in names)]


def _feature_uses(character: Character, sheet: DerivedSheet) -> dict[str, str]:
    """What is left of each feature with a number of uses. The engine counts the
    ones it resolves; the rest are the table's to count."""
    played = {feature for feature, _ in resolved_feature_activities()}
    left, own = [], []
    for slug, most in grants.feature_uses(character.build, sheet).items():
        spent = character.counters.get(FEATURE_USE_COUNTER_PREFIX + slug, {}).get("spent", 0)
        if slug in played:
            left.append(f"{slug} {most - spent}/{most}")
        else:
            own.append(f"{slug} {most}")
    return {
        "Feature uses left": ", ".join(left),
        "Uses the table counts itself, as no tool spends them": ", ".join(own),
    }


def _slotless(character: Character) -> str:
    """The spells cast without a slot, and how many of those casts are left."""
    return ", ".join(
        f"{spell} {left}/{total} until {grants.until(character.picks, spell)}"
        if total
        else f"{spell} at will"
        for spell, (left, total) in without_a_slot(character).items()
    )


def _spellcasting(character: Character, sheet: DerivedSheet) -> list[str]:
    """The save DC and attack bonus of each ability the character casts with."""
    dcs = spell_save_dcs(character, sheet)

    def numbers(code: Ability) -> str:
        name = ABILITY_NAME_BY_CODE[code]
        attack = sheet.proficiency_bonus + sheet.ability_modifiers[name]
        attack += _worn_bonus(character, "system.bonuses.rsak.attack")
        return f"{name.title()}, spell save DC {dcs[code]}, spell attack {signed(attack)}"

    own = _casts_with(character)
    found = [numbers(own)] if own else []
    for code in dcs:
        spells = [spell for spell, ability in sheet.spell_abilities.items() if ability == code]
        if spells and code != own:
            found.append(f"{', '.join(spells)} with {numbers(code)}")
    return found


def spell_save_dcs(character: Character, sheet: DerivedSheet) -> dict[Ability, int]:
    """The spell save DC with each ability the engine casts with: the first class's
    that has one, and the one chosen for each Magic Initiate spell."""
    casts_with = {_casts_with(character), *sheet.spell_abilities.values()}
    bonus = _worn_bonus(character, "system.bonuses.spell.dc")
    return {
        code: 8 + sheet.proficiency_bonus + sheet.ability_modifiers[name] + bonus
        for code, name in ABILITY_NAME_BY_CODE.items()
        if code in casts_with
    }


def _casts_with(character: Character) -> Ability | None:
    docs = [srd.lookup("classes", slug) for slug in character.build.classes or {}]
    return next((doc.spellcasting.ability for doc in docs if doc.spellcasting.ability), None)


def _worn_bonus(character: Character, key: str) -> int:
    effects = gear.roll_bonuses(character.id, character.build)
    values = [str(c.value) for e in effects for c in e.changes if c.key == key]
    return sum(int(value) for value in values if value.lstrip("+-").isdigit())


def _labeled(rows: dict[str, str]) -> list[str]:
    return [f"  {name}: {value}" for name, value in rows.items() if value]


def _owned(character: Character) -> str:
    rows = {
        "Carries": counted(character.build.equipment) or "nothing",
        "In the pack, not worn": counted(character.stowed),
        "Attuned to": counted(character.build.attuned_items),
        "Money": coins(character.copper),
    }
    return "\n".join(_labeled(rows))


def belongings(character: Character) -> str:
    """How the character stands and what it owns."""
    return f"{summary(character)}\n{_owned(character)}"


__all__ = ["belongings", "full_sheet", "spell_save_dcs", "taken_off"]
