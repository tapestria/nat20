"""The page of a fight, read over HTTP while the fight is played through the tools."""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, get_args
from urllib.parse import urlsplit
from xml.etree import ElementTree

import pytest

from glitnir_mcp import fights, pages
from glitnir_mcp.kept import SHELF
from glitnir_mcp.limits import Viewers
from glitnir_mcp.maps import MapName
from glitnir_mcp.pages import PATH
from tests.conftest import BROM, MIRA, Player
from tests.map_service import map_file
from tests.page_server import UNSHARE, Watched, link_in, page_server, sign_in_address, watching
from tests.sign_in_service import SignInService
from tests.test_accounts import _free_port, _sign_in_service
from tests.test_reactions import WARDED, ask

Dice = Callable[[int], None]
_OVER = "The fight is over."
_NOT_SHOWN = "This fight can't be shown any more."
_CROWDED = "Too many viewers right now. The page tries again by itself."
WREN = MIRA | {
    "name": "Wren",
    "class_levels": {"druid": 5},
    "subclass": "circle-of-the-land",
    "spells": ["entangle", "guidance", "shillelagh"],
    "choices": ["background:wisdom+2,constitution+1"],
    "ability_scores": {"str": 8, "dex": 14, "con": 13, "int": 10, "wis": 15, "cha": 12},
}


def drawing(page: str) -> ElementTree.Element:
    """The map on a page, which has to be well-formed."""
    found = re.search(r'<svg class="map".*?</svg>', page, re.DOTALL)
    assert found, page
    return ElementTree.fromstring(found[0])


def look_of(page: str, spell: str) -> tuple[str | None, str | None]:
    """The color and the dashes of a spell's line, from the legend."""
    mark = re.search(rf'(<svg class="mark"(?:(?!</svg>).)*</svg>){re.escape(spell)}</li>', page)
    assert mark, page
    line = ElementTree.fromstring(mark[1]).findall("path")[-1]
    return line.get("stroke"), line.get("stroke-dasharray")


def lines_of(page: str, spell: str) -> set[str]:
    """Where the map has the line around a spell's ground."""
    look = look_of(page, spell)
    return {
        path.get("d") or ""
        for path in drawing(page).iter("path")
        if (path.get("stroke"), path.get("stroke-dasharray")) == look
    }


def letters(page: str) -> set[str]:
    return {t.text or "" for t in drawing(page).iter("text") if t.get("class") == "letter"}


@pytest.fixture
def viewers() -> Viewers:
    return Viewers()


@pytest.fixture(scope="module")
def service() -> Iterator[SignInService]:
    with _sign_in_service(f"http://127.0.0.1:{_free_port()}/mcp") as service:
        yield service


@pytest.fixture
def site(database: Path, service: SignInService, viewers: Viewers) -> Iterator[str]:
    with page_server(database, service, viewers) as site:
        yield site


@pytest.fixture
async def watched(database: Path, site: str, service: SignInService) -> AsyncIterator[Watched]:
    """Every campaign's page is shared by its owner when its fight starts."""
    async with watching(site, database, service) as watched:
        yield watched


# ── the link ─────────────────────────────────────────────────────────────────


async def test_the_link_comes_with_the_fight_and_stays(watched: Watched) -> None:
    player = watched.player
    await player.begin(BROM)
    assert "live:" not in await player.play("get_campaign")
    text = await player.play("start_fight", monsters=["zombie"])
    link = link_in(text)
    code = link.rsplit("/", 1)[-1]
    assert re.fullmatch(r"[a-z0-9]{20}", code)
    assert player.code.replace("-", "") not in link
    assert link_in(await player.play("get_campaign")) == link
    assert "live:" not in await player.play("fight_action", action="end_turn")
    await player.play("end_fight")
    # Between two fights too, and the next one has the same.
    assert link_in(await player.play("get_campaign")) == link
    assert link_in(await player.play("start_fight", monsters=["zombie"])) == link
    # It opens nothing else.
    assert "No campaign on this account has this code." in await player.refused(
        "get_campaign", campaign=code
    )


async def test_without_a_public_address_there_is_no_link(player: Player) -> None:
    await player.begin(BROM)
    assert "live:" not in await player.play("start_fight", monsters=["zombie"])
    assert "live:" not in await player.play("get_campaign")


async def test_each_campaign_has_a_page_of_its_own(watched: Watched) -> None:
    await watched.start(monsters=["zombie"])
    first = watched.link
    await watched.start(MIRA, monsters=["wolf"])
    assert watched.link != first
    assert "Brom" not in await watched.page()


# ── what it shows ────────────────────────────────────────────────────────────


async def test_the_page_shows_the_fight_as_the_chat_tells_it(watched: Watched, dice: Dice) -> None:
    dice(3)
    text = await watched.start(
        BROM, MIRA, monsters=["zombie"], allies=["guard"], distance_ft=30, surprised="foes"
    )
    await watched.player.play(
        "make_ruling",
        target="Zombie 1",
        kind="damage",
        dice="1d4",
        damage_type="fire",
        reason="The oil on the floor burns.",
    )
    page = await watched.page()
    turn = re.search(r"(Round \d+), (.+?'s turn)", text)
    assert turn, text
    assert f"<b>{turn[1]}.</b> {turn[2].replace("'", '&#x27;')}." in page
    assert "The Sunken Keep" in page
    assert "44/44 HP" in page
    assert "32/32 HP" in page
    assert "11/11 HP" in page
    assert re.search(r"<strong>Zombie 1</strong></span> <span>hurt</span>", page), page
    assert letters(page) == {"A", "B", "C", "a"}
    # Of the campaign's own, and of the foe's numbers, nothing.
    assert watched.player.code not in page
    assert "AC" not in re.sub(r"<[^>]*>", " ", page)
    assert not re.search(r"\d+/\d+", re.sub(r"<[^>]*>", " ", page.split("Foes in sight")[1]))


async def test_a_page_is_for_reading_alone(watched: Watched) -> None:
    await watched.start(monsters=["zombie"])
    for more in ("", "/now"):
        answer = await watched.get(more)
        assert answer.headers["cache-control"] == "no-store"
        assert answer.headers["referrer-policy"] == "same-origin"
        assert answer.headers["x-content-type-options"] == "nosniff"
        assert answer.headers["x-robots-tag"] == "noindex"
        policy = answer.headers["content-security-policy"]
        assert "default-src 'none'" in policy
        assert "unsafe" not in policy
        # What the policy would refuse isn't there.
        assert " style=" not in answer.text
        assert "<style" not in answer.text
        assert not re.search(r"<script(?! src=)", answer.text)
    page = await watched.page()
    files = re.findall(r'(?:src|href)="(/f/page[^"]+)"', page)
    assert len(files) == 2
    for file in files:
        answer = await watched.http.get(f"{watched.link.split('/f/')[0]}{file}")
        assert answer.status_code == 200
        assert answer.headers["content-type"].split(";")[0] in {"text/css", "text/javascript"}
    assert (await watched.http.post(watched.link)).status_code == 405


async def test_names_are_only_text(watched: Watched) -> None:
    player = watched.player
    nasty = '<script>alert("1")</script>'
    await player.begin()
    renamed = json.dumps(nasty)
    with closing(sqlite3.connect(watched.database, autocommit=True)) as db:
        db.execute("UPDATE campaigns SET state = json_set(state, '$.name', json(?))", [renamed])
    await player.play("add_character", **BROM | {"name": "Brom <b>&"})
    await watched.fight(monsters=["zombie"])
    page = await watched.page()
    assert "alert" in page
    assert "<script>" not in page
    assert "Brom &lt;b&gt;&amp;" in page
    drawing(page)


@pytest.mark.parametrize("name", get_args(MapName))
async def test_every_map_is_drawn(watched: Watched, dice: Dice, name: str) -> None:
    dice(3)
    await watched.start(monsters=["zombie", "ogre"], map=name, surprised="foes")
    page = await watched.page()
    picture = drawing(page)
    assert "A" in letters(page)
    left, top, wide, high = map(float, (picture.get("viewBox") or "").split())
    assert (left < 0, top < 0) == (True, True) or "only the part" in page
    # Nothing is more than a phone can show.
    assert wide <= 27 * 40
    assert high <= 27 * 40
    assert ('class="legend"><li>' in page) == (name != "open-field")
    assert ("only the part around the fight is shown" in page) == (name == "open-field")
    # Whoever acts has a ring around them, on the outermost squares too.
    assert wide + left >= 40 * math.ceil((wide + left - 8) / 40) + 5


@pytest.mark.parametrize(
    ("name", "words"),
    [
        ("gorge-bridge", "Chasm, nobody can enter"),
        ("ship-deck", "Water, nobody can enter"),
        ("river-crossing", "Water, double movement"),
    ],
)
async def test_the_legend_tells_the_ground_that_has_no_way_in(
    watched: Watched, dice: Dice, name: str, words: str
) -> None:
    dice(3)
    await watched.start(monsters=["zombie"], map=name)
    assert words in await watched.page()


@pytest.mark.parametrize(("column", "named"), [(4, True), (44, False)])
async def test_the_legend_tells_only_what_is_drawn(
    watched: Watched, monkeypatch: pytest.MonkeyPatch, column: int, named: bool
) -> None:
    file = map_file()
    file["resolution"]["map_size"] = {"x": 50, "y": 10}
    file["line_of_sight"] = [[{"x": column, "y": 0}, {"x": column, "y": 2}]]

    async def start(campaign: Any, **chosen: Any) -> str:
        return await played(campaign, **chosen | {"map_file": file})

    played = fights.start
    monkeypatch.setattr(fights, "start", start)
    await watched.start(monsters=["zombie"])
    assert ("Thin wall" in await watched.page()) == named


async def test_the_dead_are_called_dead_and_have_a_place(watched: Watched, dice: Dice) -> None:
    dice(3)
    text = await watched.start(monsters=["commoner", "zombie"], distance_ft=60, surprised="foes")
    place = re.search(r"- Commoner 1.*? at (\d+,\d+)", text)
    assert place, text
    await watched.player.play(
        "make_ruling",
        target="Commoner 1",
        kind="damage",
        dice="10d6",
        damage_type="fire",
        reason="The oil on the floor burns.",
    )
    assert f"</svg>Commoner 1, dead, at {place[1]}</li>" in await watched.page()


async def test_a_big_map_from_a_file_shows_the_part_around_the_fight(
    watched: Watched, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = map_file("map_file_heights")
    file["resolution"]["map_size"] = {"x": 60, "y": 40}

    async def start(campaign: Any, **chosen: Any) -> str:
        return await played(campaign, **chosen | {"map_file": file})

    played = fights.start
    monkeypatch.setattr(fights, "start", start)
    await watched.start(monsters=["zombie"])
    page = await watched.page()
    assert "only the part around the fight is shown" in page
    assert "+10" in {t.text for t in drawing(page).iter("text")}
    assert "Steps, brighter toward the top" in page


# ── what it never shows ──────────────────────────────────────────────────────


async def test_a_foe_that_nobody_sees_is_not_there(watched: Watched, dice: Dice) -> None:
    dice(3)
    player = watched.player
    await watched.start(monsters=["zombie"], map="dungeon-rooms", surprised="foes")
    page = await watched.page()
    assert "Zombie 1" in page
    assert len(letters(page)) == 2
    # Brom goes round the corner.
    text = await player.play("fight_action", action="move", cell="3,8")
    assert "Zombie 1" in text
    page = await watched.page()
    assert "zombie" not in page.lower()
    assert len(letters(page)) == 1
    assert "are never shown here" in page


async def test_nobody_sees_the_invisible_and_the_blind_see_nobody(
    watched: Watched, dice: Dice
) -> None:
    dice(3)
    player = watched.player
    await watched.start(monsters=["zombie", "wolf"], distance_ft=30, surprised="foes")
    assert "Zombie 1" in await watched.page()

    async def rule(target: str, condition: str) -> None:
        await player.play(
            "make_ruling",
            target=target,
            kind="condition",
            condition=condition,
            reason="A wild surge of magic.",
        )

    await rule("Zombie 1", "invisible")
    page = await watched.page()
    assert "Zombie" not in page
    assert "Wolf 2" in page
    await rule("Brom", "blinded")
    page = await watched.page()
    assert "Wolf" not in page
    assert "Brom" in page
    assert "<p>None.</p>" in page


async def test_a_creature_that_is_always_invisible_is_not_there(
    watched: Watched, dice: Dice
) -> None:
    dice(3)
    player = watched.player
    text = await watched.start(monsters=["invisible stalker"], distance_ft=60, surprised="foes")
    assert re.search(r"- Invisible Stalker 1.*, invisible$", text, re.M), text
    page = await watched.page()
    assert "talker" not in page
    assert "<p>None.</p>" in page
    # It is no news that is told, and an attack on it has Disadvantage.
    assert "is now invisible" not in text
    text = await player.play(
        "fight_action", action="attack", targets=["Invisible Stalker 1"], weapon="javelin"
    )
    assert "(Disadvantage: target Invisible" in text
    # A ruling shows it, for what the rules don't play, such as Faerie Fire.
    await player.play(
        "make_ruling",
        target="Invisible Stalker 1",
        kind="end_condition",
        condition="invisible",
        reason="A sack of flour bursts over it.",
    )
    assert "Invisible Stalker 1" in await watched.page()


async def test_an_ally_that_sees_a_foe_shows_it_to_nobody(watched: Watched, dice: Dice) -> None:
    dice(3)
    player = watched.player
    await watched.start(
        monsters=["zombie"], allies=["guard"], map="dungeon-rooms", surprised="foes"
    )
    assert "Zombie 1" in await watched.page()
    # Brom goes round the corner, and the guard stays.
    text = await player.play("fight_action", action="move", cell="3,8")
    assert re.search(r"- Zombie 1.*out of sight", text), text
    page = await watched.page()
    assert "ombie" not in page
    assert "Guard 2" in page
    assert "Foes that no hero can see are never shown here." in page


async def test_a_spell_does_not_tell_whether_it_holds_an_unseen_foe(
    watched: Watched, dice: Dice
) -> None:
    player = watched.player
    held = set()
    for seed in range(1, 40):
        dice(seed)
        text = await watched.start(WREN, monsters=["commoner"], distance_ft=60, surprised="foes")
        where = re.search(r"- Commoner 1.*? at (\d+,\d+)", text)
        assert where, text
        if "Wren's turn" not in text:
            continue
        await player.play(
            "make_ruling",
            target="Commoner 1",
            kind="condition",
            condition="invisible",
            reason="A wild surge of magic.",
        )
        text = await player.play(
            "fight_action", action="cast_spell", spell="entangle", cell=where[1]
        )
        if "Wren loses concentration" in text:
            continue
        held.add("is now restrained" in text)
        page = await watched.page()
        assert "Entangle of Wren" in page
        assert "ommoner" not in page
        if len(held) == 2:
            break
    assert held == {True, False}


async def test_a_reaction_that_waits_is_told(watched: Watched, dice: Dice) -> None:
    player = watched.player
    text = await ask(player, dice, WARDED)
    watched.link = link_in(await player.play("get_campaign"))
    await watched.share()
    assert "Wolf 1's attack roll" in text
    page = await watched.page()
    assert "Wolf 1&#x27;s turn. The fight waits for Mira, who can use a Reaction." in page
    await player.play("fight_action", action="react")
    assert "The fight waits" not in await watched.page()


async def test_the_turn_of_a_foe_that_nobody_sees_has_no_name(watched: Watched, dice: Dice) -> None:
    player = watched.player
    for seed in range(1, 40):
        dice(seed)
        await watched.start(WARDED, monsters=["wolf"], distance_ft=5, surprised="foes")
        await player.play(
            "make_ruling",
            target="Wolf 1",
            kind="condition",
            condition="invisible",
            reason="A wild surge of magic.",
        )
        text = await player.play("fight_action", action="end_turn")
        if "Reaction (" in text:
            break
    page = await watched.page()
    assert "The turn of somebody whom nobody sees. The fight waits for Mira" in page
    assert "wolf" not in page.lower()


# ── it follows ───────────────────────────────────────────────────────────────


async def test_anything_new_is_a_cheap_question(
    watched: Watched, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn = []
    body = pages._body

    async def counted(campaign: Any) -> str:
        drawn.append(campaign)
        return await body(campaign)

    monkeypatch.setattr(pages, "_body", counted)
    await watched.start(monsters=["zombie"], distance_ft=60, surprised="foes")
    page = await watched.get()
    seen = page.headers["etag"]
    assert f'data-seen="{seen.replace('"', "&quot;")}"' in page.text
    # A server on the way that packs the page weakens its tag.
    for tag in (seen, f"W/{seen}"):
        answer = await watched.get("/now", if_none_match=tag)
        assert (answer.status_code, answer.content) == (304, b"")
        assert answer.headers["cache-control"] == "no-store"
    await watched.get("/now")
    assert len(drawn) == 1

    await watched.player.play("fight_action", action="move", targets=["Zombie 1"])
    answer = await watched.get("/now", if_none_match=seen)
    assert answer.status_code == 200
    assert answer.headers["etag"] != seen
    assert answer.text in await watched.page()
    assert answer.text not in page.text
    assert len(drawn) == 2


async def test_the_end_of_a_fight_and_the_next_one_show(watched: Watched) -> None:
    await watched.start(monsters=["zombie"])
    await watched.player.play("end_fight")
    page = await watched.page()
    assert _OVER in page
    assert "<svg" not in page
    await watched.player.play("start_fight", monsters=["wolf"], distance_ft=30)
    assert "Wolf 1" in await watched.page()


async def test_looking_changes_nothing(watched: Watched, dice: Dice) -> None:
    dice(3)
    player = watched.player
    await watched.start(monsters=["zombie"], distance_ft=30, surprised="foes")
    with closing(sqlite3.connect(watched.database)) as db:
        before = db.execute("SELECT * FROM campaigns").fetchall()
        SHELF.clear()  # as after a restart: the page plays the fight from its start
        assert "Zombie 1" in await watched.page()
        assert db.execute("SELECT * FROM campaigns").fetchall() == before
    assert not SHELF._fights
    assert "Brom" in await player.play("fight_action", action="end_turn")


async def test_a_spell_on_the_ground_shows_while_it_goes_on(watched: Watched, dice: Dice) -> None:
    player = watched.player
    for seed in range(1, 30):
        dice(seed)
        text = await watched.start(
            WREN, monsters=["commoner", "commoner"], distance_ft=60, surprised="foes"
        )
        where = re.search(r"- Commoner 1.*? at (\d+,\d+)", text)
        assert where, text
        assert "Entangle" not in await watched.page()
        text = await player.play(
            "fight_action", action="cast_spell", spell="entangle", cell=where[1]
        )
        if "is now restrained" not in text:
            continue
        assert "Entangle of Wren" in await watched.page()
        # Still there when its casting is an old story.
        await player.play("fight_action", action="end_turn")
        if "restrained" in (page := await watched.page()):
            break
    assert "Entangle of Wren" in page
    await player.play(
        "make_ruling",
        target="Wren",
        kind="condition",
        condition="unconscious",
        reason="The dart carries a sleeping draught.",
    )
    assert "Entangle" not in await watched.page()


async def test_two_spells_on_the_same_ground_can_be_told_apart(
    watched: Watched, dice: Dice
) -> None:
    player = watched.player
    webs = MIRA | {"spells": ["web", "fire bolt", "alarm", "magic missile"]}
    spells = {"Mira": "web", "Wren": "entangle"}
    for seed in range(1, 60):
        dice(seed)
        text = await watched.start(webs, WREN, monsters=["ogre"], distance_ft=60, surprised="foes")
        for _ in spells:
            turn = re.search(r"Round 1, (Mira|Wren)'s turn", text)
            if turn is None:
                break
            text = await player.play(
                "fight_action", action="cast_spell", spell=spells[turn[1]], targets=["Ogre 1"]
            )
            if turn[0] in text:
                text = await player.play("fight_action", action="end_turn")
        page = await watched.page()
        if "Web of Mira" in page and "Entangle of Wren" in page:
            break
    web, entangle = lines_of(page, "Web of Mira"), lines_of(page, "Entangle of Wren")
    assert web
    assert entangle
    assert not web & entangle
    # What is left keeps its look when the other ends.
    first, last = sorted(
        [("Web of Mira", "Mira"), ("Entangle of Wren", "Wren")], key=lambda s: page.index(s[0])
    )
    before = look_of(page, last[0])
    await player.play(
        "make_ruling",
        target=first[1],
        kind="condition",
        condition="unconscious",
        reason="The dart carries a sleeping draught.",
    )
    page = await watched.page()
    assert first[0] not in page
    assert look_of(page, last[0]) == before


async def test_a_weapon_made_by_a_spell_stands_on_the_map(watched: Watched, dice: Dice) -> None:
    dice(3)
    ivo = MIRA | {
        "name": "Ivo",
        "class_levels": {"cleric": 5},
        "subclass": "life-domain",
        "spells": ["spiritual weapon", "guidance"],
        "choices": ["background:wisdom+2,constitution+1"],
        "ability_scores": {"str": 8, "dex": 13, "con": 14, "int": 10, "wis": 15, "cha": 12},
    }
    await watched.start(ivo, monsters=["ogre"], distance_ft=30, surprised="foes")
    await watched.player.play(
        "fight_action", action="cast_spell", spell="spiritual weapon", targets=["Ogre 1"]
    )
    assert re.search(r"Spiritual Weapon of Ivo, at \d+,\d+</li>", await watched.page())


# ── when it can't ────────────────────────────────────────────────────────────


async def test_a_fight_of_an_older_version_is_not_shown(watched: Watched) -> None:
    await watched.start(monsters=["zombie"])
    with closing(sqlite3.connect(watched.database, autocommit=True)) as db:
        db.execute(
            "UPDATE campaigns SET version = version + 1, "
            "state = json_set(state, '$.fight.rules', 'old')"
        )
    page = await watched.page()
    assert _NOT_SHOWN in page
    assert "ombie" not in page


async def test_a_broken_campaign_says_nothing_of_itself(
    watched: Watched, caplog: pytest.LogCaptureFixture
) -> None:
    await watched.start(monsters=["zombie"])
    with closing(sqlite3.connect(watched.database, autocommit=True)) as db:
        db.execute(
            "UPDATE campaigns SET version = version + 1, "
            "state = json_set(state, '$.fight.party[0].hp_max', 'secret')"
        )
    with caplog.at_level(logging.ERROR, logger="glitnir_mcp"):
        page = await watched.page()
    assert _NOT_SHOWN in page
    assert "a page crashed: ValidationError at " in caplog.text
    assert "secret" not in caplog.text + page


async def test_a_deleted_campaign_has_no_page(watched: Watched) -> None:
    await watched.start(monsters=["zombie"])
    seen = (await watched.get()).headers["etag"]
    await watched.player.play("delete_campaign", name="The Sunken Keep")
    for more in ("", "/now"):
        answer = await watched.get(more, if_none_match=seen)
        assert answer.status_code == 404
        assert "The link is wrong, or its campaign was deleted." in answer.text
        assert "Sunken" not in answer.text
        assert "etag" not in answer.headers


async def test_an_address_with_a_slash_too_many_is_no_page(watched: Watched) -> None:
    await watched.start(monsters=["zombie"])
    for more in ("/", "/now/", "/x/y"):
        answer = await watched.get(more, host="elsewhere.example")
        assert answer.status_code == 404
        assert "The link is wrong" in answer.text
        assert "location" not in answer.headers
        assert answer.headers["cache-control"] == "no-store"
        assert answer.headers["x-robots-tag"] == "noindex"


@pytest.mark.parametrize("viewers", [Viewers(of_a_page=5)])
async def test_a_crowd_at_one_page_leaves_the_others_alone(watched: Watched) -> None:
    await watched.start(monsters=["zombie"])
    crowded = watched.link
    assert [(await watched.get("/now")).status_code for _ in range(6)] == [200] * 5 + [429]
    answer = await watched.get("/now")
    assert (answer.text, answer.headers["retry-after"]) == (_CROWDED, "15")
    # Who opens the page now gets the script, which does what the words say.
    answer = await watched.get()
    assert answer.status_code == 429
    assert f'<p id="trouble">{_CROWDED}</p>' in answer.text
    assert '<script src="/f/page.js' in answer.text
    # And its owner a way in, to see it and to close it. Their requests are counted apart.
    owner, account = watched.owner, watched.player.account
    assert f'href="{urlsplit(sign_in_address(crowded)).path}?to=' in answer.text
    owner.http.cookies.clear()
    assert UNSHARE in (await owner.sign_in(crowded, account)).text
    assert (await owner.press(crowded, UNSHARE)).status_code == 303
    assert "Only you can see this page." in (await owner.http.get(crowded)).text
    await watched.start(monsters=["zombie"])
    assert watched.link != crowded
    assert (await watched.get()).status_code == 200


@pytest.mark.parametrize("viewers", [Viewers(for_none=3)])
async def test_guessing_codes_comes_to_an_end(watched: Watched, site: str) -> None:
    await watched.start(monsters=["zombie"])
    answers = [(await watched.http.get(f"{site}{PATH}guess{n}")).status_code for n in range(4)]
    assert answers == [404, 404, 404, 429]
    away = await watched.http.get(f"{site}{PATH}sign-in?to=guess")
    assert (away.status_code, "location" in away.headers) == (429, False)
    # And closes no page.
    assert "Zombie 1" in await watched.page()


@pytest.mark.parametrize("viewers", [Viewers(together=3)])
async def test_all_pages_together_have_a_limit(watched: Watched) -> None:
    answers = []
    for _ in range(4):
        await watched.start(monsters=["zombie"])
        answers.append((await watched.get()).status_code)
    assert answers == [200, 200, 200, 429]
