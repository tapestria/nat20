"""Monsters made for a campaign: designed, read, fought and taken away."""

from __future__ import annotations

import asyncio
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from glitnir_mcp.kept import SHELF
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store
from tests.conftest import BROM, MIRA, Player

Dice = Callable[[int], None]

FROST_WOLF: dict[str, Any] = {
    "name": "Frost Wolf",
    "description": "White fur. Whoever it bites shivers for an hour.",
    "based_on": "wolf",
}
BITE: dict[str, Any] = {"name": "Frost Bite", "damage": ["2d6 piercing", "1d6 cold"]}
NIP: dict[str, Any] = {"name": "Nip", "damage": ["1d4 piercing"]}
SPIT: dict[str, Any] = {"name": "Ice Spit", "damage": ["1d6 cold"], "range_ft": 60}
BREATH: dict[str, Any] = {
    "name": "Cold Breath",
    "save": "constitution",
    "damage": ["4d8 cold"],
    "shape": "cone",
    "size_ft": 15,
}


async def rounds(player: Player, count: int) -> str:
    """All that happens while Brom does nothing for up to ``count`` turns."""
    texts = []
    for _ in range(count):
        texts.append(await player.play("fight_action", action="end_turn"))
        if "The fight is over" in texts[-1]:
            break
    return "\n".join(texts)


async def test_a_made_monster_fights_with_its_own_numbers(player: Player, dice: Dice) -> None:
    dice(25)
    await player.begin(BROM)
    made = await player.play(
        "create_monster",
        **FROST_WOLF,
        creature_type="monstrosity",
        hit_points=90,
        armor_class=25,
        ability_scores={"strength": 20},
        attacks=[BITE | {"times": 2}, {"name": "Tail", "damage": ["1d8 bludgeoning"]}],
    )
    assert made.startswith("Made: Frost Wolf")
    assert "Homebrew: the player's own, not from the SRD." in made
    assert "Based on the SRD's Wolf, CR 1/4." in made
    assert "Medium monstrosity" in made
    assert "AC 25, Initiative +2 (12), HP 90, Speed walk 40 ft" in made
    assert "makes two Frost Bite attacks and one Tail attack" in made
    # Strength 5 and Proficiency Bonus 2.
    assert "Frost Bite: Melee Attack Roll: +7, reach 5 ft." in made
    assert "Hit: 12 (2d6 + 5) Piercing damage plus 3 (1d6) Cold damage" in made
    assert "\n- Bite:" not in made  # the wolf's own is gone

    text = await player.play("start_fight", monsters=["frost wolf", "wolf"], distance_ft=60)
    assert re.search(r"Frost Wolf 1.*: unhurt.*, homebrew", text)
    assert not re.search(r"- Wolf 2.*homebrew", text)
    text += await rounds(player, 2)
    assert text.count("Frost Wolf 1 attacks Brom") == 3
    assert "cold damage" in text
    assert "bludgeoning damage" in text
    text = await player.play(
        "fight_action", action="attack", targets=["Frost Wolf 1"], weapon="longsword"
    )
    assert re.search(r"Brom attacks Frost Wolf 1: rolls (1[4-9]|2[0-4]), misses", text)  # AC 25


async def test_a_breath_weapon_rolls_the_save_and_recharges(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(BROM)
    made = await player.play(
        "create_monster",
        **FROST_WOLF,
        ability_scores={"constitution": 22},
        save_effects=[BREATH | {"recharge": 4}],
    )
    # 8, Constitution 6 and Proficiency Bonus 2.
    assert "Cold Breath (Recharge 4-6): Constitution Saving Throw: DC 16" in made
    assert "15-foot Cone" in made
    await player.play("start_fight", monsters=["frost wolf"], distance_ft=10)
    text = await rounds(player, 6)
    assert "Cold Breath fills a 15-ft cone" in text
    assert re.search(r"Brom rolls a con save: \d+ vs DC 16", text)
    assert "needs 4-6" in text


@pytest.mark.parametrize(
    "reach",
    [
        {"shape": "one creature", "range_ft": 60},
        {"shape": "cone", "size_ft": 60},
        {"shape": "cube", "size_ft": 30},
        {"shape": "line", "size_ft": 60},
        {"shape": "emanation", "size_ft": 30},
        {"shape": "sphere", "size_ft": 10, "range_ft": 60},
    ],
)
async def test_every_shape_reaches_the_hero(
    player: Player, dice: Dice, reach: dict[str, Any]
) -> None:
    dice(1)
    await player.begin(BROM)
    effect = {"name": "Howl", "save": "wisdom", "damage": ["8d4 thunder"], "half_on_save": False}
    await player.play("create_monster", **FROST_WOLF, save_effects=[effect | reach])
    text = await player.play("start_fight", monsters=["frost wolf"], distance_ft=20)
    text += await rounds(player, 2)
    assert re.search(r"Brom rolls a wis save: \d+ vs DC 11", text)


async def test_melee_and_ranged_attacks_go_by_distance(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(BROM)
    made = await player.play("create_monster", **FROST_WOLF, attacks=[BITE, SPIT])
    # Dexterity 2 and Proficiency Bonus 2.
    assert "Ice Spit: Ranged Attack Roll: +4, range 60 ft." in made
    await player.play(
        "create_monster",
        name="Rooted Wolf",
        description="Frozen to the ground.",
        based_on="wolf",
        speeds={"walk": 0},
        attacks=[BITE, SPIT],
    )
    text = await player.play("start_fight", monsters=["rooted wolf"], distance_ft=30)
    text += await rounds(player, 3)
    assert "Rooted Wolf 1 moves" not in text
    assert "Rooted Wolf 1 attacks Brom" in text
    assert "piercing damage" not in text


async def test_speed_defenses_and_traits_work_in_a_fight(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(MIRA)
    made = await player.play(
        "create_monster",
        **FROST_WOLF,
        hit_points=60,
        speeds={"walk": 10, "fly": 90},
        ability_scores={"dexterity": 1},
        saving_throws=["dexterity"],
        damage_resistances=["cold"],
        damage_vulnerabilities=["fire"],
        traits=["legendary resistance"],
        regeneration=7,
    )
    assert "Speed walk 10 ft, fly 90 ft" in made
    # The Wolf's +2 rests on its Dexterity of 15.
    assert "Initiative -5 (5)" in made
    assert "Saving throws: dex -3" in made
    assert "Resistant to: cold" in made
    assert "regains 7 Hit Points" in made

    await player.play("start_fight", monsters=["frost wolf"], distance_ft=60, surprised="foes")
    fireball = {"action": "cast_spell", "spell": "fireball", "targets": ["Frost Wolf 1"]}
    text = await player.play("fight_action", **fireball)
    assert "Frost Wolf 1 uses Legendary Resistance to succeed instead" in text
    # Half on the save, then doubled by the Vulnerability.
    dealt = int(re.search(r"Frost Wolf 1 takes (\d+) fire damage", text)[1])  # type: ignore[index]
    assert dealt % 2 == 0
    assert dealt >= 16
    text += await player.play("fight_action", action="end_turn")
    assert "Frost Wolf 1 heals 7 HP" in text
    assert "Frost Wolf 1 moves 55 ft" in text  # it flies


async def test_magic_resistance_rolls_twice(player: Player, dice: Dice) -> None:
    await player.begin(MIRA)
    await player.play("create_monster", **FROST_WOLF)
    await player.play(
        "create_monster", **FROST_WOLF | {"name": "Rune Wolf"}, traits=["magic resistance"]
    )
    rolls: dict[str, list[int]] = {"frost wolf": [], "rune wolf": []}
    for seed in range(1, 9):
        for wolf, seen in rolls.items():
            foe = [f"{wolf} 1"]
            dice(seed)
            await player.play("start_fight", monsters=[wolf], distance_ft=60, surprised="foes")
            text = await player.play(
                "fight_action", action="cast_spell", spell="fireball", targets=foe
            )
            seen.append(int(re.search(r"rolls a dex save: (\d+)", text)[1]))  # type: ignore[index]
            if "The fight is over" not in text:
                await player.play("end_fight")
            await player.play("take_rest", kind="long")
    pairs = list(zip(rolls["frost wolf"], rolls["rune wolf"], strict=True))
    assert all(once <= twice for once, twice in pairs)
    assert any(once < twice for once, twice in pairs)


@pytest.mark.parametrize("without", [[], ["Invisibility"]])
async def test_a_monster_made_from_an_invisible_one_is_invisible(
    player: Player, without: list[str]
) -> None:
    await player.begin(BROM)
    made = await player.play(
        "create_monster",
        name="Gale",
        description="A wind with a will.",
        based_on="invisible stalker",
        without=without,
    )
    assert ("- Invisibility:" in made) == (not without), made
    text = await player.play("start_fight", monsters=["gale"], distance_ft=60)
    assert bool(re.search(r"^- Gale 1: .*, invisible", text, re.M)) == (not without), text


async def test_the_sheet_says_what_the_storyteller_applies(player: Player) -> None:
    await player.begin()
    made = await player.play(
        "create_monster",
        name="Drowned King",
        description="Its crown whispers.",
        based_on="aboleth",
        without=["Mucus Cloud", "Lash"],
    )
    assert "For the storyteller, not played by the rules: Its crown whispers." in made
    assert "- Amphibious (storyteller):" in made
    assert "- Legendary Resistance:" in made
    assert "- Tentacle:" in made
    assert "Mucus Cloud" not in made
    assert "Lash" not in made


async def test_everything_on_the_sheet_follows_a_changed_score(player: Player) -> None:
    await player.begin()
    dull = {"name": "Dull Wyrm", "description": "Old.", "based_on": "adult red dragon"}
    made = await player.play(
        "create_monster", **dull, ability_scores={"charisma": 10, "wisdom": 21, "dexterity": 14}
    )
    # Proficiency Bonus 6; the red dragon has Expertise in Perception.
    assert "(spell save DC 14, +6 to hit with spell attacks)" in made
    assert "Saving throws: dex +8, wis +11" in made
    assert "Skills: perception +17, stealth +8" in made
    assert "passive perception 27" in made
    assert "HP 256 (19d12 + 133)" in made


async def test_a_challenge_rating_shows_only_while_it_holds(player: Player) -> None:
    await player.begin()
    looks = await player.play("create_monster", **FROST_WOLF, creature_type="elemental")
    assert "\nCR 1/4, Proficiency Bonus +2" in looks
    same = FROST_WOLF | {"name": "Same Wolf"}
    wolf = {"hit_points": 11, "armor_class": 12, "ability_scores": {"strength": 14}}
    made = await player.play("create_monster", **same, **wolf, speeds={"walk": 40})
    assert "\nCR 1/4, Proficiency Bonus +2" in made
    assert "HP 11 (2d8 + 2)" in made
    await player.play("remove_creation", kind="monster", name="same wolf")
    tough = FROST_WOLF | {"name": "Old Wolf", "hit_points": 12}
    assert "\nNo CR (its base was CR 1/4)" in await player.play("create_monster", **tough)

    weak = await player.play("find_monsters", query="wol", max_cr=0.25)
    assert "- Frost Wolf (homebrew): elemental, CR 1/4, 11 HP, AC 12" in weak
    assert "- Wolf: beast, CR 1/4, 11 HP, AC 12" in weak
    assert "Old Wolf" not in weak
    assert "Dire Wolf" not in weak
    every = await player.play("find_monsters", query="wol")
    assert "- Old Wolf (homebrew): beast, no CR, 12 HP, AC 12" in every
    assert "- Dire Wolf: beast, CR 1," in every
    wolf = await player.play("find_monsters", query="wolf")
    assert wolf.startswith("Wolf (monsters, wolf)")
    assert "Also found: Frost Wolf (homebrew), Old Wolf (homebrew), Winter Wolf" in wolf


async def test_browsing_the_monsters(player: Player) -> None:
    await player.begin()
    dragons = await player.play("find_monsters", creature_type="dragon", max_cr=17)
    assert dragons.splitlines()[0].startswith("- Adult Gold Dragon: dragon, CR 17,")
    assert "more fit" in dragons
    ogre = await player.play("find_monsters", query="ogre")
    assert "Greatclub" in ogre
    assert "Homebrew" not in ogre
    none = await player.play("find_monsters", query="frost wolf")
    assert none.startswith("No monster that fits has this name.")
    assert "\n- Winter Wolf: " in none


async def test_the_search_of_the_rules_leaves_homebrew_out(player: Player) -> None:
    await player.begin()
    await player.play("create_monster", **FROST_WOLF)
    for filters in (
        {"query": "frost wolf"},
        {"creature_type": "beast", "min_cr": 0.25, "max_cr": 0.25},
    ):
        listed = await player.call("search_srd", **filters)
        assert "- Wolf (monsters): wolf," in listed
        assert "frost-wolf" not in listed
    await player.refused("get_srd_entry", name="Frost Wolf")
    await player.refused("get_srd_entry", name="Frost Wolf", category="monsters")
    assert "- Frost Wolf (homebrew): " in await player.play("find_monsters", query="wol")


async def test_monsters_survive_a_restart_in_the_middle_of_a_fight(
    player: Player, database: Path, dice: Dice
) -> None:
    dice(1)
    await player.begin(BROM)
    await player.play("create_monster", **FROST_WOLF, hit_points=50)
    await player.play("start_fight", monsters=["frost wolf"])
    SHELF.clear()
    async with Client(create_server(Store(database))) as client:
        later = Player(client)
        later.code = player.code
        shown = await later.play("get_campaign")
        assert "Homebrew monsters (read one with find_monsters): Frost Wolf." in shown
        assert "Frost Wolf 1" in shown
        assert "HP 50" in await later.play("find_monsters", query="frost wolf (homebrew)")
        assert "Frost Wolf 1's turn begins" in await later.play("fight_action", action="end_turn")


async def test_campaigns_served_at_once_keep_their_monsters_apart(
    database: Path, dice: Dice
) -> None:
    """Three campaigns, each with a Frost Wolf of its own, fight at the same time."""
    dice(1)
    kinds = {"fire": 12, "cold": 14, "acid": 16}

    async def campaign(client: Client, kind: str, strength: int) -> str:
        player = Player(client)
        await player.begin(BROM)
        await player.play(
            "create_monster",
            **FROST_WOLF,
            hit_points=300,
            ability_scores={"strength": strength},
            attacks=[{"name": "Bite", "damage": [f"1d4 {kind}"]}],
        )
        texts = [await player.play("start_fight", monsters=["frost wolf"], distance_ft=5)]
        for _ in range(4):
            texts.append(await player.play("fight_action", action="end_turn"))
            texts.append(await player.play("find_monsters", query="frost wolf"))
        return "\n".join(texts)

    async with Client(create_server(Store(database))) as client:
        played = await asyncio.gather(*(campaign(client, *each) for each in kinds.items()))
        outsider = Player(client)
        await outsider.begin(BROM)
        assert "no monster called" in await outsider.denied("start_fight", monsters=["frost wolf"])
    for (kind, strength), text in zip(kinds.items(), played, strict=True):
        assert text.count(f"STR {strength}") == 4
        dealt = set(re.findall(r"Brom takes \d+ (\w+) damage", text))
        assert dealt == {kind}


async def test_a_monster_is_corrected_and_removed_between_fights(player: Player) -> None:
    await player.begin(BROM)
    await player.play("create_monster", **FROST_WOLF, hit_points=50, regeneration=5)
    changed = await player.play("create_monster", **FROST_WOLF, hit_points=60)
    assert changed.startswith("Changed: Frost Wolf")
    assert "HP 60" in changed
    assert "Regeneration" not in changed  # made anew

    await player.play("create_monster", **FROST_WOLF | {"name": "Spare Wolf"})
    await player.play("start_fight", monsters=["frost wolf"])
    assert "in the fight" in await player.denied("create_monster", **FROST_WOLF)
    assert "in the fight" in await player.denied(
        "remove_creation", kind="monster", name="frost wolf"
    )
    assert "Removed Spare Wolf" in await player.play(
        "remove_creation", kind="monster", name="spare wolf"
    )
    await player.play("end_fight")

    assert "Removed Frost Wolf" in await player.play(
        "remove_creation", kind="monster", name="Frost Wolf"
    )
    assert "Homebrew" not in await player.play("get_campaign")
    assert "no monster called" in await player.denied("start_fight", monsters=["frost wolf"])
    assert "SRD monster" in await player.denied("remove_creation", kind="monster", name="wolf")


async def test_homebrew_items_are_marked_wherever_they_show(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(BROM)
    made = await player.play(
        "create_item",
        name="Red Tonic",
        description="Fizzes.",
        kind="potion",
        rarity="common",
        heals="2d4",
        single_use=True,
    )
    assert "Homebrew" in made
    gained = await player.play(
        "change_inventory", character="Brom", gain={"red tonic (homebrew)": 2}
    )
    assert "red-tonic (homebrew) x2" in gained
    assert "red-tonic (homebrew)" in await player.play("get_campaign")
    shown = await player.play("find_items", kind="potion")
    assert shown.startswith("- Red Tonic (homebrew): potion, common")
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, surprised="foes")
    text = await player.play("fight_action", action="use_item", item="red tonic", targets=["Brom"])
    assert "Brom uses Red Tonic (homebrew)." in text


async def test_a_ruling_about_homebrew_is_not_filed_under_the_srd(
    player: Player, database: Path
) -> None:
    await player.begin(BROM)
    await player.play("create_monster", **FROST_WOLF)
    await player.play("start_fight", monsters=["frost wolf"], surprised="foes")
    await player.play(
        "make_ruling",
        target="Brom",
        kind="damage",
        reason="The bite makes Brom shiver.",
        rule="frost wolf",
        dice="1d4",
        damage_type="cold",
    )
    assert [rule for rule, _ in Store(database).rulings()] == ["homebrew/frost-wolf"]


@pytest.mark.parametrize(
    "act", [{"attacks": [NIP]}, {"save_effects": [BREATH]}], ids=["attack", "save effect"]
)
async def test_a_list_of_wrong_damage_gets_a_short_answer(
    player: Player, act: dict[str, list[dict[str, Any]]]
) -> None:
    """Not a line for each wrong entry: a million of them held up the whole server."""
    await player.begin()
    ((field, (made,)),) = act.items()
    for damage in ([1] * 10_000, ["1d4 fire"] * 10_000):
        wrong = {field: [made | {"damage": damage}]}
        assert len(await player.denied("create_monster", **FROST_WOLF, **wrong)) < 1000


async def test_nobody_takes_the_form_of_a_homebrew_beast(player: Player) -> None:
    druid = {
        "name": "Ivy",
        "species": "human",
        "class_levels": {"druid": 2},
        "background": "sage",
        "score_method": "standard array",
        "ability_scores": {"str": 8, "dex": 14, "con": 13, "int": 10, "wis": 15, "cha": 12},
    }
    await player.begin(druid)
    await player.play("create_monster", **FROST_WOLF)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, surprised="foes")
    wild_shape = {"action": "use_feature", "feature": "wild shape", "form": "frost wolf"}
    assert "Choose an SRD Beast" in await player.denied("fight_action", **wild_shape)

    await player.play("end_fight")
    homebrew = {"choices": ["form:frost wolf"]}
    refused = await player.denied("add_character", replaces="Ivy", **druid | homebrew)
    assert "Choose an SRD Beast" in refused
    assert "Choose an SRD Beast" in await player.denied("level_up", character="Ivy", **homebrew)


async def test_save_effects_replace_the_legendary_ones_too(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(BROM)
    base = await player.play("find_monsters", query="adult black dragon")
    assert "- Cloud of Insects:" in base
    quiet = {"name": "Quiet Wyrm", "description": "Tired.", "based_on": "adult black dragon"}
    rend = {"name": "Rend", "damage": ["1d4 slashing"]}
    made = await player.play("create_monster", **quiet, attacks=[rend], save_effects=[])
    assert "Cloud of Insects" not in made
    assert "Acid Breath" not in made
    assert "- Frightful Presence:" in made
    await player.play("start_fight", monsters=["quiet wyrm"], surprised="foes")
    text = await player.play("fight_action", action="end_turn")
    assert "Quiet Wyrm 1 uses legendary action Frightful Presence" in text
    assert "cloud of insects" not in text.lower()


async def test_nothing_kept_names_an_action_that_is_gone(player: Player) -> None:
    await player.begin()
    mute = {
        "name": "Mute Wyrm",
        "description": "Silent.",
        "based_on": "adult red dragon",
        "attacks": [{"name": "Claw", "damage": ["1d8 slashing"]}],
    }
    reason = await player.denied("create_monster", **mute, without=["spellcasting"])
    assert "use Spellcasting, Rend, which you replaced or left out: " in reason
    assert "left out: Commanding Presence, Fiery Rays, Pounce. List them" in reason
    gone = ["Spellcasting", "Commanding Presence", "Fiery Rays", "Pounce"]
    made = await player.play("create_monster", **mute, without=gone)
    assert "Legendary actions" not in made
    assert "Rend" not in made
    same = mute | {"attacks": [{"name": "Rend", "damage": ["1d8 slashing"]}]}
    assert "- Pounce (storyteller):" in await player.play("create_monster", **same)
    # Its Bite has the form it needs in its name.
    vampire = mute | {"based_on": "vampire", "save_effects": []}
    assert "use Bite, Grave Strike, " in await player.denied("create_monster", **vampire)


async def test_a_swarm_regains_hit_points_only_without_its_trait(
    player: Player, dice: Dice
) -> None:
    dice(1)
    await player.begin(MIRA)
    bats = {"name": "Red Bats", "description": "Hungry.", "based_on": "swarm of bats"}
    healing = {"regeneration": 9, "hit_points": 200}
    reason = await player.denied("create_monster", **bats, **healing)
    assert "Swarm of Bats has the Swarm trait, so it never regains Hit Points" in reason
    await player.play("create_monster", **bats, **healing, without=["swarm"])
    await player.play("start_fight", monsters=["red bats"], distance_ft=60, surprised="foes")
    fireball = {"action": "cast_spell", "spell": "fireball", "targets": ["Red Bats 1"]}
    text = await player.play("fight_action", **fireball)
    text += await player.play("fight_action", action="end_turn")
    assert "Red Bats 1 heals 9 HP" in text


@pytest.mark.parametrize("name", ["Lobo Avó", "Lobo Avô", "霜狼", "हिम भेड़िया"])
async def test_names_in_any_language(player: Player, dice: Dice, name: str) -> None:
    dice(1)
    await player.begin(BROM)
    for other in ("Lobo Avo", "Lobo Avõ", "霜虎", "हिम भेड़ियो"):
        await player.play("create_monster", **FROST_WOLF | {"name": other})
    gelid = {"name": "Mordida Gélida", "damage": ["1d6 cold"], "times": 2}
    claw = {"name": "हिम पंजा", "damage": ["1d6 slashing"]}
    made = await player.play(
        "create_monster", **FROST_WOLF | {"name": name}, hit_points=80, attacks=[gelid, claw]
    )
    assert made.startswith(f"Made: {name} (monsters, ")
    assert "- Mordida Gélida: Melee Attack Roll" in made
    assert made == "Made: " + await player.play("find_monsters", query=name.upper())
    text = await player.play("start_fight", monsters=[name], distance_ft=5)  # it goes first
    assert text.count(f"{name} 1 attacks Brom") == 3
    text = await player.play(
        "fight_action", action="attack", targets=[f"{name} 1"], weapon="longsword"
    )
    assert f"Brom attacks {name} 1" in text
    await player.play("end_fight")
    assert f"Removed {name}" in await player.play("remove_creation", kind="monster", name=name)


async def test_the_longest_name_still_has_its_number_in_a_fight(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(BROM)
    assert "at most 60" in await player.denied("create_monster", **FROST_WOLF | {"name": "W" * 61})
    longest = "W" * 60
    await player.play("create_monster", **FROST_WOLF | {"name": longest})
    foes = [f"{longest} (homebrew)", longest]
    text = await player.play("start_fight", monsters=foes, distance_ft=5, surprised="foes")
    assert f"{longest} 1:" in text
    assert f"{longest} 2:" in text
    text = await player.play(
        "fight_action", action="attack", targets=[f"{longest} 2"], weapon="longsword"
    )
    assert f"Brom attacks {longest} 2" in text


async def test_a_name_never_ends_in_the_homebrew_mark(player: Player) -> None:
    await player.begin()
    twice = " (homebrew) (Homebrew)"
    reason = await player.denied("create_monster", **FROST_WOLF | {"name": f"Wolf{twice}"})
    assert "Wolf is an SRD monster already" in reason
    made = await player.play("create_monster", **FROST_WOLF | {"name": f"Pale Wolf{twice}"})
    assert made.startswith("Made: Pale Wolf (monsters, pale-wolf)")


async def test_the_sheet_tells_an_emanation_from_a_sphere(player: Player) -> None:
    await player.begin()
    burst = BREATH | {"name": "Burst", "shape": "emanation", "size_ft": 10}
    ball = BREATH | {"name": "Ball", "shape": "sphere", "size_ft": 10, "range_ft": 30}
    made = await player.play("create_monster", **FROST_WOLF, save_effects=[burst, ball])
    assert "DC 11, each creature in a 10-foot Emanation originating from it." in made
    assert "DC 11, each creature in a 10-foot-radius Sphere within 30 feet." in made


async def test_a_name_that_the_srd_has_since_got_can_be_given_up(
    player: Player, database: Path, dice: Dice
) -> None:
    dice(1)
    await player.begin(BROM)
    await player.play("create_monster", **FROST_WOLF, hit_points=44)
    with closing(sqlite3.connect(database, autocommit=True)) as db:
        # As a version whose SRD had no Werewolf saved it.
        db.execute(
            "UPDATE campaigns SET state = "
            "replace(replace(state, 'Frost Wolf', 'Werewolf'), 'frost-wolf', 'werewolf')"
        )
    for looked in ({"source": "homebrew"}, {"query": "werewolf"}):
        assert "HP 44" in await player.play("find_monsters", **looked)
    listed = await player.play("find_monsters", source="srd", creature_type="monstrosity", max_cr=3)
    assert "Werewolf" not in listed
    reason = await player.denied("create_monster", **FROST_WOLF | {"name": "Werewolf"})
    assert "The SRD has a Werewolf now" in reason
    assert "remove_creation" in reason
    await player.play("remove_creation", kind="monster", name="Werewolf")
    assert "Initiative +4 (14), HP 71" in await player.play("find_monsters", query="werewolf")
    reason = await player.denied("remove_creation", kind="monster", name="werewolf")
    assert reason.endswith("Werewolf is an SRD monster. Only homebrew can be removed.")


async def test_an_unknown_base_is_not_sent_back_to_create_monster(player: Player) -> None:
    await player.begin()
    reason = await player.denied("create_monster", **FROST_WOLF | {"based_on": "snow beast"})
    assert "comes from create_monster" not in reason


@pytest.mark.parametrize(
    ("choices", "reason"),
    [
        ({"name": "Dire Wolf"}, "an SRD monster already"),
        ({"name": "???"}, "letters"),
        ({"name": "\u0338 \u0338"}, "letters"),
        ({"based_on": "snow beast"}, "no monster called"),
        ({"based_on": "pale wolf"}, "homebrew itself"),
        ({"hit_points": 9999}, "700"),
        ({"armor_class": 40}, "25"),
        ({"speeds": {"walk": 400}}, "150"),
        ({"ability_scores": {"luck": 20}}, "no ability"),
        ({"ability_scores": {"strength": 50}}, "30"),
        ({"damage_immunities": ["sadness"]}, "no damage type"),
        ({"damage_immunities": ["fire"], "damage_resistances": ["fire"]}, "two damage lists"),
        ({"without": ["wings"]}, "It can go without: Pack Tactics"),
        ({"without": ["bite"]}, "in `attacks`"),
        ({"attacks": [BITE | {"damage": ["lots"]}]}, "such as 2d6 slashing"),
        ({"attacks": [BITE | {"damage": ["2d6+4 cold"]}]}, "adds the ability modifier"),
        ({"attacks": [BITE | {"damage": ["30d6 cold"]}]}, "at most 10 damage dice"),
        ({"attacks": [BITE | {"damage": ["9d6 cold"], "times": 3}]}, "24 damage dice in all"),
        # Beyond the reach of its Bite, all six attacks would be Spit.
        ({"attacks": [NIP | {"times": 5}, SPIT | {"damage": ["10d12 cold"]}]}, "24 damage dice"),
        ({"attacks": [BITE | {"times": 4}, BITE | {"name": "Claw", "times": 3}]}, "up to 6"),
        ({"attacks": [BITE, BITE]}, "Two of its actions"),
        ({"attacks": [BITE | {"name": "Claw or Bite"}]}, "Use plain words"),
        ({"attacks": [BITE | {"name": "Multiattack"}]}, "Rename one"),
        ({"save_effects": [BREATH | {"size_ft": None}]}, "a size_ft"),
        ({"save_effects": [BREATH | {"shape": "sphere"}]}, "a range_ft"),
        ({"save_effects": [BREATH | {"range_ft": 30}]}, "no range_ft"),
        ({"save_effects": [BREATH | {"name": "Bite"}]}, "Two of its actions"),
        ({"based_on": "adult brass dragon", "save_effects": []}, "every attack it makes"),
    ],
)
async def test_a_monster_that_makes_no_sense_is_refused(
    player: Player, choices: dict[str, Any], reason: str
) -> None:
    await player.begin()
    await player.play("create_monster", **FROST_WOLF | {"name": "Pale Wolf"})
    assert reason in await player.denied("create_monster", **FROST_WOLF | choices)
    assert "Frost Wolf" not in await player.play("get_campaign")
