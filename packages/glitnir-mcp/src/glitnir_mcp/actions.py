"""From what a player says to what the engine takes: one action as an intent."""

from __future__ import annotations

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
from dnd5e_engine.activities.conjuration import CONSTRUCTS
from dnd5e_engine.events import DamageType, IntentType
from dnd5e_engine.rest import SLOTLESS_CAST_COUNTER_PREFIX
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.spellcasting import attack_count
from dnd5e_engine.types.combat import Combatant

from glitnir_mcp import picks, srd
from glitnir_mcp.errors import GameError
from glitnir_mcp.items import kind_of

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


@dataclass(frozen=True)
class Scene:
    """Who is where, for reading a request."""

    view: LiveCombatView
    grid: GridScene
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


def build_intent(request: Request, scene: Scene) -> PlayerIntent:
    """The engine's intent. Raises ``GameError`` for a request that names
    something that isn't there; the rules themselves stay the engine's."""
    targets = tuple(find_creature(name, scene.view, scene.names) for name in request.targets)
    fields: dict[str, Any] = {
        "target_id": targets[0] if targets else None,
        "target_ids": targets if len(targets) > 1 else None,
        "use_bonus_action": request.bonus_action,
        "damage_type": _damage_type(request.damage_type),
    }
    write = _FIELDS.get(request.action)
    if write is not None:
        fields |= write(request, scene, targets)
    kind = "pass" if request.action == "end_turn" else request.action
    return PlayerIntent(intent_type=cast(IntentType, kind), **fields)


def find_creature(name: str, view: LiveCombatView, names: dict[str, str]) -> str:
    """The id of the creature called ``name``; "goblin" will do when only one
    goblin still stands."""
    wanted = " ".join(name.split()).casefold()
    here = {c.entity_id: names.get(c.entity_id, c.name) for c in view.initiative}
    for entity_id, title in here.items():
        if wanted in (entity_id.casefold(), title.casefold()):
            return entity_id
    out = view.dead_ids | view.knocked_out_ids
    partial = [i for i, title in here.items() if wanted in title.casefold() and i not in out]
    if wanted and len(partial) == 1:
        return partial[0]
    raise GameError(
        f"{'More than one creature is' if partial else 'Nobody here is'} called {name[:60]!r}. "
        f"In this fight: {', '.join(here.values())}."
    )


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
        raise GameError(f"{slug} isn't there to attack with. Use cast_spell to cast a spell.")
    there = scene.view.actor_zone[target]
    near = distance_ft(force.zone_id, there) <= 5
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
            return carried[0]
    elif (slug := srd.find("items", weapon)) in (*carried, UNARMED):
        return slug
    raise GameError(
        f"{scene.actor.name} can attack with: {_listed(map(srd.marked, [*carried, UNARMED]))}. "
        "Name one as `weapon`."
    )


#: The engine heals who is named, and with these the caster is nobody's to name.
_HEALS_THE_CASTER = frozenset({"arcane-vigor", "false-life"})


def _cast(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if request.spell is None:
        raise GameError(f"Name the spell. {scene.actor.name} knows: {_listed(scene.spells)}.")
    slug = srd.find("spells", request.spell)
    if slug not in scene.spells:
        raise GameError(
            f"{scene.actor.name} doesn't have {slug} prepared. Known: {_listed(scene.spells)}."
        )
    spell = srd.lookup("spells", slug)
    _check_castable(spell)
    fields: dict[str, Any] = {"form_id": _form(request)}
    if slug == _ENCHANTS_A_WEAPON:
        targets = targets or (scene.actor.entity_id,)
        fields |= {"weapon_id": _carried_weapon(request.weapon, scene), "target_id": targets[0]}
    if slug in CONSTRUCTS and not targets:
        raise GameError(f"Name in `targets` who {slug} attacks as it appears.")
    options = cast_options(spell)
    choice = _choice(request, options) if options and slug not in _SHAPES else request.option
    if choice is not None:
        fields |= {"activity_id": _option(choice, {o.id: o.name for o in options})}
    slot = _slot(request, spell.level, slug, scene)
    freely = slot in (None, spell.level) and scene.casts_on_oneself(slug)
    if freely or slug in _HEALS_THE_CASTER:
        if targets not in ((), (scene.actor.entity_id,)):
            without = " without a slot" if freely else ""
            raise GameError(
                f"{scene.actor.name} casts {slug}{without} on themself only. Leave `targets` out."
            )
        targets = (scene.actor.entity_id,)
        fields |= {"target_id": targets[0]}
    _aim("spells", slug, targets)
    _check_rays(spell, slot or spell.level, scene, targets)
    return fields | {"spell_id": slug, "slot_level": slot}


def _check_castable(spell: Any) -> None:
    casting = spell.casting_time
    if str(casting.unit) in _TOO_LONG:
        raise GameError(
            f"{spell.slug} takes {casting.value} {casting.unit} to cast: too long for a fight."
        )
    if str(casting.unit) == "reaction" and spell.slug not in _ANSWERS:
        raise GameError(
            f"{spell.slug} is a Reaction: it answers something that happens. These fights play no "
            "Reactions by choice, and on one's own turn it would only waste the slot."
        )
    if spell.slug == "true-strike":
        raise GameError(
            "The rules engine doesn't play true-strike, and nothing was spent. Use attack with "
            "the weapon instead, or let the caster choose another spell."
        )


def _check_rays(spell: Any, level: int, scene: Scene, targets: tuple[str, ...]) -> None:
    rays = attack_count(spell, cast_level=level, caster_level=scene.actor.character_level)
    if rays is not None and len(targets) > rays:
        raise GameError(
            f"{spell.slug} makes {rays} attacks here. Name at most {rays} in `targets`: the same "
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
            f"{scene.actor.name} doesn't carry {slug}. They carry: {_belongings(scene)}."
        )
    entry = srd.lookup("items", slug)
    # Swinging a weapon is an attack, not a use of it.
    uses = [a for a in entry.activities if entry.item_kind != "weapon" or a.kind != "attack"]
    options = {a.id: a.name for a in uses}
    activity = _option(request.option, options)
    fields = {"item_id": slug, "charges_to_spend": request.amount, "activity_id": activity}
    if not targets and kind_of(entry) == "potion":
        return fields | {"target_id": scene.actor.entity_id}  # they drink it
    _aim("items", slug, targets, activity)
    return fields


def _use_feature(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if request.feature is None:
        raise GameError("Name the feature, such as second-wind.")
    slug, option = _feature_named(request.feature, scene)
    request = replace(request, option=request.option or option)
    usable = {activity for feature, activity in resolved_feature_activities() if feature == slug}
    feature = srd.lookup("features", slug)
    options = {a.id: a.name or feature.name for a in feature.activities if a.id in usable}
    activity = _option(request.option, options)
    used = activity or next(iter(options), None)
    if used and not targets and _needs_target("features", slug, used):
        raise GameError(
            f"{slug} is used here for {options[used]}. Name in `targets` who it is aimed at."
        )
    form = _form(request)
    if slug == "wild-shape" and form and scene.forms and form not in scene.forms:
        raise GameError(
            f"{scene.actor.name} doesn't know the form {form}. Known: {_listed(scene.forms)}."
        )
    return {
        "feature_id": slug,
        "activity_id": activity,
        "pool_points": request.amount,
        "form_id": form,
    }


def _feature_named(name: str, scene: Scene) -> tuple[str, str | None]:
    """The feature, and the option of it when ``name`` is one: Flurry of Blows is a
    way to use a Monk's Focus."""
    try:
        return srd.find("features", name), None
    except GameError:
        wanted = srd.key(name)
        for slug in scene.features:
            for activity in srd.lookup("features", slug).activities:
                if wanted and wanted == srd.key(activity.name):
                    return slug, activity.name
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
    if len(close) != 1:
        raise GameError(f"The ways to use it are: {_listed(options.values())}.")
    return close[0]


def _aim(
    category: srd.Category, slug: str, targets: tuple[str, ...], activity_id: str | None = None
) -> None:
    """Refuse something that must be aimed at a creature or a place and isn't.
    The engine would spend it on nobody."""
    if targets or not _needs_target(category, slug, activity_id):
        return
    raise GameError(f"Name in `targets` who {slug} affects, or who it is aimed at.")


def _needs_target(category: srd.Category, slug: str, activity_id: str | None) -> bool:
    entry = srd.lookup(category, slug)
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


def distance_ft(a: str, b: str) -> int:
    """Five feet a cell, diagonals included."""
    (ax, ay), (bx, by) = parse_cell(a), parse_cell(b)
    return max(abs(ax - bx), abs(ay - by)) * 5


def _cell_toward(target: str, scene: Scene) -> str:
    """How far this turn's movement goes on the cheapest way to a free cell next
    to the target."""
    view, me = scene.view, scene.actor.entity_id
    here, there = view.actor_zone[me], view.actor_zone[target]
    if distance_ft(here, there) <= 5:
        raise GameError(f"{scene.actor.name} is already next to {scene.names[target]}.")
    side = view.party_ids if me in view.party_ids else view.encounter_ids
    standing = {c.entity_id: view.actor_zone[c.entity_id] for c in view.initiative if c.is_alive}
    taken = set(standing.values())
    # The engine walks round enemies and through friends, and so must this.
    enemies = {cell for i, cell in standing.items() if i not in side}
    ground = GridTopology(scene.grid)
    beside = [cell for cell in ground.reachable_cells(there, 10) if ground.is_adjacent(there, cell)]
    ways = [ground.shortest_path(here, cell, avoid=enemies) for cell in beside if cell not in taken]
    found = list(filter(None, ways)) or [ground.shortest_path(here, there, avoid=enemies - {there})]
    route = min(found, key=lambda way: _cost(way, ground))
    if not route:
        raise GameError(f"No way leads to {scene.names[target]} now.")
    budget = scene.actor.movement_remaining
    reached = [
        cell
        for steps, cell in enumerate(route[1:], start=2)
        if cell not in taken and _cost(route[:steps], ground) <= budget
    ]
    if not reached:
        raise GameError(f"{scene.actor.name} can't get closer: {budget} ft of movement left.")
    return reached[-1]


def _cost(way: list[str], ground: GridTopology) -> int:
    return sum(ground.edge_distance(a, b) or 0 for a, b in pairwise(way))


_FIELDS = {
    "attack": _attack,
    "cast_spell": _cast,
    "use_item": _use_item,
    "use_feature": _use_feature,
    "move": _move,
    "shove": _shove,
}


__all__ = [
    "UNARMED",
    "Action",
    "Request",
    "Scene",
    "block_attacks",
    "build_intent",
    "distance_ft",
    "find_creature",
    "stat_block_of",
    "weapons_of",
]
