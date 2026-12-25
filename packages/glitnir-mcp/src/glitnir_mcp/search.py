"""Finding an SRD entry by its name, or by words that say what it is. With the search
model at hand it also goes by what the query means."""

from __future__ import annotations

import difflib
import math
import re
import threading
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

from dnd5e_srd_data import CreatureType

from glitnir_mcp import srd
from glitnir_mcp.errors import GameError
from glitnir_mcp.handling import handling
from glitnir_mcp.items import kind_of
from glitnir_mcp.srd import Category

if TYPE_CHECKING:
    from glitnir_mcp.meaning import Meaning

MAX_RESULTS = 20
# What a word in an entry's name or summary counts for, against one in its text.
_HEADING = 2.0
# BM25, the usual ranking for word search, at its usual settings: how soon a
# repeated word stops adding, and how much a long text is held back.
_REPEATS, _LENGTH = 1.2, 0.75
# What a name with a word in part counts for, against one with the whole word.
_PART = 0.5
# An entry this far below the best match shares only stray words with the query.
_WORTH_SHOWING = 0.2
# What a rule counts for, against the spell, monster or item it speaks of: the rules mention
# everything. Measured on searches with known answers.
_RULE = 0.95
# What the entry nearest in meaning counts for, against the best match by words, and how
# many of the nearest count at all. Measured on searches with known answers.
_MEANING, _NEAREST = 2.0, 100
# When no entry is nearer than this and a word of the query is unknown, nothing seems to be
# what was asked for. Measured on searches for things that the SRD lacks.
_FAR = 0.76
_GUESSED = (
    "Nothing here has these words as written, so the list is a guess from their meaning. The "
    "SRD may not have what was asked for."
)
_BY_MEANING = "none of the words, near in meaning"

# Longest first. Both sides go through this, so a stem only has to be the same
# for each form of a word, not a word itself.
_ENDINGS = (
    ("bility", "bl"),
    ("ation", "at"),
    ("ness", ""),
    ("ance", ""),
    ("ant", ""),
    ("ity", ""),
    ("ion", ""),
    ("ing", ""),
    ("ed", ""),
    ("ly", ""),
    ("e", ""),
)
# Wolves and wolf, but not saves and safe.
_F_PLURALS = re.compile("(dwar|el|hal|kni|sta|thie|wol)ves$")
_SMALL_WORDS = (
    "a an and are as at be by can do does for from has have how i in is it its me my of on or "
    "some that the their them this to what when which who with you your"
)
_IGNORED = frozenset(_SMALL_WORDS.split())


@dataclass(frozen=True)
class _Index:
    """Every word of the SRD, and what it says about each entry that has it."""

    entries: tuple[tuple[Category, str, str], ...]
    # How many words the entries have on average, in their headings and in their texts.
    average: tuple[float, float]
    # Each entry's name as stems, each stem once.
    names: list[list[str]]
    in_names: frozenset[str]
    # stem -> entry number -> how much it speaks for the entry
    weights: Mapping[str, Mapping[int, float]]
    # stem -> how rare it is
    rarity: Mapping[str, float]
    # Each word as it is written -> its stem.
    written: Mapping[str, str]


@dataclass(frozen=True)
class Homebrew:
    """An entry of a campaign's own. No index keeps it: each search is given its campaign's."""

    category: Category
    slug: str
    name: str
    # What a list says of it, such as "ring, rare".
    kind: str
    # The whole entry without its name.
    text: str
    # What ``handling`` says of the weapon or armor it is an example of.
    handling: str = ""


@dataclass(frozen=True)
class Nearest:
    """What comes nearest to a query, best first."""

    slugs: list[str]
    # Those of them that have every word of the query.
    worded: list[str]
    # Nothing seems to be what was asked for.
    guessed: bool


@dataclass(frozen=True)
class _Word:
    """A word of the query, and what the SRD has for it."""

    asked: str
    known: bool
    # The word it was taken for: itself, a name's word it misspells, or nothing.
    read: str
    # stem -> how fully it matches
    stems: Mapping[str, float]


# ── words ────────────────────────────────────────────────────────────────────


@lru_cache(maxsize=20_000)  # room for the SRD's own words; players type the rest
def stem_of(word: str) -> str:
    """The part that a word's forms share: flying, flies and fly are "fli"."""
    word = _F_PLURALS.sub(r"\1f", word)
    if word.endswith(("ies", "ied")) and len(word) > 4:
        word = word[:-3] + "y"
    elif word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        word = word[:-1]
    for ending, instead in _ENDINGS:
        rest = word.removesuffix(ending)
        shortest = 4 if ending in ("ion", "ity", "ness") else 3
        if rest != word and len(rest) >= shortest and re.search("[aeiouy]", rest):
            word = rest + instead
            break
    # So that zombies, which could come from "zomby", meets zombie.
    if word.endswith("y"):
        word = word[:-1] + "i"
    return word[:-1] if len(word) > 3 and word[-1] == word[-2] else word


def telling(text: str) -> list[str]:
    """The words of ``text`` but the small ones, or all of them when it has no others."""
    words = srd.key(text).split()
    return [word for word in words if word not in _IGNORED] or words


# What nearly every stat block has. Its numbers would answer "CR 5".
_IN_EVERY_BLOCK = re.compile(r"\bInitiative [+-]\d+ \(\d+\)|\breach 5 ft\b")


def _telling_text(text: str) -> str:
    return _IN_EVERY_BLOCK.sub("", text)


def _stems(text: str) -> list[str]:
    return [stem_of(word) for word in srd.key(text).split() if word not in _IGNORED]


def _read(query: str, index: _Index) -> list[_Word]:
    """The query's words, a misspelled one put right."""
    words: list[str] = []
    for word in srd.key(query).split():
        joined = stem_of(words[-1] + word) if words else ""
        # "long sword" is Longsword, but "waterring" is no more than its first word.
        if joined in index.in_names and joined != stem_of(words[-1]):
            words[-1] += word
        else:
            words.append(word)
    different = {stem_of(word): word for word in words if word not in _IGNORED}
    return [_look_up(word, index) for word in different.values()]


def _look_up(word: str, index: _Index) -> _Word:
    """What ``word`` stands for: itself, the longer words it is part of, or the
    one it misspells."""
    stem = stem_of(word)
    known = stem in index.weights
    # A word that stands nowhere whole may be part of any other: "necro" of necromancy.
    stems = {
        whole: _PART
        for written, whole in index.written.items()
        if (not known or whole in index.in_names) and is_part(word, written)
    }
    if known:
        stems[stem] = 1.0
    if stems:
        return _Word(word, known, word, stems)
    read = _nearest(word, index)
    return _Word(word, known, read, {stem_of(read): 1.0} if read else {})


def is_part(word: str, whole: str) -> bool:
    """Whether ``word`` begins ``whole``, as in Counterspell, or ends it, as in
    Breastplate and Hobgoblin. "low" is no part of Hallow: both parts are too short."""
    if not word.isascii():  # Chinese and others write many words as one.
        return word in whole
    if word.endswith("s") and not word.endswith("ss"):  # Swords are of many names.
        word = word[:-1]
    if whole.startswith(word):
        return len(word) >= 3
    before = len(whole) - len(word)
    return whole.endswith(word) and (len(word) >= 6 or (len(word) >= 3 and before >= 4))


def _nearest(word: str, index: _Index) -> str:
    """The word of a name that ``word`` most likely misspells, or nothing."""
    names = sorted(written for written, stem in index.written.items() if stem in index.in_names)
    near = difflib.get_close_matches(word, names, cutoff=0.75)
    # "bleeding" is a word of its own, and no "being".
    near = [name for name in near if len(word) - len(name) <= 2]
    # Of two as close, the one with the same letters: "gahst" is Ghast, not Ghost.
    return max(near, key=lambda name: sorted(name) == sorted(word), default="")


# ── the index ────────────────────────────────────────────────────────────────


_INDEXING = threading.Lock()


def _index() -> _Index:
    """The index, built at the first search. It takes seconds and much memory, so searches
    that come at once wait for one of them to build it."""
    with _INDEXING:
        return _built()


@lru_cache(maxsize=1)
def _built() -> _Index:
    entries = srd.index()
    full = [
        _telling_text(f"{srd.full_text(category, slug)}\n{handling(category, slug)}")
        for category, slug, _ in entries
    ]
    texts = [_stems(text) for text in full]
    written = {word: stem_of(word) for text in full for word in srd.key(text).split()}
    headings = [
        _stems(f"{name} {category} {_summary(category, slug)}") for category, slug, name in entries
    ]
    names = [list(dict.fromkeys(_stems(name))) for _, _, name in entries]
    average = (
        sum(map(len, headings)) / len(entries),
        sum(map(len, texts)) / len(entries),
    )
    weights: defaultdict[str, dict[int, float]] = defaultdict(dict)
    for number, (heading, text) in enumerate(zip(headings, texts, strict=True)):
        for stem, weight in _weights(heading, text, average).items():
            weights[stem][number] = weight
    return _Index(
        entries=entries,
        average=average,
        names=names,
        in_names=frozenset(stem for name in names for stem in name),
        weights={stem: dict(having) for stem, having in weights.items()},
        rarity={
            stem: math.log(1 + (len(entries) - len(having) + 0.5) / (len(having) + 0.5))
            for stem, having in weights.items()
        },
        written=written,
    )


def _weights(heading: list[str], text: list[str], average: tuple[float, float]) -> dict[str, float]:
    """How much each stem of an entry speaks for it."""
    weights: defaultdict[str, float] = defaultdict(float)
    for stems, worth, usual in ((heading, _HEADING, average[0]), (text, 1.0, average[1])):
        damped = _REPEATS * (1 - _LENGTH + _LENGTH * len(stems) / usual)
        for stem, count in Counter(stems).items():
            weights[stem] += worth * count * (_REPEATS + 1) / (count + damped)
    return dict(weights)


def _with(homebrew: Sequence[Homebrew]) -> _Index:
    """The index with a campaign's own entries after the SRD's, for one search."""
    index = _index()
    if not homebrew:
        return index
    names = [list(dict.fromkeys(_stems(entry.name))) for entry in homebrew]
    written: dict[str, str] = {}
    weights: defaultdict[str, dict[int, float]] = defaultdict(dict)
    for number, entry in enumerate(homebrew, len(index.entries)):
        has = _words_of(entry)
        written |= has.written
        for stem, weight in has.weights.items():
            weights[stem][number] = weight
    # A word that the SRD doesn't have is as rare as its rarest.
    rarest = max(index.rarity.values())
    return _Index(
        entries=(*index.entries, *((e.category, e.slug, e.name) for e in homebrew)),
        average=index.average,
        names=[*index.names, *names],
        in_names=index.in_names.union(*names),
        weights={
            **index.weights,
            **{stem: {**index.weights.get(stem, {}), **has} for stem, has in weights.items()},
        },
        rarity={**dict.fromkeys(weights, rarest), **index.rarity},
        written={**index.written, **written},
    )


@dataclass(frozen=True)
class _Words:
    weights: Mapping[str, float]
    written: Mapping[str, str]


@lru_cache(maxsize=1024)
def _words_of(entry: Homebrew) -> _Words:
    heading = _stems(f"{entry.name} {entry.category} {entry.kind}")
    text = _telling_text(f"{entry.name}\n{entry.text}\n{entry.handling}")
    return _Words(
        _weights(heading, _stems(text), _index().average),
        {word: stem_of(word) for word in srd.key(text).split()},
    )


def _summary(category: Category, slug: str) -> str:
    entry = srd.lookup(category, slug)
    if category == "monsters":
        kind = f"{entry.creature_size} {entry.creature_type}"
        return f"{kind}, CR {srd.challenge(entry.cr)}"
    if category == "spells":
        return srd.spell_kind(entry)
    if category == "items":
        return f"{kind_of(entry)}, {str(entry.rarity).replace('_', ' ')}"
    if category == "rules":
        return str(entry.chapter)
    return ""


# ── searching ────────────────────────────────────────────────────────────────


def search(
    query: str,
    category: Category | None = None,
    *,
    creature_type: CreatureType | None = None,
    min_cr: float | None = None,
    max_cr: float | None = None,
    meaning: Meaning | None = None,
) -> str:
    """The entries that ``query`` names or describes, best first. The filters
    alone list the monsters that fit, weakest first. Without ``meaning`` only words count."""
    filtered = (creature_type, min_cr, max_cr) != (None, None, None)
    if filtered and category not in (None, "monsters"):
        raise GameError(
            "creature_type, min_cr and max_cr are for monsters. Leave them out to search "
            f"{category}."
        )
    if min_cr is not None and max_cr is not None and min_cr > max_cr:
        raise GameError("min_cr is above max_cr. Swap them.")
    described = bool(srd.key(query))
    if not described and not filtered:
        raise GameError("Give a word or a name to search for.")
    allowed = [
        number
        for number, (kind, slug, _) in enumerate(srd.index())
        if category in (None, kind)
        and (not filtered or (kind == "monsters" and _fits(slug, creature_type, min_cr, max_cr)))
    ]
    if described:
        doubts, found, more, near = _described(query, allowed, meaning)
    else:
        doubts, found, more, near = "", sorted(allowed, key=_challenge), "", set()
        if rest := [srd.index()[number][1] for number in found[MAX_RESULTS:]]:
            more = f"{len(rest)} more: {', '.join(rest)}."
    if found:
        return "\n".join(filter(None, [doubts, *_listed(found, near), more, srd.SOURCE]))
    hint = "Widen the filters, or leave one out." if filtered else "Try other words for it."
    nothing = f"Nothing in SRD 5.2 matches{f' {query[:80]!r}' if described else ''}. {hint}"
    return " ".join(filter(None, [nothing, doubts]))


def _described(
    query: str, allowed: list[int], meaning: Meaning | None
) -> tuple[str, list[int], str, set[int]]:
    """What to know about the answer before reading it, the entries that ``query`` names or
    describes, best first, how many more of them have its words, and which ones have none."""
    words = _read(query, _index())
    nearness = meaning.nearness(query) if meaning is not None else None
    scores, found = _found(words, allowed, _index(), nearness)
    guessed = nearness is not None and bool(allowed) and _unread(words, scores)
    sure = bool(scores) and all(word.known for word in words)
    doubts = "" if sure else _doubts(query, words, found, allowed)
    if scores and all(word.read for word in words):
        doubts = " ".join(filter(None, [doubts, _apart(words, allowed)]))
    # An entry can have a word and still be too far below the best match to count for it.
    index = _index()
    having = {n for word in words for stem in word.stems for n in index.weights[stem]}
    rest = len(scores.keys() - found[:MAX_RESULTS])
    match = "matches" if rest == 1 else "match"
    return (
        " ".join(filter(None, [doubts, _GUESSED if guessed else ""])),
        found,
        f"{rest} more {match}. Add a word or a filter to narrow it down." if rest else "",
        set() if guessed else set(found) - having,
    )


def _together(words: list[_Word], index: _Index) -> set[int]:
    """The entries that have every one of the words."""
    having = [{n for stem in word.stems for n in index.weights[stem]} for word in words]
    return set.intersection(*having) if having else set()


def _apart(words: list[_Word], allowed: list[int]) -> str:
    """That no entry has the query's words together. Each alone finds something, so the
    list would pass for an answer when the SRD lacks what was asked for."""
    if len(words) < 2:
        return ""
    index = _index()
    together = _together(words, index) & set(allowed)
    if not together:
        return "No entry has all of these words. The SRD may not have what was asked for."
    asked = {stem_of(word.asked) for word in words}
    # The rules' names are everyday words, such as fire damage. They ask for nothing by name.
    kinds = zip(index.entries, index.names, strict=True)
    of_things = {stem for entry, name in kinds if entry[0] != "rules" for stem in name}
    if asked <= of_things and not any(asked <= set(index.names[n]) for n in together):
        return "No entry has all of these words in its name."
    return ""


def _found(
    words: list[_Word], allowed: list[int], index: _Index, nearness: list[float] | None
) -> tuple[dict[int, float], list[int]]:
    """The scores by words alone, and the entries in the order that the whole search puts
    them in."""
    scores, named = _ranked(words, allowed, index)
    if nearness is None or not allowed:
        return scores, list(scores)
    nearness = [near * _worth(number, index) for number, near in enumerate(nearness)]
    nearest = sorted(allowed, key=lambda number: -nearness[number])[:_NEAREST]
    if any(word.known for word in words):
        return scores, _mixed(scores, named, nearness, nearest, allowed)
    # A word cut short or misspelled is found by its letters, but misleads the model.
    return scores, [*scores, *(number for number in nearest if number not in scores)]


def _unread(words: list[_Word], scores: Mapping[int, float]) -> bool:
    """Whether no word of the query, as it was written, led to anything."""
    return not scores or all(word.read != word.asked for word in words)


def _mixed(
    scores: Mapping[int, float],
    named: set[int],
    nearness: list[float],
    nearest: list[int],
    allowed: list[int],
) -> list[int]:
    """The matches by words and the entries nearest in meaning, in one order. An exact name
    stays first."""
    # Nearness means little by itself: what counts is how far an entry stands out here.
    usual = sum(nearness[number] for number in allowed) / len(allowed)
    furthest = max(nearness[nearest[0]] - usual, 1e-9)
    best = max(scores.values(), default=0)
    mixed = defaultdict(float, {n: math.sqrt(score / best) for n, score in scores.items()})
    for number in nearest:
        mixed[number] += _MEANING * (nearness[number] - usual) / furthest
    exact = [number for number in scores if number in named]
    return exact + sorted(mixed.keys() - named, key=lambda number: -mixed[number])


def _doubts(query: str, words: list[_Word], found: list[int], allowed: list[int]) -> str:
    """How the search read a word that the SRD doesn't have, and the names that
    the query may have meant."""
    says = [_misread(words)] if _misread(words) else []
    if found:
        says += [f"No entry has the word {w.asked!r}." for w in words if not w.read]
    listed = {srd.index()[number][1] for number in found[:MAX_RESULTS]}
    slugs = [srd.index()[number][1] for number in allowed]
    close = [slug for slug in srd.close_names(srd.key(query), slugs) if slug not in listed]
    if close:
        says.append(f"Close names: {', '.join(close)}.")
    return " ".join(says)


def _misread(words: list[_Word]) -> str:
    """What each misspelled word was taken for."""
    return " ".join(
        f"Read {w.asked!r} as {w.read!r}." for w in words if w.read not in ("", w.asked)
    )


def _listed(found: list[int], near: set[int]) -> list[str]:
    """A line for each of the first entries, which says so of those in ``near``."""
    lines = []
    for number in found[:MAX_RESULTS]:
        kind, slug, name = srd.index()[number]
        points = f"{srd.lookup(kind, slug).hp} HP" if kind == "monsters" else ""
        why = _BY_MEANING if number in near else ""
        facts = filter(None, [srd.shown(slug), _summary(kind, slug), points, why])
        lines.append(f"- {srd.shown(name)} ({kind}): {', '.join(facts)}")
    return lines


def _fits(
    slug: str, creature_type: CreatureType | None, min_cr: float | None, max_cr: float | None
) -> bool:
    monster = srd.lookup("monsters", slug)
    return (
        creature_type in (None, monster.creature_type)
        and (min_cr is None or monster.cr >= min_cr)
        and (max_cr is None or monster.cr <= max_cr)
    )


def _challenge(number: int) -> float:
    return float(srd.lookup("monsters", srd.index()[number][1]).cr)


def _ranked(
    words: list[_Word], allowed: Iterable[int], index: _Index
) -> tuple[dict[int, float], set[int]]:
    """How well each allowed entry matches, the exact name first, then best first, and
    which ones have that name."""
    words = [word for word in words if word.stems]
    scores: defaultdict[int, float] = defaultdict(float)
    held: defaultdict[int, float] = defaultdict(float)
    for word in words:
        rarity = _rarity(word, index)
        best: defaultdict[int, float] = defaultdict(float)
        for stem, worth in word.stems.items():
            for number, weight in index.weights[stem].items():
                best[number] = max(best[number], worth * weight)
        for number, weight in best.items():
            scores[number] += rarity * weight
            held[number] += rarity
    # One rare word is a weaker match than most of what was asked.
    ranked = {
        number: scores[number] * held[number] * _worth(number, index)
        for number in allowed
        if number in scores
    }
    asked = list(dict.fromkeys(stem_of(word.read) for word in words))
    named = {number for number in ranked if index.names[number] == asked}
    enough = _WORTH_SHOWING * max(ranked.values(), default=0)
    written = [word.asked for word in words]

    def place(number: int) -> tuple[bool, bool, bool, float, str]:
        kind, _, name = index.entries[number]
        exact = number in named
        # Action comes before Actions, and the spell Darkvision before the rule of that name.
        return (
            not exact,
            exact and telling(name) != written,
            exact and kind == "rules",
            -ranked[number],
            name,
        )

    order = sorted((n for n, score in ranked.items() if score >= enough or n in named), key=place)
    return {number: ranked[number] for number in order}, named


def _worth(number: int, index: _Index) -> float:
    return _RULE if index.entries[number][0] == "rules" else 1.0


def _rarity(word: _Word, index: _Index) -> float:
    own = index.rarity.get(stem_of(word.read))
    return own if own is not None else max(index.rarity[stem] for stem in word.stems)


# ── a campaign's items and monsters ──────────────────────────────────────────


@dataclass(frozen=True)
class Question:
    """A query as the search reads it, beside the homebrew of the campaign that asks."""

    query: str
    homebrew: Sequence[Homebrew]
    _words: list[_Word]
    _index: _Index

    @property
    def respelled(self) -> str:
        """The query with its misspelled words put right, as far as a name has them."""
        return " ".join(word.read or word.asked for word in self._words)

    @property
    def put_right(self) -> set[str]:
        """The words that stand in ``respelled`` for misspelled ones."""
        return {word.read for word in self._words if word.read not in ("", word.asked)}

    @property
    def read(self) -> str:
        """What each misspelled word was taken for."""
        return _misread(self._words)

    def nearest(
        self, category: Category, allowed: Collection[str], meaning: Meaning | None
    ) -> Nearest:
        """The entries of a category that the query describes, of those with the ``allowed``
        slugs. The homebrew stands in one order with the SRD's."""
        words, index = self._words, self._index
        numbers = [
            number
            for number, (kind, slug, _) in enumerate(index.entries)
            if kind == category and slug in allowed
        ]
        nearness = meaning.nearness(self.query, self.homebrew) if meaning is not None else None
        scores, found = _found(words, numbers, index, nearness)
        unknown = any(word.read != word.asked for word in words)
        if nearness is not None and numbers:
            unknown = unknown and max(nearness[number] for number in numbers) < _FAR
        worded = _together(words, index)
        return Nearest(
            slugs=list(dict.fromkeys(index.entries[number][1] for number in found)),
            worded=[index.entries[number][1] for number in found if number in worded],
            guessed=unknown or _unread(words, scores),
        )


def ask(query: str, homebrew: Sequence[Homebrew]) -> Question:
    index = _with(homebrew)
    return Question(query, homebrew, _read(query, index), index)


__all__ = ["Homebrew", "Nearest", "Question", "ask", "is_part", "search", "stem_of", "telling"]
