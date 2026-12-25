"""NPCs: the people a campaign keeps besides the players' characters.

SRD 5.2: "A nonplayer character (NPC) is a monster that has a personal name and a distinct
personality". So an NPC is a name, a stat block, and what the campaign remembers about them.
"""

from __future__ import annotations

import random
import re

from dnd5e_srd_data.schema.monster import Monster
from nat20_bridge.models import slugify

from glitnir_mcp import monsters, srd
from glitnir_mcp.campaign import MAX_NPCS, Attitude, Campaign, Npc, free_id
from glitnir_mcp.dice import roll
from glitnir_mcp.errors import GameError
from glitnir_mcp.prose import coins
from glitnir_mcp.roster import check_damage_type, counted

_DESCRIPTION, _SECRETS = 300, 1000


# ── their numbers ────────────────────────────────────────────────────────────


def block_of(npc: Npc) -> Monster | None:
    """The stat block, or ``None`` when the SRD or its base has lost it."""
    block: Monster | None = srd.lookup("monsters", npc.stat_block)
    return block


def needed_block(npc: Npc) -> Monster:
    block = block_of(npc)
    if block is None:
        raise GameError(
            f"{npc.name}'s stat block, {npc.stat_block}, is out of use. Give another with "
            "save_npc and stat_block."
        )
    return block


def hp(npc: Npc, block: Monster) -> int:
    # A stat block made anew with fewer Hit Points than were lost must not kill.
    return 0 if npc.dead else max(1, block.hp - npc.wounds)


def state(npc: Npc) -> str:
    """How hurt they are, as anyone sees it. "" when the stat block is gone."""
    if npc.dead:
        return "dead"
    block = block_of(npc)
    if block is None:
        return ""
    left = hp(npc, block)
    if left * 2 <= block.hp:
        return "Bloodied"
    return "hurt" if left < block.hp else "unhurt"


def revive(npc: Npc) -> None:
    block = needed_block(npc)
    npc.dead, npc.wounds = False, block.hp - 1


# ── saving and removing ──────────────────────────────────────────────────────


def save(
    campaign: Campaign,
    name: str,
    *,
    stat_block: str | None,
    attitude: Attitude | None,
    description: str | None,
    secrets: str | None,
    new_name: str | None,
) -> str:
    """Make an NPC, or change what is given of one. That takes the full name: secrets that are
    written over are gone, and somebody new can share a part of an NPC's name."""
    npc = campaign.npc(name)
    if npc is None:
        made, verb = _new(campaign, name, stat_block, new_name), "Kept"
    else:
        made, verb = npc.model_copy(), "Changed"
    renamed = None if new_name is None else _free_name(campaign, new_name, but=npc)
    slug = None if stat_block is None else srd.find("monsters", stat_block)
    fighting = campaign.fight is not None and any(
        foe.entity_id == made.id for foe in campaign.fight.foes
    )
    if fighting and (renamed not in (None, made.name) or slug not in (None, made.stat_block)):
        raise GameError(
            f"{made.name} is in the fight that is running. The stat block and the name can change "
            "when it is over."
        )
    changed = {
        "name": renamed,
        "stat_block": slug,
        "attitude": attitude,
        "description": None if description is None else srd.clean_name(description, _DESCRIPTION),
        "secrets": None if secrets is None else srd.clean_name(secrets, _SECRETS),
    }
    made = made.model_copy(update={k: v for k, v in changed.items() if v is not None})
    if npc is None:
        campaign.npcs.append(made)
    else:
        campaign.npcs = [made if other is npc else other for other in campaign.npcs]
    said = ", ".join(filter(None, [made.attitude, state(made)]))
    lines = [f"{verb}: {made.name} (NPC), {said}. {made.description}".rstrip()]
    # The secrets are never repeated: only that they are kept.
    kept = made.secrets if npc is None else secrets and made.secrets
    lines.append(
        " ".join(
            filter(
                None,
                [
                    "Secrets kept, for the game master alone." if kept else "",
                    "change_inventory gives them belongings." if npc is None else "",
                ],
            )
        )
    )
    if fighting and attitude is not None:
        lines.append(
            "They stay on their side in the running fight. For the other side, call end_fight and "
            "then start_fight: wounds are kept."
        )
    return "\n".join(filter(None, lines))


def _new(campaign: Campaign, name: str, stat_block: str | None, new_name: str | None) -> Npc:
    if stat_block is None or new_name is not None:
        raise GameError(
            f"No NPC here is called {name[:80]!r} in full. NPCs: {campaign.npc_names()}. For a new "
            "NPC, give a stat_block, such as commoner, guard or mage, and leave out new_name."
        )
    if len(campaign.npcs) >= MAX_NPCS:
        raise GameError(
            f"This campaign keeps {MAX_NPCS} NPCs, the most it can. Ask the player which one to "
            "give up, then call remove_creation."
        )
    shown = _free_name(campaign, name, but=None)
    npc_id = free_id("npc", shown, (n.id for n in campaign.npcs))
    return Npc(id=npc_id, name=shown, stat_block=srd.find("monsters", stat_block))


def _free_name(campaign: Campaign, name: str, *, but: Npc | None) -> str:
    """``name`` as it will show, if it can mean one individual and nothing else."""
    shown = srd.clean_name(name, monsters.MAX_NAME)
    if not slugify(shown):
        raise GameError("Give the NPC a name with letters in it.")
    # "guard" and "Guard 1" have to go on meaning the stat block and a creature in a fight.
    if srd.has("monsters", re.sub(r"\s*\d+$", "", shown)):
        raise GameError(
            f"{shown} is the name of an SRD stat block. Give this NPC a name of their own, such "
            f"as {shown.rstrip(' -#0123456789')} Tomas."
        )
    if hero := campaign.hero(shown):
        raise GameError(f"{hero.name} is one of the players' characters. Choose another name.")
    other = campaign.npc(shown)
    if other is not None and other is not but:
        raise GameError(f"There is an NPC called {other.name} already.")
    return shown


def remove(campaign: Campaign, name: str) -> str:
    npc = campaign.npc(name)
    if npc is None:
        raise GameError(
            f"No NPC here is called {name[:80]!r} in full. NPCs: {campaign.npc_names()}. Removing "
            "is for good, so it takes the full name."
        )
    if campaign.fight is not None and any(f.entity_id == npc.id for f in campaign.fight.foes):
        raise GameError(f"{npc.name} is in the fight that is running. Wait until it is over.")
    campaign.npcs = [other for other in campaign.npcs if other is not npc]
    return f"Removed {npc.name} from this campaign, with their notes and belongings."


# ── between fights ───────────────────────────────────────────────────────────


def change_hp(
    npc: Npc, *, healing: bool, amount: str, damage_type: str | None, rng: random.Random
) -> str:
    if npc.dead:
        raise GameError(
            f"{npc.name} is dead. Healing doesn't bring back the dead. If magic in the story "
            "does, use make_ruling with kind revive."
        )
    check_damage_type(damage_type)
    block = needed_block(npc)
    rolled = roll(amount, rng)
    total, before = max(0, rolled.total), hp(npc, block)
    if healing:
        now = min(block.hp, before + total)
        npc.wounds = block.hp - now
        return (
            f"{npc.name} regains {now - before} HP (rolled {total}: {rolled.working}). "
            f"Now {now}/{block.hp} HP."
        )
    taken, why = _after_defenses(block, total, damage_type)
    now = max(0, before - taken)
    npc.wounds, npc.dead = block.hp - now, now == 0
    text = f"{npc.name} takes {taken} {damage_type or ''}".rstrip()
    text += f" damage (rolled {total}: {rolled.working}{why})."
    if npc.dead:
        return (
            f"{text} {npc.name} drops to 0 HP and dies. To spare them, call make_ruling with "
            "kind revive."
        )
    return f"{text} Now {now}/{block.hp} HP."


def _after_defenses(block: Monster, amount: int, damage_type: str | None) -> tuple[int, str]:
    """SRD 5.2 Order of Application: Resistance, then Vulnerability. Immunity leaves nothing."""
    if damage_type in block.damage_immunities:
        return 0, ", Immunity"
    why = ""
    if damage_type in block.damage_resistances:
        amount, why = amount // 2, ", halved by Resistance"
    if damage_type in block.damage_vulnerabilities:
        amount, why = amount * 2, f"{why}, doubled by Vulnerability"
    return amount, why


def long_rest(npc: Npc) -> str:
    if npc.dead:
        raise GameError(f"{npc.name} is dead and can't rest.")
    npc.wounds = 0
    return f"{npc.name} (NPC): all HP back."


# ── showing ──────────────────────────────────────────────────────────────────


def listed(npcs: list[Npc]) -> str:
    """What the players may read: no stat block, no numbers, no sign of a secret."""
    lines = [
        f"- {n.name}: {', '.join(filter(None, [n.attitude, state(n)]))}. {n.description}".rstrip()
        for n in npcs
        if not n.dead
    ]
    if lines:
        lines.insert(
            0, "NPCs, played by the server. Before you play one, read them in full with `npc`:"
        )
    if dead := [n.name for n in npcs if n.dead]:
        lines.append(f"Dead NPCs: {', '.join(dead)}.")
    return "\n".join(lines)


def in_full(npc: Npc) -> str:
    """One NPC with the game master's part, in a reply that says so first."""
    block = block_of(npc)
    if block is None:
        numbers = f"{npc.stat_block} is out of use. Give another with save_npc and stat_block."
    else:
        numbers = (
            f"{srd.marked(npc.stat_block, 'monsters')}, {hp(npc, block)}/{block.hp} HP, "
            f"AC {block.ac} (find_monsters shows it)"
        )
    rows = {
        "What the party knows": npc.description,
        "Secrets": npc.secrets,
        "Stat block": numbers,
        "Carries": counted(npc.belongings) or "nothing",
        "Money": coins(npc.copper),
    }
    said = ", ".join(filter(None, [npc.attitude, state(npc)]))
    return "\n".join(
        [
            "FOR THE GAME MASTER ALONE. Don't read this out: the players learn of it as the story "
            "reveals it.",
            f"{npc.name} (NPC): {said}.",
            *(f"  {label}: {value}" for label, value in rows.items() if value),
        ]
    )


__all__ = [
    "block_of",
    "change_hp",
    "hp",
    "in_full",
    "listed",
    "long_rest",
    "needed_block",
    "remove",
    "revive",
    "save",
    "state",
]
