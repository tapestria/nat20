"""Gaining a level: what it asks for, what it changes and what it leaves alone."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from glitnir_mcp.store import Store
from tests.climbs import CLIMBS
from tests.conftest import BROM, MIRA, Player

# Hit Points at level 19 by the fixed values, worked out by hand: the die's
# highest result, 18 times its fixed value, and 19 times the final Constitution
# modifier plus the dwarf's 1.
_HIT_POINTS = {
    "barbarian": 12 + 18 * 7 + 19 * (3 + 1),
    "bard": 8 + 18 * 5 + 19 * (2 + 1),
    "cleric": 8 + 18 * 5 + 19 * (3 + 1),
    "druid": 8 + 18 * 5 + 19 * (3 + 1),
    "fighter": 10 + 18 * 6 + 19 * (4 + 1),
    "monk": 8 + 18 * 5 + 19 * (2 + 1),
    "paladin": 10 + 18 * 6 + 19 * (1 + 1),
    "ranger": 10 + 18 * 6 + 19 * (2 + 1),
    "rogue": 8 + 18 * 5 + 19 * (4 + 1),
    "sorcerer": 6 + 18 * 4 + 19 * (4 + 2),
    "warlock": 8 + 18 * 5 + 19 * (3 + 1),
    "wizard": 6 + 18 * 4 + 19 * (4 + 1),
}


def _sheet(text: str) -> str:
    """The reply without what it tells before the sheet."""
    return text[text.index("Vala: ") :]


def _asked(refusal: str) -> int:
    """How many choices a refusal asks for."""
    parts = refusal.split("choose ")[1:]
    return sum(int(part.partition(",")[0]) for part in parts)


def _with(built: dict[str, Any], level: int, picks: dict[str, Any]) -> dict[str, Any]:
    """The same character built one level higher, with these picks."""
    (class_name,) = built["class_levels"]
    return {
        **built,
        "class_levels": {class_name: level},
        "subclass": picks.get("subclass") or built.get("subclass"),
        **{
            key: [*built.get(key, []), *picks.get(key, [])]
            for key in ("choices", "spells", "spellbook")
        },
    }


@pytest.mark.parametrize("class_name", CLIMBS)
async def test_a_climb_to_20_matches_a_character_built_at_each_level(
    player: Player, class_name: str
) -> None:
    built, climb = CLIMBS[class_name]
    await player.begin(built)
    code = player.code
    await player.begin(built)
    for level in range(2, 21):
        picks = climb.get(level, {})
        if picks:
            refusal = await player.denied("level_up", character="Vala")
            assert f"level {level} {class_name.title()}" in refusal
            given = sum(1 if key == "subclass" else len(picks[key]) for key in picks)
            assert _asked(refusal) == given, refusal
        raised = await player.play("level_up", character="Vala", **picks)
        built = _with(built, level, picks)
        sheet = await player.call("add_character", campaign=code, replaces="Vala", **built)
        assert _sheet(raised) == _sheet(sheet)
        if level == 19:
            assert await player.hp("Vala") == _HIT_POINTS[class_name]
    top = await player.denied("level_up", character="Vala")
    assert "level 20, the highest" in top


async def _climb(player: Player, class_name: str, top: int) -> None:
    """Start a campaign with that class's character raised to level ``top``."""
    start, climb = CLIMBS[class_name]
    await player.begin(start)
    for level in range(2, top + 1):
        await player.play("level_up", character="Vala", **climb.get(level, {}))


def _line(sheet: str, title: str) -> str:
    found = [line for line in sheet.splitlines() if line.strip().startswith(f"{title}:")]
    assert len(found) == 1, sheet
    return found[0]


# ── what stays ───────────────────────────────────────────────────────────────


async def test_wounds_belongings_and_what_was_spent_stay(player: Player) -> None:
    await player.begin(MIRA)
    await player.play("change_inventory", character="Mira", gain={"rope": 1}, gold=40)
    await player.play("change_hp", character="Mira", kind="damage", amount="9")
    for _ in range(2):
        await player.play("cast_or_use", character="Mira", spell="alarm")
    before = await player.play("get_campaign")

    # A Wizard 6: 4 + 2 (Constitution 14) more Hit Points, a third level 3 slot.
    after = await player.play(
        "level_up", character="Mira", spells=["haste"], spellbook=["haste", "fly"]
    )

    assert "32 to 38" in after
    assert "23/32 HP" in before
    assert "29/38 HP" in after
    assert "level 1: 2/4, level 2: 3/3, level 3: 3/3" in after
    assert "6/6 d6" in after
    assert "rope" in after
    assert "Money: 40 GP" in after


async def test_spent_uses_stay(player: Player) -> None:
    await _climb(player, "fighter", 5)
    await player.play("start_fight", monsters=["ogre"])
    await player.play("fight_action", action="use_feature", feature="second wind")
    await player.play("end_fight", outcome="fled")
    assert "used: second-wind (1 spent)" in await player.play("get_campaign", character="Vala")
    after = await player.play("level_up", character="Vala", choices=["asi:fighter:6:strength+2"])
    assert "used: second-wind (1 spent)" in after


async def test_spent_pact_magic_slots_stay_spent(player: Player) -> None:
    await _climb(player, "warlock", 2)
    await player.play("cast_or_use", character="Vala", spell="hex")
    # Both slots rise to level 2, and one of them is still spent.
    after = await player.play("level_up", character="Vala", **CLIMBS["warlock"][1][3])
    assert "Pact Magic slots 1/2 at level 2" in after


async def test_a_character_at_0_hp_stays_there(player: Player) -> None:
    await player.begin(BROM)
    await player.play("change_hp", character="Brom", kind="damage", amount="44")
    after = await player.play("level_up", character="Brom", choices=["asi:fighter:6:strength+2"])
    assert "0/52 HP" in after


async def test_no_level_during_a_fight_or_after_death(player: Player) -> None:
    await player.begin(BROM, MIRA)
    await player.play("change_hp", character="Mira", kind="damage", amount="200")
    assert "Mira is dead" in await player.denied("level_up", character="Mira")
    await player.play("start_fight", monsters=["goblin warrior"])
    refused = await player.denied(
        "level_up", character="Brom", choices=["asi:fighter:6:strength+2"]
    )
    assert "during a fight" in refused


# ── Hit Points ───────────────────────────────────────────────────────────────


async def test_rolled_hit_points_are_kept_on_the_way_up(player: Player) -> None:
    await player.begin(BROM)
    rolled = await player.play(
        "level_up", character="Brom", choices=["asi:fighter:6:strength+2"], hit_points="rolled"
    )
    die = int(rolled.partition("rolled ")[2].split()[0])
    assert 1 <= die <= 10
    top = 44 + die + 2
    assert f"44 to {top}" in rolled
    # The next level takes the fixed value: 6, and 2 for Constitution.
    fixed = await player.play("level_up", character="Brom", choices=["archery"])
    assert f"{top} to {top + 8}" in fixed


async def test_rolled_hit_points_outlive_a_correction(
    player: Player, dice: Callable[[int], None]
) -> None:
    dice(1)
    await player.begin(BROM)
    raised = {"choices": ["asi:fighter:6:strength+2"]}
    rolled = await player.play("level_up", character="Brom", hit_points="rolled", **raised)
    # Not the fixed value, 6: that one would come out the same without the roll.
    assert "rolled 3 on the d10" in rolled
    again = BROM | {
        "class_levels": {"fighter": 6},
        "choices": [*BROM["choices"], *raised["choices"]],
    }
    assert full_hp_in(await player.play("add_character", replaces="Brom", **again)) == 44 + 3 + 2


async def test_a_refused_level_rolls_nothing(player: Player) -> None:
    await player.begin(BROM)
    refused = await player.denied("level_up", character="Brom", hit_points="rolled")
    assert "rolled" not in refused
    assert await player.hp("Brom") == 44


# ── choices that bring choices ───────────────────────────────────────────────


async def test_a_feat_asks_for_what_it_gives(player: Player) -> None:
    await _climb(player, "fighter", 3)
    skilled = ["feat:fighter:4:skilled", "mastery:javelin"]
    refused = await player.denied("level_up", character="Vala", choices=skilled)
    assert _asked(refused) == 3
    assert "stealth" in refused
    skills = ["skill:stealth", "skill:arcana", "skill:insight"]
    after = await player.play("level_up", character="Vala", choices=[*skilled, *skills])
    assert "stealth" in _line(after, "Skills")

    initiate = ["feat:fighter:6:magic-initiate"]
    await player.play("level_up", character="Vala")
    refused = await player.denied("level_up", character="Vala", choices=initiate)
    assert "magic-initiate:<cleric, druid or wizard>" in refused
    spells = "magic-initiate:cleric:wis:guidance,sacred-flame:guiding-bolt"
    after = await player.play("level_up", character="Vala", choices=[*initiate, spells])
    assert "guiding-bolt" in _line(after, "Always prepared")


async def test_a_paladin_may_choose_cantrips_as_a_fighting_style(player: Player) -> None:
    await player.begin(CLIMBS["paladin"][0])
    style = {"choices": ["blessed-warrior"], "spells": ["command"]}
    refused = await player.denied("level_up", character="Vala", **style)
    assert "Cleric cantrip: choose 2" in refused
    style["spells"] += ["guidance", "sacred flame"]
    assert "guidance" in await player.play("level_up", character="Vala", **style)


async def test_a_pact_asks_for_its_book(player: Player) -> None:
    await player.begin(CLIMBS["warlock"][0])
    picks = {"choices": ["Pact of the Tome", "Devil's Sight"], "spells": ["charm person"]}
    refused = await player.denied("level_up", character="Vala", **picks)
    assert "Cantrip for the Book of Shadows, from any class: choose 3" in refused
    assert "Level 1 ritual for the Book of Shadows, from any class: choose 2" in refused
    book = ["guidance", "light", "message", "alarm", "detect magic"]
    picks["choices"] += [f"tome:{spell}" for spell in book]
    after = await player.play("level_up", character="Vala", **picks)
    assert "detect-magic" in _line(after, "Always prepared")


async def test_magic_initiate_left_open_is_asked_for_as_it_is_written(player: Player) -> None:
    await player.begin(MIRA)
    refused = await player.denied("level_up", character="Mira")
    written = "magic-initiate:<cleric, druid or wizard>:<int, wis or cha>:<cantrip>,<cantrip>:"
    assert written in refused.partition("Earlier levels left these open")[2]


async def test_a_wizard_with_the_whole_book_prepared_is_told_where_to_look(player: Player) -> None:
    await player.begin(MIRA)
    refused = await player.denied("level_up", character="Mira")
    (asked,) = [line for line in refused.splitlines() if line.startswith("- Spell to prepare")]
    assert asked.endswith("choose 1, in `spells`: one of those added to the spellbook now")


async def test_higher_scores_are_offered_on_the_characters_own(player: Player) -> None:
    gauntlets = "gauntlets of ogre power"
    weak = {
        "score_method": "rolled",
        "ability_scores": BROM["ability_scores"] | {"str": 8},
        "equipment": [gauntlets],
        "attuned_items": [gauntlets],
    }
    await player.begin(BROM | weak)
    # The Soldier's +2 is the character's own. The gauntlets' 19 isn't.
    refused = await player.denied("level_up", character="Brom")
    assert "now Strength 10 (19 with magic items), Dexterity 13, " in refused


async def test_an_invocation_the_srd_lets_repeat_is_kept_once(player: Player) -> None:
    await _climb(player, "warlock", 4)
    picks = {"choices": ["agonizing-blast", "eldritch-smite"], "spells": ["counterspell"]}
    refused = await player.denied("level_up", character="Vala", **picks)
    assert "keeps each option once" in refused


async def test_an_earlier_improvement_sent_again_is_named(player: Player) -> None:
    earlier = "asi:fighter:4:strength+2"
    await player.begin(BROM | {"choices": [*BROM["choices"], earlier]})
    refused = await player.denied(
        "level_up", character="Brom", choices=[earlier, "asi:fighter:6:strength+2"]
    )
    assert f"repeats tokens: ['{earlier}']. Nothing was changed." in refused


async def test_a_feat_asks_which_score_it_raises(player: Player) -> None:
    await _climb(player, "barbarian", 7)
    asked = await player.denied("level_up", character="Vala")
    assert "grappler (+1 to strength or dexterity)" in asked
    grappler = "feat:barbarian:8:grappler"
    open_ = await player.denied("level_up", character="Vala", choices=[grappler])
    assert _asked(open_) == 0
    assert f"with `{grappler}:strength+1`. It can raise: strength, dexterity" in open_
    wrong = await player.denied("level_up", character="Vala", choices=[f"{grappler}:wisdom+1"])
    assert "not among the abilities it can raise" in wrong
    assert "Strength 16 (+3)" in await player.play("get_campaign")
    after = await player.play("level_up", character="Vala", choices=[f"{grappler}:strength+1"])
    assert "Strength 17 (+3)" in after


async def test_a_score_that_a_feat_left_open_is_named_later(player: Player) -> None:
    """add_character takes the feat without it, as every feat was saved before the
    engine raised scores."""
    grappler = "feat:fighter:4:grappler"
    await player.begin(BROM | {"choices": [*BROM["choices"], grappler]})
    shown = await player.play("get_campaign")
    assert f"as `{grappler}:strength+1`" in _line(shown, "Still to choose")
    asked = await player.denied("level_up", character="Brom")
    assert f"the score that {grappler} raises, as `{grappler}:strength+1`" in asked
    picks = [f"{grappler}:dexterity+1", "asi:fighter:6:strength+2"]
    after = await player.play("level_up", character="Brom", choices=picks)
    assert "Dexterity 14 (+2)" in after
    assert "that feat:" not in after


async def test_a_feat_that_can_raise_nothing_more_is_taken_without_a_score(
    player: Player,
) -> None:
    """SRD 5.2 Grappler: "Increase your Strength or Dexterity score by 1, to a
    maximum of 20"."""
    heroic = {"score_method": "house rule", "house_rule": "Heroes start at the top."}
    top = BROM | heroic | {"ability_scores": BROM["ability_scores"] | {"str": 20, "dex": 20}}
    masteries = [f"mastery:{weapon}" for weapon in ("longsword", "javelin", "pike", "maul")]
    await player.begin(top | {"background": None, "choices": ["defense", *masteries]})
    after = await player.play("level_up", character="Brom", choices=["feat:fighter:6:grappler"])
    assert "grappler" in _line(after, "Feats")
    assert "the score that" not in after


async def test_a_score_from_a_magic_item_opens_no_feat(player: Player) -> None:
    gauntlets = "gauntlets of ogre power"
    weak = {"str": 8, "dex": 8, "con": 14, "int": 8, "wis": 12, "cha": 10}
    worn = {"equipment": [gauntlets], "attuned_items": [gauntlets], "background": None}
    worn["score_method"] = "rolled"
    await player.begin(BROM | worn | {"ability_scores": weak, "choices": ["defense"]})
    asked = await player.denied("level_up", character="Brom")
    assert "Strength 8 (19 with magic items)" in asked
    assert "grappler" not in asked


async def test_only_feats_the_character_qualifies_for_are_offered(player: Player) -> None:
    await _climb(player, "wizard", 3)
    offered = await player.denied("level_up", character="Vala")
    assert "skilled" in offered
    # Grappler asks for Strength or Dexterity 13: Vala has Dexterity 13.
    assert "grappler" in offered
    assert "archery" not in offered
    assert "boon-of-fate" not in offered

    await player.begin(
        BROM
        | {"class_levels": {"rogue": 3}, "subclass": "thief"}
        | {
            "score_method": "rolled",
            "ability_scores": dict.fromkeys(("str", "dex", "con", "int", "wis", "cha"), 10),
            "background": None,
            "choices": [],
        }
    )
    assert "grappler" not in await player.denied("level_up", character="Brom")


@pytest.mark.parametrize(
    ("picks", "reason"),
    [
        ({"choices": ["asi:wizard:4:intelligence+3"]}, "The rules refuse this"),
        ({"choices": ["asi:wizard:4:intelligence+2", "skill:stealth"]}, "stealth"),
        ({"spells": ["message", "misty step", "blur"], "spellbook": ["blur", "fly"]}, "fly"),
        ({"spells": ["message", "knock"]}, "knock"),
        ({"spells": ["mage hand"]}, "mage-hand"),
        ({"spells": ["fire ball"]}, "fireball"),
        ({"subclass": "champion"}, "no subclass"),
    ],
)
async def test_a_pick_the_level_does_not_bring_is_refused(
    player: Player, picks: dict[str, Any], reason: str
) -> None:
    await _climb(player, "wizard", 3)
    before = await player.play("get_campaign")
    assert reason in await player.denied("level_up", character="Vala", **picks)
    assert await player.play("get_campaign") == before


async def test_a_wizard_prepares_only_what_is_in_the_book(player: Player) -> None:
    await _climb(player, "wizard", 5)
    refused = await player.denied(
        "level_up", character="Vala", spells=["haste"], spellbook=["fly", "blink"]
    )
    assert "one too many: haste." in refused


async def test_a_choice_left_open_earlier_can_be_made_now(player: Player) -> None:
    start = CLIMBS["fighter"][0]
    await player.begin(start | {"choices": ["skill:athletics", "skill:perception", "defense"]})
    await player.play("level_up", character="Vala")
    refused = await player.denied("level_up", character="Vala")
    assert _asked(refused) == 1
    assert "3 for kind of weapon to master" in refused
    # One kind alone would take the mastery of every other weapon away.
    level = {"character": "Vala", "subclass": "champion"}
    one = await player.denied("level_up", choices=["mastery:longsword"], **level)
    assert "Kind of weapon to master: choose 2" in one
    kinds = ["mastery:longsword", "mastery:maul", "mastery:javelin"]
    after = await player.play("level_up", choices=kinds, **level)
    assert _line(after, "Weapon mastery").endswith(": longsword, maul, javelin")
    assert "master" not in _line(after, "Still to choose")


# ── swaps ────────────────────────────────────────────────────────────────────


async def test_a_sorcerer_trades_a_cantrip_a_spell_and_a_metamagic(player: Player) -> None:
    await _climb(player, "sorcerer", 2)
    picks = CLIMBS["sorcerer"][1][3]
    after = await player.play(
        "level_up",
        character="Vala",
        swaps={"light": "true strike", "burning hands": "web", "subtle spell": "twinned spell"},
        **picks,
    )
    spells = _line(after, "Spells")
    assert "true-strike" in spells
    assert "web" in spells
    assert "light," not in spells
    assert "burning-hands" not in spells
    assert "twinned-spell" in after
    assert "subtle-spell" not in after


@pytest.mark.parametrize(
    ("class_name", "top", "swaps", "reason"),
    [
        ("wizard", 5, {"light": "mending"}, "lets them swap: nothing"),
        ("cleric", 5, {"command": "bless"}, "lets them swap: one cantrip"),
        ("sorcerer", 5, {"light": "mending", "message": "true strike"}, "one cantrip"),
        ("sorcerer", 5, {"light": "web"}, "can't take the place"),
        ("sorcerer", 5, {"shield": "wish"}, "can't take the place"),
        ("sorcerer", 5, {"bane": "sleep"}, "no 'bane' to swap"),
        # Thirsting Blade needs Pact of the Blade.
        ("warlock", 5, {"pact of the blade": "pact of the tome"}, "needs it"),
        ("warlock", 5, {"devils sight": "lifedrinker"}, "swap devils-sight for one of"),
        ("warlock", 11, {"circle of death": "forcecage"}, "can't take the place"),
    ],
)
async def test_a_swap_the_rules_do_not_allow_is_refused(
    player: Player, class_name: str, top: int, swaps: dict[str, str], reason: str
) -> None:
    await _climb(player, class_name, top)
    picks = CLIMBS[class_name][1].get(top + 1, {})
    refused = await player.denied("level_up", character="Vala", swaps=swaps, **picks)
    assert reason in refused


async def test_a_warlock_trades_an_arcanum(player: Player) -> None:
    await _climb(player, "warlock", 11)
    after = await player.play(
        "level_up",
        character="Vala",
        swaps={"circle of death": "eyebite", "devils sight": "misty visions"},
        **CLIMBS["warlock"][1][12],
    )
    assert "eyebite" in _line(after, "Mystic Arcanum")
    assert "circle-of-death" not in after
    assert "misty-visions" in after


async def test_a_traded_arcanum_stays_cast(player: Player) -> None:
    await _climb(player, "warlock", 11)
    await player.play("cast_or_use", character="Vala", spell="circle of death")
    after = await player.play(
        "level_up",
        character="Vala",
        swaps={"circle of death": "eyebite"},
        **CLIMBS["warlock"][1][12],
    )
    assert "used: eyebite (1 spent)" in after
    assert "no slot" in await player.denied("cast_or_use", character="Vala", spell="eyebite")
    await player.play("take_rest", kind="long")
    cast = await player.play("cast_or_use", character="Vala", spell="eyebite")
    assert "without a slot" in cast


async def test_a_pact_traded_away_takes_its_book_along(player: Player) -> None:
    await player.begin(CLIMBS["warlock"][0])
    book = [f"tome:{spell}" for spell in ("guidance", "light", "message", "alarm", "detect magic")]
    await player.play(
        "level_up",
        character="Vala",
        choices=["pact of the tome", "devils sight", *book],
        spells=["charm person"],
    )
    after = await player.play(
        "level_up",
        character="Vala",
        swaps={"pact of the tome": "pact of the chain"},
        **CLIMBS["warlock"][1][3],
    )
    assert "Book of Shadows:" not in after
    assert "guidance" not in _line(after, "Always prepared")


@pytest.mark.parametrize("order", [1, -1])
async def test_a_spell_of_the_book_traded_away_can_be_traded_for(
    player: Player, order: int
) -> None:
    book = [f"tome:{spell}" for spell in ("guidance", "light", "message", "alarm", "detect magic")]
    built = _with(CLIMBS["warlock"][0], 2, {"choices": ["pact-of-the-tome", "devils-sight", *book]})
    await player.begin(built)
    cantrip = built["spells"][0]
    trades = [("pact of the tome", "pact of the chain"), (cantrip, "guidance")][::order]
    after = await player.play(
        "level_up", character="Vala", swaps=dict(trades), **CLIMBS["warlock"][1][3]
    )
    assert "guidance" in _line(after, "Spells")
    assert "pact-of-the-chain" in after


async def test_a_pact_traded_for_asks_for_its_book(player: Player) -> None:
    await _climb(player, "warlock", 2)
    picks = CLIMBS["warlock"][1][3] | {"swaps": {"devils sight": "pact of the tome"}}
    refused = await player.denied("level_up", character="Vala", **picks)
    assert "Cantrip for the Book of Shadows, from any class: choose 3" in refused
    assert "Level 1 ritual for the Book of Shadows, from any class: choose 2" in refused
    book = [f"tome:{spell}" for spell in ("guidance", "light", "message", "alarm", "detect magic")]
    # One too many: the refusal still says what the book holds.
    extra = await player.denied(
        "level_up", character="Vala", choices=[*book, "tome:identify"], **picks
    )
    assert "Cantrip for the Book of Shadows, from any class: choose 3" in extra
    after = await player.play("level_up", character="Vala", choices=book, **picks)
    assert "detect-magic" in _line(after, "Book of Shadows")


async def test_a_bard_trades_a_magical_discovery(player: Player) -> None:
    await _climb(player, "bard", 6)
    picks = CLIMBS["bard"][1][7]
    after = await player.play(
        "level_up", character="Vala", swaps={"fireball": "spirit guardians"}, **picks
    )
    assert "spirit-guardians, guidance" in _line(after, "Magical Discoveries")


async def test_magic_initiate_spells_are_traded_in_any_class(player: Player) -> None:
    initiate = "magic-initiate:cleric:wis:guidance,sacred-flame:guiding-bolt"
    choices = [*BROM["choices"], "magic-initiate", initiate]
    await player.begin(BROM | {"class_levels": {"fighter": 6}, "choices": choices})
    after = await player.play(
        "level_up",
        character="Brom",
        choices=["archery"],
        swaps={"guiding bolt": "bless"},
    )
    assert "guidance, sacred-flame, bless" in _line(after, "Always prepared")
    refused = await player.denied(
        "level_up",
        character="Brom",
        choices=["asi:fighter:8:strength+2"],
        swaps={"guidance": "light", "bless": "bane"},
    )
    assert "swap: one Magic Initiate spell" in refused


async def test_each_swap_sees_the_ones_before_it(player: Player) -> None:
    initiate = "magic-initiate:cleric:wis:guidance,sacred-flame:guiding-bolt"
    built, climb = CLIMBS["warlock"]
    choices = [*built["choices"], "background:wisdom+2,charisma+1", initiate]
    await player.begin(built | {"background": "acolyte", "choices": choices, "spells": ["hex"]})
    before = await player.play("get_campaign", character="Vala")
    # Both can't become Bless: the prepared one would be lost.
    refused = await player.denied(
        "level_up", character="Vala", swaps={"guiding bolt": "bless", "hex": "bless"}, **climb[2]
    )
    assert "bless can't take the place of hex" in refused
    assert await player.play("get_campaign", character="Vala") == before
    after = await player.play(
        "level_up",
        character="Vala",
        swaps={"guiding bolt": "bless", "hex": "guiding bolt"},
        **climb[2],
    )
    assert "guiding-bolt" in _line(after, "Spells")
    assert "guidance, sacred-flame, bless" in _line(after, "Always prepared")


async def _as_saved_before(player: Player, database: Path, spell: str) -> None:
    """Campaigns from before level_up also list a spell that is always prepared
    among the chosen ones."""
    store = Store(database)
    row = store.load(player.code)
    row.campaign.characters[0].spells.append(spell)
    store.save(row)


async def test_an_old_campaign_does_not_trade_a_species_spell(
    player: Player, database: Path
) -> None:
    built, climb = CLIMBS["warlock"]
    for reached in range(2, 6):
        built = _with(built, reached, climb.get(reached, {}))
    spells = [spell for spell in built["spells"] if spell != "hellish-rebuke"]
    await player.begin(built | {"species": "tiefling-infernal", "spells": spells})
    await _as_saved_before(player, database, "hellish-rebuke")
    cast = await player.play("cast_or_use", character="Vala", spell="hellish rebuke")
    assert "without a slot" in cast
    swaps = {"hellish rebuke": "shield"}
    refused = await player.denied("level_up", character="Vala", swaps=swaps, **climb[6])
    assert "no 'hellish rebuke' to swap" in refused
    after = await player.play("level_up", character="Vala", **climb[6])
    assert "used: hellish-rebuke (1 spent)" in after
    cast = await player.play("cast_or_use", character="Vala", spell="hellish rebuke")
    assert "slot spent" in cast


async def test_an_old_campaign_trades_a_magic_initiate_spell(
    player: Player, database: Path
) -> None:
    initiate = "magic-initiate:cleric:wis:guidance,sacred-flame:guiding-bolt"
    choices = [*BROM["choices"], "magic-initiate", initiate]
    await player.begin(BROM | {"class_levels": {"fighter": 6}, "choices": choices})
    await _as_saved_before(player, database, "guiding-bolt")
    await player.play("cast_or_use", character="Brom", spell="guiding bolt")
    after = await player.play(
        "level_up", character="Brom", choices=["archery"], swaps={"guiding bolt": "bless"}
    )
    assert "guidance, sacred-flame, bless" in _line(after, "Always prepared")
    assert "guiding-bolt" not in after
    assert "used: bless (1 spent)" in after


async def test_a_fighter_trades_the_fighting_style(player: Player) -> None:
    await player.begin(BROM)
    after = await player.play(
        "level_up",
        character="Brom",
        choices=["asi:fighter:6:constitution+1,dexterity+1"],
        swaps={"defense": "archery"},
    )
    # Chain Mail 16 and a Shield 2, without the Defense feat's 1.
    assert "AC 18" in after


# ── spells ready to cast ─────────────────────────────────────────────────────


async def test_a_subclass_spell_is_cast_without_preparing_it(player: Player) -> None:
    await _climb(player, "cleric", 3)
    sheet = await player.play("get_campaign", character="Vala")
    assert "cure-wounds" not in _line(sheet, "Spells")
    assert "aid, cure-wounds, lesser-restoration, bless" in _line(sheet, "Always prepared")
    assert "one level 1 spell slot spent" in await player.play(
        "cast_or_use", character="Vala", spell="cure wounds"
    )
    await player.play("start_fight", monsters=["rat"])
    cast = await player.play("fight_action", action="cast_spell", spell="bless", targets=["Vala"])
    assert "Bless" in cast


async def test_a_spell_that_becomes_always_prepared_frees_its_place(player: Player) -> None:
    start, climb = CLIMBS["cleric"]
    spells = ["bless" if spell == "bane" else spell for spell in start["spells"]]
    await player.begin(start | {"spells": spells})
    await player.play("level_up", character="Vala", **climb[2])
    after = await player.play(
        "level_up", character="Vala", subclass="life", spells=["spiritual weapon", "silence"]
    )
    assert "bless" not in _line(after, "Spells")
    assert "bless" in _line(after, "Always prepared")


async def test_an_arcanum_is_cast_once_between_long_rests(player: Player) -> None:
    await _climb(player, "warlock", 11)
    for _ in range(2):
        cast = await player.play("cast_or_use", character="Vala", spell="circle of death")
        assert "without a slot" in cast
        assert "slot" in await player.denied(
            "cast_or_use", character="Vala", spell="circle of death"
        )
        await player.play("take_rest", kind="long")
    await player.play("start_fight", monsters=["ogre"])
    cast = await player.play(
        "fight_action", action="cast_spell", spell="circle of death", targets=["Ogre 1"]
    )
    assert "casts Circle Of Death." in cast
    assert "Circle of Death was cast without a slot, once until a Long Rest." in cast
    await player.play("end_fight", outcome="fled")
    assert "slot" in await player.denied("cast_or_use", character="Vala", spell="circle of death")


async def test_a_tiefling_casts_each_legacy_spell_once_without_a_slot(player: Player) -> None:
    await player.begin(BROM | {"species": "tiefling-infernal"})
    for spell in ("hellish rebuke", "darkness"):
        cast = await player.play("cast_or_use", character="Brom", spell=spell)
        assert "without a slot, once until a Long Rest" in cast
        assert "no slot" in await player.denied("cast_or_use", character="Brom", spell=spell)


async def test_elemental_affinity_gives_its_resistance(player: Player) -> None:
    await _climb(player, "sorcerer", 6)
    await player.play("change_hp", character="Vala", kind="damage", amount="10", damage_type="fire")
    assert await player.hp("Vala") == full_hp_in(await player.play("get_campaign")) - 5


@pytest.mark.parametrize(
    ("class_name", "level", "picks", "refused"),
    [
        ("fighter", 1, ["arcanum:wish"], "arcanum:wish"),
        ("fighter", 1, ["affinity:fire"], "affinity:fire"),
        ("fighter", 1, ["tome:guidance"], "tome:guidance"),
        ("fighter", 1, ["discovery:fireball"], "discovery:fireball"),
        ("fighter", 1, ["spell-mastery:shield"], "spell-mastery:shield"),
        ("fighter", 1, ["signature-spell:fireball"], "signature-spell:fireball"),
        ("fighter", 1, ["form:wolf"], "form:wolf"),
        ("warlock", 11, ["arcanum:wish"], "arcanum:wish"),
        ("warlock", 11, ["arcanum:eyebite"], "arcanum:circle-of-death"),
        ("sorcerer", 6, ["affinity:cold"], "affinity:fire"),
        ("bard", 6, ["discovery:wish"], "discovery:wish"),
        ("druid", 2, ["form:tyrannosaurus rex"], "form:tyrannosaurus-rex"),
        ("wizard", 18, ["spell-mastery:fireball"], "spell-mastery:fireball"),
        ("wizard", 20, ["signature-spell:bestow curse"], "signature-spell:bestow-curse"),
    ],
)
async def test_a_character_is_not_added_with_a_pick_it_has_no_room_for(
    player: Player, class_name: str, level: int, picks: list[str], refused: str
) -> None:
    built, climb = CLIMBS[class_name]
    for reached in range(2, level + 1):
        built = _with(built, reached, climb.get(reached, {}))
    await player.begin(built)
    before = await player.play("get_campaign")
    # First in line, so that a wrong name can't hide behind a room that is full.
    wrong = built | {"choices": [*picks, *built["choices"]]}
    reason = await player.denied("add_character", replaces="Vala", **wrong)
    assert f"no room for {refused}." in reason
    assert await player.play("get_campaign") == before


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("Winterbite", "mastery:winterbite: name the kind of weapon, mastery:longsword"),
        ("scimitar of speed", "name the kind of weapon, mastery:scimitar"),
        ("flame tongue", "'flame-tongue' is not a weapon with a mastery property"),
        ("chain mail", "'chain-mail' is not a weapon with a mastery property"),
    ],
)
async def test_only_an_ordinary_kind_of_weapon_is_mastered(
    player: Player, name: str, reason: str
) -> None:
    await player.begin()
    await player.play(
        "create_item",
        name="Winterbite",
        description="Rime on the blade.",
        kind="weapon",
        rarity="common",
        base="longsword",
    )
    fighter = BROM | {"choices": [*BROM["choices"], f"mastery:{name}"]}
    assert reason in await player.denied("add_character", **fighter)
    await player.play("add_character", **BROM)
    assert reason in await player.denied("level_up", character="Brom", choices=[f"mastery:{name}"])


async def test_choices_are_named_in_whole_words(player: Player) -> None:
    await _climb(player, "druid", 6)
    asked = await player.denied("level_up", character="Vala")
    assert "- Elemental Fury: choose 1" in asked
    await player.begin(BROM | {"species": "goliath"})
    asked = await player.denied("level_up", character="Brom")
    assert "1 for Goliath option, in `choices`, by name" in asked


async def test_a_beast_made_by_magic_is_no_form(player: Player) -> None:
    await _climb(player, "druid", 7)
    asked = await player.denied("level_up", character="Vala")
    offered = next(line for line in asked.splitlines() if "Beast form" in line)
    assert "giant-badger" in offered  # and at level 8 the flying ones too
    assert "giant-bat" in offered
    for made in ("giant-fly", "giant-insect", "goat-of-traveling", "phantom-steed"):
        assert made not in offered
        refused = await player.denied("level_up", character="Vala", choices=[f"form:{made}"])
        assert f"{made} is made by a spell or a magic item" in refused


@pytest.mark.parametrize(("kind", "pushes"), [("pike", True), ("longsword", False)])
async def test_a_homebrew_weapon_is_mastered_as_the_one_it_is_based_on(
    player: Player, dice: Callable[[int], None], kind: str, pushes: bool
) -> None:
    """SRD 5.2 Push, the Pike's mastery property: "you can push the creature up to
    10 feet straight away from yourself"."""
    dice(5)
    fighter = BROM | {"equipment": ["chain mail"], "choices": ["defense", f"mastery:{kind}"]}
    await player.begin(fighter | {"background": None})
    pike = {"name": "Winterbite", "description": "Rime.", "kind": "weapon", "rarity": "rare"}
    await player.play("create_item", **pike, base="pike", bonus=3)
    await player.play("change_inventory", character="Brom", gain={"Winterbite": 1})
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    told = ""
    while "hits" not in told:
        told = await player.play(
            "fight_action", action="attack", weapon="Winterbite", targets=["Ogre 1"]
        )
    assert ("Ogre 1 is pushed" in told) == pushes, told


async def test_masteries_saved_among_the_picks_become_the_engines_choices(
    player: Player, database: Path
) -> None:
    """The server kept them itself before the engine had a choice for them."""
    await player.begin(BROM)
    store = Store(database)
    row = store.load(player.code)
    state = row.campaign.model_dump_json()
    # A Staff was a kind of its own. The engine counts it as a Quarterstaff.
    old = state.replace('"picks":[]', '"picks":["mastery:longsword","mastery:staff"]')
    assert old != state
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE campaigns SET state = ?", (old,))
    shown = await player.play("get_campaign")
    assert _line(shown, "Weapon mastery").endswith(": longsword, quarterstaff")
    assert "2 for kind of weapon to master" in _line(shown, "Still to choose")
    await player.play("start_fight", monsters=["commoner"])
    await player.play("fight_action", action="dodge")
    await player.play("end_fight")
    picks = ["asi:fighter:6:strength+2", "mastery:pike", "mastery:maul"]
    after = await player.play("level_up", character="Brom", choices=picks)
    assert _line(after, "Weapon mastery").endswith(": longsword, quarterstaff, pike, maul")


async def test_a_barbarian_fighter_masters_a_bow(player: Player) -> None:
    """Only the Barbarian's own weapons have to be Melee ones."""
    both = {"class_levels": {"fighter": 1, "barbarian": 1}, "subclass": None}
    await player.begin(BROM | both | {"choices": ["mastery:longbow", "mastery:maul"]})
    assert "longbow, maul" in await player.play("get_campaign", character="Brom")


@pytest.mark.parametrize(
    ("second", "masteries", "reason"),
    [
        ("wizard", ["shortbow"], "no Weapon Mastery feature of the build covers 'shortbow'"),
        ("rogue", ["shortbow", "longbow", "sling"], "rogue may choose 2 kinds of weapons"),
    ],
)
async def test_a_barbarians_own_masteries_stay_melee(
    player: Player, second: str, masteries: list[str], reason: str
) -> None:
    both = {"class_levels": {"barbarian": 1, second: 1}, "subclass": None}
    picks = [f"mastery:{weapon}" for weapon in masteries]
    scores = {"ability_scores": dict.fromkeys(BROM["ability_scores"], 13)}
    brom = BROM | both | scores | {"score_method": "rolled"}
    await player.begin()
    assert reason in await player.denied("add_character", **(brom | {"choices": picks}))


async def test_a_new_fighter_masters_a_bow_beside_a_barbarians_weapons(player: Player) -> None:
    await player.begin(
        BROM
        | {"class_levels": {"barbarian": 1}, "subclass": None, "background": None}
        | {"choices": ["mastery:pike"]}
    )
    # One of the Barbarian's two places is still open, and only for a Melee weapon.
    fighter = {"character": "Brom", "class_name": "fighter"}
    ranged = [f"mastery:{weapon}" for weapon in ("longbow", "shortbow", "sling", "dart")]
    refused = await player.denied("level_up", choices=["defense", *ranged], **fighter)
    assert "fighter may choose 3 kinds of weapons" in refused
    masteries = ["mastery:maul", "mastery:club", "mastery:dagger", "mastery:longbow"]
    after = await player.play("level_up", choices=["defense", *masteries], **fighter)
    assert "pike, maul, club, dagger, longbow" in _line(after, "Weapon mastery")


async def test_magical_discoveries_go_by_the_bard_level(player: Player) -> None:
    levels = {"class_levels": {"warlock": 9, "bard": 6}, "subclass": "lore"}
    vala = CLIMBS["warlock"][0] | levels
    await player.begin(vala | {"choices": ["discovery:fireball", "discovery:guidance"]})
    # A Warlock 9 has level 5 slots, and a Bard 6 goes up to level 3 spells.
    reason = await player.denied(
        "add_character", replaces="Vala", **(vala | {"choices": ["discovery:cone of cold"]})
    )
    assert "no room for discovery:cone-of-cold." in reason


def full_hp_in(text: str) -> int:
    return int(text.partition(" HP")[0].rpartition("/")[2])


# ── more than one class ──────────────────────────────────────────────────────


async def test_a_fighter_takes_up_a_second_class(player: Player) -> None:
    kinds = [f"mastery:{weapon}" for weapon in ("longsword", "javelin", "pike", "maul")]
    await player.begin(BROM | {"choices": [*BROM["choices"], *kinds]})
    refused = await player.denied("level_up", character="Brom", class_name="rogue")
    # SRD 5.2, Rogue as a new class: one skill, and what every Rogue 1 has.
    assert "Skill proficiency (Rogue): choose 1" in refused
    assert "Skill for Expertise (Rogue): choose 2" in refused
    assert "Kind of weapon to master: choose 2" in refused
    after = await player.play(
        "level_up",
        character="Brom",
        class_name="rogue",
        choices=[
            "skill:stealth",
            "expertise:stealth",
            "expertise:athletics",
            "mastery:rapier",
            "mastery:dagger",
        ],
    )
    assert "Fighter 5 / Rogue 1" in after
    # A d8's fixed value and Constitution 15.
    assert "44 to 51" in after
    assert "5/5 d10" in after
    assert "1/1 d8" in after
    assert "class_name" in await player.denied("level_up", character="Brom")


async def test_a_new_wizard_starts_a_spellbook(player: Player) -> None:
    clever = BROM["ability_scores"] | {"int": 13}
    await player.begin(BROM | {"ability_scores": clever, "score_method": "rolled"})
    refused = await player.denied("level_up", character="Brom", class_name="wizard")
    # A Wizard 1: three cantrips, six spells in the book, four prepared.
    assert _asked(refused) == 3 + 6 + 4
    book = ["shield", "sleep", "mage armor", "alarm", "grease", "thunderwave"]
    after = await player.play(
        "level_up",
        character="Brom",
        class_name="wizard",
        spells=["fire bolt", "light", "mage hand", *book[:4]],
        spellbook=book,
    )
    assert "spell slots level 1: 2/2" in after
    assert "thunderwave" in _line(after, "Spellbook")


WISER = {"ability_scores": MIRA["ability_scores"] | {"wis": 13}, "score_method": "rolled"}


@pytest.mark.parametrize(
    ("character", "class_name", "reason"),
    [
        (BROM, "wizard", "Wizard needs Intelligence of 13 or more"),
        (BROM, "paladin", "Paladin needs Charisma and Strength of 13 or more"),
        (MIRA | WISER, "cleric", "Wisdom"),
    ],
)
async def test_a_class_out_of_reach_is_refused(
    player: Player, character: dict[str, Any], class_name: str, reason: str
) -> None:
    await player.begin(character)
    refused = await player.denied("level_up", character=character["name"], class_name=class_name)
    assert reason in refused


async def test_a_second_subclass_is_refused(player: Player) -> None:
    await player.begin(BROM | {"class_levels": {"fighter": 5, "rogue": 2}})
    refused = await player.denied("level_up", character="Brom", class_name="rogue")
    assert "keeps one for each character" in refused
    assert "asi:fighter:6" in await player.denied(
        "level_up", character="Brom", class_name="fighter"
    )
