"""The monsters of a campaign: the SRD's, and the ones made up for its story.

A made-up monster is stored as the SRD stat block it starts from and what it
changes. ``build`` turns those into a stat block like the ones the dataset
ships, so the engine plays both alike.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from functools import lru_cache
from typing import TYPE_CHECKING, Annotated, Any, Literal

from dnd5e_engine.events import ConditionType
from dnd5e_engine.rules.skills import SKILL_ABILITIES
from dnd5e_srd_data import CreatureType
from dnd5e_srd_data.schema.monster import Monster, MonsterAction
from pydantic import BaseModel, Field

from glitnir_mcp import srd
from glitnir_mcp.errors import GameError
from glitnir_mcp.items import abilities, damage_type
from glitnir_mcp.prose import signed

if TYPE_CHECKING:
    from glitnir_mcp.campaign import Campaign

Ability = Literal["strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma"]
Trait = Literal["legendary resistance", "magic resistance", "pack tactics", "undead fortitude"]
Shape = Literal["one creature", "cone", "cube", "line", "emanation", "sphere"]

MAX_MONSTERS = 100
# With room to spare for the number and the mark a name gets in a fight.
MAX_NAME = 60
# About as far as the strongest SRD stat blocks go.
MAX_HIT_POINTS = 700
MAX_ATTACKS = 6
MAX_ATTACK_DICE = 10
MAX_TURN_DICE = 24
MAX_EFFECT_DICE = 26
MAX_RESISTANCES = 8
MAX_IMMUNITIES = 4
MAX_DAMAGE_PARTS = 3

# The length counts here and not only in ``_damage``: a refused call answers with
# a line for each wrong entry, and a list of a million of them held up the server.
DamageParts = Annotated[
    list[Annotated[str, Field(max_length=40)]], Field(min_length=1, max_length=MAX_DAMAGE_PARTS)
]

_DAMAGE = re.compile(r"(\d{1,2})d(4|6|8|10|12)[\s:]+([a-z]+)")
# The engine reads a Multiattack's attacks out of its sentence, where these two
# words and punctuation have a meaning of their own.
_ACT_NAME = re.compile(
    r"(?!.*\b(?:or|combination)\b)[^\W\d_](?:[^\W\d_]|['\u2019 -])*", re.IGNORECASE
)
# The one number that stat blocks write out instead of deriving it.
_SPELL_ATTACK = re.compile(r"[+-]\d+(?= to hit with spell attack)")
_COUNTS = ("no", "one", "two", "three", "four", "five", "six")
_MULTIATTACK = "multiattack"
# An SRD monster with each trait, to copy it from.
_BEARERS: dict[str, str] = {
    "legendary resistance": "aboleth",
    "magic resistance": "archmage",
    "pack tactics": "wolf",
    "undead fortitude": "zombie",
    "regeneration": "troll",
}
_DAMAGE_LISTS = ("damage_vulnerabilities", "damage_resistances", "damage_immunities")
_TEMPLATES = {"one creature": "", "emanation": "radius"}
_LOOKS = {"slug", "name", "description", "based_on", "creature_type"}


class Attack(BaseModel, frozen=True):
    """One attack of a monster. Its to-hit and damage modifier follow from the
    ability and the stat block."""

    name: Annotated[str, Field(max_length=40)]
    damage: Annotated[
        DamageParts,
        Field(
            description="Dice and type, one entry for each type: 2d6 slashing, 1d6 fire. The "
            "ability modifier is added to the first for you."
        ),
    ]
    ability: Annotated[
        Ability | None,
        Field(description="Strength if left out, or Dexterity for a ranged attack."),
    ] = None
    reach_ft: Annotated[int, Field(description="Of a melee attack.", ge=5, le=30)] = 5
    range_ft: Annotated[
        int | None, Field(description="Makes it a ranged attack.", ge=10, le=600)
    ] = None
    times: Annotated[
        int,
        Field(
            description="How often each turn. Beside attacks of the other kind, melee or ranged, "
            "it only adds to the total.",
            ge=1,
            le=MAX_ATTACKS,
        ),
    ] = 1


class SaveEffect(BaseModel, frozen=True):
    """A saving throw effect that deals damage: a breath weapon, a burst."""

    name: Annotated[str, Field(max_length=40)]
    save: Annotated[Ability, Field(description="The saving throw its targets make.")]
    damage: Annotated[DamageParts, Field(description="Such as 8d6 fire.")]
    half_on_save: Annotated[bool, Field(description="Else a success takes none.")] = True
    shape: Annotated[
        Shape,
        Field(
            description="A cone, cube, line or emanation starts at the monster, a sphere at a "
            "creature in range."
        ),
    ]
    size_ft: Annotated[
        int | None,
        Field(description="Length of a cone, cube or line, or the radius.", ge=5, le=120),
    ] = None
    range_ft: Annotated[
        int | None, Field(description="For one creature or a sphere.", ge=5, le=300)
    ] = None
    dc_ability: Annotated[Ability, Field(description="The monster's ability behind the DC.")] = (
        "constitution"
    )
    recharge: Annotated[
        Literal[4, 5, 6],
        Field(description="Once used, it is back on a d6 roll of this or more each turn."),
    ] = 5


class CustomMonster(BaseModel, frozen=True):
    """What makes up a monster of the campaign's own. What is ``None`` stays as
    the SRD stat block has it."""

    slug: str
    name: str
    description: str
    based_on: str
    creature_type: CreatureType | None = None
    hit_points: int | None = None
    armor_class: int | None = None
    speeds: dict[Literal["walk", "fly"], int] = {}
    ability_scores: dict[str, int] = {}
    saving_throws: tuple[Ability, ...] | None = None
    damage_vulnerabilities: tuple[str, ...] | None = None
    damage_resistances: tuple[str, ...] | None = None
    damage_immunities: tuple[str, ...] | None = None
    condition_immunities: tuple[ConditionType, ...] | None = None
    traits: tuple[Trait, ...] = ()
    regeneration: int | None = None
    attacks: tuple[Attack, ...] | None = None
    save_effects: tuple[SaveEffect, ...] | None = None
    # Slugs of the base's traits and actions it doesn't have.
    without: tuple[str, ...] = ()


# ── making one ───────────────────────────────────────────────────────────────


def design(**choices: Any) -> CustomMonster:
    """The choices for a new monster, checked and with every name resolved."""
    shown = srd.clean_name(choices["name"])
    slug = srd.key(shown).replace(" ", "-")
    if not any(map(str.isalnum, slug)):  # accents alone are no name
        raise GameError("Give the monster a name with letters in it.")
    if srd.has("monsters", shown):
        raise GameError(
            f"{shown} is an SRD monster already. Use it as it is, or give yours another name."
        )
    base = srd.find("monsters", choices["based_on"])
    if srd.is_own("monsters", base):
        raise GameError(
            f"{base} is homebrew itself. Name the SRD monster it should start from as `based_on`."
        )
    block = srd.lookup("monsters", base)
    lists = {
        name: None if choices[name] is None else _unique(map(damage_type, choices[name]))
        for name in _DAMAGE_LISTS
    }
    monster = CustomMonster(
        **choices
        | lists
        | {
            "slug": slug,
            "name": shown,
            "description": srd.clean_name(choices["description"], 1000),
            "based_on": base,
            "ability_scores": abilities(choices["ability_scores"]),
            "attacks": _named(choices["attacks"]),
            "save_effects": _named(choices["save_effects"]),
            "without": _unique(_given_up(name, block) for name in choices["without"]),
        }
    )
    _check(monster, block)
    build(monster)
    return monster


def _unique(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))


def _named[T: (Attack, SaveEffect)](acts: Sequence[T] | None) -> tuple[T, ...] | None:
    if acts is None:
        return None
    for act in acts:
        if not _ACT_NAME.fullmatch(srd.without_marks(act.name.strip())):
            raise GameError(
                f"{act.name!r} can't be the name of one attack or effect. Use plain words "
                "without digits, 'or' or 'combination', such as Frost Bite."
            )
    return tuple(act.model_copy(update={"name": " ".join(act.name.split())}) for act in acts)


def _given_up(name: str, base: Monster) -> str:
    """The slug of the base's trait or action called ``name``."""
    acts = _acts(base)
    attacks = [act for act in base.actions if _is_attack(act)]
    wanted = srd.key(name)
    for act in acts:
        if wanted in (srd.key(act.slug), srd.key(act.name)):
            if act in attacks:
                raise GameError(
                    f"{act.name} is one of its attacks. List the ones it has instead in `attacks`."
                )
            return act.slug
    known = ", ".join(act.name for act in acts if act not in attacks) or "none"
    raise GameError(
        f"{base.name} has no trait or action {name[:40]!r}. It can go without: {known}."
    )


def _check(monster: CustomMonster, base: Monster) -> None:
    named = [kind for name in _DAMAGE_LISTS for kind in getattr(monster, name) or ()]
    twice = [kind for kind in dict.fromkeys(named) if named.count(kind) > 1]
    if twice:
        raise GameError(f"{twice[0].title()} is in two damage lists. Leave it in one.")
    attacks, effects = monster.attacks or (), monster.save_effects or ()
    if sum(attack.times for attack in attacks) > MAX_ATTACKS:
        raise GameError(f"A monster makes up to {MAX_ATTACKS} attacks a turn, all `times` added.")
    for effect in effects:
        _check_area(effect)
    if _turn_dice(attacks) > MAX_TURN_DICE:
        raise GameError(
            f"At most {MAX_TURN_DICE} damage dice in all its attacks of one turn, about what the "
            "strongest SRD monsters roll. With both melee and ranged attacks, every one of the "
            "turn may be the strongest."
        )
    if monster.regeneration and any(trait.mechanic == "swarm" for trait in _kept(monster, base)):
        raise GameError(
            f"{base.name} has the Swarm trait, so it never regains Hit Points. Leave out "
            "`regeneration`, or list Swarm in `without`."
        )
    _check_names(monster, base)


def _turn_dice(attacks: Sequence[Attack]) -> int:
    """The most damage dice the attacks of one turn roll."""
    dice: list[int] = [sum(part["number"] for part in _damage(attack)) for attack in attacks]
    if _mixed(attacks):
        return max(dice) * sum(attack.times for attack in attacks)
    return sum(number * attack.times for number, attack in zip(dice, attacks, strict=True))


def _mixed(attacks: Sequence[Attack]) -> bool:
    """Whether some are melee and some ranged. The engine then makes as many
    as they add up to, each with any that reaches."""
    return len({attack.range_ft is None for attack in attacks}) > 1


def _check_area(effect: SaveEffect) -> None:
    if effect.shape != "one creature" and effect.size_ft is None:
        raise GameError(f"Give {effect.name} a size_ft: how far its {effect.shape} goes.")
    if effect.shape in ("one creature", "sphere"):
        if effect.range_ft is None:
            raise GameError(f"Give {effect.name} a range_ft: how far away it can be used.")
    elif effect.range_ft is not None:
        raise GameError(
            f"A {effect.shape} starts at the monster. Give {effect.name} a size_ft and no range_ft."
        )


def _check_names(monster: CustomMonster, base: Monster) -> None:
    """Every action has a name of its own, and whatever is kept from the base
    still has the traits and actions it names."""
    kept = _kept(monster, base)
    names = [srd.key(attack.name) for attack in monster.attacks or ()]
    names += [srd.key(effect.name) for effect in monster.save_effects or ()]
    taken = [_MULTIATTACK, *(srd.key(act.name) for act in base.actions if act in kept)]
    for name in names:
        if names.count(name) > 1 or name in taken:
            raise GameError(f"Two of its actions are called {name.title()}. Rename one.")
    # Some names end in a form: "Bite (Bat or Vampire Form Only)".
    lost = [act.name.partition(" (")[0] for act in _acts(base) if act not in kept]
    gone = [name for name in lost if srd.key(name) not in names]
    naming = {
        act.name: [name for name in gone if re.search(rf"\b{re.escape(name)}\b", act.description)]
        for act in kept
    }
    broken = [name for name, missing in naming.items() if missing]
    if "Multiattack" in broken:
        raise GameError(
            f"The Multiattack of {base.name} uses an action you replaced or left out. List every "
            "attack it makes in `attacks` too."
        )
    if broken:
        missing = ", ".join(_unique(name for names in naming.values() for name in names))
        raise GameError(
            f"These of {base.name} use {missing}, which you replaced or left out: "
            f"{', '.join(broken)}. List them in `without` too, or keep the name for one of its "
            "new actions."
        )


def _damage(act: Attack | SaveEffect) -> list[dict[str, Any]]:
    """The damage of an attack or effect, as the dataset writes it."""
    parts: list[dict[str, Any]] = []
    for text in act.damage:
        found = _DAMAGE.fullmatch(text.strip().lower())
        if found is None or not int(found[1]):
            raise GameError(
                f"{act.name}: write damage as dice and a type, such as 2d6 slashing. The server "
                "adds the ability modifier of an attack itself."
            )
        parts.append(
            {
                "number": int(found[1]),
                "denomination": int(found[2]),
                "types": [damage_type(found[3])],
            }
        )
    most = MAX_ATTACK_DICE if isinstance(act, Attack) else MAX_EFFECT_DICE
    if sum(part["number"] for part in parts) > most:
        raise GameError(
            f"{act.name}: at most {most} damage dice, all types together, about what the "
            "strongest SRD monsters deal."
        )
    return parts


# ── the stat block the engine reads ──────────────────────────────────────────


@lru_cache(maxsize=1024)
def _built(monster_json: str) -> Monster:
    monster = CustomMonster.model_validate_json(monster_json)
    base: Monster = srd.lookup("monsters", monster.based_on)
    raw = base.model_dump(mode="json")
    traits = _traits(monster, base)
    kept = _dumped(act for act in base.actions if _stays(act, monster))
    legendary = [act for act in base.legendary_actions if _stays(act, monster)]
    scores = raw["ability_scores"] | {a[:3]: n for a, n in monster.ability_scores.items()}
    raw |= {
        "slug": monster.slug,
        "name": monster.name,
        "description": "",
        "creature_type": monster.creature_type or base.creature_type,
        "ac": monster.armor_class or base.ac,
        "movement": _movement(monster, raw["movement"]),
        "ability_scores": scores,
        **_proficiencies(monster, base, scores),
        **_defenses(monster, base),
        "special_abilities": traits,
        "actions": [
            *_attack_actions(monster),
            *map(_effect_action, monster.save_effects or ()),
            *kept,
        ],
        "legendary_actions": _dumped(legendary),
        "legendary_action_uses": base.legendary_action_uses if legendary else None,
        "legendary_resistance_uses": _resistance_uses(traits, base),
        "provenance": {
            "source": "homebrew",
            "source_url": "",
            "ingest_date": "2026-01-01",
            "ingest_version": "glitnir-mcp",
            "srd_version": ["5.2"],
        },
        "review": {},
    }
    if base.spellcasting_ability:
        gained = _gained(scores, base)[base.spellcasting_ability]
        for act in kept:
            act["description"] = _SPELL_ATTACK.sub(
                lambda to_hit: signed(int(to_hit[0]) + gained), act["description"]
            )
    if monster.hit_points not in (None, base.hp):
        raw |= {"hp": monster.hit_points, "hp_dice": ""}
    return Monster.model_validate(raw)


def build(monster: CustomMonster) -> Monster:
    return _built(monster.model_dump_json())


def lost(monster: CustomMonster) -> str | None:
    """The stat block it starts from, if the SRD no longer has it."""
    return monster.based_on if srd.lookup("monsters", monster.based_on) is None else None


def use(monsters: Iterable[CustomMonster]) -> None:
    """Make these the campaign's own monsters for the rest of this call. A lost one
    is left out."""
    srd.use_monsters(build(monster) for monster in monsters if lost(monster) is None)


def _dumped(acts: Iterable[BaseModel]) -> list[dict[str, Any]]:
    return [act.model_dump(mode="json") for act in acts]


def _movement(monster: CustomMonster, base: dict[str, Any]) -> dict[str, Any]:
    movement = base | {way: feet or None for way, feet in monster.speeds.items()}
    return movement | {"hover": bool(movement["hover"] and movement["fly"])}


def _proficiencies(
    monster: CustomMonster, base: Monster, scores: dict[str, int]
) -> dict[str, dict[str, Any]]:
    """Saving throws, skills and Passive Perception, moved along with the scores
    they rest on."""
    gained = _gained(scores, base)
    if monster.saving_throws is None:
        proficient = {a for a, bonus in base.saving_throws if bonus is not None}
    else:
        proficient = {name[:3] for name in monster.saving_throws}
    skills = base.skills.model_dump()
    senses = base.senses.model_dump()
    return {
        "saving_throws": {a: _modifier(scores[a]) + base.proficiency_bonus for a in proficient},
        "skills": {
            skill: None if bonus is None else bonus + gained[SKILL_ABILITIES[skill][:3]]
            for skill, bonus in skills.items()
        },
        "senses": senses | {"passive_perception": senses["passive_perception"] + gained["wis"]},
    }


def _gained(scores: dict[str, int], base: Monster) -> dict[str, int]:
    """How much each ability modifier differs from the base's."""
    old = base.ability_scores.model_dump()
    return {
        ability: _modifier(score) - _modifier(old[ability]) for ability, score in scores.items()
    }


def _modifier(score: int) -> int:
    return (score - 10) // 2


def _defenses(monster: CustomMonster, base: Monster) -> dict[str, Any]:
    """Each list as given, or the base's without what a given list now has."""
    given = {name: getattr(monster, name) for name in _DAMAGE_LISTS}
    moved = {kind for kinds in given.values() for kind in kinds or ()}
    lists: dict[str, Any] = {
        name: [k for k in getattr(base, name) if k not in moved] if kinds is None else kinds
        for name, kinds in given.items()
    }
    if monster.condition_immunities is not None:
        lists["condition_immunities"] = monster.condition_immunities
    return lists


def _traits(monster: CustomMonster, base: Monster) -> list[dict[str, Any]]:
    wanted = [*monster.traits, *(["regeneration"] if monster.regeneration else [])]
    copied = [_copied_trait(name) for name in dict.fromkeys(wanted)]
    if monster.regeneration:
        copied[-1]["activities"][0]["healing"]["bonus"] = str(monster.regeneration)
    replaced = {trait["slug"] for trait in copied}
    kept = [trait for trait in base.special_abilities if _stays(trait, monster)]
    return [*copied, *_dumped(trait for trait in kept if trait.slug not in replaced)]


def _copied_trait(name: str) -> dict[str, Any]:
    bearer = srd.lookup("monsters", _BEARERS[name])
    return next(
        trait.model_dump(mode="json")
        for trait in bearer.special_abilities
        if srd.key(trait.name) == name
    )


def _resistance_uses(traits: list[dict[str, Any]], base: Monster) -> int | None:
    if not any(trait["mechanic"] == "legendary_resistance" for trait in traits):
        return None
    bearer = srd.lookup("monsters", _BEARERS["legendary resistance"])
    uses: int = base.legendary_resistance_uses or bearer.legendary_resistance_uses
    return uses


def _kinds(act: Any) -> set[str]:
    return {activity.kind for activity in act.activities}


def _is_attack(act: Any) -> bool:
    return act.slug == _MULTIATTACK or "attack" in _kinds(act)


def _acts(base: Monster) -> list[MonsterAction]:
    return [*base.special_abilities, *base.actions, *base.legendary_actions]


def _kept(monster: CustomMonster, base: Monster) -> list[MonsterAction]:
    return [act for act in _acts(base) if _stays(act, monster)]


def _stays(act: MonsterAction, monster: CustomMonster) -> bool:
    """Whether a trait or action of the base is left by ``attacks``,
    ``save_effects`` and ``without``."""
    if act.slug in monster.without:
        return False
    if act.kind == "special":
        return True
    if _is_attack(act):
        return monster.attacks is None
    return monster.save_effects is None or "save" not in _kinds(act)


def _attack_actions(monster: CustomMonster) -> list[dict[str, Any]]:
    """The attacks, and a Multiattack that makes them all in one turn."""
    # The engine walks a monster into the reach of its first attack.
    attacks = sorted(monster.attacks or (), key=_distance)
    total = sum(attack.times for attack in attacks)
    listed = [_attack_action(attack) for attack in attacks]
    if total < 2:
        return listed
    if _mixed(attacks):
        names = " and ".join(f"[[/item {attack.name}]]" for attack in attacks)
        text = f"It makes {_COUNTS[total]} attacks, using {names} in any combination."
    else:
        each = [
            f"{_COUNTS[a.times]} [[/item {a.name}]] attack{'s' if a.times > 1 else ''}"
            for a in attacks
        ]
        text = f"It makes {' and '.join(each)}."
    return [_action("Multiattack", text), *listed]


def _distance(attack: Attack) -> int:
    return attack.range_ft or attack.reach_ft


def _action(name: str, text: str, **more: Any) -> dict[str, Any]:
    slug = srd.key(name).replace(" ", "-")
    return {"slug": slug, "name": name, "kind": "action", "description": text, **more}


def _attack_action(attack: Attack) -> dict[str, Any]:
    ranged = attack.range_ft is not None
    ability = attack.ability or ("dexterity" if ranged else "strength")
    activity = {
        "kind": "attack",
        "id": "attack",
        "activation": {"type": "action"},
        "attack": {
            "ability": ability[:3],
            "type": {"value": "ranged" if ranged else "melee", "classification": "weapon"},
        },
        "range": {"units": "ft", "value": str(_distance(attack))},
        "damage": {"parts": _damage(attack)},
    }
    text = "[[/attack extended]]. [[/damage average extended]]."
    return _action(attack.name, text, activities=[activity])


def _effect_action(effect: SaveEffect) -> dict[str, Any]:
    one = effect.shape == "one creature"
    activity = {
        "kind": "save",
        "id": "save",
        "activation": {"type": "action"},
        "save": {"ability": [effect.save[:3]], "dc": {"calculation": effect.dc_ability[:3]}},
        "damage": {
            "on_save": "half" if effect.half_on_save else "none",
            "parts": _damage(effect),
        },
        "range": {"units": "ft", "value": str(effect.range_ft)} if effect.range_ft else {},
        "target": {
            "affects": {"type": "creature", "count": "1" if one else ""},
            "template": {
                "units": "ft",
                "type": _TEMPLATES.get(effect.shape, effect.shape),
                "size": str(effect.size_ft) if not one else "",
                "width": "5" if effect.shape == "line" else "",
            },
        },
    }
    area = "[[lookup @labels.description.template]]"
    if effect.shape == "emanation":
        area = f"{effect.size_ft}-foot Emanation originating from it"
    whom = "one creature" if one else f"each creature in a {area}"
    where = f" within {effect.range_ft} feet" if effect.range_ft else ""
    text = (
        f"{effect.save.title()} Saving Throw: DC [[lookup @save.dc.value]], {whom}{where}.\n\n"
        f"Failure: [[/damage average]] damage.\n\n"
        f"Success: {'Half' if effect.half_on_save else 'No'} damage."
    )
    recharge = "6" if effect.recharge == 6 else f"{effect.recharge}-6"
    return _action(effect.name, text, activities=[activity], recharge=recharge)


# ── reading one ──────────────────────────────────────────────────────────────


def challenge_rating(monster: CustomMonster) -> float | None:
    """The base's Challenge Rating while nothing that fights has changed. The
    SRD gives no way to work out another."""
    unchanged = build(monster) == build(CustomMonster(**monster.model_dump(include=_LOOKS)))
    base: float = srd.lookup("monsters", monster.based_on).cr
    return base if unchanged else None


def sheet(monster: CustomMonster) -> str:
    """The whole stat block, with where it comes from and what the engine
    leaves to the storyteller."""
    base = srd.lookup("monsters", monster.based_on)
    was = f"CR {srd.challenge(base.cr)}"
    rating = was if challenge_rating(monster) is not None else f"No CR (its base was {was})"
    story = f"For the storyteller, not played by the rules: {monster.description}"
    return "\n".join(
        [
            f"{monster.name} (monsters, {monster.slug})",
            srd.HOMEBREW,
            f"Based on the SRD's {base.name}, {was}.",
            *filter(None, srd.stat_block(build(monster), rating, by_hand=_by_hand)),
            *([story] if monster.description else []),
            "The rules move it at the faster of its walk and fly speed, and roll its attacks, "
            "saving throws and damage. Apply yourself what is marked storyteller, and any "
            "condition, push or other effect in the text of the rest.",
            f"Source of the base: {srd.SOURCE.removeprefix('Source: ')}",
        ]
    )


# The traits the engine applies. It knows more by name, but applies nothing of
# them, or nothing on these maps.
_PLAYED_TRAITS = frozenset(
    {
        "legendary_resistance",
        "magic_resistance",
        "pack_tactics",
        "regeneration",
        "undead_fortitude",
    }
)


def _by_hand(act: Any) -> bool:
    """Whether the engine plays nothing of this trait or action."""
    if act.kind == "special":
        return act.mechanic not in _PLAYED_TRAITS
    if act.slug == _MULTIATTACK:
        return False
    return not any(_offensive(activity, act.kind) for activity in act.activities)


def _offensive(activity: Any, kind: str) -> bool:
    if activity.kind == "cast":
        spell = srd.library().get_spell_by_uuid(activity.spell.uuid)
        return spell is not None and bool(_kinds(spell) & {"attack", "damage", "save"})
    return activity.kind in ("attack", "save") or (kind, activity.kind) == ("legendary", "damage")


# ── keeping them ─────────────────────────────────────────────────────────────


def add(campaign: Campaign, monster: CustomMonster) -> str:
    """Put a made-up monster in the campaign, in place of one with its name."""
    others = [other for other in campaign.monsters if other.slug != monster.slug]
    replaces = len(others) < len(campaign.monsters)
    if replaces:
        _refuse_in_fight(campaign, monster.name, monster.slug)
    if len(others) >= MAX_MONSTERS:
        raise GameError(
            f"A campaign holds {MAX_MONSTERS} monsters of its own. Remove one with remove_monster."
        )
    campaign.monsters = [*others, monster]
    return "Changed" if replaces else "Made"


def remove(campaign: Campaign, name: str) -> str:
    """Take a made-up monster out of the campaign and return its name."""
    slug = srd.find("monsters", name)
    if not srd.is_own("monsters", slug):
        raise GameError(f"{slug} is an SRD monster. Only the campaign's own can be removed.")
    shown = srd.own_monsters()[slug].name
    _refuse_in_fight(campaign, shown, slug)
    campaign.monsters = [monster for monster in campaign.monsters if monster.slug != slug]
    return shown


def _refuse_in_fight(campaign: Campaign, name: str, slug: str) -> None:
    foes = campaign.fight.foes if campaign.fight is not None else []
    if any(foe.monster_template_slug == slug for foe in foes):
        raise GameError(f"{name} is in the fight that is running. Wait until it is over.")


__all__ = [
    "MAX_HIT_POINTS",
    "MAX_IMMUNITIES",
    "MAX_MONSTERS",
    "MAX_NAME",
    "MAX_RESISTANCES",
    "Ability",
    "Attack",
    "CustomMonster",
    "SaveEffect",
    "Trait",
    "add",
    "build",
    "challenge_rating",
    "design",
    "remove",
    "sheet",
]
