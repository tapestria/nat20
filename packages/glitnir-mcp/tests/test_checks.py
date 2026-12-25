"""Checks and saving throws: whose numbers they use, and against what."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest

from glitnir_mcp import fights
from tests.conftest import BROM, MIRA, Player

Dice = Callable[[int], None]
SEEDS = range(200)

FENN: dict[str, Any] = {
    "name": "Fenn",
    "species": "halfling",
    "class_levels": {"rogue": 7},
    "subclass": "thief",
    "background": "criminal",
    "score_method": "standard array",
    "ability_scores": {"str": 8, "dex": 15, "con": 13, "int": 12, "wis": 14, "cha": 10},
    "equipment": ["leather armor", "dagger"],
    "choices": ["background:dexterity+2,constitution+1", "skill:perception"],
}

OSK: dict[str, Any] = {
    **MIRA,
    "name": "Osk",
    "class_levels": {"cleric": 1},
    "subclass": None,
    "ability_scores": {"str": 8, "dex": 10, "con": 14, "int": 12, "wis": 15, "cha": 13},
    "equipment": [],
    "spells": ["bless", "guidance"],
    "choices": ["background:wisdom+2,constitution+1"],
}


YSOLDE: dict[str, Any] = {
    **BROM,
    "name": "Ysolde",
    "class_levels": {"paladin": 6},
    "subclass": "devotion",
    "ability_scores": {"str": 15, "dex": 8, "con": 13, "int": 10, "wis": 12, "cha": 14},
    "equipment": ["longsword"],
    "choices": ["background:strength+2,constitution+1", "asi:paladin:4:charisma+2"],
    "spells": [],
}


async def check(player: Player, who: str | list[str], name: str, **rest: Any) -> str:
    return await player.play(
        "make_check", **{"character": who, "kind": "skill", "name": name, **rest}
    )


async def save(player: Player, who: str | list[str], name: str, **rest: Any) -> str:
    return await check(player, who, name, kind="saving_throw", **rest)


async def refused(player: Player, who: str | list[str], name: str, **rest: Any) -> str:
    return await player.denied(
        "make_check", **{"character": who, "kind": "skill", "name": name, **rest}
    )


def rolled(text: str, who: str) -> tuple[int, int, int]:
    """The total, the die and the modifier of the roll ``who`` made."""
    found = re.search(rf"^{who}, .*?: (-?\d+) \(d20 (\d+) ([+-]\d+)", text, re.M)
    assert found, text
    return int(found[1]), int(found[2]), int(found[3])


@pytest.mark.parametrize(
    ("who", "asked", "modifier"),
    [
        # The stat block's own number, twice the Proficiency Bonus included.
        ("goblin warrior", {"kind": "skill", "name": "stealth"}, 6),
        # A skill it has no bonus in: the ability modifier alone.
        ("ogre", {"kind": "skill", "name": "perception"}, -2),
        ("ogre", {"kind": "ability", "name": "strength"}, 4),
        ("cat", {"kind": "saving_throw", "name": "dexterity"}, 4),
        ("ogre", {"kind": "saving_throw", "name": "dexterity"}, -1),
        # A spy's Stealth is +6, of which +2 is Dexterity. Its Intelligence gives +1.
        ("spy", {"kind": "skill", "name": "stealth", "ability": "intelligence"}, 5),
    ],
)
async def test_a_monster_rolls_with_its_stat_block(
    player: Player, who: str, asked: dict[str, str], modifier: int
) -> None:
    await player.begin()
    text = await player.play("make_check", character=who, dc=12, **asked)
    total, die, added = rolled(text, who.title())
    assert added == modifier
    assert total == die + modifier
    assert ("success against DC 12" if total >= 12 else "failure against DC 12") in text


async def test_a_homebrew_monster_rolls_with_its_own_numbers(player: Player) -> None:
    await player.begin(MIRA)
    await player.play(
        "create_monster",
        name="Frost Wolf",
        description="White.",
        based_on="wolf",
        ability_scores={"wis": 16, "int": 18},
    )
    # A wolf's Perception is +5 with Wisdom 12.
    assert rolled(await check(player, "Frost Wolf", "perception", dc=10), "Frost Wolf")[2] == 7
    assert "Passive Perception: 17" in await check(player, "Mira", "stealth", against="frost wolf")
    assert "DC to influence: 18" in await check(player, "Mira", "deception", against="frost wolf")


async def test_a_skill_with_another_ability(player: Player) -> None:
    await player.begin(BROM)
    # A Soldier has Intimidation: +3 Proficiency Bonus, on Strength +3 instead of Charisma +0.
    text = await check(player, "Brom", "intimidation", ability="strength", dc=10)
    assert "Strength (Intimidation) check" in text
    assert rolled(text, "Brom")[2] == 6
    assert rolled(await check(player, "Brom", "intimidation", dc=10), "Brom")[2] == 3
    wrong = await refused(player, "Brom", "strength", kind="ability", ability="wisdom")
    assert "`ability` goes with a skill" in wrong


async def test_everyone_rolls_in_one_call(player: Player) -> None:
    await player.begin(BROM, MIRA)
    text = await check(player, ["Brom", "Mira", "Brom", "wolf", "wolf"], "perception", dc=12)
    lines = text.splitlines()
    assert [line.partition(",")[0] for line in lines[:4]] == ["Brom", "Mira", "Wolf 1", "Wolf 2"]
    assert len(lines) == 4


async def test_hiding_is_a_dc_15_check_and_its_total_the_dc_to_be_found(
    player: Player, dice: Dice
) -> None:
    await player.begin(MIRA)
    seen = set()
    for seed in SEEDS:
        dice(seed)
        text = await check(
            player, "Mira", "stealth", against=["ogre", "archmage", "adult-red-dragon"]
        )
        total = rolled(text, "Mira")[0]
        assert "Archmage, Passive Perception: 16 (10 +6)." in text
        if total < 15:
            assert "failure against DC 15: not hidden" in text
            seen.add("in the open")
            continue
        assert f"success against DC 15. The DC to find them is {total}" in text
        assert "Ogre's 8 does not find them" in text
        assert "Adult Red Dragon's 23 finds them" in text
        # A check that equals its DC succeeds, so a watcher's equal number finds.
        assert ("Archmage's 16 finds them" in text) == (total <= 16)
        seen.add("found" if total < 16 else "equal" if total == 16 else "missed")
        if len(seen) == 4:
            return
    pytest.fail(f"only {seen}")


async def test_looking_for_those_who_hide(player: Player, dice: Dice) -> None:
    await player.begin(BROM, MIRA)
    seen = set()
    for seed in SEEDS:
        dice(seed)
        text = await check(player, ["Brom", "Mira"], "perception", against="spy")
        hidden = rolled(text, "Spy")[0]
        assert text.count("(Stealth)") == 1
        if hidden < 15:
            assert text.count(f"Spy isn't hidden, as {hidden} is below DC 15") == 2
        for name in ("Brom", "Mira"):
            finds = rolled(text, name)[0] >= hidden
            if hidden >= 15:
                said = f"{'success' if finds else 'failure'} against DC {hidden} to find Spy"
                assert said in next(line for line in text.splitlines() if line.startswith(name))
            seen.add((hidden >= 15, finds))
        if len(seen) == 4:
            return
    pytest.fail(f"only {seen}")


async def test_an_edge_moves_a_passive_score_by_five(player: Player) -> None:
    await player.begin(MIRA)
    for edge, score in (("advantage", 14), ("disadvantage", 4)):
        text = await check(player, "Mira", "stealth", against="goblin warrior", against_edge=edge)
        assert f"Goblin Warrior, Passive Perception: {score} (10 -1" in text
    # The same score as on the sheet.
    sheet = re.search(r"Passive Perception: (\d+)", await player.play("get_campaign"))
    assert sheet
    text = await check(player, "spy", "stealth", against="Mira")
    assert f"Mira, Passive Perception: {sheet[1]} " in text
    text = await check(player, "Mira", "deception", against="spy", against_with="insight")
    assert rolled(text, "Spy")[2] == 4


async def test_influence_takes_15_or_the_monsters_intelligence(player: Player) -> None:
    await player.begin(BROM, MIRA)
    text = await check(player, "Mira", "persuasion", against="ogre")
    assert "Ogre, DC to influence: 15" in text
    assert (
        "success" if rolled(text, "Mira")[0] >= 15 else "failure"
    ) + " against Ogre's 15" in text
    assert "DC to influence: 20" in await check(player, "Mira", "deception", against="archmage")
    assert "is the player's choice" in await refused(player, "Mira", "persuasion", against="Brom")


async def test_the_dcs_a_creature_sets(player: Player) -> None:
    monk = {
        **BROM,
        "name": "Shan",
        "class_levels": {"monk": 1},
        "subclass": None,
        "background": "criminal",
        "equipment": [],
        "ability_scores": {"str": 10, "dex": 15, "con": 14, "int": 8, "wis": 13, "cha": 12},
        "choices": ["background:dexterity+2,constitution+1"],
    }
    await player.begin(MIRA, monk)
    text = await check(player, "Mira", "acrobatics", against="ogre", against_with="grapple")
    assert "Ogre, grapple and shove DC: 14 (8 +4 Strength +2 Proficiency Bonus)" in text
    # SRD 5.2 Martial Arts, Dexterous Attacks.
    text = await save(player, "ogre", "strength", against="Shan", against_with="shove")
    assert "Shan, grapple and shove DC: 13 (8 +3 Dexterity +2 Proficiency Bonus)" in text
    await player.play("change_inventory", character="Shan", gain={"leather armor": 1})
    await player.play("change_inventory", character="Shan", wear=["leather armor"])
    text = await save(player, "ogre", "strength", against="Shan", against_with="shove")
    assert "Shan, grapple and shove DC: 10 (8 +0 Strength +2 Proficiency Bonus)" in text
    text = await save(player, "Mira", "wisdom", against="archmage", against_with="spell")
    assert "Archmage, spell save DC: 17" in text
    # Magic Resistance counts against a spell, and is only mentioned otherwise.
    text = await save(player, "archmage", "wisdom", against="Mira", against_with="spell")
    assert "spell save DC 14" in await player.play("get_campaign")
    assert "Mira, spell save DC: 14" in text
    assert "from Magic Resistance" in text
    text = await save(player, "archmage", "wisdom", dc=14)
    assert "with Advantage" not in text
    assert "Not counted, as it depends: Archmage's Magic Resistance" in text
    assert "no spell save DC" in await refused(
        player, "Mira", "wisdom", kind="saving_throw", against="ogre", against_with="spell"
    )


async def test_two_creatures_roll_against_each_other(player: Player, dice: Dice) -> None:
    await player.begin(BROM)
    seen = set()
    for seed in SEEDS:
        dice(seed)
        text = await check(
            player, "Brom", "strength", kind="ability", against="ogre", against_with="strength"
        )
        theirs, ours = rolled(text, "Ogre")[0], rolled(text, "Brom")[0]
        assert f"{'success' if ours >= theirs else 'failure'} against Ogre's {theirs}." in text
        assert "SRD 5.2 has no opposed checks" in text
        assert "a tie is a success" in text
        seen.add((ours > theirs) - (ours < theirs))
        if len(seen) == 3:
            return
    pytest.fail(f"only {seen}")


async def test_what_a_call_must_say(player: Player) -> None:
    await player.begin(BROM)
    options = await refused(player, "Brom", "athletics", against="ogre")
    for option in ("grapple", "spell", "influence", "passive perception"):
        assert option in options
    assert options == await refused(
        player, "Brom", "athletics", against="ogre", against_with="luck"
    )
    assert "not both" in await refused(player, "Brom", "stealth", against="ogre", dc=12)
    assert "need `against`" in await refused(player, "Brom", "stealth", against_with="insight")
    assert "one passive score" in await refused(
        player, "Brom", "deception", against="ogre", against_with="passive insight"
    )
    unknown = await refused(player, "Zed", "stealth")
    assert "Characters: Brom" in unknown
    assert "tool proficiencies" in await refused(player, "Brom", "thieves' tools")


async def test_features_and_armor_count(player: Player, dice: Dice) -> None:
    gnome = {**MIRA, "name": "Pim", "species": "gnome-rock"}
    raider = {
        **BROM,
        "name": "Ulf",
        "class_levels": {"barbarian": 2},
        "subclass": None,
        "equipment": ["greataxe"],
        "choices": ["background:strength+2,constitution+1"],
    }
    clumsy = {**MIRA, "name": "Clank", "equipment": ["chain mail"]}
    paladin = {
        **BROM,
        "name": "Isa",
        "class_levels": {"paladin": 6},
        "subclass": "devotion",
        "choices": ["background:strength+2,constitution+1"],
    }
    await player.begin(BROM, gnome, raider, clumsy, paladin, FENN)
    athletics = await check(player, "Brom", "athletics", dc=10)
    assert re.search(r"with Advantage, \d+ and \d+, from Remarkable Athlete", athletics)
    assert "from Gnomish Cunning" in await save(player, "Pim", "charisma")
    assert "Advantage" not in (await save(player, "Pim", "strength")).splitlines()[0]
    assert "from Danger Sense" in await save(player, "Ulf", "dexterity")
    untrained = await save(player, "Clank", "dexterity")
    assert "with Disadvantage" in untrained
    assert "chain-mail without training" in untrained
    assert "from their armor" in await check(player, "Brom", "stealth")
    # Wisdom 12 and proficiency, and SRD 5.2 Aura of Protection's minimum of +1.
    assert rolled(await save(player, "Isa", "wisdom"), "Isa")[2] == 1 + 3 + 1
    # Reliable Talent is for the skills Fenn is proficient in, and Religion is none of them.
    dice(3)
    low = [await check(player, "Fenn", "religion") for _ in range(40)]
    assert any(rolled(text, "Fenn")[1] < 10 for text in low)
    seen = set()
    for seed in SEEDS:
        dice(seed)
        text = await check(player, "Fenn", "stealth")
        assert rolled(text, "Fenn")[1] >= 10
        seen |= {why for why in ("Luck rerolled a 1", "Reliable Talent makes") if why in text}
        if len(seen) == 2:
            return
    pytest.fail(f"only {seen}")


async def test_indomitable_might(player: Player, dice: Dice) -> None:
    raider = {
        **BROM,
        "class_levels": {"barbarian": 18},
        "subclass": None,
        "equipment": [],
        "choices": ["background:strength+2,constitution+1"],
    }
    await player.begin(raider)
    totals = set()
    for seed in range(40):
        dice(seed)
        total, die, added = rolled(await check(player, "Brom", "strength", kind="ability"), "Brom")
        assert total == max(die + added, 17)
        totals.add(total)
    assert min(totals) == 17


async def test_a_trait_that_depends_is_told(player: Player) -> None:
    await player.begin(MIRA)
    told = "Not counted, as it depends: Kobold Warrior's Sunlight Sensitivity. While in sunlight"
    assert told in await check(player, "kobold warrior", "stealth", dc=10)
    assert told in await check(player, "Mira", "stealth", against="kobold warrior")
    # It says nothing of saving throws.
    assert told not in await save(player, "kobold warrior", "dexterity", dc=10)


async def test_at_0_hit_points_there_is_nothing_to_try(player: Player) -> None:
    await player.begin(MIRA)
    await player.play("change_hp", character="Mira", kind="damage", amount="32")
    assert "can't act" in await refused(player, "Mira", "arcana", dc=5)
    text = await save(player, "Mira", "dexterity", dc=5)
    assert "fails without a roll (Unconscious), failure against DC 5" in text
    assert rolled(await save(player, "Mira", "wisdom", dc=5), "Mira")
    assert "notices nothing" in await refused(player, "spy", "stealth", against="Mira")


async def test_one_who_is_out_does_not_stop_the_others(player: Player) -> None:
    await player.begin(BROM, MIRA, FENN)
    await player.play("change_hp", character="Mira", kind="damage", amount="32")
    await player.play("change_hp", character="Fenn", kind="damage", amount="200")
    text = await check(player, ["Brom", "Mira", "Fenn"], "perception", dc=10)
    assert rolled(text, "Brom")
    assert "Mira has 0 HP, is Unconscious and can't act" in text
    assert "Fenn is dead." in text
    text = await check(player, "spy", "stealth", against=["Brom", "Mira", "Fenn"])
    assert rolled(text, "Spy")
    assert "Brom, Passive Perception: 11" in text
    assert "Mira is Unconscious and notices nothing." in text
    assert "Fenn is dead." in await refused(player, "Fenn", "wisdom", kind="saving_throw")


async def test_expertise_and_jack_of_all_trades(player: Player) -> None:
    bard = {
        **MIRA,
        "name": "Lute",
        "class_levels": {"bard": 3},
        "subclass": "lore",
        "ability_scores": {"str": 8, "dex": 14, "con": 13, "int": 10, "wis": 12, "cha": 15},
        "background": "acolyte",
        "equipment": [],
        "spells": [],
        "choices": [
            "background:charisma+2,wisdom+1",
            "skill:deception",
            "skill:persuasion",
            "expertise:persuasion",
        ],
    }
    await player.begin(bard)
    # Charisma 17 is +3. A Proficiency Bonus of 2 counts twice, once, or half.
    assert rolled(await check(player, "Lute", "persuasion"), "Lute")[2] == 3 + 4
    assert rolled(await check(player, "Lute", "deception"), "Lute")[2] == 3 + 2
    assert rolled(await check(player, "Lute", "intimidation"), "Lute")[2] == 3 + 1


async def test_magic_items_count_once_attuned(player: Player) -> None:
    worn = ["cloak of elvenkind", "stone of good luck (luckstone)", "gloves of thievery"]
    rogue = {**FENN, "equipment": ["dagger", *worn]}
    keen = {**MIRA, "equipment": ["quarterstaff", "sentinel shield", "mantle of spell resistance"]}
    await player.begin(rogue, keen)
    # Dexterity 17 and proficiency: +3 and +3.
    assert "Advantage" not in (await check(player, "Fenn", "stealth")).splitlines()[0]
    await player.play("change_inventory", character="Fenn", attuned_items=worn[:2])
    await player.play(
        "change_inventory", character="Mira", attuned_items=["mantle of spell resistance"]
    )
    text = await check(player, "Fenn", "stealth", against="guard")
    assert "from Cloak of Elvenkind" in text
    assert "Cloak" not in await check(player, "Fenn", "perception")
    assert "Guard, Passive Perception: 7 (10 +2 -5 for Disadvantage, Fenn's Cloak" in text
    assert "Not counted" not in text
    seeking = await check(player, "guard", "perception", against="Fenn")
    assert re.search(r"Guard, .* with Disadvantage, .* from Fenn's Cloak of Elvenkind", seeking)
    both = await check(player, ["Fenn", "spy"], "stealth", against="guard")
    assert "Guard, Passive Perception: 12" in both
    assert "the others have Disadvantage to perceive Fenn" in both
    hand = await check(player, "Fenn", "sleight of hand")
    assert "counting Stone of Good Luck (Luckstone) and Gloves of Thievery" in hand
    assert rolled(hand, "Fenn")[2] >= 3 + 1 + 5
    # The sheet and the check agree, with a bonus and with Advantage.
    sheet = re.findall(r"Passive Perception: (\d+)", await player.play("get_campaign"))
    for name, score in zip(("Fenn", "Mira"), sheet, strict=True):
        text = await check(player, "spy", "stealth", against=name)
        assert f"{name}, Passive Perception: {score} " in text
    assert "5 for Advantage, Sentinel Shield" in text
    spell = await save(player, "Mira", "wisdom", against="archmage", against_with="spell")
    assert "from Mantle of Spell Resistance" in spell
    trap = await save(player, "Mira", "dexterity", dc=12)
    assert "Not counted, as it depends: Mira's Mantle of Spell Resistance. You have Adv" in trap


async def test_an_item_that_depends_is_told(player: Player) -> None:
    worn = ["eyes of the eagle", "gloves of swimming and climbing"]
    await player.begin({**MIRA, "equipment": worn, "attuned_items": worn[1:]})
    text = await check(player, "Mira", "perception", dc=10)
    assert "Mira's Eyes of the Eagle. While wearing them, you have Advantage" in text
    text = await check(player, "Mira", "athletics", dc=10)
    assert "you gain a +5 bonus to Strength (Athletics) checks made to climb or swim" in text
    assert "Not counted" not in await check(player, "Mira", "arcana", dc=10)


async def test_only_what_bears_on_the_roll_is_told(player: Player) -> None:
    raider = {
        **BROM,
        "name": "Ulf",
        "class_levels": {"barbarian": 13},
        "subclass": None,
        "equipment": [],
        "choices": [],
    }
    await player.begin(MIRA, raider)
    assert "Fey Ancestry" in await save(player, "Mira", "wisdom", dc=10)
    assert "Fey Ancestry" not in await save(player, "Mira", "dexterity", dc=10)
    assert "Brutal Strike" not in await save(player, "Ulf", "wisdom", dc=10)


async def test_breaking_a_hold(player: Player) -> None:
    goliath = {**BROM, "name": "Kai", "species": "goliath"}
    await player.begin(BROM, goliath)
    # Its Tentacle's own escape DC, and the DC of its Unarmed Strike.
    held = await check(player, "Kai", "acrobatics", against="kraken", against_with="escape")
    assert "Kraken, escape DC: 20 (10 +10 Strength (Athletics), for its Tentacle)" in held
    assert "from Powerful Build" in held
    assert "Not counted" not in held
    assert "escape DC 20" in await player.call("get_srd_entry", name="kraken")
    seized = await save(player, "Brom", "strength", against="kraken", against_with="grapple")
    assert "Kraken, grapple and shove DC: 25 (8 +10 Strength +7 Proficiency Bonus)" in seized


async def test_an_aura_of_protection_is_told_to_the_others(player: Player) -> None:
    await player.begin(BROM, YSOLDE)
    # Charisma 16: +3.
    told = "Ysolde's Aura of Protection adds +3 to the saving throws of allies within 10 feet"
    text = await save(player, ["Brom", "Ysolde"], "wisdom", dc=12)
    assert text.count(told) == 1
    assert rolled(text, "Ysolde")[2] == 1 + 3 + 3
    assert told not in await save(player, "Ysolde", "wisdom", dc=12)
    assert told not in await save(player, "ogre", "wisdom", dc=12)
    assert told not in await check(player, "Brom", "wisdom", kind="ability", dc=12)


async def test_a_check_with_yourself_and_a_misspelled_hero(player: Player) -> None:
    await player.begin(BROM)
    both = await refused(player, "Brom", "athletics", against="Brom", against_with="athletics")
    assert "both sides" in both
    assert "Did you mean Brom?" in await refused(player, "Bromm", "athletics", dc=10)


async def test_a_caster_with_several_spell_save_dcs(player: Player) -> None:
    initiate = "magic-initiate:wizard:wis:light,ray-of-frost:shield"
    await player.begin({**MIRA, "choices": [*MIRA["choices"], initiate]})
    against = {"kind": "saving_throw", "against": "Mira", "against_with": "spell"}
    text = await refused(player, "ogre", "wisdom", **against)
    assert "more than one spell save DC: 14 with Intelligence, 12 with Wisdom" in text


# ── during a fight ───────────────────────────────────────────────────────────


async def condition(player: Player, target: str, name: str) -> None:
    await player.play(
        "make_ruling",
        target=target,
        kind="condition",
        condition=name,
        reason="The story brought this about.",
    )


async def test_a_fights_conditions_count(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM, MIRA)
    await player.play("start_fight", monsters=["ogre", "cat"], characters=["Mira"])
    await condition(player, "Mira", "poisoned")
    await condition(player, "Ogre 1", "poisoned")
    text = await check(player, "Mira", "arcana", dc=12)
    assert re.search(r"with Disadvantage, \d+ and \d+, from Poisoned", text)
    text = await check(player, "Mira", "arcana", dc=12, advantage=True)
    assert "cancel out, from Poisoned" in text
    # Poisoned says nothing of saving throws.
    assert "Disadvantage" not in await save(player, "Mira", "wisdom", dc=12)
    # Someone who stayed out of the fight, against someone in it.
    text = await check(player, "Brom", "stealth", against="ogre")
    assert "Ogre 1, Passive Perception: 3 (10 -2 -5 for Disadvantage, Poisoned)" in text
    await condition(player, "Mira", "blinded")
    assert "a check that needs sight fails" in await check(player, "Mira", "perception", dc=12)
    await condition(player, "Cat 2", "stunned")
    text = await save(player, "Cat 2", "strength", dc=5)
    assert "fails without a roll (Stunned)" in text
    assert "Cat 2 is Stunned and can't act" in await refused(player, "cat", "arcana")


async def test_fear_and_bonds_count(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"])
    await condition(player, "Brom", "frightened")
    assert "from Frightened" in await check(player, "Brom", "insight", dc=10)
    await condition(player, "Brom", "restrained")
    text = await save(player, "Brom", "dexterity", dc=10)
    assert "from Restrained" in text


async def test_the_spells_of_a_fight_count(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(OSK)
    await player.play("start_fight", monsters=["rat"], distance_ft=60)
    await player.play("fight_action", action="cast_spell", spell="bless", targets=["Osk"])
    text = await save(player, "Osk", "wisdom", dc=10)
    found = re.search(r": (\d+) \(d20 (\d+) \+5 \+([1-4]) from Bless", text)
    assert found, text
    assert int(found[1]) == int(found[2]) + 5 + int(found[3])
    assert "Bless" not in await check(player, "Osk", "wisdom", kind="ability", dc=10)


async def test_guidance_helps_its_skill_alone(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(OSK)
    await player.play("start_fight", monsters=["rat"], distance_ft=60)
    await player.play(
        "fight_action", action="cast_spell", spell="guidance", targets=["Osk"], option="Perception"
    )
    text = await check(player, "Osk", "perception", dc=10)
    assert re.search(r"d20 \d+ \+3 \+[1-4] from Perception Guidance", text), text
    assert "Guidance" not in await check(player, "Osk", "insight", dc=10)


async def test_a_hex_hinders_its_ability_alone(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(
        {**MIRA, "class_levels": {"warlock": 5}, "subclass": None, "spells": ["hex"]}
    )
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    await player.play(
        "fight_action", action="cast_spell", spell="hex", targets=["Ogre"], option="Wisdom"
    )
    assert "from Hexed Wisdom" in await check(player, "ogre", "perception", dc=10)
    assert "Disadvantage" not in await check(player, "ogre", "athletics", dc=10)


async def test_a_charmed_creature_is_easier_to_talk_to(player: Player, dice: Dice) -> None:
    await player.begin({**MIRA, "spells": ["charm-person"]}, BROM)
    for seed in SEEDS:
        dice(seed)
        await player.play("start_fight", monsters=["spy"], distance_ft=60)
        cast = await player.client.call_tool(
            "fight_action",
            {
                "campaign": player.code,
                "action": "cast_spell",
                "spell": "charm-person",
                "targets": ["spy"],
            },
        )
        if "Spy 1 is now charmed" in cast.content[0].text:
            break
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    text = await check(player, "Mira", "persuasion", against="spy")
    assert "from Spy 1 being Charmed" in text
    assert "Charmed" not in await check(player, "Brom", "persuasion", against="spy")
    both = await check(
        player, "Mira", "persuasion", against=["spy", "Brom"], against_with="insight"
    )
    assert "Mira has Advantage against Spy 1, whom they Charmed" in both
    assert "Charmed" not in await check(player, "Mira", "arcana", against="spy", against_with="wis")


async def test_a_rage_counts(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(
        {
            **BROM,
            "class_levels": {"barbarian": 1},
            "subclass": None,
            "equipment": ["greataxe"],
            "choices": [],
        }
    )
    text = await check(player, "Brom", "strength", kind="ability", dc=10)
    assert "Not counted, as it depends: Brom's Rage" in text
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    await player.play("fight_action", action="use_feature", feature="rage")
    text = await check(player, "Brom", "strength", kind="ability", dc=10)
    assert "with Advantage" in text
    assert "from Rage" in text
    assert "Not counted" not in text


async def test_a_wild_shape_rolls_with_the_better_number(player: Player, dice: Dice) -> None:
    dice(3)
    druid = {
        **MIRA,
        "name": "Oak",
        "class_levels": {"druid": 2},
        "subclass": None,
        "ability_scores": {"str": 8, "dex": 10, "con": 13, "int": 12, "wis": 15, "cha": 14},
        "background": "sage",
        "equipment": [],
        "spells": [],
        "choices": ["background:wisdom+2,constitution+1", "form:wolf"],
    }
    await player.begin(druid)
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    assert rolled(await check(player, "Oak", "athletics"), "Oak")[2] == -1
    await player.play("fight_action", action="use_feature", feature="wild-shape", form="wolf")
    # The wolf's Strength of 14 and its Stealth stand in for the druid's.
    assert rolled(await check(player, "Oak", "athletics"), "Oak")[2] == 2
    # The wolf's Perception is +5, and the druid's own Wisdom +3.
    assert rolled(await check(player, "Oak", "perception"), "Oak")[2] == 5
    # A Sage knows Arcana as a wolf too: Intelligence +1, Proficiency Bonus +2.
    assert rolled(await check(player, "Oak", "arcana"), "Oak")[2] == 3


async def test_what_a_fight_rolls_itself_is_sent_there(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM, MIRA)
    await player.play("start_fight", monsters=["ogre", "ogre"], characters=["Mira"])
    assert "fight_action hide" in await refused(player, "Mira", "stealth", against="ogre 1")
    assert "give that as `dc`" in await refused(player, "Brom", "perception", against="Mira")
    assert "escape_grapple" in await refused(
        player, "Mira", "athletics", against="ogre 1", against_with="grapple"
    )
    assert "Ogre 1, Ogre 2" in await refused(player, "ogre", "perception", dc=10)


async def test_an_action_of_the_turn_is_named_and_not_spent(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(MIRA, BROM)
    text = await player.play("start_fight", monsters=["ogre"])
    now, waits = ("Mira", "Brom") if "Mira's turn" in text else ("Brom", "Mira")
    before = await player.play("get_campaign")
    text = await check(player, now, "perception", dc=10)
    assert "this check is the Search action" in text
    assert "call fight_action end_turn" in text
    text = await check(player, waits, "history", dc=10)
    assert f"the Study action. It is {now}'s turn: count the roll of {waits} only if" in text
    text = await check(player, [waits, now], "perception", dc=10)
    assert f"count the roll of {waits} only if" in text
    assert f"It takes {now}'s action" in text
    # An ability check that is nobody's action, and a monster's, need no such word.
    assert "action" not in await check(player, now, "strength", kind="ability", dc=10)
    assert "action" not in await check(player, "ogre", "perception", dc=10)
    assert await player.play("get_campaign") == before


async def test_a_name_means_the_same_creature_in_a_fight(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM | {"class_levels": {"fighter": 17}})
    await player.play("start_fight", monsters=["dire wolf", "archmage", "hobgoblin warrior"])
    # The SRD's own Wolf and Goblin Warrior, neither a part of a word nor of a name.
    for name in ("Wolf", "Mage", "Goblin Warrior"):
        text = await check(player, name, "perception", dc=10)
        assert rolled(text, name)
        assert f"{name} isn't in the fight" in text
    for name, whole in (("archmage", "Archmage 2"), ("dire", "Dire Wolf 1")):
        assert rolled(await check(player, name, "perception", dc=10), whole)


async def test_the_dead_make_room_for_another_of_their_kind(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["commoner", "ogre"], distance_ft=60)
    await player.play(
        "make_ruling",
        target="Commoner 1",
        kind="damage",
        dice="10d12",
        damage_type="bludgeoning",
        reason="The ceiling comes down on them.",
    )
    assert "Commoner 1 is dead" in await refused(player, "Commoner 1", "perception", dc=10)
    assert rolled(await check(player, "commoner", "perception", dc=10), "Commoner")


async def test_a_summon_that_left_is_gone(player: Player, dice: Dice) -> None:
    dice(5)
    wizard = {**MIRA, "class_levels": {"wizard": 17}, "spells": ["summon-dragon"]}
    await player.begin(wizard)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    text = await player.play("fight_action", action="cast_spell", spell="summon-dragon")
    assert "Draconic Spirit" in text
    here = await check(player, "draconic spirit", "perception")
    assert "It takes Draconic Spirit's action" in here
    await player.play("fight_action", action="end_turn")
    text = await player.play("fight_action", action="drop_concentration")
    assert "Draconic Spirit leaves the fight" in text
    # What is left is the SRD's entry, as for any creature outside the fight.
    gone = await check(player, "draconic spirit", "perception")
    assert rolled(gone, "Draconic Spirit")
    assert "In a fight" not in gone
    text = await check(player, "ogre", "stealth", against="draconic spirit")
    assert "Draconic Spirit, Passive Perception" in text


async def test_a_monster_hides_by_a_check(player: Player, dice: Dice) -> None:
    await player.begin(BROM)
    dice(3)
    await player.play("start_fight", monsters=["spy"])
    text = await check(player, "spy", "stealth", against="Brom")
    assert "Brom, Passive Perception: 11" in text
    assert "make_ruling gives it the invisible condition" in text
    assert rolled(await check(player, "Brom", "perception", against="spy"), "Spy 1")


async def test_a_broken_record_stops_only_those_in_the_fight(
    player: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    await player.begin(BROM, MIRA)
    await player.play("start_fight", monsters=["ogre"], characters=["Mira"])
    monkeypatch.setattr(fights, "rules_version", lambda: "newer")
    assert rolled(await check(player, "Brom", "athletics", dc=10), "Brom")
    assert "Close it with end_fight" in await refused(player, "Mira", "arcana", dc=10)


async def test_an_aura_of_protection_reaches_10_feet(player: Player, dice: Dice) -> None:
    ring = {"equipment": ["ring of protection"], "attuned_items": ["ring of protection"]}
    await player.begin({**BROM, **ring}, YSOLDE)
    dice(3)
    text = await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    # Wisdom 12, a Ring of Protection counted once, and Charisma 16 from the paladin.
    text = await save(player, ["Brom", "Ysolde", "ogre"], "wisdom", dc=12)
    assert rolled(text, "Brom")[2] == 1 + 1 + 3
    assert "counting Ring of Protection and Ysolde's Aura of Protection" in text
    assert rolled(text, "Ysolde")[2] == 1 + 3 + 3
    assert rolled(text, "Ogre 1")[2] == -2
    await condition(player, "Ysolde", "incapacitated")
    text = await save(player, ["Brom", "Ysolde"], "wisdom", dc=12)
    assert rolled(text, "Brom")[2] == 1 + 1
    assert rolled(text, "Ysolde")[2] == 1 + 3


async def test_a_dodge_helps_dexterity_saves(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM, MIRA)
    text = await player.play("start_fight", monsters=["rat"], distance_ft=60)
    dodger = "Mira" if "Mira's turn" in text else "Brom"
    await player.play("fight_action", action="dodge")
    assert "from Dodge" in await save(player, dodger, "dexterity", dc=10)
    assert "Dodge" not in await save(player, dodger, "wisdom", dc=10)


async def test_polymorph_leaves_only_the_beasts_numbers(player: Player, dice: Dice) -> None:
    wizard = {
        **MIRA,
        "class_levels": {"wizard": 7},
        "spells": ["polymorph"],
    }
    await player.begin(wizard)
    assert rolled(await check(player, "Mira", "arcana"), "Mira")[2] == 3 + 3
    for seed in SEEDS:
        dice(seed)
        await player.play("start_fight", monsters=["rat"], distance_ft=60)
        text = await player.play(
            "fight_action", action="cast_spell", spell="polymorph", targets=["Mira"], form="wolf"
        )
        if "DC 14 (Polymorph), fails" in text:
            break
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    # A Wolf has Intelligence 3 and no Arcana, and Perception +5.
    assert rolled(await check(player, "Mira", "arcana"), "Mira")[2] == -4
    assert rolled(await check(player, "Mira", "perception"), "Mira")[2] == 5


@pytest.mark.parametrize("dice", ["4d6kh3 4d6kh3", "1d6 1d6", "2d6\n3"])
async def test_several_rolls_in_one_are_not_run_together(player: Player, dice: str) -> None:
    text = await player.refused("roll_dice", dice=dice)
    assert "is several rolls. Make one call for each." in text
