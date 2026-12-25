"""A public server that lets an account keep only so much, over real HTTP."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import BROM, MIRA, Player, code_in
from tests.test_accounts import Glitnir, _cli, _free_port, _sign_in_service

_PAGE = "https://rules.example.com/limits"
_PIP = BROM | {"name": "Pip"}
_ADA = BROM | {"name": "Ada"}
_PLAN = "This campaign can have 2 living characters played by the players"


@contextmanager
def _server(tmp_path: Path, *options: str, log: Any = None) -> Iterator[Glitnir]:
    port = _free_port()
    with (
        _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service,
        Glitnir(port, tmp_path, service).running(
            "--calls-per-minute", "1000", *options, log=log
        ) as glitnir,
    ):
        yield glitnir


def _limits(unlimited: Path, campaigns: int = 1, living: int = 2) -> tuple[str, ...]:
    return (
        f"--campaigns-per-account={campaigns}",
        f"--living-per-campaign={living}",
        f"--unlimited-accounts={unlimited}",
        f"--limits-page={_PAGE}",
    )


@pytest.fixture
def unlimited(tmp_path: Path) -> Path:
    file = tmp_path / "unlimited.txt"
    file.write_text("# nobody yet\n\n", encoding="utf-8")
    return file


def _write(file: Path, text: str) -> None:
    file.write_text(text, encoding="utf-8")


async def _texts(
    glitnir: Glitnir, tool: str, account: str, calls: list[dict[str, Any]]
) -> list[str]:
    token = glitnir.service.token(account)
    answers = await asyncio.gather(*(glitnir.post(tool, token, **call) for call in calls))
    return [answer.json()["result"]["content"][0]["text"] for answer in answers]


async def _revive(player: Player, name: str) -> str:
    return await player.play(
        "make_ruling", target=name, kind="revive", reason="The priest casts Revivify."
    )


async def _kill(player: Player, name: str) -> None:
    await player.play("change_hp", character=name, kind="damage", amount="500")


async def test_two_servers_on_one_file_stay_within_the_limits(
    tmp_path: Path, unlimited: Path
) -> None:
    with _server(tmp_path, *_limits(unlimited)) as one:
        two = Glitnir(_free_port(), tmp_path, one.service)
        with two.running("--calls-per-minute", "1000", *_limits(unlimited)):
            two.url = f"http://127.0.0.1:{two.port}/mcp"
            for number in range(20):
                account = f"user_race{number}"
                started = await asyncio.gather(
                    *(
                        _texts(
                            server,
                            "start_campaign",
                            account,
                            [{"name": f"{place} {n}"} for n in range(4)],
                        )
                        for place, server in (("One", one), ("Two", two))
                    )
                )
                texts = [text for some in started for text in some]
                assert sum("is ready" in text for text in texts) == 1
                assert sum("No campaign was begun" in text for text in texts) == 7


async def test_calls_at_once_stay_within_the_limits(tmp_path: Path, unlimited: Path) -> None:
    with _server(tmp_path, *_limits(unlimited)) as glitnir:
        started = await _texts(
            glitnir, "start_campaign", "user_rush", [{"name": f"Story {n}"} for n in range(10)]
        )
        [begun] = [text for text in started if "is ready" in text]
        assert sum("No campaign was begun" in text for text in started) == 9
        assert _PLAN in begun

        async with glitnir.player("user_rush") as player:
            [listed] = (await player.call("list_campaigns")).splitlines()
            player.code = code_in(begun)
            heroes = [BROM | {"campaign": player.code, "name": f"Hero {n}"} for n in range(5)]
            added = await _texts(glitnir, "add_character", "user_rush", heroes)
            sheet = await player.play("get_campaign")
        assert "no heroes yet" in listed
        assert sum(f"Hero {n}:" in sheet for n in range(5)) == 2
        assert sum("Nothing was saved" in text for text in added) == 3


async def test_the_refusals_say_what_stands_in_the_way(tmp_path: Path, unlimited: Path) -> None:
    with _server(tmp_path, *_limits(unlimited)) as glitnir:
        async with glitnir.player("user_abc7Kq2Zx") as player:
            await player.begin(BROM, _PIP)
            other = (
                "If the player says they already have a plan, this chat may use another account: "
                "its id ends in 7Kq2Zx."
            )
            assert await player.refused("start_campaign", name="Second") == (
                "Error executing tool start_campaign: No campaign was begun, and nothing was "
                "changed. This account can keep 1 campaign at a time and has 'The Sunken Keep'. "
                "To go on with it, call list_campaigns. What each plan includes is at "
                f"{_PAGE}. Tell the player this plainly. Delete a campaign only if the player "
                f"asks for it themselves, and say first that it can't be undone. {other}"
            )
            # A name that is taken is still answered as that.
            assert "Continue it with get_campaign" in await player.refused(
                "start_campaign", name="the sunken keep"
            )
            assert await player.denied("add_character", **_ADA) == (
                "Error executing tool add_character: Nothing was saved. A campaign on this "
                "account can have 2 living characters, and this one has 2: Brom and Pip. They "
                f"can be played as before. What each plan includes is at {_PAGE}. Tell the "
                "player this plainly. Don't replace or delete anything to make room unless the "
                f"player asks. {other}"
            )
            assert "call add_character again with `replaces`" in await player.denied(
                "add_character", **_PIP
            )
            assert "Nothing was saved" in await player.denied("add_character", **_ADA, replaces="")
            # Nobody chooses again for a character that can't be saved.
            for unclear in ({"species": "elf"}, {"choices": ["mastery:spoon"]}):
                assert "can have 2 living characters" in await player.denied(
                    "add_character", **_ADA | unclear
                )
            assert "Ada" not in await player.play("get_campaign")


async def test_a_full_account_hears_it_before_the_first_question_and_can_finish_its_heroes(
    tmp_path: Path, unlimited: Path
) -> None:
    with _server(tmp_path, *_limits(unlimited)) as glitnir:
        async with glitnir.player("user_full") as player:
            await player.begin(BROM, _PIP)
            assert "can have 2 living characters" in await player.denied("add_character")
            for name in ("Brom", "Pip"):
                reply = await player.play("add_character", replaces=name, gold=5)
                assert "5 GP" in reply or "Saved, and can play now." in reply


async def test_the_dead_free_a_place_and_replacing_and_reviving_go_on(
    tmp_path: Path, unlimited: Path
) -> None:
    with _server(tmp_path, *_limits(unlimited)) as glitnir:
        async with glitnir.player("user_grave") as player:
            await player.begin(BROM, _PIP)
            await player.play("add_character", **_PIP, replaces="Pip")
            await _kill(player, "Brom")
            await player.play("add_character", **_ADA)
            # Above the limit of 2, up to the 6 that a campaign holds.
            assert "alive again" in await _revive(player, "Brom")
            await player.play("add_character", **MIRA, replaces="Ada")
            heroes = ["Brom", "Pip", "Mira"]
            for name in ("Cy", "Dee", "Eli"):
                for hero in heroes:
                    await _kill(player, hero)
                await player.play("add_character", **BROM | {"name": name})
                for hero in heroes:
                    await _revive(player, hero)
                heroes.append(name)
            # Six live now: Brom, Pip, Mira, Cy, Dee and Eli. No plan makes room for more, so
            # an account with one and an account without get the same answer.
            refusal = await player.denied("add_character", **_ADA)
            assert "holds 6 living characters and 20 in all" in refusal
            assert "only if the player asks" in refusal
            assert _PAGE not in refusal
            _write(unlimited, "user_grave\n")
            assert await player.denied("add_character", **_ADA) == refusal
            _write(unlimited, "")
            await _kill(player, "Eli")
            await player.play("add_character", **_ADA, replaces="Eli")
            await player.play("add_character", **BROM | {"name": "Fay"}, replaces="Ada")
            assert "Fay:" in await player.play("get_campaign")


async def test_a_campaign_never_holds_more_than_six_living(player: Player) -> None:
    """A server without accounts, where nothing but the ceiling counts."""
    await player.begin(*(BROM | {"name": f"Hero {n}"} for n in range(6)))
    await _kill(player, "Hero 0")
    await player.play("add_character", **_ADA)
    refusal = await player.denied(
        "make_ruling", target="Hero 0", kind="revive", reason="The priest casts Revivify."
    )
    assert "6 living characters" in refusal
    await _kill(player, "Ada")
    assert "alive again" in await _revive(player, "Hero 0")


async def test_an_account_with_more_than_the_limit_plays_on(
    tmp_path: Path, unlimited: Path
) -> None:
    with _server(tmp_path) as glitnir:
        async with glitnir.player("user_early") as player:
            codes = []
            for name in ("One", "Two", "Three"):
                text = await player.call("start_campaign", name=name)
                # Without the options nothing changes.
                assert "living character" not in text
                codes.append(code_in(text))
            player.code = codes[0]
            for character in (BROM, _PIP, _ADA):
                await player.play("add_character", **character)
    with closing(sqlite3.connect(tmp_path / "campaigns.db", autocommit=True)) as db:
        db.execute("UPDATE campaigns SET updated_at = '2000-01-01'")
    with _server(tmp_path, *_limits(unlimited)) as glitnir:
        async with glitnir.player("user_early") as player:
            for code in codes:
                player.code = code
                await player.play("get_campaign")
            player.code = codes[1]
            await player.play("add_character", **BROM)
            refusal = await player.refused("start_campaign", name="Four")
            assert "keep 1 campaign at a time and has 3, the last played 'Two'." in refusal
            player.code = codes[0]
            await player.play("level_up", character="Brom", choices=["asi:fighter:6:strength+2"])
            await player.play("add_character", **_PIP, replaces="Pip")
            assert "this one has 3: Brom, Pip and Ada" in await player.denied(
                "add_character", **MIRA
            )
            # One living character is left, so another can join.
            await _kill(player, "Pip")
            await _kill(player, "Ada")
            await player.play("add_character", **MIRA)
            for name, code in zip(("One", "Two"), codes[:2], strict=True):
                await player.call("delete_campaign", campaign=code, name=name)
            assert "has 'Three'" in await player.refused("start_campaign", name="Four")
            await player.call("delete_campaign", campaign=codes[2], name="Three")
            await player.call("start_campaign", name="Four")


async def test_an_account_in_the_file_gets_through_on_its_next_call(
    tmp_path: Path, unlimited: Path
) -> None:
    with _server(tmp_path, *_limits(unlimited)) as glitnir:
        async with glitnir.player("user_pays") as pays, glitnir.player("user_free") as free:
            for player in (pays, free):
                await player.begin(BROM, _PIP)
                await player.refused("start_campaign", name="Second")
            _write(unlimited, "# paid\n\n  user_pays  \n# user_free\n")
            assert "living character" not in await pays.call("start_campaign", name="Second")
            await pays.play("add_character", **_ADA)
            await free.refused("start_campaign", name="Second")
            await free.denied("add_character", **_ADA)
            _write(unlimited, "")
            await pays.refused("start_campaign", name="Third")
            await pays.denied("add_character", **MIRA)
            # Only a whole id counts, and an editor's byte order mark isn't part of one.
            _write(unlimited, "\ufeffuser_pays\nuser_fre\nuser_free2\nUser_free\n")
            await pays.call("start_campaign", name="Third")
            await free.refused("start_campaign", name="Second")
            await free.denied("add_character", **_ADA)


@pytest.mark.parametrize("fault", ["missing", "not text"])
async def test_a_list_that_cannot_be_read_refuses_nobody(tmp_path: Path, fault: str) -> None:
    file = tmp_path / "gone.txt"
    if fault == "not text":
        file.write_bytes(b"\xff\xfe\x00")
    log = tmp_path / "log"
    with log.open("w") as written, _server(tmp_path, *_limits(file), log=written) as glitnir:
        async with glitnir.player("user_lucky") as player:
            await player.begin(BROM, _PIP)
            await player.play("add_character", **_ADA)
            await player.call("start_campaign", name="Second")
    lines = log.read_text()
    assert "nobody is limited" in lines
    assert "user_lucky" not in lines


async def test_one_limit_alone_without_a_page(tmp_path: Path) -> None:
    with _server(tmp_path, "--living-per-campaign=1") as glitnir:
        async with glitnir.player("user_alone") as player:
            text = await player.call("start_campaign", name="Solo")
            assert "can have 1 living character played by" in text
            player.code = code_in(text)
            await player.play("add_character", **BROM)
            assert await player.denied("add_character", **_PIP) == (
                "Error executing tool add_character: Nothing was saved. A campaign on this "
                "account can have 1 living character, and this one has 1: Brom. They can be "
                "played as before. Tell the player this plainly. Don't replace or delete "
                "anything to make room unless the player asks."
            )
            await player.call("start_campaign", name="Solo again")


_SIGN_IN = (
    "--http",
    "--sign-in-issuer=https://id.example.com",
    "--public-url=https://rules.example.com/mcp",
)


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        (("--http", "--campaigns-per-account=1"), "need --sign-in-issuer"),
        (("--living-per-campaign=2",), "need --sign-in-issuer"),
        ((*_SIGN_IN, "--unlimited-accounts=list.txt"), "need --campaigns-per-account"),
        ((*_SIGN_IN, f"--limits-page={_PAGE}"), "need --campaigns-per-account"),
        ((*_SIGN_IN, "--campaigns-per-account=0"), "invalid choice"),
        ((*_SIGN_IN, "--campaigns-per-account=51"), "invalid choice"),
        ((*_SIGN_IN, "--living-per-campaign=7"), "invalid choice"),
    ],
)
def test_limits_half_set_never_start(tmp_path: Path, options: tuple[str, ...], reason: str) -> None:
    stopped = _cli(tmp_path, *options)
    assert stopped.returncode == 2
    assert reason in stopped.stderr


async def test_npcs_do_not_count_and_joining_the_party_does(
    tmp_path: Path, unlimited: Path
) -> None:
    with _server(tmp_path, *_limits(unlimited)) as glitnir:
        async with glitnir.player("user_crowd") as player:
            await player.begin(BROM, _PIP)
            for name in ("Vero", "Maren", "Tomas"):
                await player.play("save_npc", name=name, stat_block="commoner")
            # A foe that hurts nobody: a commoner would fall to most others.
            harmless = {"monsters": ["shrieker fungus"], "distance_ft": 60}
            await player.play("start_fight", **harmless, allies=["Vero"])
            await player.play("end_fight")
            joining = BROM | {"name": "Vero", "replaces": "Vero"}
            refusal = await player.denied("add_character", **joining)
            assert "can have 2 living characters" in refusal
            assert "- Vero: " in await player.play("get_campaign")
            _write(unlimited, "user_crowd\n")
            assert "joins the party" in await player.play("add_character", **joining)
