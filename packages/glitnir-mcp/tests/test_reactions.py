"""Shield and Counterspell in a fight: the fight stops and asks the player."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from glitnir_mcp import fights
from glitnir_mcp.kept import SHELF
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store
from tests.climbs import CLIMBS
from tests.conftest import BROM, MIRA, Player, code_in

Dice = Callable[[int], None]
WARDED = MIRA | {"spells": ["fire bolt", "shield", "counterspell", "fireball"]}
ASKED = "can cast Shield as a Reaction"


async def ask(player: Player, dice: Dice, *party: dict[str, Any], foe: str = "wolf") -> str:
    """A fight up to its first question, passing every turn before it."""
    for seed in range(1, 30):
        dice(seed)
        await player.begin(*(party or (WARDED,)))
        text = await player.play("start_fight", monsters=[foe], distance_ft=5)
        for _ in range(4):
            if "Reaction (" in text or "turn: has" not in text:
                break
            text = await player.play("fight_action", action="end_turn")
        if "Reaction (" in text:
            return text
        await player.play("end_fight")
    raise AssertionError("nobody was ever asked")


async def test_a_hit_that_shield_would_turn_asks_first(player: Player, dice: Dice) -> None:
    text = await ask(player, dice)
    found = re.search(r"Wolf 1's attack roll of (\d+) hits Mira's AC (\d+)", text)
    assert found, text
    total, ac = map(int, found.groups())
    assert ac <= total < ac + 5
    assert ASKED in text
    assert "a level 1 slot, 4 left" in text
    assert "react" in text
    assert "no_reaction" in text
    assert "turn: has" not in text  # it is nobody's turn to act
    assert await player.hp("Mira") == 32


async def test_yes_casts_it_and_the_fight_goes_on(player: Player, dice: Dice) -> None:
    await ask(player, dice)
    text = await player.play("fight_action", action="react")
    assert "Mira casts Shield" in text
    assert re.search(r"Wolf 1 attacks Mira: rolls \d+, misses", text), text
    assert text.count("Wolf 1's turn begins") == 0  # told with the question
    assert "Mira's turn: has" in text
    assert await player.hp("Mira") == 32
    assert "level 1: 3" in await player.play("get_campaign")


async def test_no_takes_the_hit_and_keeps_the_slot(player: Player, dice: Dice) -> None:
    await ask(player, dice)
    text = await player.play("fight_action", action="no_reaction", character="Mira")
    assert re.search(r"Wolf 1 attacks Mira: rolls \d+, hits", text), text
    assert "Mira is now prone" in text
    assert await player.hp("Mira") < 32
    assert "level 1: 4" in await player.play("get_campaign")


async def test_nothing_else_happens_while_the_question_is_open(player: Player, dice: Dice) -> None:
    await ask(player, dice)
    for refused in (
        await player.denied("fight_action", action="attack", targets=["Wolf 1"]),
        await player.denied(
            "make_ruling",
            target="Wolf 1",
            kind="damage",
            dice="1d6",
            damage_type="fire",
            reason="A lamp falls on it.",
        ),
    ):
        assert ASKED in refused
        assert "fight_action" in refused
    assert ASKED in await player.play("get_campaign")
    assert "Mira's to answer" in await player.denied(
        "fight_action", action="react", character="Wolf 1"
    )
    assert "Mira casts Shield" in await player.play("fight_action", action="react")


async def test_without_a_question_there_is_no_reaction_to_take(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["wolf"], distance_ft=60)
    for answer in ("react", "no_reaction"):
        assert "No Reaction is being asked about" in await player.denied(
            "fight_action", action=answer
        )


async def test_a_question_waits_through_a_restart(
    player: Player, database: Path, dice: Dice
) -> None:
    await ask(player, dice)
    SHELF.clear()
    async with Client(create_server(Store(database))) as client:
        later = Player(client)
        later.code = player.code
        assert ASKED in await later.play("get_campaign")
        assert "misses" in await later.play("fight_action", action="react")
        text = await later.play("fight_action", action="end_turn")
        assert "Round" in text or ASKED in text


async def test_a_fight_can_be_closed_with_a_question_open(player: Player, dice: Dice) -> None:
    await ask(player, dice)
    assert "The fight is closed." in await player.play("end_fight")


async def test_a_wizard_who_goes_last_is_asked_as_the_fight_opens(
    player: Player, dice: Dice
) -> None:
    for seed in range(1, 60):
        dice(seed)
        player.code = code_in(await player.call("start_campaign", name="Ambush"))
        await player.play("add_character", **WARDED)
        text = await player.play("start_fight", monsters=["wolf"] * 3, distance_ft=5)
        if ASKED in text:
            break
    assert ASKED in text
    text = await player.play("fight_action", action="react")
    assert "Mira casts Shield" in text


async def test_counterspell_is_asked_as_a_monster_casts(player: Player, dice: Dice) -> None:
    text = await ask(player, dice, foe="mage")
    assert "can cast Counterspell as a Reaction (a level 3 slot, 2 left)" in text
    assert re.search(r"Mage 1 is casting [A-Z]", text), text
    text = await player.play("fight_action", action="react")
    assert "Mira casts Counterspell" in text
    assert "Mage 1 rolls a con save" in text


async def test_only_a_prepared_shield_is_offered(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(MIRA)
    text = await player.play("start_fight", monsters=["wolf"], distance_ft=5)
    for _ in range(12):
        assert "as a Reaction" not in text
        if "turn: has" not in text:
            break
        text = await player.play("fight_action", action="end_turn")


async def test_shield_on_ones_own_turn_is_refused_with_the_way_to_use_it(
    player: Player, dice: Dice
) -> None:
    dice(1)
    await player.begin(WARDED)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    text = await player.denied("fight_action", action="cast_spell", spell="shield")
    assert "the fight stops and asks" in text


async def test_a_pact_slot_pays_too(player: Player, dice: Dice) -> None:
    warlock = {
        **CLIMBS["warlock"][0],
        "class_levels": {"warlock": 5},
        "spells": ["eldritch blast", "counterspell"],
    }
    text = await ask(player, dice, warlock, foe="mage")
    assert "can cast Counterspell as a Reaction (a level 3 slot, 2 left)" in text


async def test_a_shield_without_a_slot_is_told_as_one(player: Player, dice: Dice) -> None:
    initiate = ["magic-initiate", "magic-initiate:wizard:int:fire-bolt,light:shield"]
    brom = BROM | {"choices": [*BROM["choices"], *initiate]}
    text = await ask(player, dice, brom)
    assert "can cast Shield as a Reaction (without a slot)" in text
    text = await player.play("fight_action", action="react")
    assert "Brom casts Shield" in text
    assert "with a level 1 slot" not in text
    assert "Shield was cast without a slot, once until a Long Rest." in text


async def test_the_last_question_can_still_be_answered(
    player: Player, dice: Dice, monkeypatch: pytest.MonkeyPatch
) -> None:
    await ask(player, dice)
    monkeypatch.setattr(fights, "MAX_COMMANDS", 0)
    assert "Mira casts Shield" in await player.play("fight_action", action="react")
    assert "Close it with end_fight" in await player.denied("fight_action", action="end_turn")


async def test_a_charm_without_components_asks_nobody(player: Player, dice: Dice) -> None:
    """SRD 5.2 Vampire, Charm: "requiring no spell components"; Counterspell
    answers a spell cast "with Verbal, Somatic, or Material components"."""
    for seed in range(1, 12):
        dice(seed)
        await player.begin(WARDED | {"class_levels": {"wizard": 9}})
        text = await player.play("start_fight", monsters=["vampire"], distance_ft=5)
        for _ in range(3):
            assert "can cast Counterspell" not in text
            if "turn: has" not in text:
                break
            text = await player.play("fight_action", action="end_turn")
