"""Every SRD monster fights through the server to an end."""

from __future__ import annotations

import pytest

from glitnir_mcp import srd
from tests.conftest import BROM, Player
from tests.test_fights import foes, turn

MONSTERS = sorted(slug for category, slug, _ in srd._index() if category == "monsters")
CHAMPION = BROM | {
    "class_levels": {"fighter": 20},
    "equipment": ["plate armor", "longsword", "shield", "longbow"],
}
ROUNDS = 6


@pytest.mark.parametrize("slug", MONSTERS)
async def test_a_monster_fights_to_an_end(player: Player, slug: str) -> None:
    await player.begin(CHAMPION)
    text = await player.play("start_fight", monsters=[slug], distance_ft=5)
    for _ in range(ROUNDS * 5):
        if turn(text) is None:
            break
        away, foe = foes(text)[0]
        result = await player.client.call_tool(
            "fight_action",
            {
                "campaign": player.code,
                "action": "attack",
                "weapon": "longsword" if away <= 5 else "longbow",
                "targets": [foe],
            },
        )
        text = result.content[0].text
        if result.is_error:
            # Out of reach, out of attacks, Incapacitated: pass the turn.
            assert "It is still" in text, text
            text = await player.play("fight_action", action="end_turn")
    if turn(text) is not None:
        text = await player.play("end_fight")
    assert "The fight is" in text
