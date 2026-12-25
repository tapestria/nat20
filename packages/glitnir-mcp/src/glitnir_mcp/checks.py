"""Skill checks, ability checks and saving throws, for heroes and monsters alike.

The numbers come from a sheet or a stat block, and in a fight also from what the
fight has done to the creature: its conditions, its form, the spells on it.
"""

from __future__ import annotations

import random
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import Any, Literal

from dnd5e_engine import DerivedSheet, get_actor_active_effects, roll_dice_str
from dnd5e_engine.activities.actor_stats import skill_ability
from dnd5e_engine.rules.conditions import (
    SPEED_ZERO_CONDITIONS,
    Condition,
    conditions_block_actions,
    conditions_grant_disadvantage_on_ability_checks,
    d20_test_penalty,
    is_condition_active,
    project_passive_save_modifiers,
)
from dnd5e_engine.rules.dice import ability_modifier
from dnd5e_engine.rules.skills import (
    SKILL_ABILITIES,
    SKILL_CODE_TO_SLUG,
    SKILL_DISPLAY_NAMES,
    skill_proficiency_bonus,
)
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect
from dnd5e_srd_data.schema.monster import Monster, MonsterTraitMechanic
from nat20_bridge.models import ABILITY_ALIASES, full_ability

from glitnir_mcp import fights, gear, npcs, srd
from glitnir_mcp.actions import stat_block_of
from glitnir_mcp.battle import Battle
from glitnir_mcp.campaign import Campaign, Character, Npc, meant
from glitnir_mcp.dice import roll as dice_roll
from glitnir_mcp.errors import GameError
from glitnir_mcp.names import matching, several
from glitnir_mcp.prose import Speaker, plain, signed
from glitnir_mcp.roster import sheet_of
from glitnir_mcp.sheets import spell_save_dcs

Kind = Literal["skill", "ability", "saving_throw"]
Edge = Literal["advantage", "disadvantage"]

MAX_CREATURES = 12
# SRD 5.2 Hide: "You must succeed on a DC 15 Dexterity (Stealth) check".
HIDE_DC = 15
# SRD 5.2 Influence: the DC is 15, or the monster's Intelligence score if that is higher.
INFLUENCE_DC = 15

_PASSIVE = "passive perception"
_NUMBERS = (_PASSIVE, "influence", "grapple", "spell")
_SAME = {"shove": "grapple", "escape": "grapple", "spell save dc": "spell"}
# SRD 5.2: the skills each action of a turn makes its check with.
_ACTIONS = {
    "Influence": ("animal_handling", "deception", "intimidation", "performance", "persuasion"),
    "Search": ("insight", "medicine", "perception", "survival"),
    "Study": ("arcana", "history", "investigation", "nature", "religion"),
}
_ACTION_OF = {skill: action for action, skills in _ACTIONS.items() for skill in skills}

# Which rolls a lasting effect changes, by the key of the change.
_KEY = re.compile(
    r"system\.(?:bonuses\.abilities\.(?P<all>check|skill|save)"
    r"|abilities\.(?P<ability>\w{3})\.(?:bonuses\.(?P<added>check|save)"
    r"|(?P<moded>check|save)\.roll\.mode)"
    r"|skills\.(?P<skill>\w{3})\.(?:bonuses\.check|(?P<mode>roll\.mode)))"
)
_SCORE = re.compile(r"system\.abilities\.(\w{3})\.value")
_AT_LEAST = re.compile(r"\(*max\((-?\d+),\s*(-?\d+)\)\)*")
# How a stat block writes the escape DC of an attack that grapples.
_ESCAPE = "@skills.ath.passive"
# The abilities of the rolls that avoid or end each of these in the SRD.
_ENDED_BY = {
    "Charmed condition": ("int", "wis", "cha"),
    "Frightened condition": ("con", "wis", "cha"),
    "Poisoned condition": ("con",),
    "Grappled condition": ("str", "dex"),
    "Concentration": ("con",),
}


@dataclass(frozen=True)
class Asked:
    """What is rolled. ``skill`` is ``None`` for a plain check and a saving throw."""

    kind: Kind
    ability: str
    skill: str | None = None

    def __str__(self) -> str:
        name = full_ability(self.ability).title()
        if self.kind == "saving_throw":
            return f"{name} saving throw"
        return (
            f"{name} ({SKILL_DISPLAY_NAMES[self.skill]}) check" if self.skill else f"{name} check"
        )


_PERCEPTION = Asked("skill", "wis", "perception")


@dataclass(frozen=True)
class Change:
    """One lasting effect on a creature's rolls: whose, which rolls, how much."""

    source: str
    key: str
    value: str


@dataclass(frozen=True)
class Creature:
    """The numbers of a hero or a monster, as they stand now."""

    name: str
    scores: Mapping[str, int]
    proficiency_bonus: int
    # What proficiency adds to a check with the skill, or a save with the ability.
    skills: Mapping[str, int]
    saves: Mapping[str, int]
    # The features or traits, by name, with their text.
    traits: Mapping[str, str]
    spell_dcs: Mapping[str, int]
    changes: tuple[Change, ...] = ()
    conditions: frozenset[str] = frozenset()
    hero: Character | None = None
    sheet: DerivedSheet | None = None
    in_a_form: bool = False
    # What gives it Advantage on saving throws against spells.
    against_spells: tuple[str, ...] = ()
    # Its attack that grapples, if it has one: that sets an escape DC of its own.
    grabs_with: str = ""
    # A Cloak of Elvenkind: also Disadvantage on checks to perceive the wearer.
    cloaked: bool = False
    unarmored_monk: bool = False
    entity_id: str | None = None
    combatant: Combatant | None = None
    # Whom the creature fears without seeing them, and who charmed it.
    fears_unseen: bool = False
    charmed_by: str | None = None
    # Says of a homebrew stat block that it is one.
    origin: str = ""
    # An NPC's stat block may be a secret, and their attitude counts.
    npc: bool = False
    attitude: str = ""

    def modifier(self, ability: str) -> int:
        return ability_modifier(self.scores[ability])

    def has(self, feature: str) -> bool:
        return self.sheet is not None and feature in self.sheet.features


@dataclass(frozen=True)
class Roll:
    """A roll, written out. Without a total it failed before any die."""

    who: Creature
    total: int | None
    text: str


@dataclass(frozen=True)
class Rival:
    """The other side's number, and the line that says where it comes from."""

    who: Creature
    number: int
    text: str


# ── who ──────────────────────────────────────────────────────────────────────


class _CannotError(GameError):
    """One creature can't take part. The others named with it still can."""


def _each[T, R](those: Iterable[T], do: Callable[[T], R]) -> tuple[list[R], list[str]]:
    """What came of each, and a line for each that can't. Refused if none can."""
    done, cannot = [], []
    for one in those:
        try:
            done.append(do(one))
        except _CannotError as exc:
            cannot.append(str(exc))
    if cannot and not done:
        raise GameError(" ".join(dict.fromkeys(cannot)))
    return done, cannot


def _everyone(
    names: Sequence[str], campaign: Campaign, battle: Battle | None
) -> tuple[list[Creature], list[str]]:
    """Each creature named, and who can't take part. A monster outside a fight can be
    named several times."""
    found, cannot = _each(names, lambda name: _find(name, campaign, battle))
    once = {who.entity_id or f"{place}": who for place, who in enumerate(found)}
    copies = Counter(who.name for who in once.values())
    seen: Counter[str] = Counter()
    named = []
    for who in once.values():
        seen[who.name] += 1
        several = who.entity_id is None and copies[who.name] > 1
        named.append(replace(who, name=f"{who.name} {seen[who.name]}") if several else who)
    return named, cannot


def _beside_the_fight(names: Iterable[str], campaign: Campaign) -> bool:
    """Whether all of these are heroes and NPCs with no part in the running fight."""
    fight = campaign.fight
    inside = {hero.entity_id for hero in fight.party} if fight else set()
    inside |= {foe.entity_id for foe in fight.foes} if fight else set()
    try:
        named = [_own(name, campaign) for name in names]
    except GameError:
        # It fits two, of whom one may be in the fight.
        return False
    return all(one is not None and one.id not in inside for one in named)


def _own(name: str, campaign: Campaign) -> Character | Npc | None:
    """The hero or NPC whom ``name`` means where it can also be a stat block, which comes
    before a part of their name."""
    exact = campaign.hero(name) or campaign.npc(name)
    if exact is not None or campaign.has_monster(name):
        return exact
    everyone: list[Character | Npc] = [*campaign.characters, *campaign.npcs]
    return meant(name, everyone)


def _find(name: str, campaign: Campaign, battle: Battle | None) -> Creature:
    who = campaign.hero(name) or campaign.npc(name)
    if who is None:
        if battle is not None and (fighter := _in_the_fight(name, campaign, battle)):
            who = next((c for c in campaign.characters if c.id == fighter), None)
            return _fighter(fighter, who, campaign, battle)
        who = _own(name, campaign)
    if isinstance(who, Character) and who.dead:
        raise _CannotError(f"{who.name} is dead.")
    if isinstance(who, Character):
        return _as_now(who, campaign, battle)
    if who is not None:
        return _npc_now(who, campaign, battle)
    try:
        slug = srd.find("monsters", name)
    except GameError as exc:
        known = [c.name for c in campaign.characters]
        close = srd.close_names(srd.key(name), known)
        meant = f" Did you mean {close[0]}?" if close else ""
        kept = f" NPCs: {campaign.npc_names()}." if campaign.npcs else ""
        raise GameError(
            f"No character {name[:80]!r} here.{meant} Characters: "
            f"{', '.join(known) or 'none yet'}.{kept} {exc}"
        ) from exc
    block = srd.lookup("monsters", slug)
    origin = ""
    if srd.is_own("monsters", slug):
        elsewhere = (
            "" if campaign.knows_monster(slug) else ", from another of the player's campaigns"
        )
        origin = f"{block.name} is homebrew{elsewhere}."
    return replace(_monster(block), origin=origin)


def _npc_now(npc: Npc, campaign: Campaign, battle: Battle | None) -> Creature:
    if npc.dead:
        raise _CannotError(f"{npc.name} is dead.")
    if battle is not None and npc.id in battle.names:
        return _fighter(npc.id, None, campaign, battle)
    if (block := npcs.block_of(npc)) is None:
        raise _CannotError(
            f"{npc.name}'s stat block, {npc.stat_block}, is out of use. Give another with "
            "save_npc and stat_block."
        )
    return replace(_as_npc(_monster(block), npc), entity_id=npc.id)


def _as_npc(who: Creature, npc: Npc) -> Creature:
    origin = (
        f"{npc.name}'s stat block is homebrew." if srd.is_own("monsters", npc.stat_block) else ""
    )
    return replace(who, name=npc.name, npc=True, attitude=npc.attitude, origin=origin)


def _in_the_fight(name: str, campaign: Campaign, battle: Battle) -> str:
    """The id of the fighter called so, or "" when there is none. "wolf" is the Wolf in
    the fight, else the Wolf of the SRD or the campaign, and only then does a part of a name
    do: "zombie"."""
    view = battle.view
    here = {c.entity_id: battle.names[c.entity_id] for c in view.initiative}
    close = matching(name, here, part=False)
    if all(i in view.dead_ids for i in close) and campaign.has_monster(name):
        return ""
    close = close or matching(name, here)
    out = view.dead_ids | view.knocked_out_ids
    standing = [i for i in close if i not in out] or close
    if len(standing) > 1:
        raise several(name, [battle.names[i] for i in standing])
    return standing[0] if standing else ""


def _as_now(hero: Character, campaign: Campaign, battle: Battle | None) -> Creature:
    if battle is not None and hero.id in battle.names:
        return _fighter(hero.id, hero, campaign, battle)
    return _hero(hero)


def _hero(character: Character) -> Creature:
    sheet = sheet_of(character)
    share = {
        skill: skill_proficiency_bonus(
            sheet.proficiency_bonus,
            proficient=skill in sheet.skill_proficiencies,
            expertise=skill in sheet.skill_expertise,
            jack_of_all_trades=sheet.jack_of_all_trades,
        )
        for skill in SKILL_ABILITIES
    }
    features = [srd.lookup("features", slug) for slug in sheet.features]
    known = [feature for feature in features if feature is not None]
    worn = [
        armor
        for armor in map(srd.library().get_armor, character.build.equipment)
        if armor is not None
    ]
    magic = gear.working(character.build)
    return Creature(
        name=character.name,
        entity_id=character.id,
        hero=character,
        sheet=sheet,
        scores={
            code: getattr(sheet.ability_scores, name) for code, name in ABILITY_ALIASES.items()
        },
        proficiency_bonus=sheet.proficiency_bonus,
        skills=share,
        saves=dict.fromkeys(sheet.save_proficiencies, sheet.proficiency_bonus),
        traits={
            entry.name: entry.description
            for entry in (*known, *magic)
            if entry.slug != "cloak-of-elvenkind"  # see `cloaked`
        },
        spell_dcs={str(code): dc for code, dc in spell_save_dcs(character, sheet).items()},
        unarmored_monk="martial-arts" in sheet.features and not worn,
        changes=(
            *(
                Change(feature.name, change.key, str(change.value))
                for feature in known
                if feature.slug != "aura-of-protection"  # see _protected
                for passive in feature.passive_effects
                if passive.transfer and not passive.disabled
                for change in passive.changes
            ),
            *_added(gear.roll_bonuses(character.id, character.build)),
            *(
                Change(item.name, f"system.skills.{gear.ADVANTAGE_ON[item.slug]}.roll.mode", "1")
                for item in magic
                if item.slug in gear.ADVANTAGE_ON
            ),
        ),
        against_spells=tuple(i.name for i in magic if i.slug in gear.AGAINST_SPELLS),
        cloaked=any(item.slug == "cloak-of-elvenkind" for item in magic),
        conditions=frozenset({"unconscious"} if character.hp == 0 else ()),
    )


def _monster(block: Monster) -> Creature:
    scores = block.ability_scores.model_dump()
    modifiers = {code: ability_modifier(score) for code, score in scores.items()}
    casts_with = block.spellcasting_ability
    return Creature(
        name=block.name,
        scores=scores,
        proficiency_bonus=block.proficiency_bonus,
        skills={
            skill: bonus - modifiers[skill_ability(skill) or "int"]
            for skill, bonus in block.skills
            if bonus is not None
        },
        saves={
            code: bonus - modifiers[code]
            for code, bonus in block.saving_throws
            if bonus is not None
        },
        traits={trait.name: trait.description for trait in block.special_abilities},
        spell_dcs={casts_with: 8 + block.proficiency_bonus + modifiers[casts_with]}
        if casts_with
        else {},
        against_spells=tuple(
            trait.name
            for trait in block.special_abilities
            if trait.mechanic == MonsterTraitMechanic.MAGIC_RESISTANCE
        ),
        grabs_with=next((act.name for act in block.actions if _ESCAPE in act.description), ""),
    )


def _added(effects: Iterable[ActiveEffect]) -> list[Change]:
    return [
        Change(effect.name, change.key, str(change.value))
        for effect in effects
        for change in effect.changes
        if change.mode == "add"
    ]


def _fighter(
    entity_id: str, hero: Character | None, campaign: Campaign, battle: Battle
) -> Creature:
    """A creature of the running fight, with all the fight has done to it."""
    view, name = battle.view, battle.names[entity_id]
    if entity_id in view.dead_ids:
        raise _CannotError(f"{name} is dead.")
    who = _in_its_form(entity_id, hero, campaign, battle)
    effects = get_actor_active_effects(battle.handle, entity_id)
    scores = dict(who.scores)
    for change in (change for effect in effects for change in effect.changes):
        raised = _SCORE.fullmatch(change.key)
        if raised and change.mode == "upgrade":
            scores[raised[1]] = max(scores[raised[1]], int(change.value))
    conditions = set(view.active_conditions.get(entity_id, set()))
    if view.tracked_hp.get(entity_id, 1) <= 0:
        conditions.add("unconscious")
    # The fight began with what the items give, so those are among its effects.
    items = _added(gear.roll_bonuses(hero.id, hero.build)) if hero else []
    own = [change for change in who.changes if change not in items]
    sources = view.condition_sources_by_entity.get(entity_id, {})
    if (npc := campaign.npc(entity_id)) is not None:
        who = _as_npc(who, npc)
    return replace(
        who,
        name=name,
        entity_id=entity_id,
        scores=scores,
        changes=(*own, *_added(effects)),
        conditions=frozenset(conditions),
        combatant=next(c for c in view.initiative if c.entity_id == entity_id),
        fears_unseen=_out_of_sight(entity_id, sources.get("frightened"), battle),
        charmed_by=sources.get("charmed"),
    )


def _in_its_form(
    entity_id: str, hero: Character | None, campaign: Campaign, battle: Battle
) -> Creature:
    form = stat_block_of(battle.view, entity_id)
    if form is None and hero is not None:
        return _hero(hero)
    if form is None and campaign.fight is not None:
        form = next(
            f.monster_template_slug for f in campaign.fight.foes if f.entity_id == entity_id
        )
    body = _monster(srd.lookup("monsters", form or ""))
    shape = battle.view.transformations.get(entity_id)
    if hero is None or shape is None or shape.source != "wild-shape":
        return body
    # SRD 5.2 Wild Shape: "you retain your ... Intelligence, Wisdom, and Charisma scores;
    # class features"; "You also retain your skill and saving throw proficiencies", and "If a
    # skill or saving throw modifier in the Beast's stat block is higher than your own, use
    # the one in the stat block."
    own = _hero(hero)
    scores = {**own.scores, **{code: body.scores[code] for code in ("str", "dex", "con")}}
    own = replace(own, scores=scores, unarmored_monk=False, in_a_form=True)

    def higher(mine: Mapping[str, int], its: Mapping[str, int], of: Any) -> dict[str, int]:
        return {
            name: max(
                mine.get(name, 0),
                its.get(name, 0) + body.modifier(of(name)) - own.modifier(of(name)),
            )
            for name in {*mine, *its}
        }

    return replace(
        own,
        skills=higher(own.skills, body.skills, skill_ability),
        saves=higher(own.saves, body.saves, str),
        traits={**own.traits, **body.traits},
    )


def _out_of_sight(entity_id: str, source: str | None, battle: Battle) -> bool:
    """SRD 5.2 Frightened: "while the source of fear is within line of sight"."""
    zones = battle.view.actor_zone
    if source not in zones or entity_id not in zones:
        return False
    return not battle.ground.has_line_of_sight(zones[entity_id], zones[source])


def _protected(
    actors: Sequence[Creature], campaign: Campaign, battle: Battle | None
) -> tuple[list[Creature], list[str]]:
    """The creatures with the best Aura of Protection that reaches each, and a line on
    those whose reach only the table knows. SRD 5.2: "a creature can benefit from only one
    Aura of Protection at a time"."""
    auras, notes = [], []
    for hero in campaign.characters:
        if hero.dead or (battle and hero.id in battle.view.dead_ids):
            continue
        paladin = _as_now(hero, campaign, battle)
        if not paladin.has("aura-of-protection"):
            continue
        if not conditions_block_actions(sorted(paladin.conditions)):
            auras.append((paladin, max(1, paladin.modifier("cha"))))

    def reached(who: Creature) -> Creature:
        best, source = 0, ""
        for paladin, bonus in auras:
            reach = 30 if paladin.has("aura-expansion") else 10
            own = paladin.entity_id == who.entity_id
            if not own and who.combatant is None and who.hero and paladin.combatant is None:
                notes.append(
                    f"Not counted: {paladin.name}'s Aura of Protection adds {signed(bonus)} to "
                    f"the saving throws of allies within {reach} feet."
                )
            near = own or (battle is not None and _near(who, paladin, reach, battle))
            if near and bonus > best:
                best, source = bonus, f"{paladin.name}'s Aura of Protection"
        if not best:
            return who
        aura = Change(source, "system.bonuses.abilities.save", str(best))
        return replace(who, changes=(*who.changes, aura))

    return [reached(who) for who in actors], notes


def _near(who: Creature, paladin: Creature, reach: int, battle: Battle) -> bool:
    """Whether an ally in the same fight stands within reach."""
    zones, me, them = battle.view.actor_zone, who.entity_id or "", paladin.entity_id or ""
    return (
        me in zones
        and them in zones
        and battle.with_the_party(battle.view, me)
        and battle.ground.within_range(zones[me], zones[them], reach)
    )


# ── one roll ─────────────────────────────────────────────────────────────────


def _counted(who: Creature, asked: Asked) -> Iterator[tuple[Change, bool]]:
    """The effects on this roll, each once, and whether each gives an edge
    instead of a number."""
    save = asked.kind == "saving_throw"
    for change in dict.fromkeys(who.changes):
        found = _KEY.fullmatch(change.key)
        if found is None:
            continue
        test = found["all"] or found["added"] or found["moded"] or "skill"
        if (
            (test == "save") == save
            and (test != "skill" or asked.skill is not None)
            and found["ability"] in (None, asked.ability)
            and (found["skill"] is None or SKILL_CODE_TO_SLUG.get(found["skill"]) == asked.skill)
        ):
            yield change, bool(found["moded"] or found["mode"])


def _edges(
    who: Creature, asked: Asked, what: str | Asked | None = None, facing: Creature | None = None
) -> tuple[list[str], list[str]]:
    """Why the creature has Advantage, and why Disadvantage. ``facing`` is the only one on
    the other side."""
    from_effects = [(c.source, c.value) for c, edge in _counted(who, asked) if edge]
    good = [source for source, value in from_effects if not value.startswith("-")]
    bad = [source for source, value in from_effects if value.startswith("-")]
    if asked.kind == "saving_throw":
        better, worse = _on_a_save(who, asked, against_a_spell=what == "spell")
    else:
        better, worse = _on_a_check(who, asked, facing)
        if what == "escape" and who.has("powerful-build"):
            better.append("Powerful Build")
    # SRD 5.2: "You have Advantage on an ability check to influence a Friendly creature",
    # and Disadvantage with a Hostile one.
    if what == "influence" and who.hero is not None and facing is not None:
        if facing.attitude == "friendly":
            better.append(f"{facing.name} being Friendly")
        elif facing.attitude == "hostile":
            worse.append(f"{facing.name} being Hostile")
    if conditions_block_actions(sorted(who.conditions)):
        # SRD 5.2 Danger Sense: "unless you have the Incapacitated condition".
        good = [source for source in good if source != "Danger Sense"]
    return [*good, *better], [*bad, *worse, *_from_armor(who, asked)]


def _on_a_save(
    who: Creature, asked: Asked, *, against_a_spell: bool
) -> tuple[list[str], list[str]]:
    worse = project_passive_save_modifiers(sorted(who.conditions))["passive_save_dis"]
    good = [*who.against_spells] if against_a_spell else []
    if asked.ability == "dex" and _dodging(who):
        good.append("Dodge")
    return good, ["Restrained"] if asked.ability.upper() in worse else []


def _on_a_check(
    who: Creature, asked: Asked, facing: Creature | None
) -> tuple[list[str], list[str]]:
    good, names = [], sorted(who.conditions)
    if (asked.skill, asked.ability) == ("athletics", "str") and who.has("remarkable-athlete"):
        good.append("Remarkable Athlete")
    # SRD 5.2 Charmed: "The charmer has Advantage on any ability check to interact with you
    # socially."
    if facing is not None and _charms(who, asked, facing):
        good.append(f"{facing.name} being Charmed")
    hindered = conditions_grant_disadvantage_on_ability_checks(
        names, fear_source_in_sight=not who.fears_unseen
    )
    bad = [("Poisoned" if "poisoned" in names else "Frightened")] if hindered else []
    if asked.skill == "perception" and facing is not None and facing.cloaked:
        bad.append(f"{facing.name}'s Cloak of Elvenkind")
    return good, bad


def _charms(who: Creature, asked: Asked, other: Creature) -> bool:
    socially = _ACTION_OF.get(asked.skill or "") == "Influence"
    return socially and other.charmed_by is not None and other.charmed_by == who.entity_id


def _from_armor(who: Creature, asked: Asked) -> list[str]:
    if who.hero is None or who.sheet is None or who.in_a_form:
        return []
    found = []
    if asked.skill == "stealth" and who.sheet.stealth_disadvantage:
        found.append("their armor")
    if asked.ability in ("str", "dex"):
        untrained = [
            slug
            for slug in who.hero.build.equipment
            if (armor := srd.library().get_armor(slug)) is not None
            and armor.armor_category != "shield"
            and armor.armor_category not in who.sheet.armor_training
        ]
        found += [f"{slug} without training" for slug in untrained]
    return found


def _dodging(who: Creature) -> bool:
    """SRD 5.2 Dodge: "You lose these benefits if you have the Incapacitated condition or
    if your Speed is 0"."""
    return (
        who.combatant is not None
        and who.combatant.dodging
        and not conditions_block_actions(sorted(who.conditions))
        and not who.conditions & SPEED_ZERO_CONDITIONS
    )


def _worth(change: Change, who: Creature) -> int | None:
    """The number an effect adds, or ``None`` for dice and for what the data only
    describes."""
    text = re.sub(
        r"@abilities\.(\w{3})\.mod", lambda m: str(who.modifier(m[1])), change.value
    ).replace(" ", "")
    if found := _AT_LEAST.fullmatch(text):
        return max(int(found[1]), int(found[2]))
    return int(text) if re.fullmatch(r"[+-]?\d+", text) else None


def _modifier(who: Creature, asked: Asked) -> int:
    """Everything added to the die but dice."""
    if asked.kind == "saving_throw":
        proficiency = who.saves.get(asked.ability, 0)
    else:
        proficiency = who.skills.get(asked.skill or "", 0)
    added = sum(_worth(change, who) or 0 for change, edge in _counted(who, asked) if not edge)
    tired = d20_test_penalty(who.combatant.conditions) if who.combatant else 0
    return who.modifier(asked.ability) + proficiency + added + tired


def _roll(
    who: Creature,
    asked: Asked,
    edges: Sequence[Edge],
    rng: random.Random,
    what: str | Asked | None = None,
    facing: Creature | None = None,
    bonus: str | None = None,
) -> Roll:
    _able(who, asked)
    if _fails_at_once(who, asked):
        why = ", ".join(sorted(name.title() for name in who.conditions))
        return Roll(who, None, f"{who.name}, {asked}: fails without a roll ({why})")
    good, bad = _edges(who, asked, what, facing)
    better, worse = bool(good) or "advantage" in edges, bool(bad) or "disadvantage" in edges
    dice = [rng.randint(1, 20) for _ in range(1 if better == worse else 2)]
    notes = []
    if 1 in dice and who.has("luck"):
        # SRD 5.2: a reroll replaces one die, also with Advantage or Disadvantage.
        dice[dice.index(1)] = rng.randint(1, 20)
        notes.append("Luck rerolled a 1")
    natural = min(dice) if worse and not better else max(dice)
    if natural < 10 and _reliable(who, asked):
        notes.append(f"Reliable Talent makes a {natural} a 10")
        natural = 10
    if given := [c.source for c, edge in _counted(who, asked) if not edge and _worth(c, who)]:
        notes.append(f"counting {' and '.join(given)}")
    modifier = _modifier(who, asked)
    total = natural + modifier
    working = f"d20 {natural} {signed(modifier)}"
    for change, edge in _counted(who, asked):
        if not edge and re.fullmatch(r"[+-]?\d+d\d+", change.value):
            rolled = roll_dice_str(change.value, rng)
            total += rolled
            working += f" {signed(rolled)} from {change.source}"
    if bonus:
        added = dice_roll(bonus, rng)
        total += added.total
        working += f", bonus {added.working}"
    if asked.ability == "str" and who.has("indomitable-might") and total < who.scores["str"]:
        total = who.scores["str"]
        notes.append("Indomitable Might uses the Strength score")
    text = ", ".join([working, *_edge(better, worse, dice, [*good, *bad]), *notes])
    return Roll(who, total, f"{who.name}, {asked}: {total} ({text})")


def _fails_at_once(who: Creature, asked: Asked) -> bool:
    failing = project_passive_save_modifiers(sorted(who.conditions))["passive_save_auto_fail"]
    return asked.kind == "saving_throw" and asked.ability.upper() in failing


def _reliable(who: Creature, asked: Asked) -> bool:
    sheet = who.sheet
    return sheet is not None and sheet.reliable_talent and asked.skill in sheet.skill_proficiencies


def _edge(better: bool, worse: bool, dice: list[int], why: list[str]) -> list[str]:
    reasons = ", ".join(dict.fromkeys(why))
    if better and worse:
        return [f"Advantage and Disadvantage cancel out{reasons and f', from {reasons}'}"]
    if not better and not worse:
        return []
    kind = "Advantage" if better else "Disadvantage"
    return [f"with {kind}, {' and '.join(map(str, dice))}{reasons and f', from {reasons}'}"]


def _able(who: Creature, asked: Asked) -> None:
    if asked.kind == "saving_throw" or not conditions_block_actions(sorted(who.conditions)):
        return
    raise _CannotError(
        f"{who.name} {_out(who)} and can't act, so there is no ability check to make. A saving "
        "throw is still possible."
    )


def _out(who: Creature) -> str:
    state = " and ".join(sorted(name.title() for name in who.conditions))
    return f"has 0 HP, is {state}" if who.hero and who.hero.hp == 0 else f"is {state}"


# ── what is asked ────────────────────────────────────────────────────────────


def _asked(kind: Kind, name: str, ability: str | None = None) -> Asked:
    key = re.sub(r"[\s-]+", "_", name.strip().lower())
    if kind == "skill":
        if key not in SKILL_ABILITIES:
            raise GameError(
                f"No skill called {name[:40]!r}. Skills: {', '.join(sorted(SKILL_ABILITIES))}. "
                "For a plain ability check use kind 'ability'. The sheet doesn't record tool "
                "proficiencies: for a tool, roll_dice d20 with the ability modifier, and the "
                "Proficiency Bonus of who is proficient."
            )
        return Asked(kind, _code(ability or SKILL_ABILITIES[key]), key)
    if ability is not None:
        raise GameError("`ability` goes with a skill. For anything else, `name` is the ability.")
    return Asked(kind, _code(name))


def _code(name: str) -> str:
    wanted = full_ability(re.sub(r"[\s-]+", "_", name.strip().lower()))
    for code, full in ABILITY_ALIASES.items():
        if full == wanted:
            return code
    raise GameError(
        f"No ability called {name[:40]!r}. Use strength, dexterity and so on. To keep "
        "Concentration is a constitution saving throw."
    )


def _against_what(said: str | None, asked: Asked) -> str | Asked:
    """Which of the rivals' numbers counts: one of ``_NUMBERS``, or a roll of theirs."""
    if said is None:
        if asked.skill == "stealth":
            return _PASSIVE
        if asked.skill == "perception":
            return Asked("skill", "dex", "stealth")
        if _ACTION_OF.get(asked.skill or "") == "Influence":
            return "influence"
    key = re.sub(r"[\s_-]+", " ", (said or "").strip().lower())
    key = _SAME.get(key, key)
    if key == "grapple" and asked.kind != "saving_throw":
        return "escape"
    if key in _NUMBERS:
        return key
    if key.startswith("passive"):
        raise GameError(
            "SRD 5.2 has one passive score, Passive Perception. Name the skill alone, and they "
            "roll it."
        )
    if key.replace(" ", "_") in SKILL_ABILITIES:
        return _asked("skill", key)
    if full_ability(key) in ABILITY_ALIASES.values():
        return _asked("ability", key)
    raise GameError(
        f"Say in `against_with` what of theirs counts against the {asked}: 'grapple' (also to "
        "escape one or against a shove), 'spell' (their spell save DC), 'influence', 'passive "
        "perception', or the skill or ability they roll, such as 'athletics'."
    )


# ── the other side ───────────────────────────────────────────────────────────


def _rival(
    who: Creature,
    what: str | Asked,
    edge: Edge | None,
    rng: random.Random,
    facing: Creature | None,
) -> Rival:
    if isinstance(what, Asked):
        roll = _roll(who, what, [edge] if edge else [], rng, facing=facing)
        return Rival(who, roll.total or 0, f"{roll.text}.")
    if what == _PASSIVE:
        number, working = _passive_perception(who, edge, facing)
        return Rival(who, number, f"{who.name}, Passive Perception: {number} ({working}).")
    if edge is not None:
        raise GameError("`against_edge` changes a roll or Passive Perception, not a fixed DC.")
    if what == "influence":
        if who.hero is not None:
            raise GameError(
                f"The Influence action is for monsters. What {who.name} does is the player's "
                "choice. Name a skill for them to roll, such as 'insight'."
            )
        _able(who, Asked("ability", "int"))
        score = who.scores["int"]
        number = max(INFLUENCE_DC, score)
        working = f"the higher of {INFLUENCE_DC} and its Intelligence score of {score}"
        attitude = (
            f"{who.name} is {who.attitude.title()}."
            if who.attitude
            else "A Friendly monster gives Advantage on the check, a Hostile one Disadvantage."
        )
        return Rival(who, number, f"{who.name}, DC to influence: {number} ({working}). {attitude}")
    if what == "escape" and who.grabs_with:
        modifier = _modifier(who, Asked("skill", "str", "athletics"))
        working = f"10 {signed(modifier)} Strength (Athletics)"
        if not who.npc:  # the name of an attack can give the stat block away
            working += f", for its {who.grabs_with}"
        return Rival(who, 10 + modifier, f"{who.name}, escape DC: {10 + modifier} ({working}).")
    if what in ("grapple", "escape"):
        better_dex = who.modifier("dex") > who.modifier("str")
        ability = "dex" if who.unarmored_monk and better_dex else "str"
        number = 8 + who.modifier(ability) + who.proficiency_bonus
        working = (
            f"8 {signed(who.modifier(ability))} {full_ability(ability).title()} "
            f"{signed(who.proficiency_bonus)} Proficiency Bonus"
        )
        return Rival(who, number, f"{who.name}, grapple and shove DC: {number} ({working}).")
    dcs = who.spell_dcs
    if len(set(dcs.values())) != 1:
        each = ", ".join(f"{dc} with {full_ability(code).title()}" for code, dc in dcs.items())
        raise GameError(
            f"{who.name} has more than one spell save DC: {each}. Give the right one as `dc`."
            if dcs
            else f"{who.name} has no spell save DC. If its text states a DC, give that as `dc`."
        )
    number = next(iter(dcs.values()))
    return Rival(who, number, f"{who.name}, spell save DC: {number}.")


def _passive_perception(
    who: Creature, edge: Edge | None, facing: Creature | None
) -> tuple[int, str]:
    """SRD 5.2: 10 plus the Wisdom (Perception) check bonus, and 5 more with Advantage
    on such checks, 5 less with Disadvantage."""
    if is_condition_active(Condition.UNCONSCIOUS, sorted(who.conditions)):
        raise _CannotError(f"{who.name} is Unconscious and notices nothing.")
    modifier = _modifier(who, _PERCEPTION)
    good, bad = _edges(who, _PERCEPTION, facing=facing)
    better, worse = bool(good) or edge == "advantage", bool(bad) or edge == "disadvantage"
    shift = 5 * (better - worse)
    reasons = ", ".join([*good, *bad])
    label = f"{'Advantage' if better else 'Disadvantage'}{reasons and f', {reasons}'}"
    working = f"10 {signed(modifier)}{f' {signed(shift)} for {label}' if shift else ''}"
    return 10 + modifier + shift, working


# ── the whole call ───────────────────────────────────────────────────────────


async def make(
    campaign: Campaign,
    *,
    names: str | Sequence[str],
    kind: Kind,
    name: str,
    ability: str | None,
    dc: int | None,
    against: str | Sequence[str] | None,
    against_with: str | None,
    against_edge: Edge | None,
    advantage: bool,
    disadvantage: bool,
    bonus: str | None,
    rng: random.Random,
) -> str:
    asked = _asked(kind, name, ability)
    if against is None and (against_with or against_edge):
        raise GameError("`against_with` and `against_edge` need `against`: whose numbers are they?")
    if against is not None and dc is not None:
        raise GameError("Give either `dc` or `against`, not both.")
    ours = [names] if isinstance(names, str) else list(names)
    theirs = [against] if isinstance(against, str) else list(against or ())
    what = _against_what(against_with, asked) if theirs else None
    said: dict[Edge, bool] = {"advantage": advantage, "disadvantage": disadvantage}
    edges = [edge for edge, given in said.items() if given]
    # A fight whose record is broken must not stop the heroes who aren't in it.
    beside = _beside_the_fight([*ours, *theirs], campaign)
    async with nullcontext() if beside else fights.as_it_stands(campaign) as battle:
        actors, absent = _everyone(ours, campaign, battle)
        others, missing = _everyone(theirs, campaign, battle)
        _leave_to_the_fight(asked, what, actors, others, battle)
        auras: list[str] = []
        if asked.kind == "saving_throw":
            actors, auras = _protected(actors, campaign, battle)
        rivals, unmoved = _each(
            others, lambda who: _rival(who, what or "", against_edge, rng, _sole(actors))
        )
        facing = _sole([rival.who for rival in rivals])
        rolls, idle = _each(actors, lambda who: _roll(who, asked, edges, rng, what, facing, bonus))
        told = (
            [_plain(roll, dc) for roll in rolls]
            if what is None
            else _compared(rolls, asked, rivals, what)
        )
        lines = [
            *(rival.text for rival in rivals),
            *told,
            *absent,
            *missing,
            *unmoved,
            *idle,
            *auras,
            *_remarks([r.who for r in rolls], asked, [r.who for r in rivals], what, battle),
        ]
        return "\n".join(dict.fromkeys(filter(None, lines)))


def _sole(those: Sequence[Creature]) -> Creature | None:
    return those[0] if len(those) == 1 else None


def _plain(roll: Roll, dc: int | None) -> str:
    if dc is None:
        ending = "" if roll.total is None else " No DC was given: compare it with your own."
        return f"{roll.text}.{ending}"
    return f"{roll.text}, {_outcome(roll, dc)} against DC {dc}."


def _outcome(roll: Roll, dc: int) -> str:
    return "success" if _meets(roll, dc) else "failure"


def _meets(roll: Roll, dc: int) -> bool:
    return roll.total is not None and roll.total >= dc


def _compared(
    rolls: Sequence[Roll], asked: Asked, rivals: Sequence[Rival], what: str | Asked
) -> list[str]:
    """Everyone's roll against the numbers of the others."""
    judge: Callable[[Roll, Sequence[Rival]], tuple[str, bool]] = _measured
    if _hides(asked, what):
        judge = _hidden
    elif _seeks(asked, what):
        judge = _found
    judged = [judge(roll, rivals) for roll in rolls]
    lines = [line for line, _ in judged]
    if len(rolls) > 1:
        won = sum(good for _, good in judged)
        lines.append(f"{won} of {len(rolls)} succeed{' against all of them' * (len(rivals) > 1)}.")
    if judge is _measured and isinstance(what, Asked):
        lines.append(
            "SRD 5.2 has no opposed checks, so this contest is the game master's call: the other "
            "side's total is the DC, and a tie is a success."
        )
    return lines


def _hides(asked: Asked, what: str | Asked | None) -> bool:
    return asked.skill == "stealth" and (what == _PASSIVE or _is_roll_of("perception", what))


def _seeks(asked: Asked, what: str | Asked | None) -> bool:
    return asked.skill == "perception" and _is_roll_of("stealth", what)


def _is_roll_of(skill: str, what: str | Asked | None) -> bool:
    return isinstance(what, Asked) and what.skill == skill


def _measured(roll: Roll, rivals: Sequence[Rival]) -> tuple[str, bool]:
    each = "; ".join(
        f"{_outcome(roll, r.number)} against {r.who.name}'s {r.number}" for r in rivals
    )
    return f"{roll.text}, {each}.", all(_meets(roll, r.number) for r in rivals)


def _hidden(roll: Roll, watchers: Sequence[Rival]) -> tuple[str, bool]:
    """SRD 5.2 Hide: the check has DC 15, and its total is the DC of a Wisdom
    (Perception) check to find who hides."""
    if roll.total is None or roll.total < HIDE_DC:
        return f"{roll.text}, failure against DC {HIDE_DC}: not hidden.", False
    finds = [w for w in watchers if w.number >= roll.total]
    each = "; ".join(
        f"{w.who.name}'s {w.number} {'finds' if w in finds else 'does not find'} them"
        for w in watchers
    )
    text = (
        f"{roll.text}, success against DC {HIDE_DC}. The DC to find them is {roll.total}: {each}. "
        f"For a search later, roll perception with `dc` {roll.total}"
        f"{' and disadvantage, for the Cloak of Elvenkind' if roll.who.cloaked else ''}."
    )
    return text, not finds


def _found(roll: Roll, hiders: Sequence[Rival]) -> tuple[str, bool]:
    each, good = [], True
    for hider in hiders:
        name, number = hider.who.name, hider.number
        if number < HIDE_DC:
            each.append(f"{name} isn't hidden, as {number} is below DC {HIDE_DC} to hide")
        else:
            each.append(f"{_outcome(roll, number)} against DC {number} to find {name}")
            good = good and _meets(roll, number)
    return f"{roll.text}: {'; '.join(each)}.", good


# ── what a fight decides, and what is left to say ────────────────────────────


def _leave_to_the_fight(
    asked: Asked,
    what: str | Asked | None,
    actors: Sequence[Creature],
    rivals: Sequence[Creature],
    battle: Battle | None,
) -> None:
    """Refuse what fight_action rolls itself, with its consequences."""
    if both := {who.entity_id for who in actors if who.entity_id} & {w.entity_id for w in rivals}:
        name = next(who.name for who in actors if who.entity_id in both)
        raise GameError(f"{name} can't be on both sides of one check.")
    if battle is None:
        return
    # Only the players' side hides by fight_action: monsters take their turns on their own.
    if asked.skill == "stealth" and (hider := _of_the_players(actors, battle)):
        raise GameError(
            f"{hider.name} is in the fight: hide there with fight_action hide, which rolls "
            "Stealth and keeps who is hidden."
        )
    if _is_roll_of("stealth", what) and (hider := _of_the_players(rivals, battle)):
        raise GameError(
            f"{hider.name} is in the fight, where only fight_action hide hides them. Its reply "
            "has the Stealth total: give that as `dc`."
        )
    if (
        what in ("grapple", "escape", "spell")
        and any(who.combatant for who in actors)
        and any(who.combatant for who in rivals)
    ):
        raise GameError(
            "In a fight call fight_action: grapple, shove, escape_grapple or cast_spell. It rolls "
            "this and applies what follows."
        )


def _of_the_players(those: Iterable[Creature], battle: Battle) -> Creature | None:
    return next(
        (w for w in those if w.combatant and battle.controlled(battle.view, w.entity_id or "")),
        None,
    )


def _remarks(
    actors: Sequence[Creature],
    asked: Asked,
    rivals: Sequence[Creature],
    what: str | Asked | None,
    battle: Battle | None,
) -> list[str]:
    theirs = _PERCEPTION if what == _PASSIVE else what
    rolls: list[tuple[Creature, Asked, str | Asked | None]] = [(w, asked, what) for w in actors]
    if isinstance(theirs, Asked):
        rolls += [(who, theirs, None) for who in rivals]
    notes = [*dict.fromkeys(who.origin for who in (*actors, *rivals) if who.origin)]
    if battle is not None:
        notes.append(_its_action(actors, asked, battle))
        notes += [
            f"{who.name} isn't in the fight: this is the stat block alone."
            for who in (*actors, *rivals)
            if who.entity_id is None
        ]
    if asked.skill == "stealth":
        notes += [
            f"The fight doesn't know that {who.name} hides. If it does, make_ruling gives it the "
            "invisible condition."
            for who in actors
            if who.combatant
        ]
    for who, test, facing in rolls:
        if test.kind != "saving_throw":
            for state, sense in (("blinded", "sight"), ("deafened", "hearing")):
                if state in who.conditions:
                    notes.append(
                        f"{who.name} is {state.title()}: a check that needs {sense} fails."
                    )
        if not _fails_at_once(who, test):
            notes += _uncounted(who, test, facing)
    return [*notes, *_one_by_one(actors, asked, rivals, what)]


def _one_by_one(
    actors: Sequence[Creature],
    asked: Asked,
    rivals: Sequence[Creature],
    what: str | Asked | None,
) -> list[str]:
    """What is between two creatures, and so not counted when one side is several."""
    notes = []
    if len(rivals) > 1:
        if what == "influence" and any(who.hero for who in actors):
            edge = {"friendly": "Advantage", "hostile": "Disadvantage"}
            notes = [
                f"Not counted: {other.name} is {other.attitude.title()}, which gives "
                f"{edge[other.attitude]}. Roll against that one alone."
                for other in rivals
                if other.attitude in edge
            ]
        notes += [
            f"Not counted: {who.name} has Advantage against {other.name}, whom they Charmed. Roll "
            "against that one alone."
            for who in actors
            for other in rivals
            if _charms(who, asked, other)
        ]
    hiders = actors if _hides(asked, what) else rivals if _seeks(asked, what) else ()
    if len(hiders) > 1:
        notes += [
            f"Not counted: the others have Disadvantage to perceive {who.name}, who wears a Cloak "
            "of Elvenkind. Roll for that one alone."
            for who in hiders
            if who.cloaked
        ]
    return notes


def _its_action(actors: Sequence[Creature], asked: Asked, battle: Battle) -> str:
    """The server spends no action on a check, so it says when one is due."""
    action = _ACTION_OF.get(asked.skill or "")
    acting = [
        w for w in actors if w.combatant and battle.controlled(battle.view, w.entity_id or "")
    ]
    if action is None or not acting:
        return ""
    current = battle.current()
    waiting = [who.name for who in acting if who.entity_id != current.entity_id]
    said = [f"In a fight, this check is the {action} action."]
    if waiting:
        said.append(
            f"It is {battle.names[current.entity_id]}'s turn: count the roll of "
            f"{', '.join(waiting)} only if it takes no action."
        )
    if len(waiting) < len(acting):
        name = battle.names[current.entity_id]
        said.append(
            f"It takes {name}'s action, which the server hasn't spent: after a move and a Bonus "
            "Action, call fight_action end_turn."
            if current.action_available
            else f"{name} has none left: count the roll only if it takes no action."
        )
    return " ".join(said)


def _uncounted(who: Creature, asked: Asked, what: str | Asked | None) -> list[str]:
    """The bonuses, Advantage and Disadvantage that hang on something only the table knows."""
    counted = {change.source for change, _ in _counted(who, asked)}
    counted |= {"Danger Sense", "Remarkable Athlete"}
    if what == "spell":
        counted |= {*who.against_spells}
    if what == "escape":
        counted.add("Powerful Build")
    test = "saving throw" if asked.kind == "saving_throw" else "check"
    gives = re.compile(rf"(?:dvantage on|\+\d+ bonus to) [^.]*(?:{test}|D20 Test)")
    notes = []
    for name, text in who.traits.items():
        if name in counted:
            continue
        for sentence in re.split(r"(?<=\.)\s+|\n+", plain(text, Speaker(name=who.name))):
            if gives.search(sentence) and _is_about(sentence, asked):
                # A trait's name can give an NPC away: a "Vampire Weakness".
                what_of = (
                    f"(for the game master): a trait of {who.name}'s."
                    if who.npc
                    else f": {who.name}'s {name}."
                )
                gap = " " if who.npc else ""
                notes.append(f"Not counted, as it depends{gap}{what_of} {sentence}")
    return notes


def _is_about(sentence: str, asked: Asked) -> bool:
    """Whether a rule on checks or saving throws is one for this roll, and for whoever
    makes it."""
    if sentence.startswith(("The target", "Other creatures")):
        return False
    if any(
        state in sentence and asked.ability not in abilities
        for state, abilities in _ENDED_BY.items()
    ):
        return False
    skills = {slug for slug, title in SKILL_DISPLAY_NAMES.items() if title in sentence}
    if skills:
        return asked.skill in skills
    abilities = {code for code, name in ABILITY_ALIASES.items() if name.title() in sentence}
    return not abilities or asked.ability in abilities


__all__ = ["MAX_CREATURES", "Edge", "Kind", "make"]
