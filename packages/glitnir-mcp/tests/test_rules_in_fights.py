"""Rules of a fight that a player at the table would check: who takes less, whom a spell
reaches, and what it needs first."""

from __future__ import annotations

import re
from typing import Any

import pytest

from tests.conftest import BROM, MIRA, Player
from tests.test_items import EMBERFANG
from tests.test_told_in_a_fight import Dice, cast, caster, no_cast, slots, turn_of

PALADIN: dict[str, Any] = {
    **BROM,
    "name": "Ana",
    "class_levels": {"paladin": 5},
    "subclass": "devotion",
    "equipment": ["longsword", "chain mail"],
    "ability_scores": {"str": 15, "dex": 10, "con": 13, "int": 8, "wis": 12, "cha": 14},
}
SHRIEKER = "shrieker fungus"  # It hurts nobody.


async def begin(player: Player, *spells: str, level: int = 17, foes: Any = (SHRIEKER,)) -> None:
    """Mira's turn, beside Brom, in a fight with ``foes`` 60 ft away."""
    await player.begin(BROM, caster(*spells, class_levels={"wizard": level}))
    await player.play("start_fight", monsters=list(foes), distance_ft=60)
    await turn_of(player, "Mira")


# ── who takes less ───────────────────────────────────────────────────────────


async def test_a_magic_weapon_does_not_get_past_a_resistance(player: Player, dice: Dice) -> None:
    """SRD 5.2 Swarm of Bats: "Resistances Bludgeoning, Piercing, Slashing"."""
    await player.begin(BROM)
    await player.play("create_item", **EMBERFANG)
    await player.play("change_inventory", character="Brom", gain={"emberfang": 1})
    for seed in range(1, 20):
        dice(seed)
        await player.play("start_fight", monsters=["swarm of bats"], distance_ft=5)
        await turn_of(player, "Brom")
        text = await player.play(
            "fight_action", action="attack", weapon="emberfang", targets=["bats"]
        )
        if hit := re.search(r"takes \d+ slashing damage(.*)", text):
            assert hit[1].startswith(" (Resistance)")
            return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("Brom never hit")


async def test_a_spell_does_not_get_past_a_resistance(player: Player) -> None:
    """SRD 5.2 Treant: "Resistances Bludgeoning, Piercing"."""
    await begin(player, "insect-plague", foes=["treant"])
    text = await cast(player, "insect-plague", "treant")
    assert re.search(r"takes \d+ piercing damage \(Resistance", text)


# ── spells on several ────────────────────────────────────────────────────────


@pytest.mark.parametrize("spell", ["aid", "fly", "water-breathing", "beacon-of-hope", "seeming"])
async def test_a_spell_on_several_reaches_everyone_named(player: Player, spell: str) -> None:
    await begin(player, spell)
    text = await cast(player, spell, "Brom", "Mira", slot_level=5)
    for name in ("Brom", "Mira"):
        assert re.search(rf"takes effect on .*{name}", text), text


async def test_a_spell_on_one_more_needs_a_higher_slot(player: Player) -> None:
    await begin(player, "jump")
    text = await no_cast(player, "jump", "Brom", "Mira")
    assert "Jump affects 1 creature here" in text
    assert "or cast it with `slot_level` 2" in text
    text = await cast(player, "jump", "Brom", "Mira", slot_level=2)
    assert re.search(r"takes effect on .*Brom", text)


async def test_nobody_is_blessed_twice(player: Player) -> None:
    await begin(player, "aid")
    before = await slots(player)
    text = await no_cast(player, "aid", "Brom", "Brom")
    assert "Aid affects each creature once" in text
    assert await slots(player) == before


async def test_chain_lightning_says_how_far_it_leaps(player: Player) -> None:
    await begin(player, "chain-lightning")
    text = await no_cast(player, "chain-lightning", "shrieker", "Brom")
    assert "up to 30 ft from Shrieker Fungus 1" in text
    assert "is 60 ft away" in text


# ── what a spell needs first ─────────────────────────────────────────────────


async def test_a_smite_goes_with_a_hit(player: Player, dice: Dice) -> None:
    await player.begin(PALADIN)
    for seed in range(1, 40):
        dice(seed)
        await player.play("start_fight", monsters=["ogre"], distance_ft=5)
        await turn_of(player, "Ana")
        text = await no_cast(player, "divine-smite", "ogre")
        assert "attack with a Melee weapon or an Unarmed Strike first" in text
        assert "nothing was spent" in text
        text = await player.play(
            "fight_action", action="attack", weapon="longsword", targets=["ogre"]
        )
        if ", hits." in text:
            text = await cast(player, "divine-smite", "ogre")
            assert re.search(r"takes \d+ radiant damage", text)
            return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("Ana never hit")


@pytest.mark.parametrize("second_hits", [True, False])
async def test_a_smite_goes_with_the_hit_before_a_cleave(
    player: Player, dice: Dice, second_hits: bool
) -> None:
    """SRD 5.2 Cleave: "If you hit a creature with a melee attack roll using this weapon, you can
    make a melee attack roll with the weapon against a second creature". Divine Smite: "which
    you take immediately after hitting a target"."""
    ana = PALADIN | {"class_levels": {"paladin": 4}}  # with one attack, a miss may end her turn
    ana |= {"equipment": ["greataxe", "chain mail"], "choices": ["mastery:greataxe"]}
    wanted = [("Ogre 1", "hits"), ("Ogre 2", "hits" if second_hits else "misses")]
    for seed in range(1, 60):
        dice(seed)
        await player.begin(ana)
        await player.play("start_fight", monsters=["ogre", "ogre"], distance_ft=5)
        await turn_of(player, "Ana")
        text = await player.play(
            "fight_action", action="attack", weapon="greataxe", targets=["Ogre 1"]
        )
        if re.findall(r"Ana attacks (Ogre \d): .*?(hits|misses)", text) == wanted:
            text = await cast(player, "divine-smite", "Ogre 1")
            assert re.search(r"Ogre 1 takes \d+ radiant damage", text)
            return
    pytest.fail("no Cleave")


@pytest.mark.parametrize("spell", ["mirror-image", "blink", "antilife-shell", "blur"])
async def test_a_spell_on_oneself_takes_nobody_else(player: Player, spell: str) -> None:
    await begin(player, spell)
    before = await slots(player)
    assert "on themself only" in await no_cast(player, spell, "Brom")
    assert await slots(player) == before
    assert "Mira casts" in await cast(player, spell)


async def test_spirit_guardians_reach_15_feet(player: Player) -> None:
    await begin(player, "spirit-guardians")
    text = await no_cast(player, "spirit-guardians", "shrieker")
    assert "out of range" in text and "is 60 ft away" in text


async def test_a_wall_is_no_distance(player: Player) -> None:
    """The dungeon's far chamber is within a Fire Bolt's range, and out of its sight."""
    await player.begin(BROM, caster("fire-bolt"))
    await player.play("start_fight", monsters=[SHRIEKER], map="dungeon-rooms")
    await turn_of(player, "Mira")
    text = await no_cast(player, "fire-bolt", "shrieker")
    assert "no clear line to it" in text and "out of range" not in text
    assert "Behind a wall" in text


@pytest.mark.parametrize(
    ("spell", "still"),
    [
        ("moonbeam", "its area on later turns"),
        ("cloudkill", "its area on later turns"),
        ("flaming-sphere", "what stays there"),
        ("guardian-of-faith", "what stays there"),
        ("flame-blade", "using it again"),
        ("vampiric-touch", "using it again"),
    ],
)
async def test_a_lasting_spell_says_what_is_left_to_tell(
    player: Player, spell: str, still: str
) -> None:
    await player.begin(BROM, caster(spell, class_levels={"wizard": 17}))
    await player.play("start_fight", monsters=[SHRIEKER], distance_ft=5)
    await turn_of(player, "Mira")
    text = await cast(player, spell, "shrieker")
    assert text.count(still) == 1, text


# ── the dying ────────────────────────────────────────────────────────────────


async def dying(player: Player, dice: Dice) -> None:
    """Brom at 0 Hit Points and dying next to Mira, on her turn."""
    mira = caster("spare-the-dying", equipment=["dagger", "healer's kit"])
    await player.begin(BROM | {"class_levels": {"fighter": 1}, "subclass": None}, mira)
    for seed in range(1, 80):
        dice(seed)
        text = await player.play("start_fight", monsters=["ogre"], distance_ft=5)
        while "The fight is over" not in text:
            if re.search(r"Brom: 0/\d+ HP, dying", text) and "Mira's turn: has action" in text:
                return
            text = await player.play("fight_action", action="end_turn")
        for name in ("Brom", "Mira"):
            await player.client.call_tool(
                "make_ruling",
                {"campaign": player.code, "kind": "revive", "character": name, "reason": "Again."},
            )
            await player.play("change_hp", character=name, kind="healing", amount="99")
        await player.play("take_rest", kind="long")
    pytest.fail("Brom never fell")


@pytest.mark.parametrize(
    "act",
    [
        {"action": "cast_spell", "spell": "spare-the-dying"},
        {"action": "use_item", "item": "healer's kit"},
    ],
)
async def test_the_dying_can_be_stabilized(player: Player, dice: Dice, act: dict[str, str]) -> None:
    await dying(player, dice)
    refused = await player.denied("fight_action", **act, targets=["ogre"])
    assert "for a character at 0 HP who is neither dead nor stable" in refused
    text = await player.play("fight_action", **act, targets=["Brom"])
    assert "Brom is stable." in text
    assert re.search(r"Brom: 0/\d+ HP, stable", text)


async def test_help_can_stabilize(player: Player, dice: Dice) -> None:
    await dying(player, dice)
    text = await player.play("fight_action", action="help", targets=["Brom"])
    [(rolled, done)] = re.findall(r"\(medicine\) check: rolls (\d+), (succeeds|fails)", text)
    assert (done == "succeeds") == (int(rolled) >= 10) == ("Brom is stable." in text)


# ── what the story says ──────────────────────────────────────────────────────


async def test_the_reply_says_when_every_foe_is_fleeing(player: Player, dice: Dice) -> None:
    await player.begin(BROM | {"class_levels": {"fighter": 11}}, MIRA)
    strike = {"action": "attack", "weapon": "longsword", "targets": ["Ogre 1"]}
    for seed in range(1, 40):
        dice(seed)
        text = await player.play("start_fight", monsters=["ogre"], distance_ft=5)
        while "The fight is over" not in text:
            if "fleeing" in text:
                assert re.search(r"- Ogre 1: .*fleeing", text)
                assert "Every foe left is fleeing" in text and "end_fight fits" in text
                return
            brom = "Brom's turn: has action" in text
            act = strike if brom else {"action": "end_turn"}
            text = await player.play("fight_action", **act)
        await player.play("take_rest", kind="long")
    pytest.fail("Nobody fled")


async def test_a_lost_concentration_is_told_once(player: Player) -> None:
    await begin(player, "bless", "fly")
    await cast(player, "bless", "Brom", "Mira")
    await turn_of(player, "Mira")
    text = await cast(player, "fly", "Brom", "Mira", slot_level=4)
    assert text.count("Mira loses concentration on Bless.") == 1


async def test_a_flurry_goes_on_the_living_and_says_what_is_open(
    player: Player, dice: Dice
) -> None:
    monk = {"name": "Moe", "class_levels": {"monk": 5}, "subclass": "warrior-of-the-open-hand"}
    await player.begin(PALADIN | monk | {"equipment": [], "choices": []})
    flurry = {"action": "use_feature", "feature": "flurry of blows"}
    for seed in range(1, 40):
        dice(seed)
        await player.play("start_fight", monsters=["ogre", "rat"], distance_ft=5)
        await turn_of(player, "Moe")
        fist = {"action": "attack", "weapon": "unarmed-strike", "targets": ["rat"]}
        if "Rat 2 dies." in await player.play("fight_action", **fist):
            assert "dead already" in await player.denied("fight_action", **flurry, targets=["rat"])
            text = await player.play("fight_action", **flurry)
            assert "with 2 Unarmed Strikes of Flurry of Blows" in text
            return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("Moe never hit the rat")


@pytest.mark.parametrize(
    ("levels", "subclass", "feature"),
    [
        ({"rogue": 3}, "thief", "steady aim"),
        ({"barbarian": 3}, "berserker", "reckless attack"),
        ({"barbarian": 3}, "berserker", "frenzy"),
        ({"monk": 5}, "warrior-of-the-open-hand", "stunning strike"),
        ({"monk": 5}, "warrior-of-the-open-hand", "step of the wind"),
        ({"paladin": 3}, "devotion", "sacred weapon"),
    ],
)
async def test_a_feature_without_a_place_here_says_so(
    player: Player, levels: dict[str, int], subclass: str, feature: str
) -> None:
    """No make_ruling gives Advantage or another action, so none is recommended."""
    await player.begin(
        PALADIN | {"class_levels": levels, "subclass": subclass, "equipment": [], "choices": []}
    )
    await player.play("start_fight", monsters=[SHRIEKER], distance_ft=5)
    await turn_of(player, "Ana")
    text = await player.denied("fight_action", action="use_feature", feature=feature)
    assert "These fights don't play" in text and "make_ruling" not in text


async def test_a_paladin_has_their_own_channel_divinity(player: Player) -> None:
    await player.begin(PALADIN)
    await player.play("start_fight", monsters=[SHRIEKER], distance_ft=5)
    await turn_of(player, "Ana")
    text = await player.denied("fight_action", action="use_feature", feature="channel divinity")
    assert "Divine Spark" not in text and "feature not granted" not in text


async def test_an_area_may_catch_whom_its_caster_does_not_see(player: Player, dice: Dice) -> None:
    """SRD 5.2 Areas of Effect: the clear path is to the point of origin."""
    dice(5)  # Mira goes first
    await player.begin(caster("fireball", class_levels={"wizard": 17}))
    await player.play("start_fight", monsters=["ogre"] * 6, map="tavern", surprised="foes")
    await player.play("fight_action", action="move", cell="5,2")
    text = await cast(player, "fireball", "Ogre 1", "Ogre 4", "Ogre 6")
    for ogre in ("Ogre 1", "Ogre 4", "Ogre 6"):
        assert re.search(rf"{ogre} takes \d+ fire damage", text), text


@pytest.mark.parametrize(
    "spell", ["confusion", "wall-of-fire", "wall-of-thorns", "wind-wall", "blade-barrier"]
)
async def test_an_area_played_for_one_says_so(player: Player, spell: str) -> None:
    await begin(player, spell, foes=["ogre", "ogre"])
    text = await no_cast(player, spell, "Ogre 1", "Ogre 2")
    assert "for one creature. Name that one in `targets`" in text
    text = await cast(player, spell, "Ogre 1")
    assert "the saves of the others in its area" in text


async def test_a_ranged_spell_beside_a_foe_has_disadvantage(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(BROM, caster("fire-bolt"))
    await player.play("start_fight", monsters=[SHRIEKER], distance_ft=5)
    await turn_of(player, "Mira")
    text = await cast(player, "fire-bolt", "shrieker")
    assert "ranged attack next to an enemy" in text
