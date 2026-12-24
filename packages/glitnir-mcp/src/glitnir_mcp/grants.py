"""What a character's features give besides numbers: the spells that are always
prepared, the ones cast without a slot, and how often each feature can be used.

The dataset links most spells to the class, subclass or species that grants them.
Where only the text of a feature names one, the tables here do."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from functools import cache

from dnd5e_engine import DerivedSheet
from dnd5e_engine.activities.scale import build_scale_values
from dnd5e_engine.rules.character import ABILITY_NAME_BY_CODE
from dnd5e_engine.rules.uses import UsesRollData, evaluate_uses_formula
from dnd5e_engine.types.combat import SpellcastingAbility
from nat20_bridge.models import BuildRequest

from glitnir_mcp import picks, srd

# SRD 5.2: "You can cast Mage Armor on yourself without expending a spell slot."
_ON_ONESELF = {
    "armor-of-shadows": "mage-armor",
    "ascendant-step": "levitate",
    "fiendish-vigor": "false-life",
    "master-of-myriad-forms": "alter-self",
    "one-with-shadows": "invisibility",
    "otherworldly-leap": "jump",
}
_AT_WILL = {
    **_ON_ONESELF,
    "mask-of-many-faces": "disguise-self",
    "misty-visions": "silent-image",
    "pact-of-the-chain": "find-familiar",
    "visions-of-distant-realms": "arcane-eye",
    "whispers-of-the-grave": "speak-with-dead",
}
# "You can cast it once without expending a spell slot", until a Long Rest.
_ONCE = {
    "contact-patron": "contact-other-plane",
    "dragon-companion": "summon-dragon",
    "faithful-steed": "find-steed",
    "gift-of-the-depths": "water-breathing",
    "paladins-smite": "divine-smite",
}
_FAVORED_ENEMY, _FOREST_GNOME = "favored-enemy", "gnomish-lineage-forest"
_LAND, _HIGH_ELF = "circle-of-the-land-spells", "elven-lineage-high-elf"
_HIGH_ELF_CANTRIP = "prestidigitation"
_SPELL_ABILITY = "Intelligence, Wisdom, or Charisma is your spellcasting ability"

# Uses that aren't: the dataset counts to 20 what the SRD doesn't limit.
_WITHOUT_LIMIT = frozenset({"overchannel", "relentless-rage"})
# "a number of times equal to your Wisdom modifier (minimum of once)", in the text alone.
_IN_THE_TEXT = {"tireless": "max(1, @abilities.wis.mod)"}


def prepared(build: BuildRequest, chosen: list[str], sheet: DerivedSheet) -> list[str]:
    """The spells that are always prepared, or cast without preparing them.
    ``chosen`` are the character's picks."""
    spells = _granted(build)
    if _HIGH_ELF in sheet.features and (cantrip := picks.named(chosen, "lineage")):
        spells = [cantrip[0] if spell == _HIGH_ELF_CANTRIP else spell for spell in spells]
    if _LAND in sheet.features:
        for land in picks.named(chosen, "land"):
            spells += _circle_spells(land, (build.classes or {})["druid"])
    if _FAVORED_ENEMY in sheet.features:
        spells.append("hunters-mark")
    return [*spells, *_of(sheet, _AT_WILL), *_of(sheet, _ONCE), *picks.spells(chosen)]


def _of(sheet: DerivedSheet, table: dict[str, str]) -> list[str]:
    return [spell for feature, spell in table.items() if feature in sheet.features]


def _granted(build: BuildRequest) -> list[str]:
    classes = build.classes or {}
    sources = [(srd.lookup("classes", slug), level) for slug, level in classes.items()]
    if build.subclass_slug:
        subclass = srd.lookup("subclasses", build.subclass_slug)
        sources.append((subclass, classes[subclass.class_identifier]))
    found = [
        grant.slug
        for source, level in sources
        for grant in source.granted_features
        if grant.ref_type == "spell" and grant.level <= level
    ]
    return [*found, *_of_the_species(build)]


def _of_the_species(build: BuildRequest, *, above: int = -1) -> list[str]:
    """The spells the species has given by now, those of levels ``above`` only."""
    species = srd.lookup("species", build.species_slug)
    reached = sum((build.classes or {}).values())
    return [
        grant.slug
        for grant in species.granted_features
        if grant.ref_type == "spell" and above < grant.level <= reached
    ]


@cache
def _circle_table() -> dict[str, dict[int, list[str]]]:
    """Druid level -> the Circle Spells of each type of land, from the feature's text."""
    lands: dict[str, dict[int, list[str]]] = {}
    text = srd.text_of("features", _LAND)
    for land in picks.LANDS:
        part = re.search(rf"{land} Land\n(.*?)(?=\w+ Land\n|\Z)", text, re.S | re.I)
        rows = re.findall(r"^(\d+)\n(.+)$", part[1] if part else "", re.M)
        lands[land] = {
            int(level): [srd.find("spells", name) for name in names.split(",")]
            for level, names in rows
        }
    return lands


def _circle_spells(land: str, reached: int) -> list[str]:
    rows = _circle_table()[land].items()
    return [spell for level, spells in rows if level <= reached for spell in spells]


def spell_abilities(
    build: BuildRequest, chosen: list[str], sheet: DerivedSheet
) -> dict[str, SpellcastingAbility]:
    """The ability each spell is cast with where it isn't the class's own: the one
    chosen for the species' spells, and each Magic Initiate's."""
    given: dict[str, SpellcastingAbility] = {}
    for code in picks.named(chosen, "lineage-ability"):
        ability = picks.SPELL_ABILITIES[code]
        cantrip = picks.named(chosen, "lineage") if _HIGH_ELF in sheet.features else []
        given = dict.fromkeys([*_of_the_species(build), *cantrip], ability)
    return {**given, **sheet.spell_abilities}


def asks_spell_ability(sheet: DerivedSheet) -> bool:
    """Whether the species lets the player choose what its spells are cast with."""
    traits = (slug for slug in sheet.features if "lineage" in slug or "legacy" in slug)
    return any(_SPELL_ABILITY in srd.text_of("features", slug) for slug in traits)


# ── without a slot ───────────────────────────────────────────────────────────


def at_will(chosen: list[str], sheet: DerivedSheet) -> list[str]:
    """The spells cast at their own level without a slot, as often as one likes."""
    return [*_of(sheet, _AT_WILL), *picks.named(chosen, "spell-mastery")]


def on_oneself(sheet: DerivedSheet) -> list[str]:
    """Those of them that a feature gives for the caster alone."""
    return _of(sheet, _ON_ONESELF)


def without_a_slot(build: BuildRequest, chosen: list[str], sheet: DerivedSheet) -> Counter[str]:
    """How many times each spell can be cast without a slot until a rest."""
    # What a species learns at levels 3 and 5 it casts once.
    casts = Counter(
        [
            *sheet.slotless_casts,
            *picks.named(chosen, "arcanum", "signature-spell"),
            *_of_the_species(build, above=1),
            *_of(sheet, _ONCE),
        ]
    )
    if _FAVORED_ENEMY in sheet.features:
        casts["hunters-mark"] += _uses(build, sheet)[_FAVORED_ENEMY]
    if _FOREST_GNOME in sheet.features:
        casts["speak-with-animals"] += sheet.proficiency_bonus
    return casts


def until(chosen: list[str], spell: str) -> str:
    """The rest that gives a cast without a slot back."""
    short = spell in picks.named(chosen, "signature-spell")
    return "a Short or Long Rest" if short else "a Long Rest"


def slotless(chosen: list[str], spell: str, total: int, spent: int) -> str:
    """What to say after a cast without a slot. ``total`` is 0 for one at will."""
    if not total:
        return "without a slot"
    rest = until(chosen, spell)
    if total == 1:
        return f"without a slot, once until {rest}"
    return f"without a slot, {total - spent} of {total} such casts left until {rest}"


# ── uses ─────────────────────────────────────────────────────────────────────


def feature_uses(build: BuildRequest, sheet: DerivedSheet) -> dict[str, int]:
    """How often each feature can be used between rests, but for the ones that
    are casts without a slot."""
    casts = {_FAVORED_ENEMY, *_ONCE}
    return {slug: most for slug, most in _uses(build, sheet).items() if slug not in casts}


def _uses(build: BuildRequest, sheet: DerivedSheet) -> dict[str, int]:
    """Counted as the engine does."""
    classes = build.classes or {}
    numbers = UsesRollData(
        proficiency_bonus=sheet.proficiency_bonus,
        ability_modifiers={
            code: sheet.ability_modifiers[name] for code, name in ABILITY_NAME_BY_CODE.items()
        },
        class_levels=classes,
        scale_values=build_scale_values(
            class_slug=next(iter(classes)),
            subclass_slug=build.subclass_slug,
            species_slug=build.species_slug,
            level=sum(classes.values()),
            loader=srd.library(),
            classes=classes,
        ),
    )
    found = {
        slug: evaluate_uses_formula(formula, numbers) for slug, formula in _formulas(sheet.features)
    }
    return {slug: most for slug, most in found.items() if most is not None and most > 0}


def _formulas(features: Iterable[str]) -> Iterable[tuple[str, str]]:
    for slug in features:
        feature = srd.lookup("features", slug)
        if slug in _IN_THE_TEXT:
            yield slug, _IN_THE_TEXT[slug]
        elif feature is not None and feature.uses is not None and slug not in _WITHOUT_LIMIT:
            yield slug, feature.uses.max


__all__ = [
    "asks_spell_ability",
    "at_will",
    "feature_uses",
    "on_oneself",
    "prepared",
    "slotless",
    "spell_abilities",
    "until",
    "without_a_slot",
]
