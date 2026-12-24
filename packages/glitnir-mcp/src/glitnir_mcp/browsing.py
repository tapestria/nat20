"""Looking through the items and monsters of a campaign: the SRD's and its own together, by
filters, by name, and by what a query says of them."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal

from dnd5e_srd_data import CreatureType

from glitnir_mcp import items, monsters, search, srd
from glitnir_mcp.handling import handling
from glitnir_mcp.items import CustomItem, Kind, Rarity
from glitnir_mcp.monsters import CustomMonster
from glitnir_mcp.search import Homebrew

if TYPE_CHECKING:
    from glitnir_mcp.meaning import Meaning

MAX_SHOWN = 25
# How many entries to show that a query describes and doesn't name, and how many guesses.
_DESCRIBED, _GUESSES = 10, 5


@dataclass(frozen=True)
class Shelf:
    """The entries that the filters let through, the campaign's own first."""

    thing: Literal["item", "monster"]
    entries: list[Any]
    # The campaign's own ones among them, for the search.
    homebrew: list[Homebrew]
    line: Callable[[Any], str]
    whole: Callable[[Any], str]

    def name(self, entry: Any) -> str:
        own = any(entry.slug == each.slug for each in self.homebrew)
        return f"{entry.name} (homebrew)" if own else str(entry.name)


# ── what there is ────────────────────────────────────────────────────────────


def item_shelf(
    own: Sequence[CustomItem],
    *,
    kind: Kind | None,
    rarity: Rarity | None,
    max_price: float | None,
) -> Shelf:
    """The items that fit."""

    def fits(entry: Any) -> bool:
        return (
            kind in (None, items.kind_of(entry))
            and rarity in (None, str(entry.rarity))
            and (max_price is None or (entry.cost_gp or max_price + 1) <= max_price)
        )

    homebrew = {item.slug: item for item in own if items.lost(item) is None}
    made = [items.build(item) for item in homebrew.values()]
    entries = [entry for entry in (*made, *_srd("items")) if fits(entry)]

    def line(entry: Any) -> str:
        mark = " (homebrew)" if entry.slug in homebrew else ""
        return f"- {entry.name}: {items.kind_of(entry)}, {srd.item_facts(entry)}{mark}"

    return Shelf(
        thing="item",
        entries=entries,
        homebrew=[
            _own_item(homebrew[entry.slug].model_dump_json())
            for entry in entries
            if entry.slug in homebrew
        ],
        line=line,
        whole=lambda entry: srd.item_text(entry.slug),
    )


def monster_shelf(
    own: Sequence[CustomMonster], *, creature_type: CreatureType | None, max_cr: float | None
) -> Shelf:
    """The monsters that fit, the SRD's from the strongest down."""
    homebrew = {monster.slug: monster for monster in own if monsters.lost(monster) is None}
    bestiary = sorted(_srd("monsters"), key=lambda e: (-e.cr, e.name))
    ratings = {entry.slug: entry.cr for entry in bestiary} | {
        slug: monsters.challenge_rating(monster) for slug, monster in homebrew.items()
    }

    def fits(entry: Any) -> bool:
        cr = ratings[entry.slug]
        return creature_type in (None, str(entry.creature_type)) and (
            max_cr is None or (cr is not None and cr <= max_cr)
        )

    made = [monsters.build(monster) for monster in homebrew.values()]
    entries = [entry for entry in (*made, *bestiary) if fits(entry)]

    def line(entry: Any) -> str:
        cr = ratings[entry.slug]
        rated = "no CR" if cr is None else f"CR {srd.challenge(cr)}"
        mark = " (homebrew)" if entry.slug in homebrew else ""
        return f"- {entry.name}{mark}: {entry.creature_type}, {rated}, {entry.hp} HP, AC {entry.ac}"

    def whole(entry: Any) -> str:
        own_one = homebrew.get(entry.slug)
        return monsters.sheet(own_one) if own_one else srd.entry_text(entry.slug, "monsters")

    return Shelf(
        thing="monster",
        entries=entries,
        homebrew=[
            _own_monster(homebrew[entry.slug].model_dump_json())
            for entry in entries
            if entry.slug in homebrew
        ],
        line=line,
        whole=whole,
    )


def _srd(category: Literal["items", "monsters"]) -> Iterable[Any]:
    return (srd.lookup(category, slug) for kind, slug, _ in srd.index() if kind == category)


# Written out once: a search reads the words of each of them.
@lru_cache(maxsize=1024)
def _own_item(item_json: str) -> Homebrew:
    item = CustomItem.model_validate_json(item_json)
    return Homebrew(
        category="items",
        slug=item.slug,
        name=item.name,
        kind=f"{item.kind}, {item.rarity.replace('_', ' ')}",
        text=srd.item_words(items.build(item)),
        handling=handling("items", item.base) if item.base else "",
    )


@lru_cache(maxsize=1024)
def _own_monster(monster_json: str) -> Homebrew:
    monster = CustomMonster.model_validate_json(monster_json)
    entry = monsters.build(monster)
    return Homebrew(
        category="monsters",
        slug=monster.slug,
        name=monster.name,
        kind=f"{entry.creature_size} {entry.creature_type}",
        text="\n".join(filter(None, [monster.description, *srd.stat_block(entry, "")])),
    )


# ── finding ──────────────────────────────────────────────────────────────────


def by_name(shelf: Shelf, query: str | None) -> str | None:
    """The entry that is called just that in full, or the whole list without a query.
    ``None`` when it takes a look at what the entries say."""
    wanted = srd.key(srd.unmarked(query or ""))
    if not shelf.entries:
        return _nothing(shelf)
    if not wanted:
        alone = len(shelf.entries) == 1
        return shelf.whole(shelf.entries[0]) if alone else _list(shelf, shelf.entries)
    exact = _exact(shelf, wanted)
    return _in_full(shelf, exact, wanted) if exact is not None else None


def by_description(shelf: Shelf, query: str, meaning: Meaning | None) -> str:
    """The entries with the query's words in their names, then those it describes."""
    wanted = srd.key(srd.unmarked(query))
    asked = search.ask(wanted, shelf.homebrew)
    named, partly = _named(shelf, wanted)
    read = ""
    if not named:
        respelled = srd.key(asked.respelled)
        exact = _exact(shelf, respelled)
        if exact is not None:
            return "\n".join(filter(None, [asked.read, _in_full(shelf, exact, respelled)]))
        close, close_partly = _named(shelf, respelled)
        # "lightsaber" is read as "lights", which is in no name. That is no Light Crossbow.
        if named := [e for e in close if asked.put_right <= {*_title(e.name, e.slug).words}]:
            partly, read = close_partly, asked.read
    if len(named) + len(partly) >= MAX_SHOWN:
        return "\n".join(filter(None, [read, _list(shelf, [*named, *partly])]))
    category: srd.Category = "items" if shelf.thing == "item" else "monsters"
    called = {entry.slug for entry in (*named, *partly)} if named else set()
    entries = {entry.slug: entry for entry in shelf.entries if entry.slug not in called}
    near = asked.nearest(category, entries.keys(), meaning)
    if named:
        text = _with_names(shelf, [*named, *partly], [entries[slug] for slug in near.worded])
        return "\n".join(filter(None, [read, text]))
    slugs = dict.fromkeys([*near.slugs, *(entry.slug for entry in partly)])
    found = [entries[slug] for slug in slugs][: max(_DESCRIBED, len(partly))]
    return " ".join(filter(None, [asked.read, _described(shelf, found, near.guessed)]))


def _described(shelf: Shelf, found: list[Any], guessed: bool) -> str:
    """What a query without a name in it leads to. It is never called a match: only the
    storyteller can tell. No limit on nearness tells what the SRD lacks from what it has
    under other words, so the reply always leaves that open."""
    if not found:
        return _nothing(shelf)
    if guessed:
        head = (
            f"No {shelf.thing} fits, as far as this search can tell. The nearest are only guesses:"
        )
        tail = (
            "Try other words, or fewer filters. If there is none, make one with "
            f"create_{shelf.thing}."
        )
        return "\n".join([head, *map(shelf.line, found[:_GUESSES]), tail, srd.SOURCE])
    head = (
        f"No {shelf.thing} that fits has this name. These come nearest by what they are, the best "
        "first, but what was asked for may not be there. Read one by its name before you use it:"
    )
    return "\n".join([head, *map(shelf.line, found), srd.SOURCE])


@dataclass(frozen=True)
class _Title:
    """What an entry is called, ready to compare with a query."""

    # Its slug and its name, then both without their small words.
    spelled: tuple[str, ...]
    words: tuple[str, ...]
    stems: frozenset[str]


@lru_cache(maxsize=2000)
def _title(name: str, slug: str) -> _Title:
    spelled = (srd.key(slug), srd.key(name))
    words = tuple(dict.fromkeys(" ".join(spelled).split()))
    return _Title(
        spelled=(*spelled, *map(_telling, spelled)),
        words=words,
        stems=frozenset(map(search.stem_of, words)),
    )


def _telling(text: str) -> str:
    return " ".join(search.telling(text))


def _named(shelf: Shelf, wanted: str) -> tuple[list[Any], list[Any]]:
    """The entries that have every word of ``wanted`` in their names, in any of its forms,
    and those that have one of them only as a part, as Longbow has "bow"."""
    words = search.telling(wanted)
    named, partly = [], []
    for entry in shelf.entries if words else []:
        title = _title(entry.name, entry.slug)
        rest = [word for word in words if search.stem_of(word) not in title.stems]
        if not rest:
            named.append(entry)
        elif all(any(search.is_part(word, whole) for whole in title.words) for word in rest):
            partly.append(entry)
    return named, partly


def _exact(shelf: Shelf, wanted: str) -> Any | None:
    """The entry that is called just that, or that and small words: "a wolf" is the Wolf."""
    telling = _telling(wanted)
    # Two entries can share a name: the Spell Scrolls do. A slug is exact.
    for number, asked in enumerate((wanted, wanted, telling, telling)):
        for entry in shelf.entries:
            if asked and _title(entry.name, entry.slug).spelled[number] == asked:
                return entry
    return None


def _in_full(shelf: Shelf, entry: Any, wanted: str) -> str:
    named, partly = _named(shelf, wanted)
    others = [shelf.name(each) for each in (*named, *partly) if each is not entry]
    also = f"\nAlso found: {', '.join(others[:MAX_SHOWN])}." if others else ""
    return f"{shelf.whole(entry)}{also}"


def _with_names(shelf: Shelf, named: list[Any], mention: list[Any]) -> str:
    """The entries with the name, then some that have its words in their text."""
    others = mention[: min(_DESCRIBED, MAX_SHOWN - len(named))]
    if len(named) == 1:
        also = f"\nIn the text of: {', '.join(map(shelf.name, others))}." if others else ""
        return f"{shelf.whole(named[0])}{also}"
    lines = [*map(shelf.line, named)]
    if others:
        lines += ["Not in the name, but in the text:", *map(shelf.line, others)]
    return "\n".join([*lines, srd.SOURCE])


def _list(shelf: Shelf, entries: list[Any]) -> str:
    lines = [shelf.line(entry) for entry in entries[:MAX_SHOWN]]
    more = len(entries) - MAX_SHOWN
    if more > 0:
        lines.append(f"{more} more fit. Narrow it down with a filter.")
    return "\n".join([*lines, srd.SOURCE])


def _nothing(shelf: Shelf) -> str:
    return (
        f"No {shelf.thing} fits. Try fewer filters or other words, or make one with "
        f"create_{shelf.thing}."
    )


__all__ = ["Shelf", "by_description", "by_name", "item_shelf", "monster_shelf"]
