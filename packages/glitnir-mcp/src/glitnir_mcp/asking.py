"""The next question for a player whose character isn't finished: what to ask, what the options
are and, where there is one, what to suggest. Nothing suggested is applied by itself."""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from dnd5e_engine import BuildRefusedError
from dnd5e_engine.rules.character import ABILITY_NAME_BY_CODE, subclass_gate_level
from dnd5e_engine.rules.skills import SKILL_ABILITIES, SKILL_CODE_TO_SLUG

from glitnir_mcp import carrying, creation, feats, picks, rooms, roster, srd
from glitnir_mcp.abilities import placed_for, primary_abilities, priority
from glitnir_mcp.campaign import Character, Npc, ScoreMethod
from glitnir_mcp.errors import GameError
from glitnir_mcp.owed import audit
from glitnir_mcp.rooms import BY_NAME, IMPROVEMENT, MASTERY, SHOWN, Room
from glitnir_mcp.sheets import taken_off

Answer = dict[str, Any]
_ABILITIES = tuple(ABILITY_NAME_BY_CODE.values())
_ARRAY = (15, 14, 13, 12, 10, 8)
_SUGGESTED = "Suggested"
_RECOMMENDED = "The SRD recommends"


@dataclass(frozen=True)
class Question:
    key: str
    order: float
    # "Skill proficiency (Rogue): choose 4"
    title: str
    # Where the answer goes.
    where: str
    options: tuple[str, ...] = ()
    answer: Answer | None = None
    source: str = _SUGGESTED
    extra: tuple[str, ...] = ()
    # Whether the answer settles only part of it.
    partial: bool = False


# ── what the data says ───────────────────────────────────────────────────────


def _increases(class_slug: str, background: str) -> str:
    raised = _raises(background)
    first, second = [a for a in priority(class_slug) if a in raised][:2]
    return f"background:{first}+2,{second}+1"


def _raises(background: str) -> list[str]:
    codes = srd.lookup("backgrounds", background).ability_options.options
    return [name for code, name in ABILITY_NAME_BY_CODE.items() if code in codes]


def _skills_of(background: str) -> list[str]:
    codes = srd.lookup("backgrounds", background).skill_proficiencies
    return [str(SKILL_CODE_TO_SLUG.get(c.removeprefix("skills:"), c)) for c in codes]


def _class_skills(class_slug: str) -> set[str]:
    doc = srd.lookup("classes", class_slug)
    found: set[str] = set()
    for _, mode, _, pool in rooms.traits(doc, 1, "primary"):
        if mode == "default" and pool[0] == "skills:*":
            found |= set(SKILL_ABILITIES)
        elif mode == "default" and pool[0].startswith("skills:"):
            found |= {str(SKILL_CODE_TO_SLUG[c.removeprefix("skills:")]) for c in pool}
    return found


def _backgrounds(class_slug: str | None) -> list[str]:
    """The best fit for the class first: its primary ability, then skills of its list, then
    Constitution."""
    slugs = sorted(srd.library().list_slugs("backgrounds"))
    if class_slug is None:
        return slugs
    primary, skills = primary_abilities(class_slug), _class_skills(class_slug)

    def fit(slug: str) -> tuple[int, int, bool]:
        raised = _raises(slug)
        return (
            -len(set(primary) & set(raised)),
            -len(skills & set(_skills_of(slug))),
            "constitution" not in raised,
        )

    return sorted(slugs, key=fit)


def _class_line(slug: str) -> str:
    doc = srd.lookup("classes", slug)
    said = re.search(r"Primary Ability\n(.+)", srd.text_of("classes", slug))
    casts = "spells" if doc.spellcasting.progression != "none" else "no spells"
    features = [g.slug for g in doc.granted_features if g.ref_type == "feature" and g.level == 1]
    return (
        f"{slug}: {said[1] if said else ''}, d{str(doc.hit_die).lstrip('d')}, {casts}; "
        f"{', '.join(features)}"
    )


def _background_line(slug: str) -> str:
    doc = srd.lookup("backgrounds", slug)
    raised = ", ".join(name.title() for name in _raises(slug))
    skills = " and ".join(skill.replace("_", " ") for skill in _skills_of(slug))
    return f"{slug}: raises {raised}; {skills}; {doc.starting_feat_slug}"


def _species_line(slug: str) -> str:
    doc = srd.lookup("species", slug)
    traits = [g.slug for g in doc.granted_features if g.ref_type == "feature" and g.level <= 1]
    return f"{slug}: {', '.join(traits)}"


# ── before the character can be saved ────────────────────────────────────────


def before_saving(
    *,
    name: str | None,
    class_slug: str | None,
    background: str | None,
    species: str | None,
    scored: bool,
    method: ScoreMethod | None,
    replaced: Character | Npc | None,
) -> str:
    """The first thing still missing. Nothing is saved. ``replaced`` is the hero whose place
    somebody else takes, or the NPC who joins."""
    again = "The next add_character call takes every answer so far"
    if replaced is not None:
        again += f", `replaces`: {replaced.name!r} among them"
    lines: list[str] = []
    library = srd.library()
    if class_slug is None:
        ask = (
            "The player chooses the class, in `class_levels`: two or three that fit what they "
            f"said make a good offer. Level 1, unless the story starts higher. {again}."
        )
        lines = [f"- {_class_line(slug)}" for slug in library.list_slugs("classes")]
    elif background is None and not (species and scored):
        first = _backgrounds(class_slug)[0]
        ask = (
            f"The player chooses the background, in `background`. The first, {first}, fits a "
            f"{_title('classes', class_slug)} best. {again}."
        )
        lines = [f"- {_background_line(slug)}" for slug in _backgrounds(class_slug)]
    elif species is None:
        ask = (
            "The player chooses the species, in `species`. Any goes with any class, and two or "
            f"three that fit what they said make a good offer. {again}."
        )
        lines = [f"- {_species_line(slug)}" for slug in library.list_slugs("species")]
    elif not scored:
        ask = _offer_scores(class_slug, background, method, again)
    elif method is None:
        ask = (
            "How the ability scores were made goes in `score_method`: standard array, point buy, "
            f"rolled, or house rule for a method of the table's own. {again}."
        )
    else:
        ask = (
            "The character's name is still missing, in `name`, and is the player's to give. "
            f"{again}."
        )
    if isinstance(replaced, Character):
        ask = (
            f"{name} is another person than {replaced.name}, so everything is chosen anew. If "
            f"{replaced.name} only gets another name, give it in `new_name` and leave `name` "
            f"out. {ask}"
        )
    missing = {
        "class": class_slug is None,
        "background": background is None and not (species and scored),
        "species": species is None,
        "ability scores": not scored,
        "how the scores were made": scored and method is None,
        "name": not name,
    }
    # The first of them is the question.
    later = [what for what, lacks in missing.items() if lacks][1:]
    if later:
        lines.append(
            f"Open after that: {', '.join(later)}, and the choices that class, background and "
            "species bring."
        )
    return "\n".join([f"Nothing is saved yet. {ask}", *lines])


def _offer_scores(
    class_slug: str, background: str | None, method: ScoreMethod | None, again: str
) -> str:
    if method in ("rolled", "house rule"):
        order = ", ".join(name.title() for name in priority(class_slug))
        rolls = " Each is a roll_dice of 4d6kh3." if method == "rolled" else ""
        return (
            f"Next are the ability scores.{rolls}\n{_SUGGESTED}, from the highest to the lowest: "
            f"{order}. {again}."
        )
    # The standard array costs all 27 points, so it is a point buy too.
    method = method or "standard array"
    scores = placed_for(class_slug, _ARRAY)
    answer: Answer = {"ability_scores": scores, "score_method": method}
    if background:
        answer["choices"] = [_increases(class_slug, background)]
    values = ", ".join(f"{code} {score}" for code, score in scores.items())
    increases = f", with `{answer['choices'][0]}` in `choices`" if background else ""
    return (
        f"Next are the ability scores, and what they make a {_title('classes', class_slug)} good "
        "and bad at.\n"
        f"{_SUGGESTED}: {method}, {values}{increases}.\n"
        f"As arguments: {json.dumps(answer)}\n"
        "A player who wants to make their own has the standard array "
        f"({', '.join(map(str, _ARRAY))}), point buy, or rolls with roll_dice 4d6kh3. {again}."
    )


def _title(category: srd.Category, slug: str) -> str:
    return roster.title(category, slug)


# ── once it is saved ─────────────────────────────────────────────────────────


def questions(character: Character) -> list[Question]:
    """Everything still to choose, in the order to ask."""
    build = character.build
    first = next(iter(build.classes or {}))
    found = audit(character).open
    listed = [
        *_background_questions(character, first),
        *_subclass_questions(character),
        *([_kit_question(character, first)] if character.kit_due else []),
        *(q for room, count in found if (q := _room_question(character, first, room, count))),
        *_improvement_questions(character, first, [r for r, _ in found if r.kind == IMPROVEMENT]),
        *_increase_questions(character, first),
    ]
    return sorted(listed, key=lambda question: question.order)


def _background_questions(character: Character, first: str) -> Iterator[Question]:
    if character.build.background_slug is None:
        ranked = _backgrounds(first)
        yield Question(
            "which background",
            2,
            "Background: choose 1",
            "in `background`",
            tuple(_background_line(slug) for slug in ranked),
            {"background": ranked[0]},
        )


def _subclass_questions(character: Character) -> Iterator[Question]:
    if character.build.subclass_slug:
        return
    options: list[str] = []
    for slug, reached in (character.build.classes or {}).items():
        doc = srd.lookup("classes", slug)
        gate = subclass_gate_level(doc)
        if gate is not None and reached >= gate:
            options += doc.subclass_identifiers
    if options:
        only = {"subclass": options[0]} if len(options) == 1 else None
        title = "Subclass: choose 1"
        yield Question("subclass", 5, title, "in `subclass`", tuple(options), only)


def _room_question(character: Character, first: str, room: Room, count: int) -> Question | None:
    if room.kind == IMPROVEMENT:
        return None
    title = f"{room.what[0].upper()}{room.what[1:]}: choose {count}"
    order = _order(room)
    where = rooms.where(room)
    if room.kind == "background":
        increases = {"choices": [_increases(first, character.build.background_slug or "")]}
        return Question(room.key, 4, title, where, answer=increases)
    free = _free(character, room)
    suggested, source = _picked(character, first, room, free, count)
    answer: Answer | None = None
    if suggested:
        key = room.kind if room.kind in ("spells", "spellbook") else "choices"
        prefix = "" if room.kind in (BY_NAME, "spells", "spellbook") else f"{room.kind}:"
        answer = {key: [f"{prefix}{name}" for name in suggested]}
    return Question(
        room.key,
        order,
        title,
        where,
        _options(room, free),
        answer,
        source,
        partial=0 < len(suggested) < count,
    )


def _order(room: Room) -> float:
    if room.kind == BY_NAME:
        return 7
    orders = {
        "skill": 8.0,
        "magic-initiate": 8.3,
        "expertise": 8.6,
        "dr": 9.0,
        "lineage-ability": 9.0,
        "affinity": 9.2,
        "land": 9.2,
        "spellbook": 10.2,
        MASTERY: 12.0,
    }
    if room.kind == "spells":
        return 10.0 if "cantrip" in room.what else 10.4
    return orders.get(room.kind, 10.6)


def _free(character: Character, room: Room) -> tuple[str, ...]:
    """The room's options that aren't the character's yet."""
    if room.kind == "spells":
        taken = set(character.spells)
    elif room.kind == "spellbook":
        taken = set(roster.spellbook(character))
    elif room.kind in ("skill", "expertise", MASTERY):
        sheet = roster.derive(character.build)
        held = {
            "skill": sheet.skill_proficiencies,
            "expertise": sheet.skill_expertise,
            MASTERY: sheet.weapon_masteries,
        }
        taken = {str(name) for name in held[room.kind]}
    elif room.kind == BY_NAME:
        taken = set(character.build.selected_choices)
    elif room.kind == "magic-initiate":
        spells = rooms.SpellList(frozenset(roster.castable(character)))
        return spells.offered(room, room.lists, 0, 1).options or ()
    else:
        taken = set(picks.named(character.picks, room.kind))
    return tuple(option for option in room.options or () if option not in taken)


def _options(room: Room, options: tuple[str, ...]) -> tuple[str, ...]:
    """The options where they are few. Spells by level: only here, when they are the question."""
    if room.lists or room.kind in ("spellbook", "tome", "spell-mastery", "signature-spell"):
        levels: dict[int, list[str]] = {}
        for slug in options:
            levels.setdefault(srd.lookup("spells", slug).level, []).append(slug)
        return tuple(
            f"{f'level {level}' if level else 'cantrips'}: {', '.join(names)}"
            for level, names in sorted(levels.items())
        )
    if room.kind == "magic-initiate":
        return ("get_srd_entry on cleric, druid or wizard lists the spells",)
    if not options:
        return ()
    if len(options) <= SHOWN or room.kind in ("skill", MASTERY):
        return (", ".join(options),)
    if room.kind == BY_NAME:
        return ("get_srd_entry on the class lists them",)
    if room.kind == "form":
        return ("find_monsters lists the Beasts",)
    return ()


def _picked(
    character: Character, first: str, room: Room, options: tuple[str, ...], count: int
) -> tuple[list[str], str]:
    """What to suggest for the room, and whose suggestion it is."""
    if room.kind == BY_NAME:
        human = character.build.species_slug == "human" and room.what == "Origin feat"
        return (["skilled"] if human and "skilled" in options else [])[:count], _RECOMMENDED
    if room.kind in ("skill", "expertise"):
        sheet = roster.derive(character.build)
        modifiers = {str(name): number for name, number in sheet.ability_modifiers.items()}
        usual = ("sleight_of_hand", "stealth")
        rogue = room.kind == "expertise" and room.what.endswith("(Rogue)")

        def rank(skill: str) -> tuple[bool, int, str]:
            ability = SKILL_ABILITIES[skill]
            return (not (rogue and skill in usual), -modifiers[ability], skill)

        return sorted(options, key=rank)[:count], _SUGGESTED
    if room.kind in ("spells", "spellbook"):
        recommended = _recommended(room)
        return [slug for slug in recommended if slug in options][:count], _RECOMMENDED
    if room.kind == "lineage-ability":
        modifiers = {str(k): v for k, v in roster.derive(character.build).ability_modifiers.items()}
        ranked = [ability for ability in priority(first) if ability in options]
        return sorted(ranked, key=lambda one: -modifiers[one])[:count], _SUGGESTED
    if room.kind == MASTERY:
        return _weapons(character, first, options)[:count], _SUGGESTED
    return [], _SUGGESTED


# The parts of a class's text about its spells.
_HEADINGS = ("Cantrips", "Spellbook", "Spell Slots", "Prepared Spells")


def _recommended(room: Room) -> list[str]:
    """The spells the class's text recommends. The data has that text for two classes."""
    owner = "wizard" if room.kind == "spellbook" else room.key.rpartition(":")[2]
    feature = {"wizard": "spellcasting", "warlock": "pact-magic"}.get(owner)
    if feature is None:
        return []
    heading = "Cantrips" if "cantrip" in room.what else "Prepared Spells"
    if room.kind == "spellbook":
        heading = "Spellbook"
    parts = re.split(
        rf"^(?=(?:{'|'.join(_HEADINGS)})\b)", srd.text_of("features", feature), flags=re.M
    )
    part = next((part for part in parts if part.startswith(heading)), "")
    said = re.search(r"([^.]+) (?:are|is) recommended", part)
    names = re.split(r",\s*(?:and )?| and ", said[1].strip()) if said else []
    found = []
    for name in names:
        try:
            found.append(srd.find("spells", name))
        except GameError:
            continue
    return found


def _weapons(character: Character, first: str, options: tuple[str, ...]) -> list[str]:
    """The kinds of weapons carried, or those of the first equipment option."""
    carried = list(character.build.equipment)
    if character.kit_due and not carried:
        carried += creation.belongings_named(_kit(character, first)[0])
    kinds = [getattr(srd.lookup("items", slug), "base_weapon", None) for slug in carried]
    return [kind for kind in dict.fromkeys(kinds) if kind in options]


def _kit(character: Character, first: str) -> tuple[list[str], int, list[str]]:
    """Option A of the class and of the background: the items as `equipment` takes them, the
    Gold Pieces, and what the player has to name."""
    sources: list[tuple[srd.Category, str]] = [("classes", first)]
    if character.build.background_slug:
        sources.append(("backgrounds", character.build.background_slug))
    found_items: Counter[str] = Counter()
    named: list[str] = []
    gold = 0
    for category, slug in sources:
        text = unicodedata.normalize("NFKC", srd.starting_equipment(category, slug))
        option = re.search(r"\(A\) (.*?)(?:;|$)", text)
        for entry in re.split(r",\s*(?:and )?", option[1].strip() if option else ""):
            if money := re.fullmatch(r"([\d,]+) ?[Gg][Pp]", entry):
                gold += int(money[1].replace(",", ""))
                continue
            number, rest = "", entry
            if counted := re.match(r"(\d+ )(.*)", entry):
                number, rest = counted[1], counted[2]
            words = [rest, rest.removesuffix("es"), rest.removesuffix("s")]
            for word in words:
                try:
                    slug = creation.belongings_named([word])[0]
                except GameError:
                    continue
                found_items[slug] += int(number or 1)
                break
            else:
                if rest:
                    named.append(entry)
    return _counted(found_items), gold, named


def _counted(items: Counter[str]) -> list[str]:
    """As `equipment` takes them: "4 dagger"."""
    return [f"{count} {slug}" if count > 1 else slug for slug, count in items.items()]


def _kit_question(character: Character, first: str) -> Question:
    items, gold, named = _kit(character, first)
    sources: list[tuple[srd.Category, str]] = [("classes", first)]
    if character.build.background_slug:
        sources.append(("backgrounds", character.build.background_slug))
    options = tuple(
        f"{_title(category, slug)}: {srd.starting_equipment(category, slug)}"
        for category, slug in sources
    )
    higher = _at_higher_levels(sum((character.build.classes or {}).values()))
    extra = [higher] if higher else []
    if held := character.build.equipment:
        # The equipment was given without a word about the gold.
        all_of_it = not Counter(creation.belongings_named(items)) - Counter(held)
        answer = {"gold": gold} if all_of_it else None
        title = "Gold Pieces besides the equipment given"
        return Question("gold", 6, title, "in `gold`", options, answer, extra=tuple(extra))
    if named:
        extra.insert(0, f"Option A leaves these to name: {', '.join(named)}.")
    both = " of both" if len(sources) > 1 else ""
    return Question(
        "kit",
        6,
        f"Starting equipment or gold: option A{both}, or another",
        "in `equipment` and `gold`",
        options,
        {"equipment": items, "gold": gold},
        extra=tuple(extra),
    )


def _at_higher_levels(level: int) -> str:
    """The row of the SRD's table Starting Equipment at Higher Levels."""
    text = srd.text_of("rules", "character-creation-starting-at-higher-levels")
    for low, high, money, magic in re.findall(r"^(\d+)\D(\d+) \| (.+?) \| (.+)$", text, re.M):
        if int(low) <= level <= int(high):
            gift = money.removesuffix("Normal starting equipment").strip()
            gift = gift.removesuffix("plus normal starting equipment").strip()
            gold = f"{gift}; " if gift else ""
            return f"At level {level} the game master may give more: {gold}magic items: {magic}."
    return ""


def _improvement_questions(
    character: Character, first: str, found: list[Room]
) -> Iterator[Question]:
    if not found:
        return
    slots = [(room.options or ("",))[0] for room in found]
    scores = dict(roster.sheet_of(character).ability_scores)
    choices = []
    for slot in slots:
        rise: dict[str, int] = {}
        for ability in priority(first):
            step = min(2 - sum(rise.values()), 20 - scores[ability])
            if step > 0:
                rise[ability] = step
                scores[ability] += step
            if sum(rise.values()) == 2:
                break
        picked = ",".join(f"{ability}+{step}" for ability, step in rise.items())
        choices.append(f"asi:{slot}:{picked}")
    what = f"{found[0].what}: choose {len(slots)}"
    at = f" (class levels {', '.join(slots)})" if len(slots) > 1 else ""
    yield Question(
        IMPROVEMENT, 11, f"{what}{at}", rooms.where(found[0]), answer={"choices": choices}
    )


def _increase_questions(character: Character, first: str) -> Iterator[Question]:
    for choice, names in feats.open_increases(character.build).items():
        ability = next(a for a in priority(first) if a in names)
        yield Question(
            choice,
            11.5,
            f"The score that {choice} raises: choose 1",
            f"in `choices`, as `{choice}:<ability>+1`",
            (", ".join(names),),
            {"choices": [f"{choice}:{ability}+1"]},
        )


# ── all of it suggested ──────────────────────────────────────────────────────


def _applied(character: Character, answer: Answer) -> Character | None:
    """The character with the answer, or ``None`` if the rules wouldn't take it."""
    build = character.build
    engine, own = picks.split(answer.get("choices", []))
    changed: dict[str, Any] = {}
    if "background" in answer:
        changed["background_slug"] = answer["background"]
    if "subclass" in answer:
        changed["subclass_slug"] = answer["subclass"]
    if "equipment" in answer:
        changed["equipment"] = tuple(creation.belongings_named(answer["equipment"]))
    engine = [c for c in dict.fromkeys([*build.selected_choices, *engine])]
    # A score given to a feat takes the place of the choice without it.
    engine = [c for c in engine if not any(more.startswith(f"{c}:") for more in engine)]
    after = character.model_copy(
        update={
            "build": build.model_copy(update={**changed, "selected_choices": tuple(engine)}),
            "picks": [*character.picks, *own],
            "spells": [*character.spells, *answer.get("spells", [])],
            "spellbook": [*character.spellbook, *answer.get("spellbook", [])],
            "kit_due": character.kit_due and "gold" not in answer,
        }
    )
    try:
        wrong = sum(map(len, carrying.leftovers(after, copied=True).values()))
        before = sum(map(len, carrying.leftovers(character, copied=True).values()))
        roster.derive(after.build)
        if wrong > before:
            return None
        return roster.settled(after)
    except (BuildRefusedError, GameError):
        return None


def all_suggested(character: Character) -> tuple[Answer, list[str]]:
    """Every suggestion, each worked out with the ones before it taken, and what has none."""
    answers: Answer = {}
    without: dict[str, str] = {}
    asked = questions(character)
    while True:
        open_ones = [q for q in asked if q.key not in without]
        if not open_ones:
            return answers, list(without.values())
        question = open_ones[0]
        after = _applied(character, question.answer) if question.answer else None
        if after is None:
            without[question.key] = _uncounted(question.title)
            continue
        asked = questions(after)
        if question.partial or any(q.key == question.key for q in asked):
            without[question.key] = f"the rest of {_uncounted(question.title)}"
        character = after
        for key, value in (question.answer or {}).items():
            answers[key] = [*answers.get(key, []), *value] if isinstance(value, list) else value


def _uncounted(title: str) -> str:
    """Without how many: a suggestion taken before can change that number."""
    return title.partition(": choose ")[0]


def after_saving(character: Character, notes: Sequence[str]) -> str:
    """The reply for a character who can play and has more to choose."""
    open_ones = questions(character)
    question, later = open_ones[0], open_ones[1:]
    lines = [*notes, roster.summary(character)]
    if gone := taken_off(character):
        lines.append(f"Taken off the sheet: {gone}.")
    saved = "Saved" if character.dead else "Saved, and can play now"
    lines.append(f"{saved}. Next question for the player: {question.title}, {question.where}.")
    lines += [f"- {option}" for option in question.options]
    if question.answer and _applied(character, question.answer):
        said = [
            ", ".join(f"`{name}`" for name in value)
            if isinstance(value, list) and key != "equipment"
            else f"`{key}`: {json.dumps(value)}"
            for key, value in question.answer.items()
        ]
        if question.key == "kit":
            both = " of both" if len(question.options) > 1 else ""
            lines.append(f"{question.source}: option A{both}.")
        else:
            lines.append(f"{question.source}: {', '.join(said)}")
    lines += question.extra
    if later:
        lines.append(f"Open after that: {'; '.join(q.title for q in later)}.")
    answers, without = all_suggested(character)
    # The equipment isn't written out above, so the ready call is where it is.
    if answers and (later or question.key == "kit"):
        ready = json.dumps({"replaces": character.name, **answers})
        lines.append(f"If the player wants all of it suggested: {ready}")
        if without:
            lines.append(f"Nothing is suggested for: {'; '.join(without)}.")
    lines.append(
        f"add_character with `replaces`: {character.name!r} takes the answer alone: what isn't "
        "named stays."
    )
    return "\n".join(lines)


__all__ = ["Question", "after_saving", "all_suggested", "before_saving", "questions"]
