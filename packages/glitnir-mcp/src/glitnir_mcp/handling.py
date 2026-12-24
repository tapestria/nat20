"""How a weapon or a suit of armor handles, in a player's words. The rules give only terms
and numbers: a Rapier is "Martial melee; damage 1d8 piercing; finesse". The search reads
these sentences beside the entry, and nobody else sees them."""

from __future__ import annotations

import re
from typing import Any

from glitnir_mcp import srd
from glitnir_mcp.srd import Category

_DOES = {"piercing": "stabs", "slashing": "cuts", "bludgeoning": "smashes"}
_SIZES = {"heavy": "big, heavy ", "light": "small, light "}
# What a magic weapon can be, by what its entry says it is.
_ANY = {
    "Any Melee Weapon": "A magic blade, axe, hammer or other melee weapon.",
    "Any Simple or Martial": "A magic blade, axe, hammer, bow or other weapon.",
}

# No property tells them from crossbows.
_GUNS = ("musket", "pistol")


def handling(category: Category, slug: str) -> str:
    """One line about an SRD item, or nothing where its data says too little."""
    if category != "items":
        return ""
    entry = srd.lookup(category, slug)
    if "ammunition" in entry.name.lower():
        return "Arrows for a bow, bolts for a crossbow or bullets for a sling."
    if entry.item_kind == "weapon":
        return _magic_weapon(entry) if entry.magical else _weapon(entry)
    # The data calls much magic armor light that isn't.
    if entry.item_kind == "armor" and not entry.magical:
        return _armor(entry)
    return ""


def _magic_weapon(weapon: Any) -> str:
    kinds = re.search(r"Weapon(?:</?\w+>)* \((.+?)\)", weapon.description)
    return _ANY.get(kinds[1], "") if kinds else ""


def _weapon(weapon: Any) -> str:
    properties = {str(each) for each in weapon.properties}
    category, _, reach = str(weapon.weapon_category).partition("_")
    size = next((words for each, words in _SIZES.items() if each in properties), "")
    hands = "one hand"
    if "two_handed" in properties:
        hands = "both hands"
    elif "versatile" in properties:
        hands = "one hand or both"
    says = [f"A {size}{category} {reach} weapon for {hands}."]
    far = (weapon.range.long or weapon.range.value) if weapon.range is not None else 0
    if "ammunition" in properties:
        says.append(f"It shoots at enemies far away, up to {far} feet.")
    elif reach == "melee":
        says += [f"It {_DOES[each.damage_type]}." for each in weapon.damage_parts[:1]]
    if weapon.slug in _GUNS:
        says.append("It is a gun, a firearm.")
    traits = {
        "light": "It goes well with a second light weapon in the other hand.",
        "finesse": "It rewards speed over strength, for a nimble fighter such as a Rogue.",
        "thrown": f"It can be thrown, up to {far} feet.",
        "reach": "It is long and reaches enemies from 10 feet away.",
        "loading": "It is slow to load.",
    }
    return " ".join([*says, *(words for each, words in traits.items() if each in properties)])


def _armor(armor: Any) -> str:
    if str(armor.armor_category) == "shield":
        return "A shield, held in one hand, that makes its bearer harder to hit."
    dodging = {
        None: "It leaves the wearer free to dodge.",
        0: "It is too stiff to dodge in, for a strong warrior such as a knight.",
    }.get(armor.dex_bonus_max, "It leaves the wearer some room to dodge.")
    sneaking = (
        "It is noisy, bad for sneaking."
        if armor.stealth_disadvantage
        else "It is quiet, good for sneaking."
    )
    return f"A suit of {armor.armor_category} armor for the body. {dodging} {sneaking}"


__all__ = ["handling"]
