"""What a spell or a hit does in a fight, and what the reply says of the rest."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from tests.conftest import BROM, MIRA, Player

Dice = Callable[[int], None]
BY_HAND = "The rules engine doesn't work out"


# One wizard casts the spells of every class here.
ANY_LIST = "Mira learns spells from every class's list."


async def mira_casts(player: Player, *spells: str, foe: str = "ogre", **changes: Any) -> None:
    """A fight with one foe next to a wizard who has these spells ready."""
    await player.begin({**MIRA, "spells": list(spells), "house_rule": ANY_LIST, **changes})
    await player.play("start_fight", monsters=[foe], distance_ft=5)


async def cast(player: Player, spell: str, *targets: str, **rest: Any) -> str:
    return await player.play(
        "fight_action", action="cast_spell", spell=spell, targets=list(targets), **rest
    )


async def no_cast(player: Player, spell: str, *targets: str, **rest: Any) -> str:
    return await player.denied(
        "fight_action", action="cast_spell", spell=spell, targets=list(targets), **rest
    )


@pytest.mark.parametrize(
    ("spell", "targets", "option", "left_to_do"),
    [
        ("mirror-image", [], None, "Duplicate A, Duplicate B and Duplicate C do"),
        ("aid", ["Mira"], None, "does to the Hit Point maximum"),
        ("darkvision", ["Mira"], None, "what Darkvision does to the senses"),
        ("hex", ["Ogre"], "Strength", "what Hexed Strength does to ability checks"),
        ("call-lightning", ["Ogre"], None, "what it does after this turn"),
        ("acid-arrow", ["Ogre"], None, "what it does after this turn"),
        ("haste", ["Mira"], None, "the extra action it gives each turn"),
        ("ice-knife", ["Ogre"], None, "the explosion and its saving throw"),
    ],
)
async def test_what_a_spell_leaves_to_the_table_is_told(
    player: Player,
    dice: Dice,
    spell: str,
    targets: list[str],
    option: str | None,
    left_to_do: str,
) -> None:
    dice(3)
    await mira_casts(player, spell)
    text = await cast(player, spell, *targets, option=option)
    assert BY_HAND in text
    told = text.split(BY_HAND, 1)[1].partition(". Apply the text")[0]
    assert left_to_do in told
    assert ("after this turn" in told) == ("after this turn" in left_to_do)  # Nothing twice.


@pytest.mark.parametrize(
    ("spell", "targets"),
    [("hunters-mark", ["Ogre"]), ("bless", ["Mira"]), ("scorching-ray", ["Ogre"])],
)
async def test_a_spell_the_engine_plays_whole_needs_no_notice(
    player: Player, dice: Dice, spell: str, targets: list[str]
) -> None:
    dice(3)
    await mira_casts(player, spell)
    assert "rules engine" not in await cast(player, spell, *targets)


async def test_only_one_of_a_spells_choices_happens(player: Player, dice: Dice) -> None:
    dice(3)
    await mira_casts(player, "hex")
    text = await no_cast(player, "hex", "Ogre")
    assert "The caster chooses one" in text
    assert "Hexed Strength, Hexed Dexterity" in text
    text = await cast(player, "hex", "Ogre", option="wisdom")
    assert text.count("Hexed") == text.count("Hexed Wisdom")


async def test_an_area_takes_a_shape_without_being_asked(player: Player, dice: Dice) -> None:
    dice(3)
    await mira_casts(player, "wall-of-fire", class_levels={"wizard": 7})
    text = await cast(player, "wall-of-fire", "Ogre")
    assert text.count("Ogre 1 rolls a dex save") == 1


@pytest.mark.parametrize(
    ("spell", "reason"),
    [
        ("shield", "Shield is a Reaction"),
        ("counterspell", "Counterspell is a Reaction"),
        ("true-strike", "Use attack with the weapon instead"),
        ("sorcerous-burst", "Tell what happens from its text"),
    ],
)
async def test_a_spell_that_cannot_be_played_costs_nothing(
    player: Player, dice: Dice, spell: str, reason: str
) -> None:
    dice(3)
    await mira_casts(player, spell)
    assert reason in await no_cast(player, spell, "Ogre")
    text = await player.play("get_campaign")
    assert "level 1: 4/4, level 2: 3/3, level 3: 2/2" in text
    assert "has action, bonus action" in text


async def test_magic_weapon_goes_on_the_weapon_carried(player: Player, dice: Dice) -> None:
    dice(3)
    await mira_casts(player, "magic-weapon")
    assert "Magic Weapon +1 takes effect" in await cast(player, "magic-weapon")
    text = await player.play(
        "fight_action", action="attack", weapon="quarterstaff", targets=["ogre"]
    )
    assert "Mira attacks Ogre 1" in text


async def test_beams_and_rays_go_where_the_player_says(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(
        {**MIRA, "spells": ["eldritch-blast", "scorching-ray"], "house_rule": ANY_LIST}
    )
    await player.play("start_fight", monsters=["ogre", "ogre"], distance_ft=30)
    why = await no_cast(player, "eldritch-blast", "Ogre 1", "Ogre 2", "Ogre 2")
    assert "Name at most 2" in why
    text = await cast(player, "eldritch-blast", "Ogre 1", "Ogre 2")
    assert text.count("Mira attacks Ogre 1") == 1
    assert text.count("Mira attacks Ogre 2") == 1


async def test_a_warlock_spends_the_slot_there_is(player: Player, dice: Dice) -> None:
    dice(3)
    await mira_casts(
        player,
        "hex",
        class_levels={"warlock": 5},
        subclass=None,
    )
    text = await cast(player, "hex", "Ogre", option="Strength")
    assert "Mira casts Hex with a level 3 slot" in text


@pytest.mark.parametrize(
    ("weapon", "said"),
    [
        ("longsword", "Sap: Ogre 1 has Disadvantage on its next attack roll."),
        ("javelin", "Slow: Ogre 1 moves 10 ft less until Brom's next turn."),
        ("shortsword", "Vex: Ogre 1 gives Brom Advantage on the next attack roll against it."),
    ],
)
async def test_a_mastery_that_works_later_is_told(
    player: Player, dice: Dice, weapon: str, said: str
) -> None:
    dice(3)
    gear = [*BROM["equipment"], "shortsword"]
    choices = [*BROM["choices"], *(f"mastery:{w}" for w in ("longsword", "javelin", "shortsword"))]
    await player.begin({**BROM, "equipment": gear, "choices": choices})
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    told = []
    for _ in range(2):
        text = await player.play("fight_action", action="attack", weapon=weapon, targets=["ogre"])
        missed = "Brom attacks Ogre 1: rolls" in text and "misses" in text
        assert missed != (said in text), text
        told.append(said in text)
    assert any(told)


async def test_a_mastery_not_chosen_is_not_told(player: Player, dice: Dice) -> None:
    dice(3)
    choices = [*BROM["choices"], "mastery:javelin", "mastery:maul", "mastery:spear"]
    await player.begin({**BROM, "choices": choices})
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    for _ in range(2):
        text = await player.play(
            "fight_action", action="attack", weapon="longsword", targets=["ogre"]
        )
        assert "Sap:" not in text


async def test_a_spiritual_weapon_strikes_again(player: Player, dice: Dice) -> None:
    dice(3)
    await mira_casts(player, "spiritual-weapon")
    assert "Name in `targets`" in await no_cast(player, "spiritual-weapon")
    text = await cast(player, "spiritual-weapon", "Ogre")
    assert "Mira attacks Ogre 1" in text
    assert "with `spell`: 'spiritual-weapon'" in text
    strike = {"action": "attack", "spell": "spiritual-weapon", "targets": ["ogre"]}
    assert "nothing was spent" in await player.denied("fight_action", **strike)
    text = await player.play("fight_action", action="dodge")
    assert "Mira's turn" in text
    assert "Mira attacks Ogre 1" in await player.play("fight_action", **strike)


@pytest.mark.parametrize("spell", ["darkness", "arcane-eye", "fog-cloud"])
async def test_a_spell_that_only_marks_concentration_gives_its_text(
    player: Player, dice: Dice, spell: str
) -> None:
    dice(3)
    await mira_casts(player, spell, class_levels={"wizard": 7})
    text = await cast(player, spell, "Ogre")
    assert f"{BY_HAND} what it does." in text
    assert "Ogre 1 takes" not in text.partition("Round")[0]


async def test_a_rage_does_not_give_its_long_text_each_time(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin({**BROM, "class_levels": {"barbarian": 1}, "subclass": None, "choices": []})
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    text = await player.play("fight_action", action="use_feature", feature="rage")
    assert "Rage takes effect on Brom" in text
    assert BY_HAND not in text


async def test_a_spell_that_heals_its_caster_needs_no_target(player: Player, dice: Dice) -> None:
    dice(3)
    await mira_casts(player, "false-life")
    assert "on themself only" in await no_cast(player, "false-life", "Ogre")
    assert "Mira gains" in await cast(player, "false-life")


async def test_until_the_start_of_your_next_turn_is_over_when_that_turn_starts(
    player: Player, dice: Dice
) -> None:
    """Ray of Frost: "its Speed is reduced by 10 feet until the start of your next turn"."""
    dice(3)
    await player.begin({**MIRA, "spells": ["ray-of-frost"]})
    await player.play("start_fight", monsters=["ogre"], distance_ft=30)
    text = await cast(player, "ray-of-frost", "Ogre")
    before, foes_turn, rest = text.partition("Ogre 1's turn begins.")
    assert foes_turn
    assert "Reduced Movement takes effect on Ogre 1" in before
    after = rest.partition("Mira's turn begins.")[2]
    assert "Reduced Movement on Ogre 1 ends" in after
