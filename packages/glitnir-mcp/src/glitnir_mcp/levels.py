"""Gaining a level: what it brings, what the player must choose, and the new numbers.

A build has room for a number of each kind of choice. What a level brings is the
difference between that room before it and after it, so every class, subclass,
species and feat is counted the same way.
"""

from __future__ import annotations

import random
import re
import textwrap
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from dnd5e_engine import BuildRefusedError, DerivedSheet, derive_sheet
from dnd5e_engine.rest import SLOTLESS_CAST_COUNTER_PREFIX
from dnd5e_engine.rules.character import (
    fixed_hit_points,
    hit_die_size,
    subclass_gate_level,
)
from nat20_bridge.models import ABILITY_ALIASES, BuildRequest

from glitnir_mcp import feats, picks, roster, rulings, srd
from glitnir_mcp.campaign import Campaign, Character
from glitnir_mcp.errors import GameError
from glitnir_mcp.owed import audit
from glitnir_mcp.rooms import (
    IMPROVEMENT,
    LESSONS,
    MAGICAL_DISCOVERIES,
    MASTERY,
    Level,
    Room,
    SpellList,
    by_kind,
    cantrip_list,
    fill,
    off_list,
    pool_name,
    prepared_lists,
    rooms,
    spelled_out,
    top_spell_level,
    traits,
    unmet,
    where,
    why_off_list,
)
from glitnir_mcp.sheets import full_sheet

MAX_LEVEL = 20
# Characters of house rules that a sheet shows. The campaign's log has them all.
_RULES = 600

# SRD 5.2 Spellcasting, by class: "Whenever you gain a Bard level, you can replace
# one of your cantrips" and "one spell on your list". The other classes change
# theirs after a Long Rest.
_SWAP_CANTRIPS = frozenset({"bard", "cleric", "druid", "sorcerer", "warlock"})
_SWAP_SPELLS = frozenset({"bard", "sorcerer", "warlock"})


@dataclass(frozen=True)
class _Open:
    """A choice to make now, and how many more an earlier level left open."""

    room: Room
    due: int
    spare: int


def level_up(
    campaign: Campaign,
    character: str,
    *,
    class_name: str | None,
    subclass: str | None,
    choices: list[str],
    spells: list[str],
    book: list[str],
    swaps: dict[str, str],
    hit_points: Literal["fixed", "rolled"],
    house_rule: str | None,
    rng: random.Random,
) -> str:
    """Give the character its next level, or say what must be chosen first."""
    if campaign.fight is not None:
        raise GameError("Nobody gains a level during a fight. Finish it, or call end_fight, first.")
    saved = campaign.character(character)
    roster.sheet_of(saved)  # or say why the rules refuse them as saved
    # Older campaigns also list always prepared spells among the chosen ones.
    who = roster.settled(saved)
    level = _next_level(who, class_name)
    engine_choices, own_picks = picks.split(choices)
    chosen = _Chosen(
        subclass=_subclass(who, level, subclass),
        choices=engine_choices,
        picks=own_picks,
        spells=_slugs(spells),
        book=_slugs(book),
    )
    swapped, off_lists = _swapped(who, level, chosen.subclass, swaps)
    if off_lists and house_rule is None:
        raise GameError(
            f"{' '.join(off_lists.values())} Nothing was changed. Only if the table wants it as "
            "a house rule, say the rule in `house_rule`."
        )
    bare = _raised(swapped, level, _Chosen(subclass=chosen.subclass))
    chosen = replace(chosen, choices=spelled_out(chosen.choices, bare.build))
    try:
        settled = roster.settled(_raised(swapped, level, chosen))
    except BuildRefusedError as exc:
        options = {choice for choice in chosen.choices if ":" not in choice}
        repeated = options & {*swapped.build.selected_choices}
        once = " This server keeps each option once, also one the SRD lets a character take again."
        raise GameError(
            f"The rules refuse this: {roster.why(exc)}.{once if repeated else ''} Nothing was "
            "changed.\n"
            f"{_ask(who, level, _openings(who, swapped, bare, level))}"
        ) from exc
    freed = {*swapped.spells} - {*settled.spells}
    swapped = swapped.model_copy(
        update={
            "spells": [spell for spell in swapped.spells if spell not in freed],
            "spellbook": roster.spellbook(swapped),
        }
    )
    raised = _raised(swapped, level, chosen)
    unnamed = _owed(who, level) and not subclass
    extra = [
        *off_lists,
        *_check(
            who,
            swapped,
            raised,
            bare,
            level,
            chosen,
            subclass_missing=unnamed,
            allowed=house_rule is not None,
        ),
    ]
    rule = rulings.in_a_sentence(house_rule) if house_rule and extra else ""
    before = roster.sheet_of(who)
    gained = _add_hit_points(who, raised, level, hit_points, rng)
    after = roster.sheet_of(raised)
    carry_over(raised, before, after)
    # The level was the chance to choose again. What is still open is asked for below.
    raised.taken_off = []
    text = _announce(who, raised, level, before, after, gained)
    if rule:
        rules = dict.fromkeys(filter(None, [who.house_rule, rule]))
        raised.house_rule = textwrap.shorten("; ".join(rules), _RULES, placeholder=" …")
        facts = f"{', '.join(extra)} at {level.label}"
        text = f"{text}\n{rulings.allow(campaign, raised, rule, facts)}"
    elif house_rule:
        text = f"{text}\nThe rules allow this level, so no house rule was needed or kept."
    campaign.characters = [raised if c is saved else c for c in campaign.characters]
    return f"{text}\n{full_sheet(raised)}"


@dataclass(frozen=True)
class _Chosen:
    """What this call chooses, every name already a slug."""

    subclass: str | None = None
    choices: Collection[str] = ()
    picks: Collection[str] = ()
    spells: Collection[str] = ()
    book: Collection[str] = ()


def _owed(who: Character, level: Level) -> bool:
    """Whether this level comes with a subclass, or an earlier one left it open."""
    gate = subclass_gate_level(srd.lookup("classes", level.class_slug))
    return gate is not None and level.number >= gate and who.build.subclass_slug is None


def _subclass(who: Character, level: Level, name: str | None) -> str | None:
    """The subclass this level brings. While the player hasn't named it, the
    first of the class's, so that what it brings can be asked for at once."""
    options = srd.lookup("classes", level.class_slug).subclass_identifiers
    if not _owed(who, level):
        if name:
            raise GameError(f"{level.label.capitalize()} brings {who.name} no subclass.")
        return None
    if name is None:
        return str(options[0])
    slug = srd.find("subclasses", name)
    if slug not in options:
        raise GameError(f"The subclasses of {level.name}: {', '.join(options)}.")
    return slug


def _slugs(spells: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(srd.find("spells", spell) for spell in spells))


# ── which class ──────────────────────────────────────────────────────────────


def _next_level(who: Character, class_name: str | None) -> Level:
    if who.dead:
        raise GameError(f"{who.name} is dead and can't gain a level.")
    classes = who.build.classes or {}
    if sum(classes.values()) >= MAX_LEVEL:
        raise GameError(f"{who.name} is level {MAX_LEVEL}, the highest there is.")
    if class_name is None and len(classes) > 1:
        raise GameError(
            f"{who.name} has several classes. Ask which one gains the level and pass it as "
            f"class_name: {', '.join(classes)}."
        )
    slug = srd.find("classes", class_name) if class_name else next(iter(classes))
    if slug not in classes:
        _check_new_class(who, slug)
    level = Level(slug, srd.lookup("classes", slug).name, classes.get(slug, 0) + 1)
    _check_second_subclass(who, level)
    return level


def _check_new_class(who: Character, slug: str) -> None:
    classes, name = [*(who.build.classes or {}), slug], srd.lookup("classes", slug).name
    if gap := multiclass_gap(who, classes):
        raise GameError(f"{who.name} can't take up {name}: {gap}.")
    if clash := casting_clash(classes):
        raise GameError(f"{who.name} can't take up {name}. {clash} Choose another class.")


def multiclass_gap(who: Character, classes: Iterable[str]) -> str:
    """SRD 5.2 Multiclassing: "you must have a score of at least 13 in the primary
    ability of the new class and your current classes". What is missing, or ""."""
    scores = roster.sheet_of(who).ability_scores
    for doc in (srd.lookup("classes", slug) for slug in classes):
        primary = doc.primary_ability
        names = [ABILITY_ALIASES[code] for code in sorted(primary.value)]
        reached = [getattr(scores, name) >= 13 for name in names]
        if not (all(reached) if primary.all else any(reached)):
            wanted = (" and " if primary.all else " or ").join(name.title() for name in names)
            return f"with more than one class, {doc.name} needs {wanted} of 13 or more"
    return ""


def casting_clash(classes: Iterable[str]) -> str:
    """Why the spells of the last classes come out wrong, or ""."""
    docs = [srd.lookup("classes", slug) for slug in classes]
    casters = [doc for doc in docs if doc.spellcasting.ability]
    for doc in casters[1:]:
        first = casters[0]
        if doc.spellcasting.ability != first.spellcasting.ability:
            return (
                f"{first.name} spells use {ABILITY_ALIASES[first.spellcasting.ability].title()} "
                f"and {doc.name} spells {ABILITY_ALIASES[doc.spellcasting.ability].title()}. The "
                "rules engine keeps one spellcasting ability for each character, the first, so "
                f"the {doc.name} spells come out wrong."
            )
    return ""


def _check_second_subclass(who: Character, level: Level) -> None:
    held = who.build.subclass_slug
    if held is None or level.number != subclass_gate_level(srd.lookup("classes", level.class_slug)):
        return
    owner = srd.lookup("subclasses", held).class_identifier
    if owner != level.class_slug:
        raise GameError(
            f"{level.label.capitalize()} brings a subclass, and the rules engine keeps one for "
            f"each character: {who.name} already has {held} from {owner}. Take this level in "
            "another class."
        )


# ── what is still to choose ──────────────────────────────────────────────────


def _openings(before: Character, who: Character, raised: Character, level: Level) -> list[_Open]:
    """What this level brings, and what earlier levels left open. ``who`` is the
    character ``before`` with its swaps made. A room that a swap opens, as the one
    for Pact of the Tome does, comes with this level."""
    earlier = {room.key for room in rooms(before, before, level)}
    was = {room.key: room for room in rooms(who, who, level) if room.key in earlier}
    # What the build doesn't tell apart: a skill may be from the class or the species.
    taken = audit(who).taken
    found = []
    for room in rooms(who, raised, level):
        old = was.get(room.key)
        if room.kind == IMPROVEMENT:
            found.append(_Open(room, 1, 0))
            continue
        total, held = (old.total, old.held) if old else (0, 0)
        if held is None:
            held = taken.get(room.key, 0)
        if who.house_rule:
            held = min(held, total)  # what it allowed on top doesn't use up the new
        due = max(0, min(room.total - total, room.total - held))
        spare = max(0, total - held)
        if room.options is not None and not room.grows:
            due = min(due, len(room.options))
            spare = min(spare, len(room.options) - due)
        if due or spare:
            found.append(_Open(room, due, spare))
    if not _masters(before) and (
        _masters(raised) or any(o.due for o in found if o.room.kind == MASTERY)
    ):
        # Until a kind of weapon is chosen, the engine lets the character master every
        # one. The first choice ends that, so the others are due along with it.
        return [_Open(o.room, o.due + o.spare, 0) if o.room.kind == MASTERY else o for o in found]
    return found


def _masters(who: Character) -> bool:
    return any(choice.startswith(f"{MASTERY}:") for choice in who.build.selected_choices)


def _check(
    before: Character,
    who: Character,
    raised: Character,
    bare: Character,
    level: Level,
    chosen: _Chosen,
    *,
    subclass_missing: bool,
    allowed: bool,
) -> list[str]:
    """Refuse a level with a choice missing, or with one it doesn't bring unless a
    house rule has ``allowed`` it. Returns those. ``bare`` is the level with nothing
    chosen."""
    # The narrowest first: they are the ones to ask for when a choice is missing.
    openings = sorted(
        _openings(before, who, raised, level), key=lambda o: len(o.room.options or ())
    )
    due = [(opening.room, opening.due) for opening in openings]
    spare = [(opening.room, opening.spare) for opening in openings]
    taken, given = fill([*due, *spare], _by_kind(chosen, level))
    extra = [choice for left in given.values() for choice in left]
    if extra and not allowed:
        other = why_off_list((room for room, _ in due), given)
        ask = _ask(who, level, _openings(before, who, bare, level))
        raise GameError(
            f"Not a choice {who.name} has at {level.label}, or one too many: {', '.join(extra)}. "
            f"{f'{other} ' if other else ''}Nothing was changed.\n{ask}\nOnly if the table wants "
            "the rest as a house rule, say the rule in `house_rule`."
        )
    missing = [
        _Open(opening.room, opening.due - count, opening.spare)
        for opening, count in zip(openings, taken, strict=False)
    ]
    unnamed = [
        f"- {choice}: say which score it raises, with `{choice}:{names[0]}+1`. It can raise: "
        f"{', '.join(names)}"
        for choice, names in feats.open_increases(raised.build).items()
        if choice in chosen.choices
    ]
    if subclass_missing or unnamed or any(opening.due for opening in missing):
        raise GameError(
            _ask(who, level, missing, subclass_missing=subclass_missing, unnamed=unnamed)
        )
    return extra


def _by_kind(chosen: _Chosen, level: Level) -> dict[str, list[str]]:
    given = by_kind([*chosen.choices, *chosen.picks], chosen.spells, chosen.book)
    # What an earlier level left open is written with that level, and the engine
    # checks it. After a feat comes the score it raises, which the engine checks too.
    here = f"{level.class_slug}:{level.number}"
    increases = [choice for choice in chosen.choices if choice.startswith(f"asi:{here}:")]
    feat = f"feat:{here}:"
    given[IMPROVEMENT] = [
        *("ability-score-improvement" for _ in increases),
        *(c.removeprefix(feat).partition(":")[0] for c in chosen.choices if c.startswith(feat)),
    ]
    return given


# ── asking for it ────────────────────────────────────────────────────────────


def _ask(
    who: Character,
    level: Level,
    openings: list[_Open],
    *,
    subclass_missing: bool = False,
    unnamed: Iterable[str] = (),
) -> str:
    asked = [*(_line(who, level, opening) for opening in openings if opening.due), *unnamed]
    if subclass_missing:
        options = ", ".join(srd.lookup("classes", level.class_slug).subclass_identifiers)
        asked.insert(0, f"- Subclass: choose 1, in `subclass`: {options}")
    if not asked:
        return f"{level.label.capitalize()} asks for no choice."
    lines = [
        f"{who.name} has choices to make for {level.label}. Ask the player, then call level_up "
        "again with every choice, also the ones already given:",
        *asked,
    ]
    spare = [
        f"{o.spare} for {o.room.what}, {where(o.room)}"
        for o in openings
        if o.spare and not o.room.optional
    ]
    spare += [
        f"{count} for {room.what}, {where(room)}"
        for room, count in audit(who).open
        if room.kind == IMPROVEMENT
    ]
    if spare := [*spare, *feats.left_open(who.build)]:
        lines.append(f"Earlier levels left these open, and they can be filled: {'; '.join(spare)}.")
    if swaps := _swap_kinds(who, level):
        lines.append(f"With `swaps` the player may also trade one {', one '.join(swaps)}.")
    return "\n".join(lines)


def _line(who: Character, level: Level, opening: _Open) -> str:
    what = opening.room.what
    return f"- {what[0].upper()}{what[1:]}: choose {opening.due}, {_how(who, level, opening.room)}"


def _how(who: Character, level: Level, room: Room) -> str:
    """Where the choice is written, and its options."""
    if room.options is None:
        return where(room)
    if room.kind == IMPROVEMENT:
        here = f"{level.class_slug}:{level.number}"
        return (
            f"in `choices`: `asi:{here}:strength+2` or `asi:{here}:strength+1,dexterity+1` for any "
            f"score, to at most 20 (now {_own_scores(who)}), or `feat:{here}:<feat>` with one of: "
            f"{', '.join(map(_feat, room.options[1:]))}. Write the score that a feat raises at the "
            f"end: `feat:{here}:<feat>:strength+1`"
        )
    if room.grows and not room.options:
        return f"{where(room)}: one of those added to the spellbook now"
    by_level = room.kind in ("spells", "spellbook", "discovery", "tome")
    return f"{where(room)}: {_by_level(room.options) if by_level else ', '.join(room.options)}"


def _feat(slug: str) -> str:
    names = feats.raises(slug)
    if not names:
        return slug
    which = "any score" if len(names) == len(ABILITY_ALIASES) else " or ".join(names)
    return f"{slug} (+1 to {which})"


def _own_scores(who: Character) -> str:
    """The scores an increase adds to, which a worn item can hide."""
    own = derive_sheet(who.build.to_build_spec(), loader=srd.library()).ability_scores
    worn = roster.derive(who.build).ability_scores.model_dump()
    return ", ".join(
        f"{name.title()} {score}"
        + (f" ({worn[name]} with magic items)" if worn[name] != score else "")
        for name, score in own.model_dump().items()
    )


def _by_level(spells: Iterable[str]) -> str:
    sorted_out: dict[int, list[str]] = {}
    for spell in spells:
        sorted_out.setdefault(srd.lookup("spells", spell).level, []).append(spell)
    if len(sorted_out) == 1:
        return ", ".join(next(iter(sorted_out.values())))
    return "; ".join(
        f"{f'level {size}' if size else 'cantrips'}: {', '.join(names)}"
        for size, names in sorted_out.items()
    )


# ── swaps ────────────────────────────────────────────────────────────────────


def _swap_kinds(who: Character, level: Level) -> list[str]:
    """What the player may trade for another of its kind at this level."""
    held = who.build.selected_choices
    warrior = {"paladin": "blessed-warrior", "ranger": "druidic-warrior"}.get(level.class_slug)
    kinds = {
        "cantrip": level.class_slug in _SWAP_CANTRIPS or warrior in held,
        "prepared spell": level.class_slug in _SWAP_SPELLS,
        "arcanum": level.class_slug == "warlock" and bool(picks.named(who.picks, "arcanum")),
        "Magical Discovery": level.class_slug == "bard"
        and bool(picks.named(who.picks, "discovery")),
        "Magic Initiate spell": any(choice.startswith("magic-initiate:") for choice in held),
        **{name: bool(set(pool) & set(held)) for name, pool in _swap_pools(level).items()},
    }
    if level.number == 1:
        return ["Magic Initiate spell"] if kinds["Magic Initiate spell"] else []
    return [kind for kind, allowed in kinds.items() if allowed]


def _swap_pools(level: Level) -> dict[str, list[str]]:
    """The class's features and feats that a new level lets the player replace."""
    pools = {}
    for choice in srd.lookup("classes", level.class_slug).feature_choices:
        slugs = [option.slug for option in choice.pool]
        # SRD 5.2 Metamagic: "Whenever you gain a Sorcerer level, you can replace
        # one of your Metamagic options". The dataset marks it as not replaceable.
        if choice.restriction_subtype == "metamagic" or any(
            step.level == level.number and step.replacement for step in choice.schedule
        ):
            pools[pool_name(choice.restriction_subtype, slugs)] = slugs
    return pools


def _swapped(
    who: Character, level: Level, subclass: str | None, swaps: Mapping[str, str]
) -> tuple[Character, dict[str, str]]:
    """The character after its swaps, still at the old level, and which spells the class's
    lists keep from it, with the reason: a new one of another list, or an old one that
    another of the character's classes prepares."""
    allowed, pools = _swap_kinds(who, level), _swap_pools(level)
    off_lists: dict[str, str] = {}
    done: list[str] = []
    trades = [
        (old_name, new_name, *_held(who, level, old_name)) for old_name, new_name in swaps.items()
    ]
    # Features first: Pact of the Tome takes its spells along, which frees them.
    for old_name, new_name, kind, old in sorted(trades, key=lambda trade: trade[2] not in pools):
        if kind not in allowed or kind in done:
            can = f"one {', one '.join(allowed)}" if allowed else "nothing"
            raise GameError(
                f"{who.name} can't swap {old_name[:80]!r} at {level.label}. A new level lets them "
                f"swap: {can}."
            )
        done.append(kind)
        raised = _raised(who, level, _Chosen(subclass=subclass))
        if kind not in pools:
            new = srd.find("spells", new_name)
            lists = _lists(who, raised, level, kind, old)
            if kind in ("cantrip", "prepared spell") and _of_another_class(who, level, old, lists):
                off_lists[old] = (
                    f"{off_list(old, lists)} For {who.name} a {level.name} level trades only "
                    f"{level.name} spells."
                )
            if not {*lists} & {*srd.lookup("spells", new).classes}:
                off_lists[new] = off_list(new, lists)
        who = _swap(who, raised, level, kind, old, new_name)
    return who, off_lists


def _of_another_class(who: Character, level: Level, spell: str, lists: Sequence[str]) -> bool:
    """SRD 5.2 Multiclassing: "Each spell you prepare is associated with one of your classes"."""
    others = {*(who.build.classes or {})} - {level.class_slug}
    theirs = {name for other in others for name in (other, cantrip_list(other))}
    classes = {*srd.lookup("spells", spell).classes}
    return not classes & {*lists} and bool(classes & theirs)


def _lists(who: Character, raised: Character, level: Level, kind: str, old: str) -> tuple[str, ...]:
    """The classes whose spells can take the place of ``old``."""
    if kind == "Magic Initiate spell":
        initiate = (c for c in who.build.selected_choices if c.startswith("magic-initiate:"))
        return next((c.split(":")[1],) for c in initiate if old in re.split("[:,]", c))
    if kind == "Magical Discovery":
        return MAGICAL_DISCOVERIES
    if kind == "cantrip":
        return (cantrip_list(level.class_slug),)
    return prepared_lists(level.class_slug, roster.derive(raised.build))


def _held(who: Character, level: Level, name: str) -> tuple[str, str]:
    """What kind of choice this is, and its slug."""
    wanted = srd.key(name)
    initiate = [
        spell
        for choice in who.build.selected_choices
        if choice.startswith("magic-initiate:")
        for part in choice.split(":")[3:]
        for spell in part.split(",")
    ]
    chosen, pools = roster.leveled(who.spells), _swap_pools(level)
    places = {
        "arcanum": picks.named(who.picks, "arcanum"),
        "Magical Discovery": picks.named(who.picks, "discovery"),
        "prepared spell": chosen,
        "cantrip": [spell for spell in who.spells if spell not in chosen],
        "Magic Initiate spell": initiate,
        **{
            pool: [slug for slug in slugs if slug in who.build.selected_choices]
            for pool, slugs in pools.items()
        },
    }
    for kind, slugs in places.items():
        found = (
            srd.called(name, slugs)
            if kind in pools
            else [slug for slug in slugs if srd.key(slug) == wanted]
        )
        if len(found) == 1:
            return kind, found[0]
    raise GameError(f"{who.name} has no {name[:80]!r} to swap.")


def _swap(
    who: Character, raised: Character, level: Level, kind: str, old: str, new_name: str
) -> Character:
    pools = _swap_pools(level)
    if kind in pools:
        new = _swap_feature(who, raised, pools[kind], old, new_name)
        if old == "pact-of-the-tome":
            book = [pick for pick in who.picks if not pick.startswith("tome:")]
            who = who.model_copy(update={"picks": book})
        if old == LESSONS:
            who = _without_a_lesson(who)
        return _rebuilt(who, {old: new})
    new = srd.find("spells", new_name)
    free = SpellList(frozenset(roster.castable(raised)))
    top = top_spell_level(level.class_slug, level.number)
    size = srd.lookup("spells", old).level
    fitting = {
        "cantrip": free.of(0),
        "prepared spell": free.of(*range(1, top + 1)),
        "Magical Discovery": free.of(*range(top + 1)),
    }.get(kind, free.of(size))
    if new not in fitting:
        raise GameError(
            f"{new} can't take the place of {old}: {who.name} has it already, or it is of the "
            "wrong level."
        )
    # A cast without a slot that was spent on the old spell stays spent.
    moved = {SLOTLESS_CAST_COUNTER_PREFIX + old: SLOTLESS_CAST_COUNTER_PREFIX + new}
    counters = {moved.get(key, key): count for key, count in who.counters.items()}
    who = who.model_copy(update={"counters": counters})
    if kind == "Magic Initiate spell":
        return _rebuilt(who, {old: new})
    if kind in ("cantrip", "prepared spell"):
        spells = [new if spell == old else spell for spell in who.spells]
        return who.model_copy(update={"spells": spells})
    word = "arcanum" if kind == "arcanum" else "discovery"
    changed = [f"{word}:{new}" if pick == f"{word}:{old}" else pick for pick in who.picks]
    return who.model_copy(update={"picks": changed})


def _swap_feature(
    who: Character, raised: Character, pool: list[str], old: str, new_name: str
) -> str:
    held = [slug for slug in raised.build.selected_choices if slug != old]
    build = raised.build.model_copy(update={"selected_choices": tuple(held)})
    fitting = [s for s in pool if s not in raised.build.selected_choices and not unmet(s, build)]
    found = srd.called(new_name, fitting)
    if len(found) != 1:
        raise GameError(f"{who.name} can swap {old} for one of: {', '.join(fitting)}.")
    new = found[0]
    for other in held:
        if other in pool and unmet(other, build) and not unmet(other, raised.build):
            raise GameError(f"{old} can't be swapped: {other} needs it.")
    return new


def _without_a_lesson(who: Character) -> Character:
    """Lessons of the First Ones takes its Origin feat along. A Human has another, and
    the one taken last is the invocation's."""
    chosen = list(who.build.selected_choices)
    learned = [choice for choice in chosen if choice in feats.origin()]
    if learned and audit(who).taken.get(LESSONS):
        chosen.reverse()
        chosen.remove(learned[-1])
        chosen.reverse()
    build = who.build.model_copy(update={"selected_choices": tuple(chosen)})
    return who.model_copy(update={"build": build})


def _rebuilt(who: Character, renamed: dict[str, str]) -> Character:
    """The character with names in the engine's choices replaced."""

    def renew(choice: str) -> str:
        if choice in renamed:
            return renamed[choice]
        if not choice.startswith("magic-initiate:"):
            return choice
        head, cantrips, spell = choice.rsplit(":", 2)
        both = ",".join(renamed.get(cantrip, cantrip) for cantrip in cantrips.split(","))
        return f"{head}:{both}:{renamed.get(spell, spell)}"

    chosen = tuple(renew(choice) for choice in who.build.selected_choices)
    return who.model_copy(
        update={"build": who.build.model_copy(update={"selected_choices": chosen})}
    )


# ── the new numbers ──────────────────────────────────────────────────────────


def _raised(who: Character, level: Level, chosen: _Chosen) -> Character:
    """The character with one more level and these choices added."""
    old = who.build
    # A feat with the score it raises replaces the same feat without one.
    held = [
        choice
        for choice in old.selected_choices
        if not (
            choice.startswith("feat:")
            and any(new.startswith(f"{choice}:") for new in chosen.choices)
        )
    ]
    build = old.model_copy(
        update={
            "classes": {**(old.classes or {}), level.class_slug: level.number},
            "subclass_slug": old.subclass_slug or chosen.subclass,
            "selected_choices": (*held, *chosen.choices),
            "hp_mode": "fixed",
            "hp_rolls": None,
        }
    )
    return who.model_copy(
        update={
            "build": build,
            "spells": [*who.spells, *chosen.spells],
            "spellbook": [*who.spellbook, *chosen.book],
            "picks": [*who.picks, *chosen.picks],
        }
    )


def _add_hit_points(
    who: Character,
    raised: Character,
    level: Level,
    mode: Literal["fixed", "rolled"],
    rng: random.Random,
) -> str:
    """Record this level's Hit Point Die, and say where its Hit Points come from.
    The engine takes the fixed value for every level, or a result for each one."""
    die = hit_die_size(srd.lookup("classes", level.class_slug).hit_die)
    gained = rng.randint(1, die) if mode == "rolled" else fixed_hit_points(die)
    told = f"rolled {gained} on the d{die}" if mode == "rolled" else f"fixed value {gained}"
    if mode == "rolled" or who.build.hp_mode == "rolled":
        rolls = {slug: list(results) for slug, results in _results(who.build).items()}
        rolls.setdefault(level.class_slug, []).append(gained)
        raised.build = raised.build.model_copy(update={"hp_mode": "rolled", "hp_rolls": rolls})
    return told


def _results(build: BuildRequest) -> dict[str, list[int]]:
    """Each class's Hit Point Die results so far. The first level of all has none."""
    if build.hp_mode == "rolled":
        return build.hp_rolls or {}
    return {
        slug: [fixed_hit_points(hit_die_size(srd.lookup("classes", slug).hit_die))]
        * (reached if place else reached - 1)
        for place, (slug, reached) in enumerate((build.classes or {}).items())
    }


def carry_over(raised: Character, before: DerivedSheet, after: DerivedSheet) -> None:
    """Wounds stay, and what was spent stays spent: only the new comes on top."""
    if raised.hp:
        raised.hp += after.hp_max - before.hp_max
    raised.hit_dice = _grown(raised.hit_dice, before.hit_dice, after.hit_dice)
    raised.spell_slots = _grown(raised.spell_slots, before.spell_slots, after.spell_slots)
    # Pact Magic slots all rise to one level together, spent ones included.
    spent = sum(before.pact_slots.values()) - sum(raised.pact_slots.values())
    raised.pact_slots = {size: max(0, total - spent) for size, total in after.pact_slots.items()}


def _grown(
    left: Mapping[int, int], before: Mapping[int, int], after: Mapping[int, int]
) -> dict[int, int]:
    return {size: left.get(size, 0) + total - before.get(size, 0) for size, total in after.items()}


# ── telling it ───────────────────────────────────────────────────────────────


def _announce(
    who: Character,
    raised: Character,
    level: Level,
    before: DerivedSheet,
    after: DerivedSheet,
    gained: str,
) -> str:
    features = [slug for slug in after.features if slug not in before.features]
    spells = [s for s in roster.always_prepared(raised) if s not in roster.castable(who)]
    lines = [
        f"{who.name} is now a {level.label}. Hit Point maximum {before.hp_max} to {after.hp_max}: "
        f"{gained}, plus Constitution and other bonuses. Wounds and spent slots and uses stay as "
        "they were."
    ]
    if features:
        lines.append(f"New features: {', '.join(features)}. Read them with get_srd_entry.")
    if spells:
        lines.append(f"New spells, always prepared: {', '.join(spells)}.")
    if unkept := _unkept(raised.build, level, features):
        lines.append(
            "This server doesn't keep these choices. Settle them with the player and remember "
            f"them yourself: {'; '.join(unkept)}."
        )
    return "\n".join(lines)


_UNKEPT = {
    "agonizing-blast": "the cantrip of Agonizing Blast",
    "eldritch-spear": "the cantrip of Eldritch Spear",
    "repelling-blast": "the cantrip of Repelling Blast",
    "hunters-prey": "Hunter's Prey, Colossus Slayer or Horde Breaker",
    "defensive-tactics": "Defensive Tactics, Escape the Horde or Multiattack Defense",
}


def _unkept(build: BuildRequest, level: Level, features: list[str]) -> list[str]:
    """Choices this level brings that neither the engine nor the campaign holds."""
    first = next(iter(build.classes or {}))
    role = "primary" if level.class_slug == first else "secondary"
    proficiencies = [
        f"{'languages' if pool[0].startswith('languages:') else 'tool proficiencies'}, {count}"
        for entry, _, count, pool in traits(
            srd.lookup("classes", level.class_slug), level.number, role
        )
        if entry.level == level.number and pool[0].startswith(("languages:", "tool:"))
    ]
    return [*(text for slug, text in _UNKEPT.items() if slug in features), *proficiencies]


__all__ = ["MAX_LEVEL", "casting_clash", "level_up", "multiclass_gap"]
