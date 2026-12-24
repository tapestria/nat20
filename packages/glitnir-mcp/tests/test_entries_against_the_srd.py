"""What the server shows of the SRD, word for word against a transcription of it.

The dataset's own tests find words that the SRD hasn't. This finds what is missing, cut short
or has another number: each trait and action of a monster, and each entry with a passage of its
own, is read through a client and compared with that passage. ``known_differences.json`` has the
differences that are known: most are tables that upstream links to and the dataset leaves out, or
entries that the SRD has as one and the dataset as several. Add none that nobody has looked at.
With ``KNOWN_DIFFERENCES`` set to a path, the test writes what it finds there."""

from __future__ import annotations

import difflib
import html
import json
import os
import re
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from glitnir_mcp import srd

from .conftest import Player

_ORACLE = Path(__file__).parents[2] / "dnd5e-srd-data" / "tests" / "oracle"
_KNOWN = Path(__file__).with_name("known_differences.json")
_COMPARED: tuple[srd.Category, ...] = ("spells", "items", "feats", "features")

_HEADING = re.compile(r"(#{1,6}) (.+)")
#: "**Name.** Its text", with the emphasis in the order each part of the transcription has it.
_RUN_IN = re.compile(
    r"\s*(?:- )?(?:\*\*\*|\*\*_|_\*\*|\*\*)(.+?)[.:]?(?:\*\*\*|_\*\*|\*\*_|\*\*)[.:]?(.*)"
)
#: What the server shows as facts above the text, and the SRD in lines of their own.
_FACTS = re.compile(
    r"^\*[^*\n]+\*$|^\*\*(?:Casting Time|Range|Components?|Duration|Prerequisite|Weight)s?:?\*\*.*$"
    r"|^Table: ?",
    re.MULTILINE,
)
_POINTERS = re.compile(r"\((?:see|See) [^)]*\)|\bSee also [^.\n]*\.?")
#: What a name says in brackets of when an act can be used: "(Humanoid or Hybrid Form Only)".
_WHEN = re.compile(r"[^(;]+ (?:Only|Rest)(?=\))|Requires [^)]+")
#: The transcription's slips and its marks for a stat block inside an entry.
_SLIPS = (
    (r"^> ?", ""),
    (r"^- \*\*At Will:\*\*$", ""),
    (r"^\*\*_?\.?([^.*]+)\. ([^*]+ (?:Roll|Throw)):_\*\*", r"**_\1._** \2:"),
    ("HitomThe", "Hit or Miss: The"),
)
_PARTS = {"Traits", "Actions", "Bonus Actions", "Reactions", "Legendary Actions"}
_CALLED = {"animated-rug-of-smothering": "rug", "will-o-wisp": "wisp"}
Passages = dict[str, list[str]]


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\(.*?\)|^Level \d+: ", "", name).lower())


def _passages() -> tuple[Passages, dict[str, Passages], list[str]]:
    """The SRD's texts by heading, those of each monster's acts, and those without a heading."""
    dropped = (_ORACLE / "srd_dropped_text.md").read_text("utf-8")
    text = (_ORACLE / "srd_entries_text.md").read_text("utf-8") + dropped
    for slip, put_right in _SLIPS:
        text = re.sub(slip, put_right, text, flags=re.MULTILINE)
    lines = text.splitlines()
    heads: list[tuple[int, int, str, str]] = []
    for at, line in enumerate(lines):
        if found := _HEADING.match(line):
            heads.append((at, len(found[1]), found[2].strip("* "), ""))
        elif found := _RUN_IN.match(line):
            heads.append((at, 10 if line.lstrip().startswith("- ") else 9, found[1], found[2]))
    entries: Passages = defaultdict(list)
    acts: dict[str, Passages] = defaultdict(lambda: defaultdict(list))
    monster = ""
    in_acts = False
    for number, (at, level, name, rest) in enumerate(heads):
        end = next((a for a, deep, *_ in heads[number + 1 :] if deep <= level), len(lines))
        text = "\n".join([rest, *lines[at + 1 : end]])
        if level < 9:
            in_acts = name in _PARTS
            monster = monster if in_acts else _key(name)
        if level == 9 and in_acts:
            text = "\n".join([text, *_WHEN.findall(name)])
            acts[monster][_key(name)].append(text)
            acts[""][_key(name)].append(text)
        elif not in_acts:
            entries[_key(name)].append(text)
    blocks = re.split(r"\n\n(?!- )", dropped)
    return entries, acts, [re.sub(r"^\*\*_.+?_\*\*", "", block) for block in blocks]


def _words(text: str) -> list[str]:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text)).replace("’", "'").replace("−", "-")
    text = re.sub(r"(\d)e/Day", r"\1/Day", text)
    text = re.sub(r"\|[-| :]*\|", " ", _POINTERS.sub("", text))
    text = re.sub(r"\bft\b\.?", "feet", text).replace("'s", "s").lower()
    return re.findall(r"[a-z0-9]+", text)


def _short(words: list[str]) -> str:
    return " ".join(words if len(words) <= 12 else [*words[:10], f"(+{len(words) - 10} words)"])


def _differences(ours: str, passage: str) -> list[str]:
    a, b = _words(ours), _words(passage)
    if "".join(a) == "".join(b):
        return []
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    # Before the text the server shows facts, such as a spell's level and range.
    return [
        f"{' '.join(a[max(0, i - 3) : i])} [{_short(a[i:j])}], the SRD: [{_short(b[k:m])}]"
        for what, i, j, k, m in matcher.get_opcodes()
        if what != "equal" and "".join(a[i:j]) != "".join(b[k:m]) and (i, what) != (0, "delete")
    ]


def _least(ours: str, passages: Iterable[str]) -> list[str] | None:
    found = [_differences(ours, passage) for passage in passages]
    return min(found, key=lambda rows: len("".join(rows)), default=None)


def _unnamed(text: str, slug: str, name: str) -> str:
    """``text`` with one word for the monster, whichever part of its name the text has."""
    words = re.sub(r" \(.*", "", name).lower().split()
    called = {" ".join(words), " ".join(words[-2:]), words[-1], words[0], _CALLED.get(slug, "")}
    if "dragon" in words:
        called.add("dragon")
    text = re.sub(r"[*_]", "", text).replace("’", "'")
    for part in sorted(called - {"", "of", "swarm"}, key=len, reverse=True):
        text = re.sub(rf"\b{re.escape(part)}(?:'s)?\b", "NAME", text, flags=re.IGNORECASE)
    return re.sub(r"\bHit: |(?<=Roll: \+\d) to hit|(?<=Roll: \+\d\d) to hit", "", text)


def _known(found: dict[str, object]) -> object:
    if new := os.environ.get("KNOWN_DIFFERENCES"):
        Path(new).write_text(json.dumps(found, indent=1, ensure_ascii=False) + "\n", "utf-8")
    return json.loads(_KNOWN.read_text("utf-8"))


async def _shown(player: Player, category: str, slug: str) -> str:
    """An entry without the server's own notes under it."""
    text = await player.call("get_srd_entry", name=slug, category=category)
    notes = r"\n(?:Of the same name: |Source: |In a fight it |.+ has no damage dice, because )"
    return re.split(notes, text)[0]


async def test_every_entry_says_what_the_srd_says(player: Player) -> None:
    entries, acts, dropped = _passages()
    different: dict[str, list[str]] = {}
    alone: list[str] = []
    missing: list[str] = []
    for category, slug, name in srd.index():
        # An item without a description is a row of a table in the SRD, a Longsword for one.
        if category in _COMPARED and srd.lookup(category, slug).description:
            text = (await _shown(player, category, slug)).partition("\n")[2]
            rows = _least(text, [_FACTS.sub("", p) for p in entries.get(_key(name), [])])
            if rows is None:
                alone.append(f"{category}/{slug}")
            elif rows:
                different[f"{category}/{slug}"] = rows
        if category != "monsters":
            continue
        shown = await _shown(player, category, slug)
        absent = set(acts.get(_key(name), ()))
        for act, label, text in re.findall(
            r"^- (.+?)( \([^)\n]*\))?: ((?:.|\n(?!- [A-Z][^\n:]*: |Actions:|Legendary actions))*)",
            shown.partition("\nTraits:")[2] or shown.partition("\nActions:")[2],
            re.MULTILINE,
        ):
            absent.discard(_key(act))
            ours = _unnamed("\n".join([text, *_WHEN.findall(f"{act}{label}")]), slug, name)
            # The stat block a spell or an item brings stands under a name of its own.
            own = acts[_key(name)].get(_key(act)) or acts[""].get(_key(act), [])
            rows = _least(ours, [_unnamed(p, slug, name) for p in own])
            if rows == [] or any(_words(ours) == _words(_unnamed(p, slug, name)) for p in dropped):
                continue
            if rows is None:
                alone.append(f"monsters/{slug}/{act}")
            else:
                different[f"monsters/{slug}/{act}"] = rows
        missing += [f"monsters/{slug}/{act}" for act in sorted(absent)]
    found = {
        "different": different,
        "missing": missing,
        "without a passage of their own": alone,
    }
    assert found == _known(found)
