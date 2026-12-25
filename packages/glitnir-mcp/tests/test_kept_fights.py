"""A fight goes on from memory, and nobody can tell: a fight's record is enough without it."""

from __future__ import annotations

import asyncio
import pickle
import random
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from dnd5e_engine.testing import registry

from glitnir_mcp import battle, srd
from glitnir_mcp.campaign import Fight
from glitnir_mcp.kept import SHELF, Shelf
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store
from tests.conftest import BROM, MIRA, Player, playing

Dice = Callable[[int], None]
WARDED = MIRA | {
    "class_levels": {"wizard": 9},
    "spells": [
        *("fire bolt", "shield", "counterspell", "fireball", "web", "haste", "hold person"),
        *("polymorph", "misty step", "summon dragon"),
    ],
}
FOES = ["ogre", "mage", "werewolf", "giant spider", "dire wolf", "young red dragon", "priest"]


@pytest.fixture(autouse=True)
def _empty_shelf() -> None:
    SHELF.clear()


@pytest.fixture
def acted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every action the engine plays, also the ones played again."""
    played: list[str] = []
    act = battle.Battle.act

    async def counted(self: battle.Battle, command: battle.Command) -> None:
        played.append(command.intent.intent_type)
        await act(self, command)

    monkeypatch.setattr(battle.Battle, "act", counted)
    return played


def _any_call(rng: random.Random) -> tuple[str, dict[str, Any]]:
    """One thing a player could ask for, possible or not."""
    foe = [rng.choice(FOES).title()]
    friend = [rng.choice(["Brom", "Mira"])]
    acts: list[dict[str, Any]] = [
        *[{"action": "end_turn"}] * 4,
        *[{"action": "attack", "targets": foe}] * 3,
        *[{"action": "move", "targets": foe}] * 2,
        {"action": "move", "cell": f"{rng.randrange(16)},{rng.randrange(10)}"},
        {"action": rng.choice(["dodge", "dash", "hide", "stand_up", "escape_grapple"])},
        {"action": rng.choice(["grapple", "shove"]), "targets": foe},
        {"action": "help", "targets": rng.choice([foe, friend])},
        {"action": "use_item", "item": "potion of healing", "targets": friend},
        {"action": "use_feature", "feature": rng.choice(["second-wind", "action-surge"])},
        {"action": "cast_spell", "spell": rng.choice(["haste", "misty step"]), "targets": friend},
        {"action": "cast_spell", "spell": "polymorph", "targets": friend, "form": "giant ape"},
        {"action": "cast_spell", "spell": "summon dragon"},
        *(
            {"action": "cast_spell", "spell": spell, "targets": foe, "preview": preview}
            for spell in ("fire bolt", "fireball", "web", "hold person")
            for preview in (False, rng.random() < 0.3)
        ),
    ]
    ruling = {"target": rng.choice([*foe, *friend]), "reason": "The roof comes down"}
    hurt = {"kind": "damage", "dice": "2d6", "damage_type": "bludgeoning"}
    others = [
        ("get_campaign", {}),
        ("make_ruling", ruling | hurt),
        ("make_ruling", ruling | {"kind": "condition", "condition": "prone"}),
    ]
    return rng.choice(others) if rng.random() < 0.15 else ("fight_action", rng.choice(acts))


async def _played(database: Path, code: str, seed: int, *, forgetful: bool) -> list[str]:
    """All a campaign says over one fight, and how it is saved after every call."""
    rng, told = random.Random(seed), []
    async with playing(create_server(Store(database))) as player:

        async def call(tool: str, arguments: dict[str, Any]) -> str:
            if forgetful:
                SHELF.clear()
            result = await player.client.call_tool(tool, {"campaign": code} | arguments)
            text = str(result.content[0].text)
            assert "Something went wrong" not in text
            told.append(text)
            told.append(Store(database).load(code).campaign.model_dump_json())
            return text

        start = {"monsters": rng.sample(FOES, 2), "distance_ft": rng.choice([5, 30])}
        text = await call("start_fight", start)
        for _ in range(45):
            if "WAITS FOR A PLAYER" in text:
                await call("fight_action", {"action": "end_turn"})
                await call("get_campaign", {})
                answer = rng.choice(["react", "react", "no_reaction"])
                text = await call("fight_action", {"action": answer})
            elif "The fight is over" in text:
                break
            else:
                text = await call(*_any_call(rng))
        await call("end_fight", {})
    return told


@pytest.mark.parametrize("seed", range(6))
async def test_a_random_fight_goes_on_as_if_played_from_its_start(
    player: Player, database: Path, tmp_path: Path, dice: Dice, acted: list[str], seed: int
) -> None:
    await player.begin(BROM | {"class_levels": {"fighter": 9}}, WARDED)
    with closing(sqlite3.connect(database)) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    again = tmp_path / "again.db"
    shutil.copy(database, again)
    dice(seed)
    from_memory = await _played(database, player.code, seed, forgetful=False)
    spared, _ = len(acted), acted.clear()
    assert await _played(again, player.code, seed, forgetful=True) == from_memory
    assert spared < len(acted) / 2


async def test_an_action_plays_only_itself(player: Player, dice: Dice, acted: list[str]) -> None:
    dice(4)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    for _ in range(4):
        await player.play("fight_action", action="end_turn")
        await player.play("get_campaign")
        await player.denied("fight_action", action="attack", targets=["Nobody"])
    assert acted == ["pass"] * 4


async def test_an_answer_plays_only_the_action_it_belongs_to(
    player: Player, dice: Dice, acted: list[str]
) -> None:
    dice(1)
    await player.begin(WARDED)
    text = await player.play("start_fight", monsters=["wolf", "wolf"], distance_ft=5)
    answers = 0
    while "The fight is over" not in text:
        acted.clear()
        if "WAITS FOR A PLAYER" not in text:
            text = await player.play("fight_action", action="end_turn")
            assert acted == ["pass"]
            continue
        text = await player.play("fight_action", action="react")
        answers += 1
        assert acted in ([], ["pass"] * 2)  # to see the question, and to go on from it
    assert answers


async def test_calls_at_once_each_play_on_what_was_saved(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    ended = [player.play("fight_action", action="end_turn") for _ in range(4)]
    await asyncio.gather(*ended, player.play("save_npc", name="Tomas", stat_block="guard"))
    from_memory = await player.play("get_campaign")
    SHELF.clear()
    assert await player.play("get_campaign") == from_memory


async def test_an_older_database_is_not_played_on_from_the_newer_fight(
    player: Player, database: Path, dice: Dice
) -> None:
    dice(4)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    before = await player.play("get_campaign")
    with closing(sqlite3.connect(database)) as db, closing(sqlite3.connect(":memory:")) as copy:
        db.backup(copy)
        await player.play("fight_action", action="end_turn")
        copy.backup(db)
    assert await player.play("get_campaign") == before
    from_memory = await player.play("fight_action", action="dodge")
    shown = await player.play("get_campaign")
    SHELF.clear()
    assert await player.play("get_campaign") == shown
    assert "Dodge" in from_memory


async def test_homebrew_that_is_not_in_the_fight_changes_nothing(
    player: Player, dice: Dice, acted: list[str]
) -> None:
    """An account may have hundreds, from all its campaigns."""
    dice(4)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    for _ in range(3):
        await player.play("fight_action", action="end_turn")
    wolf = {"name": "Frost Wolf", "based_on": "wolf", "description": "A wolf of rime."}
    await player.play("create_monster", **wolf)
    acted.clear()
    await player.play("fight_action", action="end_turn")
    assert acted == ["pass"]


async def test_a_fight_that_is_over_leaves_the_memory(player: Player) -> None:
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    assert SHELF._fights
    await player.play("end_fight")
    assert not SHELF._fights


@pytest.mark.parametrize(
    "error", [pickle.PicklingError, TypeError, AttributeError, RecursionError, ValueError]
)
@pytest.mark.parametrize("broken", ["freeze_combat", "thaw_combat"])
async def test_a_fight_that_cannot_be_kept_is_played_from_its_start(
    player: Player,
    dice: Dice,
    acted: list[str],
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
    error: type[Exception],
) -> None:
    def fails(*_: object, **__: object) -> None:
        raise error("no")

    dice(4)
    await player.begin(BROM)
    monkeypatch.setattr(battle, broken, fails)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60)
    for turn in range(1, 4):
        acted.clear()
        text = await player.play("fight_action", action="end_turn")
        assert "Brom's turn" in text
        assert acted == ["pass"] * turn
    assert not registry


def test_the_fights_in_memory_have_a_size_together() -> None:
    fight = Fight.model_validate(
        {"rules": "", "seed": 0, "party": [], "foes": [], "scene": {"width": 5, "height": 5}}
    )
    noise = random.Random(1).randbytes(1000)
    small = Shelf(most_bytes=3500)
    for seed in range(20):
        small.keep(fight.model_copy(update={"seed": seed}), 0, 0, noise)
        small.find(fight.model_copy(update={"seed": 0}))
    left = [n for n in range(20) if small.find(fight.model_copy(update={"seed": n}))]
    assert left == [0, 18, 19]  # the ones last used
    small.keep(fight.model_copy(update={"seed": 19}), 0, 0, noise)
    assert small._size == sum(len(kept.packed) for kept in small._fights.values()) <= 3500


def test_a_change_to_homebrew_in_the_fight_has_it_played_from_its_start() -> None:
    """The engine reads homebrew while it plays, and a fight's record only names it."""
    foe = {"entity_id": "mon:1", "entity_type": "Monster", "name": "", "initiative": 1}
    foe |= {"hp_current": 9, "hp_max": 9, "zone_id": "", "monster_template_slug": "frost-wolf"}
    fight = Fight.model_validate(
        {"rules": "", "seed": 0, "party": [], "scene": {"width": 5, "height": 5}} | {"foes": [foe]}
    )
    wolf = srd.lookup("monsters", "wolf").model_copy(update={"slug": "frost-wolf"})
    other = wolf.model_copy(update={"slug": "ash-wolf"})
    shelf = Shelf()
    try:
        srd.use_monsters([wolf])
        shelf.keep(fight, 0, 0, b"")
        srd.use_monsters([wolf, other])
        assert shelf.find(fight)
        srd.use_monsters([wolf.model_copy(update={"ac": 30}), other])
        assert shelf.find(fight) is None
    finally:
        srd.use_monsters([])


def test_only_a_copy_of_the_same_past_is_found() -> None:
    fight = Fight.model_validate(
        {"rules": "", "seed": 0, "party": [], "foes": [], "scene": {"width": 5, "height": 5}}
        | {"reactions": [True]}
    )
    shelf = Shelf()
    shelf.keep(fight, 0, 1, b"")
    assert shelf.find(fight.model_copy(update={"reactions": [True, False]}))
    for other in ({"reactions": [False]}, {"reactions": []}, {"rules": "newer"}, {"seed": 1}):
        assert shelf.find(fight.model_copy(update=other)) is None
