"""From what a player says to what the engine takes: one action as an intent."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Literal, cast, get_args

from dnd5e_engine import (
    GridScene,
    LiveCombatView,
    PlayerIntent,
    cell_id,
    parse_cell,
    resolved_feature_activities,
)
from dnd5e_engine.events import DamageType, IntentType
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.types.combat import Combatant

from glitnir_mcp import srd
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
    fields: dict[str, Any] = {"two_handed": request.two_handed, "knock_out": request.knock_out}
    block = stat_block_of(scene.view, scene.actor.entity_id)
    if block is not None:
        return fields | {"stat_block_action_id": _block_attack(request.weapon, block)}
    return fields | {"weapon_id": _carried_weapon(request.weapon, scene)}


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
        f"{scene.actor.name} can attack with: {', '.join([*carried, UNARMED])}. "
        "Name one as `weapon`."
    )


def _cast(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if request.spell is None:
        raise GameError(f"Name the spell. {scene.actor.name} knows: {_listed(scene.spells)}.")
    slug = srd.find("spells", request.spell)
    if slug not in scene.spells:
        raise GameError(
            f"{scene.actor.name} doesn't have {slug} prepared. Known: {_listed(scene.spells)}."
        )
    casting = srd.lookup("spells", slug).casting_time
    if str(casting.unit) in _TOO_LONG:
        raise GameError(
            f"{slug} takes {casting.value} {casting.unit} to cast: too long for a fight."
        )
    _aim("spells", slug, targets)
    form = srd.find("monsters", request.form) if request.form else None
    return {"spell_id": slug, "slot_level": request.slot_level, "form_id": form}


def _use_item(request: Request, scene: Scene, targets: tuple[str, ...]) -> dict[str, Any]:
    if request.item is None:
        raise GameError(f"Name the item. {scene.actor.name} carries: {_listed(scene.equipment)}.")
    slug = srd.find("items", request.item)
    if slug not in scene.equipment:
        raise GameError(
            f"{scene.actor.name} doesn't carry {slug}. They carry: {_listed(scene.equipment)}."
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
    slug = srd.find("features", request.feature)
    usable = {activity for feature, activity in resolved_feature_activities() if feature == slug}
    feature = srd.lookup("features", slug)
    options = {a.id: a.name or feature.name for a in feature.activities if a.id in usable}
    activity = _option(request.option, options)
    if options:
        _aim("features", slug, targets, activity or next(iter(options)))
    form = srd.find("monsters", request.form) if request.form else None
    return {
        "feature_id": slug,
        "activity_id": activity,
        "pool_points": request.amount,
        "form_id": form,
    }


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
