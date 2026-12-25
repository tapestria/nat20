"""One rule for finding a creature by its name, in every tool."""

from __future__ import annotations

from collections.abc import Callable

from tests.conftest import BROM, MIRA, Player
from tests.test_told_in_a_fight import turn_of

Dice = Callable[[int], None]
BRENNA = BROM | {"name": "Brenna Ironvow"}


async def test_a_first_name_does_in_every_tool(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BRENNA, {**MIRA, "name": "Mira Vale"})
    await player.play("save_npc", name="Tomas Reed", stat_block="guard", secrets="He owes money.")
    for name in ("Brenna", "brenna ironvow", "Ironvow"):
        check = await player.play(
            "make_check", character=name, kind="skill", name="athletics", dc=10
        )
        assert "Brenna Ironvow" in check
    assert "Tomas Reed" in await player.play(
        "make_check", character="Tomas", kind="skill", name="athletics", dc=10
    )
    assert "Tomas Reed" in await player.play(
        "make_check", character="Mira", kind="skill", name="stealth", against="Tomas"
    )
    assert "He owes money." in await player.play("get_campaign", npc="Tomas")
    # A new NPC of the same first name is a new one.
    await player.play("save_npc", name="Tomas Ash", stat_block="commoner")
    for refused in (
        {"tool": "get_campaign", "npc": "Tomas"},
        {"tool": "make_check", "character": "Tomas", "kind": "skill", "name": "athletics"},
        {"tool": "start_fight", "monsters": ["ogre"], "allies": ["Tomas"]},
    ):
        tool = refused.pop("tool")
        reason = await player.denied(tool, **refused)
        assert "More than one creature is called 'Tomas': Tomas Reed, Tomas Ash." in reason
    await player.play("remove_creation", kind="npc", name="Tomas Ash")

    text = await player.play(
        "start_fight", monsters=["ogre"], allies=["Tomas"], characters=["Brenna"], distance_ft=60
    )
    assert "Tomas Reed" in text
    await turn_of(player, "Brenna Ironvow")
    reason = await player.denied("fight_action", action="dodge", character="Tomas")
    assert "It is Brenna Ironvow's turn, not Tomas's." in reason
    check = await player.play(
        "make_check", character="Brenna", kind="skill", name="athletics", dc=10
    )
    assert "Brenna Ironvow" in check
    text = await player.play("fight_action", action="dodge", character="Brenna")
    assert "Brenna Ironvow takes the Dodge action" in text


async def test_a_stat_block_comes_before_a_first_name(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Guard Tomas", stat_block="commoner")
    text = await player.play("make_check", character="guard", kind="skill", name="athletics", dc=10)
    assert "Tomas" not in text
    text = await player.play("start_fight", monsters=["guard"], distance_ft=60)
    assert "Guard 1" in text and "Tomas" not in text


async def test_a_name_that_fits_two_in_a_fight(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BRENNA, {**MIRA, "name": "Brenna Vale"})
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    reason = await player.denied("fight_action", action="dodge", character="Brenna")
    assert "More than one creature is called 'Brenna': " in reason
    assert "Brenna Ironvow" in reason and "Brenna Vale" in reason
    check = {"character": "Brenna", "kind": "skill", "name": "athletics", "dc": 10}
    assert "More than one creature is called 'Brenna'" in await player.denied("make_check", **check)


async def test_what_cannot_be_undone_takes_the_full_name(player: Player) -> None:
    """The secrets that a wrong guess writes over, or removes, are gone."""
    await player.begin(BROM)
    npc = {"stat_block": "guard", "secrets": "He owes money."}
    await player.play("save_npc", name="Tomas Reed", **npc)
    for changed in ({"secrets": "Nothing."}, {"new_name": "Tom"}, {"attitude": "hostile"}):
        reason = await player.denied("save_npc", name="Tomas", **changed)
        assert "No NPC here is called 'Tomas' in full. NPCs: Tomas Reed." in reason
    reason = await player.denied("remove_creation", kind="npc", name="Tomas")
    assert "called 'Tomas' in full. NPCs: Tomas Reed." in reason
    reason = await player.denied("add_character", **MIRA, replaces="Tomas")
    assert "To make Tomas Reed a player's character, give the full name in `replaces`" in reason
    assert "He owes money." in await player.play("get_campaign", npc="Tomas")
    await player.play("save_npc", name="tomas reed", attitude="friendly")
    assert "Removed Tomas Reed" in await player.play(
        "remove_creation", kind="npc", name="tomas reed"
    )


async def test_a_stat_block_is_nobodys_name(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Old Wolf Hanna", stat_block="commoner")
    before = await player.play("get_campaign", npc="Hanna")
    for tool, wanted in (
        ("change_hp", {"character": "wolf", "kind": "damage", "amount": "1"}),
        ("change_inventory", {"character": "wolf", "gain": {"rope": 1}}),
        ("get_campaign", {"npc": "wolf"}),
    ):
        assert "Hanna" not in (await player.denied(tool, **wanted)).partition("NPCs: ")[0]
    assert await player.play("get_campaign", npc="Hanna") == before
    assert "Old Wolf Hanna" in await player.play(
        "change_hp", character="Hanna", kind="damage", amount="1"
    )


async def test_a_part_of_a_heros_name_is_no_foes(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin({**MIRA, "name": "Mira Stone"})
    await player.play("start_fight", monsters=["stone giant"], distance_ft=60)
    await turn_of(player, "Mira Stone")
    text = await player.play("fight_action", action="dodge", character="Stone")
    assert "Mira Stone takes the Dodge action" in text


async def test_whoever_stands_comes_before_the_fallen(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM)
    await player.play("save_npc", name="Sniv", stat_block="commoner")
    await player.play("save_npc", name="Sniv the Elder", stat_block="commoner")
    await player.play("start_fight", monsters=["Sniv the Elder", "Sniv"], distance_ft=5)
    await turn_of(player, "Brom")
    await player.play(
        "make_ruling",
        target="Sniv",
        kind="damage",
        dice="20d10",
        damage_type="bludgeoning",
        reason="A beam falls on the two of them.",
    )
    # The full name is still the fallen one's.
    said = await player.denied("fight_action", action="attack", targets=["Sniv"])
    assert "Elder" not in said.partition("\n")[0]


async def test_a_word_means_who_still_stands(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM)
    await player.play("save_npc", name="Snaga Goblin", stat_block="goblin warrior")
    await player.play(
        "start_fight", monsters=["Snaga Goblin", "goblin warrior", "ogre"], distance_ft=5
    )
    await turn_of(player, "Brom")
    await player.play(
        "make_ruling",
        target="Goblin Warrior 1",
        kind="damage",
        dice="20d10",
        damage_type="bludgeoning",
        reason="A beam falls on the goblin.",
    )
    text = await player.play(
        "fight_action", action="attack", weapon="longsword", targets=["goblin"]
    )
    assert "Snaga Goblin" in text
