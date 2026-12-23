"""A to-hit bonus limited to one kind of attack raises only that kind.

SRD 5.2 +1 Wand of the War Mage: "While holding this wand, you gain a bonus to
spell attack rolls determined by the wand's rarity."

SRD 5.2 Bless: "Whenever a target makes an attack roll or a saving throw before
the spell ends, the target adds 1d4 to the attack roll or save."

A host passes such a bonus as an active effect with Foundry's four keys, one per
kind: ``mwak`` (melee weapon), ``rwak`` (ranged weapon), ``msak`` (melee spell)
and ``rsak`` (ranged spell).
"""

from __future__ import annotations

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine.events import AttackRolled
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectChange, ActiveEffectDuration
from tests.c20_support import act, events, foe, monster_turn, pc, start

_HERO = "char:hero"
_FOE = "mon:foe"
_CASTER = {
    "class_slug": "wizard",
    "character_level": 5,
    "intelligence": 18,
    "spells_known": ["fire-bolt", "shocking-grasp"],
}

#: One attack of each kind, as the intent that makes it.
_ATTACKS = {
    "mwak": {"intent_type": "attack", "weapon_id": "longsword"},
    "rwak": {"intent_type": "attack", "weapon_id": "longbow"},
    "msak": {"intent_type": "cast_spell", "spell_id": "shocking-grasp"},
    "rsak": {"intent_type": "cast_spell", "spell_id": "fire-bolt"},
}


def _effect(
    *kinds: str, value: str = "2", target_id: str = _HERO, flags: dict | None = None
) -> ActiveEffect:
    """An effect adding ``value`` to the attack rolls of each of ``kinds``."""
    return ActiveEffect(
        id="effect:bonus",
        name="Bonus",
        origin="item:test",
        target_id=target_id,
        changes=[
            ActiveEffectChange(key=f"system.bonuses.{kind}.attack", mode="add", value=value)
            for kind in kinds
        ],
        duration=ActiveEffectDuration(),
        flags=flags or {},
    )


def _bonus(attack: AttackRolled) -> int:
    """What the active effects added to the roll."""
    assert attack.natural is not None
    assert attack.modifier is not None
    return attack.roll_total - attack.natural - attack.modifier


def _hero_bonus(kind: str, *effects: ActiveEffect, seed: int = 1) -> int:
    handle, live = start([pc(**_CASTER)], seed=seed, active_effects=effects)
    act(handle, _HERO, target_id=_FOE, **_ATTACKS[kind])
    [attack] = events(live, AttackRolled)
    return _bonus(attack)


def _raised_by(*effects: ActiveEffect) -> dict[str, int]:
    return {kind: _hero_bonus(kind, *effects) for kind in _ATTACKS}


def test_a_spell_attack_bonus_never_raises_a_weapon_attack() -> None:
    assert _raised_by(_effect("msak", "rsak")) == {"mwak": 0, "rwak": 0, "msak": 2, "rsak": 2}


def test_the_bundled_wand_of_the_war_mage_raises_spell_attacks_only() -> None:
    """The dataset's own +2 effect, handed over the way a host does."""
    wand = BundledAssetLoader().get_item("1-wand-of-the-war-mage")
    assert wand is not None
    assert "bonus to spell attack rolls" in wand.description
    [plus_two] = [e for e in wand.passive_effects if e.name == "War Mage +2"]
    effect = _effect().model_copy(
        update={
            "changes": [
                ActiveEffectChange(key=c.key, mode="add", value=c.value) for c in plus_two.changes
            ]
        }
    )
    assert _raised_by(effect) == {"mwak": 0, "rwak": 0, "msak": 2, "rsak": 2}


@pytest.mark.parametrize("only", list(_ATTACKS))
def test_a_bonus_to_one_kind_raises_that_kind_alone(only: str) -> None:
    assert _raised_by(_effect(only)) == {kind: 2 if kind == only else 0 for kind in _ATTACKS}


def test_a_bonus_to_every_kind_adds_once_to_any_attack() -> None:
    assert _raised_by(_effect("mwak", "rwak", "msak", "rsak")) == dict.fromkeys(_ATTACKS, 2)


def test_two_effects_on_the_same_kind_stack() -> None:
    wand = _effect("msak", "rsak")
    ring = _effect("mwak", "rwak", "msak", "rsak", value="1").model_copy(
        update={"id": "effect:ring"}
    )
    assert _raised_by(wand, ring) == {"mwak": 1, "rwak": 1, "msak": 3, "rsak": 3}


@pytest.mark.parametrize("kind", ["mwak", "rsak"])
def test_a_die_on_every_kind_is_rolled_once(kind: str) -> None:
    """Bless's shape: across seeds the bonus is one d4, never a second die."""
    bless = _effect("mwak", "rwak", "msak", "rsak", value="1d4")
    assert {_hero_bonus(kind, bless, seed=seed) for seed in range(1, 40)} == {1, 2, 3, 4}


def test_a_weapon_only_effect_still_raises_every_weapon_attack_and_no_spell() -> None:
    """The ``applicable_action_types`` restriction holds whichever key carries
    the bonus."""
    flags = {"applicable_action_types": ["attack"]}
    sword = _effect(flags=flags).model_copy(
        update={"changes": [ActiveEffectChange(key="attack.roll.bonus", mode="add", value=2)]}
    )
    weapons_only = {"mwak": 2, "rwak": 2, "msak": 0, "rsak": 0}
    assert _raised_by(sword) == weapons_only
    assert _raised_by(_effect("mwak", "rwak", "msak", "rsak", flags=flags)) == weapons_only


@pytest.mark.parametrize(
    "template",
    [
        {},  # the synthesized swing of a foe with no stat block
        {"monster_template_slug": "allosaurus"},  # an attack that names no type
        {"monster_template_slug": "aboleth"},  # Tentacle: melee, no classification
    ],
)
@pytest.mark.parametrize(
    ("kinds", "expected"),
    [(("mwak",), 2), (("rwak", "msak", "rsak"), 0), (("mwak", "rwak", "msak", "rsak"), 2)],
)
def test_a_monsters_own_attack_is_a_melee_weapon_attack(
    template: dict, kinds: tuple[str, ...], expected: int
) -> None:
    """A stat block's attack carries no weapon and often no classification;
    it is still not a spell attack."""
    handle, live = start(
        [pc(hp_current=500, hp_max=500)],
        seed=1,
        encounter=[foe(zone_id=cell_id(1, 0), **template)],
        active_effects=[_effect(*kinds, target_id=_FOE)],
    )
    act(handle, _HERO, intent_type="pass")
    monster_turn(handle)
    attacks = [a for a in events(live, AttackRolled) if a.attacker_id == _FOE]
    assert attacks
    assert {_bonus(a) for a in attacks} == {expected}
