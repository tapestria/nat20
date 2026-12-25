"""Campaigns and characters: what is saved, and what a sheet says."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from dnd5e_srd_data.schema.feature import Feature
from mcp import Client

from glitnir_mcp import battle, cli, fights, srd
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
    sheet = await player.sheet(**BROM)
    assert "44/44 HP, AC 19" in sheet
    assert "Strength 17 (+3)" in sheet
    assert "Proficiency Bonus: +3" in sheet
    assert "potion-of-healing x2" in sheet
    # A Wizard 5: four level 1 slots, three level 2, two level 3.
    sheet = await player.sheet(**MIRA)
    assert "level 1: 4/4, level 2: 3/3, level 3: 2/2" in sheet


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"species": "elf"}, "Choose which elf: elf-drow, elf-high, elf-wood"),
        ({"class_levels": {"figter": 1}}, "fighter"),
        ({"class_levels": {"fighter": 15, "wizard": 15}}, "20"),
        ({"spells": ["firebal"]}, "fireball"),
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
    # Soldier: Athletics. +3 Strength, +3 proficiency. A Champion rolls it with Advantage.
    text = await player.play("make_check", character="Brom", kind="skill", name="athletics", dc=15)
    found = re.search(
        r"check: (\d+) \(d20 (\d+) \+6, with Advantage, .*\), (success|failure) against DC 15", text
    )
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
    # An assistant may send a number as one.
    await player.play("change_hp", character="Brom", kind="damage", amount=9, damage_type="fire")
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
    assert "no slot for Fireball left" in await player.denied(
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
    assert "doesn't carry Potion of Healing" in await player.denied(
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


# ── characters saved before the rules checked them ───────────────────────────

# What to put in place of part of a saved build, and the rules' reason to refuse it: an
# earlier version accepted what a later one checks.
_REFUSED = [
    # Grappler needs "Strength or Dexterity 13+".
    ({"ability_scores": {"str": 8, "dex": 12, "con": 13, "int": 15}}, "Strength or Dexterity 13+"),
    ({"species_slug": "kender"}, "unknown species: 'kender'"),
    ({"classes": {"warlord": 5}}, "unknown class: 'warlord'"),
    ({"classes": {"wizard": 21}}, "less than or equal to 20"),
    ({"background_slug": "pirate"}, "unknown background: 'pirate'"),
    ({"selected_choices": ["mastery:quarterstaff"]}, "no Weapon Mastery feature"),
    ({"selected_choices": ["warcry"]}, "warcry"),
    ({"equipment": ["leather-armor", "chain-mail"]}, "more than one suit of armor"),
    ({"equipment": ["quarterstaff", "lost-relic"]}, "unknown item: 'lost-relic'"),
    ({"attuned_items": ["quarterstaff"]}, "'quarterstaff' does not require attunement"),
]


def _save_as(database: Path, name: str, build: dict[str, object], **fields: object) -> None:
    """Change a stored character's build behind the server's back."""
    with closing(sqlite3.connect(database)) as db, db:
        state = json.loads(db.execute("SELECT state FROM campaigns").fetchone()[0])
        character = next(c for c in state["characters"] if c["name"] == name)
        character["build"].update(build)
        character.update(fields)
        db.execute("UPDATE campaigns SET state = ?", (json.dumps(state),))


GRAPPLING_MIRA = MIRA | {"choices": [*MIRA["choices"], "feat:wizard:4:grappler"]}


@pytest.mark.parametrize(("build", "reason"), _REFUSED)
async def test_a_saved_character_the_rules_refuse_is_named_and_can_be_repaired(
    player: Player, database: Path, build: dict[str, object], reason: str
) -> None:
    await player.begin(BROM, GRAPPLING_MIRA)
    _save_as(database, "Mira", build)

    shown = await player.play("get_campaign")
    assert "Brom: Human, Fighter 5. 44/44 HP, AC 19" in shown
    assert "Mira:" in shown
    refusals = [
        shown,
        await player.denied("start_fight", monsters=["goblin-warrior"]),
        await player.denied("take_rest", kind="long"),
        await player.denied("make_check", character="Mira", kind="ability", name="wisdom"),
        await player.denied("change_hp", character="Mira", kind="damage", amount="1"),
        await player.denied("change_inventory", character="Mira", gold=5),
        await player.denied("cast_or_use", character="Mira", spell="magic missile"),
        await player.denied("level_up", character="Mira"),
    ]
    for text in refusals:
        assert "The rules don't accept Mira as saved" in text
        assert reason in text
        assert "add_character" in text
        assert "`replaces`: 'Mira'" in text
    # What the character was made of, to make it again.
    for saved in ("str 8", "evoker", "magic-missile", "Carries: "):
        assert saved in shown

    # The others play on.
    await player.play("take_rest", kind="long", characters=["Brom"])
    await player.play("start_fight", monsters=["goblin-warrior"], characters=["Brom"])
    await player.play("end_fight")

    await player.play("add_character", **GRAPPLING_MIRA, replaces="Mira")
    assert "as saved" not in await player.play("get_campaign")
    await player.play("take_rest", kind="long")
    await player.play("start_fight", monsters=["goblin-warrior"])


@pytest.mark.parametrize(
    ("held", "shown"),
    [
        ({"spells": ["fire-bolt", "tasty-burn"]}, "Spells: fire-bolt, tasty-burn"),
        ({"spellbook": ["alarm", "tasty-burn"]}, "Spellbook: alarm, tasty-burn"),
        ({"picks": ["spell-mastery:tasty-burn"]}, "`spell-mastery:tasty-burn`"),
    ],
)
async def test_a_saved_spell_the_rules_lost_is_named(
    player: Player, database: Path, held: dict[str, object], shown: str
) -> None:
    await player.begin(MIRA)
    _save_as(database, "Mira", {}, **held)
    text = await player.play("get_campaign")
    assert "The rules don't accept Mira as saved: unknown spell: 'tasty-burn'" in text
    assert shown in text
    text = await player.denied("start_fight", monsters=["goblin-warrior"])
    assert "The rules don't accept Mira as saved: unknown spell: 'tasty-burn'" in text


@pytest.mark.parametrize(
    "build", [{"ability_scores": {"str": 8, "dex": 12}}, {"equipment": ["lost-relic"]}]
)
async def test_a_running_fight_closes_with_a_character_the_rules_refuse(
    player: Player, database: Path, build: dict[str, object]
) -> None:
    """add_character waits for the fight to end, so the fight must be able to."""
    await player.begin(BROM, GRAPPLING_MIRA)
    await player.play("start_fight", monsters=["goblin-warrior"])
    _save_as(database, "Mira", build)
    assert "A fight is running" in await player.play("get_campaign")
    text = await player.play("end_fight")
    assert "The rules don't accept Mira as saved" in text
    assert "Brom: Human, Fighter 5." in text
    await player.play("add_character", **GRAPPLING_MIRA, replaces="Mira")


async def test_a_fight_closes_after_an_item_used_in_it_is_gone(
    player: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    await player.begin(BROM)
    await player.play("start_fight", monsters=["goblin-warrior"])
    await player.play("fight_action", action="use_item", item="potion of healing")
    find = srd.library().get_item
    monkeypatch.setattr(
        srd.library(),
        "get_item",
        lambda slug: None if slug == "potion-of-healing" else find(slug),
    )
    assert "unknown item: 'potion-of-healing'" in await player.play("end_fight")


async def test_armor_in_the_pack_stays_there_through_a_repair(
    player: Player, database: Path
) -> None:
    await player.begin(BROM)
    await player.play("change_inventory", character="Brom", take_off=["shield"])
    _save_as(database, "Brom", {"selected_choices": ["warcry"]})
    text = await player.play("get_campaign")
    assert "In the pack, not worn: shield" in text
    assert "Leave `equipment` out, and they keep what they own" in text
    corrected = {key: value for key, value in BROM.items() if key != "equipment"}
    sheet = await player.sheet(**corrected, replaces="Brom")
    assert "Carries: chain-mail, longsword, javelin, potion-of-healing x2" in sheet
    assert "In the pack, not worn: shield" in sheet


@pytest.mark.parametrize("read", [lambda: json.loads("{"), lambda: Feature.model_validate({})])
async def test_a_broken_data_file_is_the_servers_fault_not_the_characters(
    player: Player,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    read: Callable[[], object],
) -> None:
    await player.begin(MIRA)
    monkeypatch.setattr(srd.library(), "get_feature", lambda _slug: read())
    for tool, arguments in (
        ("get_campaign", {}),
        ("take_rest", {"kind": "long"}),
        ("start_fight", {"monsters": ["goblin-warrior"]}),
        ("add_character", MIRA | {"name": "Nim"}),
    ):
        caplog.clear()
        result = await player.client.call_tool(tool, {"campaign": player.code, **arguments})
        assert result.is_error
        assert "Something went wrong in the server" in result.content[0].text
        assert f"tool={tool} crashed: " in caplog.text


@pytest.mark.parametrize("earlier", [0, 1], ids=["at the action", "at the playback"])
async def test_an_error_of_the_server_during_a_fight_does_not_end_it(
    player: Player, monkeypatch: pytest.MonkeyPatch, earlier: int
) -> None:
    """Only what the rules refuse is the player's to mend. An error of the server's
    own is no refusal, and no reason to drop the fight."""
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"])
    for _ in range(earlier):
        await player.play("fight_action", action="dodge")
    dodge = {"campaign": player.code, "action": "dodge"}
    with monkeypatch.context() as broken:
        # The first action a call gives the engine finds a data file cut short.
        broken.setattr(battle.Battle, "act", lambda *_: json.loads("{"))
        result = await player.client.call_tool("fight_action", dodge)
        assert "Something went wrong in the server" in result.content[0].text
    assert f"Round {earlier + 1}, Brom's turn" in await player.play("get_campaign")
    await player.play("fight_action", action="dodge")


async def test_a_fight_of_other_rules_is_not_played_back(
    player: Player, database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine may stumble over what an older one recorded, so showing the
    campaign must not try."""
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"])
    monkeypatch.setattr(fights, "rules_version", lambda: "newer")
    monkeypatch.setattr(battle, "start_combat", lambda **_: json.loads("{"))
    assert "the rules were updated since it began. Close it with end_fight" in await player.play(
        "get_campaign"
    )
    await player.play("end_fight")


_HOMEBREW = {
    "Winterbite": {"kind": "weapon", "base": "longsword"},
    "Moonmail": {"kind": "armor", "base": "chain mail"},
    "Spark Wand": {"kind": "wand", "casts": "fireball", "charges": 3},
}


async def test_homebrew_whose_base_the_srd_lost_does_not_block_the_campaign(
    player: Player, database: Path
) -> None:
    await player.begin(BROM, MIRA)
    looks = {"description": "Strange.", "rarity": "rare"}
    for name, made in _HOMEBREW.items():
        await player.play("create_item", name=name, **looks, **made)
    ogre = {"name": "Ash Ogre", "description": "Hot.", "based_on": "ogre"}
    await player.play("create_monster", **ogre)
    gain = {"Winterbite": 1, "Moonmail": 1}
    await player.play("change_inventory", character="Brom", gain=gain)
    with closing(sqlite3.connect(database)) as db, db:
        state = json.loads(db.execute("SELECT state FROM campaigns").fetchone()[0])
        for item in state["items"]:
            item.update({key: "lost-one" for key in ("base", "casts") if item[key]})
        state["monsters"][0]["based_on"] = "lost-one"
        db.execute("UPDATE campaigns SET state = ?", (json.dumps(state),))

    shown = await player.play("get_campaign")
    for name in _HOMEBREW:
        assert f"{name} (out of use: the SRD no longer has lost-one." in shown
    assert "Ash Ogre (out of use: the SRD no longer has lost-one." in shown
    assert "The rules don't accept Brom as saved: unknown item: 'winterbite'" in shown
    # Everyone and everything else goes on.
    await player.play("take_rest", kind="long", characters=["Mira"])
    assert "longsword" in await player.play("find_items", query="longsword")
    assert "Ogre" in await player.play("find_monsters", query="ogre")
    await player.play("create_item", name="Ember Ring", **looks, kind="ring", resistances=["fire"])

    assert "Removed Spark Wand" in await player.play(
        "remove_creation", kind="item", name="spark wand"
    )
    assert "Brom has Winterbite" in await player.denied(
        "remove_creation", kind="item", name="winterbite"
    )

    # Made anew, the owner has it as before.
    for name, made in _HOMEBREW.items():
        await player.play("create_item", name=name, **looks, **made)
    await player.play("create_monster", **ogre)
    shown = await player.play("get_campaign")
    assert "out of use" not in shown
    assert "as saved" not in shown
    await player.play("start_fight", monsters=["Ash Ogre"])


async def test_a_refused_character_does_not_stop_an_item_from_being_corrected(
    player: Player, database: Path
) -> None:
    await player.begin(BROM, GRAPPLING_MIRA)
    ring = {"name": "Ember Ring", "description": "Warm.", "kind": "ring", "rarity": "uncommon"}
    await player.play("create_item", **ring, resistances=["fire"])
    _save_as(database, "Mira", {"ability_scores": {"str": 8, "dex": 12}})
    assert "Changed" in await player.play("create_item", **ring, resistances=["cold"])


async def test_the_scores_go_in_without_the_capstones(player: Player) -> None:
    """SRD 5.2 Primal Champion: Strength and Constitution +4, to a maximum of 25."""
    tools = {tool.name: tool for tool in (await player.client.list_tools()).tools}
    schema = tools["add_character"].input_schema["properties"]["ability_scores"]
    assert "Primal Champion" in schema["description"]
    await player.begin()
    barbarian = BROM | {"class_levels": {"barbarian": 20}, "subclass": None, "background": None}
    sheet = await player.sheet(**(barbarian | {"choices": []}))
    assert "Strength 19 (+4)" in sheet
    assert "Constitution 18 (+4)" in sheet
