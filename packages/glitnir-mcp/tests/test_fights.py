"""Fights through the tools: played, refused, resumed and closed."""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from dnd5e_engine import GridScene, WallSegment
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.testing import registry
from mcp import Client

from glitnir_mcp import battle, fights
from glitnir_mcp.kept import SHELF
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store
from tests.conftest import BROM, MIRA, Player, hp_in

Dice = Callable[[int], None]


def turn(text: str) -> str | None:
    found = re.search(r"Round \d+, (.+?)'s turn", text)
    return found[1] if found else None


def foes(text: str) -> list[tuple[int, str]]:
    """The standing foes of the last map, nearest first."""
    shown = text.rsplit("On the map", 1)[-1]
    lines = re.findall(r"- (.+ \d+)(?: \(\w\))?: (?!down)(.*)", shown)
    return sorted(
        (int(away[1]) if (away := re.search(r"(\d+) ft away", rest)) else 0, name)
        for name, rest in lines
    )


async def fight_on(player: Player, text: str, *, calls: int = 200) -> str:
    """Play every turn simply: close in, strike, pass. Returns the last text."""
    for _ in range(calls):
        if turn(text) is None:
            return text
        away, foe = foes(text)[0]
        left = text.rsplit("turn: has", 1)[-1]
        if not left.startswith(" action") and "more attack" not in left:
            text = await player.play("fight_action", action="end_turn")
        elif away > 5 and " ft of movement" in text:
            text = await player.play("fight_action", action="move", targets=[foe])
            if foes(text)[0][0] > 5:
                text = await player.play("fight_action", action="end_turn")
        elif away > 5:
            text = await player.play("fight_action", action="end_turn")
        else:
            weapon = "longsword" if "Brom" in (turn(text) or "") else "quarterstaff"
            text = await player.play("fight_action", action="attack", targets=[foe], weapon=weapon)
    raise AssertionError(f"no end after {calls} calls:\n{text}")


async def test_a_fight_is_won_and_the_wounds_stay(player: Player, dice: Dice) -> None:
    dice(5)
    await player.begin(BROM)
    text = await player.play("start_fight", monsters=["goblin warrior", "goblin warrior"])
    assert "Goblin Warrior 1" in text
    text = await fight_on(player, text)
    assert "every foe is down" in text
    assert "Dice seed 5." in text
    assert hp_in(text, "Brom") == await player.hp("Brom")
    assert "No fight is running" in await player.denied("fight_action", action="end_turn")


@pytest.mark.parametrize(
    ("carried", "used"),
    [
        # Dexterity 14 with the dagger, Strength 8 with the staff.
        (["quarterstaff", "dagger"], "dagger"),
        (["robe"], "unarmed strike"),
    ],
)
async def test_an_opportunity_attack_is_made_with_the_best_weapon_carried(
    player: Player, dice: Dice, carried: list[str], used: str
) -> None:
    dice(9)
    await player.begin({**MIRA, "equipment": carried})
    await player.play("start_fight", monsters=["wolf"], distance_ft=5)
    rock = {"reason": "A rock falls on it", "dice": "1d4+6", "damage_type": "bludgeoning"}
    await player.play("make_ruling", target="wolf", kind="damage", **rock)
    text = await player.play("fight_action", action="end_turn")  # and the wolf runs
    assert f"Mira's Opportunity Attack on Wolf 1 ({used}): rolls" in text


async def test_a_lost_fight_leaves_the_party_down(player: Player, dice: Dice) -> None:
    dice(1)
    weak = MIRA | {"class_levels": {"wizard": 1}, "subclass": None, "spells": ["fire bolt"]}
    await player.begin(weak)
    text = await player.play("start_fight", monsters=["ogre"] * 4, distance_ft=5)
    for _ in range(30):
        if turn(text) is None:
            break
        text = await player.play("fight_action", action="end_turn")
    assert "the whole party is down" in text
    assert "Mira: Elf, High, Wizard 1. Dead." in await player.play("get_campaign")
    assert "no living character" in await player.denied("start_fight", monsters=["rat"])


async def test_a_fight_goes_on_after_the_server_restarts(
    player: Player, database: Path, dice: Dice
) -> None:
    dice(5)
    await player.begin(BROM)
    text = await player.play("start_fight", monsters=["ogre"])
    text = await player.play("fight_action", action="move", targets=["Ogre 1"])
    standing = text[text.index("Round ") :]

    SHELF.clear()
    async with Client(create_server(Store(database))) as client:
        later = Player(client)
        later.code = player.code
        shown = await later.play("get_campaign")
        assert "A fight is running" in shown
        assert standing in shown
        assert "every foe is down" in await fight_on(later, standing)


async def test_a_refused_action_costs_nothing(player: Player, dice: Dice) -> None:
    dice(5)
    await player.begin(BROM)
    text = await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    assert foes(text) == [(60, "Ogre 1")], text
    before = await player.play("get_campaign")
    far = await player.denied(
        "fight_action", action="attack", weapon="longsword", targets=["Ogre 1"]
    )
    assert "nothing was spent" in far
    assert "It is Brom's turn" in await player.denied(
        "fight_action", action="end_turn", character="Mira"
    )
    for wrong in (
        {"action": "attack", "weapon": "greataxe", "targets": ["Ogre 1"]},
        {"action": "attack", "weapon": "longsword", "targets": ["Dragon"]},
        {"action": "attack", "weapon": "longsword"},
        {"action": "cast_spell", "spell": "fireball", "targets": ["Ogre 1"]},
        {"action": "use_item", "item": "wand of fireballs"},
        {"action": "use_feature", "feature": "rage"},
        {"action": "move", "cell": "99,99"},
        {"action": "move"},
    ):
        await player.denied("fight_action", **wrong)
    assert await player.play("get_campaign") == before


async def test_each_potion_is_drunk_once(player: Player, dice: Dice) -> None:
    dice(5)
    await player.begin(BROM)
    await player.play("change_hp", character="Brom", kind="damage", amount="40")
    await player.play("start_fight", monsters=["commoner"], distance_ft=60)
    drink = {"action": "use_item", "item": "potion of healing", "bonus_action": True}
    assert "Brom heals" in await player.play("fight_action", **drink)
    await player.play("fight_action", action="end_turn")
    assert "Brom heals" in await player.play("fight_action", **drink)
    await player.play("fight_action", action="end_turn")
    await player.denied("fight_action", **drink)
    text = await player.play("end_fight")
    assert "Used up: potion-of-healing, potion-of-healing" in text
    assert "potion" not in await player.play("get_campaign")
    # A new one works: the empty bottles don't count against it.
    refilled = BROM | {"replaces": "Brom", "equipment": ["potion of healing"]}
    await player.play("add_character", **refilled)
    # A correction heals nobody, so the wounds of the fight are healed by hand.
    await player.play("change_hp", character="Brom", kind="healing", amount="100")
    await player.play("change_hp", character="Brom", kind="damage", amount="40")
    await player.play("start_fight", monsters=["commoner"], distance_ft=60)
    assert "Brom heals" in await player.play("fight_action", **drink)


async def test_a_spell_is_cast_and_its_slot_stays_spent(player: Player, dice: Dice) -> None:
    dice(5)
    await player.begin(MIRA)
    text = await player.play("start_fight", monsters=["goblin warrior"] * 3, distance_ft=60)
    assert turn(text) == "Mira"
    text = await player.play(
        "fight_action", action="cast_spell", spell="fireball", targets=["Goblin Warrior 2"]
    )
    assert "Mira casts Fireball with a level 3 slot." in text
    assert text.count("dex save") == 3
    if "over" not in text:
        await player.play("end_fight")
    assert "level 3: 1/2" in await player.play("get_campaign")


async def test_a_long_casting_is_refused_and_a_silent_spell_gives_its_text(
    player: Player, dice: Dice
) -> None:
    dice(5)
    await player.begin(MIRA)
    await player.play("start_fight", monsters=["commoner"], distance_ft=60)
    assert "too long for a fight" in await player.denied(
        "fight_action", action="cast_spell", spell="alarm"
    )
    text = await player.play("fight_action", action="cast_spell", spell="minor illusion")
    assert "You create a sound or an image" in text


async def test_an_effect_the_engine_only_names_comes_with_its_text(
    player: Player, dice: Dice
) -> None:
    bard = MIRA | {
        "class_levels": {"bard": 5},
        "subclass": "lore",
        "spells": ["vicious mockery", "sleep"],
    }
    await player.begin(bard)
    for seed in range(5, 30):
        dice(seed)
        await player.play("start_fight", monsters=["zombie"], distance_ft=30)
        text = await player.play(
            "fight_action", action="cast_spell", spell="vicious mockery", targets=["zombie"]
        )
        await player.play("end_fight")
        assert ("Mocked takes effect" in text) == ("doesn't work out what Mocked does" in text)
        if "Mocked" in text:
            assert "Disadvantage on the next attack roll" in text
            return
    raise AssertionError("the zombie never failed its save")


async def test_what_must_be_aimed_is_not_spent_on_nobody(player: Player, dice: Dice) -> None:
    dice(5)
    await player.begin(MIRA)
    await player.play("start_fight", monsters=["commoner"], distance_ft=60)
    before = await player.play("get_campaign")
    for spell in ("fireball", "magic missile", "fire bolt"):
        assert "in `targets`" in await player.denied(
            "fight_action", action="cast_spell", spell=spell
        )
    assert await player.play("get_campaign") == before


async def test_nobody_rests_or_joins_during_a_fight(player: Player) -> None:
    await player.begin(BROM)
    await player.play("start_fight", monsters=["commoner"], distance_ft=60)
    for tool, arguments in (
        ("take_rest", {"kind": "long"}),
        ("change_hp", {"character": "Brom", "kind": "healing", "amount": "5"}),
        ("add_character", MIRA),
        ("start_fight", {"monsters": ["ogre"]}),
    ):
        assert "fight" in (await player.denied(tool, **arguments)).lower()
    assert "The fight is closed." in await player.play("end_fight")
    assert "No fight is running" in await player.denied("end_fight")


async def test_a_rules_update_closes_the_fight_and_keeps_the_characters(
    player: Player, dice: Dice, monkeypatch: pytest.MonkeyPatch
) -> None:
    dice(5)
    await player.begin(BROM)
    await player.play("change_hp", character="Brom", kind="damage", amount="11")
    hurt = await player.hp("Brom")
    foes = ["commoner", "ogre"]
    await player.play("start_fight", monsters=foes, distance_ft=60)
    for module in (battle, fights):
        monkeypatch.setattr(module, "rules_version", lambda: "99.0")
    # Whoever starts it again needs to know against whom.
    foes_named = "It began against Commoner 1, Ogre 2. Which of them have fallen can't be told"
    shown = await player.play("get_campaign")
    assert "Close it with end_fight" in shown and foes_named in shown
    text = await player.play("fight_action", action="end_turn")
    assert "the rules were updated since it began" in text and foes_named in text
    assert await player.hp("Brom") == hurt
    assert "A fight is" not in await player.play("get_campaign")


async def test_a_record_that_no_longer_plays_back_closes_the_fight(
    database: Path, dice: Dice
) -> None:
    dice(5)
    store = Store(database)
    async with Client(create_server(store)) as client:
        player = Player(client)
        await player.begin(BROM)
        await player.play("start_fight", monsters=["commoner"], distance_ft=60)
        await player.play("fight_action", action="end_turn")
        row = store.load(player.code)
        assert row.campaign.fight is not None
        row.campaign.fight.commands[0].intent.intent_type = "cast_spell"
        row.campaign.fight.commands[0].intent.spell_id = "wish"
        store.save(row)
        assert "had to be closed" in await player.play("fight_action", action="end_turn")
        await player.play("start_fight", monsters=["commoner"])


async def test_the_surprised_side_and_the_distance_are_set(player: Player, dice: Dice) -> None:
    dice(5)
    await player.begin(BROM)
    text = await player.play("start_fight", monsters=["zombie"], distance_ft=45, surprised="foes")
    assert "45 ft away" in text or "Zombie 1 moves" in text


async def test_more_than_a_dozen_monsters_are_refused(player: Player) -> None:
    await player.begin(BROM)
    await player.denied("start_fight", monsters=["rat"] * 13)
    assert "goblin-warrior" in await player.denied("start_fight", monsters=["goblin"])


async def test_no_fight_stays_in_the_engine_after_a_call(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    await player.play("fight_action", action="dodge")
    await player.denied("fight_action", action="attack", targets=["Nobody"])
    await player.play("get_campaign")
    assert not registry


async def test_an_opening_is_told_once(player: Player, dice: Dice) -> None:
    dice(5)
    await player.begin(BROM)
    text = await player.play("start_fight", monsters=["commoner"], distance_ft=60)
    assert "-- Round 1 --" in text
    text = await player.play("fight_action", action="dodge")
    assert "-- Round 1 --" not in text
    assert "attempts pass" not in text


async def test_class_features_work_in_a_fight(player: Player, dice: Dice) -> None:
    dice(5)
    twin = BROM | {"equipment": ["shortsword", "dagger"]}
    await player.begin(twin)
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    text = await player.play("fight_action", action="use_feature", feature="action surge")
    assert "action, additional action" in text
    assert "Apply its text" not in text
    text = await player.play("fight_action", action="attack", weapon="shortsword", targets=["ogre"])
    assert "A bonus attack is open with dagger:" in text


async def test_a_druid_fights_in_beast_form(player: Player, dice: Dice) -> None:
    dice(5)
    druid = MIRA | {
        "class_levels": {"druid": 5},
        "subclass": "land",
        "spells": ["entangle"],
    }
    await player.begin(druid)
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    text = await player.play(
        "fight_action", action="use_feature", feature="wild shape", form="wolf", bonus_action=True
    )
    assert "Attacks in this form: Bite." in text
    assert "doesn't work out" not in text
    assert "Mira attacks Ogre 1" in await player.play(
        "fight_action", action="attack", targets=["ogre"]
    )


async def test_wild_shape_takes_only_the_forms_picked(player: Player, dice: Dice) -> None:
    dice(5)
    picked = ["background:wisdom+2,constitution+1", "form:wolf", "form:rat"]
    druid = MIRA | {"class_levels": {"druid": 5}, "subclass": "land", "spells": []}
    await player.begin(druid | {"choices": picked})
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    shift = {"action": "use_feature", "feature": "wild shape", "bonus_action": True}
    refused = await player.denied("fight_action", **shift, form="mastiff")
    assert "Mira doesn't know the form Mastiff. Known: wolf, rat." in refused
    assert "Attacks in this form: Bite." in await player.play("fight_action", **shift, form="wolf")


async def test_a_harmful_aura_does_not_fall_on_its_caster(player: Player, dice: Dice) -> None:
    dice(5)
    cleric = MIRA | {
        "class_levels": {"cleric": 5},
        "subclass": "life",
        "spells": ["spirit guardians"],
    }
    await player.begin(cleric)
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    cast = {"action": "cast_spell", "spell": "spirit guardians"}
    assert "in `targets`" in await player.denied("fight_action", **cast)
    text = await player.play("fight_action", **cast, targets=["ogre"])
    assert "Ogre 1 rolls a wis save" in text
    assert "Mira rolls a wis save" not in text


async def test_two_shortswords_strike_twice(player: Player, dice: Dice) -> None:
    dice(5)
    await player.begin(BROM | {"equipment": ["shortsword", "shortsword", "chain mail"]})
    text = await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    assert turn(text) == "Brom"
    for _ in range(2):  # Extra Attack
        text = await player.play(
            "fight_action", action="attack", weapon="shortsword", targets=["ogre"]
        )
    assert "shortsword" in text.split("bonus attack")[1]
    text = await player.play(
        "fight_action", action="attack", weapon="shortsword", targets=["ogre"], bonus_action=True
    )
    assert "Brom attacks Ogre" in text


# ── the ground ───────────────────────────────────────────────────────────────


async def test_every_square_the_movement_pays_for_can_be_walked_to(
    database: Path, dice: Dice
) -> None:
    dice(5)  # Brom goes first, so the fight has no turn that the changes below would undo.
    store = Store(database)
    async with Client(create_server(store)) as client:
        player = Player(client)
        await player.begin(BROM)
        await player.play("start_fight", monsters=["commoner"], map="forest-road")
        row = store.load(player.code)
        fight = row.campaign.fight
        assert fight is not None
        # Among the trees and the brush, not on the road.
        fight.party[0].zone_id, fight.party[0].initiative = "2,2", 20
        fight.foes[0].zone_id, fight.foes[0].initiative = "19,11", 1
        reach = GridTopology(fight.scene).reachable_cells("2,2", 30)
        assert len(reach) > 40
        for cell, (price, _before) in reach.items():
            if cell == "2,2":
                continue
            now = store.load(player.code)
            now.campaign.fight = fight
            store.save(now)
            text = await player.play("fight_action", action="move", cell=cell)
            assert f"at {cell}" in text
            left = f", {30 - price} ft of movement" if price < 30 else ""
            assert f"has action, bonus action{left}, reaction left" in text, cell


async def test_next_to_a_foe_but_behind_a_thin_wall_is_not_next_to_it(
    database: Path, dice: Dice
) -> None:
    dice(5)  # Brom goes first, so the fight has no turn that the changes below would undo.
    store = Store(database)
    async with Client(create_server(store)) as client:
        player = Player(client)
        await player.begin(BROM)
        await player.play("start_fight", monsters=["commoner"])
        row = store.load(player.code)
        fight = row.campaign.fight
        assert fight is not None
        # The wall runs between Brom and the foe, and ends where their squares do. So the
        # square below Brom touches the foe's, but the end of the wall is between them.
        wall = WallSegment(x1=3, y1=0, x2=3, y2=3)
        fight.scene = GridScene(width=8, height=8, wall_segments=[wall])
        fight.party[0].zone_id, fight.party[0].initiative = "2,2", 20
        fight.foes[0].zone_id, fight.foes[0].initiative = "3,2", 1
        store.save(row)

        strike = {"action": "attack", "weapon": "longsword", "targets": ["Commoner 1"]}
        assert "Behind a wall from here: Commoner 1" in await player.denied(
            "fight_action", **strike
        )
        await player.play("fight_action", action="move", targets=["Commoner 1"])
        refused = await player.denied("fight_action", action="move", targets=["Commoner 1"])
        assert "already next to" in refused
        assert "Brom attacks Commoner 1" in await player.play("fight_action", **strike)


@pytest.mark.parametrize(
    ("battlefield", "start", "foe", "left"),
    [("forest-road", "2,9", "0,10", 25), ("cave", "1,3", "2,10", 0)],
)
async def test_a_foe_diagonally_past_a_rock_can_be_walked_up_to_and_struck(
    database: Path, dice: Dice, battlefield: str, start: str, foe: str, left: int
) -> None:
    dice(5)  # Brom goes first, so the fight has no turn that the changes below would undo.
    store = Store(database)
    async with Client(create_server(store)) as client:
        player = Player(client)
        await player.begin(BROM)
        await player.play("start_fight", monsters=["commoner"], map=battlefield)
        row = store.load(player.code)
        fight = row.campaign.fight
        assert fight is not None
        # The one square in reach to strike from is 1,9. Rock and rough ground lie between it
        # and the foe, so walking on from there to the foe would cost more than 10 ft.
        fight.party[0].zone_id, fight.party[0].initiative = start, 20
        fight.foes[0].zone_id, fight.foes[0].initiative = foe, 1
        store.save(row)
        text = await player.play("fight_action", action="move", targets=["Commoner 1"])
        assert "at 1,9" in text
        assert ("ft of movement" in text) == (left > 0)
        assert not left or f"{left} ft of movement" in text
        strike = {"action": "attack", "weapon": "longsword", "targets": ["Commoner 1"]}
        assert "Brom attacks Commoner 1" in await player.play("fight_action", **strike)


async def test_the_walk_up_to_a_foe_leads_over_one_who_sleeps_in_the_way(
    database: Path, dice: Dice
) -> None:
    dice(5)  # Brom goes first, so the fight has no turn that the changes below would undo.
    store = Store(database)
    async with Client(create_server(store)) as client:
        player = Player(client)
        await player.begin(BROM)
        await player.play("start_fight", monsters=["commoner", "commoner"])
        row = store.load(player.code)
        fight = row.campaign.fight
        assert fight is not None
        fight.scene = GridScene(width=8, height=1)
        fight.party[0].zone_id, fight.party[0].initiative = "0,0", 20
        for foe, cell in zip(fight.foes, ("1,0", "4,0"), strict=True):
            foe.zone_id, foe.initiative = cell, 1
        store.save(row)

        walk = {"action": "move", "targets": ["Commoner 2"]}
        assert "No way leads to Commoner 2" in await player.denied("fight_action", **walk)
        await player.play(
            "make_ruling",
            kind="condition",
            target="Commoner 1",
            condition="unconscious",
            reason="A dart from the dark.",
        )
        text = await player.play("fight_action", **walk)
        assert "at 3,0" in text
        assert "10 ft of movement" in text  # 30 ft less 10 over the sleeper, 5 and 5


async def test_the_list_says_who_stands_on_the_rough_ground_a_letter_hides(
    database: Path, dice: Dice
) -> None:
    dice(5)  # Brom goes first, so the fight has no turn that the changes below would undo.
    store = Store(database)
    async with Client(create_server(store)) as client:
        player = Player(client)
        await player.begin(BROM)
        await player.play("start_fight", monsters=["commoner"], map="river-crossing")
        row = store.load(player.code)
        fight = row.campaign.fight
        assert fight is not None
        fight.party[0].zone_id, fight.party[0].initiative = "8,0", 20
        store.save(row)
        [wading] = re.findall(r"- Brom \(A\): .*", await player.play("get_campaign"))
        assert wading.endswith("at 8,0, on rough ground")
        text = await player.play("fight_action", action="move", cell="7,0")
        [ashore] = re.findall(r"- Brom \(A\): .*", text)
        assert ashore.endswith("at 7,0")
        assert "- Commoner 1 (a): unhurt" in text
        assert "rough ground" not in text.rsplit("- Commoner 1", 1)[-1]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("start_fight", {"monsters": ["commoner"]}),
        ("fight_action", {"action": "dodge"}),
        ("get_campaign", {}),
        ("make_check", {"character": "Brom", "kind": "skill", "name": "athletics", "dc": 10}),
        (
            "make_ruling",
            {
                "target": "Brom",
                "kind": "healing",
                "dice": "1d4",
                "reason": "Warm rain falls on him.",
            },
        ),
        ("end_fight", {}),
    ],
)
async def test_a_long_fight_holds_up_nobody_elses_dice(
    player: Player, monkeypatch: pytest.MonkeyPatch, tool: str, arguments: dict[str, Any]
) -> None:
    """A fight is played again from its start for each action, which can take a second."""
    await player.begin(BROM)
    if tool != "start_fight":
        await player.play("start_fight", monsters=["commoner"], distance_ft=60)
    playing, others_answered = threading.Event(), threading.Event()
    in_time: list[bool] = []
    version = battle.rules_version()

    def slowly() -> str:
        if not in_time:
            playing.set()
            in_time.append(others_answered.wait(timeout=5))
        return version

    monkeypatch.setattr(fights, "rules_version", slowly)
    fighting = asyncio.create_task(player.play(tool, **arguments))
    assert await asyncio.to_thread(playing.wait, 20)
    assert "1d20" in await player.call("roll_dice", dice="1d20")
    others_answered.set()
    await fighting
    assert in_time == [True]


async def test_actions_of_one_fight_sent_together_follow_each_other(player: Player) -> None:
    await player.begin(BROM)
    await player.play("start_fight", monsters=["commoner"], distance_ft=60)
    ruling = {"target": "Brom", "kind": "damage", "dice": "1d4", "damage_type": "cold"}
    await asyncio.gather(
        *(
            player.play("make_ruling", **ruling, reason=f"Hail falls, for the {n}. time.")
            for n in range(4)
        )
    )
    text = await player.play("end_fight")
    assert all(f"Hail falls, for the {n}. time." in text for n in range(4))


async def test_a_fight_and_another_tool_sent_together_both_work(player: Player) -> None:
    """The campaign is saved by whoever is done first, and the other call is made anew. Its
    loss would go unseen: the assistant sent both."""
    await player.begin(BROM)
    await player.play("start_fight", monsters=["commoner"], distance_ft=60)
    for n in range(6):
        await asyncio.gather(
            player.play(
                "make_ruling",
                target="Commoner 1",
                kind="healing",
                dice="1d4",
                reason=f"Warm rain, for the {n}. time.",
            ),
            player.play("save_npc", name=f"Tomas {n}", stat_block="guard"),
            player.play("save_npc", name=f"Edda {n}", stat_block="commoner"),
        )
        shown = await player.play("get_campaign")
        assert all(name in shown for name in (f"Tomas {n}", f"Edda {n}", f"rain, for the {n}."))
        await player.play("end_fight")
        await player.play("start_fight", monsters=["commoner"], distance_ft=60)


async def test_nobody_fills_the_queue_of_all_fights(
    player: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    await player.begin(BROM)
    await player.play("start_fight", monsters=["commoner"], distance_ft=60)
    go_on, version = threading.Event(), battle.rules_version()
    monkeypatch.setattr(fights, "rules_version", lambda: go_on.wait(20) and version)
    first = [asyncio.create_task(player.play("get_campaign")) for _ in range(5)]
    await asyncio.sleep(0.5)
    text = await player.denied("fight_action", action="dodge")
    assert "5 calls about a fight are still under way here, so this one did nothing" in text
    go_on.set()
    await asyncio.gather(*first)
    await player.play("fight_action", action="end_turn")
