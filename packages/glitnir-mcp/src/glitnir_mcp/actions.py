"""From what a player says to what the engine takes: one action as an intent."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Any, Literal, cast, get_args

from dnd5e_engine import (
    CastOption,
    GridScene,
    LiveCombatView,
    PlayerIntent,
    cast_options,
    cell_id,
    parse_cell,
    resolved_feature_activities,
)
from dnd5e_engine.activities.conjuration import CONSTRUCTS, SUMMONS
from dnd5e_engine.activities.teleport import TELEPORT_FEATURES, TELEPORT_SPELLS, Teleport
from dnd5e_engine.areas import area_activity, area_template, creature_count
from dnd5e_engine.events import DamageType, IntentType
from dnd5e_engine.rest import SLOTLESS_CAST_COUNTER_PREFIX
from dnd5e_engine.rules.conditions import conditions_block_actions
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.spellcasting import (
    attack_count,
    counted_activity,
    creatures_affected,
    follows_a_hit,
    only_on_its_caster,
)
from dnd5e_engine.types.combat import Combatant

from glitnir_mcp import picks, srd
from glitnir_mcp.errors import GameError
from glitnir_mcp.items import kind_of
from glitnir_mcp.names import matching, several
from glitnir_mcp.srd import key

Action = Literal[
    "attack",
    "cast_spell",
    "use_item",
    "use_feature",
    "move",
    "dash",
    "dodge",
    "disengage",
    "hide",
    "help",
    "grapple",
    "shove",
    "stand_up",
    "escape_grapple",
    "drop_concentration",
    "end_turn",
    "react",
    "no_reaction",
]

UNARMED = "unarmed-strike"
_TOO_LONG = frozenset({"minute", "hour", "day"})
# Reactions the engine resolves as the action of the caster's next turn.
_ANSWERS = frozenset({"hellish-rebuke"})
# Spells whose choice is the shape of the area alone: the numbers are the same,
# and the first will do when the player says nothing.
_SHAPES = frozenset(
    {
        "blade-barrier",
        "freezing-sphere",
        "prismatic-wall",
        "wall-of-fire",
        "wall-of-ice",
        "wall-of-thorns",
        "wind-wall",
    }
)
_ENCHANTS_A_WEAPON = "magic-weapon"
_AIMED_KINDS = frozenset({"attack", "damage", "heal", "save"})
_ON_THE_MAP = frozenset({"cast_spell", "move", "use_feature", "use_item"})
_WITH_A_SAVE = frozenset({"cast_spell", "use_feature", "use_item"})
_AT_A_POINT = frozenset({"circle", "cube", "cylinder", "sphere", "square"})
NOT_PLAYED = (
    "The rules engine can't work out {}. Tell what happens from its text, which get_srd_entry "
    "gives, and record Hit Points and conditions with make_ruling."
)
# SRD 5.2: the spells whose text names the types of creature they affect.
_ONLY_ON = {
    "animal-friendship": ("beast",),
    "calm-emotions": ("humanoid",),
    "charm-person": ("humanoid",),
    "dominate-beast": ("beast",),
    "dominate-person": ("humanoid",),
    "hold-person": ("humanoid",),
}
# Spells that fill an area, of which the engine plays the save of one creature.
ONE_OF_ITS_AREA = frozenset(
    {
        "blade-barrier",
        "confusion",
        "conjure-celestial",
        "spirit-guardians",
        "stinking-cloud",
        "wall-of-fire",
        "wall-of-thorns",
        "wind-wall",
    }
)
_NAMES_ITS_TARGET = {
    "grapple": "who to grapple",
    "help": "the foe next to the hero that an ally will attack, or who is dying there, to "
    "stabilize them, or whom a spell holds there, to free them",
    "shove": "who to shove",
}
# Features that change a roll, an attack or the turn itself, for which the engine has no rule
# and no other tool a place.
_NO_PLACE = frozenset(
    {
        "brutal-strike",
        "frenzy",
        "patient-defense",
        "quickened-spell",
        "reckless-attack",
        "sacred-weapon",
        "steady-aim",
        "step-of-the-wind",
        "stunning-strike",
    }
)
# What the engine does by itself with a feature that a player may want to use.
_BY_ITSELF = {
    "sneak-attack": "It counts by itself, once a turn, on a hit that qualifies: with a Finesse or "
    "a Ranged weapon, and with Advantage, or without Disadvantage and with an ally within 5 ft of "
    "the target who isn't Incapacitated. The story says when it did, so never add its dice again",
    **dict.fromkeys(
        ("extra-attack", "two-extra-attacks", "three-extra-attacks"),
        "It counts by itself: use attack again while the Attack action has attacks left",
    ),
    "potent-cantrip": "It counts by itself with every cantrip",
    "sculpt-spells": "Name whom it protects in `spare` as the spell is cast",
}
_STRIKES = frozenset({"attack", "grapple", "shove"})
_CREATURES = frozenset({"ally", "any", "creature", "creatureOrObject", "enemy", "willing"})


@dataclass(frozen=True)
class Request:
    """What the assistant asked for, still in the player's words."""

    action: Action
    targets: tuple[str, ...] = ()
    weapon: str | None = None
    spell: str | None = None
    item: str | None = None
    feature: str | None = None
    option: str | None = None
    slot_level: int | None = None
    amount: int | None = None
    damage_type: str | None = None
    form: str | None = None
    cell: str | None = None
    bonus_action: bool = False
    two_handed: bool = False
    knock_out: bool = False
    push: bool = False
    preview: bool = False
    # Whom an area leaves out, and which friends choose to fail their saving throw.
    spare: tuple[str, ...] | None = None
    willing: tuple[str, ...] = ()


@dataclass(frozen=True)
class Scene:
    """Who is where, for reading a request."""

    view: LiveCombatView
    grid: GridScene
    ground: GridTopology
    names: dict[str, str]
    actor: Combatant
    equipment: tuple[str, ...]
    spells: tuple[str, ...]
    # The Beasts picked for Wild Shape. An older character has none recorded.
    forms: tuple[str, ...]
    # The spells a feature lets the character cast without a slot on themself alone.
    on_oneself: frozenset[str]
    features: tuple[str, ...]

    def casts_free(self, spell: str) -> bool:
        """Whether the one whose turn it is can cast ``spell`` without a slot now."""
        counters = self.view.custom_counters_by_entity.get(self.actor.entity_id, {})
        spent = counters.get(f"{SLOTLESS_CAST_COUNTER_PREFIX}{spell}", {}).get("spent", 0)
        return spell in self.actor.at_will_casts or spent < self.actor.slotless_casts.count(spell)

    def casts_on_oneself(self, spell: str) -> bool:
        return spell in self.on_oneself and spell in self.actor.at_will_casts

    @property
    def friends(self) -> set[str]:
        """The side of the one whose turn it is, themself and what it summoned included."""
        view, me = self.view, self.actor.entity_id
        side = view.party_ids if me in view.party_ids else view.encounter_ids
        return side | {i for i, summon in view.summons.items() if summon.owner_id in side}

    def level_ground(self) -> GridTopology:
        """The same map with all of its ground at one height."""
        return GridTopology(self.grid.model_copy(update={"elevation_ft": {}, "stairs": []}))

    def behind(self, there: str, places: Mapping[str, str]) -> dict[str, list[str]]:
        """The names of the ``places`` that nobody sees from ``there``, by what hides them."""
        hidden = {n: at for n, at in places.items() if not self.ground.has_line_of_sight(there, at)}
        if not hidden or not self.ground.has_heights:
            return {"a wall": [*hidden]} if hidden else {}
        level = self.level_ground()
        by: dict[str, list[str]] = {}
        for name, at in hidden.items():
            what = "higher ground" if level.has_line_of_sight(there, at) else "a wall"
            by.setdefault(what, []).append(name)
        return by

    def in_the_way(self) -> tuple[set[str], set[str]]:
        """The cells of enemies, which the engine walks round, and of those who can't act,
        which it walks over as over rough ground. It walks through friends."""
        view, me = self.view, self.actor.entity_id
        side = view.party_ids if me in view.party_ids else view.encounter_ids
        enemies: set[str] = set()
        slow: set[str] = set()
        for other in view.initiative:
            if other.is_alive and other.entity_id not in side:
                down = conditions_block_actions([c.condition for c in other.conditions])
                (slow if down else enemies).add(view.actor_zone[other.entity_id])
        return enemies, slow


def build_intent(request: Request, scene: Scene) -> PlayerIntent:
    """The engine's intent. Raises ``GameError`` for a request that names
    something that isn't there; the rules themselves stay the engine's."""
    if (request.cell or request.preview) and request.action not in _ON_THE_MAP:
        raise GameError(f"{request.action} takes no `cell` and no `preview`. Leave them out.")
    if (request.spare or request.willing) and request.action not in _WITH_A_SAVE:
        raise GameError(f"{request.action} takes no `spare` and no `willing`. Leave them out.")
    targets = _called(request.targets, scene)
    if dead := [scene.names[i] for i in targets if i in scene.view.dead_ids]:
        _check_wanted_dead(request, dead)
    if not targets and request.action in _NAMES_ITS_TARGET:
        raise GameError(f"Name in `targets` {_NAMES_ITS_TARGET[request.action]}.")
    fields: dict[str, Any] = {
        "target_id": targets[0] if targets else None,
        "target_ids": targets if len(targets) > 1 else None,
        "use_bonus_action": request.bonus_action,
        "damage_type": _damage_type(request.damage_type),
        "excluded_target_ids": None if request.spare is None else _called(request.spare, scene),
        "willing_target_ids": _willing(request, scene),
    }
    write = _FIELDS.get(request.action)
    if write is not None:
        fields |= write(request, scene, targets)
    kind = "pass" if request.action == "end_turn" else request.action
    return PlayerIntent(intent_type=cast(IntentType, kind), **fields)


def _check_wanted_dead(request: Request, dead: list[str]) -> None:
    """Refuse to strike the dead, which the engine would spend the turn on. A spell such
    as Gentle Repose is for them, and an area may be aimed at where one lies."""
    if request.action == "cast_spell":
        spell = srd.library().get_spell(srd.find("spells", request.spell or ""))
        if spell is None or _lands_on_a_cell("spells", spell.slug, None):
            return
        if not {a.kind for a in spell.activities} & {"attack", "damage", "save"}:
            return
    elif request.action not in _STRIKES and "flurry" not in srd.key(
        f"{request.feature} {request.option}"
    ):
        return
    raise GameError(f"{_listed(dead)}: dead already. Name someone who still stands.")


def _called(names: tuple[str, ...], scene: Scene) -> tuple[str, ...]:
    return tuple(find_creature(name, scene.view, scene.names) for name in names)


def _willing(request: Request, scene: Scene) -> tuple[str, ...]:
    """SRD 5.2 Saving Throws: "If you don't want to resist the effect, you can choose to
    fail the save without rolling." The players choose so for their own side alone."""
    willing = _called(request.willing, scene)
    if foes := [scene.names[i] for i in willing if i not in scene.friends]:
        raise GameError(f"{_listed(foes)}: only a friend can be `willing`. A foe rolls its save.")
    return willing


def find_creature(name: str, view: LiveCombatView, names: dict[str, str]) -> str:
    """The id of the creature called ``name``; "goblin" will do when only one
    goblin still stands. Whoever stands comes before the fallen, but for a full name."""
    here = {c.entity_id: names.get(c.entity_id, c.name) for c in view.initiative}
    out = view.dead_ids | view.knocked_out_ids
    standing = {i: title for i, title in here.items() if i not in out}
    exact = [i for i, title in here.items() if key(name) in (key(title), key(i))]
    found = exact or matching(name, standing) or matching(name, here)
    if len(found) > 1:
        raise several(name, [here[i] for i in found])
    if not found:
        raise GameError(
            f"Nobody here is called {name[:60]!r}. In this fight: {', '.join(here.values())}."
        )
    return found[0]


def _damage_type(name: str | None) -> str | None:
    if name is None or name.lower() in get_args(DamageType):
        return name.lower() if name else None
    raise GameError(f"No damage type {name[:40]!r}. Types: {', '.join(get_args(DamageType))}.")


# ── each kind of action ──────────────────────────────────────────────────────


def _attack(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if not targets:
        raise GameError("Name the target of the attack.")
    if request.spell is not None:
        return _strike_again(request.spell, scene, targets[0])
    fields: dict[str, Any] = {"two_handed": request.two_handed, "knock_out": request.knock_out}
    block = stat_block_of(scene.view, scene.actor.entity_id)
    if block is not None:
        return fields | {"stat_block_action_id": _block_attack(request.weapon, block)}
    return fields | {"weapon_id": _carried_weapon(request.weapon, scene)}


def _strike_again(spell: str, scene: Scene, target: str) -> dict[str, Any]:
    """SRD 5.2 Spiritual Weapon: "As a Bonus Action on your later turns, you can move
    the force up to 20 feet and repeat the attack"."""
    slug, me = srd.find("spells", spell), scene.actor.entity_id
    force = next(
        (f for f in scene.view.constructs.values() if (f.owner_id, f.spell_id) == (me, slug)), None
    )
    if force is None:
        raise GameError(
            f"{srd.name_of('spells', slug)} isn't there to attack with. Use cast_spell to cast a "
            "spell."
        )
    there = scene.view.actor_zone[target]
    near = scene.ground.within_range(force.zone_id, there, 5)
    return {
        "spell_id": slug,
        "target_zone_id": force.zone_id if near else there,
        "use_bonus_action": True,
    }


def stat_block_of(view: LiveCombatView, entity_id: str) -> str | None:
    """The monster whose attacks this creature uses: a shape-shifted
    character's form, a summoned creature's stat block."""
    transformed = view.transformations.get(entity_id)
    if transformed is not None:
        return transformed.form_slug
    summoned = view.summons.get(entity_id)
    return summoned.stat_block_slug if summoned is not None else None


def block_attacks(block: str) -> dict[str, str]:
    """The attacks of a stat block, slug to name."""
    return {
        act.slug: act.name
        for act in srd.lookup("monsters", block).actions
        if any(activity.kind == "attack" for activity in act.activities)
    }


def _block_attack(weapon: str | None, block: str) -> str:
    attacks = block_attacks(block)
    wanted = (weapon or "").strip().casefold()
    for slug, name in attacks.items():
        if wanted in (slug, name.casefold()) or (not wanted and len(attacks) == 1):
            return slug
    raise GameError(f"Its attacks now are: {', '.join(attacks.values())}. Name one as `weapon`.")


def weapons_of(equipment: tuple[str, ...]) -> list[str]:
    return [slug for slug in dict.fromkeys(equipment) if srd.library().get_weapon(slug)]


def _carried_weapon(weapon: str | None, scene: Scene) -> str:
    carried = weapons_of(scene.equipment)
    if weapon is None:
        if len(carried) == 1:
            return _with_dice(carried[0])
    elif (slug := srd.find("items", weapon)) in (*carried, UNARMED):
        return _with_dice(slug)
    raise GameError(
        f"{scene.actor.name} can attack with: {_listed(map(srd.marked, [*carried, UNARMED]))}. "
        "Name one as `weapon`."
    )


def _with_dice(weapon: str) -> str:
    """``weapon``, unless its entry is the magic alone and leaves the weapon to choose."""
    if why := srd.without_a_base(weapon):
        raise GameError(f"No attack with that. {why}")
    return weapon


def _cast(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if request.spell is None:
        raise GameError(f"Name the spell. {scene.actor.name} knows: {_listed(scene.spells)}.")
    slug = srd.find("spells", request.spell)
    if slug not in scene.spells:
        raise GameError(
            f"{scene.actor.name} doesn't have {srd.name_of('spells', slug)} prepared. "
            f"Known: {_listed(scene.spells)}."
        )
    spell = srd.lookup("spells", slug)
    _check_castable(spell)
    fields: dict[str, Any] = {"form_id": _form(request)}
    if slug == _ENCHANTS_A_WEAPON:
        targets = targets or (scene.actor.entity_id,)
        fields |= {"weapon_id": _carried_weapon(request.weapon, scene), "target_id": targets[0]}
    if slug in CONSTRUCTS and not targets:
        raise GameError(f"Name in `targets` who {spell.name} attacks as it appears.")
    options = cast_options(spell)
    choice = _choice(request, options) if options and slug not in _SHAPES else request.option
    if choice is not None and options:
        fields |= {"activity_id": _option(choice, {o.id: o.name for o in options})}
    slot = _slot(request, spell.level, slug, scene)
    freely = slot in (None, spell.level) and scene.casts_on_oneself(slug)
    if freely or only_on_its_caster(spell):
        if targets not in ((), (scene.actor.entity_id,)):
            without = " without a slot" if freely else ""
            raise GameError(
                f"{scene.actor.name} casts {spell.name}{without} on themself only. Leave "
                "`targets` out."
            )
        targets = (scene.actor.entity_id,)
        fields |= {"target_id": targets[0]}
    # Of what a spell offers the engine does the one named, else the first. Some
    # offer a choice of effects, which one activity gives.
    done = fields.get("activity_id") or next((o.id for o in options), None)
    activity = done if done in {a.id for a in spell.activities} else None
    aim = _aim("spells", slug, request, scene, targets, activity)
    _check_types(slug, scene, targets)
    _check_count(spell, slot or spell.level, scene, targets, activity)
    return fields | aim | {"spell_id": slug, "slot_level": slot}


def _check_castable(spell: Any) -> None:
    if why := why_not_in_a_fight(spell):
        raise GameError(f"{why} Nothing was spent. {_instead_of(spell)}".rstrip())


def why_not_in_a_fight(spell: Any) -> str:
    """Why nobody casts the spell on their turn of a fight, from an item either, or ""."""
    casting = spell.casting_time
    if str(casting.unit) in _TOO_LONG:
        long = f"{casting.value} {casting.unit}{'s' if casting.value > 1 else ''}"
        return f"{spell.name} takes {long} to cast: too long for a fight."
    if str(casting.unit) == "reaction" and spell.slug not in _ANSWERS:
        return f"{spell.name} is a Reaction: on one's own turn it would only be wasted."
    if spell.slug == "true-strike":
        return "The rules engine doesn't play True Strike."
    return ""


def what_a_smite_needs(slug: str | None) -> str:
    """What comes before a spell that goes with a hit, or "" for any other."""
    spell = srd.library().get_spell(slug or "")
    needed = follows_a_hit(spell) if spell else None
    if spell is None or needed is None:
        return ""
    weapon = "a Melee weapon or an Unarmed Strike" if needed == "melee" else "a weapon"
    return (
        f"{spell.name} goes with a hit: attack with {weapon} first, and once that hits, cast it "
        "on the creature hit, before anything else."
    )


def _instead_of(spell: Any) -> str:
    if spell.slug == "true-strike":
        return "Use attack with the weapon instead, or let the caster choose another spell."
    if str(spell.casting_time.unit) != "reaction":
        return ""
    if spell.slug in ("shield", "counterspell"):
        return "When it would help, the fight stops and asks the player whether to cast it."
    return "These fights don't play it."


def _check_types(spell: str, scene: Scene, targets: tuple[str, ...]) -> None:
    allowed = _ONLY_ON.get(spell)
    if allowed is None:
        return
    for creature in scene.view.initiative:
        # A character has none here: every species of the SRD is Humanoid.
        kind = creature.creature_type or "humanoid"
        if creature.entity_id in targets and kind not in allowed:
            raise GameError(
                f"{srd.name_of('spells', spell)} affects only a {allowed[0].title()}, and "
                f"{scene.names[creature.entity_id]} is of the type {kind.title()}. Nothing was "
                "spent."
            )


def _check_count(
    spell: Any, level: int, scene: Scene, targets: tuple[str, ...], activity_id: str | None
) -> None:
    """The engine would leave out who is named beyond what the spell affects."""
    _check_rays(spell, level, scene, targets)
    if len(targets) > 1 and spell.slug in ONE_OF_ITS_AREA:
        raise GameError(
            f"The rules engine plays {spell.name} for one creature. Name that one in `targets`. "
            "The reply gives the text to apply to the others."
        )
    activities = [a for a in spell.activities if activity_id in (None, a.id)]
    if (
        len(targets) <= 1
        or not activities
        or area_activity(activities) is not None
        or attack_count(spell, cast_level=level, caster_level=scene.actor.character_level)
        or spell.slug in TELEPORT_SPELLS
    ):
        return
    counted = counted_activity(spell, activities)

    def most_at(cast_level: int) -> int:
        return creatures_affected(spell, counted, cast_level=cast_level) if counted else 1

    most = most_at(level)
    if len(targets) <= most:
        if counted and counted.kind != "damage" and len(set(targets)) < len(targets):
            raise GameError(f"{spell.name} affects each creature once. Name nobody twice.")
        return
    enough = next((at for at in range(level + 1, 10) if len(targets) <= most_at(at)), None)
    higher = f", or cast it with `slot_level` {enough}" if enough and spell.level else ""
    raise GameError(
        f"{spell.name} affects {most} creature{'s' if most > 1 else ''} here. Name at most "
        f"{most} in `targets`{higher}."
    )


def _check_rays(spell: Any, level: int, scene: Scene, targets: tuple[str, ...]) -> None:
    rays = attack_count(spell, cast_level=level, caster_level=scene.actor.character_level)
    if rays is not None and len(targets) > rays:
        raise GameError(
            f"{spell.name} makes {rays} attacks here. Name at most {rays} in `targets`: the same "
            "name twice sends two there."
        )


def _choice(request: Request, options: tuple[CastOption, ...]) -> str:
    """The option asked for. A spell that offers several does one of them, and
    which is the player's to say."""
    if request.option is None:
        raise GameError(
            f"The caster chooses one. Say which, as `option`: {_listed(o.name for o in options)}."
        )
    return request.option


def _slot(request: Request, level: int, slug: str, scene: Scene) -> int | None:
    """The slot to spend: the one asked for, else the lowest that will do. A
    Warlock's slots are all of one level, above most spells' own."""
    me = scene.actor.entity_id
    if request.slot_level is not None or level == 0 or scene.casts_free(slug):
        return request.slot_level
    pools = (scene.view.spell_slots_by_entity, scene.view.pact_slots_by_entity)
    open_slots = [at for pool in pools for at, left in pool.get(me, {}).items() if left > 0]
    return min((at for at in open_slots if at >= level), default=None)


def _form(request: Request) -> str | None:
    return None if request.form is None else picks.form(request.form)


def _use_item(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if request.item is None:
        raise GameError(f"Name the item. {scene.actor.name} carries: {_belongings(scene)}.")
    slug = srd.find("items", request.item)
    if slug not in scene.equipment:
        raise GameError(
            f"{scene.actor.name} doesn't carry {srd.name_of('items', slug)}. They carry: "
            f"{_belongings(scene)}."
        )
    entry = srd.lookup("items", slug)
    # Swinging a weapon is an attack, not a use of it.
    uses = [a for a in entry.activities if entry.item_kind != "weapon" or a.kind != "attack"]
    options = {a.id: a.name for a in uses}
    activity = _option(request.option, options)
    if cast := spell_cast_by(slug, activity):
        if why := why_not_in_a_fight(srd.lookup("spells", cast)):
            raise GameError(f"{why} Nothing was spent.")
        _check_types(cast, scene, targets)
    fields = {"item_id": slug, "charges_to_spend": request.amount, "activity_id": activity}
    if not targets and not request.cell and kind_of(entry) == "potion":
        return fields | {"target_id": scene.actor.entity_id}  # they drink it
    return fields | _aim("items", slug, request, scene, targets, activity)


def _use_feature(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if request.feature is None:
        raise GameError("Name the feature, such as second-wind.")
    slug, option = _feature_named(request.feature, scene)
    request = replace(request, option=request.option or option)
    _check_usable(slug, request, scene)
    usable = {activity for feature, activity in resolved_feature_activities() if feature == slug}
    feature = srd.lookup("features", slug)
    options = {a.id: a.name or feature.name for a in feature.activities if a.id in usable}
    activity = _option(request.option, options)
    if slug == "monks-focus" and activity is None:
        raise GameError(f"Say which way to use it, as `option`: {_listed(options.values())}.")
    aim: dict[str, Any] = {}
    if used := activity or next(iter(options), None):
        _check_damage_type(slug, used, request)
        aim = _aim("features", slug, request, scene, targets, used, called=options[used])
    form = _form(request)
    if slug == "wild-shape" and form and scene.forms and form not in scene.forms:
        raise GameError(
            f"{scene.actor.name} doesn't know the form {srd.name_of('monsters', form)}. Known: "
            f"{_listed(scene.forms)}."
        )
    return {
        "feature_id": slug,
        "activity_id": activity,
        "pool_points": request.amount,
        "form_id": form,
        **aim,
    }


def _check_usable(slug: str, request: Request, scene: Scene) -> None:
    """Refuse a feature the character has and nobody can use: one that counts by itself,
    one that is only a text, and an option of one that the engine doesn't play."""
    if slug not in scene.features:
        return  # the engine says that the character doesn't have it
    feature = srd.lookup("features", slug)
    called = feature.name
    if len(feature.activities) > 1 and request.option:
        called = request.option.partition(" (")[0]
    if srd.key(called).replace(" ", "-") in _NO_PLACE:
        raise GameError(
            f"These fights don't play {called}, and no other tool can. Nothing was spent: say so, "
            "and let the player choose something else."
        )
    if slug in _BY_ITSELF:
        raise GameError(f"{feature.name} is no action. {_BY_ITSELF[slug]}.")
    if not feature.activities:
        raise GameError(
            f"{feature.name} is no action. Where the story and the sheet don't show that it "
            f"counted, apply its text yourself: {srd.text_of('features', slug)}"
        )
    usable = {activity for name, activity in resolved_feature_activities() if name == slug}
    wanted = srd.key(request.option or "")
    unplayed = [a.name for a in feature.activities if usable and a.id not in usable]
    if wanted and wanted in map(srd.key, unplayed):
        raise GameError(
            f"{NOT_PLAYED.format(f'{request.option} of {feature.name}')} Nothing was spent."
        )


def _check_damage_type(slug: str, activity_id: str, request: Request) -> None:
    """SRD 5.2 Divine Spark: "Necrotic or Radiant damage (your choice)". A Dragonborn's
    ancestry has chosen for the Breath Weapon."""
    if request.damage_type is not None or slug == "breath-weapon":
        return
    activity = next(a for a in srd.lookup("features", slug).activities if a.id == activity_id)
    parts = activity.damage.parts if activity.kind in ("damage", "save") else []
    for part in parts:
        if len(part.types) > 1:
            raise GameError(
                f"The player chooses the damage: name it as `damage_type`, {_listed(part.types)}."
            )


def _feature_named(name: str, scene: Scene) -> tuple[str, str | None]:
    """The feature, and the option of it when ``name`` is one: Flurry of Blows is a
    way to use a Monk's Focus."""
    wanted = srd.key(name)
    try:
        found = srd.find("features", name)
        # Two classes have a Channel Divinity.
        own = (s for s in scene.features if srd.key(srd.name_of("features", s)) == wanted)
        return found if found in scene.features else next(own, found), None
    except GameError:
        for slug in scene.features:
            for activity in srd.lookup("features", slug).activities:
                if wanted and wanted == srd.key(activity.name):
                    return slug, activity.name
        if inside := [slug for slug in srd.features_with(name) if slug in scene.features]:
            return inside[0], None
        raise


def _option(option: str | None, options: dict[str, str]) -> str | None:
    """The id behind an option's name. With one way to use it there is nothing
    to choose; with several the assistant must say which."""
    if option is None:
        if len(options) <= 1:
            return None
        raise GameError(f"Say which way to use it, as `option`: {_listed(options.values())}.")
    wanted = option.strip().casefold()
    exact = [i for i, name in options.items() if wanted == name.casefold()]
    close = exact or [i for i, name in options.items() if wanted in name.casefold()]
    if not options:
        raise GameError("There is only one way to use it. Leave `option` out.")
    if len(close) != 1:
        raise GameError(f"The ways to use it are: {_listed(options.values())}.")
    return close[0]


def _aim(
    category: srd.Category,
    slug: str,
    request: Request,
    scene: Scene,
    targets: tuple[str, ...],
    activity_id: str | None = None,
    *,
    called: str = "",
) -> dict[str, Any]:
    """The cell it is used on. Refuses something that must be aimed and isn't, which
    the engine would spend on nobody, and a cell or a name it would ignore."""
    name = srd.name_of(category, slug)
    what = name if called in ("", name) else f"{name} ({called})"
    cell = _named_cell(request.cell, scene.grid) if request.cell else None
    teleport = _teleport_of(category, slug, activity_id)
    if teleport is not None:
        _check_teleport(what, teleport, cell, scene, targets)
        return {"target_zone_id": cell}
    lands = _lands_on_a_cell(category, slug, activity_id)
    if cell is not None and not lands:
        raise GameError(f"{what} isn't aimed at a cell. Leave `cell` out: `targets` says who.")
    if cell is not None and targets and not _works_out_its_cell(category, slug, activity_id):
        raise GameError(
            f"The rules engine doesn't work out whom the area of {what} catches. Name its `cell` "
            "without `targets`, and apply the text to those in it."
        )
    if cell is None and not targets and _needs_target(category, slug, activity_id):
        place = ", or the `cell` it is aimed at" if lands else ""
        raise GameError(f"Name in `targets` who {what} affects, or who it is aimed at{place}.")
    return {"target_zone_id": cell}


def _teleport_of(category: srd.Category, slug: str, activity_id: str | None) -> Teleport | None:
    if category == "features":
        return TELEPORT_FEATURES.get(slug)
    if category == "items" and (spell := spell_cast_by(slug, activity_id)) is not None:
        slug = spell
    return TELEPORT_SPELLS.get(slug)


def spell_cast_by(item: str, activity_id: str | None) -> str | None:
    """The spell a use of the item casts."""
    for activity in srd.lookup("items", item).activities:
        if activity.kind == "cast" and activity_id in (None, activity.id):
            spell = srd.library().get_spell_by_uuid(activity.spell.uuid)
            return spell.slug if spell is not None else None
    return None


def _check_teleport(
    what: str, teleport: Teleport, cell: str | None, scene: Scene, targets: tuple[str, ...]
) -> None:
    who = scene.actor.name
    if cell is None:
        seen = f" that {who} can see" if teleport.seen else ""
        raise GameError(
            f"Say where to: a free `cell`{seen} within {teleport.range_ft} ft, such as 7,5."
        )
    view, me = scene.view, scene.actor.entity_id
    others = [target for target in targets if target != me]
    if others and not teleport.takes_a_companion:
        raise GameError(f"{what} takes nobody along. Leave `targets` out.")
    here = view.actor_zone[me]
    if len(others) > 1 or any(
        other not in scene.friends
        or other in view.dead_ids
        or not scene.ground.within_range(here, view.actor_zone[other], 5)
        for other in others
    ):
        raise GameError(
            f"{' and '.join(scene.names[other] for other in others)} can't come along: {what} "
            f"takes one living friend within 5 ft of {who}. Name one such in `targets`, or nobody."
        )


def _spell_or_own(
    category: srd.Category, slug: str, activity_id: str | None
) -> tuple[srd.Category, Any, list[Any]]:
    """The entry whose text says what a use does, which for an item can be the spell it
    casts, and its activities that the use can mean."""
    if category == "items" and (spell := spell_cast_by(slug, activity_id)) is not None:
        category, slug, activity_id = "spells", spell, None
    entry = srd.lookup(category, slug)
    return category, entry, [a for a in entry.activities if activity_id in (None, a.id)]


def _works_out_its_cell(category: srd.Category, slug: str, activity_id: str | None) -> bool:
    """Whether the engine does something with the creatures at the cell it lands on. Of
    a Silence or a Stinking Cloud it knows only that there is one."""
    _, entry, activities = _spell_or_own(category, slug, activity_id)
    if entry.slug in CONSTRUCTS or entry.slug in SUMMONS:
        return True
    area = area_activity(activities)
    return area is not None and area_template(area) is not None


def _lands_on_a_cell(category: srd.Category, slug: str, activity_id: str | None) -> bool:
    """Whether a cell can say where it appears or what it is aimed at: a conjured
    thing, or an area that doesn't simply surround its user. Not one the grid can't
    show, whose numbers the engine works out for the creature named (a wall), nor one
    that is a single creature's (Phantasmal Force)."""
    category, entry, activities = _spell_or_own(category, slug, activity_id)
    if entry.slug in CONSTRUCTS or entry.slug in SUMMONS:
        return True
    for activity in activities:
        if creature_count(activity) == 1:
            continue
        area = area_template(activity)
        reach = str((entry.range if category == "spells" else activity.range).units)
        if area is None:
            # Fog Cloud's size is a formula, and the table plays the fog.
            shape = activity.target.template.type if activity.kind == "utility" else ""
            placed = shape in _AT_A_POINT and reach == "ft"
        else:
            placed = area.shape != "emanation" and (area.directional or reach in ("ft", "mi"))
        if placed:
            return True
    return False


def _needs_target(category: srd.Category, slug: str, activity_id: str | None) -> bool:
    entry = srd.lookup(category, slug)
    if slug == "monks-focus":
        return False  # Its strikes come after, each an attack of its own.
    if entry.activities and entry.activities[0].kind == "attack":
        return True
    on_the_user = category == "spells" and str(entry.range.units) == "self"
    # A harmful spell with range Self still needs its victims: Burning Hands,
    # Spirit Guardians.
    for activity in entry.activities:
        if activity_id not in (None, activity.id):
            continue
        if activity.kind == "cast":
            spell = srd.library().get_spell_by_uuid(activity.spell.uuid)
            if spell is not None and _needs_target("spells", spell.slug, None):
                return True
            continue
        affects = activity.target.affects.type
        if on_the_user and activity.kind not in ("damage", "save"):
            continue
        if activity.kind in _AIMED_KINDS and affects != "self":
            return True
        if activity.kind in ("check", "utility") and affects in _CREATURES:
            return True
    return False


def _belongings(scene: Scene) -> str:
    return _listed(map(srd.marked, scene.equipment))


def _listed(values: Any) -> str:
    return ", ".join(dict.fromkeys(values)) or "nothing"


def _shove(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    return {"shove_push": request.push}


# ── moving ───────────────────────────────────────────────────────────────────


def _move(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if request.cell:
        return {"target_zone_id": _named_cell(request.cell, scene.grid), "target_id": None}
    if not targets:
        raise GameError("Say where to move: a `cell` such as 7,5, or a creature as `targets`.")
    return {"target_zone_id": _cell_toward(targets[0], scene), "target_id": None}


def _named_cell(cell: str, grid: GridScene) -> str:
    column, _, row = cell.replace(" ", "").strip("()").partition(",")
    if not column.isdecimal() or not row.isdecimal():
        raise GameError(f"Can't read the cell {cell[:20]!r}. Write it as column,row, like 7,5.")
    if int(column) >= grid.width or int(row) >= grid.height:
        raise GameError(f"The map runs from 0,0 to {grid.width - 1},{grid.height - 1}.")
    named = cell_id(int(column), int(row))
    if named in grid.blocked_cells:
        raise GameError(f"{named} is a wall.")
    return named


def _cell_toward(target: str, scene: Scene) -> str:
    """How far this turn's movement goes on the cheapest way to a free cell next
    to the target."""
    view, me = scene.view, scene.actor.entity_id
    here, there = view.actor_zone[me], view.actor_zone[target]
    ground = scene.ground
    if ground.within_range(here, there, 5) and ground.has_line_of_sight(here, there):
        raise GameError(f"{scene.actor.name} is already next to {scene.names[target]}.")
    taken = {view.actor_zone[c.entity_id] for c in view.initiative if c.is_alive}
    enemies, slow = scene.in_the_way()
    column, row = parse_cell(there)
    around = [cell_id(column + x, row + y) for x in (-1, 0, 1) for y in (-1, 0, 1)]
    beside = [
        cell
        for cell in around
        if ground.is_adjacent(there, cell) and ground.has_line_of_sight(there, cell)
    ]
    ways = [
        ground.shortest_path(here, cell, avoid=enemies, slow=slow)
        for cell in beside
        if cell not in taken
    ]
    found = list(filter(None, ways)) or [
        ground.shortest_path(here, there, avoid=enemies - {there}, slow=slow)
    ]
    route = min(found, key=lambda way: _cost(way, ground, slow))
    if not route:
        steps = _no_steps_to(there, scene) if ground.has_heights else ""
        raise GameError(f"No way leads to {scene.names[target]} now.{steps}")
    budget = scene.actor.movement_remaining
    reached = [
        cell
        for steps, cell in enumerate(route[1:], start=2)
        if cell not in taken and _cost(route[:steps], ground, slow) <= budget
    ]
    if not reached:
        raise GameError(f"{scene.actor.name} can't get closer: {budget} ft of movement left.")
    return reached[-1]


def over_an_edge(cell: str, scene: Scene) -> str:
    """The edge between two heights that a walk to ``cell`` would lead over, and the way
    round by the steps, or "" when no edge is in the way."""
    ground, here = scene.ground, scene.view.actor_zone[scene.actor.entity_id]
    enemies, slow = scene.in_the_way()
    straight = scene.level_ground().shortest_path(here, cell, avoid=enemies, slow=slow)
    edges = [
        _edge_on(*two, scene) for two in pairwise(straight) if ground.edge_distance(*two) is None
    ]
    if not edges:
        return ""
    a, b, rise = next((edge for edge in edges if edge[:2] in pairwise(straight)), edges[0])
    way = ground.shortest_path(here, cell, avoid=enemies, slow=slow)
    if way and _cost(straight, scene.level_ground(), slow) > scene.actor.movement_remaining:
        # Too far without the edge too.
        return f"The way there takes {_cost(way, ground, slow)} ft{_steps_on(way, scene)}."
    said = f"There is an edge {abs(rise)} ft {'up' if rise > 0 else 'down'} between {a} and {b}."
    if not way:
        return said + _no_steps_to(cell, scene)
    return f"{said} The way there takes {_cost(way, ground, slow)} ft{_steps_on(way, scene)}."


def _edge_on(a: str, b: str, scene: Scene) -> tuple[str, str, int]:
    """The two cells at the edge that keeps a step from ``a`` to ``b``, and how much higher
    the second lies. A diagonal step between two cells of one height can lead past the end of
    an edge beside it."""
    (ax, ay), (bx, by) = parse_cell(a), parse_cell(b)
    corners = cell_id(bx, ay), cell_id(ax, by)
    feet = scene.ground.elevation_ft
    stairs = {frozenset(pair) for pair in scene.grid.stairs}
    beside = [two for corner in corners for two in ((a, corner), (corner, b))]
    for low, high in ((a, b), *(two for two in beside if frozenset(two) not in stairs)):
        if feet(low) != feet(high):
            return low, high, feet(high) - feet(low)
    return a, b, 0


def _steps_on(way: list[str], scene: Scene) -> str:
    """The flights of steps on a way, each by the cell of its first step, or "" without."""
    pairs = {frozenset(pair) for pair in scene.grid.stairs}
    taken = [frozenset(two) in pairs for two in pairwise(way)]
    first = [
        min(two, key=scene.ground.elevation_ft)
        for before, now, two in zip([False, *taken], taken, pairwise(way), strict=False)
        if now and not before
    ]
    return f", by the steps at {', then '.join(first)}" if first else ""


def _no_steps_to(cell: str, scene: Scene) -> str:
    """Why nobody can walk to ``cell``: no steps lead there, or enemies bar them."""
    here = scene.view.actor_zone[scene.actor.entity_id]
    way = scene.ground.shortest_path(here, cell)
    if not way:
        return " No steps lead there."
    return f" Enemies bar the way{_steps_on(way, scene).removeprefix(',')}."


def _cost(way: list[str], ground: GridTopology, slow: set[str]) -> int:
    return sum(ground.edge_distance(a, b, slow=slow) or 0 for a, b in pairwise(way))


_FIELDS = {
    "attack": _attack,
    "cast_spell": _cast,
    "use_item": _use_item,
    "use_feature": _use_feature,
    "move": _move,
    "shove": _shove,
}


__all__ = [
    "NOT_PLAYED",
    "ONE_OF_ITS_AREA",
    "UNARMED",
    "Action",
    "Request",
    "Scene",
    "block_attacks",
    "build_intent",
    "find_creature",
    "over_an_edge",
    "spell_cast_by",
    "stat_block_of",
    "weapons_of",
    "why_not_in_a_fight",
]
