"""Which words of a text the SRD 5.2 doesn't have.

The SRD is read from ``tests/oracle/``: two chapters-long parts of one transcription, and
the passages that it dropped (see ``SOURCES.md`` there). Every run of five words has to be
in it, and each shorter piece as a whole, whatever the punctuation. Left out of the
comparison is what a different layout of the same text changes: markup, values that stand in
fields of their own, cross-references, and column headings.
"""

from __future__ import annotations

import html
import re
from functools import cache
from pathlib import Path

_ORACLE = Path(__file__).resolve().parents[2] / "tests" / "oracle"
ORACLE_TEXTS = tuple(
    _ORACLE / name for name in ("srd_rules_text.md", "srd_entries_text.md", "srd_dropped_text.md")
)
_RUN = 5
#: Where the first two are from, but for the names of the files: see ``SOURCES.md``.
TRANSCRIPTION = (
    "https://github.com/springbov/dndsrd5.2_markdown/blob/6a3547c1d625fb125fbbcb8ded563f5beff197a8"
)

_TAG = re.compile(r"<[^>]+>")
#: A command stands for a value; with a label it stands for the label.
_COMMAND = re.compile(r"\[\[(?:/item )?([^\[\]]*)\]\](?:\{([^{}]*)\})?")
_REFERENCE = re.compile(r"&Reference\[([^\]=]*?)(?: \w+=\w+)*\](?:\{([^}]*)\})?", re.IGNORECASE)
_LINK = re.compile(r"@\w+\[[^\]]*\](?:\{([^}]*)\})?")
#: Names of entries, as a reference strings them together: "Climbing," and "Speed."
_NAMES = r"(?:[\"(]*[A-Z][\w']*[\w\"').,]*(?: (?:of|and|the))* ?)+"
_POINTER = re.compile(
    r"\((?:[Ss]ee|[Aa]s defined|[Dd]escribed later|(?:[Ee]ach )?[Ee]xplained) [^)]*\)"
    rf"|\*?\bSee also\*? {_NAMES}|^See:? (?:{_NAMES})?$|, See: {_NAMES}$"
    r"|^Requirement: (?:None|(?:Proficiency|Training) with all (?:Martial|Simple|Medium) \w+)$"
    r"|^Spirits: \d$|^Storage: (?:Case|Pouch|Quiver)$"
    r"|^Usage Requirement: (?:Held|Worn or held|Borne on fabric or a Shield)$"
    # One transcription leaves it out.
    r"|_?\bHit:_? ?",
    re.MULTILINE,
)


def passage(heading: str) -> str:
    """The text under ``heading``, which has its marks: "#### Level 10: Self-Restoration"."""
    _, found, rest = ORACLE_TEXTS[1].read_text("utf-8").partition(f"\n{heading}\n")
    if not found:
        raise RuntimeError(f"the transcription of the SRD has no {heading!r}")
    return re.split(r"\n#", rest, maxsplit=1)[0].strip()


def _letters(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _runs(words: list[str]) -> list[str]:
    return [" ".join(words[at : at + _RUN]) for at in range(max(1, len(words) - _RUN + 1))]


@cache
def _srd() -> tuple[str, frozenset[str]]:
    """Its letters, and the letters of each run, which are the faster to look in."""
    text = "\n".join(_POINTER.sub("", path.read_text("utf-8")) for path in ORACLE_TEXTS)
    return _letters(text), frozenset(map(_letters, _runs(text.split())))


def _command(match: re.Match[str]) -> str:
    if match[0].startswith("[[/item"):
        return match[2] or match[1]
    return "\n"


def plain(text: str) -> str:
    text = _TAG.sub("\n", html.unescape(html.unescape(text)))
    text = _REFERENCE.sub(lambda match: match[2] or match[1], text)
    text = _LINK.sub(lambda match: match[1] or "\n", _COMMAND.sub(_command, text))
    return _POINTER.sub("", text)


def not_in_the_srd(text: str) -> list[str]:
    letters, runs = _srd()
    return [
        run
        for piece in re.split(r"\n| \| ", plain(text))
        for run in _runs(piece.split())
        if (it := _letters(run)) not in runs and it not in letters
    ]
