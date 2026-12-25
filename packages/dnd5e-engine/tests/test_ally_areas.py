"""An ally that the engine plays spares the characters with its areas.

A host seats an ally with ``EncounterMemberSpec(side="party")``. Whose side a
creature is on is all the engine asks: the characters are the ``PartyMemberSpec``
of the fight. The foes have no attacks, so what is hurt was hurt by the ally.
"""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine.events import (
    AreaTargeted,
    AttackRolled,
    DamageApplied,
    IntentSubmitted,
)
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.specs import EncounterMemberSpec, GridScene
from tests.c21_support import act, events, foe, monster_turn, pc, start

HERO, ALLY = "char:hero", "npc:ally"


def _ally(slug: str, **fields: Any) -> EncounterMemberSpec:
    base: dict[str, Any] = {
        "entity_id": ALLY,
        "monster_template_slug": slug,
        "side": "party",
        "initiative": 10,
        "zone_id": "0,5",
    }
    return foe(**(base | fields))


def _ally_turn(
    ally: EncounterMemberSpec, foes_at: list[str], hero_at: str, **hero: Any
) -> _LiveCombat:
    """The ally's first turn, after a hero who does nothing."""
    foes = [foe(entity_id=f"mon:foe-{n}", zone_id=at) for n, at in enumerate(foes_at)]
    handle, live = start(
        [pc(zone_id=hero_at, **hero)],
        seed=1,
        encounter=[ally, *foes],
        grid_scene=GridScene(width=40, height=11),
    )
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    return live


def _acted(live: _LiveCombat) -> str:
    [intent] = [e for e in events(live, IntentSubmitted) if e.actor_id == ALLY]
    return intent.intent_type


CROWD = ["20,4", "20,5", "20,6"]


@pytest.mark.parametrize(
    ("slug", "foes_at", "hero_at"),
    [
        ("mage", CROWD, "21,5"),  # Fireball
        ("druid", CROWD, "21,5"),  # Moonbeam
        ("archmage", ["2,5", "2,4"], "3,5"),  # Cone of Cold
        ("young-gold-dragon", ["2,5", "2,4"], "3,5"),  # Fire Breath
    ],
)
def test_an_ally_does_something_else_where_its_area_would_catch_a_hero(
    slug: str, foes_at: list[str], hero_at: str
) -> None:
    live = _ally_turn(_ally(slug), foes_at, hero_at)
    assert not events(live, AreaTargeted)
    assert not [e for e in events(live, DamageApplied) if e.target_id == HERO]
    assert {e.attacker_id for e in events(live, AttackRolled)} == {ALLY}
    # With the hero out of the way it is the area.
    away = _ally_turn(_ally(slug), foes_at, "1,0" if hero_at == "21,5" else "0,9")
    assert events(away, AreaTargeted)


def test_a_mage_aims_past_the_hero() -> None:
    """Four foes and the hero stand together, two foes stand apart: by enemies minus
    allies the area belongs on the four."""
    crowd = ["20,1", "20,2", "20,3", "21,1"]
    live = _ally_turn(_ally("mage"), [*crowd, "20,10", "21,10"], "21,2")
    [area] = events(live, AreaTargeted)
    assert (area.source_id, set(area.affected_ids)) == ("fireball", {"mon:foe-4", "mon:foe-5"})


def test_a_hero_who_is_down_is_spared_too() -> None:
    """SRD 5.2: a character at 0 Hit Points that takes damage fails a Death Saving Throw."""
    live = _ally_turn(_ally("mage"), CROWD, "21,5", hp_current=0)
    assert not events(live, AreaTargeted)
    assert _acted(live) == "attack"


def test_a_foe_still_counts_its_own_side_and_no_more() -> None:
    """A mage on the other side catches one of its own for two heroes."""
    mage = _ally("mage", entity_id="mon:mage", side="encounter")
    heroes = [pc(f"char:{n}", zone_id=f"20,{n}") for n in (3, 4)]
    handle, live = start(
        heroes,
        seed=1,
        encounter=[mage, foe(zone_id="20,5")],
        grid_scene=GridScene(width=40, height=11),
    )
    for hero in heroes:
        act(handle, hero.entity_id, intent_type="pass")
    monster_turn(handle)
    [area] = events(live, AreaTargeted)
    assert set(area.affected_ids) == {"char:3", "char:4", "mon:foe"}
