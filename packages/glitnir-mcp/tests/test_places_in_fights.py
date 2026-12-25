"""Naming a place on the map: where a teleport leads and where an area lands."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest

from tests.conftest import BROM, MIRA, Player
from tests.test_spells_in_fights import cast, no_cast

Dice = Callable[[int], None]
SLOTS = "level 1: 4/4, level 2: 3/3, level 3: 3/3, level 4: 1/1"


async def begin(player: Player, dice: Dice, *spells: str) -> dict[str, str]:
    """Mira's first turn in the open, Brom and an ogre next to her, another ogre 30 feet
    away. Where each stands, by name."""
    dice(3)
    mira = {**MIRA, "class_levels": {"wizard": 7}, "spells": list(spells)}
    # Some of the spells are on other classes' lists.
    await player.begin({**mira, "house_rule": "Mira learned from every class."}, BROM)
    await player.play("start_fight", monsters=["ogre", "ogre"], distance_ft=30)
    text = await player.play("fight_action", action="end_turn")
    assert "Mira's turn" in text
    at = stands(text)
    assert at == {"Brom": "5,8", "Ogre 1": "6,7", "Mira": "5,7", "Ogre 2": "11,8"}
    return at


def stands(text: str) -> dict[str, str]:
    return dict(re.findall(r"^- (.+?): .*?, at (\d+,\d+)", text, re.MULTILINE))


async def test_misty_step_goes_where_the_player_points(player: Player, dice: Dice) -> None:
    await begin(player, dice, "misty-step")
    text = await cast(player, "misty-step", cell="8,2")
    assert "Mira teleports 25 ft (5,7 -> 8,2)." in text
    # The ogre next to her makes no Opportunity Attack, and the turn goes on.
    assert "attack" not in text and "rules engine" not in text
    assert "Mira's turn: has action, 30 ft of movement, reaction left" in text
    assert stands(text)["Mira"] == "8,2"


@pytest.mark.parametrize(
    ("where", "reason"),
    [
        ({}, "Say where to: a free `cell` that Mira can see within 30 ft"),
        ({"cell": "19,7"}, "out of range). 19,7 is 70 ft away"),
        ({"cell": "50,5"}, "The map runs from 0,0"),
        ({"cell": "5,8"}, "Brom stands at 5,8"),
        ({"cell": "8,2", "targets": ["Brom"]}, "takes nobody along"),
    ],
)
async def test_a_teleport_that_cannot_be_costs_nothing(
    player: Player, dice: Dice, where: dict[str, Any], reason: str
) -> None:
    await begin(player, dice, "misty-step")
    text = await player.denied("fight_action", action="cast_spell", spell="misty-step", **where)
    assert reason in text
    text = await player.play("get_campaign")
    assert SLOTS in text and "misty-step 1/1 until a Long Rest" in text
    assert stands(text)["Mira"] == "5,7"


async def test_dimension_door_takes_a_friend_along(player: Player, dice: Dice) -> None:
    await begin(player, dice, "dimension-door")
    text = await cast(player, "dimension-door", "Brom", cell="1,1")
    assert "Mira teleports 30 ft (5,7 -> 1,1)." in text
    assert "Brom teleports" in text
    # The ogres' turns are played by now: they came after them.
    assert stands(text)["Mira"] == "1,1"
    # It worked: nobody is told to apply the damage of one that fails.
    assert "rules engine" not in text and "4d6" not in text


@pytest.mark.parametrize(
    ("company", "reason"),
    [
        (["Ogre 1"], "Ogre 1 can't come along"),
        (["Ogre 2"], "Ogre 2 can't come along"),
        (["Brom", "Ogre 1"], "Brom and Ogre 1 can't come along"),
    ],
)
async def test_dimension_door_takes_one_friend_beside_the_caster(
    player: Player, dice: Dice, company: list[str], reason: str
) -> None:
    await begin(player, dice, "dimension-door", "misty-step")
    why = await no_cast(player, "dimension-door", *company, cell="1,1")
    assert f"{reason}: Dimension Door takes one living friend within 5 ft of Mira" in why
    await cast(player, "misty-step", cell="8,2")
    assert "Brom can't come" in await no_cast(player, "dimension-door", "Brom", cell="1,1")


async def test_a_blinded_caster_is_told_why_misty_step_fails(player: Player, dice: Dice) -> None:
    await begin(player, dice, "misty-step", "fireball")
    dark = {"kind": "condition", "condition": "blinded", "reason": "Sand in the eyes."}
    await player.play("make_ruling", target="Mira", **dark)
    why = await no_cast(player, "misty-step", cell="8,2")
    assert "Mira is Blinded and can't see it." in why
    # "A point you choose within range" need not be seen.
    assert "Blinded" not in await no_cast(player, "fireball", cell="5,40")


async def test_clouds_jaunt_is_a_teleport(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(
        {**BROM, "species": "goliath", "choices": [*BROM["choices"], "clouds-jaunt"]}
    )
    await player.play("start_fight", monsters=["ogre"], distance_ft=30)
    jaunt = {"action": "use_feature", "feature": "clouds-jaunt"}
    assert "Say where to" in await player.denied("fight_action", **jaunt)
    text = await player.play("fight_action", **jaunt, cell="7,3")
    assert "Brom teleports" in text and stands(text)["Brom"] == "7,3"
    assert "clouds-jaunt 2/3" in await player.play("get_campaign")


async def test_a_fireball_lands_on_a_cell_and_names_all_it_catches(
    player: Player, dice: Dice
) -> None:
    await begin(player, dice, "fireball")
    text = await player.play(
        "fight_action", action="cast_spell", spell="fireball", cell="12,8", preview=True
    )
    assert "The 20-ft sphere from 12,8 would catch Ogre 2." in text
    text = await player.play(
        "fight_action", action="cast_spell", spell="fireball", cell="9,8", preview=True
    )
    assert "would catch Brom (a friend), Ogre 1, Mira (the caster), Ogre 2." in text
    assert SLOTS in await player.play("get_campaign")
    text = await cast(player, "fireball", cell="10,8")
    assert "a 20-ft sphere at 10,8: catches Ogre 1, Ogre 2." in text


async def test_a_spell_that_would_miss_the_one_named_is_not_cast(
    player: Player, dice: Dice
) -> None:
    await begin(player, dice, "burning-hands", "fireball")
    why = await no_cast(player, "burning-hands", "Ogre 2")
    assert "The 15-ft cone from 5,7 wouldn't reach Ogre 2" in why
    why = await no_cast(player, "fireball", "Ogre 1", "Ogre 2", cell="6,7")
    assert "wouldn't reach Ogre 2" in why
    assert SLOTS in await player.play("get_campaign")
    text = await cast(player, "burning-hands", cell="6,7")
    assert "catches Ogre 1." in text


@pytest.mark.parametrize(
    ("spell", "where", "reason"),
    [
        ("fireball", {}, "or the `cell` it is aimed at"),
        ("fireball", {"cell": "somewhere"}, "Write it as column,row"),
        ("magic-missile", {"cell": "6,7"}, "Magic Missile isn't aimed at a cell"),
        ("wall-of-fire", {"cell": "6,7"}, "Wall of Fire isn't aimed at a cell"),
        ("spirit-guardians", {"cell": "6,7"}, "Spirit Guardians isn't aimed at a cell"),
        ("magic-missile", {"targets": ["Ogre 1"], "preview": True}, "works out no area"),
        ("fog-cloud", {"cell": "30,7"}, "The map runs"),
        ("fog-cloud", {"cell": "6,7", "preview": True}, "can't show whom this would catch"),
        ("phantasmal-force", {"cell": "6,7"}, "Phantasmal Force isn't aimed at a cell"),
        (
            "conjure-woodland-beings",
            {"cell": "6,7"},
            "Conjure Woodland Beings isn't aimed at a cell",
        ),
        ("silence", {"cell": "6,7", "targets": ["Ogre 1"]}, "Name its `cell` without `targets`"),
        ("stinking-cloud", {"cell": "3,3", "targets": ["Ogre 1"]}, "without `targets`"),
        # Named by the place alone, or by who stands there.
        ("burning-hands", {"cell": "11,8"}, "The 15-ft cone from 5,7 wouldn't reach 11,8."),
        ("lightning-bolt", {"cell": "11,8"}, "wouldn't reach 11,8. It points in one of eight"),
        ("lightning-bolt", {"targets": ["Ogre 2"]}, "wouldn't reach Ogre 2. It points in one"),
        ("thunderwave", {"cell": "11,8", "preview": True}, "wouldn't reach 11,8."),
        (
            "conjure-woodland-beings",
            {"targets": ["Ogre 2"]},
            "wouldn't reach Ogre 2. Move first, or",
        ),
    ],
)
async def test_a_place_that_means_nothing_is_said_to(
    player: Player, dice: Dice, spell: str, where: dict[str, Any], reason: str
) -> None:
    await begin(player, dice, spell)
    text = await player.denied("fight_action", action="cast_spell", spell=spell, **where)
    assert reason in text
    assert SLOTS in await player.play("get_campaign")


@pytest.mark.parametrize("spell", ["stinking-cloud", "silence"])
async def test_a_cloud_at_a_cell_is_told_and_not_put_on_its_caster(
    player: Player, dice: Dice, spell: str
) -> None:
    await begin(player, dice, spell)
    text = await cast(player, spell, cell="11,8")
    assert "The rules engine doesn't work out what it does at 11,8." in text
    assert "20-foot-radius Sphere" in text
    assert "Poison" not in (told := text.partition("The rules engine")[0])
    assert "Silenced" not in told and " save" not in told
    assert "poisoned" not in text.rpartition("On the map")[2]
    assert "deafened" not in text.rpartition("On the map")[2]


async def test_web_restrains_whom_it_catches(player: Player, dice: Dice) -> None:
    await begin(player, dice, "web")
    text = await cast(player, "web", cell="12,8")
    assert "catches Ogre 2." in text and "fire damage" not in text.partition("The rules")[0]
    assert ("Ogre 2 is now restrained" in text) == ("- fails" in text)
    assert "doesn't work out who gets caught on a later turn, and the fire" in text


async def test_one_named_in_the_area_needs_no_path_from_the_caster(
    player: Player, dice: Dice
) -> None:
    dice(2)
    await player.begin({**MIRA, "spells": ["fireball"]})
    await player.play("start_fight", monsters=["ogre"], map="dungeon-rooms")
    why = await no_cast(player, "fireball", "Ogre 1")
    assert "Behind a wall from here: Ogre 1." in why
    aim = {"action": "cast_spell", "spell": "fireball", "targets": ["Ogre 1"], "cell": "10,3"}
    text = await player.play("fight_action", **aim, preview=True)
    assert "would catch Ogre 1." in text
    assert "Mira has action, bonus action, 30 ft of movement, reaction left." in text
    assert "catches Ogre 1." in await player.play("fight_action", **aim)


async def test_sparing_a_friend_is_refused_as_what_it_is(player: Player, dice: Dice) -> None:
    """Mira is a level 5 Evoker, and Sculpt Spells comes at 6: the area is worked out,
    only nobody may be left out of it."""
    dice(3)
    await player.begin({**MIRA, "class_levels": {"wizard": 5}, "spells": ["fireball"]}, BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=30)
    while "Mira's turn: has" not in await player.play("get_campaign"):
        await player.play("fight_action", action="end_turn")
    at = stands(await player.play("get_campaign"))
    aim = {"action": "cast_spell", "spell": "fireball", "cell": at["Brom"], "preview": True}
    assert "Brom (a friend)" in await player.play("fight_action", **aim)
    why = await player.denied("fight_action", **aim, spare=["Brom"])
    assert "`spare` is for a spell that lets its caster choose" in why
    assert "no area" not in why


async def test_a_spirit_is_a_friend_in_an_area(player: Player, dice: Dice) -> None:
    dice(5)
    wizard = {"class_levels": {"wizard": 17}, "spells": ["summon-dragon", "ice-storm"]}
    await player.begin({**MIRA, **wizard})
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    text = await player.play("fight_action", action="cast_spell", spell="summon-dragon", cell="9,3")
    await player.play("fight_action", action="end_turn")
    text = await player.play("get_campaign")
    if "Draconic Spirit's turn" in text:
        await player.play("fight_action", action="end_turn")
    where = stands(await player.play("get_campaign"))["Draconic Spirit"]
    storm = {"action": "cast_spell", "spell": "ice-storm", "cell": where, "preview": True}
    assert "Draconic Spirit (a friend)" in await player.play("fight_action", **storm)


async def test_an_item_lands_its_spell_on_a_cell(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin({**MIRA, "equipment": ["necklace of fireballs"]})
    text = await player.play("start_fight", monsters=["ogre", "ogre"], distance_ft=30)
    bead = {"action": "use_item", "item": "necklace of fireballs", "option": "throw bead"}
    text = await player.play("fight_action", **bead, cell=stands(text)["Ogre 2"])
    assert "Ogre 2" in text.partition("catches ")[2].partition(".")[0]


async def test_a_potion_is_drunk_and_goes_to_no_cell(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"])
    drink = {"action": "use_item", "item": "potion of healing"}
    why = await player.denied("fight_action", **drink, cell="7,5")
    assert "Potion of Healing isn't aimed at a cell" in why
    assert "Brom heals" in await player.play("fight_action", **drink)


async def test_items_and_features_take_a_cell_too(player: Player, dice: Dice) -> None:
    dice(3)
    drake = {
        **BROM,
        "species": "dragonborn",
        "equipment": ["longsword", "cape of the mountebank"],
        "choices": [*BROM["choices"], "dr:fire"],
    }
    await player.begin(drake)
    text = await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    ogre = stands(text)["Ogre 1"]
    breath = {"action": "use_feature", "feature": "breath-weapon", "option": "cone"}
    text = await player.play("fight_action", **breath, cell=ogre, preview=True)
    assert "would catch Ogre 1." in text
    text = await player.play("fight_action", **breath, cell=ogre)
    assert "catches Ogre 1." in text
    await player.play("fight_action", action="end_turn")
    cape = {"action": "use_item", "item": "cape of the mountebank"}
    assert "Say where to" in await player.denied("fight_action", **cape)
    text = await player.play("fight_action", **cape, cell="1,1")
    assert "Brom teleports" in text


async def test_an_action_without_a_place_refuses_one(player: Player, dice: Dice) -> None:
    await begin(player, dice, "fireball")
    why = await player.denied("fight_action", action="attack", targets=["Ogre 1"], cell="6,7")
    assert "attack takes no `cell`" in why


async def test_a_point_behind_a_wall_is_said_to_be(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin({**MIRA, "spells": ["fireball"]})
    await player.play("start_fight", monsters=["ogre"], map="dungeon-rooms")
    why = await no_cast(player, "fireball", cell="16,5")
    assert "16,5 is 60 ft away. Behind a wall from here: 16,5." in why
