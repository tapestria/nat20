"""Shield and Counterspell chosen at the moment they matter: ``start_combat``'s
``choose_reaction`` is asked, and says yes or no."""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader
from dnd5e_srd_data.schema.common import CastActivity
from dnd5e_srd_data.schema.monster import Monster

from dnd5e_engine import ActiveEffect, CombatHandle, ReactionOffer
from dnd5e_engine.events import (
    AttackRolled,
    CastFailed,
    DamageApplied,
    EffectExpired,
    ReactionTriggered,
    SaveRolled,
    SpellCast,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import GridScene
from dnd5e_engine.testing import rng_factory
from tests.c21_support import act, events, foe, monster_turn, pc, start

WIZARD = "char:wiz"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


def _d20s(*rolls: int) -> type[random.Random]:
    """The d20s in this order, the last one again after them; other dice show 1."""

    left = list(rolls)

    class Rolls(random.Random):
        def randint(self, a: int, b: int) -> int:
            if (a, b) != (1, 20):
                return 1
            return left.pop(0) if len(left) > 1 else left[0]

    return Rolls


def _wizard(**fields: Any) -> Any:
    base: dict[str, Any] = {
        "class_slug": "wizard",
        "character_level": 5,
        "intelligence": 18,
        "ac": 12,
        "hp_current": 200,
        "hp_max": 200,
        "spells_known": ["shield", "counterspell"],
        "spell_slots": {1: 2, 3: 1},
    }
    return pc(WIZARD, **(base | fields))


def _asked(
    answer: bool | Callable[[ReactionOffer], bool],
) -> tuple[list[ReactionOffer], Callable[[ReactionOffer], bool]]:
    offers: list[ReactionOffer] = []

    def choose(offer: ReactionOffer) -> bool:
        offers.append(offer)
        return answer if isinstance(answer, bool) else answer(offer)

    return offers, choose


def _fight(
    slug: str, *d20s: int, wizard: Any = None, answer: Any = True, **foe_fields: Any
) -> tuple[list[ReactionOffer], CombatHandle, _LiveCombat]:
    """The wizard passes and the monster takes its turn with these d20s."""
    offers, choose = _asked(answer)
    with rng_factory(_d20s(*d20s)):
        handle, live = start(
            [wizard or _wizard()],
            seed=1,
            encounter=[foe(monster_template_slug=slug, **foe_fields)],
            choose_reaction=choose,
        )
    act(handle, WIZARD, intent_type="pass")
    monster_turn(handle)
    return offers, handle, live


def test_shield_turns_the_hit_that_triggered_it() -> None:
    """Wolf, Bite: +4 to hit. An 11 is 15 against AC 12, and a miss against 17."""
    offers, _, live = _fight("wolf", 11)

    assert offers == [
        ReactionOffer(
            reactor_id=WIZARD,
            spell_id="shield",
            slot_level=1,
            trigger="hit_by_attack",
            triggering_actor_id="mon:foe",
            attack_total=15,
            armor_class=12,
        )
    ]
    [attack] = events(live, AttackRolled)
    assert (attack.roll_total, attack.is_hit) == (15, False)
    assert events(live, DamageApplied) == []
    assert [e.reaction_name for e in events(live, ReactionTriggered)] == ["shield"]
    assert live.spell_slots_by_entity[WIZARD][1] == 1


def test_it_holds_until_the_start_of_the_casters_next_turn() -> None:
    """The second attack of a Multiattack finds AC 17 and nobody is asked again;
    the next round finds AC 12, and asks."""
    offers, handle, live = _fight("brown-bear", 9)
    assert len(offers) == 1
    assert [e.is_hit for e in events(live, AttackRolled)] == [False, False]
    assert [e.reason for e in events(live, EffectExpired)] == ["duration"]

    act(handle, WIZARD, intent_type="pass")
    monster_turn(handle)
    assert len(offers) == 2


def test_an_opportunity_attack_asks_too() -> None:
    """It hits in the middle of the wizard's own move, which then goes on."""
    offers, choose = _asked(True)
    with rng_factory(_d20s(11)):
        handle, live = start(
            [_wizard()],
            seed=1,
            encounter=[foe(monster_template_slug="wolf")],
            choose_reaction=choose,
        )
    act(handle, WIZARD, intent_type="move", target_zone_id=cell_id(0, 4))
    assert [o.trigger for o in offers] == ["hit_by_attack"]
    assert [e.is_hit for e in events(live, AttackRolled)] == [False]
    assert live.actor_zone[WIZARD] == cell_id(0, 4)


def test_no_leaves_everything_as_it_was() -> None:
    offers, _, live = _fight("wolf", 11, answer=False)
    assert len(offers) == 1
    assert events(live, AttackRolled)[0].is_hit
    assert events(live, DamageApplied) != []
    assert events(live, ReactionTriggered) == []
    assert live.spell_slots_by_entity[WIZARD] == {1: 2, 3: 1}


@pytest.mark.parametrize(
    ("d20", "wizard"),
    [
        (2, {}),  # a miss
        (13, {}),  # 17 hits AC 17
        (20, {}),  # a natural 20 hits whatever the AC
        (11, {"spells_known": ["counterspell"]}),
        (11, {"spell_slots": {1: 0, 3: 0}}),
        (11, {"hp_current": 0}),
    ],
)
def test_nobody_is_asked_about_a_shield_that_is_no_use(d20: int, wizard: dict[str, Any]) -> None:
    offers, _, _ = _fight("wolf", d20, wizard=_wizard(**wizard))
    assert offers == []


def test_an_incapacitated_creature_is_not_asked() -> None:
    stunned = ActiveEffect(
        id="effect:stunned",
        target_id=WIZARD,
        origin="cast:x:mon:foe",
        name="Stunned",
        statuses=["stunned"],
    )
    offers, choose = _asked(True)
    with rng_factory(_d20s(5)):
        handle, _ = start(
            [_wizard()],
            seed=1,
            encounter=[foe(monster_template_slug="wolf")],
            active_effects=[stunned],
            choose_reaction=choose,
        )
    act(handle, WIZARD, intent_type="pass")
    monster_turn(handle)
    assert offers == []


def test_the_lowest_slot_that_pays_is_named_and_spent() -> None:
    offers, _, live = _fight("wolf", 11, wizard=_wizard(spell_slots={1: 0, 2: 1, 3: 1}))
    assert offers[0].slot_level == 2
    assert live.spell_slots_by_entity[WIZARD] == {1: 0, 2: 0, 3: 1}


def test_a_shield_cast_without_a_slot_spends_none() -> None:
    wizard = _wizard(spells_known=[], slotless_casts=("shield",))
    offers, _, live = _fight("wolf", 11, wizard=wizard)
    assert offers[0].slot_level is None
    assert live.spell_slots_by_entity[WIZARD] == {1: 2, 3: 1}


class _OneSpell(BundledAssetLoader):
    """A host's stat block that casts this one spell and does nothing else."""

    def __init__(self, uuid: str) -> None:
        super().__init__()
        self.uuid = uuid

    def get_monster(self, slug: str) -> Monster | None:
        monster = super().get_monster(slug)
        assert monster is not None
        action, cast = next(
            (action, activity)
            for action in monster.actions
            for activity in action.activities
            if isinstance(activity, CastActivity) and self.uuid in activity.spell.uuid
        )
        return monster.model_copy(
            update={
                "actions": [action.model_copy(update={"activities": [cast]})],
                "legendary_actions": [],
            }
        )


@pytest.mark.parametrize("answer", [True, False])
def test_shield_answers_magic_missile(answer: bool) -> None:
    set_lib_loader_for_tests(_OneSpell("phbsplMagicMissi"))
    offers, _, live = _fight(
        "night-hag", 11, answer=answer, wizard=_wizard(spells_known=["shield"])
    )
    assert [(o.trigger, o.triggering_spell_id) for o in offers] == [
        ("targeted_by_magic_missile", "magic-missile")
    ]
    assert all((e.amount == 0) is answer for e in events(live, DamageApplied))
    assert events(live, DamageApplied) != []


def test_a_failed_save_against_counterspell_wastes_the_cast() -> None:
    offers, _, live = _fight("mage", 1, zone_id=cell_id(9, 0))
    assert [(o.spell_id, o.slot_level, o.trigger) for o in offers] == [
        ("counterspell", 3, "cast_spell")
    ]
    assert offers[0].triggering_spell_id is not None
    [failed] = events(live, CastFailed)
    assert (failed.actor_id, failed.spell_id, failed.reason) == (
        "mon:foe",
        offers[0].triggering_spell_id,
        "countered",
    )
    assert [e.spell_id for e in events(live, SpellCast)] == ["counterspell"]
    assert events(live, DamageApplied) == []
    assert live.spell_slots_by_entity[WIZARD][3] == 0


def test_a_successful_save_lets_the_spell_through() -> None:
    offers, _, live = _fight("mage", 19, zone_id=cell_id(9, 0))
    assert len(offers) == 1
    assert [e.target_id for e in events(live, SaveRolled)[:1]] == ["mon:foe"]
    assert events(live, CastFailed) == []
    assert events(live, SpellCast)[-1].actor_id == "mon:foe"


def test_counterspell_needs_the_caster_within_60_feet() -> None:
    offers, choose = _asked(True)
    handle, _ = start(
        [_wizard()],
        seed=1,
        encounter=[foe(monster_template_slug="mage", zone_id=cell_id(14, 0))],
        grid_scene=GridScene(width=20, height=5),
        choose_reaction=choose,
    )
    act(handle, WIZARD, intent_type="pass")
    monster_turn(handle)
    assert offers == []


def test_a_host_that_gives_no_answer_ends_the_call() -> None:
    """The callback may raise: the error reaches the caller of the turn."""

    class NoAnswerError(Exception):
        pass

    def ask(offer: ReactionOffer) -> bool:
        raise NoAnswerError

    with pytest.raises(NoAnswerError):
        _fight("wolf", 11, answer=ask)


def test_shield_turns_a_monsters_spell_attack() -> None:
    set_lib_loader_for_tests(_OneSpell("phbsplGuidingBol"))
    offers, _, live = _fight(
        "adult-bronze-dragon", 1, wizard=_wizard(ac=1, spells_known=["shield"])
    )
    assert offers == []  # a natural 1 misses

    offers, _, live = _fight(
        "adult-bronze-dragon", 5, wizard=_wizard(ac=14, spells_known=["shield"])
    )
    assert [o.trigger for o in offers] == ["hit_by_attack"]
    assert [e.is_hit for e in events(live, AttackRolled)] == [False]


@pytest.mark.parametrize(
    ("class_slug", "feature"),
    [
        ("barbarian", {"feature_id": "rage"}),
        ("druid", {"feature_id": "wild-shape", "form_id": "wolf"}),
    ],
)
def test_who_cant_cast_spells_isnt_asked(class_slug: str, feature: dict[str, Any]) -> None:
    """SRD 5.2 Rage: "You can't maintain Concentration, and you can't cast
    spells"; Wild Shape: "You can't cast spells"."""
    offers, choose = _asked(True)
    with rng_factory(_d20s(11)):
        handle, live = start(
            [_wizard(class_slug=class_slug)],
            seed=1,
            encounter=[foe(monster_template_slug="wolf")],
            choose_reaction=choose,
        )
    act(handle, WIZARD, intent_type="use_feature", **feature)
    act(handle, WIZARD, intent_type="pass")
    monster_turn(handle)
    assert [e.is_hit for e in events(live, AttackRolled)] == [True]
    assert offers == []


def test_a_countered_spell_has_spent_its_daily_use() -> None:
    """SRD 5.2 Counterspell: "If that spell was cast with a spell slot, the slot
    isn't expended": the Mage's Cone of Cold is "1/Day", not a slot."""
    set_lib_loader_for_tests(_OneSpell("phbsplConeofCold"))
    offers, handle, live = _fight("mage", 1, zone_id=cell_id(3, 0))
    assert len(offers) == 1
    act(handle, WIZARD, intent_type="pass")
    monster_turn(handle)
    assert [e.reason for e in events(live, CastFailed)] == ["countered"]
    assert [e for e in events(live, SpellCast) if e.actor_id == "mon:foe"] == []


@pytest.mark.parametrize(
    ("slug", "spell"),
    [("couatl", "phbsplSleep00000"), ("stone-golem", "Slow"), ("vampire", "phbsplCharmPerso")],
)
def test_a_spell_without_components_cant_be_countered(slug: str, spell: str) -> None:
    """SRD 5.2 Counterspell answers "a creature ... casting a spell with Verbal,
    Somatic, or Material components"; Couatl, Spellcasting: "requiring no spell
    components"."""
    set_lib_loader_for_tests(_OneSpell(spell))
    offers, _, live = _fight(slug, 1)
    assert offers == []
    assert [e.actor_id for e in events(live, SpellCast)] == ["mon:foe"]


def test_an_allys_spell_is_nobodys_to_counter() -> None:
    offers, choose = _asked(True)
    mage = foe(monster_template_slug="mage", entity_id="npc:mage", entity_type="NPC", side="party")
    handle, live = start(
        [_wizard()],
        seed=1,
        encounter=[mage, foe(zone_id=cell_id(6, 0), initiative=0)],
        choose_reaction=choose,
    )
    act(handle, WIZARD, intent_type="pass")
    monster_turn(handle)
    assert "npc:mage" in [e.actor_id for e in events(live, SpellCast)]
    assert offers == []


def test_a_caster_nobody_sees_isnt_countered() -> None:
    """SRD 5.2 Counterspell: "when you see a creature within 60 feet of yourself
    casting a spell"."""
    blinded = ActiveEffect(
        id="effect:blinded",
        target_id=WIZARD,
        origin="cast:x:mon:foe",
        name="Blinded",
        statuses=["blinded"],
    )
    offers, choose = _asked(True)
    handle, live = start(
        [_wizard()],
        seed=1,
        encounter=[foe(monster_template_slug="mage", zone_id=cell_id(9, 0))],
        active_effects=[blinded],
        choose_reaction=choose,
    )
    act(handle, WIZARD, intent_type="pass")
    monster_turn(handle)
    assert "mon:foe" in [e.actor_id for e in events(live, SpellCast)]
    assert offers == []
