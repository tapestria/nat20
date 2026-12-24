"""What the things a character wears and carries change about it.

The engine counts armor and a weapon's own bonus. The rest of what magic items
give for as long as they are worn (a Ring of Protection's Armor Class, Gauntlets
of Ogre Power's Strength) it leaves to its host, which is this module.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator
from typing import Any, get_args

from dnd5e_engine import BuildRefusedError, DerivedSheet
from dnd5e_engine.activities.passive_stats import DerivedPassiveStats, interpret_passive_stats
from dnd5e_engine.rules.character import AbilityName, armor_class, armor_speed_penalty
from dnd5e_engine.rules.dice import ability_modifier
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectChange, EffectSource
from dnd5e_srd_data.schema.common import PassiveEffectChange
from nat20_bridge.models import BuildRequest

from glitnir_mcp import srd

_ADD, _CAP, _UPGRADE = 2, 3, 4
_ABILITIES: dict[str, AbilityName] = {
    f"system.abilities.{name[:3]}.value": name for name in get_args(AbilityName)
}
_AC = "system.attributes.ac.bonus"
_HP_PER_LEVEL = "system.attributes.hp.bonuses.level"
# Bonuses to rolls: the engine adds them to each roll of a fight.
_ROLLS = ("system.bonuses.", "system.skills.")
_CHECKS = "system.bonuses.abilities.check"
# SRD items whose wearer always has Advantage on the checks with a skill. The data says so
# only in words. Eyes of the Eagle and the like are not here: theirs hangs on sight.
ADVANTAGE_ON = {
    "awareness-ioun-stone": "prc",
    "boots-of-elvenkind": "ste",
    "cloak-of-elvenkind": "ste",
    "cloak-of-the-bat": "ste",
    "quarterstaff-of-the-acrobat": "acr",
    "rod-of-alertness": "prc",
    "sentinel-shield": "prc",
}
# The same for "Advantage on saving throws against spells".
AGAINST_SPELLS = frozenset(
    {
        "holy-avenger",
        "mantle-of-spell-resistance",
        "ring-of-spell-turning",
        "robe-of-the-archmagi",
        "scarab-of-protection",
        "spellguard-shield",
        "staff-of-the-magi",
    }
)
# SRD items whose lasting effect depends on something the data doesn't say:
# which version it is, what it is used with or whether it is switched on.
_BY_HAND = frozenset(
    {
        "1-wand-of-the-war-mage",
        "armor-of-resistance",
        "armor-of-vulnerability",
        "boots-of-speed",
        "boots-of-striding-and-springing",
        "bracers-of-archery",
        "dragon-scale-mail",
        "gloves-of-swimming-and-climbing",
        "onyx-dog-rare",
        "ring-of-resistance",
    }
)
_ONLY_UNARMORED = frozenset({"bracers-of-defense"})


def working(build: BuildRequest) -> list[Any]:
    """The magic items worn or carried whose magic the character has: those that need
    attunement only with it."""
    entries = (srd.lookup("items", slug) for slug in dict.fromkeys(build.equipment))
    return [
        entry
        for entry in entries
        if entry is not None
        and entry.item_kind != "item"
        and (not entry.requires_attunement or entry.slug in build.attuned_items)
    ]


def _worn(build: BuildRequest) -> Iterator[tuple[Any, list[PassiveEffectChange]]]:
    """Each different item whose lasting effects count now, with those effects."""
    entries = []
    for slug in dict.fromkeys(build.equipment):
        entry = srd.lookup("items", slug)
        if entry is None:
            raise BuildRefusedError(f"unknown item: {slug!r}")
        entries.append(entry)
    armored = any(entry.item_kind == "armor" for entry in entries)
    for entry in entries:
        if entry.slug in _BY_HAND or (armored and entry.slug in _ONLY_UNARMORED):
            continue
        if entry.requires_attunement and entry.slug not in build.attuned_items:
            continue
        changes = _lasting(entry)
        if changes:
            yield entry, changes


def _lasting(entry: Any) -> list[PassiveEffectChange]:
    return [
        change
        for passive in entry.passive_effects
        if passive.transfer and not passive.disabled
        for change in passive.changes
    ]


def needs_a_hand(slug: str) -> bool:
    """Whether the item has a lasting effect that isn't applied here."""
    here = (*_ABILITIES, _AC, _HP_PER_LEVEL, *_ROLLS)
    skipped = _traits(_lasting(srd.lookup("items", slug)), base_speed=30).skipped_keys
    return slug in _BY_HAND or any(not key.startswith(here) for key in skipped)


def without_training(slug: str, training: Collection[str]) -> str:
    """What armor or a Shield does to a wearer who isn't trained with it, or ""."""
    armor = srd.library().get_armor(slug)
    if armor is None or armor.armor_category in training:
        return ""
    if armor.armor_category == "shield":
        return "without training, so it adds no Armor Class"
    return (
        "without training: apply Disadvantage on Strength and Dexterity rolls, and no spellcasting"
    )


def _traits(changes: list[PassiveEffectChange], base_speed: int) -> DerivedPassiveStats:
    return interpret_passive_stats(
        changes=changes, trait_grants=(), species_senses=None, species_base_speed=base_speed
    )


def dressed(sheet: DerivedSheet, build: BuildRequest) -> DerivedSheet:
    """The sheet with what the worn items change."""
    changes = [change for _, found in _worn(build) for change in found]
    # SRD 5.2: Advantage on Perception checks adds 5 to Passive Perception.
    watchful = 5 * any(ADVANTAGE_ON.get(entry.slug) == "prc" for entry in working(build))
    if not changes and not watchful:
        return sheet
    level = sum((build.classes or {}).values())
    scores = {name: _score(name, sheet, changes) for name in _ABILITIES.values()}
    modifiers = {name: ability_modifier(score) for name, score in scores.items()}
    gained = {name: modifiers[name] - sheet.ability_modifiers[name] for name in modifiers}
    body = next(
        (
            armor
            for armor in map(srd.library().get_armor, build.equipment)
            if armor is not None and armor.armor_category != "shield"
        ),
        None,
    )

    def base_ac(using: dict[AbilityName, int]) -> int:
        return armor_class(
            sheet.ac_calc_mode, using, body_armor=body, body_armor_bonus=0, shield_bonus=0
        )

    traits = _traits(changes, sheet.base_speed)
    return sheet.model_copy(
        update={
            "ability_scores": sheet.ability_scores.model_copy(
                update={str(name): score for name, score in scores.items()}
            ),
            "ability_modifiers": modifiers,
            "ac": sheet.ac
            + base_ac(modifiers)
            - base_ac(dict(sheet.ability_modifiers))
            + _total(changes, _AC),
            "hp_max": sheet.hp_max
            + level * (gained["constitution"] + _total(changes, _HP_PER_LEVEL)),
            "passive_perception": sheet.passive_perception
            + gained["wisdom"]
            + _total(changes, _CHECKS)
            + watchful,
            "base_speed": sheet.base_speed
            + traits.walk_speed_bonus
            + armor_speed_penalty(body, sheet.ability_scores.strength)
            - armor_speed_penalty(body, scores["strength"]),
            "senses": _best(sheet.senses, traits.senses),
            "movement_modes": _best(sheet.movement_modes, traits.movement_modes),
            "damage_resistances": _both(sheet.damage_resistances, traits.resistances),
            "damage_immunities": _both(sheet.damage_immunities, traits.immunities),
            "condition_immunities": _both(sheet.condition_immunities, traits.condition_immunities),
        }
    )


def _score(name: AbilityName, sheet: DerivedSheet, changes: list[PassiveEffectChange]) -> int:
    """SRD 5.2: a belt sets the score unless it is higher already; an Ioun Stone
    adds to it, to a maximum."""
    own: int = getattr(sheet.ability_scores, name)
    mine = [change for change in changes if _ABILITIES.get(change.key) == name]
    added = own + sum(int(change.value) for change in mine if change.mode == _ADD)
    caps = [int(change.value) for change in mine if change.mode == _CAP]
    sets = [int(change.value) for change in mine if change.mode == _UPGRADE]
    return max(own, min([added, *caps]), *sets)


def _total(changes: list[PassiveEffectChange], key: str) -> int:
    return sum(int(change.value) for change in changes if change.key == key)


def _best(own: Any, given: Any) -> Any:
    """The longer range or the higher speed of the two, for each kind."""
    given_values = given.model_dump()
    return own.model_copy(
        update={
            field: max(value or 0, given_values[field] or 0) or None
            for field, value in own.model_dump().items()
        }
    )


def _both(own: tuple[str, ...], given: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys([*own, *given]))


def roll_bonuses(character_id: str, build: BuildRequest) -> list[ActiveEffect]:
    """The bonuses worn items give to rolls, as the effects a fight starts with."""
    effects = []
    for entry, changes in _worn(build):
        rolls = [
            ActiveEffectChange(key=change.key, mode="add", value=change.value)
            for change in changes
            if change.key.startswith(_ROLLS)
        ]
        if rolls:
            effects.append(
                ActiveEffect(
                    id=f"effect:{entry.slug}",
                    name=entry.name,
                    origin=f"item:{entry.slug}:{character_id}",
                    target_id=character_id,
                    changes=rolls,
                    source=EffectSource(kind="item", id=entry.slug, name=entry.name),
                )
            )
    return effects


__all__ = [
    "ADVANTAGE_ON",
    "AGAINST_SPELLS",
    "dressed",
    "needs_a_hand",
    "roll_bonuses",
    "working",
]
