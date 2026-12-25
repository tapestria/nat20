"""What a fight says of itself: who goes first, what an action did, and what a refused
one needs instead."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest

from glitnir_mcp import battle
from tests.conftest import BROM, MIRA, Player

Dice = Callable[[int], None]
BY_HAND = "The rules engine doesn't work out"
ANY_LIST = "Mira learns spells from every class's list."
KIT: dict[str, Any] = {
    **BROM,
    "name": "Kit",
    "class_levels": {"rogue": 7},
    "subclass": "thief",
    "equipment": ["leather armor", "shortsword"],
    "choices": ["background:strength+2,constitution+1"],
}
CLERIC: dict[str, Any] = {
    **MIRA,
    "name": "Odo",
    "class_levels": {"cleric": 5},
    "subclass": "life",
    "background": "acolyte",
    "ability_scores": {"str": 10, "dex": 12, "con": 13, "int": 8, "wis": 15, "cha": 14},
    "equipment": ["mace"],
    "spells": [],
    "choices": [],
}


def caster(*spells: str, **changes: Any) -> dict[str, Any]:
    return {**MIRA, "spells": list(spells), "house_rule": ANY_LIST, **changes}


async def turn_of(player: Player, name: str) -> str:
    """Pass until it is the turn of ``name``."""
    for _ in range(4):
        text = await player.play("get_campaign")
        if f"{name}'s turn: has" in text:
            return text
        await player.play("fight_action", action="end_turn")
    raise AssertionError(text)


async def cast(player: Player, spell: str, *targets: str, **rest: Any) -> str:
    return await player.play(
        "fight_action", action="cast_spell", spell=spell, targets=list(targets), **rest
    )


async def no_cast(player: Player, spell: str, *targets: str, **rest: Any) -> str:
    return await player.denied(
        "fight_action", action="cast_spell", spell=spell, targets=list(targets), **rest
    )


async def slots(player: Player) -> str:
    text = await player.play("get_campaign")
    return text.partition("spell slots ")[2].partition(".")[0]


# ── the start ────────────────────────────────────────────────────────────────


async def test_the_start_tells_who_goes_first(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(BROM, MIRA)
    text = await player.play("start_fight", monsters=["goblin warrior"], surprised="foes")
    first = text.splitlines()[0]
    assert first.startswith("Initiative: ")
    order = first.partition(": ")[2].partition(".")[0].split(", ")
    assert {one.rsplit(" ", 1)[0] for one in order} == {"Brom", "Mira", "Goblin Warrior 1"}
    rolled = [int(one.rsplit(" ", 1)[1]) for one in order]
    assert rolled == sorted(rolled, reverse=True)
    assert "The foes are surprised and rolled with Disadvantage." in first


async def test_a_fight_from_before_a_change_in_play_is_closed(
    player: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    monkeypatch.setattr(battle, "_PLAYS", "another")
    text = await player.play("fight_action", action="end_turn")
    assert "the rules were updated since it began" in text


# ── what a feature does by itself ────────────────────────────────────────────


async def test_sneak_attack_is_told_and_never_added_by_hand(player: Player, dice: Dice) -> None:
    await player.begin(KIT, BROM)
    for seed in range(1, 20):
        dice(seed)
        await player.play("start_fight", monsters=["ogre"], distance_ft=5)
        await turn_of(player, "Kit")
        refused = await player.denied("fight_action", action="use_feature", feature="sneak attack")
        assert "It counts by itself, once a turn" in refused
        assert "make_ruling" not in refused
        text = await player.play(
            "fight_action", action="attack", weapon="shortsword", targets=["Ogre"]
        )
        if "Kit attacks Ogre 1" in text and ", hits" in text.splitlines()[0]:
            assert "piercing damage, Sneak Attack included" in text.splitlines()[1]
            return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("Kit never hit")


@pytest.mark.parametrize(
    ("party", "who", "condition", "why", "sneaks"),
    [
        ([KIT], "Ogre", "restrained", "Advantage: target Restrained", True),
        ([KIT, BROM], "Kit", "poisoned", "Disadvantage: attacker Poisoned", False),
    ],
)
async def test_sneak_attack_agrees_with_the_mode_told_for_the_roll(
    player: Player,
    dice: Dice,
    party: list[dict[str, Any]],
    who: str,
    condition: str,
    why: str,
    sneaks: bool,
) -> None:
    await player.begin(*party)
    for seed in range(1, 20):
        dice(seed)
        await player.play("start_fight", monsters=["ogre"], distance_ft=5)
        await turn_of(player, "Kit")
        await player.play(
            "make_ruling",
            kind="condition",
            target=who,
            condition=condition,
            reason="The falling chandelier did it, which no rule covers.",
        )
        text = await player.play(
            "fight_action", action="attack", weapon="shortsword", targets=["Ogre"]
        )
        roll, dealt = text.splitlines()[:2]
        assert f"({why})" in roll
        if ", hits" in roll:
            assert "piercing damage" in dealt
            assert ("Sneak Attack included" in dealt) == sneaks
            return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("Kit never hit")


async def test_a_feature_that_is_no_action_gives_its_text(player: Player) -> None:
    await player.begin(KIT)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    text = await player.denied("fight_action", action="use_feature", feature="evasion")
    assert "Evasion is no action" in text
    assert "Dexterity saving throw" in text


async def test_channel_divinity_goes_by_the_name_of_its_effects(player: Player) -> None:
    await player.begin(CLERIC)
    await player.play("start_fight", monsters=["zombie"], distance_ft=5)
    use = {"action": "use_feature", "targets": ["Zombie"]}
    turning = await player.denied("fight_action", **use, feature="turn undead")
    assert "can't work out Turn Undead of Channel Divinity" in turning
    assert "make_ruling" in turning
    ways = await player.denied("fight_action", **use, feature="divine spark")
    assert "Divine Spark: Save" in ways
    asked = await player.denied(
        "fight_action", **use, feature="divine spark", option="Divine Spark: Save"
    )
    assert "necrotic, radiant" in asked
    text = await player.play(
        "fight_action",
        **use,
        feature="divine spark",
        option="Divine Spark: Save",
        damage_type="radiant",
    )
    assert "radiant damage" in text


# ── what a spell did, and to whom ────────────────────────────────────────────


@pytest.mark.parametrize("spell", ["command", "grease", "telekinesis"])
async def test_a_failed_save_the_engine_does_nothing_with_is_told(
    player: Player, dice: Dice, spell: str
) -> None:
    await player.begin(caster(spell, class_levels={"wizard": 9}))
    for seed in range(1, 30):
        dice(seed)
        await player.play("start_fight", monsters=["zombie"], distance_ft=5)
        text = await cast(player, spell, "Zombie")
        done = text.partition("-- Round 2")[0]
        failed = any("Zombie 1 rolls" in line and "fails" in line for line in done.splitlines())
        assert ("what the failed save does to Zombie 1" in text) == failed, text
        if failed:
            assert f"rule '{spell}'" in text
            return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("no save failed")


@pytest.mark.parametrize(
    ("spell", "wrong", "right"),
    [
        ("Hold Person", "Wolf", "Bandit"),
        ("Charm Person", "Wolf", "Bandit"),
        ("Animal Friendship", "Bandit", "Wolf"),
    ],
)
async def test_a_spell_for_one_type_of_creature_is_not_wasted_on_another(
    player: Player, dice: Dice, spell: str, wrong: str, right: str
) -> None:
    dice(2)
    await player.begin(caster(spell))
    await player.play("start_fight", monsters=["bandit", "wolf"], distance_ft=30)
    before = await slots(player)
    refused = await no_cast(player, spell, wrong)
    assert f"{spell} affects only a " in refused
    assert "Nothing was spent" in refused
    assert await slots(player) == before
    assert f"{right} " in await cast(player, spell, right)
    assert await slots(player) != before


async def test_more_names_than_a_spell_affects_are_refused(player: Player, dice: Dice) -> None:
    dice(2)
    await player.begin(caster("ray of sickness", "hold person", "spirit guardians"))
    await player.play("start_fight", monsters=["bandit", "bandit"], distance_ft=30)
    both = ["Bandit 1", "Bandit 2"]
    assert "affects 1 creature here" in await no_cast(player, "ray of sickness", *both)
    assert "`slot_level` 3" in await no_cast(player, "hold person", *both, slot_level=2)
    assert "plays Spirit Guardians for one creature" in await no_cast(
        player, "spirit guardians", *both
    )
    text = await cast(player, "hold person", *both, slot_level=3)
    assert text.count("(Hold Person)") >= 2


async def test_spirit_guardians_leaves_the_others_to_the_table(player: Player, dice: Dice) -> None:
    dice(2)
    await player.begin(caster("spirit guardians"))
    await player.play("start_fight", monsters=["bandit", "bandit"], distance_ft=5)
    text = await cast(player, "spirit guardians", "Bandit 1")
    assert f"{BY_HAND} the saves of the others in its area" in text


async def test_an_evoker_spares_a_friend(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin({**MIRA, "class_levels": {"wizard": 7}}, BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=10)
    await turn_of(player, "Mira")
    hp = await player.hp("Brom")
    shown = await cast(player, "fireball", "Brom", preview=True)
    assert "name them in `spare`" in shown
    shown = await cast(player, "fireball", "Brom", preview=True, spare=["Brom"])
    assert "spare Brom" in shown
    text = await cast(player, "fireball", "Brom", spare=["Brom"])
    assert "spares Brom" in text
    assert await player.hp("Brom") <= hp
    assert not any(line.startswith("Brom takes") and "fire" in line for line in text.splitlines())


async def test_a_spell_has_its_name_from_the_rules(player: Player, dice: Dice) -> None:
    dice(4)
    spells = ["cone of cold", "ray of frost", "arcanist's magic aura"]
    await player.begin({**MIRA, "class_levels": {"wizard": 9}, "spells": spells})
    await player.play("start_fight", monsters=["ogre"], distance_ft=20)
    await turn_of(player, "Mira")
    text = await cast(player, "cone of cold", "Ogre")
    assert "Mira casts Cone of Cold with a level 5 slot." in text
    assert "Mira's Cone of Cold fills" in text
    await turn_of(player, "Mira")
    assert "Mira casts Ray of Frost." in await cast(player, "ray of frost", "Ogre")


async def test_someone_else_can_spare_nobody(player: Player) -> None:
    await player.begin(caster("fireball", class_levels={"wizard": 5}))
    await player.play("start_fight", monsters=["ogre"], distance_ft=10)
    text = await no_cast(player, "fireball", "Ogre", spare=["Mira"])
    assert "`spare` is for a spell that lets its caster choose" in text


async def test_an_evoker_spares_nobody_before_sculpt_spells(player: Player, dice: Dice) -> None:
    """SRD 5.2 Evoker, "Level 6: Sculpt Spells"."""
    dice(4)
    await player.begin(MIRA, BROM)
    assert "sculpt-spells" not in await player.play("get_campaign")
    await player.play("start_fight", monsters=["ogre"], distance_ft=10)
    await turn_of(player, "Mira")
    missing = "Mira doesn't have Sculpt Spells: an Evoker gets it at Wizard level 6."
    assert missing in await no_cast(player, "fireball", "Ogre", spare=["Brom"])
    assert missing in await no_cast(player, "fireball", "Ogre", spare=["Brom"], preview=True)


async def test_a_spell_of_another_school_is_named_before_what_the_caster_lacks(
    player: Player, dice: Dice
) -> None:
    """At any level Sculpt Spells would not help with it."""
    dice(4)
    await player.begin({**MIRA, "spells": ["sleet storm"]}, BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=10)
    await turn_of(player, "Mira")
    refused = await no_cast(player, "sleet storm", "Ogre", spare=["Brom"])
    assert "Sleet Storm is no Evocation spell." in refused
    assert "doesn't have" not in refused


@pytest.mark.parametrize("homebrew", [False, True])
async def test_a_monsters_act_has_its_name_from_the_stat_block(
    player: Player, dice: Dice, homebrew: bool
) -> None:
    dice(1)
    await player.begin(BROM)
    foe = "Pirate Captain"
    if homebrew:
        foe = "Red Anna"
        await player.play("create_monster", name=foe, based_on="pirate captain", description="Sly.")
    text = await player.play("start_fight", monsters=[foe], distance_ft=5)
    assert "vs DC 14 (Captain's Charm)" in text


async def test_sculpt_spells_comes_at_level_six(player: Player, dice: Dice) -> None:
    dice(4)
    spells = ["fireball", "sleet storm"]
    await player.begin({**MIRA, "class_levels": {"wizard": 6}, "spells": spells}, BROM)
    assert "sculpt-spells" in await player.play("get_campaign")
    await player.play("start_fight", monsters=["ogre"], distance_ft=10)
    await turn_of(player, "Mira")
    # Only Evocation spells, which this one is not.
    refused = await no_cast(player, "sleet storm", "Ogre", spare=["Brom"])
    assert "Sleet Storm is no Evocation spell." in refused
    assert "doesn't have" not in refused
    text = await cast(player, "fireball", "Brom", spare=["Brom"])
    assert "spares Brom" in text


async def test_a_friend_can_choose_to_fail_the_save(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin({**MIRA, "class_levels": {"wizard": 7}, "spells": ["polymorph"]}, BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    await turn_of(player, "Mira")
    form = {"form": "brown bear"}
    refused = await no_cast(player, "polymorph", "Ogre", willing=["Ogre"], **form)
    assert "only a friend can be `willing`" in refused
    text = await cast(player, "polymorph", "Brom", willing=["Brom"], **form)
    assert "Brom fails the wis save without rolling (Polymorph)." in text
    assert "Mira concentrates on Polymorph." in text or "Polymorph takes effect on Brom" in text


# ── spells from an item ──────────────────────────────────────────────────────


async def item_that_casts(player: Player, spell: str) -> str:
    made = await player.play(
        "create_item",
        name="Odd Ring",
        description="It hums.",
        kind="ring",
        rarity="rare",
        casts=spell,
        charges=3,
    )
    await player.play("change_inventory", character="Brom", gain={"Odd Ring": 1})
    await player.play("start_fight", monsters=["ogre"], distance_ft=10)
    return made


@pytest.mark.parametrize("spell", ["Shield", "True Strike", "Heroes' Feast"])
async def test_an_item_whose_spell_is_none_for_a_fight_says_so(player: Player, spell: str) -> None:
    await player.begin(BROM)
    assert "Not for use in a fight" in await item_that_casts(player, spell)
    refused = await player.denied(
        "fight_action", action="use_item", item="Odd Ring", targets=["Ogre"]
    )
    assert spell in refused
    assert refused.count("othing was spent") == 1
    assert "asks the player" not in refused  # that is for a caster's own spell
    assert "has action" in await player.play("get_campaign")


async def test_an_item_whose_spell_changes_nothing_gives_the_spells_text(
    player: Player, dice: Dice
) -> None:
    dice(1)
    await player.begin(BROM)
    assert "Not for use in a fight" not in await item_that_casts(player, "summon-dragon")
    text = await player.play("fight_action", action="use_item", item="Odd Ring", targets=["Ogre"])
    assert BY_HAND in text
    assert "You call forth a Dragon spirit" in text


# ── refusals ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("request_", "said"),
    [
        ({"action": "escape_grapple"}, "Brom is not Grappled"),
        ({"action": "stand_up"}, "Brom is not Prone"),
        ({"action": "hide"}, "Brom is not behind"),
        ({"action": "dash", "bonus_action": True}, "Brom cannot Dash as a Bonus Action"),
        ({"action": "shove"}, "who to shove"),
        (
            {"action": "grapple", "targets": ["Ogre"]},
            "Ogre 1 is not another living combatant within",
        ),
    ],
)
async def test_a_refusal_is_in_plain_words(
    player: Player, dice: Dice, request_: dict[str, Any], said: str
) -> None:
    dice(6)
    await player.begin(BROM)
    text = await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    assert "Ogre 1's turn begins" not in text
    text = await player.denied("fight_action", **request_)
    assert said in text
    assert not any(code in text for code in ("char:", "mon:", "actor_id", "target_id", "None", "—"))


async def test_a_grappled_hero_is_told_how_to_get_free(player: Player, dice: Dice) -> None:
    await player.begin(BROM)
    for seed in range(1, 40):
        dice(seed)
        await player.play("start_fight", monsters=["giant crab"], distance_ft=5)
        text = await player.play("fight_action", action="dodge")
        if "HP, at" in text and ", grappled" in text:
            text = await player.denied("fight_action", action="move", cell="7,7")
            assert "Grappled: use escape_grapple first." in text
            return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("the crab never grappled")


@pytest.mark.parametrize("spell", ["web", "entangle"])
async def test_a_hero_held_by_a_spell_gets_free(player: Player, dice: Dice, spell: str) -> None:
    await player.begin(caster("web", "entangle"), BROM)
    await _hold_brom(player, dice, spell, "restrained")
    text = await turn_of(player, "Brom")
    name = spell.title()
    assert (
        f"Held by {name}: escape_grapple takes the action for a Strength (Athletics) check "
        "against DC 14."
    ) in text
    text = await player.denied("fight_action", action="move", cell="1,1")
    assert f"Held by {name}: use escape_grapple first." in text
    for _ in range(12):
        text = await player.play("fight_action", action="escape_grapple")
        assert f"Brom tries to get free of {name}." in text
        if "check: rolls" in text and "Brom is no longer restrained." in text:
            assert "Mira concentrates on" not in text  # she did all along
            assert "Restrained on Brom ends (freed)." in text
            assert f"Held by {name}" not in await turn_of(player, "Brom")
            assert "is not Grappled" in await player.denied("fight_action", action="escape_grapple")
            return
        await turn_of(player, "Brom")
    pytest.fail("Brom never got free")


async def test_help_shakes_a_hero_out_of_a_stupor(player: Player, dice: Dice) -> None:
    await player.begin(caster("hypnotic pattern"), BROM)
    await _hold_brom(player, dice, "hypnotic pattern", "incapacitated")
    text = await turn_of(player, "Mira")
    assert (
        "Brom is held by Hypnotic Pattern: help from someone within 5 ft of them takes the "
        "action for freeing them."
    ) in text
    text = await player.play("fight_action", action="help", targets=["Brom"])
    assert "Brom is no longer incapacitated." in text
    assert "Mira loses concentration on Hypnotic Pattern." in text


async def test_a_stinking_cloud_poisons_for_a_turn(player: Player, dice: Dice) -> None:
    await player.begin(caster("stinking cloud"), BROM)
    await _hold_brom(player, dice, "stinking cloud", "poisoned")
    assert ", poisoned" in await turn_of(player, "Brom")
    text = await player.play("fight_action", action="end_turn")
    assert "Stinking Poison on Brom ends" in text
    assert ", poisoned" not in text
    assert "loses concentration" not in text


async def test_a_stinking_cloud_leaves_later_turns_to_the_text(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(caster("stinking cloud"))
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    await turn_of(player, "Mira")
    text = await cast(player, "stinking cloud", "Ogre 1")
    assert (
        "doesn't work out the saves of the others in its area and of whoever starts a later turn "
        "there, and that a creature Poisoned by it can't take an action or a Bonus Action."
    ) in text


async def test_a_bolt_from_the_caster_ends_her_suggestion(player: Player, dice: Dice) -> None:
    await player.begin(caster("suggestion", "magic missile"))
    for seed in range(1, 40):
        dice(seed)
        await player.play("start_fight", monsters=["ogre"], distance_ft=60)
        await turn_of(player, "Mira")
        if "Ogre 1 is now charmed." in await cast(player, "suggestion", "Ogre 1"):
            await turn_of(player, "Mira")
            text = await cast(player, "magic missile", "Ogre 1")
            assert "Ogre 1 is no longer charmed." in text
            assert "Mira loses concentration on Suggestion." in text
            return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("the ogre never listened")


async def _hold_brom(player: Player, dice: Dice, spell: str, condition: str) -> None:
    """Mira casts ``spell`` on Brom, far from a foe, until he fails his save and she
    doesn't."""
    for seed in range(1, 40):
        dice(seed)
        await player.play("start_fight", monsters=["commoner"], distance_ft=60)
        await turn_of(player, "Mira")
        text = await cast(player, spell, "Brom")
        if f"Brom is now {condition}." in text and f"Mira is now {condition}." not in text:
            return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail(f"Brom was never {condition}")


async def test_a_foe_held_by_a_spell_tries_to_get_free(player: Player, dice: Dice) -> None:
    await player.begin(caster("web"))
    for seed in range(1, 40):
        dice(seed)
        await player.play("start_fight", monsters=["brown bear"], distance_ft=60)
        text = await cast(player, "web", "Bear")
        # Caught before it reached her.
        if "Brown Bear 1 is now restrained." in text and " attacks " not in text:
            assert "Brown Bear 1 tries to get free of Web." in text
            assert "who gets caught on a later turn, and the fire" in text
            assert "how a creature breaks free" not in text
            return
        await player.play("end_fight")
        await player.play("take_rest", kind="long")
    pytest.fail("the bear was never caught")


async def test_a_druid_in_a_form_is_told_why_there_is_no_spell(player: Player) -> None:
    fern: dict[str, Any] = {
        **CLERIC,
        "name": "Fern",
        "class_levels": {"druid": 3},
        "subclass": "land",
        "spells": ["guidance", "entangle"],
    }
    await player.begin(fern)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    await player.play("fight_action", action="use_feature", feature="wild shape", form="wolf")
    text = await no_cast(player, "entangle", "Ogre")
    assert "Nobody casts spells in the form of a Beast." in text
    text = await player.denied(
        "fight_action", action="use_feature", feature="wild shape", form="mammoth"
    )
    assert "`form` takes a Beast that the Druid's level allows" in text


async def test_an_attack_spares_nobody(player: Player) -> None:
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    text = await player.denied("fight_action", action="attack", targets=["Ogre"], spare=["Brom"])
    assert "attack takes no `spare`" in text


async def test_a_preview_is_refused_when_the_cast_would_be(player: Player) -> None:
    await player.begin(MIRA)
    await player.play("start_fight", monsters=["ogre"], distance_ft=30)
    text = await no_cast(player, "fireball", "Ogre", slot_level=5, preview=True)
    assert "nothing was spent" in text


async def test_a_raging_caster_is_told_why_there_is_no_spell(player: Player, dice: Dice) -> None:
    grim = {
        **MIRA,
        "name": "Grim",
        "class_levels": {"barbarian": 1, "wizard": 1},
        "subclass": None,
        "ability_scores": {"str": 14, "dex": 10, "con": 13, "int": 15, "wis": 12, "cha": 8},
        "spells": ["fire bolt"],
    }
    await player.begin(grim)
    dice(1)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    await player.play("fight_action", action="use_feature", feature="rage")
    assert "Nobody casts spells while raging" in await no_cast(player, "fire bolt", "Ogre")


async def test_a_form_above_the_targets_rating_says_the_limit(player: Player) -> None:
    await player.begin({**MIRA, "class_levels": {"wizard": 7}, "spells": ["polymorph"]})
    await player.play("start_fight", monsters=["ogre"], distance_ft=30)
    text = await no_cast(player, "polymorph", "Ogre", form="mammoth")
    assert "Challenge Rating is no higher than the target's" in text


# ── at 0 Hit Points ──────────────────────────────────────────────────────────


async def test_someone_at_0_hp_is_shown_as_such_and_does_not_rest(
    player: Player, dice: Dice
) -> None:
    await player.begin(BROM, MIRA)
    for seed in range(1, 30):
        dice(seed)
        await player.play("start_fight", monsters=["ogre", "ogre"], distance_ft=5)
        for _ in range(8):
            text = await player.play("fight_action", action="end_turn")
            if "The fight" in text or "0/32 HP, dying" in text:
                break
        if "0/32 HP, dying" in text:
            break
        if "The fight" not in text:
            await player.play("end_fight")
        await player.play("change_hp", character="Brom", kind="healing", amount="99")
        await player.play("take_rest", kind="long")
    assert "of 3 death saves made and" in text
    closed = await player.play("end_fight")
    assert "At 0 HP and dying" in closed
    rested = await player.play("take_rest", kind="long")
    assert "Mira is at 0 HP and can't rest" in rested
    refused = await player.denied("take_rest", kind="short", hit_dice={"Mira": 1})
    assert "Mira is at 0 HP and can't rest" in refused


# ── what is applied, and what isn't ──────────────────────────────────────────


async def test_the_damage_of_a_spell_isnt_left_to_the_storyteller(
    player: Player, dice: Dice
) -> None:
    dice(1)
    await player.begin({**CLERIC, "spells": ["guiding bolt"]})
    await player.play("start_fight", monsters=["ogre"], distance_ft=30, surprised="foes")
    text = await cast(player, "guiding bolt", "ogre")
    assert "Ogre 1 takes" in text
    note = "The Hit Points in the story are changed already. The rules engine doesn't work out "
    assert f"{note}what else Guiding Bolt does. Apply only that yourself" in text


async def test_nothing_is_left_to_apply_to_the_dead(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin({**CLERIC, "spells": ["guiding bolt"]})
    await player.play("start_fight", monsters=["rat", "ogre"], distance_ft=30, surprised="foes")
    text = await cast(player, "guiding bolt", "rat")
    assert "Rat 1 dies." in text
    assert BY_HAND not in text


async def test_a_curse_is_told_again_when_the_hero_falls(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(BROM, MIRA)
    texts = [await player.play("start_fight", monsters=["werewolf"], distance_ft=5)]
    while "Mira dies." not in texts[-1]:
        texts.append(await player.play("fight_action", action="end_turn"))
    curse = (
        "If the cursed target drops to 0 Hit Points, it instead becomes a Werewolf under the GM's "
        "control and has 10 Hit Points."
    )
    [bitten, fell] = [n for n, text in enumerate(texts) if curse in text]
    assert "Mira falls unconscious." not in texts[bitten]
    assert f"Mira falls unconscious.\nWerewolf 1's Bite also says, for Mira: {curse}" in texts[fell]


async def test_a_spiritual_weapon_shows_where_it_is(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin({**CLERIC, "class_levels": {"cleric": 9}, "spells": ["spiritual weapon"]})
    foes = ["wolf", "wolf"]
    await player.play("start_fight", monsters=foes, distance_ft=60, surprised="foes")
    await cast(player, "spiritual weapon", "wolf 1")
    text = await player.play("fight_action", action="end_turn")
    assert "\n- Spiritual Weapon of Odo: at 17,7" in text
    again = {"action": "attack", "spell": "spiritual weapon", "targets": ["Wolf 2"]}
    reason = await player.denied("fight_action", **again)
    assert "Spiritual Weapon is at 17,7. It moves up to 20 ft and strikes" in reason


async def test_an_area_that_something_blocks_says_so(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(MIRA)
    where = {"map": "forest-road", "distance_ft": 60, "surprised": "foes"}
    await player.play("start_fight", monsters=["wolf"], **where)
    reason = await no_cast(player, "fireball", "Wolf 1", cell="8,5")
    assert "wouldn't reach Wolf 1: something solid stands between 8,5 and Wolf 1." in reason


async def test_a_stable_hero_can_wake_by_themselves(player: Player, dice: Dice) -> None:
    dice(2)
    await player.begin(MIRA)
    text = await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    while "The fight is over" not in text:
        text = await player.play("fight_action", action="end_turn")
    wakes = "A Stable creature that nobody heals regains 1 HP after 1d4 hours: roll them"
    assert "At 0 HP and stable" in text
    assert wakes in text
    assert wakes in await player.denied("take_rest", kind="long")


async def test_a_fight_from_before_an_update_says_so(
    player: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=30, surprised="foes")
    monkeypatch.setattr(battle, "_PLAYS", "another")
    text = await player.play("get_campaign")
    assert "can't go on: the rules were updated since it began. Close it with end_fight." in text


# ── outside a fight ──────────────────────────────────────────────────────────


async def test_a_life_cleric_is_told_of_the_extra_healing(player: Player) -> None:
    await player.begin({**CLERIC, "class_levels": {"cleric": 6}, "spells": ["guiding bolt"]})
    healed = {"character": "Odo", "spell": "cure wounds"}
    text = await player.play("cast_or_use", **healed, slot_level=2)
    # "2 plus the spell slot's level"
    assert "Disciple of Life: each creature it heals now regains 4 HP more." in text
    assert "Blessed Healer: if it heals anyone else, Odo regains 4 HP." in text
    text = await player.play("cast_or_use", character="Odo", spell="guiding bolt")
    assert "Disciple of Life" not in text


async def test_an_item_that_casts_a_spell_gives_the_spells_text(player: Player) -> None:
    await player.begin(BROM)
    await item_that_casts(player, "cure wounds")
    await player.play("end_fight")
    text = await player.play("cast_or_use", character="Brom", item="Odd Ring")
    assert "It casts Cure Wounds: A creature you touch regains" in text
    assert "Nobody is healed yet" in text


async def test_a_hero_goes_by_the_first_name(player: Player) -> None:
    await player.begin({**BROM, "name": "Brom Oakhand"}, {**MIRA, "name": "Mira Vale"})
    assert "Brom Oakhand" in await player.play(
        "change_hp", character="brom", kind="damage", amount="1"
    )
    reason = await player.denied("change_hp", character="Bram", kind="damage", amount="1")
    assert reason.endswith("Characters: Brom Oakhand, Mira Vale.")
    await player.play("add_character", **{**MIRA, "name": "Mira Stone"})
    reason = await player.denied("change_hp", character="Mira", kind="damage", amount="1")
    assert "More than one creature is called 'Mira': Mira Vale, Mira Stone." in reason


async def test_nobody_strikes_the_dead(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(caster("magic-missile", "fireball", class_levels={"wizard": 9}))
    await player.play("start_fight", monsters=["goblin warrior", "ogre"], distance_ft=60)
    await turn_of(player, "Mira")
    text = await cast(player, "magic-missile", "Goblin Warrior 1", slot_level=5)
    assert "Dead: Goblin Warrior 1." in text
    before = await turn_of(player, "Mira")
    left = await slots(player)
    for blow in (
        {"action": "attack"},
        {"action": "grapple"},
        {"action": "shove"},
        {"action": "cast_spell", "spell": "magic-missile"},
    ):
        why = await player.denied("fight_action", **blow, targets=["Goblin Warrior 1"])
        assert "Goblin Warrior 1: dead already. Name someone who still stands." in why
    assert await slots(player) == left
    assert "Mira's turn: has action" in before
    assert "Mira's turn: has action" in await player.play("get_campaign")
    # An area may still be aimed at the place where a dead creature lies.
    text = await player.play(
        "fight_action",
        action="cast_spell",
        spell="fireball",
        targets=["Goblin Warrior 1"],
        preview=True,
    )
    assert "would catch" in text


# ── why a number is what it is ───────────────────────────────────────────────


async def test_dodge_is_told_where_it_hinders_an_attack(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    await turn_of(player, "Brom")
    text = await player.play("fight_action", action="dodge")
    assert re.search(r"Ogre 1 attacks Brom: rolls \d+, \w+ \(Disadvantage: Dodge\)\.", text), text
    after = await player.play("fight_action", action="end_turn")
    assert "Disadvantage" not in after  # The Dodge is over.


async def test_a_dodging_friend_saves_with_advantage(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(BROM, caster("fireball", spellbook=[]))
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, surprised="foes")
    await turn_of(player, "Brom")
    await player.play("fight_action", action="dodge")
    await turn_of(player, "Mira")
    text = await cast(player, "fireball", "Brom")
    assert re.search(r"Brom rolls a dex save: .*\(Fireball\), \w+ \(Advantage: Dodge\)\.", text), (
        text
    )


@pytest.mark.parametrize(
    ("foe", "spell", "told"),
    [
        ("fire elemental", "fireball", "takes 0 fire damage (Immunity)"),
        ("mummy", "fireball", "fire damage (Vulnerability"),
        ("quasit", "fireball", "fire damage (Resistance"),
        ("ogre", "fireball", None),
    ],
)
async def test_damage_tells_what_the_target_has_against_it(
    player: Player, dice: Dice, foe: str, spell: str, told: str | None
) -> None:
    dice(3)
    await player.begin(caster(spell))
    await player.play("start_fight", monsters=[foe], distance_ft=60)
    await turn_of(player, "Mira")
    text = await cast(player, spell, foe)
    line = next(line for line in text.splitlines() if "fire damage" in line)
    if told:
        assert told in line
    else:
        assert not re.search("Immunity|Resistance|Vulnerability", line)


async def test_a_heros_own_resistance_is_told(player: Player, dice: Dice) -> None:
    dice(3)
    rager = {**BROM, "class_levels": {"barbarian": 5}, "subclass": None, "choices": []}
    await player.begin(rager)
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    await turn_of(player, "Brom")
    await player.play("fight_action", action="use_feature", feature="rage")
    for _ in range(6):
        await player.play("fight_action", action="attack", weapon="longsword", targets=["ogre"])
        text = await player.play("fight_action", action="end_turn")
        if found := re.search(r"Brom takes \d+ bludgeoning damage[^.]*", text):
            assert found[0].endswith("(Resistance)")
            return
    pytest.fail("the Ogre never hit")
