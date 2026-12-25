"""Where two parts of the server meet: characters made by questions, corrected or put in another's
place, NPCs, drawn maps, and how fights are played and told."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from dnd5e_engine import GridScene
from mcp import Client

from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store
from tests.conftest import BROM, MIRA, Player
from tests.map_service import CODE, MapService
from tests.test_accounts import Glitnir
from tests.test_guided_creation import ready, row
from tests.test_map_server import beside, maps, server, service, the_key  # noqa: F401
from tests.test_maps import cell_of
from tests.test_told_in_a_fight import cast, turn_of

Dice = Callable[[int], None]


def _without(character: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: value for key, value in character.items() if key not in keys}


# ── heroes corrected or replaced, on a drawn map ─────────────────────────────


async def test_whoever_took_a_heros_place_holds_the_door_of_a_drawn_map(
    server: Glitnir,  # noqa: F811
    maps: MapService,  # noqa: F811
) -> None:
    # The two rooms meet between 5,4 and 6,4 alone.
    maps.file["fight_map"]["starts"] = {"party": [[5, 4], [4, 4]], "foes": [[8, 4]]}
    with beside(server, maps):
        async with server.player("user_door") as player:
            await player.begin(BROM, MIRA)
            await player.play("change_hp", character="Mira", kind="damage", amount="5")
            hurt = await player.hp("Mira")
            await player.play("add_character", replaces="Mira", equipment=["dagger"])
            await player.play("add_character", **BROM | {"name": "Cy"}, replaces="Brom")
            text = await player.play("start_fight", monsters=["brown bear"], map=CODE)
            # Cy has the first place, which was Brom's, and the wound outlived the correction.
            assert (cell_of(text, "Cy"), cell_of(text, "Mira")) == ((5, 4), (4, 4))
            assert re.search(rf"- Mira \(\w\): {hurt}/", text), text
            assert "Brom" not in text
            # Mira is weaker, and out of the bear's reach. It fights the one in the door.
            for _ in range(3):
                if "Brown Bear 1 attacks" in text:
                    break
                text = await player.play("fight_action", action="end_turn")
            assert "Brown Bear 1 attacks Cy" in text
            assert "attacks Mira" not in text
            assert cell_of(text, "Brown Bear 1") == (6, 4)


# ── an NPC who joins, and then fights ────────────────────────────────────────


async def test_an_npc_who_joined_by_questions_fights_as_a_hero(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM)
    await player.play("save_npc", name="Vero Stone", stat_block="guard")
    await player.play("change_inventory", character="Vero", gain={"spear": 1})
    await player.play("change_hp", character="Vero", kind="damage", amount="3")
    asked = await player.play("add_character", replaces="Vero Stone", class_levels={"fighter": 5})
    assert "chooses the background" in asked and "`replaces`: 'Vero Stone'" in asked
    await player.play("start_fight", monsters=["ogre"], allies=["Vero"], distance_ft=60)
    await player.play("end_fight")  # Nothing is saved by a question: he still was an NPC.

    answers = _without(BROM, "name", "equipment")
    joined = await player.play("add_character", replaces="Vero Stone", **answers)
    assert joined.startswith("Vero Stone joins the party and is no longer an NPC.")
    assert "Vero Stone keeps their wounds: 3 Hit Points lost." in joined
    left = await player.hp("Vero Stone")

    refused = await player.denied("start_fight", monsters=["ogre"], allies=["Vero"])
    assert "Vero Stone is one of the players' characters" in refused
    # A foe that hurts nobody, so that the wounds are those of before.
    text = await player.play(
        "start_fight", monsters=["shrieker fungus"], characters=["Vero"], distance_ft=5
    )
    assert re.search(rf"- Vero Stone.*: {left}/\d+ HP", text), text
    assert "ally" not in text and "played by the server" not in text
    await turn_of(player, "Vero Stone")
    text = await player.play(
        "fight_action", action="attack", character="Vero", weapon="spear", targets=["fungus"]
    )
    assert "Vero Stone attacks Shrieker Fungus 1" in text


# ── names in `replaces` ──────────────────────────────────────────────────────


async def test_a_first_name_in_replaces_that_fits_two_changes_nobody(player: Player) -> None:
    await player.begin(BROM | {"name": "Brenna Ironvow"})
    await player.play("save_npc", name="Brenna Vale", stat_block="guard")
    before = await player.play("get_campaign")
    for change in ({"gold": 3}, {"new_name": "Bryn"}, {"drop": ["defense"]}, MIRA):
        reason = await player.denied("add_character", **change, replaces="Brenna")
        assert "More than one creature is called 'Brenna': Brenna Ironvow, Brenna Vale" in reason
    assert await player.play("get_campaign") == before
    # The whole name means one of them, and so does a part that fits one alone.
    await player.play("add_character", replaces="Ironvow", gold=3)
    assert row(await player.play("get_campaign"), "Money") == "3 GP"


@pytest.mark.parametrize("name", ["Brenna", "Brenna O\u2019Dell", "brenna o'dell"])
async def test_a_part_or_another_spelling_of_the_name_is_no_other_person(
    player: Player, name: str
) -> None:
    await player.begin(BROM | {"name": "Brenna O'Dell"}, MIRA)
    before = await player.play("get_campaign")
    reply = await player.play("add_character", replaces="Brenna", name=name, gold=7)
    assert "takes the place of" not in reply and "Nothing is saved" not in reply
    after = await player.play("get_campaign")
    assert row(after, "Choices") == row(before, "Choices") != ""
    assert row(after, "Money") == "7 GP"
    assert after.casefold().replace("\u2019", "'").count("brenna o'dell: ") == 1


# ── a guided caster in a fight that tells its reasons ────────────────────────


async def test_a_caster_made_by_suggestions_is_told_what_helps_a_spell(
    player: Player, dice: Dice
) -> None:
    dice(3)
    await player.begin(BROM)
    made = _without(MIRA, "equipment", "spells", "choices", "subclass")
    reply = await player.play(
        "add_character", **made, choices=["background:intelligence+2,constitution+1"]
    )
    assert "Saved, and can play now." in reply
    for _ in range(3):
        if (rest := ready(reply)) is None:
            break
        reply = await player.play("add_character", **rest)
    sheet = (await player.play("get_campaign")).partition("Mira: ")[2]
    assert "ray-of-frost" in row(sheet, "Spells")

    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    await turn_of(player, "Brom")
    await player.play("fight_action", action="help", targets=["ogre"])
    await turn_of(player, "Mira")
    text = await cast(player, "ray of frost", "ogre")
    # The Ogre stands beside Mira too, which is bad for a ranged attack.
    both = r"\(Advantage and Disadvantage cancel out: ranged attack next to an enemy, Help\)\."
    assert re.search(rf"Mira attacks Ogre 1: rolls \d+, \w+ {both}", text), text
    # "until the start of your next turn": the slower Speed holds through the Ogre's turn.
    ends = "Reduced Movement on Ogre 1 ends"
    for _ in range(3):
        if ends in text:
            break
        text += await player.play("fight_action", action="end_turn")
    order = ["Reduced Movement takes effect on Ogre 1", "Ogre 1's turn begins", ends]
    assert sorted(order, key=text.index) == order
    assert text[: text.index(ends)].rstrip().endswith("Mira's turn begins.")


# ── an ally who spares the heroes ────────────────────────────────────────────


@pytest.mark.parametrize("among_them", [True, False])
async def test_an_npc_ally_spares_a_hero_with_an_area(
    database: Path, dice: Dice, among_them: bool
) -> None:
    dice(5)
    store = Store(database)
    async with Client(create_server(store)) as client:
        player = Player(client)
        # In the party by a correction, which is no reason to be spared less.
        await player.begin(MIRA | {"name": "Brom"})
        await player.play("add_character", **_without(BROM, "name"), replaces="Brom")
        await player.play("save_npc", name="Ilsa Thorn", stat_block="mage")
        await player.play("start_fight", monsters=["ogre"] * 3, allies=["Ilsa"])
        saved = store.load(player.code)
        fight = saved.campaign.fight
        assert fight is not None
        fight.scene = GridScene(width=40, height=11)
        fight.party[0].zone_id = "21,5" if among_them else "0,0"
        fight.party[0].initiative = 20
        *foes, ilsa = fight.foes
        ilsa.zone_id, ilsa.initiative = "0,5", 10
        for foe, cell in zip(foes, ("20,4", "20,5", "20,6"), strict=True):
            foe.zone_id, foe.initiative = cell, 1
        store.save(saved)

        text = await player.play("fight_action", action="dodge")
        assert re.search(r"Ilsa Thorn (casts|attacks)", text), text
        assert ("Fireball" in text) is not among_them
        assert "Brom rolls a dex save" not in text
