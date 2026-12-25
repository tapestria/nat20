"""A whole character against its build: what is still to choose, and what it has no
room for. The rooms are the ones that ``level_up`` fills one level at a time."""

from __future__ import annotations

from dataclasses import dataclass, replace

from dnd5e_engine.rules.character import subclass_gate_level

from glitnir_mcp import feats, picks, roster, srd
from glitnir_mcp.campaign import Character
from glitnir_mcp.rooms import (
    BY_NAME,
    IMPROVEMENT,
    MASTERY,
    SHOWN,
    Room,
    by_kind,
    fill,
    rooms,
    unmet,
    where,
    why_no_form,
    why_off_list,
)

# Choices that the engine counts itself, and that decide what else there is to choose.
_COUNTED_BY_THE_ENGINE = ("asi:", "feat:", "background:")


@dataclass(frozen=True)
class Audit:
    """Every room of a build, with how many of its places are taken."""

    rooms: tuple[tuple[Room, int], ...]
    # What fits no place, by kind.
    left: dict[str, list[str]]

    @property
    def taken(self) -> dict[str, int]:
        return {room.key: count for room, count in self.rooms}

    @property
    def open(self) -> list[tuple[Room, int]]:
        """The rooms with places left, and how many."""
        return [
            (room, room.total - taken)
            for room, taken in self.rooms
            if room.total > taken and not room.optional
        ]


def audit(character: Character) -> Audit:
    who = roster.settled(character)
    chosen = who.build.selected_choices
    kept = tuple(choice for choice in chosen if choice.startswith(_COUNTED_BY_THE_ENGINE))
    bare = who.model_copy(
        update={
            "build": who.build.model_copy(update={"selected_choices": kept}),
            "spells": [],
            "spellbook": [],
            "picks": [],
        }
    )
    found = [room for room in map(_within_the_list, rooms(bare, who)) if room.total]
    given = by_kind((*chosen, *who.picks), who.spells, who.spellbook)
    counts, left = fill([(room, room.total) for room in found], given)
    return Audit(tuple(zip(found, counts, strict=True)), left)


def _within_the_list(room: Room) -> Room:
    """The room with no more places than the class's list has spells for: a high-level Cleric
    who has some of the few Cleric cantrips from a feat can run out of them."""
    if not room.lists or room.grows or room.options is None:
        return room
    return replace(room, total=min(room.total, len(room.options)))


def still_to_choose(character: Character) -> list[str]:
    """What the build has room for and the player hasn't chosen, a line for each."""
    build, found = character.build, audit(character).open
    slots = [(room.options or ("",))[0] for room, _ in found if room.kind == IMPROVEMENT]
    improvement = next((room for room, _ in found if room.kind == IMPROVEMENT), None)
    lines = [
        *([] if build.background_slug else [f"a background, in `background`: {_backgrounds()}"]),
        *_subclasses(character),
        *(line(room, count) for room, count in found if room.kind != IMPROVEMENT),
    ]
    if improvement is not None:
        at = f" (class levels {', '.join(slots)})" if len(slots) > 1 else ""
        lines.append(f"{len(slots)} for {improvement.what}{at}, {where(improvement)}")
    return [*lines, *feats.left_open(build), *([_kit(character)] if character.kit_due else [])]


def line(room: Room, count: int) -> str:
    """ "2 for skill proficiency (Skillful), in `choices`, as `skill:<name>`: arcana, ..."."""
    text = f"{count} for {room.what}, {where(room)}{_options(room)}"
    if room.kind == MASTERY and count == room.total:
        text += " (until one is chosen, every such weapon counts)"
    return text


def _options(room: Room) -> str:
    """The options, where they are few, or what limits them."""
    if not room.options or room.kind == IMPROVEMENT:
        return ""
    if room.lists or room.kind == "spellbook":
        top = max(srd.lookup("spells", spell).level for spell in room.options)
        limits = [f"up to level {top}"] if top and room.kind in ("spells", "spellbook") else []
        if room.lists and not room.grows:
            limits.append("get_srd_entry on the class lists them")
        return f" ({'; '.join(limits)})"
    if len(room.options) <= SHOWN:
        return f": {', '.join(room.options)}"
    return ": get_srd_entry on the class lists them" if room.kind == BY_NAME else ""


def _backgrounds() -> str:
    return ", ".join(srd.library().list_slugs("backgrounds"))


def _subclasses(character: Character) -> list[str]:
    if character.build.subclass_slug:
        return []
    options: list[str] = []
    for slug, reached in (character.build.classes or {}).items():
        doc = srd.lookup("classes", slug)
        gate = subclass_gate_level(doc)
        if gate is not None and reached >= gate:
            options += doc.subclass_identifiers
    return [f"a subclass, in `subclass`: {', '.join(options)}"] if options else []


def _kit(character: Character) -> str:
    """The starting equipment as the SRD words it: only the first class gives any."""
    build = character.build
    sources: list[tuple[srd.Category, str]] = [("classes", next(iter(build.classes or {})))]
    if build.background_slug:
        sources.append(("backgrounds", build.background_slug))
    options = "; ".join(
        f"{srd.lookup(category, slug).name}: {srd.starting_equipment(category, slug)}"
        for category, slug in sources
    )
    return (
        f"starting equipment or gold, in `equipment` and `gold` or with change_inventory. {options}"
    )


def no_room(character: Character, left: dict[str, list[str]]) -> tuple[str, str]:
    """What is too much or not allowed, and what the build has room for instead."""
    named = [
        name if kind in (BY_NAME, "spells", "spellbook") else f"{kind}:{name}"
        for kind, names in left.items()
        for name in names
    ]
    build = character.build
    reasons = [
        *((name, unmet(name, build)) for name in left.get(BY_NAME, ())),
        *(
            (name, why_no_form(name, (build.classes or {}).get("druid", 0)))
            for name in left.get("form", ())
        ),
    ]
    found = [room for room, _ in audit(character).rooms]
    why = "".join(f"{name}: {reason}. " for name, reason in reasons if reason)
    if other := why_off_list(found, left):
        why += f"{other} "
    given = [
        line(room, room.total)
        for room in found
        if room.kind in left or (room.kind in picks.TITLES and left.keys() & picks.TITLES.keys())
    ]
    return (
        f"no room for {', '.join(dict.fromkeys(named))}",
        f"{why}The build's room for such picks: {'; '.join(given) or 'none'}. What a "
        "character has anyway, such as a background's skill or a spell that is always prepared, "
        "can't be picked.",
    )


__all__ = ["Audit", "audit", "line", "no_room", "still_to_choose"]
