"""Making a character: the choices checked, the Hit Points rolled, the house rule kept."""

from __future__ import annotations

import random
import re
from collections.abc import Collection
from typing import Literal, NamedTuple

from dnd5e_engine import BuildRefusedError
from dnd5e_engine.rules.character import (
    ABILITY_NAME_BY_CODE,
    AbilityName,
    AbilityScoreMethod,
    hit_die_size,
    subclass_gate_level,
    validate_ability_score_method,
)
from nat20_bridge.encounter import sanitize_name
from nat20_bridge.models import ABILITY_ALIASES, AbilityScoresModel, BuildRequest, slugify

from glitnir_mcp import rulings, srd
from glitnir_mcp.campaign import MAX_LIVING, Campaign, Character, ScoreMethod
from glitnir_mcp.errors import GameError
from glitnir_mcp.inventory import MAX_CARRIED
from glitnir_mcp.levels import MAX_LEVEL, casting_clash, multiclass_gap
from glitnir_mcp.owed import audit, no_room
from glitnir_mcp.rooms import spelled_out, top_spell_level
from glitnir_mcp.roster import derive, settled
from glitnir_mcp.sheets import full_sheet

MAX_CHARACTERS = 20

# Before increases. The highest is the most that increases can reach, too.
_SCORES = range(3, 21)
_CHECKED: dict[ScoreMethod, AbilityScoreMethod] = {
    "standard array": "standard_array",
    "point buy": "point_buy",
}
# SRD 5.2 rolls each score as the highest three of 4d6.
_HIGHEST_ROLL = 18


class Place(NamedTuple):
    """Where a new character goes: its name as it will show, the character it replaces, and
    the campaign's others."""

    name: str
    old: Character | None
    others: list[Character]


def find_place(campaign: Campaign, name: str, replaces: str | None, full: str | None) -> Place:
    """``full`` is why the account can't add a character here, if it can't."""
    if campaign.fight is not None:
        raise GameError("A fight is running. Finish it, or close it with end_fight, first.")
    shown = sanitize_name(name)
    if not slugify(shown):
        raise GameError("Give the character a name with letters in it.")
    old = campaign.character(replaces) if replaces else None
    others = [c for c in campaign.characters if c is not old]
    if any(c.name.casefold() == shown.casefold() for c in others):
        raise GameError(
            f"{shown} is already in this campaign. To correct that character, call "
            "add_character again with `replaces`."
        )
    # Before the account's own limit: what holds for every account is no reason to look at plans.
    if len([c for c in others if not c.dead]) >= MAX_LIVING or len(others) >= MAX_CHARACTERS:
        raise GameError(
            f"Nothing was saved. A campaign holds {MAX_LIVING} living characters and "
            f"{MAX_CHARACTERS} in all, the dead included. Tell the player this. Put the new one "
            "in the place of another, with `replaces`, only if the player asks."
        )
    if full and old is None:
        raise GameError(full)
    return Place(shown, old, others)


def resolve_build(
    *,
    species: str,
    class_levels: dict[str, int],
    ability_scores: AbilityScoresModel,
    subclass: str | None,
    background: str | None,
    equipment: list[str],
    attuned_items: list[str],
    choices: list[str],
) -> BuildRequest:
    """A build with every name turned into the slug the rules data uses."""
    levels = [(srd.find("classes", name), level) for name, level in class_levels.items()]
    classes = dict(levels)
    if len(classes) < len(levels):
        raise GameError("class_levels names a class twice. Give each class once.")
    if sum(classes.values()) > MAX_LEVEL:
        raise GameError(f"A character has {MAX_LEVEL} levels at most, all classes together.")
    build = BuildRequest(
        species_slug=srd.find("species", species),
        classes=classes,
        subclass_slug=srd.find("subclasses", subclass) if subclass else None,
        ability_scores=ability_scores,
        background_slug=srd.find("backgrounds", background) if background else None,
        equipment=tuple(_belongings(equipment)),
        attuned_items=tuple(srd.find_all("items", attuned_items)),
    )
    return build.model_copy(update={"selected_choices": tuple(spelled_out(choices, build))})


# One entry of these is a bundle, and shots aren't counted.
_BUNDLES = frozenset({"arrows", "bolts", "bullets-firearm", "bullets-sling", "needles"})


def _belongings(entries: list[str]) -> list[str]:
    """The items named, also as the starting equipment words them: "8 Javelins"."""
    counts, names = [], []
    for entry in entries:
        number = re.match(r"\s*(\d{1,3})\s*x?\s+(?=\S)", entry)
        counts.append(int(number[1]) if number else 1)
        names.append(entry[number.end() :] if number else entry)
    slugs = [
        slug
        for slug, count in zip(srd.find_all("items", names), counts, strict=True)
        for _ in range(1 if slug in _BUNDLES else count)
    ]
    if len(slugs) > MAX_CARRIED:
        raise GameError(f"A character carries up to {MAX_CARRIED} things.")
    return slugs


def add(
    campaign: Campaign,
    place: Place,
    *,
    build: BuildRequest,
    score_method: ScoreMethod,
    spells: list[str],
    book: list[str],
    own_picks: list[str],
    gold: float | None,
    hit_points: Literal["fixed", "rolled"],
    house_rule: str | None,
    rng: random.Random,
) -> str:
    """Put a new character in the campaign, at full strength, and write it out."""
    shown, old, others = place
    known = srd.find_all("spells", spells)
    written = srd.find_all("spells", book)
    if written and "wizard" not in (build.classes or {}):
        raise GameError("Only a Wizard has a spellbook. Leave it out.")
    if old is not None and not build.equipment:
        build = build.model_copy(
            update={
                "equipment": old.build.equipment,
                "attuned_items": build.attuned_items or old.build.attuned_items,
            }
        )
    _check_scores(build.ability_scores)
    build = _with_hit_points(build, old, hit_points, rng)
    try:
        sheet = derive(build)
    except BuildRefusedError as exc:
        also = " The rules engine can't play this as a house rule either." if house_rule else ""
        raise GameError(f"The rules refuse this character: {exc}.{also}") from exc
    character = settled(
        Character(
            id=old.id if old else _free_id(shown, others),
            name=shown,
            build=build,
            score_method=score_method,
            spells=list(dict.fromkeys(known)),
            spellbook=list(dict.fromkeys(written)),
            picks=own_picks,
            hp=sheet.hp_max,
            spell_slots=dict(sheet.spell_slots),
            pact_slots=dict(sheet.pact_slots),
            hit_dice=dict(sheet.hit_dice),
            stowed=old.stowed if old else [],
            copper=round(gold * 100) if gold is not None else old.copper if old else 0,
            kit_due=gold is None and (old is None or old.kit_due),
        )
    )
    broken = _broken(character, score_method, old)
    if old is not None:
        # What was allowed before went with the old version.
        campaign.rulings = [note for note in campaign.rulings if note.allows != old.id]
    notes = _settle_house_rule(campaign, character, house_rule, broken)
    if clash := casting_clash(list(build.classes or {})):
        notes.append(f"{clash} Tell the player.")
    if gone := _without_subclass(build):
        notes.append(f"{gone} Tell the player.")
    campaign.characters = [character if c is old else c for c in campaign.characters]
    if old is None:
        campaign.characters.append(character)
    return "\n".join([*notes, full_sheet(character)])


def _without_subclass(build: BuildRequest) -> str:
    """Which classes have reached a subclass that the engine has no place for, or ""."""
    if build.subclass_slug is None:
        return ""
    held = srd.lookup("subclasses", build.subclass_slug)
    others = [
        f"{doc.name} {reached}"
        for slug, reached in (build.classes or {}).items()
        if slug != held.class_identifier
        and (gate := subclass_gate_level(doc := srd.lookup("classes", slug))) is not None
        and reached >= gate
    ]
    if not others:
        return ""
    return (
        f"{' and '.join(others)} brings a subclass too, and the rules engine keeps one for each "
        f"character. It plays {held.name} and nothing of the other."
    )


def _free_id(name: str, others: list[Character]) -> str:
    base = f"char:{slugify(name)}"
    taken = {c.id for c in others}
    numbered = (f"{base}-{n}" for n in range(2, MAX_CHARACTERS + 3))
    return base if base not in taken else next(i for i in numbered if i not in taken)


# ── ability scores ───────────────────────────────────────────────────────────


def _check_scores(scores: AbilityScoresModel) -> None:
    given = {name.rstrip("_") for name in scores.model_fields_set}
    if missing := [code for code in ABILITY_ALIASES if code not in given]:
        raise GameError(f"Give all six ability scores. Missing: {', '.join(missing)}.")
    wrong = [
        f"{code} {score}"
        for code, score in scores.model_dump(by_alias=True).items()
        if score not in _SCORES
    ]
    if wrong:
        raise GameError(
            f"An ability score is {_SCORES[0]} to {_SCORES[-1]} before increases, also with a "
            f"house rule. Not {', '.join(wrong)}."
        )


def _method_broken(build: BuildRequest, method: ScoreMethod) -> str:
    """Why the scores can't have come from the method, or ""."""
    given = build.ability_scores.model_dump(by_alias=True)
    scores: dict[AbilityName, int] = {
        name: given[code] for code, name in ABILITY_NAME_BY_CODE.items()
    }
    if method == "house rule":
        return "ability scores by a method of the table's own"
    if method == "rolled":
        high = [str(score) for score in scores.values() if score > _HIGHEST_ROLL]
        return f"rolled scores above {_HIGHEST_ROLL}: {', '.join(high)}" if high else ""
    try:
        validate_ability_score_method(scores, _CHECKED[method])
    except BuildRefusedError as exc:
        return f"ability scores that don't fit ({str(exc).replace('_', ' ')})"
    return ""


# ── what breaks the rules, and the house rule that allows it ─────────────────


def _broken(
    character: Character, score_method: ScoreMethod, old: Character | None
) -> list[tuple[str, str]]:
    """What the build does that the rules don't allow, each with what they do allow."""
    classes = character.build.classes or {}
    found = []
    if method := _method_broken(character.build, score_method):
        found.append((method, "Say in `score_method` how the scores were made, before increases."))
    if len(classes) > 1 and (gap := multiclass_gap(character, classes)):
        found.append((f"more than one class, though {gap}", ""))
    left = audit(character).left
    if old is not None and "spellbook" in left:
        # SRD 5.2 lets a Wizard copy the spells they find into the book.
        left["spellbook"] = _not_to_copy(left["spellbook"], classes["wizard"])
    left = {kind: names for kind, names in left.items() if names}
    if left:
        fact, room = no_room(character, left)
        found.append((fact, room))
    return found


def _not_to_copy(spells: Collection[str], reached: int) -> list[str]:
    top = top_spell_level("wizard", reached)
    docs = [srd.lookup("spells", spell) for spell in spells]
    return [doc.slug for doc in docs if not 1 <= doc.level <= top or "wizard" not in doc.classes]


def _settle_house_rule(
    campaign: Campaign, character: Character, rule: str | None, broken: list[tuple[str, str]]
) -> list[str]:
    """Refuse what breaks the rules, or keep the house rule that allows it on the
    character and in the campaign's log. Returns what to tell."""
    facts = "; ".join(fact for fact, _ in broken)
    if broken and not rule:
        room = " ".join(text for _, text in broken if text)
        raise GameError(
            f"The rules don't allow this for {character.name}: {facts}. {room} Nothing was "
            "changed. Only if the table wants it as a house rule, say the rule in `house_rule`."
        )
    if not rule:
        return []
    if not broken:
        return ["The rules allow this character, so no house rule was needed or kept."]
    text = rulings.in_a_sentence(rule)
    character.house_rule = text
    if character.score_method and _method_broken(character.build, character.score_method):
        character.score_method = "house rule"
    return [rulings.allow(campaign, character, text, facts)]


# ── Hit Points ───────────────────────────────────────────────────────────────


def _with_hit_points(
    build: BuildRequest,
    old: Character | None,
    mode: Literal["fixed", "rolled"],
    rng: random.Random,
) -> BuildRequest:
    """The build with a Hit Point Die result for each level after the first, if they
    are rolled. A result once rolled stays, also through a correction."""
    before: dict[str, list[int]] = {}
    if old is not None and old.build.hp_mode == "rolled":
        if list((old.build.classes or {}).items()) == list((build.classes or {}).items()):
            mode = "rolled"
        before = old.build.hp_rolls or {}
    if mode == "fixed" or sum((build.classes or {}).values()) == 1:
        return build
    rolls = {}
    for place, (slug, reached) in enumerate((build.classes or {}).items()):
        needed = reached if place else reached - 1
        kept = before.get(slug, [])[:needed]
        die = hit_die_size(srd.lookup("classes", slug).hit_die)
        rolls[slug] = [*kept, *(rng.randint(1, die) for _ in range(needed - len(kept)))]
    return build.model_copy(update={"hp_mode": "rolled", "hp_rolls": rolls})


__all__ = ["MAX_CHARACTERS", "MAX_LIVING", "Place", "add", "find_place", "resolve_build"]
