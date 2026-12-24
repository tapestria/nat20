"""Seeded grid combats shared by the C21 tests: the concentration anchor,
Magic Weapon, Spiritual Weapon, Wild Shape, Polymorph and Summon Dragon."""

from __future__ import annotations

import asyncio
from typing import Any

from dnd5e_engine import ActiveEffect, CombatHandle, PlayerIntent
from dnd5e_engine.activities.conjuration import StatBlockMagnitudes
from dnd5e_engine.events import CombatantJoined
from dnd5e_engine.orchestrator import (
    _anchor_identity,
    _get_live,
    _insert_into_roster,
    _LiveCombat,
    _Summon,
    advance_monster_turn,
    start_combat,
    submit_player_intent,
)
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec, GridScene, PartyMemberSpec
from dnd5e_engine.types.combat import Combatant


def pc(entity_id: str = "char:hero", **fields: Any) -> PartyMemberSpec:
    """A PC at cell 0,0 that acts first (initiative 20) with 40/40 HP."""
    base: dict[str, Any] = {
        "entity_id": entity_id,
        "name": entity_id.removeprefix("char:").title(),
        "initiative": 20,
        "hp_current": 40,
        "hp_max": 40,
        "zone_id": cell_id(0, 0),
    }
    return PartyMemberSpec(**(base | fields))


def cleric(entity_id: str = "char:cleric", **fields: Any) -> PartyMemberSpec:
    """A Cleric 5 with WIS 16: spell attack +6 (PB 3 + WIS 3), spellcasting
    modifier +3. Knows Spiritual Weapon and Bless; two level-1 and two level-2
    slots."""
    base: dict[str, Any] = {
        "class_slug": "cleric",
        "character_level": 5,
        "wisdom": 16,
        "spells_known": ["spiritual-weapon", "bless"],
        "spell_slots": {1: 2, 2: 2},
    }
    return pc(entity_id, **(base | fields))


def druid(entity_id: str = "char:druid", **fields: Any) -> PartyMemberSpec:
    """A Druid 6: Wild Shape into a Beast of CR 1/2 or lower without a Fly
    Speed, gaining 6 Temporary Hit Points."""
    base: dict[str, Any] = {"class_slug": "druid", "character_level": 6}
    return pc(entity_id, **(base | fields))


def wizard(entity_id: str = "char:wiz", **fields: Any) -> PartyMemberSpec:
    """A Wizard 9 with INT 18 (spell save DC 16) who knows Polymorph and Hold
    Person; two level-2 slots and one level-4 slot."""
    base: dict[str, Any] = {
        "class_slug": "wizard",
        "character_level": 9,
        "intelligence": 18,
        "spells_known": ["polymorph", "hold-person"],
        "spell_slots": {2: 2, 4: 1},
    }
    return pc(entity_id, **(base | fields))


def foe(**fields: Any) -> EncounterMemberSpec:
    """A template-less 500-HP, AC 1 foe at cell 1,0 (5 ft away) that acts last."""
    base: dict[str, Any] = {
        "entity_id": "mon:foe",
        "entity_type": "Monster",
        "name": "Foe",
        "initiative": 1,
        "hp_current": 500,
        "hp_max": 500,
        "ac": 1,
        "zone_id": cell_id(1, 0),
    }
    return EncounterMemberSpec(**(base | fields))


def start(
    party: list[PartyMemberSpec],
    *,
    seed: int,
    encounter: list[EncounterMemberSpec] | None = None,
    grid_scene: GridScene | None = None,
    **kwargs: Any,
) -> tuple[CombatHandle, _LiveCombat]:
    """Start a combat, by default on a 10x10 grid; ``kwargs`` pass through (``active_effects=``)."""
    result = asyncio.run(
        start_combat(
            session_id=f"c21a-{seed}",
            party=party,
            encounter=encounter or [foe()],
            grid_scene=grid_scene or GridScene(width=10, height=10),
            rng_seed=seed,
            **kwargs,
        )
    )
    return result.handle, _get_live(result.handle)


def act(handle: CombatHandle, actor_id: str, **intent: Any) -> None:
    """Submit one ``PlayerIntent`` for ``actor_id``."""
    asyncio.run(submit_player_intent(handle, actor_id=actor_id, intent=PlayerIntent(**intent)))


def monster_turn(handle: CombatHandle) -> None:
    asyncio.run(advance_monster_turn(handle))


def combatant(live: _LiveCombat, entity_id: str = "char:hero") -> Combatant:
    return next(c for c in live.initiative if c.entity_id == entity_id)


def events[T](live: _LiveCombat, kind: type[T]) -> list[T]:
    return [e for e in live.event_log if isinstance(e, kind)]


# ── C21b: roster summons ─────────────────────────────────────────────────────


def summoner(entity_id: str = "char:summoner", **fields: Any) -> PartyMemberSpec:
    """A Wizard 9 with INT 18 at cell 0,0 who acts first: spell attack +8
    (PB 4 + INT 4), spellcasting modifier +4. Knows Summon Dragon and Fog Cloud
    (a rider-less concentration spell); two level-5 slots and one level-1 slot."""
    base: dict[str, Any] = {
        "class_slug": "wizard",
        "character_level": 9,
        "intelligence": 18,
        "spells_known": ["summon-dragon", "fog-cloud"],
        "spell_slots": {1: 1, 5: 2},
    }
    return pc(entity_id, **(base | fields))


def joined(live: _LiveCombat, owner_id: str) -> list[CombatantJoined]:
    """The ``CombatantJoined`` events of the summons ``owner_id`` made, in order."""
    return [e for e in events(live, CombatantJoined) if e.origin_caster_id == owner_id]


def roster(live: _LiveCombat) -> list[str]:
    """The initiative order as entity ids."""
    return [c.entity_id for c in live.initiative]


def anchor_effect(owner_id: str, spell_id: str = "summon-dragon") -> ActiveEffect:
    """The concentration anchor a cast of ``spell_id`` leaves on ``owner_id``,
    for seeding through ``start(..., active_effects=[...])``."""
    return ActiveEffect(
        id=f"effect:{spell_id}",
        name=spell_id.replace("-", " ").title(),
        origin=f"cast:{spell_id}:{owner_id}",
        target_id=owner_id,
        flags={"concentration": True, "concentration_anchor": True},
    )


def seat_summon(
    live: _LiveCombat, owner_id: str, *, zone_id: str, hp: int = 50, serial: int = 1
) -> str:
    """Seat a level-5 Draconic Spirit for ``owner_id`` through the roster
    primitives, as a cast would — right after its owner, anchored to the
    owner's Summon Dragon concentration — and return its id. For tests that
    need a summon but no cast (seed the anchor with ``anchor_effect``)."""
    owner = combatant(live, owner_id)
    entity_id = f"summon:{owner_id}:draconic-spirit:{serial}"
    spirit = Combatant(
        entity_id=entity_id,
        entity_type="Monster",
        name="Draconic Spirit",
        initiative=owner.initiative,
        hp_current=hp,
        hp_max=hp,
        ac=19,
        strength=19,
        dexterity=14,
        constitution=17,
        wisdom=14,
        charisma=14,
        creature_type="dragon",
    )
    index = [c.entity_id for c in live.initiative].index(owner_id) + 1
    _insert_into_roster(live, spirit, index, zone_id=zone_id)
    live.monster_slug_by_entity[entity_id] = "draconic-spirit"
    live.summons[entity_id] = _Summon(
        entity_id=entity_id,
        owner_id=owner_id,
        spell_id="summon-dragon",
        stat_block_slug="draconic-spirit",
        slot_level=5,
        anchor=_anchor_identity("summon-dragon", owner_id),
        magnitudes=StatBlockMagnitudes(
            ability_scores={"str": 19, "dex": 14, "con": 17, "int": 10, "wis": 14, "cha": 14},
            proficiency_bonus=4,
        ),
        attacks_per_action=2,
    )
    return entity_id
