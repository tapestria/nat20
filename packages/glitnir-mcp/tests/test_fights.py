"""Fights through the tools: played, refused, resumed and closed."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest
from mcp import Client

from glitnir_mcp import battle, fights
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
            weapon = "longsword" if turn(text) == "Brom" else "quarterstaff"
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
        "spells": ["vicious mockery", "blur"],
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
    await player.play("start_fight", monsters=["commoner"], distance_ft=60)
    for module in (battle, fights):
        monkeypatch.setattr(module, "rules_version", lambda: "99.0")
    assert "Close it with end_fight" in await player.play("get_campaign")
    text = await player.play("fight_action", action="end_turn")
    assert "the rules were updated since it began" in text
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
    assert "Mira doesn't know the form mastiff. Known: wolf, rat." in refused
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
