"""Making a character: the choices checked, the Hit Points rolled, the house rule kept."""

from __future__ import annotations

import random
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Literal, NamedTuple

from dnd5e_engine import BuildRefusedError, DerivedSheet
from dnd5e_engine.rest import FEATURE_USE_COUNTER_PREFIX, ITEM_USE_COUNTER_PREFIX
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

from glitnir_mcp import carrying, gear, picks, rulings, srd
from glitnir_mcp.abilities import placed_for, primary_abilities
from glitnir_mcp.campaign import MAX_LIVING, Campaign, Character, Npc, ScoreMethod, free_id, meant
from glitnir_mcp.errors import GameError
from glitnir_mcp.inventory import MAX_CARRIED
from glitnir_mcp.levels import MAX_LEVEL, carry_over, casting_clash, multiclass_gap
from glitnir_mcp.owed import no_room
from glitnir_mcp.prose import coins
from glitnir_mcp.rooms import spelled_out
from glitnir_mcp.roster import counted, derive, settled, sheet_of, why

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
    """Where a character goes: its name as it will show, the one it corrects, the campaign's
    others, the NPC who becomes it, and the one whose place another person takes."""

    name: str
    old: Character | None
    others: list[Character]
    joining: Npc | None = None
    former: Character | None = None


def find_place(
    campaign: Campaign,
    name: str | None,
    new_name: str | None,
    replaces: str | None,
    full: str | None,
) -> Place:
    """``full`` is why the account can't add a character here, if it can't. Without a name,
    the one replaced keeps theirs, and a new one has none yet: the name is asked for last.
    Another ``name`` than that of the hero replaced is another person, a part of it, such as
    the first name, is the same one, and a ``new_name`` is the same one renamed."""
    if campaign.fight is not None:
        raise GameError("A fight is running. Finish it, or close it with end_fight, first.")
    replaced = campaign.someone(replaces) if replaces else None
    if new_name is not None:
        name = _renamed(replaced, name, new_name)
    elif replaced is not None:
        name = _kept_name(replaced, name)
    shown = "" if name is None else sanitize_name(name)
    if name is not None and not slugify(shown):
        raise GameError("Give the character a name with letters in it.")
    hero = replaced if isinstance(replaced, Character) else None
    another = hero is not None and new_name is None and not _same_name(shown, hero.name)
    old, former = (None, hero) if another else (hero, None)
    joining = _joining(campaign, replaced, replaces or "")
    if shown and (npc := campaign.npc(shown)) is not None and npc is not joining:
        raise GameError(
            f"{npc.name} is an NPC of this campaign. If they join the party, call add_character "
            f"again with replaces: {npc.name!r}. Otherwise choose another name."
        )
    others = [c for c in campaign.characters if c is not hero]
    if shown and any(_same_name(c.name, shown) for c in others):
        raise GameError(
            f"{shown} is already in this campaign. To correct that character, call "
            "add_character again with `replaces`."
        )
    # Before the account's own limit: what holds for every account is no reason to look at plans.
    stays_dead = old is not None and old.dead
    living = len([c for c in others if not c.dead])
    if (living >= MAX_LIVING and not stays_dead) or len(others) >= MAX_CHARACTERS:
        raise GameError(
            f"Nothing was saved. A campaign holds {MAX_LIVING} living characters and "
            f"{MAX_CHARACTERS} in all, the dead included. Tell the player this. Put the new one "
            "in the place of another, with `replaces`, only if the player asks."
        )
    if full and hero is None:
        raise GameError(full)
    return Place(shown, old, others, joining, former)


def _joining(campaign: Campaign, replaced: Character | Npc | None, called: str) -> Npc | None:
    """The one replaced where that is an NPC, who becomes a player's character."""
    if not isinstance(replaced, Npc):
        return None
    if campaign.npc(called) is None:
        raise GameError(
            f"To make {replaced.name} a player's character, give the full name in `replaces`: the "
            "NPC with their notes is gone then."
        )
    if replaced.dead:
        raise GameError(
            f"{replaced.name} is dead. Bring them back first, with make_ruling and kind revive."
        )
    return replaced


def _same_name(one: str, other: str) -> bool:
    return srd.key(one) == srd.key(other)


def _kept_name(replaced: Character | Npc, name: str | None) -> str:
    """The name of the one replaced where ``name`` says none, or only a part of a hero's."""
    if name is None:
        return replaced.name
    whole = _same_name(sanitize_name(name), replaced.name)
    if isinstance(replaced, Npc) or whole or meant(name, [replaced]) is None:
        return name
    return replaced.name


def _renamed(replaced: Character | Npc | None, name: str | None, new_name: str) -> str:
    """The new name of the one replaced, unless ``name`` asks for something else."""
    if replaced is None:
        raise GameError(
            "`new_name` renames the character named in `replaces`. The name of a new character "
            "goes in `name`."
        )
    if (
        name is not None
        and not _same_name(sanitize_name(name), sanitize_name(new_name))
        and meant(name, [replaced]) is None
    ):
        raise GameError(
            f"`new_name` renames {replaced.name}, and `name` puts another person in their place. "
            "Give one of the two."
        )
    return new_name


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
    held: Sequence[str] = (),
) -> BuildRequest:
    """A build with every name turned into the slug the rules data uses. ``held`` are the
    choices made before, which decide what a short name of an option means."""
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
        equipment=tuple(belongings_named(equipment)),
        attuned_items=tuple(srd.find_all("items", attuned_items)),
    )
    before = build.model_copy(update={"selected_choices": tuple(held)})
    return build.model_copy(update={"selected_choices": tuple(spelled_out(choices, before))})


# One entry of these is a bundle, and shots aren't counted.
_BUNDLES = frozenset({"arrows", "bolts", "bullets-firearm", "bullets-sling", "needles"})


def belongings_named(entries: list[str]) -> list[str]:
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


def kept_subclass(old: Character, class_levels: dict[str, int]) -> str | None:
    """The subclass of before, where the new class levels still have it."""
    slug = old.build.subclass_slug
    if slug is None:
        return None
    named = {srd.find("classes", name): level for name, level in class_levels.items()}
    owner = srd.lookup("subclasses", slug)
    if owner is None:
        return slug
    gate = subclass_gate_level(srd.lookup("classes", owner.class_identifier))
    return slug if named.get(owner.class_identifier, 0) >= (gate or 1) else None


def add(
    campaign: Campaign,
    place: Place,
    *,
    build: BuildRequest,
    score_method: ScoreMethod | None,
    spells: list[str],
    book: list[str],
    own_picks: list[str],
    drop: list[str],
    gold: float | None,
    hit_points: Literal["fixed", "rolled"],
    house_rule: str | None,
    rng: random.Random,
) -> tuple[Character, list[str]]:
    """Put a new character in the campaign, or the corrected one in the place of the old.
    Returns it, and what to tell about the change."""
    shown, old, others, joining, former = place
    before = old or former
    known = srd.find_all("spells", spells)
    written = srd.find_all("spells", book)
    if written and "wizard" not in (build.classes or {}):
        raise GameError("Only a Wizard has a spellbook. Leave it out.")
    _check_scores(build.ability_scores)
    build, owned = _with_belongings(build, place, gold)
    build = _with_hit_points(build, old, hit_points, rng)
    given = carrying.Held(build.selected_choices, tuple(own_picks), tuple(known), tuple(written))
    rule_stays = old is not None and bool(old.house_rule) and _same_footing(old.build, build)
    carried = _carried(old, build, given, drop, rule_stays)
    build = build.model_copy(update={"selected_choices": carried.held.choices})
    sheet = _derived(build, house_rule)
    spells_given = known or written or picks.spells(own_picks)
    character = settled(
        Character(
            id=old.id
            if old is not None and _same_name(old.name, shown)
            else free_id("char", shown, (c.id for c in others)),
            name=shown,
            build=build,
            score_method=score_method,
            spells=list(carried.held.spells),
            spellbook=list(carried.held.book),
            picks=list(carried.held.own),
            hp=sheet.hp_max,
            spell_slots=dict(sheet.spell_slots),
            pact_slots=dict(sheet.pact_slots),
            hit_dice=dict(sheet.hit_dice),
            counters=owned.charges,
            stowed=owned.stowed,
            copper=owned.copper,
            kit_due=owned.kit_due,
            taken_off=[] if old is None or spells_given else old.taken_off,
        )
    )
    if before is not None:
        # What was allowed before went with the old version.
        campaign.rulings = [note for note in campaign.rulings if note.allows != before.id]
    notes = _ruled(campaign, character, old, score_method, house_rule, rule_stays)
    if carried.crowded:
        causes, among = carried.crowded
        raise GameError(
            f"No room for {', '.join(causes)} beside {', '.join(among)}. Which one goes is the "
            "player's choice, named in `drop`. Nothing was changed."
        )
    notes += _what_went(carried, given, character)
    notes += _from_before(character, old, joining, sheet)
    notes += _warnings(build)
    if former is not None:
        notes = [
            f"{shown} takes the place of {former.name} as another person, fresh and whole. None "
            f"of {former.name}'s choices, wounds, spent slots or attunements carries over.",
            *owned.notes,
            *notes,
        ]
    campaign.characters = [character if c is before else c for c in campaign.characters]
    if before is None:
        campaign.characters.append(character)
    if joining is not None:
        campaign.npcs = [npc for npc in campaign.npcs if npc is not joining]
        gone = " The secrets kept of them are deleted." if joining.secrets else ""
        notes.insert(0, f"{joining.name} joins the party and is no longer an NPC.{gone}")
    return character, notes


def _derived(build: BuildRequest, house_rule: str | None) -> DerivedSheet:
    try:
        return derive(build)
    except BuildRefusedError as exc:
        also = " The rules engine can't play this as a house rule either." if house_rule else ""
        raise GameError(f"The rules refuse this character: {why(exc)}.{also}") from exc


def _from_before(
    character: Character, old: Character | None, joining: Npc | None, sheet: DerivedSheet
) -> list[str]:
    """What stays as it was on the character who is corrected, or the NPC who joins."""
    notes = []
    if old is not None:
        if character.name != old.name:
            notes.append(f"{old.name} is now called {character.name}, and is the same person.")
        if old.dead:
            notes.append(
                f"{character.name} is still dead: a correction doesn't bring anybody back. If "
                "something in the story does, use make_ruling with kind revive."
            )
        if moved := _scores_to_place_anew(old, character):
            notes.append(moved)
        if less := _less_than_before(old, character, sheet):
            notes.append(less)
        _keep_wounds(character, old, sheet)
        if old.dead:
            character.dead, character.hp = True, 0
    if joining is not None and joining.wounds:
        lost = min(joining.wounds, sheet.hp_max - 1)
        character.hp = sheet.hp_max - lost
        notes.append(f"{character.name} keeps their wounds: {lost} Hit Points lost.")
    return notes


def _charges(owner: Character, kept: Sequence[str]) -> dict[str, dict[str, int]]:
    """The charges spent of the items ``kept``: they are the item's own."""
    return {
        key: dict(count)
        for key, count in owner.counters.items()
        if key.startswith(ITEM_USE_COUNTER_PREFIX)
        and key.removeprefix(ITEM_USE_COUNTER_PREFIX) in kept
    }


def _warnings(build: BuildRequest) -> list[str]:
    """What the player should know about a build with several classes."""
    found = (casting_clash(list(build.classes or {})), _without_subclass(build))
    return [f"{said} Tell the player." for said in found if said]


def _same_footing(old: BuildRequest, new: BuildRequest) -> bool:
    """Whether what a house rule was made for is still there."""
    return (old.classes, old.subclass_slug, old.species_slug, old.background_slug) == (
        new.classes,
        new.subclass_slug,
        new.species_slug,
        new.background_slug,
    )


def _carried(
    old: Character | None,
    build: BuildRequest,
    given: carrying.Held,
    drop: list[str],
    rule_stays: bool,
) -> carrying.Carried:
    if old is None:
        return carrying.Carried(given)
    held = carrying.Held.of(old)
    if drop:
        held = carrying.take_off(held, drop, old.name)
    gone: list[str] = []
    if old.build.subclass_slug and build.subclass_slug is None:
        gone.append(f"the subclass {old.build.subclass_slug}")
    if "wizard" not in (build.classes or {}) and held.book:
        gone.append("the spellbook")
        held = replace(held, book=())
    allowed = carrying.old_leftovers(old) if rule_stays else set()
    carried = carrying.carry(build, given, held, allowed=allowed)
    return replace(carried, gone=(*gone, *carried.gone))


def _what_went(carried: carrying.Carried, given: carrying.Held, character: Character) -> list[str]:
    notes = []
    anyway = [spell for spell in carried.held.spells if spell not in character.spells]
    sheet = derive(character.build)
    there = {*sheet.feats, *(f"skill:{skill}" for skill in sheet.skill_proficiencies)}
    given_now = [one for one in carried.gone if one in there]
    gone = [one for one in carried.gone if one not in there]
    if given_now:
        notes.append(
            f"Now on the sheet without being chosen, so no place is used: {', '.join(given_now)}."
        )
    if gone:
        staying = [one for one in carried.stays if one not in anyway]
        stays = f" Stays: {', '.join(staying)}." if staying else ""
        notes.append(f"No longer fits, and was taken off: {', '.join(gone)}.{stays}")
    # A feat given again with its score isn't another choice.
    replaced = [
        one for one in carried.replaced if not any(n.startswith(f"{one}:") for n in given.choices)
    ]
    if replaced:
        notes.append(f"Replaced by what was just chosen: {', '.join(replaced)}.")
    if anyway:
        notes.append(
            f"Always prepared without being chosen, so no place is used: {', '.join(anyway)}."
        )
    return notes


def _less_than_before(old: Character, character: Character, after: DerivedSheet) -> str:
    """Which ability scores fell, and which skills and feats went that weren't picks, such as those
    of the background before. The picks that went are named already."""
    try:
        before = sheet_of(old)
    except GameError:
        return ""
    said = []
    if old.build.ability_scores == character.build.ability_scores:
        was, now = before.ability_scores, after.ability_scores
        said = [
            f"{name.title()} from {getattr(was, name)} to {getattr(now, name)}"
            for name in ABILITY_NAME_BY_CODE.values()
            if getattr(now, name) < getattr(was, name)
        ]
    text = [f"Lower than before: {', '.join(said)}."] if said else []
    chosen = old.build.selected_choices
    feats = {part for choice in chosen for part in choice.split(":")}
    lost = [
        *(
            str(skill).replace("_", " ")
            for skill in sorted(before.skill_proficiencies)
            if skill not in after.skill_proficiencies and f"skill:{skill}" not in chosen
        ),
        *(feat for feat in before.feats if feat not in after.feats and feat not in feats),
    ]
    if lost:
        text.append(f"Gone with what gave them: {', '.join(lost)}.")
    return " ".join(text)


def _scores_to_place_anew(old: Character, character: Character) -> str:
    """What to say when the class changed and the scores stayed where the old one wanted them."""
    was = next(iter(old.build.classes or {}))
    now = next(iter(character.build.classes or {}))
    if was == now or old.build.ability_scores != character.build.ability_scores:
        return ""
    scores = character.build.ability_scores.model_dump(by_alias=True)
    primary = primary_abilities(now)
    codes = {str(name): code for code, name in ABILITY_NAME_BY_CODE.items()}
    low = [name for name in primary if scores[codes[name]] < max(scores.values())]
    if not low:
        return ""
    anew = placed_for(now, scores.values())
    placed = ", ".join(f"{code} {score}" for code, score in anew.items())
    return (
        f"The scores were placed for a {srd.lookup('classes', was).name}. A "
        f"{srd.lookup('classes', now).name} lives by {low[0].title()}, which is "
        f"{scores[codes[low[0]]]}. They could be placed anew, such as {placed}."
    )


def _keep_wounds(character: Character, old: Character, after: DerivedSheet) -> None:
    """Wounds, spent slots and uses stay through a correction. With other class levels, the
    character is at full strength. The charges of an item are the item's own and stay."""
    character.counters = _charges(old, [*character.build.equipment, *character.stowed])
    if old.build.classes != character.build.classes:
        return
    try:
        before = sheet_of(old)
    except GameError:
        before = after
    character.hp = old.hp
    character.hit_dice = dict(old.hit_dice)
    character.spell_slots = dict(old.spell_slots)
    character.pact_slots = dict(old.pact_slots)
    carry_over(character, before, after)
    character.hp = min(after.hp_max, max(character.hp, 1 if old.hp else 0))
    for left, total in (
        (character.hit_dice, after.hit_dice),
        (character.spell_slots, after.spell_slots),
    ):
        for size in left:
            left[size] = max(0, min(left[size], total[size]))
    character.counters |= {
        key: dict(count)
        for key, count in old.counters.items()
        if not key.startswith((ITEM_USE_COUNTER_PREFIX, FEATURE_USE_COUNTER_PREFIX))
        or key.removeprefix(FEATURE_USE_COUNTER_PREFIX) in after.features
    }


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


@dataclass(frozen=True)
class Belongings:
    """What a character owns besides the equipment of the build."""

    stowed: list[str]
    copper: int
    # Whether the starting equipment or gold is still to come.
    kit_due: bool
    # The charges spent of items handed down.
    charges: dict[str, dict[str, int]] = field(default_factory=dict)
    # What to tell about things and money handed down.
    notes: tuple[str, ...] = ()


def _with_belongings(
    build: BuildRequest, place: Place, gold: float | None
) -> tuple[BuildRequest, Belongings]:
    """The build with the equipment there is from before, unless it was given, and the rest of
    what the character owns."""
    if place.joining is not None:
        build, owned = _of_an_npc(build, place.joining)
    elif place.former is not None:
        build, owned = _handed_down(build, place.former, place.name, money=gold is None)
    elif (old := place.old) is not None:
        carries = build.equipment or old.build.equipment
        attuned = build.attuned_items or _still_attuned(old, build.equipment)
        build = build.model_copy(update={"equipment": carries, "attuned_items": attuned})
        owned = Belongings(old.stowed, old.copper, old.kit_due)
    else:
        owned = Belongings([], 0, kit_due=True)
    if gold is not None:
        owned = replace(owned, copper=round(gold * 100), kit_due=False)
    return build, owned


def _of_an_npc(build: BuildRequest, npc: Npc) -> tuple[BuildRequest, Belongings]:
    stowed: list[str] = []
    if not build.equipment:
        build, stowed = _packed(build, npc)
    return build, Belongings(stowed, npc.copper, not (npc.belongings or npc.copper))


def _handed_down(
    build: BuildRequest, former: Character, name: str, *, money: bool
) -> tuple[BuildRequest, Belongings]:
    """What another person has from the one whose place they take. Armor and Shields they aren't
    trained with go in the pack: worn, they would stop them from casting."""
    things = [*former.build.equipment, *former.stowed]
    kit_due = former.kit_due or not (things or former.copper)
    stowed, untrained, charges = [], [], {}
    if build.equipment:
        things = []
    else:
        build = build.model_copy(update={"equipment": former.build.equipment})
        untrained = _untrained(build)
        worn = tuple(slug for slug in build.equipment if slug not in untrained)
        build = build.model_copy(update={"equipment": worn})
        stowed = [*former.stowed, *untrained]
        charges = _charges(former, things)
    left = [counted(things)] if things else []
    if money and former.copper:
        left.append(coins(former.copper))
    notes = [f"{name} has what {former.name} left: {' and '.join(left)}."] if left else []
    if untrained:
        notes.append(f"In the pack, as {name} isn't trained with it: {counted(untrained)}.")
    return build, Belongings(stowed, former.copper, kit_due, charges, tuple(notes))


def _untrained(build: BuildRequest) -> list[str]:
    """The armor and Shields of the build that its wearer isn't trained with."""
    try:
        training = derive(build).armor_training
    except BuildRefusedError:
        return []  # The build is refused as a whole, with its reason, once it is complete.
    return [slug for slug in build.equipment if gear.without_training(slug, training)]


def _packed(build: BuildRequest, npc: Npc) -> tuple[BuildRequest, list[str]]:
    """An NPC wears what the stat block says, so the armor they own goes into the pack."""
    stowed = [slug for slug in npc.belongings if _is_armor(slug)]
    carried = tuple(slug for slug in npc.belongings if not _is_armor(slug))
    return build.model_copy(update={"equipment": carried}), stowed


def _still_attuned(old: Character, equipment: Sequence[str]) -> tuple[str, ...]:
    """What the character stays attuned to when the ``equipment`` is said anew, if it is."""
    if not equipment:
        return old.build.attuned_items
    return tuple(
        slug
        for slug in old.build.attuned_items
        if slug in equipment
        and (entry := srd.lookup("items", slug)) is not None
        and entry.requires_attunement
    )


def _is_armor(slug: str) -> bool:
    entry = srd.lookup("items", slug)
    return entry is not None and entry.item_kind == "armor"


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
    character: Character,
    score_method: ScoreMethod | None,
    old: Character | None,
    *,
    but: Character | None = None,
) -> list[tuple[str, str]]:
    """What the build does that the rules don't allow, each with what they do allow. What
    ``but``, the character as saved, was already allowed isn't counted."""
    classes = character.build.classes or {}
    found = []
    if score_method and (method := _method_broken(character.build, score_method)):
        same = but is not None and (but.build.ability_scores, but.score_method) == (
            character.build.ability_scores,
            score_method,
        )
        if not same:
            found.append(
                (method, "Say in `score_method` how the scores were made, before increases.")
            )
    gap = multiclass_gap(character, classes) if len(classes) > 1 else ""
    if gap and (but is None or not multiclass_gap(but, classes)):
        found.append((f"more than one class, though {gap}", ""))
    left = carrying.leftovers(character, copied=old is not None)
    if but is not None:
        allowed = carrying.old_leftovers(but)
        left = {
            kind: [name for name in names if (kind, name) not in allowed]
            for kind, names in left.items()
        }
        left = {kind: names for kind, names in left.items() if names}
    if left:
        fact, room = no_room(character, left)
        found.append((fact, room))
    return found


def _ruled(
    campaign: Campaign,
    character: Character,
    old: Character | None,
    score_method: ScoreMethod | None,
    house_rule: str | None,
    rule_stays: bool,
) -> list[str]:
    """Refuse what breaks the rules, or keep the house rule that allows it: the one given
    now, or the one the character had, for what it allowed before."""
    kept = old.house_rule if old is not None and rule_stays and not house_rule else None
    broken = _broken(character, score_method, old, but=old if kept else None)
    if kept and not broken:
        broken, house_rule = _broken(character, score_method, old), kept
    if kept and house_rule and not broken:
        return ["The house rule isn't needed any more and was taken off."]
    notes = _settle_house_rule(campaign, character, house_rule, broken)
    if old is not None and old.house_rule and not character.house_rule and not notes:
        notes = [f"The house rule went with what it was made for: {old.house_rule}"]
    return notes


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
    are rolled. A character once rolled stays so through every correction, and each result
    stays with its class level."""
    before: dict[str, list[int]] = {}
    if old is not None and old.build.hp_mode == "rolled":
        mode, before = "rolled", old.build.hp_rolls or {}
    if mode == "fixed" or sum((build.classes or {}).values()) == 1:
        return build
    rolls = {}
    for place, (slug, reached) in enumerate((build.classes or {}).items()):
        needed = reached if place else reached - 1
        kept = before.get(slug, [])[:needed]
        die = hit_die_size(srd.lookup("classes", slug).hit_die)
        rolls[slug] = [*kept, *(rng.randint(1, die) for _ in range(needed - len(kept)))]
    return build.model_copy(update={"hp_mode": "rolled", "hp_rolls": rolls})


__all__ = [
    "MAX_CHARACTERS",
    "MAX_LIVING",
    "Place",
    "add",
    "belongings_named",
    "find_place",
    "kept_subclass",
    "resolve_build",
]
