"""search_srd with the search model at hand, and the ways a server gets it or goes without.

Most tests let a stand-in read the query, as if it meant a given entry, so they need no
download. The ones about what the real model finds are skipped until it is there:
``glitnir-mcp --fetch-model``."""

from __future__ import annotations

import asyncio
import io
import logging
import os
import subprocess
import sys
import threading
import urllib.error
from collections.abc import AsyncIterator, Callable
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest
from mcp import StdioServerParameters

from glitnir_mcp import meaning, search_model, srd
from glitnir_mcp.meaning import Meaning
from glitnir_mcp.search_model import Model, ModelError
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store
from tests.conftest import Player, playing
from tests.test_rules_lookup import found
from tests.test_server import _RUN

MODEL = Path(os.environ.get("GLITNIR_MCP_MODEL_DIR", Path.home() / ".glitnir-mcp" / "search-model"))
GUESS = "the list is a guess"


def read_as(category: str, slug: str, line: int | None = None) -> Callable[[str], meaning.Vectors]:
    """Reads every query as if it said what this entry says, or one line of it."""
    number = [entry[:2] for entry in srd.index()].index((category, slug))
    with np.load(meaning.VECTORS) as saved:
        row = saved["whole"][number]
        if line is not None:
            row = saved["lines"][saved["line_counts"][:number].sum() + line]
        vector = row.astype(np.float32)
    return lambda _query: vector


@pytest.fixture
async def hag_seeker(database: Path) -> AsyncIterator[Player]:
    """Plays where every query is read as if it described the Green Hag."""
    meant = Meaning(read_as("monsters", "green-hag"))
    async with playing(create_server(Store(database), meaning=meant)) as player:
        yield player


@pytest.fixture(scope="session")
def real_meaning() -> Meaning:
    try:
        return search_model.load(MODEL)
    except ModelError as error:
        if "CI" in os.environ:
            raise
        pytest.skip(str(error))


@pytest.fixture
async def seeker(database: Path, real_meaning: Meaning) -> AsyncIterator[Player]:
    async with playing(create_server(Store(database), meaning=real_meaning)) as player:
        yield player


# ── the vectors ──────────────────────────────────────────────────────────────


def test_the_vectors_are_of_the_entries_as_they_are_now() -> None:
    with np.load(meaning.VECTORS) as saved:
        encoded = saved["fingerprints"].tolist()
    now = meaning.fingerprints()
    changed = [
        f"{category}/{slug}"
        for (category, slug, _), mark in zip(srd.index(), now, strict=True)
        if mark not in encoded
    ]
    assert not changed, "Their text changed. Run `make vectors` in packages/glitnir-mcp."
    assert encoded == now, "Entries went or moved. Run `make vectors` in packages/glitnir-mcp."


def test_a_changed_entry_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    before, full_text = meaning.fingerprints(), srd.full_text
    monkeypatch.setattr(
        srd,
        "full_text",
        lambda category, slug: full_text(category, slug) + ("!" if slug == "fireball" else ""),
    )
    after = meaning.fingerprints()
    assert [
        slug
        for (_, slug, _), old, new in zip(srd.index(), before, after, strict=True)
        if old != new
    ] == ["fireball"]
    with pytest.raises(ValueError, match="made for other rules text"):
        Meaning(read_as("spells", "fireball"))


# ── searching ────────────────────────────────────────────────────────────────


async def test_meaning_finds_what_the_words_do_not(hag_seeker: Player, player: Player) -> None:
    query = "leaky waterskin"
    assert "green-hag" not in found(await player.call("search_srd", query=query))
    text = await hag_seeker.call("search_srd", query=query)
    assert found(text)[0] == "green-hag", text
    # What matches by its words stays in.
    assert "waterskin" in found(text), text


async def test_one_line_of_an_entry_is_enough(database: Path) -> None:
    oni = ("monsters", "oni", "Oni")
    lines = meaning.passages(*oni)[1:]
    speed = next(number for number, line in enumerate(lines) if "fly 30 ft" in line)
    meant = Meaning(read_as(*oni[:2], speed))
    async with playing(create_server(Store(database), meaning=meant)) as player:
        text = await player.call("search_srd", query="slow in the air", category="monsters")
    assert found(text)[0] == "oni", text


async def test_a_name_comes_before_what_is_near_in_meaning(hag_seeker: Player) -> None:
    for category, slug, name in srd.index()[::5]:
        text = await hag_seeker.call("search_srd", query=name, category=category)
        same = [srd.shown(s) for c, s, n in srd.index() if (c, n) == (category, name)]
        assert found(text)[0] in same, f"{name}: {text}"
        assert srd.shown(slug) in found(text)
        assert GUESS not in text


@pytest.mark.parametrize(
    ("query", "filters", "says"),
    [
        ("beholder", {}, "No entry has the word 'beholder'."),
        ("xyzzy plugh", {"category": "monsters"}, "No entry has the word 'xyzzy'."),
        ("gobblin", {}, "Read 'gobblin' as 'goblin'."),
        # Words of the rules, but of nothing that the filters let through.
        ("cantrip", {"category": "monsters"}, ""),
        ("forg", {"category": "monsters"}, "Close names: frog, "),
        ("fireball", {"creature_type": "ooze"}, ""),
        ("what is it", {}, ""),
    ],
)
async def test_an_answer_without_a_word_of_the_query_is_called_a_guess(
    hag_seeker: Player, player: Player, query: str, filters: dict[str, str], says: str
) -> None:
    text = await hag_seeker.call("search_srd", query=query, **filters)
    assert GUESS in text.splitlines()[0], text
    assert text.startswith(says), text
    assert found(text)
    assert GUESS not in await player.call("search_srd", query=query, **filters)


@pytest.mark.parametrize("query", ["undead life drain", "telekin", "beholder eye ray"])
async def test_an_answer_with_a_word_of_the_query_is_not(hag_seeker: Player, query: str) -> None:
    assert GUESS not in await hag_seeker.call("search_srd", query=query)


async def test_the_filters_hold_for_what_is_near_in_meaning(hag_seeker: Player) -> None:
    text = await hag_seeker.call("search_srd", query="old crone", category="spells")
    assert len(found(text)) == 20
    assert text.count(" (spells): ") == 20, text

    text = await hag_seeker.call("search_srd", query="old crone", creature_type="fey", max_cr=2)
    fey = [
        slug
        for category, slug, _ in srd.index()
        if category == "monsters"
        and srd.lookup(category, slug).creature_type == "fey"
        and srd.lookup(category, slug).cr <= 2
    ]
    assert len(fey) < 20
    assert sorted(found(text)) == sorted(fey)
    nothing = await hag_seeker.call(
        "search_srd", query="old crone", creature_type="ooze", min_cr=20
    )
    assert "Widen the filters" in nothing
    assert GUESS not in nothing


@pytest.mark.parametrize(
    ("query", "first"), [("telekin", "telekinesis"), ("gobblin", "goblin-warrior")]
)
async def test_a_word_cut_short_or_misspelled_leads_to_its_entry_first(
    hag_seeker: Player, player: Player, query: str, first: str
) -> None:
    by_words = found(await player.call("search_srd", query=query))
    text = await hag_seeker.call("search_srd", query=query)
    assert first in by_words
    assert found(text)[: len(by_words)] == by_words, text
    assert "green-hag" in found(text)


async def test_the_rest_counts_what_has_the_words_and_is_not_listed(
    hag_seeker: Player, player: Player
) -> None:
    by_words = found(await player.call("search_srd", query="fireball"))
    assert len(by_words) < 20
    text = await hag_seeker.call("search_srd", query="fireball")
    unlisted = set(by_words) - set(found(text))
    assert unlisted
    assert f"\n{len(unlisted)} more match. " in text, text


async def test_a_search_holds_up_no_other_call(database: Path) -> None:
    others_answered = threading.Event()
    waited: list[bool] = []
    read = read_as("monsters", "green-hag")

    def slowly(query: str) -> meaning.Vectors:
        waited.append(others_answered.wait(timeout=20))
        return read(query)

    async with playing(create_server(Store(database), meaning=Meaning(slowly))) as player:
        search = asyncio.create_task(player.call("search_srd", query="old crone"))
        while not waited and not search.done():
            await player.call("roll_dice", dice="d20")
            others_answered.set()
            await asyncio.sleep(0.01)
        await search
    assert waited == [True]


async def test_a_crowd_of_searches_leaves_the_shared_threads_free(database: Path) -> None:
    """The sign-in fetches its keys in one of them."""
    go_on = threading.Event()
    read = read_as("monsters", "green-hag")

    def slowly(query: str) -> meaning.Vectors:
        go_on.wait(timeout=20)
        return read(query)

    async with playing(create_server(Store(database), meaning=Meaning(slowly))) as player:
        crowd = [
            asyncio.create_task(player.call("search_srd", query="old crone")) for _ in range(40)
        ]
        await asyncio.sleep(0.5)
        try:
            await asyncio.wait_for(asyncio.to_thread(lambda: None), timeout=5)
        finally:
            go_on.set()
        await asyncio.gather(*crowd)


async def test_an_entry_that_only_means_the_same_is_marked(hag_seeker: Player) -> None:
    lines = (await hag_seeker.call("search_srd", query="waterskin")).splitlines()
    marked = [line for line in lines if line.endswith("none of the words, near in meaning")]
    assert any("green-hag" in line for line in marked), lines
    assert not any("waterskin" in line for line in marked)
    # When nothing has the words, the first line says so for all.
    text = await hag_seeker.call("search_srd", query="xyzzy")
    assert GUESS in text
    assert "none of the words" not in text


# ── with the real model ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("query", "right"),
    [
        ("get angry and hit harder", "rage"),
        ("old witch who lives in a swamp", "green-hag"),
        ("make people fall asleep", "sleep"),
        ("fix a broken vase", "mending"),
        ("how far can we walk in a day", "exploration-travel-pace"),
    ],
)
async def test_plain_words_find_what_the_rules_call_otherwise(
    seeker: Player, player: Player, query: str, right: str
) -> None:
    text = await seeker.call("search_srd", query=query)
    assert right in found(text)[:5], text
    assert right not in found(await player.call("search_srd", query=query))[:5]


async def test_the_escape_from_a_grapple_is_found(seeker: Player) -> None:
    text = await seeker.call("search_srd", query="escape grapple")
    assert found(text)[:2] == ["grappled", "grappling"], text


@pytest.mark.parametrize(
    "query", ["🐉" * 80, "霜の剣" * 26, "ﷺ" * 80, "\u0301" * 79 + "a", "'" * 79 + "b"]
)
async def test_any_query_of_the_allowed_length_is_answered(seeker: Player, query: str) -> None:
    result = await seeker.client.call_tool("search_srd", {"query": query})
    assert "Something went wrong" not in result.content[0].text


async def test_over_stdio_the_server_searches_by_meaning(
    tmp_path: Path, real_meaning: Meaning
) -> None:
    arguments = ["-c", _RUN, "--data-dir", str(tmp_path), "--model-dir", str(MODEL)]
    async with playing(StdioServerParameters(command=sys.executable, args=arguments)) as player:
        text = await player.call("search_srd", query="make people fall asleep")
    assert "sleep" in found(text)[:5], text


def test_the_library_that_runs_the_model_reports_to_nobody(
    tmp_path: Path, real_meaning: Meaning
) -> None:
    # Left alone, it keeps an identifier of this machine for its reports in the home folder.
    env = {name: value for name, value in os.environ.items() if name != "ORT_DISABLE_TELEMETRY"}
    env |= {"HOME": str(tmp_path), "XDG_CACHE_HOME": str(tmp_path)}
    load = f"from pathlib import Path; from glitnir_mcp import search_model as s; s.load(Path({str(MODEL)!r}))"
    subprocess.run([sys.executable, "-c", load], env=env, check=True)
    assert [file for file in tmp_path.rglob("*") if file.is_file()] == []


# ── without the model ────────────────────────────────────────────────────────


def read(log: Path) -> str:
    return log.read_text()


async def says_and_searches(folder: Path, log: Path) -> str:
    """What a server with this model folder logs. It must search by words."""
    arguments = ["-c", _RUN, "--data-dir", str(folder.parent), "--model-dir", str(folder)]
    # A shell, because the client keeps the server's standard error.
    command = f'exec "$0" "$@" 2> "{log}"'
    server = StdioServerParameters(command="sh", args=["-c", command, sys.executable, *arguments])
    async with playing(server) as player:
        assert found(await player.call("search_srd", query="fireball"))[0] == "fireball"
        assert "Nothing in SRD 5.2" in await player.call("search_srd", query="xyzzy")
    return read(log)


async def test_a_server_without_the_model_goes_by_words_and_says_so(tmp_path: Path) -> None:
    text = await says_and_searches(tmp_path / "none", tmp_path / "log")
    assert "the search goes by words alone: there is no " in text
    assert "--fetch-model" in text


async def test_a_server_with_a_broken_model_goes_by_words_and_says_so(tmp_path: Path) -> None:
    folder = tmp_path / "model"
    folder.mkdir()
    (folder / "tokenizer.json").write_text("{")
    text = await says_and_searches(folder, tmp_path / "log")
    assert "the search goes by words alone: " in text
    assert "tokenizer.json is damaged" in text


async def test_a_model_folder_the_server_may_not_read_leaves_it_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Another account fetched the model. The test's own account may read everything, so
    the refusal is made here."""
    from glitnir_mcp import cli

    model_of(tmp_path, {Path(path).name: b"?" for path in search_model.SEARCH_MODEL.files})

    def closed(self: Path, *_args: object) -> None:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "open", closed)
    assert cli._meaning(tmp_path) is None
    assert "goes by words alone: the model can't be read ([Errno 13]" in caplog.text


def run(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> str:
    """What ``glitnir-mcp`` ends with when it refuses."""
    from glitnir_mcp import cli

    monkeypatch.setattr(sys, "argv", ["glitnir-mcp", *arguments])
    with pytest.raises(SystemExit) as refused:
        cli.main()
    return str(refused.value.code)


def test_a_model_folder_that_can_not_be_made_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "file").write_text("")
    folder = tmp_path / "file" / "model"
    said = run(
        monkeypatch, "--data-dir", str(tmp_path), "--fetch-model", "--model-dir", str(folder)
    )
    assert said.startswith(f"Can't keep the model in {folder}: ")


def test_the_model_is_not_downloaded_where_it_can_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from glitnir_mcp import cli

    monkeypatch.delitem(sys.modules, "glitnir_mcp.meaning")
    monkeypatch.delattr("glitnir_mcp.meaning")
    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    fetched: list[object] = []
    monkeypatch.setattr(cli, "fetch", lambda *args: fetched.append(args))
    said = run(monkeypatch, "--data-dir", str(tmp_path), "--fetch-model")
    assert "extra isn't installed" in said
    assert not fetched


def model_of(folder: Path, files: dict[str, bytes]) -> Model:
    """A model of these files, already in ``folder``."""
    folder.mkdir(exist_ok=True)
    for name, content in files.items():
        (folder / name).write_bytes(content)
    return Model("some/model", "abc", {n: sha256(c).hexdigest() for n, c in files.items()})


def test_a_model_that_does_not_run_here_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {"tokenizer.json": b"{}", "model_quantized.onnx": b"?"}
    monkeypatch.setattr(search_model, "SEARCH_MODEL", model_of(tmp_path, files))
    with pytest.raises(ModelError, match="doesn't work here"):
        search_model.load(tmp_path)


def test_a_plain_install_goes_without(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(sys.modules, "glitnir_mcp.meaning")
    monkeypatch.delattr("glitnir_mcp.meaning")
    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    with pytest.raises(ModelError, match="extra isn't installed"):
        search_model.load(tmp_path)


# ── getting the model ────────────────────────────────────────────────────────

FILES = {"tokenizer.json": b"words", "onnx/model.onnx": b"numbers"}
PINNED = Model("some/model", "abc", {path: sha256(c).hexdigest() for path, c in FILES.items()})


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[bytes | Exception]]:
    """What the host answers for each address, one answer after another."""
    answers: dict[str, list[bytes | Exception]] = {
        f"https://huggingface.co/some/model/resolve/abc/{path}": [content]
        for path, content in FILES.items()
    }

    def urlopen(url: str, timeout: float) -> io.BytesIO:
        answer = answers[url].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer)

    monkeypatch.setattr(search_model.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(search_model, "_PAUSES", (0, 0))
    return answers


def test_the_model_is_fetched_once(
    tmp_path: Path, host: dict[str, list[bytes | Exception]]
) -> None:
    folder = tmp_path / "new" / "model"
    search_model.fetch(PINNED, folder)
    assert {file.name: file.read_bytes() for file in folder.iterdir()} == {
        "tokenizer.json": b"words",
        "model.onnx": b"numbers",
    }
    search_model.fetch(PINNED, folder)  # the host has nothing left to give

    (folder / "model.onnx").write_bytes(b"numb")
    host["https://huggingface.co/some/model/resolve/abc/onnx/model.onnx"].append(b"numbers")
    search_model.fetch(PINNED, folder)
    assert (folder / "model.onnx").read_bytes() == b"numbers"


def test_another_file_than_the_pinned_one_is_refused(
    tmp_path: Path, host: dict[str, list[bytes | Exception]]
) -> None:
    host["https://huggingface.co/some/model/resolve/abc/onnx/model.onnx"] = [b"others"]
    with pytest.raises(ModelError, match="isn't the pinned file"):
        search_model.fetch(PINNED, tmp_path)
    assert [file.name for file in tmp_path.iterdir()] == ["tokenizer.json"]


def test_a_host_that_turns_a_request_away_is_asked_again(
    tmp_path: Path, host: dict[str, list[bytes | Exception]]
) -> None:
    url = "https://huggingface.co/some/model/resolve/abc/tokenizer.json"
    busy = urllib.error.HTTPError(url, 429, "Too Many Requests", None, None)  # type: ignore[arg-type]
    host[url] = [busy, TimeoutError(), b"words"]
    search_model.fetch(PINNED, tmp_path)
    host[url] = [busy, busy, busy]
    (tmp_path / "tokenizer.json").unlink()
    with pytest.raises(ModelError, match="429"):
        search_model.fetch(PINNED, tmp_path)
    assert [file.name for file in tmp_path.iterdir()] == ["model.onnx"]


async def test_the_start_of_the_log_says_that_meaning_counts(
    real_meaning: Meaning, caplog: pytest.LogCaptureFixture
) -> None:
    from glitnir_mcp import cli

    with caplog.at_level(logging.INFO, logger="glitnir_mcp"):
        assert cli._meaning(MODEL) is not None
    assert "the search goes by words and meaning" in caplog.text
