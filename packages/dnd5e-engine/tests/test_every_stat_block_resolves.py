"""Every bundled stat block fights: no formula error escapes, none is refused.

Each monster takes turns against a hero in its reach and then sees that hero
walk out of it, live, with every d20 a 20 and again with every d20 a 1, so that
an attack's damage, a save's failure and a save's success all resolve. An act
whose formula the engine can't evaluate is refused (``CastFailed`` with its
``action_slug``); ``KNOWN_REFUSALS`` lists the ones the dataset still causes.
"""

from __future__ import annotations

import random
from collections.abc import Iterator

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine.events import AttackRolled, CastFailed
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import GridScene
from dnd5e_engine.testing import rng_factory
from tests.c21_support import act, events, foe, monster_turn, pc, start

LOADER = BundledAssetLoader()
SLUGS = sorted(LOADER.list_slugs("monsters"))
HERO = "char:hero"

#: ``(monster, action, spell)`` refused on the monster's own turn. SRD 5.2
#: Phantasmal Killer is a Wisdom save its record leaves unnamed; the other two make
#: their target save against the DC of the spell that conjures them, which none did.
KNOWN_REFUSALS = {
    ("night-hag", "spellcasting", "phantasmal-killer"),
    ("fiend-steed", "fell-glare", ""),
    ("giant-insect", "venomous-spew", ""),
}

#: Stat blocks with no melee attack to make an opportunity attack with.
NO_OPPORTUNITY_ATTACK = {"avatar-of-death", "giant-fly", "seahorse", "shrieker-fungus"}


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(LOADER)
    yield
    set_lib_loader_for_tests(None)


class _High(random.Random):
    def randint(self, a: int, b: int) -> int:
        return 20 if (a, b) == (1, 20) else super().randint(a, b)


class _Low(random.Random):
    def randint(self, a: int, b: int) -> int:
        return 1 if (a, b) == (1, 20) else super().randint(a, b)


def _refusals(live: _LiveCombat, slug: str) -> set[tuple[str, str | None, str]]:
    return {(slug, e.action_slug, e.spell_id) for e in events(live, CastFailed)}


@pytest.mark.parametrize("slug", SLUGS)
def test_a_stat_blocks_turns_and_opportunity_attack_resolve(slug: str) -> None:
    refused: set[tuple[str, str | None, str]] = set()
    for dice in (_High, _Low):
        # A Speed that takes it out of the longest reach, the Balor's 30 feet.
        hero = pc(hp_current=5000, hp_max=5000, base_speed=60)
        scene = GridScene(width=20, height=10)
        with rng_factory(dice):
            handle, live = start([hero], seed=1, encounter=[foe(monster_template_slug=slug)])
        for _ in range(2):
            act(handle, HERO, intent_type="pass")
            monster_turn(handle)
        refused |= _refusals(live, slug)

        with rng_factory(dice):
            handle, live = start(
                [hero], seed=1, encounter=[foe(monster_template_slug=slug)], grid_scene=scene
            )
        act(handle, HERO, intent_type="move", target_zone_id=cell_id(12, 0))
        assert _refusals(live, slug) == set()
        provoked = any(e.is_opportunity_attack for e in events(live, AttackRolled))
        assert provoked == (slug not in NO_OPPORTUNITY_ATTACK)

    assert refused == {row for row in KNOWN_REFUSALS if row[0] == slug}
