"""The items of a campaign: the SRD's, and the ones made up for its story.

A made-up item is stored as the choices that define it. ``build`` turns those
into the same kind of entry the dataset ships, so the engine resolves both alike.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache
from typing import Any, Literal, get_args

from dnd5e_engine.events import DamageType
from dnd5e_srd_data.schema.item import Armor, Item, MagicItem, Weapon
from nat20_bridge.forge import forge_item
from nat20_bridge.models import ABILITY_ALIASES, full_ability
from pydantic import BaseModel

from glitnir_mcp import srd
from glitnir_mcp.errors import GameError

Kind = Literal[
    "weapon", "armor", "potion", "ring", "rod", "scroll", "staff", "wand", "wondrous", "gear"
]
Rarity = Literal["common", "uncommon", "rare", "very_rare", "legendary", "artifact"]

_DICE = re.compile(r"(\d{1,2})d(4|6|8|10|12)(?:\+(\d{1,2}))?")
_DAMAGE = re.compile(rf"({_DICE.pattern})[\s:]+([a-z]+)")
# SRD 5.2 Magic Item Rarities and Values. A potion or scroll is worth half.
_WORTH: dict[str, float | None] = {
    "common": 100,
    "uncommon": 400,
    "rare": 4000,
    "very_rare": 40000,
    "legendary": 200000,
    "artifact": None,
}
# SRD 5.2 Spell Scroll: the save DC and attack bonus by the spell's level.
_SCROLL = ((2, 13, 5), (4, 15, 7), (6, 17, 9), (8, 18, 10), (9, 19, 11))
_ADD, _UPGRADE = 2, 4
_SHAPES: dict[str, type[Item]] = {
    "weapon": Weapon,
    "armor": Armor,
    "item": Item,
    "magic_item": MagicItem,
}


class CustomItem(BaseModel, frozen=True):
    """What makes up an item of the campaign's own."""

    slug: str
    name: str
    description: str
    kind: Kind
    rarity: Rarity
    price_gp: float | None = None
    requires_attunement: bool = False
    # The ordinary weapon or armor it is an example of.
    base: str | None = None
    bonus: int = 0
    extra_damage: str | None = None
    ac_bonus: int = 0
    save_bonus: int = 0
    spell_bonus: int = 0
    ability_scores: dict[str, int] = {}
    resistances: tuple[str, ...] = ()
    heals: str | None = None
    casts: str | None = None
    charges: int | None = None
    single_use: bool = False


# ── making one ───────────────────────────────────────────────────────────────


def design(**choices: Any) -> CustomItem:
    """The choices for a new item, checked and with every name resolved."""
    shown = srd.clean_name(choices["name"])
    slug = srd.key(shown).replace(" ", "-")
    if not any(map(str.isalnum, slug)):  # accents alone are no name
        raise GameError("Give the item a name with letters in it.")
    srd.refuse_taken("items", shown)
    kind, base = choices["kind"], choices.pop("base")
    item = CustomItem(
        **choices
        | {
            "slug": slug,
            "name": shown,
            "description": srd.clean_name(choices["description"], 1000),
            "base": _base(kind, base),
            "extra_damage": _extra_damage(choices["extra_damage"]),
            "ability_scores": abilities(choices["ability_scores"]),
            "resistances": tuple(dict.fromkeys(map(damage_type, choices["resistances"]))),
            "heals": _healing(choices["heals"]),
            "casts": srd.find("spells", choices["casts"]) if choices["casts"] else None,
        }
    )
    _check(item)
    build(item)
    return item


def _check(item: CustomItem) -> None:
    if item.bonus and item.base is None:
        raise GameError("`bonus` is for a weapon or armor. Others take ac_bonus or save_bonus.")
    if item.extra_damage and item.kind != "weapon":
        raise GameError("`extra_damage` is for a weapon.")
    if item.heals and item.casts:
        raise GameError("An item heals or casts a spell, not both. Make two items.")
    if item.single_use and (item.charges or 1) > 1:
        raise GameError("A single-use item has no charges.")
    if (item.heals or item.casts) and not (item.charges or item.single_use):
        raise GameError("Say how often it works: `charges` for each day, or `single_use`.")
    lasting = item.ac_bonus or item.save_bonus or item.spell_bonus
    if item.single_use and (lasting or item.ability_scores or item.resistances):
        raise GameError(
            "A single-use item can't give a lasting bonus: it applies while the item is carried."
        )


def _base(kind: Kind, name: str | None) -> str | None:
    if kind not in ("weapon", "armor"):
        if name:
            raise GameError("`base` is for a weapon or armor. Leave it out.")
        return None
    if not name:
        raise GameError(
            f"Name the ordinary {kind} it is based on as `base`, such as "
            f"{'longsword' if kind == 'weapon' else 'chain mail or shield'}."
        )
    slug = srd.find("items", name, or_make=False)
    entry = srd.lookup("items", slug)
    # The SRD's "+1, +2, or +3" weapon is common and free: a template, not a thing.
    if entry.item_kind != kind or entry.magical or not entry.cost_gp:
        raise GameError(f"{slug} is not an ordinary {kind}. Base it on one that is.")
    return slug


def damage_type(name: str) -> str:
    wanted = name.strip().lower()
    if wanted not in get_args(DamageType):
        raise GameError(
            f"{name[:40]!r} is no damage type. Use one of: {', '.join(get_args(DamageType))}."
        )
    return wanted


def _extra_damage(text: str | None) -> str | None:
    if not text:
        return None
    found = _DAMAGE.fullmatch(text.strip().lower())
    if found is None:
        raise GameError("Write extra_damage as dice and a damage type, such as 1d6 fire.")
    return f"{found[1]}:{damage_type(found[5])}"


def _healing(text: str | None) -> str | None:
    if not text:
        return None
    dice = text.replace(" ", "").lower()
    if _DICE.fullmatch(dice) is None:
        raise GameError("Write heals as dice, such as 2d4+2.")
    return dice


def abilities(scores: dict[str, int]) -> dict[str, int]:
    for name in scores:
        if name.strip().lower() not in {*ABILITY_ALIASES, *ABILITY_ALIASES.values()}:
            raise GameError(f"{name[:40]!r} is no ability. Use strength, dexterity and so on.")
    return {full_ability(name.strip().lower()): score for name, score in scores.items()}


# ── the entry the engine reads ───────────────────────────────────────────────


@lru_cache(maxsize=1024)
def _built(item_json: str) -> Item:
    item = CustomItem.model_validate_json(item_json)
    raw: dict[str, Any]
    if item.kind == "weapon":
        raw = forge_item(
            name=str(item.base),  # replaced below; the forge takes a-z only
            base=str(item.base),
            loader=srd.library(),
            bonus=item.bonus,
            extra_damage=item.extra_damage,
        )
    elif item.kind == "armor":
        raw = srd.lookup("items", str(item.base)).model_dump(mode="json")
        raw["magical_bonus"] = item.bonus
    else:
        raw = {"item_kind": "item" if item.kind == "gear" else "magic_item", "weight": 0}
    raw |= {
        "slug": item.slug,
        "name": item.name,
        "description": _description(item),
        "cost_gp": _price(item, raw.get("cost_gp") or 0),
        "rarity": item.rarity,
        "requires_attunement": item.requires_attunement,
        "uses": None if lost(item) else _uses(item),
        "activities": [*raw.get("activities", []), *_activities(item)],
        "passive_effects": _passives(item),
        "provenance": {
            "source": "homebrew",
            "source_url": "",
            "ingest_date": "2026-01-01",
            "ingest_version": "glitnir-mcp",
            "srd_version": ["5.2"],
        },
        "review": {},
    }
    if item.base is not None:
        raw["magical"] = True
    return _SHAPES[raw["item_kind"]].model_validate(raw)


def build(item: CustomItem) -> Item:
    return _built(item.model_dump_json())


def lost(item: CustomItem) -> str | None:
    """What the item is made from or casts and the SRD no longer has."""
    if not buildable(item):
        return item.base
    if item.casts is not None and srd.lookup("spells", item.casts) is None:
        return item.casts
    return None


def buildable(item: CustomItem) -> bool:
    """Whether the SRD has what the item is made from. One without its spell only casts
    nothing: whoever has it still plays."""
    if item.base is None:
        return True
    base = srd.lookup("items", item.base)
    return base is not None and base.item_kind == item.kind


def use(items: Iterable[CustomItem]) -> None:
    """Make these the campaign's own items for the rest of this call. One that can't be
    built is left out, as an item the SRD never had."""
    srd.use_items(build(item) for item in items if buildable(item))


def _price(item: CustomItem, base: float) -> float | None:
    if item.price_gp is not None:
        return item.price_gp
    worth = _WORTH[item.rarity]
    if worth is None or item.kind == "gear":
        return None
    return (worth / 2 if item.single_use else worth) + base


def _uses(item: CustomItem) -> dict[str, Any] | None:
    if item.single_use:
        return {"max": "1", "auto_destroy": True}
    if item.charges:
        return {
            "max": str(item.charges),
            "recovery": [{"period": "dawn", "type": "recoverAll", "formula": ""}],
        }
    return None


def _activities(item: CustomItem) -> list[dict[str, Any]]:
    """The one way to use it, shaped like the SRD's own potions and wands."""
    if item.heals:
        number, _, rest = item.heals.partition("d")
        size, _, bonus = rest.partition("+")
        heal = _template("potion-of-healing") | {"id": "custom-heal", "name": "Heal"}
        heal["healing"] |= {
            "number": int(number),
            "denomination": int(size),
            "bonus": bonus,
        }
        if item.kind != "potion":
            heal["activation"]["type"] = "action"
            heal["range"]["units"] = "touch"
        return [heal]
    if item.casts and (spell := srd.lookup("spells", item.casts)):
        dc, attack = _spell_numbers(spell.level)
        cast = _template("wand-of-fireballs") | {"id": "custom-cast", "name": spell.name}
        cast["consumption"]["scaling"] = {"allowed": False, "max": ""}
        cast["spell"] |= {
            "uuid": spell.foundry_uuid,
            "level": spell.level or None,
            "challenge": {"attack": attack, "save": dc, "override": True},
        }
        return [cast]
    return []


def _template(slug: str) -> dict[str, Any]:
    entry = srd.lookup("items", slug).activities[0]
    dumped: dict[str, Any] = entry.model_dump(mode="json")
    return dumped


def _spell_numbers(level: int) -> tuple[int, int]:
    return next((dc, attack) for top, dc, attack in _SCROLL if level <= top)


def _passives(item: CustomItem) -> list[dict[str, Any]]:
    """Its lasting bonuses, under the keys the SRD's own items use."""
    rows: list[tuple[str, int, object]] = [
        ("system.attributes.ac.bonus", _ADD, item.ac_bonus),
        ("system.bonuses.abilities.save", _ADD, item.save_bonus),
        ("system.bonuses.msak.attack", _ADD, item.spell_bonus),
        ("system.bonuses.rsak.attack", _ADD, item.spell_bonus),
        ("system.bonuses.spell.dc", _ADD, item.spell_bonus),
        *(
            (f"system.abilities.{ability[:3]}.value", _UPGRADE, score)
            for ability, score in item.ability_scores.items()
        ),
        *(("system.traits.dr.value", _ADD, kind) for kind in item.resistances),
    ]
    changes = [{"key": key, "mode": mode, "value": str(v)} for key, mode, v in rows if v]
    return [{"_id": "custom", "name": item.name, "changes": changes}] if changes else []


def _description(item: CustomItem) -> str:
    """The storyteller's words, then what the rules do with it."""
    does = [
        *([f"+{item.ac_bonus} to Armor Class"] if item.ac_bonus else []),
        *([f"+{item.save_bonus} to saving throws"] if item.save_bonus else []),
        *([f"+{item.spell_bonus} to spell attacks and save DC"] if item.spell_bonus else []),
        *(f"{a.title()} becomes {n} if it is lower" for a, n in item.ability_scores.items()),
        *([f"Resistance to {' and '.join(item.resistances)} damage"] if item.resistances else []),
    ]
    uses = ""
    if item.heals:
        uses = f"Regain {item.heals} Hit Points."
    elif item.casts and (spell := srd.lookup("spells", item.casts)):
        dc, attack = _spell_numbers(spell.level)
        uses = f"Casts {item.casts} (save DC {dc}, +{attack} to hit)."
    if gone := lost(item):
        uses = (
            f"Casts nothing: {gone} isn't in the SRD 5.2. Make it anew with create_item, "
            "with another spell."
        )
    elif item.charges and not item.single_use:
        uses += f" {item.charges} charge{'s' if item.charges > 1 else ''}, back each dawn."
    elif item.single_use:
        uses += " Used up after one use."
    kind = {"gear": "", "wondrous": "Wondrous Item"}.get(item.kind, item.kind.title())
    if item.base and (base := srd.lookup("items", item.base)):
        kind = f"{kind} ({srd.shown(base.name)})"  # as the SRD says it: "Weapon (Longsword)"
    parts = [kind, item.description, f"{'; '.join(does)}." if does else "", uses.strip()]
    return "\n\n".join(filter(None, parts))


# ── reading one ──────────────────────────────────────────────────────────────


def kind_of(entry: Any) -> Kind:
    """The kind of an item: the word its SRD text opens with, or its type."""
    word = re.match(r"(?:<[^>]+>|\s)*(\w+)(?:,|\n)", entry.description)
    named = word[1].lower() if word else ""
    if named in ("potion", "ring", "rod", "scroll", "staff", "wand"):
        return named  # type: ignore[return-value]
    if entry.item_kind in ("weapon", "armor"):
        kind: Kind = entry.item_kind
        return kind
    if "scroll" in srd.key(entry.name).split():
        return "scroll"
    return "gear" if entry.item_kind == "item" else "wondrous"


__all__ = [
    "CustomItem",
    "Kind",
    "Rarity",
    "abilities",
    "build",
    "damage_type",
    "design",
    "kind_of",
    "lost",
    "use",
]
