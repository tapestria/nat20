"""Looking through the items and monsters of a campaign: the SRD's and homebrew together, by
filters, by name, and by what a query says of them."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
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

Source = Literal["srd", "homebrew"]

MAX_SHOWN = 25
# How many entries to show that a query describes and doesn't name, how many guesses, and how
# many that other campaigns made.
_DESCRIBED, _GUESSES, _ELSEWHERE = 10, 5, 3


@dataclass(frozen=True)
class Shelf:
    """The entries that the filters let through: the campaign's own, the SRD's, then the
    homebrew of the player's other campaigns."""

    thing: Literal["item", "monster"]
    entries: list[Any]
    # All the homebrew among them, for the search.
    homebrew: list[Homebrew]
    # The slugs of what other campaigns have and this one hasn't.
    elsewhere: frozenset[str]
    facts: Callable[[Any], str]
    text: Callable[[Any], str]

    @property
    def category(self) -> srd.Category:
        return "items" if self.thing == "item" else "monsters"

    def name(self, entry: Any) -> str:
        if entry.slug in self.elsewhere:
            return f"{entry.name} (homebrew, another campaign)"
        return f"{entry.name} (homebrew)" if self._made(entry) else srd.shown(entry.name)

    def line(self, entry: Any) -> str:
        return f"- {self.name(entry)}: {self.facts(entry)}"

    def whole(self, entry: Any) -> str:
        if entry.slug not in self.elsewhere:
            return self.text(entry)
        bring = "change_inventory" if self.thing == "item" else "start_fight"
        return (
            f"{self.text(entry)}\nIt is from another of the player's campaigns. {bring} brings it "
            "into this one."
        )

    def parted(self) -> tuple[Shelf, Shelf]:
        """What belongs here, and what other campaigns made."""
        here = self._only(lambda slug: slug not in self.elsewhere)
        return here, self._only(lambda slug: slug in self.elsewhere)

    def _only(self, fits: Callable[[str], bool]) -> Shelf:
        return replace(
            self,
            entries=[entry for entry in self.entries if fits(entry.slug)],
            homebrew=[entry for entry in self.homebrew if fits(entry.slug)],
        )

    def credit(self, shown: Sequence[Any]) -> list[str]:
        """The line that says where a list is from. The player's own work isn't the SRD's."""
        made = sum(map(self._made, shown))
        if made == len(shown):
            return []
        return [srd.SOURCE_OF_THE_REST if made else srd.SOURCE]

    def _made(self, entry: Any) -> bool:
        return any(entry.slug == each.slug for each in self.homebrew)


# ── what there is ────────────────────────────────────────────────────────────


def item_shelf(
    own: Sequence[CustomItem],
    others: Sequence[CustomItem],
    *,
    source: Source | None,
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

    own = [item for item in own if items.buildable(item)]
    others = [item for item in others if items.buildable(item)]
    homebrew = {item.slug: item for item in (*own, *others)}
    every = _in_order(map(items.build, own), _srd("items"), map(items.build, others), source)
    entries = [entry for entry in every if fits(entry)]

    return Shelf(
        thing="item",
        entries=entries,
        homebrew=[
            _own_item(homebrew[entry.slug].model_dump_json())
            for entry in entries
            if entry.slug in homebrew
        ],
        elsewhere=frozenset(item.slug for item in others),
        facts=lambda entry: f"{items.kind_of(entry)}, {srd.item_facts(entry)}",
        text=lambda entry: srd.item_text(entry.slug),
    )


def monster_shelf(
    own: Sequence[CustomMonster],
    others: Sequence[CustomMonster],
    *,
    source: Source | None,
    creature_type: CreatureType | None,
    max_cr: float | None,
) -> Shelf:
    """The monsters that fit, the SRD's from the strongest down."""
    own = [monster for monster in own if monsters.lost(monster) is None]
    others = [monster for monster in others if monsters.lost(monster) is None]
    homebrew = {monster.slug: monster for monster in (*own, *others)}
    bestiary = sorted(_srd("monsters"), key=lambda e: (-e.cr, e.name))
    ratings = {entry.slug: entry.cr for entry in bestiary} | {
        slug: monsters.challenge_rating(monster) for slug, monster in homebrew.items()
    }

    def fits(entry: Any) -> bool:
        cr = ratings[entry.slug]
        return creature_type in (None, str(entry.creature_type)) and (
            max_cr is None or (cr is not None and cr <= max_cr)
        )

    every = _in_order(map(monsters.build, own), bestiary, map(monsters.build, others), source)
    entries = [entry for entry in every if fits(entry)]

    def facts(entry: Any) -> str:
        cr = ratings[entry.slug]
        rated = "no CR" if cr is None else f"CR {srd.challenge(cr)}"
        return f"{entry.creature_type}, {rated}, {entry.hp} HP, AC {entry.ac}"

    def text(entry: Any) -> str:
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
        elsewhere=frozenset(monster.slug for monster in others),
        facts=facts,
        text=text,
    )


def _in_order(
    own: Iterable[Any], from_srd: Iterable[Any], others: Iterable[Any], source: Source | None
) -> list[Any]:
    if source == "srd":
        return [*from_srd]
    return [*own, *(from_srd if source is None else ()), *others]


def _srd(category: Literal["items", "monsters"]) -> Iterable[Any]:
    """The SRD's entries, without those that homebrew of the same name stands before."""
    return (
        srd.lookup(category, slug)
        for kind, slug, _ in srd.index()
        if kind == category and not srd.is_own(category, slug)
    )


# Written out once: a search reads the words of each of them.
@lru_cache(maxsize=1024)
def _own_item(item_json: str) -> Homebrew:
    item = CustomItem.model_validate_json(item_json)
    base = srd.lookup("items", item.base) if item.base else None
    kind = base.name if base else {"wondrous": "item"}.get(item.kind, item.kind)
    says = [f"A magic {kind}."] if item.kind != "gear" else []
    says += [handling("items", base.slug)] if base else []
    return Homebrew(
        category="items",
        slug=item.slug,
        name=item.name,
        kind=f"{item.kind}, {item.rarity.replace('_', ' ')}",
        text=srd.item_words(items.build(item)),
        handling=" ".join(says),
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
    """The entries with the query's words in their names, then those it describes. Homebrew of
    other campaigns comes after the rest, so that it never takes the place of an SRD entry."""
    wanted = srd.key(srd.unmarked(query))
    here, others = shelf.parted()
    if len(here.entries) == len(here.homebrew):  # no SRD entry fits, or none was asked for
        return _best(shelf, wanted, meaning)
    return "\n".join(filter(None, [_best(here, wanted, meaning), _others(others, wanted, meaning)]))


def _others(shelf: Shelf, wanted: str, meaning: Meaning | None) -> str:
    """The homebrew of other campaigns that has the name, or else the few that fit best."""
    if not shelf.entries:
        return ""
    asked = search.ask(wanted, shelf.homebrew)
    named, partly, _ = _with_the_name(shelf, wanted, asked)
    found = [*named, *partly]
    if not found:
        entries = {entry.slug: entry for entry in shelf.entries}
        near = asked.nearest(shelf.category, entries.keys(), meaning)
        found = [] if near.guessed else [entries[slug] for slug in near.slugs[:_ELSEWHERE]]
    return f"From the player's other campaigns:\n{_list(shelf, found)}" if found else ""


def _with_the_name(
    shelf: Shelf, wanted: str, asked: search.Question
) -> tuple[list[Any], list[Any], str]:
    """The entries that ``_named`` finds, by the query with its misspelled words put right if
    need be, and how those were read."""
    named, partly = _named(shelf, wanted)
    if named:
        return named, partly, ""
    close, close_partly = _named(shelf, srd.key(asked.respelled))
    # "lightsaber" is read as "lights", which is in no name. That is no Light Crossbow.
    if named := [e for e in close if asked.put_right <= {*_title(e.name, e.slug).words}]:
        return named, close_partly, asked.read
    return [], partly, ""


def _best(shelf: Shelf, wanted: str, meaning: Meaning | None) -> str:
    """The entries that have the name, or else those that fit best."""
    asked = search.ask(wanted, shelf.homebrew)
    respelled = srd.key(asked.respelled)
    if not _named(shelf, wanted)[0] and (exact := _exact(shelf, respelled)) is not None:
        return "\n".join(filter(None, [asked.read, _in_full(shelf, exact, respelled)]))
    named, partly, read = _with_the_name(shelf, wanted, asked)
    if len(named) + len(partly) >= MAX_SHOWN:
        return "\n".join(filter(None, [read, _list(shelf, [*named, *partly])]))
    called = {entry.slug for entry in (*named, *partly)} if named else set()
    entries = {entry.slug: entry for entry in shelf.entries if entry.slug not in called}
    near = asked.nearest(shelf.category, entries.keys(), meaning)
    # Homebrew that has every word of the query keeps a place among the hundreds of the SRD.
    made = {entry.slug for entry in shelf.homebrew}
    worded = [slug for slug in near.worded if slug in made]
    alone = len(shelf.entries) == len(shelf.homebrew)
    own = worded[: MAX_SHOWN if alone else _GUESSES]
    if named:
        names = [*named, *partly]
        most = max(min(_DESCRIBED, MAX_SHOWN - len(names)), len(own) if alone else 0)
        mention = [entries[slug] for slug in dict.fromkeys([*own, *near.worded])][:most]
        text = _with_names(shelf, names, mention)
        return "\n".join(filter(None, [read, text, _left_out(worded, mention)]))
    slugs = dict.fromkeys([*own, *near.slugs, *(entry.slug for entry in partly)])
    found = [entries[slug] for slug in slugs][: max(_DESCRIBED, len(partly), len(own))]
    text = " ".join(filter(None, [asked.read, _described(shelf, found, near.guessed)]))
    return "\n".join(filter(None, [text, _left_out(worded, found)]))


def _left_out(worded: list[str], shown: list[Any]) -> str:
    """How much homebrew has every word of the query and isn't ``shown``."""
    more = len({*worded} - {entry.slug for entry in shown})
    if not more:
        return ""
    return (
        f"{more} more of the homebrew {'has' if more == 1 else 'have'} these words too. With "
        "source homebrew, or with other filters, the list has more room."
    )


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
        found = found[:_GUESSES]
        return "\n".join([head, *map(shelf.line, found), tail, *shelf.credit(found)])
    head = (
        f"No {shelf.thing} that fits has this name. These come nearest by what they are, the best "
        "first, but what was asked for may not be there. Read one by its name before you use it:"
    )
    return "\n".join([head, *map(shelf.line, found), *shelf.credit(found)])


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
    return f"{shelf.whole(entry)}{also}{_own_in_words(shelf, wanted, [entry, *named, *partly])}"


def _own_in_words(shelf: Shelf, wanted: str, told: list[Any]) -> str:
    """The campaign's own homebrew that the query describes: a player who asks for a longsword
    may mean the one made for this story, whatever its name."""
    own = {each.slug for each in shelf.homebrew} - shelf.elsewhere - {each.slug for each in told}
    if not own:
        return ""
    worded = search.ask(wanted, shelf.homebrew).nearest(shelf.category, own, None).worded
    entries = {entry.slug: entry for entry in shelf.entries}
    shown = [entries[slug] for slug in worded[:_GUESSES]]
    if not shown:
        return ""
    lines = [f"Homebrew with these words in its text: {', '.join(map(shelf.name, shown))}."]
    return "\n" + "\n".join(filter(None, [*lines, _left_out(worded, shown)]))


def _with_names(shelf: Shelf, named: list[Any], others: list[Any]) -> str:
    """The entries with the name, then some that have its words in their text."""
    if len(named) == 1:
        also = f"\nIn the text of: {', '.join(map(shelf.name, others))}." if others else ""
        return f"{shelf.whole(named[0])}{also}"
    lines = [*map(shelf.line, named)]
    if others:
        lines += ["Not in the name, but in the text:", *map(shelf.line, others)]
    return "\n".join([*lines, *shelf.credit([*named, *others])])


def _list(shelf: Shelf, entries: list[Any]) -> str:
    shown, more = entries[:MAX_SHOWN], entries[MAX_SHOWN:]
    lines = [*map(shelf.line, shown)]
    if more:
        fit = "fits" if len(more) == 1 else "fit"
        lines.append(f"{len(more)} more {fit}. Narrow it down with a filter.")
    # They come last, so without this line nobody would know of them.
    if names := [entry.name for entry in more if entry.slug in shelf.elsewhere]:
        rest = len(names) - MAX_SHOWN
        lines.append(
            f"Among them, from the player's other campaigns: {', '.join(names[:MAX_SHOWN])}"
            f"{f' and {rest} more' if rest > 0 else ''}."
        )
    return "\n".join([*lines, *shelf.credit(shown)])


def _nothing(shelf: Shelf) -> str:
    return (
        f"No {shelf.thing} fits. Try fewer filters or other words, or make one with "
        f"create_{shelf.thing}."
    )


__all__ = ["Shelf", "Source", "by_description", "by_name", "item_shelf", "monster_shelf"]
