"""What a call is told whose arguments are wrong."""

from __future__ import annotations

from typing import Any

import pytest

from .conftest import BROM, MIRA, Player

FIREBALL = {"action": "cast_spell", "spell": "fireball", "targets": ["Ogre 1"]}


@pytest.mark.parametrize(
    ("argument", "hint"),
    [
        ("Preview", "fight_action has no argument `Preview`. Did you mean `preview`?"),
        ("dry_run", "It takes campaign, action, character, targets"),
    ],
)
async def test_an_argument_that_does_not_exist_casts_nothing(
    player: Player, argument: str, hint: str
) -> None:
    await player.begin(MIRA)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, surprised="foes")
    before = await player.play("get_campaign")
    reason = await player.denied("fight_action", **FIREBALL, **{argument: True})
    assert hint in reason
    assert reason.endswith("Nothing was done.")
    assert await player.play("get_campaign") == before


@pytest.mark.parametrize(
    ("tool", "arguments", "lines"),
    [
        (
            "start_fight",
            {"monsters": ["wolf"], "map": "moon"},
            ["`map` must be 'open-field', 'forest-road', "],
        ),
        ("start_fight", {}, ["`monsters` is missing."]),
        (
            "fight_action",
            {"action": "attack", "targets": ["Ogre 1", 7], "slot_level": 12},
            [
                "`targets[1]` must be a valid string.",
                "`slot_level` must be less than or equal to 9.",
            ],
        ),
        (
            "change_inventory",
            {"character": "Brom", "gain": {"rope": -1}},
            ["`gain.rope` must be greater than or equal to 1."],
        ),
        (
            "create_monster",
            {
                "name": "Spitter",
                "based_on": "wolf",
                "description": "",
                "attacks": [{"name": "Spit", "damage": ["1d6 acid"], "range": 60}],
            },
            ["`attacks[0]`: It has no argument `range`. Did you mean `range_ft`?"],
        ),
    ],
)
async def test_a_wrong_argument_is_named_with_what_it_can_be(
    player: Player, tool: str, arguments: dict[str, Any], lines: list[str]
) -> None:
    await player.begin(BROM)
    reason = await player.denied(tool, **arguments)
    said = reason.splitlines()
    assert said[-1] == "Nothing was done."
    assert len(said) == len(lines) + 1
    for line, start in zip(said, lines, strict=False):
        assert line.startswith(start)
