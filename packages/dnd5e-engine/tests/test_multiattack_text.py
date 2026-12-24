"""A Multiattack's text, read into the acts it allows, over the bundled stat blocks.

The wording is each stat block's own (SRD 5.2).
"""

from __future__ import annotations

import logging

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine.activities.monster_actions import (
    MULTIATTACK_SLUG,
    Multiattack,
    Option,
    multiattack_count,
    read_multiattack,
)

LOADER = BundledAssetLoader()


def _options(options: tuple[Option, ...]) -> str:
    return "|".join(o.slug + (f"<{o.spell}>" if o.spell else "") for o in options)


def _written(read: Multiattack) -> str:
    ways = " or ".join(
        " + ".join(
            f"{'' if step.attack else 'uses '}{step.times} {_options(step.options)}" for step in way
        )
        for way in read.ways
    )
    swaps = [
        f"{swap.gives_up or 'any'} {swap.only or 'attack'} for {_options(swap.options)}"
        for swap in read.swaps
    ]
    return "; ".join([ways, *swaps])


@pytest.mark.parametrize(
    ("slug", "read"),
    [
        # "makes one Bite attack and three Claw attacks"
        ("xorn", "1 bite + 3 claw"),
        # "makes two Rotting Fist attacks and uses Dreadful Glare"
        ("mummy", "2 rotting-fist + uses 1 dreadful-glare"),
        # "makes three attacks, using Storm Blade or Storm Bolt in any combination"
        ("djinni", "3 storm-blade|storm-bolt"),
        # "makes one Bite attack and three other attacks, using Claw or Tail in any
        # combination"
        ("tarrasque", "1 bite + 3 claw|tail"),
        # "makes one Claws attack and one Tail attack, or it makes two Hurl Flame
        # attacks"
        ("barbed-devil", "1 claws + 1 tail or 2 hurl-flame"),
        # "makes three Radiant Sword attacks or uses Holy Burst twice"
        ("planetar", "3 radiant-sword or uses 2 holy-burst"),
        # "makes as many Bite attacks as it has heads": "The hydra has five heads."
        ("hydra", "5 bite"),
        # "makes two Slam attacks, or it makes three Slam attacks if it used Hasten
        # this turn"
        ("clay-golem", "2 slam"),
        # "makes three Rend attacks. It can replace one attack with a use of (A)
        # Paralyzing Breath or (B) Spellcasting to cast Ice Knife"
        (
            "adult-silver-dragon",
            "3 rend; 1 attack for paralyzing-breath|spellcasting<Ice Knife>",
        ),
        # The same, "It can replace one attack with a use of (A) Spellcasting to cast
        # Guiding Bolt (level 4 version) or (B) Weakening Breath."
        (
            "ancient-gold-dragon",
            "3 rend; 1 attack for spellcasting<Guiding Bolt>|weakening-breath",
        ),
        # "makes two Bite attacks. It can replace any attack with a use of Poisonous
        # Spittle."
        ("guardian-naga", "2 bite; any attack for poisonous-spittle"),
        # "makes one Ram attack, one Bite attack, and one Claw attack. It can replace
        # the Claw attack with a use of Fire Breath if available."
        ("chimera", "1 ram + 1 bite + 1 claw; 1 claw for fire-breath"),
    ],
)
def test_a_multiattack_reads_as_its_stat_block_prints_it(slug: str, read: str) -> None:
    monster = LOADER.get_monster(slug)
    assert monster is not None
    action = next(a for a in monster.actions if a.slug == MULTIATTACK_SLUG)
    assert _written(read_multiattack(monster, action)) == read


def test_every_multiattack_names_its_actions(caplog: pytest.LogCaptureFixture) -> None:
    """All but the Giant Insect's, whose number of attacks is "equal to half this
    spell's level"."""
    count = 0
    with caplog.at_level(logging.WARNING):
        for slug in sorted(LOADER.list_slugs("monsters")):
            monster = LOADER.get_monster(slug)
            assert monster is not None
            multiattack_count(monster)
            count += any(a.slug == MULTIATTACK_SLUG for a in monster.actions)
    assert count == 181
    assert [r.args[0] for r in caplog.records if isinstance(r.args, tuple)] == ["giant-insect"]
