"""Sneak Attack in played fights. SRD 5.2: "Once per turn, you can deal an extra 1d6 damage
to one creature you hit with an attack roll if you have Advantage on the roll and the attack
uses a Finesse or a Ranged weapon." And: "You don't need Advantage on the attack roll if at
least one of your allies is within 5 feet of the target, the ally doesn't have the
Incapacitated condition, and you don't have Disadvantage on the attack roll."
"""

from __future__ import annotations

from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader
from dnd5e_srd_data.schema.item import Weapon, WeaponProperty

from dnd5e_engine import CombatHandle, adjudicate
from dnd5e_engine.events import AttackRolled, DamageApplied
from dnd5e_engine.lib_loader import configure_lib_loader
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import Adjudication, PartyMemberSpec
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectChange
from tests.c20_support import act, events, foe, pc, start

ROGUE, ALLY, FOE, OTHER = "char:hero", "char:ally", "mon:foe", "mon:other"


def _rogue(**fields: Any) -> PartyMemberSpec:
    base: dict[str, Any] = {
        "class_slug": "rogue",
        "character_level": 5,
        "strength": 16,
        "dexterity": 18,
        "equipment": ("dagger", "shortbow"),
    }
    return pc(ROGUE, **(base | fields))


def _ally() -> PartyMemberSpec:
    return pc(ALLY, initiative=15, ac=1, zone_id=cell_id(1, 1))


def _flag(mode: str) -> ActiveEffect:
    return ActiveEffect(
        id=f"effect:{mode}",
        name=mode,
        origin="test",
        target_id=ROGUE,
        changes=[ActiveEffectChange(key=f"flags.{mode}.attack", mode="override", value=True)],
    )


def _give(handle: CombatHandle, **conditions: str) -> None:
    who = {"rogue": ROGUE, "ally": ALLY, "foe": FOE, "other": OTHER}
    for name, condition in conditions.items():
        adjudicate(
            handle,
            Adjudication(
                target_id=who[name],
                kind="condition",
                condition=condition,  # type: ignore[arg-type]
                reason="the scene",
            ),
        )


def _strike(handle: CombatHandle, weapon: str = "dagger", target: str = FOE, **rest: Any) -> None:
    act(handle, ROGUE, intent_type="attack", weapon_id=weapon, target_id=target, **rest)


def _swings(live: _LiveCombat) -> list[tuple[str, str, bool]]:
    """Each of the rogue's attacks that hit: its target, the mode of its roll, and whether
    Sneak Attack is in its damage."""
    swings: list[tuple[str, str, bool]] = []
    for event in live.event_log:
        if isinstance(event, AttackRolled) and event.attacker_id == ROGUE:
            assert event.is_hit
            swings.append((event.target_id, event.advantage, False))
        elif isinstance(event, DamageApplied) and event.sneak_attack:
            swings[-1] = (*swings[-1][:2], True)
    return swings


# ── the mode of the roll ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("conditions", "flags", "ally", "weapon", "mode", "sneaks"),
    [
        pytest.param({}, (), False, "dagger", "normal", False, id="neither"),
        pytest.param({}, (), True, "dagger", "normal", True, id="ally"),
        # Advantage from anything but an effect on the rogue.
        pytest.param({"foe": "restrained"}, (), False, "dagger", "advantage", True, id="target"),
        pytest.param({"foe": "prone"}, (), False, "dagger", "advantage", True, id="prone"),
        pytest.param({"rogue": "invisible"}, (), False, "dagger", "advantage", True, id="unseen"),
        # Disadvantage from anything but an effect on the rogue: no ally makes up for it.
        pytest.param({"rogue": "poisoned"}, (), True, "dagger", "disadvantage", False, id="ill"),
        pytest.param({}, (), True, "shortbow", "disadvantage", False, id="bow-in-melee"),
        # "you have neither Advantage nor Disadvantage": only an ally helps.
        pytest.param(
            {"foe": "restrained", "rogue": "poisoned"}, (), False, "dagger", "normal", False,
            id="cancelled",
        ),
        pytest.param(
            {"foe": "restrained", "rogue": "poisoned"}, (), True, "dagger", "normal", True,
            id="cancelled-with-ally",
        ),
        pytest.param(
            {"rogue": "poisoned"}, ("advantage",), False, "dagger", "normal", False,
            id="an-effect-cancelled-by-a-condition",
        ),
        # "even if multiple circumstances impose Disadvantage and only one grants
        # Advantage or vice versa".
        pytest.param(
            {"foe": "restrained"}, ("advantage", "disadvantage"), False, "dagger", "normal", False,
            id="two-against-one",
        ),
        # "the ally doesn't have the Incapacitated condition": Stunned includes it.
        pytest.param({"ally": "stunned"}, (), True, "dagger", "normal", False, id="stunned-ally"),
    ],
)  # fmt: skip
def test_sneak_attack_goes_by_the_mode_of_the_roll(
    conditions: dict[str, str],
    flags: tuple[str, ...],
    ally: bool,
    weapon: str,
    mode: str,
    sneaks: bool,
) -> None:
    party = [_rogue(), *([_ally()] if ally else [])]
    handle, live = start(party, seed=2, active_effects=tuple(_flag(flag) for flag in flags))
    _give(handle, **conditions)
    _strike(handle, weapon)
    assert _swings(live) == [(FOE, mode, sneaks)]


def test_the_target_is_not_its_own_ally_beside_it() -> None:
    handle, live = start([_rogue(), _ally()], seed=2, encounter=[foe(zone_id=cell_id(9, 9))])
    _strike(handle, target=ALLY)
    assert _swings(live) == [(ALLY, "normal", False)]


# ── once per turn ────────────────────────────────────────────────────────────


def test_with_vex_it_is_once_per_turn_and_again_on_another_creatures_turn() -> None:
    fencer = _rogue(
        character_level=10,
        classes={"rogue": 5, "fighter": 5},
        equipment=("shortsword", "shortsword"),
    )
    handle, live = start([fencer], seed=2)
    _strike(handle, "shortsword")
    # Vex: "Advantage on your next attack roll against that creature".
    _strike(handle, "shortsword")
    assert _swings(live) == [(FOE, "normal", False), (FOE, "advantage", True)]
    _strike(handle, "shortsword", use_bonus_action=True)
    assert _swings(live)[2:] == [(FOE, "advantage", False)]

    # The foe's own turn is another turn, so an opportunity attack deals it again.
    act(handle, ROGUE, intent_type="pass")
    act(handle, FOE, intent_type="move", target_zone_id=cell_id(3, 0))
    assert _swings(live)[3:] == [(FOE, "advantage", True)]
    assert events(live, AttackRolled)[-1].is_opportunity_attack


# ── Cleave ───────────────────────────────────────────────────────────────────


class _FinesseGreataxe(BundledAssetLoader):
    """A host's own Greataxe with the Finesse property. No SRD weapon has Cleave and
    qualifies for Sneak Attack."""

    def get_weapon(self, slug: str) -> Weapon | None:
        weapon = super().get_weapon(slug)
        if weapon is None or slug != "greataxe":
            return weapon
        return weapon.model_copy(
            update={"properties": [*weapon.properties, WeaponProperty.FINESSE]}
        )


def _cleave(
    *, allies: list[PartyMemberSpec], conditions: dict[str, str]
) -> list[tuple[str, str, bool]]:
    configure_lib_loader(_FinesseGreataxe())
    handle, live = start(
        [_rogue(equipment=("greataxe",)), *allies],
        seed=2,
        encounter=[foe(), foe(entity_id=OTHER, name="Other", zone_id=cell_id(1, 1))],
    )
    _give(handle, **conditions)
    _strike(handle, "greataxe")
    return _swings(live)


def test_a_cleave_that_qualifies_deals_it_when_the_first_hit_did_not() -> None:
    swings = _cleave(allies=[], conditions={"other": "restrained"})
    assert swings == [(FOE, "normal", False), (OTHER, "advantage", True)]


def test_a_cleave_with_disadvantage_deals_none_beside_an_ally() -> None:
    ally = pc(ALLY, initiative=15, zone_id=cell_id(0, 1))
    swings = _cleave(allies=[ally], conditions={"rogue": "poisoned"})
    assert swings == [(FOE, "disadvantage", False), (OTHER, "disadvantage", False)]


def test_a_cleave_after_a_sneak_attack_deals_no_second_one() -> None:
    swings = _cleave(allies=[], conditions={"foe": "restrained", "other": "restrained"})
    assert swings == [(FOE, "advantage", True), (OTHER, "advantage", False)]
