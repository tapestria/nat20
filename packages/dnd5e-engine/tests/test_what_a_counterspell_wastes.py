"""SRD 5.2 Counterspell: "You attempt to interrupt a creature in the process of
casting a spell. The creature makes a Constitution saving throw. On a failed save,
the spell dissipates with no effect, and the action, Bonus Action, or Reaction used
to cast it is wasted. If that spell was cast with a spell slot, the slot isn't
expended." No other spell can be readied for that, and nothing else is wasted."""

from __future__ import annotations

import random
from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader
from dnd5e_srd_data.schema.monster import Monster

from dnd5e_engine import CombatHandle, IntentRejectedError
from dnd5e_engine.events import (
    AttackRolled,
    CastFailed,
    IntentSubmitted,
    SpellCast,
    TurnEnded,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec, PartyMemberSpec
from dnd5e_engine.testing import rng_factory
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

HERO, MAGE, FOE = "char:hero", "char:mage", "mon:foe"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


class _Ones(random.Random):
    """Every die shows 1: each save fails, each attack misses."""

    def randint(self, a: int, b: int) -> int:
        return a


def _mage(entity_id: str = MAGE, **fields: Any) -> PartyMemberSpec:
    """A Wizard 5 who acts before the hero, two level 3 slots."""
    base: dict[str, Any] = {
        "initiative": 25,
        "zone_id": cell_id(0, 1),
        "class_slug": "wizard",
        "character_level": 5,
        "intelligence": 18,
        "spells_known": ["counterspell"],
        "spell_slots": {1: 2, 3: 2},
        "hp_current": 200,
        "hp_max": 200,
    }
    return pc(entity_id, **(base | fields))


def _hero(**fields: Any) -> PartyMemberSpec:
    base: dict[str, Any] = {
        "class_slug": "cleric",
        "character_level": 5,
        "wisdom": 16,
        "spells_known": ["healing-word", "guiding-bolt", "sacred-flame"],
        "spell_slots": {1: 1},
    }
    return pc(HERO, **(base | fields))


def _begin(
    *party: PartyMemberSpec, encounter: EncounterMemberSpec | None = None, **kwargs: Any
) -> tuple[CombatHandle, _LiveCombat]:
    with rng_factory(_Ones):
        return start(list(party), seed=1, encounter=[encounter or foe()], **kwargs)


def _ready(handle: CombatHandle, actor_id: str, spell_id: str | None, level: int) -> None:
    act(
        handle,
        actor_id,
        intent_type="ready",
        spell_id=spell_id,
        slot_level=level,
        reaction_trigger="cast_spell",
    )


# ── what answers a spell being cast ──────────────────────────────────────────


@pytest.mark.parametrize("spell_id", ["fireball", "shield", None])
def test_nothing_but_counterspell_can_be_readied_against_a_spell(spell_id: str | None) -> None:
    """It would never fire, so the one who asks for it is told, with the Action unspent."""
    handle, live = _begin(_mage(spells_known=["fireball", "shield"]), _hero())
    with pytest.raises(IntentRejectedError, match="only counterspell") as refused:
        _ready(handle, MAGE, spell_id, 3)
    assert refused.value.reason == "trigger_invalid"
    assert events(live, IntentSubmitted) == []
    assert combatant(live, MAGE).action_available
    assert live.current_actor_id == MAGE
    assert live.pending_reactions == []


# ── what a countered spell spends ────────────────────────────────────────────


def test_a_countered_bonus_action_spell_leaves_the_action() -> None:
    handle, live = _begin(_mage(), _hero())
    _ready(handle, MAGE, "counterspell", 3)
    act(handle, HERO, intent_type="cast_spell", spell_id="healing-word", target_id=MAGE)
    assert [e.reason for e in events(live, CastFailed)] == ["countered"]
    hero = combatant(live)
    assert (hero.action_available, hero.bonus_action_available) == (True, False)
    assert hero.reaction_available
    assert live.spell_slots_by_entity[HERO] == {1: 1}
    assert live.current_actor_id == HERO

    act(handle, HERO, intent_type="cast_spell", spell_id="healing-word", target_id=MAGE)
    assert [e.reason for e in events(live, CastFailed)] == ["countered", "no_action_economy"]
    # The spared slot pays for the next spell, which the spent Reaction can't answer.
    act(handle, HERO, intent_type="cast_spell", spell_id="guiding-bolt", target_id=FOE)
    assert [e.attacker_id for e in events(live, AttackRolled)] == [HERO]
    assert live.spell_slots_by_entity[HERO] == {1: 0}
    assert live.current_actor_id == FOE


def test_a_countered_reaction_spell_leaves_the_action_and_bonus_action() -> None:
    handle, live = _begin(
        _mage(),
        _hero(class_slug="warlock", spells_known=["hellish-rebuke"]),
        encounter=foe(initiative=30, monster_template_slug="magma-mephit"),
    )
    monster_turn(handle)  # Its breath harms the hero, who answers it.
    _ready(handle, MAGE, "counterspell", 3)
    act(handle, HERO, intent_type="cast_spell", spell_id="hellish-rebuke", target_id=FOE)
    assert [e.reason for e in events(live, CastFailed)] == ["countered"]
    hero = combatant(live)
    assert not hero.reaction_available
    assert hero.action_available
    assert hero.bonus_action_available
    assert live.spell_slots_by_entity[HERO] == {1: 1}
    assert live.current_actor_id == HERO


def test_a_reaction_spell_that_works_leaves_the_turn_too() -> None:
    handle, live = _begin(
        _hero(class_slug="warlock", spells_known=["hellish-rebuke"]),
        encounter=foe(initiative=30, monster_template_slug="magma-mephit", hp_current=90),
    )
    monster_turn(handle)  # Its breath harms the hero, who answers it.
    act(handle, HERO, intent_type="cast_spell", spell_id="hellish-rebuke", target_id=FOE)
    assert [e.spell_id for e in events(live, SpellCast)][-1] == "hellish-rebuke"
    hero = combatant(live)
    assert (hero.reaction_available, hero.action_available) == (False, True)
    assert live.current_actor_id == HERO
    act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
    assert events(live, AttackRolled)[-1].attacker_id == HERO
    assert live.current_actor_id == FOE


def test_a_countered_action_spell_leaves_the_action_surge() -> None:
    """SRD 5.2 Action Surge: "you can take one additional action, except the Magic
    action"."""
    fighter = _hero(
        class_slug="fighter", spells_known=["fire-bolt"], spell_abilities={"fire-bolt": "int"}
    )
    handle, live = _begin(_mage(), fighter)
    _ready(handle, MAGE, "counterspell", 3)
    act(handle, HERO, intent_type="use_feature", feature_id="action-surge")
    act(handle, HERO, intent_type="cast_spell", spell_id="fire-bolt", target_id=FOE)
    assert [e.reason for e in events(live, CastFailed)] == ["countered"]
    assert live.current_actor_id == HERO
    act(handle, HERO, intent_type="attack", weapon_id="longsword", target_id=FOE)
    assert [e.attacker_id for e in events(live, AttackRolled)] == [HERO]


def test_a_countered_action_spell_ends_the_turn_as_the_spell_would() -> None:
    handle, live = _begin(_mage(), _hero())
    _ready(handle, MAGE, "counterspell", 3)
    act(handle, HERO, intent_type="cast_spell", spell_id="guiding-bolt", target_id=FOE)
    assert [e.reason for e in events(live, CastFailed)] == ["countered"]
    assert live.current_actor_id == FOE
    with pytest.raises(IntentRejectedError, match="not_actor_turn"):
        act(handle, HERO, intent_type="pass")


# ── a creature the engine plays ──────────────────────────────────────────────


class _TwoSpells(BundledAssetLoader):
    """A Mage that casts Cone of Cold and, as a Bonus Action, a Drider's Web."""

    def get_monster(self, slug: str) -> Monster | None:
        monster = super().get_monster(slug)
        drider = super().get_monster("drider")
        assert monster is not None
        assert drider is not None
        spells = next(a for a in monster.actions if a.slug == "spellcasting")
        cone = [a for a in spells.activities if "ConeofCold" in getattr(a.spell, "uuid", "")]
        magic = next(a for a in drider.actions if a.slug == "magic-of-the-spider-queen")
        web = [a for a in magic.activities if "Web" in a.spell.uuid]
        actions = [
            spells.model_copy(update={"activities": cone}),
            magic.model_copy(update={"activities": web}),
        ]
        return monster.model_copy(update={"actions": actions})


@pytest.mark.parametrize(
    ("countered", "cast"),
    [({"cone-of-cold"}, ["web"]), ({"web"}, ["cone-of-cold"]), ({"cone-of-cold", "web"}, [])],
)
def test_a_monster_goes_on_with_the_rest_of_its_turn(countered: set[str], cast: list[str]) -> None:
    set_lib_loader_for_tests(_TwoSpells())
    handle, live = _begin(
        _mage(),
        _mage("char:second", initiative=24, zone_id=cell_id(0, 2)),
        encounter=foe(monster_template_slug="mage", zone_id=cell_id(5, 0)),
        choose_reaction=lambda offer: offer.triggering_spell_id in countered,
    )
    act(handle, MAGE, intent_type="pass")
    act(handle, "char:second", intent_type="pass")
    monster_turn(handle)
    assert {e.spell_id for e in events(live, CastFailed)} == countered
    assert [e.spell_id for e in events(live, SpellCast) if e.actor_id == FOE] == cast
    assert len([e for e in events(live, IntentSubmitted) if e.actor_id == FOE]) == 1
    assert len([e for e in events(live, TurnEnded) if e.actor_id == FOE]) == 1
    assert live.current_actor_id == MAGE
