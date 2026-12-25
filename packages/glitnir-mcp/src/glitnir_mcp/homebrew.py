"""Items and monsters that players make up: kept in the campaign they were made for, and
in the library of the account, for its other campaigns.

A campaign plays copies of its own. It takes one from the library as soon as a hero or an NPC
has the item, an NPC uses the stat block or the monster is in a fight, so nothing done to it in
another campaign changes them."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

from glitnir_mcp import items, monsters, srd
from glitnir_mcp.campaign import Campaign
from glitnir_mcp.errors import GameError
from glitnir_mcp.inventory import recheck
from glitnir_mcp.items import CustomItem
from glitnir_mcp.monsters import CustomMonster
from glitnir_mcp.roster import refusal

Kind = Literal["item", "monster"]

# Of each kind, in a campaign and in an account's library.
MOST = 100


@dataclass
class Library:
    """Homebrew that a campaign can use and doesn't have: made for another campaign of the
    account."""

    items: list[CustomItem] = field(default_factory=list)
    monsters: list[CustomMonster] = field(default_factory=list)


def use(campaign: Campaign, library: Library) -> None:
    """Let the rest of this call find the campaign's homebrew and the library's."""
    items.use([*campaign.items, *library.items])
    monsters.use([*campaign.monsters, *library.monsters])


def take_in(campaign: Campaign, library: Library) -> list[str]:
    """Copy into the campaign what its heroes, its NPCs and its fight use of the library, and
    return the names."""
    owned = {
        slug
        for hero in campaign.characters
        for slug in (*hero.build.equipment, *hero.build.attuned_items, *hero.stowed)
    } | {slug for npc in campaign.npcs for slug in npc.belongings}
    foes = campaign.fight.foes if campaign.fight is not None else []
    used = {foe.monster_template_slug for foe in foes} | {npc.stat_block for npc in campaign.npcs}
    new_items = [item for item in library.items if item.slug in owned]
    new_monsters = [one for one in library.monsters if one.slug in used]
    campaign.items += new_items
    campaign.monsters += new_monsters
    if len(campaign.items) > MOST:
        raise _full("item")
    if len(campaign.monsters) > MOST:
        raise _full("monster")
    return [*(item.name for item in new_items), *(one.name for one in new_monsters)]


def add_item(campaign: Campaign, library: Library, item: CustomItem) -> CustomItem | None:
    """Put an item in the campaign and return the one with its name that it replaces."""
    others = [other for other in campaign.items if other.slug != item.slug]
    before = next((other for other in campaign.items if other.slug == item.slug), None)
    if before is not None and campaign.fight is not None:
        raise GameError(f"{item.name} can't change during a fight. Wait until it is over.")
    if any(other.slug == item.slug and items.lost(other) is None for other in library.items):
        raise _taken("item", item.name, "change_inventory")
    # One the rules refuse already must not keep the item from everyone else.
    owners = [c for c in campaign.characters if before is not None and refusal(c) is None]
    campaign.items = [*others, item]
    items.use(campaign.items)
    for character in owners:
        recheck(character)
    return before


def add_monster(
    campaign: Campaign, library: Library, monster: CustomMonster
) -> CustomMonster | None:
    """Put a monster in the campaign and return the one with its name that it replaces."""
    others = [other for other in campaign.monsters if other.slug != monster.slug]
    before = next((other for other in campaign.monsters if other.slug == monster.slug), None)
    if before is not None:
        _refuse_in_fight(campaign, monster)
    if any(o.slug == monster.slug and monsters.lost(o) is None for o in library.monsters):
        raise _taken("monster", monster.name, "start_fight")
    campaign.monsters = [*others, monster]
    return before


def remove_item(campaign: Campaign, library: Library, name: str) -> CustomItem:
    """Take an item out of the campaign and return it."""
    item = _called(name, [*campaign.items, *library.items])
    if item is None:
        entry = srd.lookup("items", srd.find("items", name, or_make=False))
        raise GameError(f"{srd.shown(entry.name)} is an SRD item. Only homebrew can be removed.")
    owners = [(hero.name, (*hero.build.equipment, *hero.stowed)) for hero in campaign.characters]
    owners += [(npc.name, tuple(npc.belongings)) for npc in campaign.npcs]
    for owner, carried in owners:
        if item.slug in carried:
            raise GameError(
                f"{owner} has {item.name}. Take it from them with change_inventory first, if "
                "the player agrees."
            )
    campaign.items = [other for other in campaign.items if other.slug != item.slug]
    return item


def remove_monster(campaign: Campaign, library: Library, name: str) -> CustomMonster:
    """Take a monster out of the campaign and return it."""
    monster = _called(name, [*campaign.monsters, *library.monsters])
    if monster is None:
        entry = srd.lookup("monsters", srd.find("monsters", name, or_make=False))
        raise GameError(f"{entry.name} is an SRD monster. Only homebrew can be removed.")
    _refuse_in_fight(campaign, monster)
    if user := next((npc for npc in campaign.npcs if npc.stat_block == monster.slug), None):
        raise GameError(
            f"{user.name} uses this stat block. Give them another with save_npc first, if the "
            "player agrees."
        )
    campaign.monsters = [other for other in campaign.monsters if other.slug != monster.slug]
    return monster


def check_kind(
    campaign: Campaign, library: Library, kind: Literal["item", "monster", "npc"], name: str
) -> None:
    """Refuse when what is called ``name`` is of another kind, and say of which."""
    of_kind = {
        "item": _called(name, [*campaign.items, *library.items]),
        "monster": _called(name, [*campaign.monsters, *library.monsters]),
        "npc": campaign.npc(name),
    }
    others = [(other, found.name) for other, found in of_kind.items() if found is not None]
    if others and of_kind[kind] is None:
        other, called = others[0]
        said = {"item": "a homebrew item", "monster": "a homebrew monster", "npc": "an NPC"}
        raise GameError(
            f"{called} is {said[other]} and not {said[kind]}. Call remove_creation with kind "
            f"{other}."
        )


def _called[Made: (CustomItem, CustomMonster)](name: str, made: Iterable[Made]) -> Made | None:
    """The one with this name. One that is out of use is found too."""
    wanted = srd.key(srd.unmarked(name))
    return next((one for one in made if wanted in (srd.key(one.slug), srd.key(one.name))), None)


def _refuse_in_fight(campaign: Campaign, monster: CustomMonster) -> None:
    foes = campaign.fight.foes if campaign.fight is not None else []
    if any(foe.monster_template_slug == monster.slug for foe in foes):
        raise GameError(f"{monster.name} is in the fight that is running. Wait until it is over.")


def _taken(kind: Kind, name: str, bring: str) -> GameError:
    """Assistants use the same names again, and the player would lose the older thing."""
    return GameError(
        f"Nothing was made. The player already has a homebrew {kind} called {name}, from another "
        f"campaign: read it with find_{kind}s. To use it here, call {bring}. For a different "
        f"{kind}, choose another name. To make this one anew, call remove_creation first, if the "
        "player agrees."
    )


def _full(kind: Kind) -> GameError:
    return GameError(
        f"Nothing was changed. A campaign holds {MOST} homebrew {kind}s. Ask the player which one "
        f"to give up, then call remove_creation."
    )


__all__ = [
    "MOST",
    "Library",
    "add_item",
    "add_monster",
    "check_kind",
    "remove_item",
    "remove_monster",
    "take_in",
    "use",
]
