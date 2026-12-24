"""What a character has room for: how many of each kind of choice its classes,
subclass, species and feats give, and which options are still free."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cache
from os.path import commonprefix
from typing import Any

from dnd5e_engine import DerivedSheet, derive_multiclass_slots, derive_pact_slots
from dnd5e_engine.activities.conjuration import wild_shape_tier
from dnd5e_engine.rules.character import (
    ABILITY_NAME_BY_CODE,
    ability_score_improvement,
    mastery_categories,
    names_weapon,
    weapon_mastery_count,
)
from dnd5e_engine.rules.skills import SKILL_ABILITIES, SKILL_CODE_TO_SLUG
from nat20_bridge.models import BuildRequest

from glitnir_mcp import feats, grants, picks, roster, srd
from glitnir_mcp.campaign import Character
from glitnir_mcp.errors import GameError

# Features that teach cantrips, with the class they come from and how many.
_EXTRA_CANTRIPS = {
    "divine-order-thaumaturge": ("cleric", 1),
    "primal-order-magician": ("druid", 1),
    "blessed-warrior": ("paladin", 2),
    "druidic-warrior": ("ranger", 2),
}
_CANTRIP_LISTS = {"paladin": "cleric", "ranger": "druid"}
# SRD 5.2: the class spell lists that a Bard's features take from.
_MAGICAL_SECRETS = ("bard", "cleric", "druid", "wizard")
MAGICAL_DISCOVERIES = ("cleric", "druid", "wizard")
# SRD 5.2 Mystic Arcanum: Warlock level -> the level of the spell it gives.
_ARCANA = {11: 6, 13: 7, 15: 8, 17: 9}

# Where a kind of choice is written, when it isn't ``<kind>:<name>`` in ``choices``.
IMPROVEMENT, BY_NAME, MASTERY = "improvement", "", "mastery"
LESSONS = "lessons-of-the-first-ones"
# The longest list of options that is written out.
SHOWN = 12


@dataclass(frozen=True)
class Room:
    """How many of one kind of choice a build has in all, and what fits."""

    key: str
    kind: str
    what: str
    total: int
    # Every legal choice still free, or ``None`` where the engine checks it.
    options: tuple[str, ...] | None
    # How many are chosen, or ``None`` when that can't be told from the build:
    # then what earlier levels brought counts as chosen.
    held: int | None = None
    # Whether other picks of the same call add options, as spells for the book do.
    grows: bool = False
    # Whether the character is whole without it.
    optional: bool = False
    # The classes whose spell lists it takes from, and what only those keep out.
    lists: tuple[str, ...] = ()
    off_list: tuple[str, ...] = ()

    def fits(self, choice: str) -> bool:
        if self.kind == "magic-initiate":
            return not self.why_off_list(choice)
        return self.options is None or choice in self.options

    def why_off_list(self, choice: str) -> str:
        """Why the choice would fit but for the spell lists, or ""."""
        if self.kind == "magic-initiate":
            name = choice.partition(":")[0]
            if self.lists and name not in self.lists:
                return (
                    f"The background gives Magic Initiate for the {self.lists[0].title()} list, "
                    f"not the {name.title()}'s."
                )
            return _initiate_off_list(choice)
        return off_list(choice, self.lists) if choice in self.off_list else ""


def off_list(spell: str, lists: Sequence[str]) -> str:
    """ "fireball is on the Sorcerer and Wizard spell lists, not the Cleric's." """
    of = _class_names(srd.lookup("spells", spell).classes)
    names = [f"{name}'s" for name in _class_names(lists)]
    return (
        f"{spell} is on the {_joined(of, 'and')} spell list{'s' if len(of) > 1 else ''}, not the "
        f"{_joined(names, 'or')}."
    )


def _class_names(slugs: Iterable[str]) -> list[str]:
    return [srd.lookup("classes", slug).name for slug in slugs]


def _joined(names: Sequence[str], word: str) -> str:
    return f" {word} ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


def _initiate_off_list(choice: str) -> str:
    """Which spells of ``<class>:<ability>:<cantrip>,<cantrip>:<spell>`` aren't the class's.
    The engine has checked the rest of it."""
    name, _, cantrips, spell = choice.split(":")
    chosen = [*cantrips.split(","), spell]
    wrong = [slug for slug in chosen if name not in srd.lookup("spells", slug).classes]
    return " ".join(off_list(slug, (name,)) for slug in wrong)


@dataclass(frozen=True)
class Level:
    """The level being gained."""

    class_slug: str
    name: str
    number: int

    @property
    def label(self) -> str:
        return f"level {self.number} {self.name}"


def rooms(who: Character, raised: Character, level: Level | None = None) -> Iterator[Room]:
    """Every kind of choice ``raised`` has. ``who`` holds what was chosen before.

    At ``level``, the spells are the ones that class offers then, counted for all
    classes together, and a feat is that level's. Without it each class has rooms
    of its own, and so has each level that brings a feat."""
    build = raised.build
    was, sheet = roster.derive(who.build), roster.derive(build)
    classes = build.classes or {}
    for source, reached, role in _sources(build):
        yield from _trait_rooms(who, was, sheet, source, reached, role)
        yield from _pool_rooms(who, was, build, source, reached)
    yield from _background_rooms(build)
    yield from _mastery_rooms(was, sheet, classes)
    yield from _improvement_rooms(who, raised, level)
    yield from _feat_rooms(who, was, sheet)
    yield from _lineage_rooms(who, sheet)
    yield from _spell_rooms(who, raised, sheet, level)
    if "wizard" in classes:
        yield from _book_rooms(who, raised, classes["wizard"])
    if "druid" in classes:
        yield _form_room(who, classes["druid"])
    if "circle-of-the-land-spells" in sheet.features:
        held = len(picks.named(who.picks, "land"))
        what = "type of land, for the Circle Spells"
        yield Room("land", "land", what, 1, picks.LANDS, held)


def why_off_list(found: Iterable[Room], left: Mapping[str, Sequence[str]]) -> str:
    """What of the choices left over is on another class's list, or not in the book."""
    places = list(found)
    from_the_book = any(room.kind == "spells" and room.lists == ("wizard",) for room in places)
    reasons = [
        f"A Wizard prepares {name} from the book: put it in `spellbook` too."
        if kind == "spells" and from_the_book and _in_a_book(name)
        else next(
            filter(None, (room.why_off_list(name) for room in places if room.kind == kind)), ""
        )
        for kind, names in left.items()
        for name in names
    ]
    return " ".join(filter(None, dict.fromkeys(reasons)))


def _sources(build: BuildRequest) -> list[tuple[Any, int, str | None]]:
    """What offers choices: each class with the level reached in it and its place among
    them, the subclass and the species."""
    classes = build.classes or {}
    sources: list[tuple[Any, int, str | None]] = [
        (srd.lookup("classes", slug), reached, "secondary" if place else "primary")
        for place, (slug, reached) in enumerate(classes.items())
    ]
    if build.subclass_slug:
        subclass = srd.lookup("subclasses", build.subclass_slug)
        sources.append((subclass, classes.get(subclass.class_identifier, 0), None))
    sources.append((srd.lookup("species", build.species_slug), sum(classes.values()), None))
    return sources


def spelled_out(choices: Collection[str], build: BuildRequest) -> list[str]:
    """The choices with every option that goes by its name alone in full: "protector"
    is Divine Order: Protector for a Cleric. ``build`` holds what was chosen before.
    Refuses a name that fits no option the build has, or several, and says which
    there are."""
    pools = {
        pool_name(choice.restriction_subtype, slugs) or source.name: slugs
        for source, reached, _ in _sources(build)
        for choice in source.feature_choices
        if any(step.count and step.level <= reached for step in choice.schedule)
        and (slugs := [option.slug for option in choice.pool])
    }
    if LESSONS in build.selected_choices or any(
        ":" not in choice and _options_called(choice, pools, build) == [LESSONS]
        for choice in choices
    ):
        pools["Origin feat"] = feats.origin()
    full = []
    for choice in choices:
        found = [choice] if ":" in choice else _options_called(choice, pools, build)
        if len(found) > 1:
            raise GameError(
                f"{choice!r} could be {' or '.join(found)}. Write the whole name. Nothing was "
                "changed."
            )
        if not found:
            raise GameError(_no_such_option(choice, pools))
        if ":" not in choice and found[0] in full:
            raise GameError(f"`choices` names {found[0]} twice. Name it once. Nothing was changed.")
        full += found
    return full


def _options_called(name: str, pools: Mapping[str, list[str]], build: BuildRequest) -> list[str]:
    """The options a name can mean. Of several, the ones already chosen, and the ones the
    build doesn't qualify for, are not meant."""
    found = srd.called(name, dict.fromkeys(slug for pool in pools.values() for slug in pool))
    likely = [s for s in found if s not in build.selected_choices and not unmet(s, build)]
    return likely if len(found) > 1 and likely else found


def _no_such_option(name: str, pools: Mapping[str, list[str]]) -> str:
    skill = srd.key(name).replace(" ", "_")
    if skill in SKILL_ABILITIES:
        return f"A skill is written `skill:{skill}` or `expertise:{skill}`. Nothing was changed."
    every = list(dict.fromkeys(slug for pool in pools.values() for slug in pool))
    close = srd.close_names(srd.key(name), every)[:3]
    short = [slug for pool in pools.values() if len(pool) <= SHOWN for slug in pool]
    long = [title for title, pool in pools.items() if len(pool) > SHOWN]
    return " ".join(
        [
            f"No option this character can choose now is called {name[:80]!r}.",
            *([f"Did you mean {', '.join(close)}?"] if close else []),
            *([f"Options now: {', '.join(dict.fromkeys(short))}."] if short else []),
            *([f"get_srd_entry on the class lists the {' and '.join(long)}s."] if long else []),
            "Other picks are written `<kind>:<name>`. Nothing was changed.",
        ]
    )


def by_kind(choices: Iterable[str], spells: Iterable[str], book: Iterable[str]) -> dict[str, Any]:
    """The names chosen for each kind of room. A feat goes by its class and level."""
    given = {"spells": list(spells), "spellbook": list(book)}
    for choice in choices:
        kind, colon, name = choice.partition(":")
        if not colon:
            kind, name = BY_NAME, choice
        elif kind in ("skill", "expertise"):
            name = name.strip().lower().replace(" ", "_").replace("-", "_")
        elif kind in ("asi", "feat"):
            kind, name = IMPROVEMENT, ":".join(name.split(":")[:2])
        given.setdefault(kind, []).append(name)
    return given


def _in_a_book(spell: str) -> bool:
    entry = srd.lookup("spells", spell)
    return entry.level > 0 and "wizard" in entry.classes


def fill(
    places: Sequence[tuple[Room, int]], given: Mapping[str, Sequence[str]]
) -> tuple[list[int], dict[str, list[str]]]:
    """Give the choices a place, as many as there can be, the first rooms first.
    Returns how many each room took, and the choices left over by kind. A spell of another
    class's list takes a place that is still free, and is left over all the same."""
    names = [(kind, name) for kind, chosen in given.items() for name in chosen]
    fitting = [
        [n for n, (kind, name) in enumerate(names) if kind == room.kind and room.fits(name)]
        for room, _ in places
    ]
    seats = [place for place, (_, count) in enumerate(places) for _ in range(count)]
    seat_of: dict[int, int] = {}

    def take(seat: int, asked: set[int]) -> bool:
        """Find a choice for the seat. One that has a seat may move to another."""
        for choice in fitting[seats[seat]]:
            if choice not in asked:
                asked.add(choice)
                if choice not in seat_of or take(seat_of[choice], asked):
                    seat_of[choice] = seat
                    return True
        return False

    for seat in range(len(seats)):
        take(seat, set())
    left: dict[str, list[str]] = {}
    for n, (kind, name) in enumerate(names):
        if n not in seat_of:
            left.setdefault(kind, []).append(name)
    taken = [seats[seat] for seat in seat_of.values()]
    free = [place for seat, place in enumerate(seats) if seat not in seat_of.values()]
    taken += _taken_off_list(free, places, left)
    return [taken.count(place) for place in range(len(places))], left


def _taken_off_list(
    free: list[int], places: Sequence[tuple[Room, int]], left: Mapping[str, Sequence[str]]
) -> list[int]:
    """Which of the ``free`` places the spells of other classes' lists take."""
    taken = []
    for kind, name in ((kind, name) for kind, names in left.items() for name in names):
        rooms_left = ((place, places[place][0]) for place in free)
        fitting = (p for p, room in rooms_left if room.kind == kind and room.why_off_list(name))
        if (place := next(fitting, None)) is not None:
            free.remove(place)
            taken.append(place)
    return taken


def where(room: Room) -> str:
    """Where the choice is written."""
    if room.kind in ("spells", "spellbook"):
        return f"in `{room.kind}`"
    if room.kind == BY_NAME:
        return "in `choices`, by name"
    if room.kind == "background":
        return "in `choices`, as `background:<ability>+2,<ability>+1` or `+1` three times"
    if room.kind == IMPROVEMENT:
        slot = (room.options or ("<class>:<level>",))[0]
        return f"in `choices`, as `asi:{slot}:<ability>+2` or `feat:{slot}:<feat>`"
    if room.kind == "magic-initiate":
        spell_list = "".join(room.lists) or "<cleric, druid or wizard>"
        return (
            f"in `choices`, as `magic-initiate:{spell_list}:<int, wis or cha>:"
            "<cantrip>,<cantrip>:<level 1 spell>`"
        )
    return f"in `choices`, as `{room.kind}:<name>`"


def traits(
    source: Any, reached: int, role: str | None
) -> Iterator[tuple[Any, str, int, list[str]]]:
    """The source's choices of proficiencies: entry, mode, how many and from what."""
    for entry in source.advancement:
        if entry.type != "Trait" or entry.level > reached:
            continue
        if entry.class_restriction and entry.class_restriction != role:
            continue
        for choice in entry.configuration.get("choices") or ():
            mode = entry.configuration.get("mode", "default")
            yield entry, mode, choice.get("count", 1), choice["pool"]


def _trait_rooms(
    who: Character, was: DerivedSheet, sheet: DerivedSheet, source: Any, reached: int, role: Any
) -> Iterator[Room]:
    for entry, mode, count, pool in traits(source, reached, role):
        key = f"{source.slug}:{entry.level}:{mode}:{entry.title}"
        generic = entry.title in ("", "Skill Proficiencies", "Expertise")
        title = source.name if generic else entry.title
        if pool[0].startswith("dr:") and source.entry_kind == "subclass":
            typed = len(picks.named(who.picks, "affinity"))
            yield Room(key, "affinity", "damage type", count, picks.AFFINITIES, typed)
        elif pool[0].startswith("dr:"):
            types = tuple(sorted(token.removeprefix("dr:") for token in pool))
            yield Room(key, "dr", f"{source.name} ancestry", count, types)
        if not pool[0].startswith("skills:"):
            continue
        skills: list[str] = (
            sorted(SKILL_ABILITIES)
            if pool[0] == "skills:*"
            else [str(SKILL_CODE_TO_SLUG[code.removeprefix("skills:")]) for code in pool]
        )
        if mode == "expertise":
            kind, what = "expertise", "skill for Expertise"
            options: list[str] = [s for s in skills if s in sheet.skill_proficiencies]
            held: Collection[str] = was.skill_expertise
        else:
            kind, what = "skill", "skill proficiency"
            options = skills
            held = was.skill_proficiencies
        free = tuple(skill for skill in options if skill not in held)
        yield Room(key, kind, f"{what} ({title})", count, free)


def _pool_rooms(
    who: Character, was: DerivedSheet, build: BuildRequest, source: Any, reached: int
) -> Iterator[Room]:
    held = {*was.features, *was.feats}
    for place, choice in enumerate(source.feature_choices):
        pool = [option.slug for option in choice.pool]
        total = sum(step.count for step in choice.schedule if step.level <= reached)
        yield Room(
            f"{source.slug}:pool:{place}",
            BY_NAME,
            pool_name(choice.restriction_subtype, pool) or f"{source.name} option",
            total,
            tuple(
                option.slug
                for option in choice.pool
                if (option.slug not in held or _repeats(option)) and not unmet(option.slug, build)
            ),
            # A subclass can offer again what its class does: a Champion's second
            # Fighting Style. Which of the two a pick was for isn't recorded.
            None
            if source.entry_kind == "subclass"
            else sum(slug in who.build.selected_choices for slug in pool),
        )


def _repeats(option: Any) -> bool:
    return bool(option.ref_type == "feat" and _repeats_feat(option.slug))


def _repeats_feat(slug: str) -> bool:
    return bool(srd.lookup("feats", slug).repeatable)


def pool_name(subtype: str, pool: list[str]) -> str:
    """What the options are together, or "" when nothing says so."""
    known = {
        "fightingStyle": "Fighting Style",
        "metamagic": "Metamagic option",
        "eldritchInvocation": "Eldritch Invocation",
        "origin": "Origin feat",
    }
    # Whole words only: "potent" and "primal" share a letter.
    shared = commonprefix(pool).rpartition("-")[0]
    return known.get(subtype) or shared.replace("-", " ").title()


def unmet(invocation: str, build: BuildRequest) -> str:
    """What an Eldritch Invocation asks for that the build doesn't have. A demand
    for a damaging cantrip is left to the reader, who gets the text."""
    feature = srd.lookup("features", invocation)
    if feature is None:
        return ""
    first = srd.text_of("features", invocation).partition("\n")[0]
    wanted = first.removeprefix("Prerequisite: ").rstrip(".") if "Prerequisite: " in first else ""
    reached = re.search(r"Level (\d+)\+ Warlock", wanted)
    if reached and (build.classes or {}).get("warlock", 0) < int(reached[1]):
        return wanted
    other = re.search(r", ([\w ]+) Invocation$", wanted)
    if other and srd.find("features", other[1]) not in build.selected_choices:
        return wanted
    return ""


def _every(category: srd.Category) -> Iterator[Any]:
    return (srd.lookup(category, slug) for slug in srd.library().list_slugs(category))


def _mastery_rooms(
    was: DerivedSheet, sheet: DerivedSheet, classes: dict[str, int]
) -> Iterator[Room]:
    """The kinds of weapons to choose for Weapon Mastery, by the engine's own count
    and limits: a Barbarian's are Melee weapons. Which class a pick was for isn't
    recorded, so the class with the narrowest choice fills up first."""
    totals: dict[tuple[str, ...], int] = {}
    for slug, reached in classes.items():
        categories = mastery_categories(slug)
        count = weapon_mastery_count(srd.lookup("classes", slug), reached)
        totals[categories] = totals.get(categories, 0) + count
    kinds = [srd.lookup("items", slug) for slug in _kinds_of_weapon()]
    held = list(was.weapon_masteries)
    for categories, total in sorted(totals.items(), key=lambda entry: len(entry[0])):
        theirs = [weapon for weapon in kinds if weapon.weapon_category in categories]
        filled = [weapon.slug for weapon in theirs if weapon.slug in held][:total]
        held = [slug for slug in held if slug not in filled]
        free = tuple(
            weapon.slug
            for weapon in theirs
            if names_weapon(sheet.weapon_proficiencies, weapon)
            and weapon.slug not in was.weapon_masteries
        )
        ranged = any("ranged" in category for category in categories)
        what = f"kind of {'' if ranged else 'Melee '}weapon to master"
        yield Room(f"{MASTERY}:{what}", MASTERY, what, total, free, len(filled))


@cache
def _kinds_of_weapon() -> tuple[str, ...]:
    return tuple(weapon.slug for weapon in _every("items") if _is_kind_of_weapon(weapon))


def _is_kind_of_weapon(item: Any) -> bool:
    """Whether the item is a weapon as Weapon Mastery names them: a Longsword, and
    not one of the magic weapons that are made from it."""
    return bool(item.item_kind == "weapon" and item.mastery and item.base_weapon == item.slug)


def _background_rooms(build: BuildRequest) -> Iterator[Room]:
    background = srd.lookup("backgrounds", build.background_slug) if build.background_slug else None
    if background is None:
        return
    held = sum(choice.startswith("background:") for choice in build.selected_choices)
    codes = background.ability_options.options
    names = ", ".join(name for code, name in ABILITY_NAME_BY_CODE.items() if code in codes)
    what = f"set of {background.name} increases, for {names}"
    yield Room("background", "background", what, 1, None, held)


def _improvement_rooms(who: Character, raised: Character, level: Level | None) -> Iterator[Room]:
    what = "Ability Score Improvement or other feat"
    if level is None:
        for slug, reached in (raised.build.classes or {}).items():
            doc = srd.lookup("classes", slug)
            for number in range(1, reached + 1):
                if ability_score_improvement(doc, number):
                    slot = f"{slug}:{number}"
                    yield Room(f"{IMPROVEMENT}:{slot}", IMPROVEMENT, what, 1, (slot,))
    elif ability_score_improvement(srd.lookup("classes", level.class_slug), level.number):
        slot = f"{level.class_slug}:{level.number}"
        fitting = feats.offered(raised.build, who.build.selected_choices, slot)
        options = ("ability-score-improvement", *fitting)
        yield Room(f"{IMPROVEMENT}:{slot}", IMPROVEMENT, what, 0, options)


def _feat_rooms(who: Character, was: DerivedSheet, sheet: DerivedSheet) -> Iterator[Room]:
    skilled = 3 * sheet.feats.count("skilled")
    free = tuple(s for s in sorted(SKILL_ABILITIES) if s not in was.skill_proficiencies)
    yield Room(
        "skilled", "skill", "skill proficiency (Skilled; tools aren't kept here)", skilled, free
    )
    sets = sheet.feats.count("magic-initiate")
    chosen = sum(choice.startswith("magic-initiate:") for choice in who.build.selected_choices)
    kind, what = "magic-initiate", "set of Magic Initiate spells"
    if spell_list := _initiate_of(who.build.background_slug):
        of_background = f"{what} (from the background)"
        yield Room(
            f"{kind}-background", kind, of_background, 1, None, min(1, chosen), lists=spell_list
        )
        sets, chosen = sets - 1, max(0, chosen - 1)
    yield Room(kind, kind, what, sets, None, chosen)
    if LESSONS in sheet.features:
        held = {*was.feats}
        origin = tuple(slug for slug in feats.origin() if slug not in held or _repeats_feat(slug))
        # A Human's Origin feat reads the same, so which of the two was picked isn't known.
        what = "Origin feat (Lessons of the First Ones)"
        yield Room(LESSONS, BY_NAME, what, 1, origin)


def _initiate_of(background: str | None) -> tuple[str, ...]:
    """The class whose spells the background's Magic Initiate is for. Only its text says so:
    "Feat: Magic Initiate (Wizard)"."""
    entry = srd.lookup("backgrounds", background) if background else None
    found = entry and re.search(r"Magic Initiate \((\w+)\)", entry.description)
    return (found[1].lower(),) if found else ()


def _lineage_rooms(who: Character, sheet: DerivedSheet) -> Iterator[Room]:
    """What an elf, a gnome or a tiefling chooses for the spells of the species."""
    if grants.asks_spell_ability(sheet):
        held = len(picks.named(who.picks, "lineage-ability"))
        what = "ability the species' spells are cast with"
        options = tuple(picks.SPELL_ABILITIES)
        yield Room("lineage-ability", "lineage-ability", what, 1, options, held)
    if "elven-lineage-high-elf" in sheet.features:
        free = SpellList(frozenset(roster.castable(who)))
        held = len(picks.named(who.picks, "lineage"))
        what = "Wizard cantrip in place of Prestidigitation (High Elf)"
        room = Room("lineage", "lineage", what, 1, None, held, optional=True)
        yield free.offered(room, ("wizard",), 0)


def _scale(doc: Any, title: str, reached: int) -> int:
    """A number from the class table, such as its Cantrips column."""
    for entry in doc.advancement:
        if entry.type == "ScaleValue" and title in (
            entry.title,
            entry.configuration.get("identifier"),
        ):
            steps = {int(at): step for at, step in entry.configuration["scale"].items()}
            at = max((at for at in steps if at <= reached), default=None)
            return int(steps[at]["value"]) if at is not None else 0
    return 0


def top_spell_level(class_slug: str, reached: int) -> int:
    """SRD 5.2 Multiclassing: "You determine what spells you can prepare for each
    class individually, as if you were a single-classed member of that class"."""
    if not reached:
        return 0
    if srd.lookup("classes", class_slug).spellcasting.progression == "pact":
        slots = derive_pact_slots(reached)
    else:
        slots = derive_multiclass_slots({class_slug: reached}, loader=srd.library())
    return max((size for size, count in slots.items() if count), default=0)


@dataclass(frozen=True)
class SpellList:
    """The SRD's spells the character doesn't have prepared yet."""

    known: frozenset[str]

    def of(self, *levels: int) -> tuple[str, ...]:
        return tuple(
            slug for wanted in levels for slug in _spells_of(wanted) if slug not in self.known
        )

    def offered(self, room: Room, lists: tuple[str, ...], *levels: int) -> Room:
        """The room with the spells of these lists as its options."""
        on: list[str] = []
        off: list[str] = []
        for slug in self.of(*levels):
            (on if {*lists} & {*srd.lookup("spells", slug).classes} else off).append(slug)
        return replace(room, options=tuple(on), lists=lists, off_list=tuple(off))


@cache  # a sheet asks for each level many times, and the SRD doesn't change
def _spells_of(level: int) -> tuple[str, ...]:
    return tuple(_of_level(srd.library().list_slugs("spells"), level))


def _of_level(spells: Iterable[str], wanted: int) -> list[str]:
    return [spell for spell in spells if srd.lookup("spells", spell).level == wanted]


def _cantrips(class_slug: str, reached: int, sheet: DerivedSheet) -> int:
    known = _scale(srd.lookup("classes", class_slug), "Cantrips Known", reached)
    return known + sum(
        count
        for feature, (owner, count) in _EXTRA_CANTRIPS.items()
        if owner == class_slug and feature in sheet.features
    )


def prepared_spells(class_slug: str, reached: int) -> int:
    """The class table's Prepared Spells column."""
    return _scale(srd.lookup("classes", class_slug), "max-prepared", reached)


def _spell_rooms(
    who: Character, raised: Character, sheet: DerivedSheet, level: Level | None
) -> Iterator[Room]:
    classes = raised.build.classes or {}
    known = roster.castable(who.model_copy(update={"build": raised.build}))
    free = SpellList(frozenset(known))
    if level is not None:
        yield from _class_spell_rooms(who, raised, sheet, level, classes)
    else:
        for slug, reached in classes.items():
            one = Level(slug, srd.lookup("classes", slug).name, reached)
            for room in _class_spell_rooms(who, raised, sheet, one, {slug: reached}):
                yield replace(room, key=f"{room.key}:{slug}")
    arcana = picks.named(who.picks, "arcanum")
    for at, size in _ARCANA.items():
        if classes.get("warlock", 0) >= at:
            what = f"level {size} Warlock spell for Mystic Arcanum"
            held = len(_of_level(arcana, size))
            room = Room(f"arcanum:{size}", "arcanum", what, 1, None, held)
            yield free.offered(room, ("warlock",), size)
    if "magical-discoveries" in sheet.features:
        what = "Cleric, Druid or Wizard cantrip or spell for Magical Discoveries"
        held = len(picks.named(who.picks, "discovery"))
        room = Room("discovery", "discovery", what, 2, None, held)
        sizes = range(top_spell_level("bard", classes["bard"]) + 1)
        yield free.offered(room, MAGICAL_DISCOVERIES, *sizes)
    if "pact-of-the-tome" in sheet.features:
        yield from _tome_rooms(who, free)


def _class_spell_rooms(
    who: Character, raised: Character, sheet: DerivedSheet, level: Level, counted: dict[str, int]
) -> Iterator[Room]:
    """What the class offers at ``level``, and how many the ``counted`` classes give."""
    known = roster.castable(who.model_copy(update={"build": raised.build}))
    unprepared = SpellList(frozenset([*known, *picks.spells(raised.picks)]))
    slug, reached = level.class_slug, (raised.build.classes or {}).get(level.class_slug, 0)
    top = top_spell_level(slug, reached)
    teaches = slug in _CANTRIP_LISTS or _cantrips(slug, reached, sheet)
    chosen = roster.leveled(who.spells)
    owner = cantrip_list(slug)
    room = Room(
        "cantrips",
        "spells",
        f"{srd.lookup('classes', owner).name} cantrip",
        sum(_cantrips(one, at, sheet) for one, at in counted.items()),
        (),
        len(who.spells) - len(chosen),
    )
    yield unprepared.offered(room, (owner,), 0) if teaches else room
    total = sum(prepared_spells(one, at) for one, at in counted.items())
    if slug == "wizard":
        book = {*roster.spellbook(who), *raised.spellbook}
        what = "spell to prepare from the spellbook, or from those added to it now"
        room = Room("prepared", "spells", what, total, None, len(chosen), grows=True)
        room = unprepared.offered(room, ("wizard",), *range(1, top + 1))
        # The book may hold a spell of another list by a house rule.
        inside = tuple(spell for spell in unprepared.of(*range(1, top + 1)) if spell in book)
        yield replace(room, options=inside)
        return
    lists = prepared_lists(slug, sheet)
    what = f"{_joined(_class_names(lists), 'or')} spell to prepare"
    room = Room("prepared", "spells", what, total, None, len(chosen))
    yield unprepared.offered(room, lists, *range(1, top + 1))


def cantrip_list(class_slug: str) -> str:
    """The class whose cantrips this class learns."""
    return _CANTRIP_LISTS.get(class_slug, class_slug)


def prepared_lists(class_slug: str, sheet: DerivedSheet) -> tuple[str, ...]:
    """The classes whose spells this class prepares."""
    secrets = class_slug == "bard" and "magical-secrets" in sheet.features
    return _MAGICAL_SECRETS if secrets else (class_slug,)


def _tome_rooms(who: Character, free: SpellList) -> Iterator[Room]:
    """SRD 5.2 Pact of the Tome: "choose three cantrips, and choose two level 1
    spells that have the Ritual tag"."""
    held = picks.named(who.picks, "tome")
    rituals = tuple(slug for slug in free.of(1) if srd.lookup("spells", slug).ritual)
    spells = len(roster.leveled(held))
    what = "for the Book of Shadows, from any class"
    yield Room("tome:0", "tome", f"cantrip {what}", 3, free.of(0), len(held) - spells)
    yield Room("tome:1", "tome", f"level 1 ritual {what}", 2, rituals, spells)


def _book_rooms(who: Character, raised: Character, reached: int) -> Iterator[Room]:
    top = top_spell_level("wizard", reached)
    held = roster.spellbook(who)
    # Evocation Savant: two spells at level 3, when level 2 slots are the highest,
    # and one more with each new level of slots.
    savant = top if raised.build.subclass_slug == "evoker" else 0
    what = "Wizard spell for the spellbook"
    counted = max(0, len(held) - savant)
    room = Room("book", "spellbook", what, 6 + 2 * (reached - 1), None, counted)
    room = SpellList(frozenset(held)).offered(room, ("wizard",), *range(1, top + 1))
    yield Room(
        "savant",
        "spellbook",
        "Wizard spell from the Evocation school for the spellbook (Evocation Savant)",
        savant,
        tuple(s for s in room.options or () if srd.lookup("spells", s).school == "evo"),
    )
    yield room
    book = roster.spellbook(raised)
    if reached >= 18:
        quick = [s for s in book if srd.lookup("spells", s).casting_time.unit == "action"]
        mastery = "Spell Mastery (cast with an action)"
        yield _always_room(who, "spell-mastery", mastery, 1, quick, 1)
        yield _always_room(who, "spell-mastery", mastery, 1, quick, 2)
    if reached >= 20:
        yield _always_room(who, "signature-spell", "Signature Spells", 2, book, 3)


def _always_room(
    who: Character, kind: str, title: str, total: int, book: list[str], size: int
) -> Room:
    options = _of_level(book, size)
    held = [spell for spell in picks.named(who.picks, kind) if spell in options]
    return Room(
        f"{kind}:{size}",
        kind,
        f"level {size} spell from the spellbook for {title}",
        total,
        tuple(spell for spell in options if spell not in held),
        len(held),
    )


def _form_room(who: Character, reached: int) -> Room:
    held = picks.named(who.picks, "form")
    tier = wild_shape_tier(reached)
    forms = [beast.slug for beast in _every("monsters") if not why_no_form(beast.slug, reached)]
    total = _scale(srd.lookup("classes", "druid"), "Known Forms", reached)
    limit = f"CR {srd.challenge(tier.max_cr)} or lower" if tier is not None else "none yet"
    flying = "" if tier is None or tier.fly_allowed else ", without a Fly Speed"
    what = f"Beast form for Wild Shape ({limit}{flying})"
    free = tuple(form for form in forms if form not in held)
    return Room("form", "form", what, total, free, len(held))


def why_no_form(monster: str, reached: int) -> str:
    """Why a Druid of this level can't take the form, or ""."""
    beast, tier = srd.lookup("monsters", monster), wild_shape_tier(reached)
    if tier is None:
        return "Wild Shape comes at Druid level 2"
    if beast.creature_type != "beast":
        return f"it is no Beast but of the type {beast.creature_type}"
    if beast.cr > tier.max_cr:
        return (
            f"its CR is {srd.challenge(beast.cr)}, and the highest now {srd.challenge(tier.max_cr)}"
        )
    if beast.movement.fly and not tier.fly_allowed:
        return "it has a Fly Speed, which comes at Druid level 8"
    return "it is made by magic" if monster in picks.MADE_BY_MAGIC else ""


__all__ = [
    "BY_NAME",
    "IMPROVEMENT",
    "LESSONS",
    "MAGICAL_DISCOVERIES",
    "MASTERY",
    "SHOWN",
    "Level",
    "Room",
    "SpellList",
    "by_kind",
    "cantrip_list",
    "fill",
    "off_list",
    "pool_name",
    "prepared_lists",
    "prepared_spells",
    "rooms",
    "spelled_out",
    "top_spell_level",
    "traits",
    "unmet",
    "where",
    "why_no_form",
    "why_off_list",
]
