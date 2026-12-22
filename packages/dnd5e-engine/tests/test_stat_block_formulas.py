"""Stat blocks whose own numbers the engine could not read (SRD 5.2).

Each of these bundled monsters used to raise ``ValueError`` in the middle of its
own turn or of the move that provoked it. ``test_every_stat_block_resolves.py``
sweeps the whole dataset for an escaping error; these pin what each repaired
formula now evaluates to.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine import CombatHandle
from dnd5e_engine.events import AttackRolled, CheckRolled, DamageApplied, SaveRolled
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.testing import rng_factory
from tests.c21_support import act, events, foe, monster_turn, pc, start

HERO = "char:hero"


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(BundledAssetLoader())
    yield
    set_lib_loader_for_tests(None)


class _AlwaysHits(random.Random):
    """Every d20 is a 19 (a hit, never a Critical Hit) and every other die a 1."""

    def randint(self, a: int, b: int) -> int:
        return 19 if (a, b) == (1, 20) else 1


def _fight(slug: str, **fields: Any) -> tuple[CombatHandle, _LiveCombat]:
    """A sturdy hero at 0,0 whose turn it is, with ``slug`` five feet away."""
    hero = pc(hp_current=500, hp_max=500)
    with rng_factory(_AlwaysHits):
        return start([hero], seed=1, encounter=[foe(monster_template_slug=slug, **fields)])


def _walk_away(handle: CombatHandle) -> None:
    act(handle, HERO, intent_type="move", target_zone_id=cell_id(0, 6))


def test_a_cloakers_attach_reads_its_detach_dc_by_ability() -> None:
    """SRD 5.2 Cloaker, Attach: the check to detach it has a DC from its
    Strength; the dataset names the ability where a save does."""
    handle, live = _fight("cloaker")

    _walk_away(handle)

    (check,) = events(live, CheckRolled)
    assert check.dc == 8 + 3 + 3  # Proficiency Bonus 3 (CR 8), Strength 17


@pytest.mark.parametrize(
    ("slug", "damage"),
    [("draconic-spirit", 1 + 4), ("giant-insect", (1 + 3) + 1)],
)
def test_a_foes_stat_block_attack_adds_its_own_modifier(slug: str, damage: int) -> None:
    """Rend (1d6 + @mod) and Poison Jab (1d6 + @mod, and 1d4 Poison) name no
    ability, so a melee attack reads Strength, as a weapon's does: the Giant
    Insect's 17. The Draconic Spirit's numbers are its summoner's, so fought
    with none it has the spec's ``attack_bonus`` for every modifier."""
    handle, live = _fight(slug, attack_bonus=4)

    _walk_away(handle)

    (roll,) = events(live, AttackRolled)
    assert roll.is_opportunity_attack
    assert roll.is_hit
    assert sum(e.amount for e in events(live, DamageApplied)) == damage


@pytest.mark.parametrize(
    ("slug", "dice"),
    [
        ("tiny-animated-object", 1),
        ("small-animated-object", 1),
        ("medium-animated-object", 1),
        ("large-animated-object", 2),
        ("huge-animated-object", 2),
    ],
)
def test_an_animated_object_fought_as_a_foe_slams_at_its_spells_level(slug: str, dice: int) -> None:
    """SRD 5.2 Animated Object, Slam: "1d4 + 3 (Medium or smaller), 2d6 + 3 +
    your spellcasting ability modifier (Large), or 2d12 + 3 + your spellcasting
    ability modifier (Huge)". A foe has no caster, so that modifier is 0; its
    Strength modifier is the ``attack_bonus`` a host seats it with."""
    handle, live = _fight(slug, attack_bonus=3)

    _walk_away(handle)

    (damage,) = events(live, DamageApplied)
    assert (damage.amount, damage.damage_type) == (dice + 3, "force")


def test_a_pit_fiends_bite_forces_a_constitution_save_and_deals_no_later_damage() -> None:
    """SRD 5.2 Pit Fiend, Bite: "18 (3d6 + 8) Piercing damage. If the target is a
    creature, it must make the following saving throw. Constitution Saving
    Throw: DC 21"; the 6d6 Poison damage comes "at the start of each of its
    turns", so the opportunity attack itself does not deal it."""
    handle, live = _fight("pit-fiend")

    _walk_away(handle)

    (save,) = events(live, SaveRolled)
    assert (save.ability, save.source_id) == ("con", "bite")
    assert [e.damage_type for e in events(live, DamageApplied)] == ["piercing"]


def test_a_stirges_opportunity_attack_deals_only_its_attack() -> None:
    """SRD 5.2 Stirge, Proboscis: while attached, the target "takes 5 (2d4)
    Necrotic damage at the start of each of the stirge's turns"."""
    handle, live = _fight("stirge")

    _walk_away(handle)

    assert [e.damage_type for e in events(live, DamageApplied)] == ["piercing"]


def test_an_air_elementals_whirlwind_deals_its_printed_damage() -> None:
    """SRD 5.2 Air Elemental, Whirlwind: "24 (4d10 + 2) Thunder damage ...
    Success: Half damage only." """
    handle, live = _fight("air-elemental")

    act(handle, HERO, intent_type="pass")
    monster_turn(handle)

    (save,) = events(live, SaveRolled)
    assert (save.ability, save.source_id, save.succeeded) == ("str", "whirlwind", True)
    assert [(e.amount, e.damage_type) for e in events(live, DamageApplied)] == [(3, "thunder")]
