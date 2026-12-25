"""What a corrected character keeps of the picks it had. A pick stays where the rules still have a
place for it. One that no longer fits is taken off and named, and which of several equal picks makes
room for a new one is the player's to say."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from dnd5e_engine import BuildRefusedError
from nat20_bridge.models import BuildRequest

from glitnir_mcp import picks, srd
from glitnir_mcp.campaign import Character
from glitnir_mcp.errors import GameError
from glitnir_mcp.owed import audit
from glitnir_mcp.rooms import by_kind, top_spell_level
from glitnir_mcp.roster import derive

# The order of the fields of ``Held``.
_PLACES = ("choice", "pick", "spell", "book")


class Pick(NamedTuple):
    # "choice" goes to the build, "pick" stays on the character, "spell" and "book" are spells.
    where: str
    value: str


@dataclass(frozen=True)
class Held:
    """The picks of a character, in the four places they are kept."""

    choices: tuple[str, ...] = ()
    own: tuple[str, ...] = ()
    spells: tuple[str, ...] = ()
    book: tuple[str, ...] = ()

    @classmethod
    def of(cls, character: Character) -> Held:
        return cls(
            character.build.selected_choices,
            tuple(character.picks),
            tuple(character.spells),
            tuple(character.spellbook),
        )

    def picks(self) -> list[Pick]:
        return [
            *(Pick("choice", value) for value in self.choices),
            *(Pick("pick", value) for value in self.own),
            *(Pick("spell", value) for value in self.spells),
            *(Pick("book", value) for value in self.book),
        ]

    @classmethod
    def from_picks(cls, chosen: Iterable[Pick]) -> Held:
        places: dict[str, dict[str, None]] = {
            key: {} for key in ("choice", "pick", "spell", "book")
        }
        for pick in chosen:
            places[pick.where][pick.value] = None
        return cls(*(tuple(places[key]) for key in ("choice", "pick", "spell", "book")))


@dataclass(frozen=True)
class Carried:
    held: Held
    # Taken off because the character as it is now has no place for them.
    gone: tuple[str, ...] = ()
    # Taken off because a new pick took their place, which was the only one it could take.
    replaced: tuple[str, ...] = ()
    # The old picks that stay.
    stays: tuple[str, ...] = ()
    # Where the server would have to guess: the new picks, and the old ones of which one goes.
    crowded: tuple[tuple[str, ...], tuple[str, ...]] | None = None


def trial(build: BuildRequest, held: Held) -> Character:
    """A character that only the rules look at."""
    return Character(
        id="char:trial",
        name="Trial",
        build=build.model_copy(update={"selected_choices": held.choices}),
        spells=list(held.spells),
        spellbook=list(held.book),
        picks=list(held.own),
        hp=1,
        spell_slots={},
        pact_slots={},
        hit_dice={},
    )


def leftovers(character: Character, *, copied: bool) -> dict[str, list[str]]:
    """What the build has no place for, by kind. ``copied``: the character had a book already,
    so Wizard spells they found may be in it besides the ones their levels give."""
    left = audit(character).left
    classes = character.build.classes or {}
    if copied and "spellbook" in left:
        # SRD 5.2 lets a Wizard copy the spells they find into the book.
        left["spellbook"] = _not_to_copy(left["spellbook"], classes["wizard"])
    return {kind: names for kind, names in left.items() if names}


def _not_to_copy(spells: Collection[str], reached: int) -> list[str]:
    top = top_spell_level("wizard", reached)
    docs = [srd.lookup("spells", spell) for spell in spells]
    return [doc.slug for doc in docs if not 1 <= doc.level <= top or "wizard" not in doc.classes]


def _misfits(build: BuildRequest, chosen: Sequence[Pick]) -> int | None:
    """How many of the picks have no place, or ``None`` where the rules refuse the whole."""
    who = trial(build, Held.from_picks(chosen))
    try:
        derive(who.build)
        return sum(map(len, leftovers(who, copied=True).values()))
    except (BuildRefusedError, GameError):
        return None


def fits(build: BuildRequest, held: Held, more: Pick) -> bool:
    """Whether one more pick has a place beside the others."""
    before = _misfits(build, held.picks())
    after = _misfits(build, [*held.picks(), more])
    return after is not None and (before is None or after <= before)


# Picks that others build on come first: a score before a feat's skill, a skill before
# Expertise in it, the book before what is prepared from it.
def _rank(pick: Pick) -> int:
    kind, colon, _ = pick.value.partition(":")
    if pick.where == "choice":
        if kind in ("asi", "feat", "background"):
            return 0
        if not colon:
            return 1
        return 3 if kind in ("expertise", "mastery") else 2
    if pick.where == "book":
        return 4
    if pick.where == "spell":
        return 5
    return 2 if kind in ("affinity", "land", "lineage-ability") else 6


def _place(
    build: BuildRequest, given: Sequence[Pick], old: Sequence[Pick], kept_anyway: set[Pick]
) -> tuple[list[Pick], list[Pick]]:
    """The given picks and as many old ones as have a place, and the old ones that have none."""
    chosen: list[Pick] = []
    out: list[Pick] = []
    for rank in range(7):
        chosen += [pick for pick in given if _rank(pick) == rank]
        waiting = [pick for pick in old if _rank(pick) == rank]
        count = _misfits(build, chosen)
        # Again while something was added: one old pick can need another.
        added = True
        while added:
            added = False
            for pick in list(waiting):
                after = _misfits(build, [*chosen, pick])
                if pick in kept_anyway or (after is not None and (count is None or after <= count)):
                    chosen.append(pick)
                    waiting.remove(pick)
                    count, added = after, True
        out += waiting
    return chosen, out


def _alike(pick: Pick) -> str:
    if pick.where in ("spell", "book"):
        entry = srd.lookup("spells", pick.value)
        return f"{pick.where}:{bool(entry.level)}"
    return pick.value.partition(":")[0] if ":" in pick.value else ""


def _known(pick: Pick) -> bool:
    """Whether the rules data still has the spell."""
    return pick.where not in ("spell", "book") or srd.lookup("spells", pick.value) is not None


def carry(
    build: BuildRequest,
    given: Held,
    old: Held,
    *,
    allowed: set[tuple[str, str]] = frozenset(),  # type: ignore[assignment]
) -> Carried:
    """The picks of the new character: the given ones, and the old ones that still have a place.
    ``allowed`` are those that a house rule lets stay without one, by kind and name."""
    known = {pick: _known(pick) for pick in old.picks()}
    new = given.picks()
    waiting = [pick for pick in old.picks() if known[pick] and pick not in new]
    exempt = {pick for pick in waiting if _named(pick) in allowed}
    chosen, out = _place(build, new, waiting, exempt)
    gone = [pick for pick in known if not known[pick]]
    replaced: list[Pick] = []
    crowded = None
    if out:
        without = set(_place(build, [], waiting, exempt)[0])
        stayed = [pick for pick in chosen if pick not in new]
        for pick in out:
            if pick not in without:
                gone.append(pick)
                continue
            # Would the pick fit if another of the old ones went in its place?
            others = [
                one
                for one in stayed
                if one not in exempt
                and _alike(one) == _alike(pick)
                and fits(build, Held.from_picks(p for p in chosen if p != one), pick)
            ]
            if others and crowded is None:
                causes = [
                    one
                    for one in new
                    if one not in old.picks()
                    and fits(build, Held.from_picks(p for p in chosen if p != one), pick)
                ]
                crowded = (_values(causes or new), _values([*others, pick]))
            replaced.append(pick)
    # The given ones keep their order, so that a whole list given again reads as given.
    held = Held.from_picks([*new, *(pick for pick in old.picks() if pick in set(chosen))])
    return Carried(
        held,
        tuple(dict.fromkeys(_left_in_book(pick, held) for pick in gone)),
        _values(replaced),
        _values(pick for pick in chosen if pick not in new),
        crowded,
    )


def _left_in_book(pick: Pick, held: Held) -> str:
    """The pick by name, and whether it is only no longer prepared."""
    in_book = pick.where == "spell" and pick.value in held.book
    return f"{pick.value} (no longer prepared, still in the book)" if in_book else pick.value


def _values(chosen: Iterable[Pick]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(pick.value for pick in chosen))


def _named(pick: Pick) -> tuple[str, str]:
    """The pick by the kind of place it takes, and its name there."""
    if pick.where == "spell":
        return "spells", pick.value
    if pick.where == "book":
        return "spellbook", pick.value
    found = by_kind([pick.value], (), ())
    kind = next(key for key, names in found.items() if names)
    return kind, found[kind][0]


def old_leftovers(old: Character) -> set[tuple[str, str]]:
    """What the saved character has without a place for it."""
    there = Held.from_picks(pick for pick in Held.of(old).picks() if _known(pick))
    readable = old.model_copy(update={"spells": list(there.spells), "spellbook": list(there.book)})
    try:
        left = leftovers(readable, copied=True)
    except (BuildRefusedError, GameError):
        return set()
    return {(kind, name) for kind, names in left.items() for name in names}


def take_off(old: Held, names: Sequence[str], who: str) -> Held:
    """The old picks without the ones the player gives up. A prepared spell of a Wizard stays in
    the book, and ``spellbook:<name>`` takes it out of there too."""
    left = old.picks()
    wrong = []
    for name in dict.fromkeys(names):
        if found := _meant(name, left):
            left = [pick for pick in left if pick not in found]
        else:
            wrong.append(name[:80])
    if wrong:
        have = ", ".join(_values(old.picks())) or "none"
        raise GameError(
            f"{who} has no choice or spell called {', '.join(map(repr, wrong))}, so nothing was "
            f"changed. They have: {have}."
        )
    return Held.from_picks(left)


def _meant(name: str, held: Sequence[Pick]) -> set[Pick]:
    """Which of the picks the name stands for."""
    kind, colon, rest = name.strip().partition(":")
    kind = kind.strip().lower()
    if colon and kind in ("spells", "spellbook"):
        slug = srd.find("spells", rest)
        where = ("spell",) if kind == "spells" else ("spell", "book")
        return {pick for pick in held if pick.value == slug and pick.where in where}
    if colon:
        engine, own = picks.split([name])
        name = (own or engine)[0]
    wanted = _plain(name)
    written = [pick for pick in held if pick.where in ("choice", "pick")]
    if found := {pick for pick in written if _plain(pick.value) == wanted}:
        return found
    # "land" for "land:arid". With several skills, "skill" says nothing.
    found = {pick for pick in written if _plain(pick.value).startswith(f"{wanted}:")}
    if colon or found:
        return found if len(found) == 1 else set()
    by_name = [pick.value for pick in written if ":" not in pick.value]
    if len(short := srd.called(name, by_name)) == 1:
        return {pick for pick in written if pick.value == short[0]}
    try:
        slug = srd.find("spells", name)
    except GameError:
        slug = ""
    for place in ("spell", "book"):
        if at := {pick for pick in held if pick.where == place and pick.value == slug}:
            return at
    last = {pick for pick in written if _plain(pick.value.rpartition(":")[2]) in (wanted, slug)}
    return last if len(last) == 1 else set()


def _plain(value: str) -> str:
    return value.strip().lower().replace(" ", "-").replace("_", "-")


__all__ = [
    "Carried",
    "Held",
    "Pick",
    "carry",
    "fits",
    "leftovers",
    "old_leftovers",
    "take_off",
    "trial",
]
