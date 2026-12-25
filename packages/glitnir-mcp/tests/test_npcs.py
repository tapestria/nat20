"""NPCs: saved, read, played by the server in fights, and joining the party."""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any, get_args

import pytest
from mcp import Client, StdioServerParameters

from glitnir_mcp.maps import MapName
from tests.conftest import BROM, MIRA, Player
from tests.test_accounts import Glitnir, glitnir, service  # noqa: F401
from tests.test_checks import YSOLDE

_VERO: dict[str, Any] = {
    "name": "Captain Vero",
    "stat_block": "guard captain",
    "description": "The captain of the night watch, with a grey beard.",
}
_CY = BROM | {"name": "Cy"}


@pytest.fixture(autouse=True)
def brom_rolls_high(dice: Callable[[int], None]) -> None:
    """Every fight in this process has a course that is known: with other dice a hero or an NPC
    can fall before the first thing a test does."""
    dice(5)


def _sheet_hp(text: str) -> tuple[int, int]:
    """The Hit Points of an NPC shown in full."""
    found = re.search(r"Stat block: .*?(\d+)/(\d+) HP", text)
    assert found, text
    return int(found[1]), int(found[2])


async def _hp_of(player: Player, npc: str) -> int:
    return _sheet_hp(await player.play("get_campaign", npc=npc))[0]


async def _to_the_end(player: Player, text: str) -> str:
    for _ in range(40):
        if "The fight is over" in text:
            return text
        text = await player.play("fight_action", action="end_turn")
    raise AssertionError(text)


async def _rule(player: Player, target: str, dice: str) -> str:
    return await player.play(
        "make_ruling",
        target=target,
        kind="damage",
        damage_type="force",
        dice=dice,
        reason="A beam falls from the roof.",
    )


async def _leave_one_hit_point(player: Player) -> None:
    amount = str(await player.hp("Brom") - 1)
    await player.play("change_hp", character="Brom", kind="damage", amount=amount)


def _edit(database: Path, change: Callable[[dict[str, Any]], None]) -> None:
    """Change the stored campaign behind the server's back."""
    with closing(sqlite3.connect(database)) as db, db:
        state = json.loads(db.execute("SELECT state FROM campaigns").fetchone()[0])
        change(state)
        db.execute("UPDATE campaigns SET state = ?", (json.dumps(state),))


# ── keeping them ─────────────────────────────────────────────────────────────


async def test_an_npc_is_kept_changed_and_read_in_a_new_chat(tmp_path: Path) -> None:
    server = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from glitnir_mcp.cli import main; main()", "--data-dir", str(tmp_path)],
    )
    async with Client(server) as client:
        first = Player(client)
        await first.begin(BROM)
        kept = await first.play("save_npc", **_VERO, secrets="Lets the smugglers in.")
        assert kept.startswith("Kept: Captain Vero (NPC), indifferent, unhurt. The captain of")
        assert "Secrets kept, for the game master alone." in kept
        assert "smugglers" not in kept
        changed = await first.play("save_npc", name="captain vero", attitude="friendly")
        assert changed.startswith("Changed: Captain Vero (NPC), friendly, unhurt.")
    async with Client(server) as client:
        player = Player(client)
        player.code = first.code
        full = await player.play("get_campaign", npc="Captain Vero")
        assert full.startswith("FOR THE GAME MASTER ALONE.")
        assert "Lets the smugglers in." in full and "grey beard" in full
        assert "guard-captain, 75/75 HP" in full
        await player.play("save_npc", name="Captain Vero", description="", new_name="Vero")
        full = await player.play("get_campaign", npc="Vero")
        assert "Vero (NPC): friendly, unhurt." in full
        assert "grey beard" not in full and "Lets the smugglers in." in full
        assert "- Vero: friendly, unhurt." in await player.play("get_campaign")
        refusal = await player.denied("get_campaign", npc="Brom")
        assert "NPCs: Vero." in refusal


async def test_the_secrets_show_in_one_reply_alone(player: Player) -> None:
    await player.begin(BROM, MIRA)
    ilse = {"name": "Lady Ilse", "stat_block": "vampire", "secrets": "The word is XYZZY."}
    outside = [
        await player.play("save_npc", **ilse),
        await player.play("save_npc", name="Lady Ilse", attitude="friendly"),
        await player.play("get_campaign"),
        await player.play("change_hp", character="Lady Ilse", kind="damage", amount="3"),
        await player.play("change_inventory", character="Lady Ilse", gain={"dagger": 1}),
        await player.play("take_rest", kind="long"),
        await player.play("take_rest", kind="long", characters=["Lady Ilse"]),
        await player.play("make_check", character="Lady Ilse", kind="skill", name="stealth", dc=12),
        await player.play(
            "make_check", character="Lady Ilse", kind="ability", name="strength", dc=12
        ),
        await player.play(
            "make_check",
            character="Brom",
            kind="skill",
            name="persuasion",
            against="Lady Ilse",
        ),
        await player.play(
            "make_check",
            character="Brom",
            kind="skill",
            name="athletics",
            against="Lady Ilse",
            against_with="grapple",
        ),
        await player.denied("level_up", character="Lady Ilse"),
        await player.denied("add_character", **_CY | {"name": "Lady Ilse"}),
    ]
    for text in outside:
        assert "XYZZY" not in text
        assert "vampire" not in text.casefold(), text
    fight = [
        await player.play("start_fight", monsters=["Lady Ilse"], distance_ft=60),
        await player.play("get_campaign"),
        await player.play("end_fight"),
    ]
    assert not any("XYZZY" in text for text in fight)
    full = await player.play("get_campaign", npc="Lady Ilse")
    assert "XYZZY" in full and "vampire" in full


async def test_a_name_means_one_individual(player: Player) -> None:
    await player.begin(BROM)
    for name in ("Guard", "guard 1", "Goblin Warrior"):
        refusal = await player.denied("save_npc", name=name, stat_block="guard")
        assert "is the name of an SRD stat block" in refusal
    assert "one of the players' characters" in await player.denied(
        "save_npc", name="brom", stat_block="guard"
    )
    assert "Give the NPC a name" in await player.denied("save_npc", name="!!", stat_block="guard")
    assert "give a stat_block" in await player.denied("save_npc", name="Maren")
    assert "no monster called" in await player.denied("save_npc", name="Maren", stat_block="nobody")
    await player.play("save_npc", name="Maren", stat_block="commoner")
    await player.play("save_npc", **_VERO)
    assert "an NPC called Maren already" in await player.denied(
        "save_npc", name="Captain Vero", new_name="maren"
    )
    assert "Maren is an NPC of this campaign" in await player.denied(
        "add_character", **_CY | {"name": "Maren"}
    )

    # A villain and the stat block made for them often share a name.
    wolf = {"name": "Old Grey", "description": "Scarred.", "based_on": "wolf"}
    await player.play("create_monster", **wolf)
    await player.play("save_npc", name="Old Grey", stat_block="Old Grey")
    await player.play("change_hp", character="Old Grey", kind="damage", amount="3")
    text = await player.play("start_fight", monsters=["Old Grey"], distance_ft=60)
    assert "- Old Grey: hurt" in text and "- Old Grey 1" not in text
    refusal = await player.denied("save_npc", name="Old Grey", stat_block="wolf")
    assert "in the fight that is running" in refusal
    assert "in the fight that is running" in await player.denied(
        "save_npc", name="Old Grey", new_name="Greymane"
    )
    assert "in the fight that is running" in await player.denied(
        "remove_creation", kind="npc", name="Old Grey"
    )
    await player.play("save_npc", name="Old Grey", attitude="hostile")
    await player.play("end_fight")
    refusal = await player.denied("remove_creation", kind="monster", name="Old Grey")
    assert "Old Grey uses this stat block" in refusal


async def test_thirty_are_the_most_and_removing_makes_room(player: Player) -> None:
    await player.begin()
    for number in range(30):
        name = f"Townsman {chr(65 + number // 26)}{chr(65 + number % 26)}"
        await player.play("save_npc", name=name, stat_block="commoner")
    refusal = await player.denied("save_npc", name="One More", stat_block="commoner")
    assert "keeps 30 NPCs" in refusal and "remove_creation" in refusal
    removed = await player.play("remove_creation", kind="npc", name="Townsman AA")
    assert removed.startswith("Removed Townsman AA from this campaign")
    await player.play("save_npc", name="One More", stat_block="commoner")


async def test_old_campaigns_open_and_a_lost_stat_block_is_named(
    player: Player, database: Path
) -> None:
    await player.begin(BROM)
    _edit(database, lambda state: state.pop("npcs"))
    assert "NPC" not in await player.play("get_campaign")
    await player.play("save_npc", **_VERO)
    _edit(database, lambda state: state["npcs"][0].update(stat_block="lost-one"))
    assert "- Captain Vero: indifferent. The captain" in await player.play("get_campaign")
    full = await player.play("get_campaign", npc="Captain Vero")
    assert "lost-one is out of use. Give another with save_npc" in full
    refusal = await player.denied("start_fight", monsters=["Captain Vero"])
    assert "is out of use" in refusal
    await player.play("save_npc", name="Captain Vero", stat_block="guard")
    await player.play("start_fight", monsters=["Captain Vero"], distance_ft=60)


# ── between fights ───────────────────────────────────────────────────────────


async def test_the_stat_block_says_what_damage_does(player: Player) -> None:
    await player.begin()
    await player.play("save_npc", name="Rattle", stat_block="skeleton")
    await player.play("save_npc", name="Shade", stat_block="wraith")

    async def hurt(who: str, amount: str, damage_type: str) -> str:
        return await player.play(
            "change_hp", character=who, kind="damage", amount=amount, damage_type=damage_type
        )

    assert "takes 0 poison damage (rolled 7: 7, Immunity)" in await hurt("Rattle", "7", "poison")
    text = await hurt("Rattle", "3", "bludgeoning")
    assert "takes 6 bludgeoning damage" in text and "doubled by Vulnerability" in text
    assert "takes 5 fire damage (rolled 11: 11, halved by Resistance)" in await hurt(
        "Shade", "11", "fire"
    )
    healed = await player.play("change_hp", character="Rattle", kind="healing", amount="50")
    assert "Rattle regains 6 HP" in healed
    assert "No damage type" in await player.denied(
        "change_hp", character="Rattle", kind="damage", amount="1", damage_type="wet"
    )
    assert "NPCs: Rattle, Shade." in await player.denied(
        "change_hp", character="Nobody", kind="damage", amount="1"
    )


async def test_a_weaker_stat_block_does_not_kill(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", **_VERO)
    await player.play("change_hp", character="Captain Vero", kind="damage", amount="60")
    changed = await player.play("save_npc", name="Captain Vero", stat_block="commoner")
    assert "indifferent, Bloodied." in changed
    full = await player.play("get_campaign", npc="Captain Vero")
    assert _sheet_hp(full) == (1, 4)
    healed = await player.play("change_hp", character="Captain Vero", kind="healing", amount="2")
    assert "regains 2 HP" in healed and "Now 3/4 HP." in healed


async def test_an_npc_dies_at_no_hit_points_and_can_be_brought_back(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Pell", stat_block="commoner")
    await player.play("change_inventory", character="Pell", gain={"dagger": 1}, gold=3)
    text = await player.play("change_hp", character="Pell", kind="damage", amount="10")
    assert "Pell drops to 0 HP and dies." in text and "revive" in text
    assert "Dead NPCs: Pell." in await player.play("get_campaign")
    for tool, arguments in (
        ("change_hp", {"character": "Pell", "kind": "healing", "amount": "5"}),
        ("make_check", {"character": "Pell", "kind": "ability", "name": "wisdom"}),
        ("take_rest", {"kind": "long", "characters": ["Pell"]}),
        ("start_fight", {"monsters": ["Pell"]}),
        ("add_character", _CY | {"replaces": "Pell"}),
    ):
        assert "Pell is dead" in await player.denied(tool, **arguments)
    looted = await player.play("change_inventory", character="Pell", lose={"dagger": 1}, gold=-3)
    assert "Pell carries: nothing. Money: 0 GP." in looted
    text = await player.play(
        "make_ruling", target="Pell", kind="revive", reason="The priest casts Revivify."
    )
    assert "Pell is alive again with 1 HP." in text
    assert await _hp_of(player, "Pell") == 1


async def test_belongings_move_from_an_npc_to_a_hero(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", **_VERO)
    gained = await player.play(
        "change_inventory", character="Captain Vero", gain={"spear": 2}, gold=12
    )
    assert "Captain Vero carries: spear x2. Money: 12 GP." in gained
    for change in ({"wear": ["shield"]}, {"take_off": ["shield"]}, {"attuned_items": []}):
        refusal = await player.denied("change_inventory", character="Captain Vero", **change)
        assert "those of the stat block" in refusal
    assert "has 2 spear" in await player.denied(
        "change_inventory", character="Captain Vero", lose={"spear": 3}
    )
    await player.play("change_inventory", character="Captain Vero", lose={"spear": 1})
    assert "spear" in await player.play("change_inventory", character="Brom", gain={"spear": 1})
    await player.play("create_item", name="Watch Badge", description="Brass.", kind="gear",
                      rarity="common")  # fmt: skip
    await player.play("change_inventory", character="Captain Vero", gain={"watch badge": 1})
    refusal = await player.denied("remove_creation", kind="item", name="Watch Badge")
    assert "Captain Vero has Watch Badge" in refusal


async def test_homebrew_of_the_account_comes_along_with_an_npc(
    glitnir: Glitnir,  # noqa: F811
) -> None:
    async with glitnir.player("user_npcs") as player:
        await player.begin()
        wolf = {"name": "Old Grey", "description": "Scarred.", "based_on": "wolf"}
        await player.play("create_monster", **wolf)
        await player.play("create_item", name="Watch Badge", description="Brass.", kind="gear",
                          rarity="common")  # fmt: skip
        text = await player.call("start_campaign", name="The Next Story")
        player.code = re.search(r"code is ([a-z0-9-]+)", text)[1]  # type: ignore[index]
        kept = await player.play("save_npc", name="Hound", stat_block="Old Grey")
        assert "Old Grey comes from another" in kept
        taken = await player.play("change_inventory", character="Hound", gain={"watch badge": 1})
        assert "Watch Badge comes from another" in taken
        shown = await player.play("get_campaign")
        assert "Watch Badge" in shown and "Old Grey" in shown


async def test_a_long_rest_names_the_friend_it_left_out(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", **_VERO, attitude="friendly")
    await player.play("save_npc", name="Maren", stat_block="commoner")
    for who in ("Captain Vero", "Maren"):
        await player.play("change_hp", character=who, kind="damage", amount="2")
    rested = await player.play("take_rest", kind="long")
    assert "Not rested: Captain Vero. If they rested too" in rested
    assert "Maren" not in rested
    refusal = await player.denied("take_rest", kind="short", characters=["Brom", "Captain Vero"])
    assert "Hit Point Dice" in refusal
    assert await _hp_of(player, "Captain Vero") == 73
    rested = await player.play("take_rest", kind="long", characters=["Captain Vero"])
    assert "Captain Vero (NPC): all HP back." in rested and "Brom" not in rested
    assert await _hp_of(player, "Captain Vero") == 75


async def test_what_a_long_rest_advises_works_with_a_whole_village(player: Player) -> None:
    await player.begin(BROM)
    village = [f"Townsman {number}" for number in range(1, 21)]
    for name in village:
        await player.play("save_npc", name=name, stat_block="commoner", attitude="friendly")
        await player.play("change_hp", character=name, kind="damage", amount="1")
    advised = (await player.play("take_rest", kind="long")).split("with characters ")[1]
    names = json.loads(advised.removesuffix("."))
    assert names == village
    await player.play("take_rest", kind="long", characters=names)
    assert "hurt" not in (await player.play("get_campaign")).replace("unhurt", "")


# ── checks ───────────────────────────────────────────────────────────────────


async def test_checks_use_the_stat_block_and_the_attitude(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", **_VERO, attitude="friendly")
    await player.play("save_npc", name="Maren", stat_block="commoner", attitude="hostile")
    await player.play("save_npc", name="Pell", stat_block="commoner")

    async def check(who: str, **said: Any) -> str:
        return await player.play("make_check", character=who, kind="skill", **said)

    # The numbers are the stat block's.
    npc = await check("Captain Vero", name="perception", dc=10)
    block = await check("guard captain", name="perception", dc=10)
    assert "Captain Vero, Wisdom (Perception) check" in npc
    modifier = r"d20 \d+ (\+\d+)"
    assert re.search(modifier, npc)[1] == re.search(modifier, block)[1]  # type: ignore[index]
    assert "Captain Vero, Passive Perception:" in await check(
        "Brom", name="stealth", against="Captain Vero"
    )

    friend = await check("Brom", name="persuasion", against="Captain Vero")
    assert "Captain Vero is Friendly." in friend
    assert "with Advantage" in friend and "from Captain Vero being Friendly" in friend
    foe = await check("Brom", name="persuasion", against="Maren")
    assert "with Disadvantage" in foe and "from Maren being Hostile" in foe
    neither = await check("Brom", name="persuasion", against="Pell")
    assert "Pell is Indifferent." in neither and "with " not in neither.split("Brom,")[1]
    both = await check("Brom", name="persuasion", against=["Captain Vero", "Maren"])
    assert "Not counted: Captain Vero is Friendly, which gives Advantage." in both
    assert "Not counted: Maren is Hostile, which gives Disadvantage." in both
    assert "NPCs: Captain Vero, Maren, Pell." in await player.denied(
        "make_check", character="Captian Vero", kind="ability", name="wisdom"
    )


async def test_an_aura_of_protection_covers_an_ally(player: Player) -> None:
    await player.begin(YSOLDE)
    # One that hardly moves, and so stays beside her.
    await player.play("save_npc", name="Old Cap", stat_block="shrieker fungus")
    save = {"character": "Old Cap", "kind": "saving_throw", "name": "wisdom", "dc": 12}
    aura = "Ysolde's Aura of Protection"
    await player.play("start_fight", monsters=["zombie"], allies=["Old Cap"], distance_ft=60)
    assert aura in await player.play("make_check", **save)
    await player.play("end_fight")
    await player.play("start_fight", monsters=["Old Cap"], distance_ft=5)
    assert aura not in await player.play("make_check", **save)


async def test_a_broken_fight_does_not_stop_those_outside_it(
    player: Player, database: Path
) -> None:
    await player.begin(BROM, MIRA)
    await player.play("save_npc", **_VERO)
    await player.play("start_fight", monsters=["ogre"], characters=["Brom"], distance_ft=60)
    _edit(database, lambda state: state["fight"].update(rules="older"))
    text = await player.play(
        "make_check",
        character="Mira",
        kind="skill",
        name="insight",
        against="Captain Vero",
        against_with="deception",
    )
    assert "Captain Vero" in text


# ── fights ───────────────────────────────────────────────────────────────────


async def test_an_ally_is_played_by_the_server_and_keeps_the_wounds(
    player: Player, dice: Callable[[int], None]
) -> None:
    await player.begin(BROM)
    await player.play("save_npc", **_VERO)
    dice(4)
    text = await player.play(
        "start_fight",
        monsters=["goblin warrior"],
        allies=["Captain Vero", "guard"],
        map="cave",
    )
    assert "At the party's side, played by the server: Captain Vero, Guard 2." in text
    assert re.search(r"- Captain Vero \([A-Z]\): \d+/75 HP, ally, at ", text), text
    assert re.search(r"- Guard 2 \([A-Z]\): \d+/11 HP, ally, at ", text), text
    assert re.search(r"- Goblin Warrior 1 \([a-z]\): ", text), text
    assert "Brom's turn" in text and "Captain Vero's turn" not in text
    text = await _rule(player, "Captain Vero", "4d6")
    left = int(re.search(r"- Captain Vero \(\w\): (\d+)/75", text)[1])  # type: ignore[index]
    assert left < 75
    closed = await player.play("end_fight")
    assert "- Captain Vero (NPC): hurt." in closed and "Guard 2 (NPC)" not in closed
    assert await _hp_of(player, "Captain Vero") == left


async def test_a_villain_who_gets_away_comes_back_as_hurt(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", **_VERO)
    await player.play("start_fight", monsters=["Captain Vero"], distance_ft=60)
    await _rule(player, "Captain Vero", "8d8")
    assert "(NPC): " in await player.play("end_fight")
    left = await _hp_of(player, "Captain Vero")
    assert left < 75
    text = await player.play("start_fight", monsters=["Captain Vero"], distance_ft=60)
    assert "- Captain Vero: " in text
    await player.play("end_fight")
    assert await _hp_of(player, "Captain Vero") == left


async def test_an_ally_can_win_after_the_heroes_fall(
    player: Player, dice: Callable[[int], None]
) -> None:
    await player.begin(BROM)
    await player.play("save_npc", **_VERO)
    await _leave_one_hit_point(player)
    dice(5)
    await player.play("start_fight", monsters=["goblin warrior"], allies=["Captain Vero"])
    text = await _rule(player, "Brom", "1d4+1")
    text = await _to_the_end(player, text)
    assert "every foe is down" in text
    assert "- Captain Vero (NPC): " in text


async def test_the_party_loses_when_the_ally_falls_too(
    player: Player, dice: Callable[[int], None]
) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Pell", stat_block="commoner")
    await _leave_one_hit_point(player)
    dice(1)
    await player.play("start_fight", monsters=["ogre", "ogre"], allies=["Pell"])
    text = await _to_the_end(player, await _rule(player, "Brom", "1d4+1"))
    assert "the whole party is down" in text
    assert "- Pell (NPC): dead." in text
    assert "Dead NPCs: Pell." in await player.play("get_campaign")


@pytest.mark.parametrize("ally", ["lich", "unicorn", "adult gold dragon"])
async def test_a_legendary_ally_starts_a_fight_and_plays_on(player: Player, ally: str) -> None:
    await player.begin(BROM)
    text = await player.play("start_fight", monsters=["ogre"], allies=[ally], distance_ft=60)
    assert "uses no Legendary Actions and no Legendary Resistance as an ally." in text
    for _ in range(3):
        if "The fight is over" not in text:
            text = await player.play("fight_action", action="end_turn")


async def test_who_cannot_stand_in_a_fight(player: Player) -> None:
    await player.begin(BROM, _CY)
    await player.play("save_npc", **_VERO)
    await player.play("save_npc", name="Pell", stat_block="commoner")
    await player.play("change_hp", character="Pell", kind="damage", amount="10")
    for sides, reason in (
        ({"monsters": ["ogre"], "allies": ["guard"] * 5}, "At most 6 fight on the party's side"),
        ({"monsters": ["Captain Vero"], "allies": ["captain vero"]}, "is named twice"),
        ({"monsters": ["Captain Vero", "Captain Vero"]}, "is named twice"),
        ({"monsters": ["ogre"], "allies": ["Pell"]}, "Pell is dead"),
        ({"monsters": ["ogre"], "characters": ["Captain Vero"]}, "is an NPC"),
    ):
        assert reason in await player.denied("start_fight", **sides)
        assert "A fight is running" not in await player.play("get_campaign")


@pytest.mark.parametrize("field", get_args(MapName))
async def test_six_stand_on_the_partys_side_on_every_map(player: Player, field: str) -> None:
    await player.begin(BROM)
    text = await player.play("start_fight", monsters=["ogre"], allies=["guard"] * 5, map=field)
    assert "Guard 6" in text


async def test_a_knocked_out_npc_lives(player: Player, dice: Callable[[int], None]) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Pell", stat_block="commoner")
    dice(3)
    await player.play("start_fight", monsters=["Pell"], distance_ft=5)
    text = await player.play(
        "fight_action", action="attack", weapon="longsword", targets=["Pell"], knock_out=True
    )
    assert "- Pell (NPC): knocked out, with 1 HP." in text, text
    assert await _hp_of(player, "Pell") == 1

    assert "stay Unconscious until they regain any Hit Points" in text
    assert "Still" not in text.split("- Pell (NPC)")[1]


async def test_a_new_creature_never_takes_a_name_that_is_taken(player: Player) -> None:
    await player.begin(BROM | {"name": "Guard 1"})
    wolf = {"name": "Old Grey", "description": "Scarred.", "based_on": "wolf"}
    await player.play("create_monster", **wolf)
    await player.play("save_npc", name="Old Grey 2", stat_block="commoner")
    text = await player.play(
        "start_fight",
        monsters=["guard", "Old Grey", "Old Grey 2"],
        allies=["Old Grey"],
        distance_ft=60,
    )
    order = text.partition("Initiative: ")[2].partition(".")[0]
    names = [re.sub(r" -?\d+$", "", who) for who in order.split(", ")]
    assert sorted(names) == ["Guard 1", "Guard 2", "Old Grey 2", "Old Grey 3", "Old Grey 4"]


async def test_a_name_that_start_fight_does_not_know(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", **_VERO)
    refusal = await player.denied("start_fight", monsters=["ogre"], allies=["Varo"])
    assert "no monster called 'Varo'" in refusal and "NPCs: Captain Vero." in refusal
    refusal = await player.denied("start_fight", monsters=["ogre"], allies=["Brom"])
    assert "Brom is one of the players' characters" in refusal
    assert "NPCs: Captain Vero." in await player.denied("add_character", **_CY, replaces="Varo")
    # A hero may have a monster's name, and the monster still comes.
    await player.play("add_character", **_CY | {"name": "Ogre"})
    assert "Ogre 1: unhurt" in await player.play("start_fight", monsters=["ogre"], distance_ft=60)


async def test_conditions_an_npc_still_has_are_named_as_the_fight_ends(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", **_VERO, attitude="friendly")
    await player.play(
        "start_fight", monsters=["stone golem"], allies=["Captain Vero"], distance_ft=60
    )
    await player.play(
        "make_ruling",
        target="Captain Vero",
        kind="condition",
        condition="petrified",
        reason="The statue's gaze meets his.",
    )
    closed = await player.play("end_fight")
    assert re.search(r"- Captain Vero \(NPC\): \w+\. Still (\w+, )*petrified", closed), closed
    assert "Conditions aren't kept outside a fight" in closed


async def test_a_fight_does_not_go_on_with_other_wounds(player: Player, database: Path) -> None:
    await player.begin(BROM)
    await player.play("save_npc", **_VERO)
    await player.play("start_fight", monsters=["Captain Vero"], distance_ft=60)
    _edit(database, lambda state: state["npcs"][0].update(wounds=30))
    text = await player.play("fight_action", action="end_turn")
    assert "had to be closed" in text and "- Captain Vero (NPC): hurt." in text
    assert await _hp_of(player, "Captain Vero") == 45


async def test_an_npc_who_changes_heart_stays_on_the_side_until_the_next_fight(
    player: Player, dice: Callable[[int], None]
) -> None:
    dice(1)  # one that leaves the ally standing
    await player.begin(BROM)
    await player.play("save_npc", **_VERO, attitude="friendly")
    await player.play(
        "start_fight", monsters=["stone golem"], allies=["Captain Vero"], distance_ft=60
    )
    changed = await player.play("save_npc", name="Captain Vero", attitude="hostile")
    assert "They stay on their side in the running fight." in changed
    assert "HP, ally, at" in await player.play("get_campaign")
    await player.play("end_fight")
    changed = await player.play("save_npc", name="Captain Vero", attitude="hostile")
    assert "running fight" not in changed


async def test_allies_who_fight_on_alone_are_told_in_a_reply_of_a_fair_size(
    player: Player, dice: Callable[[int], None]
) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Rust", stat_block="iron golem")
    await _leave_one_hit_point(player)
    dice(3)
    text = await player.play(
        "start_fight", monsters=["iron golem"] * 6, allies=["Rust"] + ["iron golem"] * 4
    )
    assert text.startswith("Initiative: ") and "lines are left out here" in text
    assert "- Brom: " in text.split("neither side can finish it")[1]
    assert "- Rust (NPC): " in text
    assert len(text) < 14_000


async def test_a_fight_with_npcs_outlives_the_server(tmp_path: Path) -> None:
    seeded = "import glitnir_mcp.fights as f; f.secrets.randbits = lambda bits: 5; "
    server = StdioServerParameters(
        command=sys.executable,
        args=[
            "-c",
            f"{seeded}from glitnir_mcp.cli import main; main()",
            "--data-dir",
            str(tmp_path),
        ],
    )
    async with Client(server) as client:
        first = Player(client)
        await first.begin(BROM)
        await first.play("save_npc", **_VERO)
        # An Ogre outlasts what the captain does before Brom's turn, and can't bring Brom down.
        await first.play("save_npc", name="Maren", stat_block="ogre")
        await first.play("start_fight", monsters=["Maren"], allies=["Captain Vero"])
    async with Client(server) as client:
        second = Player(client)
        second.code = first.code
        assert "A fight is running" in await second.play("get_campaign")
        text = await second.play("fight_action", action="end_turn")
        assert "had to be closed" not in text


# ── joining the party ────────────────────────────────────────────────────────


async def test_an_npc_joins_the_party_with_what_they_own(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", **_VERO, secrets="Owes the guild.")
    gain = {"chain mail": 1, "spear": 1}
    await player.play("change_inventory", character="Captain Vero", gain=gain, gold=12)
    joined = {k: v for k, v in _CY.items() if k != "equipment"} | {"name": "Captain Vero"}
    text = await player.sheet(**joined, replaces="Captain Vero")
    assert text.startswith(
        "Captain Vero joins the party and is no longer an NPC. The secrets kept of them are deleted."
    )
    assert "Owes the guild" not in text
    assert "12 GP" in text and "spear" in text
    assert "starting equipment or gold" not in text
    assert re.search(r"(?i)(pack|stowed|not worn)[^\n]*chain-mail", text), text
    shown = await player.play("get_campaign")
    assert "NPC" not in shown and "Captain Vero:" in shown
    assert "No NPC" in await player.denied("get_campaign", npc="Captain Vero")


async def test_a_first_name_is_enough_when_one_alone_has_it(player: Player) -> None:
    await player.begin(BROM | {"name": "Brom Oakheart"})
    await player.play("save_npc", name="Pell of the Docks", stat_block="commoner")
    fell = {"kind": "damage", "amount": "1"}
    assert "Pell of the Docks takes 1" in await player.play("change_hp", character="pell", **fell)
    assert "Brom Oakheart takes 1" in await player.play("change_hp", character="Brom", **fell)
    await player.play("save_npc", name="Brom Reed", stat_block="commoner")
    reason = await player.denied("change_hp", character="Brom", **fell)
    assert "More than one creature is called 'Brom': Brom Oakheart, Brom Reed." in reason
    # An exact name still means that one alone.
    await player.play("save_npc", name="Brom", stat_block="commoner")
    assert "Brom takes 1" in await player.play("change_hp", character="Brom", **fell)


async def test_removing_names_the_right_kind_and_tool(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Tomas", stat_block="commoner")
    await player.play("create_item", name="Conch", description="Blue.", kind="gear", rarity="rare")
    await player.play("create_monster", name="Stag", description="Dark.", based_on="elk")
    for kind, name, said in (
        (
            "item",
            "Tomas",
            "Tomas is an NPC and not a homebrew item. Call remove_creation with kind npc",
        ),
        (
            "npc",
            "conch",
            "Conch is a homebrew item and not an NPC. Call remove_creation with kind item",
        ),
        ("item", "Stag", "Stag is a homebrew monster and not a homebrew item."),
    ):
        assert said in await player.denied("remove_creation", kind=kind, name=name)
    # An app that still has the list of 0.11.
    for tool, kind in (("remove_item", "item"), ("remove_monster", "monster")):
        reason = await player.denied(tool, name="Conch")
        assert f"{tool} is now a part of remove_creation: call that with kind {kind}." in reason
    shown = await player.play("get_campaign")
    assert "Tomas" in shown and "Conch" in shown and "Stag" in shown
