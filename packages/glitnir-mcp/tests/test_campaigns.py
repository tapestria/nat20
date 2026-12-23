"""Campaigns and characters: what is saved, and what a sheet says."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import sys
from pathlib import Path

import pytest
from mcp import Client

from glitnir_mcp import cli
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store
from tests.conftest import BROM, MIRA, Player


async def test_a_campaign_continues_in_a_new_chat(player: Player, database: Path) -> None:
    await player.begin(BROM)
    await player.play("change_hp", character="Brom", kind="damage", amount="7")
    hurt = await player.hp("Brom")

    async with Client(create_server(Store(database))) as later:
        text = (
            (await later.call_tool("get_campaign", {"campaign": player.code.upper()}))
            .content[0]
            .text
        )
    assert "The Sunken Keep" in text
    assert f"Brom: Human, Fighter 5. {hurt}/44 HP" in text


async def test_an_unknown_code_is_refused(player: Player) -> None:
    assert "No campaign has this code" in await player.refused(
        "get_campaign", campaign="abcd-efgh-jkmn-pqrs"
    )


async def test_a_code_copied_in_part_says_so(player: Player) -> None:
    await player.begin()
    text = await player.refused("get_campaign", campaign=player.code[2:])
    assert "14 letters and digits, and a campaign code has 16" in text


async def test_the_database_never_holds_the_code(player: Player, database: Path) -> None:
    await player.begin(BROM)
    with sqlite3.connect(database) as db:
        stored = str(db.execute("SELECT * FROM campaigns").fetchall())
    assert player.code not in stored
    assert player.code.replace("-", "") not in stored


async def test_two_calls_at_once_both_count_or_one_is_refused(
    player: Player, database: Path
) -> None:
    await player.begin(BROM)
    before = await player.hp("Brom")

    async def hit(client: Client) -> bool:
        result = await client.call_tool(
            "change_hp",
            {"campaign": player.code, "character": "Brom", "kind": "damage", "amount": "1"},
        )
        return not result.is_error

    async with (
        Client(create_server(Store(database))) as one,
        Client(create_server(Store(database))) as two,
    ):
        landed = await asyncio.gather(*(hit(c) for c in (one, two) for _ in range(8)))
    assert any(landed)
    assert await player.hp("Brom") == before - sum(landed)


async def test_the_slower_of_two_saves_is_refused_and_changes_nothing(database: Path) -> None:
    store = Store(database)
    async with Client(create_server(store)) as client:
        player = Player(client)
        await player.begin(BROM)
        read_before = store.load(player.code)
        await player.play("change_hp", character="Brom", kind="damage", amount="5")
        read_before.campaign.characters[0].hp = 1
        with pytest.raises(Exception, match="again"):
            store.save(read_before)
        assert await player.hp("Brom") == 39


async def test_a_sheet_carries_the_srd_numbers(player: Player) -> None:
    # SRD 5.2: a Fighter 5 has 10 + 4 x 6 HP and CON 15 (+2) for each level; Chain Mail is
    # AC 16, a Shield +2, the Defense feat +1.
    await player.begin()
    sheet = await player.play("add_character", **BROM)
    assert "44/44 HP, AC 19" in sheet
    assert "Strength 17 (+3)" in sheet
    assert "Proficiency Bonus: +3" in sheet
    assert "potion-of-healing x2" in sheet
    # A Wizard 5: four level 1 slots, three level 2, two level 3.
    sheet = await player.play("add_character", **MIRA)
    assert "level 1: 4/4, level 2: 3/3, level 3: 2/2" in sheet


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"species": "elf"}, "Did you mean elf-drow, elf-high, elf-wood"),
        ({"class_levels": {"figter": 1}}, "fighter"),
        ({"class_levels": {"fighter": 15, "wizard": 15}}, "20"),
        ({"spells": ["fire ball"]}, "fireball"),
        ({"equipment": ["lightsaber"]}, "lightsaber"),
        ({"name": "***"}, "name"),
    ],
)
async def test_a_wrong_choice_is_explained(
    player: Player, change: dict[str, object], reason: str
) -> None:
    await player.begin()
    assert reason in await player.denied("add_character", **(MIRA | change))
    assert "No characters yet" in await player.play("get_campaign")


async def test_a_character_is_replaced_and_not_doubled(player: Player) -> None:
    await player.begin(BROM)
    assert "Brom" in await player.denied("add_character", **BROM)
    level_6 = BROM | {"class_levels": {"fighter": 6}, "replaces": "brom"}
    assert "Fighter 6" in await player.play("add_character", **level_6)
    assert (await player.play("get_campaign")).count("Brom:") == 1


async def test_a_check_uses_the_sheet(player: Player) -> None:
    await player.begin(BROM)
    # Soldier: Athletics. +3 Strength, +3 proficiency.
    text = await player.play("make_check", character="Brom", kind="skill", name="athletics", dc=15)
    found = re.search(r"check: (\d+) \(d20 (\d+) \+6\), (success|failure) against DC 15", text)
    assert found, text
    assert int(found[1]) == int(found[2]) + 6
    assert (found[3] == "success") == (int(found[1]) >= 15)
    text = await player.play(
        "make_check", character="Brom", kind="saving_throw", name="dexterity", disadvantage=True
    )
    assert "Dexterity" in text
    assert "no skill" in (
        await player.denied("make_check", character="Brom", kind="skill", name="hacking")
    ).lower().replace("isn't a skill", "no skill").replace("not a skill", "no skill")


async def test_damage_and_healing_stay_within_the_rules(player: Player) -> None:
    dragonborn = BROM | {"species": "dragonborn", "choices": [*BROM["choices"], "dr:fire"]}
    await player.begin(dragonborn)
    full = await player.hp("Brom")
    # SRD 5.2 Resistance: half damage, rounded down.
    await player.play("change_hp", character="Brom", kind="damage", amount="9", damage_type="fire")
    assert await player.hp("Brom") == full - 4
    await player.play("change_hp", character="Brom", kind="healing", amount="100")
    assert await player.hp("Brom") == full
    await player.play("change_hp", character="Brom", kind="damage", amount=str(full))
    assert await player.hp("Brom") == 0
    assert "Nobody can rest" in await player.denied("take_rest", kind="long")


async def test_massive_damage_kills(player: Player) -> None:
    # SRD 5.2 Instant Death: what is left equals or exceeds the HP maximum.
    await player.begin(BROM)
    full = await player.hp("Brom")
    text = await player.play("change_hp", character="Brom", kind="damage", amount=str(full * 2))
    assert "dead" in text.lower() or "dies" in text.lower()
    assert (
        "dead"
        in (await player.denied("change_hp", character="Brom", kind="healing", amount="5")).lower()
    )


async def test_a_rest_gives_back_what_the_rules_say(player: Player) -> None:
    await player.begin(BROM)
    full = await player.hp("Brom")
    await player.play("change_hp", character="Brom", kind="damage", amount="30")
    assert "Leave hit_dice out" in await player.denied(
        "take_rest", kind="long", hit_dice={"Brom": 1}
    )
    await player.play("take_rest", kind="short", hit_dice={"Brom": 2})
    # Two d10 with +2 each.
    assert full - 30 + 6 <= await player.hp("Brom") <= full - 30 + 24
    assert "3/5 d10" in await player.play("get_campaign")
    await player.denied("take_rest", kind="short", hit_dice={"Brom": 4})
    await player.play("take_rest", kind="long")
    assert await player.hp("Brom") == full
    assert "5/5 d10" in await player.play("get_campaign")


async def test_a_spell_between_fights_spends_its_slot(player: Player) -> None:
    await player.begin(MIRA)
    text = await player.play("cast_or_use", character="Mira", spell="magic missile")
    assert "one level 1 spell slot spent, 3 left" in text
    assert "darts of magical force" in text
    text = await player.play("cast_or_use", character="Mira", spell="magic missile", slot_level=3)
    assert "one level 3 spell slot spent, 1 left" in text
    assert "level 1: 3/4, level 2: 3/3, level 3: 1/2" in await player.play("get_campaign")

    await player.play("cast_or_use", character="Mira", spell="fireball")
    assert "no slot for fireball left" in await player.denied(
        "cast_or_use", character="Mira", spell="fireball"
    )
    assert "no slot is spent" in await player.play(
        "cast_or_use", character="Mira", spell="fire bolt"
    )
    assert "level 1: 3/4, level 2: 3/3, level 3: 0/2" in await player.play("get_campaign")
    await player.play("take_rest", kind="long")
    assert "level 3: 2/2" in await player.play("get_campaign")


async def test_a_potion_between_fights_is_gone(player: Player) -> None:
    await player.begin(BROM)
    for left in (1, 0):
        text = await player.play("cast_or_use", character="Brom", item="potion of healing")
        assert f"{left} left" in text
        assert "2d4 + 2" in text
    assert "potion-of-healing" not in await player.play("get_campaign")
    assert "doesn't carry potion-of-healing" in await player.denied(
        "cast_or_use", character="Brom", item="potion of healing"
    )


async def test_a_magic_items_charges_run_out_and_come_back(player: Player) -> None:
    await player.begin(BROM | {"equipment": ["wand of magic missiles", "longsword"]})
    for left in reversed(range(7)):
        text = await player.play("cast_or_use", character="Brom", item="wand of magic missiles")
        assert f"{left} left" in text
    assert "no uses left" in await player.denied(
        "cast_or_use", character="Brom", item="wand of magic missiles"
    )
    await player.play("take_rest", kind="long")
    await player.play("cast_or_use", character="Brom", item="wand of magic missiles")
    assert "it isn't used up" in await player.play(
        "cast_or_use", character="Brom", item="longsword"
    )


async def test_nobody_casts_out_of_turn_or_unconscious(player: Player) -> None:
    await player.begin(MIRA)
    await player.play("start_fight", monsters=["zombie"], distance_ft=30)
    assert "use fight_action" in await player.denied(
        "cast_or_use", character="Mira", spell="fireball"
    )
    await player.play("end_fight")
    assert "either a spell or an item" in await player.denied("cast_or_use", character="Mira")
    top = await player.hp("Mira")
    await player.play("change_hp", character="Mira", kind="damage", amount=str(top))
    assert "can't act" in await player.denied("cast_or_use", character="Mira", spell="fireball")


async def test_whoever_runs_the_server_can_export_and_delete_a_campaign(
    player: Player,
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def run(flag: str, code: str) -> str:
        monkeypatch.setattr(
            sys, "argv", ["glitnir-mcp", "--data-dir", str(database.parent), flag, code]
        )
        cli.main()
        return capsys.readouterr().out

    await player.begin(BROM)
    kept = player.code
    await player.begin(MIRA)
    gone = player.code
    await player.play("start_fight", monsters=["ogre"])

    copy = run("--export", gone)
    assert gone not in copy
    campaign = json.loads(copy)["campaign"]
    assert "Mira" in json.dumps(campaign["characters"])
    assert campaign["fight"]

    assert run("--delete", gone.upper().replace("-", " ")).startswith("Deleted '")
    # The connected player's next call finds nothing, and nothing brings it back.
    assert "No campaign has this code" in await player.denied("get_campaign")
    for flag in ("--export", "--delete"):
        with pytest.raises(SystemExit, match="No campaign has this code"):
            run(flag, gone)
    on_disk = b"".join(file.read_bytes() for file in database.parent.glob("campaigns.db*"))
    assert b"Mira" not in on_disk
    assert b"Brom" in on_disk
    player.code = kept
    assert "Brom" in await player.play("get_campaign")
