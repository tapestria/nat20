"""Fights as they stood after a call, kept in memory so that the next call goes on from there.

Only a shortcut: a fight's record has all of it, and one that isn't here is played from its
start. So a restart, another server on the same file or a full shelf costs time and nothing else.

A copy is found by the record itself and never by the campaign, and it answers only when the
record begins with the very steps the copy was made of. So a call whose save was refused, or an
older database put back, can't lead to a wrong fight."""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from hashlib import sha256
from zlib import compress, decompress

from glitnir_mcp import srd
from glitnir_mcp.campaign import Fight

# All fights together.
MOST_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class Kept:
    """A fight after its first ``steps`` commands, which used ``answers`` of its Reactions."""

    steps: int
    answers: int
    # What those were, and the homebrew that the fight names.
    past: bytes
    # Mostly the events so far, which shrink to a tenth.
    packed: bytes

    @property
    def battle(self) -> bytes:
        """The bytes ``Shelf.keep`` was given."""
        return decompress(self.packed)


@dataclass
class Shelf:
    """One copy of each fight. The ones untouched for longest go first."""

    most_bytes: int = MOST_BYTES
    _fights: OrderedDict[bytes, Kept] = field(default_factory=OrderedDict)
    _size: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def find(self, fight: Fight) -> Kept | None:
        """The latest copy, if it is of this fight's own past."""
        start = _start(fight)
        with self._lock:
            kept = self._fights.get(start)
            if kept is None:
                return None
            self._fights.move_to_end(start)
        return kept if _past(fight, kept.steps, kept.answers) == kept.past else None

    def keep(self, fight: Fight, steps: int, answers: int, battle: bytes) -> None:
        start = _start(fight)
        kept = Kept(steps, answers, _past(fight, steps, answers), compress(battle, 1))
        with self._lock:
            self._drop(start)
            self._fights[start] = kept
            self._size += len(kept.packed)
            while self._size > self.most_bytes:
                self._drop(next(iter(self._fights)))

    def forget(self, fight: Fight) -> None:
        """Make room at once: this fight is over."""
        with self._lock:
            self._drop(_start(fight))

    def clear(self) -> None:
        with self._lock:
            self._fights.clear()
            self._size = 0

    def _drop(self, start: bytes) -> None:
        if gone := self._fights.pop(start, None):
            self._size -= len(gone.packed)


def _start(fight: Fight) -> bytes:
    return _hash(_opening(fight))


def _opening(fight: Fight) -> str:
    """How the fight began, its dice seed and the rules version included."""
    return fight.model_dump_json(exclude={"commands", "reactions"})


def _past(fight: Fight, steps: int, answers: int) -> bytes:
    """The first steps and answers of the fight, and the homebrew it names up to there: what the
    engine reads that the record doesn't have. An account may have hundreds of others."""
    commands = [command.model_dump_json() for command in fight.commands[:steps]]
    record = "\n".join([_opening(fight), *commands, repr(fight.reactions[:answers])])
    own = (*srd.own_items().items(), *srd.own_monsters().items())
    return _hash("\n".join([record, *(e.model_dump_json() for slug, e in own if slug in record)]))


def _hash(text: str) -> bytes:
    return sha256(text.encode()).digest()


SHELF = Shelf()


__all__ = ["SHELF", "Kept", "Shelf"]
