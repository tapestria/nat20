"""The choices a character keeps that the rules engine has no field for.

They are written like the engine's own, ``<kind>:<name>``, and stay with the
character instead of its build.
"""

from __future__ import annotations

from collections.abc import Iterable

from dnd5e_engine.types.combat import SpellcastingAbility
from nat20_bridge.models import full_ability

from glitnir_mcp import srd
from glitnir_mcp.errors import GameError

_SPELL_KINDS = ("arcanum", "discovery", "tome", "spell-mastery", "signature-spell")
# Beasts in the dataset that are part of the text of a spell or a magic item. Of
# these the engine itself refuses only the Giant Insect.
MADE_BY_MAGIC = frozenset({"giant-fly", "giant-insect", "goat-of-traveling", "phantom-steed"})
LANDS = ("arid", "polar", "temperate", "tropical")
SPELL_ABILITIES: dict[str, SpellcastingAbility] = {
    "intelligence": "int",
    "wisdom": "wis",
    "charisma": "cha",
}
# The engine's own kinds of choices that are written with a colon.
_ENGINE_KINDS = frozenset(
    {"asi", "background", "dr", "expertise", "feat", "magic-initiate", "mastery", "skill"}
)
AFFINITIES = ("acid", "cold", "fire", "lightning", "poison")
TITLES = {
    "form": "Wild Shape forms",
    "affinity": "Elemental Affinity",
    "land": "Circle of the Land",
    "lineage": "Lineage cantrip",
    "lineage-ability": "Lineage spells cast with",
    "arcanum": "Mystic Arcanum",
    "discovery": "Magical Discoveries",
    "tome": "Book of Shadows",
    "spell-mastery": "Spell Mastery",
    "signature-spell": "Signature Spells",
}


def split(choices: Iterable[str]) -> tuple[list[str], list[str]]:
    """The choices the engine takes, and the ones kept here."""
    engine: list[str] = []
    own: list[str] = []
    for choice in choices:
        kind, _, name = choice.partition(":")
        kind = kind.strip().lower().replace(" ", "-")
        if kind == "affinity":
            own.append(f"affinity:{_one_of(name, 'Elemental Affinity', AFFINITIES)}")
        elif kind == "land":
            own.append(f"land:{_one_of(name, 'The type of land', LANDS)}")
        elif kind == "lineage-ability":
            ability = _one_of(full_ability(name), "The ability", tuple(SPELL_ABILITIES))
            own.append(f"lineage-ability:{ability}")
        elif kind == "form":
            own.append(f"form:{form(name)}")
        elif kind == "mastery":
            engine.append(f"mastery:{srd.find('items', name)}")
        elif kind in (*_SPELL_KINDS, "lineage"):
            own.append(f"{kind}:{srd.find('spells', name)}")
        elif kind == "magic-initiate" and name.count(":") == 3:
            engine.append(f"{kind}:{_initiate(name)}")
        elif kind in _ENGINE_KINDS and name:
            engine.append(f"{kind}:{name.strip()}")
        else:
            # By name, also one with a colon of its own: "Divine Order: Protector".
            engine.append(srd.key(choice).replace(" ", "-"))
    return engine, list(dict.fromkeys(own))


def _initiate(name: str) -> str:
    """``cleric:wis:guidance,sacred-flame:guiding-bolt`` with each name as the engine has it."""
    class_name, ability, cantrips, spell = name.split(":")
    chosen = srd.find_all("spells", [*cantrips.split(","), spell])
    code = full_ability(ability)[:3]
    return f"{class_name.strip().lower()}:{code}:{','.join(chosen[:-1])}:{chosen[-1]}"


def form(name: str) -> str:
    """The Beast to turn into. Which ones are allowed goes by Challenge Rating,
    which homebrew has none of."""
    slug = srd.find("monsters", name)
    if srd.is_own("monsters", slug):
        raise GameError(f"{slug} is homebrew. Choose an SRD Beast as the form.")
    if slug in MADE_BY_MAGIC:
        raise GameError(
            f"{slug} is made by a spell or a magic item and is no form to take. Choose another "
            "Beast."
        )
    return slug


def _one_of(name: str, what: str, options: tuple[str, ...]) -> str:
    wanted = name.strip().lower()
    if wanted not in options:
        raise GameError(f"{what} is one of: {', '.join(options)}.")
    return wanted


def named(picks: Iterable[str], *kinds: str) -> list[str]:
    """What was picked under these kinds."""
    parts = (pick.partition(":") for pick in picks)
    return [name for kind, _, name in parts if kind in kinds]


def spells(picks: Iterable[str]) -> list[str]:
    """The picks that are spells. Each one is always prepared."""
    return named(picks, *_SPELL_KINDS)


def rows(picks: list[str]) -> dict[str, str]:
    """The picks as lines of the character sheet."""
    return {title: ", ".join(named(picks, kind)) for kind, title in TITLES.items()}


__all__ = [
    "AFFINITIES",
    "LANDS",
    "MADE_BY_MAGIC",
    "SPELL_ABILITIES",
    "TITLES",
    "form",
    "named",
    "rows",
    "spells",
    "split",
]
