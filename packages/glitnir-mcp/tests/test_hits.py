"""What a monster's hit does besides damage: applied, or quoted for the storyteller."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest

from tests.conftest import BROM, Player

Dice = Callable[[int], None]


async def struck(player: Player, dice: Dice, foe: str, *, away: int = 5) -> str:
    """The reply in which ``foe`` first hits Brom, with other dice until it does."""
    for seed in range(1, 40):
        dice(seed)
        text = await player.play("start_fight", monsters=[foe], distance_ft=away)
        for _ in range(3):
            if re.search(r"attacks Brom: rolls \d+, (hits|CRITS)", text):
                return text
            text = await player.play("fight_action", action="end_turn")
        await player.play("end_fight")
    raise AssertionError(f"{foe} never hit")


async def test_a_wolfs_bite_knocks_prone(player: Player, dice: Dice) -> None:
    await player.begin(BROM)
    text = await struck(player, dice, "wolf")
    assert "Brom is now prone." in text
    assert re.search(r"- Brom: .*, prone", text), text
    assert "also says" not in text


async def test_a_monster_made_from_a_wolf_does_too(player: Player, dice: Dice) -> None:
    await player.begin(BROM)
    made = await player.play(
        "create_monster",
        name="Gate Hound",
        description="A hound of black iron.",
        based_on="wolf",
        hit_points=40,
    )
    assert "any condition" not in made
    assert "Brom is now prone." in await struck(player, dice, "gate hound")


@pytest.mark.parametrize(
    ("foe", "applied"),
    [("crocodile", ["grappled", "restrained"]), ("wyvern", ["poisoned"])],
)
async def test_what_a_hit_gives_shows_on_the_target(
    player: Player, dice: Dice, foe: str, applied: list[str]
) -> None:
    await player.begin(BROM)
    text = await struck(player, dice, foe)
    for condition in applied:
        assert f"Brom is now {condition}." in text


async def test_what_the_rules_leave_open_is_quoted_as_it_hits(player: Player, dice: Dice) -> None:
    await player.begin(BROM)
    text = await struck(player, dice, "boar", away=30)
    [quoted] = re.findall(r"Boar 1's Gore also says, for Brom: (.*)", text)
    assert "moved 20+ feet straight toward it immediately before the hit" in quoted
    assert "3 (1d6) Piercing damage and has the Prone condition" in quoted
    assert "make_ruling" in text
    assert "is now prone" not in text


async def test_the_same_text_is_quoted_once_in_a_reply(player: Player, dice: Dice) -> None:
    await player.begin(BROM)
    for seed in range(1, 60):
        dice(seed)
        text = await player.play("start_fight", monsters=["boar"] * 3, distance_ft=5)
        told: list[Any] = re.findall(r".* also says, for Brom: (.*)", text)
        await player.play("end_fight")
        if len(told) > 1:
            break
    assert told[0].startswith("If the target")
    assert set(told[1:]) == {"as above."}


TOUGH = BROM | {"class_levels": {"fighter": 9}}


async def after(player: Player, dice: Dice, foe: str, told: str, *, away: int = 5) -> str:
    """The reply in which ``told`` first shows, passing Brom's turns."""
    for seed in range(1, 60):
        dice(seed)
        text = await player.play("start_fight", monsters=[foe], distance_ft=away)
        for _ in range(4):
            if told in text:
                return text
            if "turn: has" not in text:
                break
            text = await player.play("fight_action", action="end_turn")
        if "The fight is " not in text:
            await player.play("end_fight")
        await player.play("take_rest", kind="long")
    raise AssertionError(f"{foe}: never {told!r}")


async def test_the_text_of_a_legendary_action_is_quoted(player: Player, dice: Dice) -> None:
    await player.begin(BROM | {"class_levels": {"fighter": 20}})
    text = await after(player, dice, "adult gold dragon", "Banish also says", away=30)
    assert "until the start of the adult gold dragon's next turn" in text


async def test_what_the_damage_replaces_is_not_quoted(player: Player, dice: Dice) -> None:
    """SRD 5.2 Incubus, Nightmare: Unconscious with 20 Hit Points or fewer,
    "Otherwise, the target takes 18 (4d8) Psychic damage"."""
    await player.begin(TOUGH)
    for seed in range(1, 40):
        dice(seed)
        text = await player.play("start_fight", monsters=["incubus"], distance_ft=30)
        if "The fight is " not in text:
            await player.play("end_fight")
        if hurt := re.search(r"Brom rolls a wis save: .* fails\.\nBrom takes \d+ psychic", text):
            break
    assert hurt, text
    assert "Nightmare also says" not in text


async def test_a_condition_without_an_end_is_named_as_the_fight_closes(
    player: Player, dice: Dice
) -> None:
    """SRD 5.2 Basilisk, Petrifying Gaze: "Second Failure: The target has the
    Petrified condition instead of the Restrained condition." """
    await player.begin(TOUGH)
    text = await after(player, dice, "basilisk", "Brom is now petrified.")
    closed = text if "The fight is " in text else await player.play("end_fight")
    assert re.search(r"- Brom: .* Still .*petrified", closed), closed
    assert "stays until something in the story ends it" in closed


async def test_a_fight_that_leaves_nothing_behind_says_nothing_of_it(
    player: Player, dice: Dice
) -> None:
    dice(1)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["wolf"], distance_ft=60)
    closed = await player.play("end_fight")
    assert "Still" not in closed
    assert "aren't kept outside a fight" not in closed


@pytest.mark.parametrize(
    ("monster", "says"),
    [
        ("will-o-wisp", "regains 10 (3d6) Hit Points"),
        ("aboleth", "regains 5 (1d10) Hit Points"),
        ("stone giant", "reduces the damage it takes from the attack by 11 (1d10 + 6), and"),
        ("stone giant", "Failure: 11 (1d10 + 6) Force damage."),
        ("frost giant", "gains 16 (2d10 + 5) Temporary Hit Points and has Advantage"),
        ("otyugh", "Constitution Saving Throw: DC 15."),
    ],
)
async def test_a_stat_block_reads_with_its_numbers(player: Player, monster: str, says: str) -> None:
    text = await player.call("get_srd_entry", category="monsters", name=monster)
    assert says in text
