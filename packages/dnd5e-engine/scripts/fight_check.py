"""Did a change to the engine change how a fight plays?

Plays 60 seeded fights with the public API and prints a fingerprint of each: of its events, of
where everybody ends up and of the state of its dice. Heroes of every class, all spells of their
lists and all monsters come up by chance, with refused intents, Reactions and rulings among them.

    python scripts/fight_check.py --save before.json       # without the change
    python scripts/fight_check.py --against before.json    # with it: exit code 1 if a fight differs
    python scripts/fight_check.py --show 12 > after.txt    # one fight in full, to compare as text
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import sys
from collections.abc import Callable, Iterable
from dataclasses import fields, is_dataclass
from functools import cache
from hashlib import sha256
from pathlib import Path
from typing import Any

from dnd5e_srd_data.schema.monster import Monster
from pydantic import BaseModel

from dnd5e_engine import (
    Adjudication,
    CombatHandle,
    CombatInstance,
    EncounterMemberSpec,
    GridScene,
    IntentRejectedError,
    LiveCombatView,
    PartyMemberSpec,
    PlayerIntent,
    ReactionOffer,
    WallSegment,
    adjudicate,
    advance_monster_turn,
    build_party_member,
    cell_id,
    drain_pending_events,
    end_combat,
    get_live,
    make_build_spec,
    parse_cell,
    preview_area,
    resolved_feature_activities,
    start_combat,
    submit_player_intent,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.testing import registry

FIGHTS = 60
MOST_ACTS = 160
WIDTH, HEIGHT = 16, 10

SPECIES = ("human", "dwarf", "dragonborn", "elf-high", "goliath", "halfling", "orc")
SUBCLASSES = {
    "barbarian": "berserker",
    "bard": "lore",
    "cleric": "life",
    "druid": "land",
    "fighter": "champion",
    "monk": "hand",
    "paladin": "devotion",
    "ranger": "hunter",
    "rogue": "thief",
    "sorcerer": "draconic",
    "warlock": "fiend",
    "wizard": "evoker",
}
WEAPONS = (
    *("longsword", "greataxe", "dagger", "shortsword", "mace", "quarterstaff", "rapier"),
    *("glaive", "longbow", "javelin", "light-crossbow", "maul", "scimitar", "unarmed-strike"),
)
REACTIONS = ("shield", "counterspell")
# Spells with much code of their own come up more often than the rest.
USUAL = (
    *("polymorph", "summon-dragon", "spiritual-weapon", "spirit-guardians", "hold-person"),
    *("web", "fireball", "bless", "bane", "hex", "hunters-mark", "healing-word", "magic-missile"),
    *("misty-step", "haste", "sleep", "scorching-ray", "moonbeam", "thunderwave", "ice-storm"),
)
ITEMS = ("potion-of-healing", "alchemists-fire", "wand-of-magic-missiles", "wand-of-fireballs")
PLAIN_ACTS = (
    *("dodge", "dash", "disengage", "hide", "help", "stand_up", "escape_grapple"),
    *("grapple", "shove", "drop_concentration", "ready", "move_mark"),
)
HELPLESS = {"incapacitated", "paralyzed", "petrified", "stunned", "unconscious"}
CONDITIONS = ("prone", "poisoned", "restrained", "frightened", "stunned", "blinded")


# ── who fights ──────────────────────────────────────────────────────────────


@cache
def _spells(class_slug: str, highest: int) -> list[str]:
    loader = get_lib_loader()
    spells = filter(None, map(loader.get_spell, loader.list_slugs("spells")))
    return [s.slug for s in spells if class_slug in s.classes and s.level <= highest]


@cache
def _monsters() -> list[Monster]:
    loader = get_lib_loader()
    return [m for m in map(loader.get_monster, loader.list_slugs("monsters")) if m is not None]


def _hero(dice: random.Random, number: int, level: int) -> PartyMemberSpec:
    class_slug = dice.choice(sorted(SUBCLASSES))
    weapons = dice.sample(WEAPONS[:-1], 3)
    build = make_build_spec(
        species_slug=dice.choice(SPECIES),
        class_slug=class_slug,
        level=level,
        subclass_slug=SUBCLASSES[class_slug] if level >= 3 else None,
        ability_scores=dict.fromkeys(("str", "dex", "con", "int", "wis", "cha"), 14),
        equipment=(*weapons, "chain-shirt", *ITEMS),
    )
    seat = CombatInstance(
        entity_id=f"char:{number}",
        name=f"{class_slug.title()} {number}",
        initiative=None,
        zone_id=cell_id(dice.randrange(3), 2 * number),
    )
    member = build_party_member(build, seat, loader=get_lib_loader())
    slots = [*member.spell_slots, *member.pact_slots]
    known = _spells(class_slug, max(slots)) if slots else []
    usual = [spell for spell in (*REACTIONS, *USUAL) if spell in known]
    others = dice.sample(known, min(12, len(known)))
    return member.model_copy(
        update={
            # Enough to stand for a few rounds more.
            "hp_current": 3 * member.hp_max,
            "hp_max": 3 * member.hp_max,
            "spells_known": [*member.spells_known, *usual, *others],
            "attuned_items": [item for item in ITEMS if item.startswith("wand")],
        }
    )


def _foe(
    dice: random.Random, number: int, toughest: float, *, least: float = 0, ally: bool = False
) -> EncounterMemberSpec:
    block = dice.choice([m for m in _monsters() if least <= m.cr <= toughest])
    return EncounterMemberSpec(
        entity_id=f"foe:{number}",
        entity_type="Monster",
        name=f"{block.name} {number}",
        initiative=None,
        hp_current=block.hp,
        hp_max=block.hp,
        ac=block.ac,
        monster_template_slug=block.slug,
        side="party" if ally else "encounter",
        zone_id=cell_id(4 if ally else 5 + dice.randrange(4), number),
    )


def _scene(dice: random.Random) -> GridScene:
    def somewhere(most: int) -> list[str]:
        """Cells right of where everybody starts."""
        cells = [cell_id(c, r) for c in range(10, WIDTH) for r in range(HEIGHT)]
        return dice.sample(cells, dice.randint(0, most))

    walls = [WallSegment(x1=10, y1=0, x2=10, y2=dice.randint(2, HEIGHT - 2))]
    return GridScene(
        width=WIDTH,
        height=HEIGHT,
        blocked_cells=somewhere(6),
        difficult_terrain_cells=somewhere(12),
        cover_cells=dict.fromkeys(somewhere(4), "half"),
        wall_segments=walls if dice.random() < 0.4 else [],
        default_lighting=dice.choice(("bright", "bright", "dim", "dark")),
    )


# ── what they do ────────────────────────────────────────────────────────────


def takes_reaction(offer: ReactionOffer) -> bool:
    return random.Random(repr(offer)).random() < 0.6


def _intent(dice: random.Random, view: LiveCombatView, hero: PartyMemberSpec) -> PlayerIntent:
    away = view.dead_ids | view.knocked_out_ids
    foes = sorted(view.encounter_ids - away)
    friends = sorted(view.party_ids - view.dead_ids)
    foe, friend = dice.choice(foes), dice.choice(friends)
    act = dice.random()
    if hero.spells_known and act < 0.5:
        usual = [spell for spell in hero.spells_known if spell in USUAL]
        chosen = dice.choice(usual if usual and dice.random() < 0.6 else hero.spells_known)
        spell = get_lib_loader().get_spell(chosen)
        level = spell.level if spell else 0
        aim = dice.random()
        return PlayerIntent(
            intent_type="cast_spell",
            spell_id=spell.slug if spell else None,
            target_id=foe if aim < 0.7 else friend,
            target_ids=(foe, foe, dice.choice(foes)) if aim < 0.2 else None,
            target_zone_id=_towards(dice, view, hero, foe, 6) if dice.random() < 0.5 else None,
            slot_level=level + dice.randint(0, 1) if level else None,
            form_id="wolf" if spell and spell.slug == "polymorph" else None,
            willing_target_ids=(friend,),
        )
    if act < 0.62:
        steps = view.initiative[view.current_turn_index].movement_remaining // 5
        there = _towards(dice, view, hero, foe, steps)
        if there != view.actor_zone.get(hero.entity_id):
            return PlayerIntent(intent_type="move", target_zone_id=there)
    if act < 0.70:
        own = get_lib_loader().get_class(hero.class_slug or "")
        features = {grant.slug for grant in own.granted_features} if own else set()
        usable = [pair for pair in sorted(resolved_feature_activities()) if pair[0] in features]
        if usable:
            feature, activity = dice.choice(usable)
            return PlayerIntent(
                intent_type="use_feature",
                feature_id=feature,
                activity_id=activity,
                target_id=dice.choice((foe, friend, hero.entity_id)),
                form_id="wolf" if feature == "wild-shape" else None,
            )
    if act < 0.75:
        item = dice.choice(ITEMS)
        whom = friend if item.startswith("potion") else foe
        return PlayerIntent(intent_type="use_item", item_id=item, target_id=whom)
    if act < 0.82:
        plain = dice.choice(PLAIN_ACTS)
        ready = {"spell_id": "shield", "reaction_trigger": "hit_by_attack"}
        return PlayerIntent.model_validate(
            {"intent_type": plain, "target_id": foe} | (ready if plain == "ready" else {})
        )
    return PlayerIntent(
        intent_type="attack",
        weapon_id=dice.choice((*hero.equipment[:3], "unarmed-strike")),
        target_id=foe,
        two_handed=dice.random() < 0.3,
        use_bonus_action=dice.random() < 0.2,
        knock_out=dice.random() < 0.1,
    )


def _towards(
    dice: random.Random, view: LiveCombatView, hero: PartyMemberSpec, foe: str, steps: int
) -> str:
    """A cell next to ``foe``, or as far that way as ``steps`` cells lead."""
    here, there = (parse_cell(view.actor_zone.get(who, "0,0")) for who in (hero.entity_id, foe))
    col, row = (
        min(max(end - dice.randint(-1, 1), start - steps, 0), start + steps, size - 1)
        for start, end, size in zip(here, there, (WIDTH, HEIGHT), strict=True)
    )
    return cell_id(col, row)


def _ruling(dice: random.Random, view: LiveCombatView) -> Adjudication:
    kind = dice.choice(("damage", "healing", "condition", "end_condition"))
    return Adjudication(
        target_id=dice.choice([one.entity_id for one in view.initiative]),
        kind=kind,
        reason="A beam falls",
        amount=dice.randint(1, 12) if kind in ("damage", "healing") else 0,
        damage_type="bludgeoning" if kind == "damage" else None,
        condition=dice.choice(CONDITIONS) if "condition" in kind else None,
    )


async def _act(
    handle: CombatHandle, dice: random.Random, heroes: dict[str, PartyMemberSpec]
) -> None:
    """One thing that whoever's turn it is does, or a ruling about somebody."""
    view = get_live(handle)
    actor = view.initiative[view.current_turn_index]
    who = actor.entity_id
    if dice.random() < 0.04:
        adjudicate(handle, _ruling(dice, view))
        return
    summon = view.summons.get(who)
    played_by = heroes.get(summon.owner_id if summon else who)
    if played_by is None:
        await advance_monster_turn(handle)
        for monster in view.legendary_actions_by_entity:
            await advance_monster_turn(handle, legendary=True, actor_id=monster)
        return
    can_act = actor.action_available or actor.bonus_action_available or view.turn.attacks_remaining
    helpless = view.active_conditions.get(who, set()) & HELPLESS
    if helpless or summon or not can_act or dice.random() < 0.15:
        await submit_player_intent(handle, who, PlayerIntent(intent_type="pass"))
        return
    intent = _intent(dice, view, played_by)
    preview_area(handle, who, intent)
    await submit_player_intent(handle, who, intent)


# ── one fight ───────────────────────────────────────────────────────────────


def _plain(value: Any) -> Any:
    """``value`` as JSON takes it, a set in an order of its own."""
    if isinstance(value, BaseModel):
        return _plain(dict(value))
    if is_dataclass(value):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, dict):
        return {str(key): _plain(entry) for key, entry in value.items()}
    if isinstance(value, set | frozenset):
        return sorted(map(str, value))
    if isinstance(value, list | tuple):
        return [_plain(entry) for entry in value]
    return value if value is None or isinstance(value, bool | int | float) else str(value)


async def play(
    number: int, between: Callable[[CombatHandle], CombatHandle] = lambda handle: handle
) -> dict[str, list[str]]:
    """Fight ``number``: its events and refusals, where everybody ends up, and the state of its
    dice. ``between`` is called after each act and gives the handle to go on with."""
    dice = random.Random(number)
    level = dice.choice((1, 3, 5, 7, 9, 11, 13, 17, 20))
    party = [_hero(dice, n, level) for n in range(dice.randint(1, 4))]
    foes = [_foe(dice, n, level / 2) for n in range(dice.randint(1, 5))]
    if dice.random() < 0.4:
        foes = [_foe(dice, 0, level + 5, least=level)]
    if dice.random() < 0.3:
        foes.append(_foe(dice, len(foes), level / 2, ally=True))
    started = await start_combat(
        session_id=f"check-{number}",
        party=party,
        encounter=foes,
        grid_scene=_scene(dice),
        rng_seed=number,
        choose_reaction=takes_reaction,
    )
    handle, heroes = started.handle, {hero.entity_id: hero for hero in party}
    events: list[str] = []
    for _ in range(MOST_ACTS):
        try:
            await _act(handle, dice, heroes)
        except IntentRejectedError as exc:
            events.append(f"refused: {exc.reason} {exc.detail}")
        events += [event.model_dump_json() for event in drain_pending_events(handle)]
        handle = between(handle)
        view = get_live(handle)
        standing = {who for who, hp in view.tracked_hp.items() if hp > 0} - view.knocked_out_ids
        if not standing & view.encounter_ids:
            break
        # A party that is down goes on with its Death Saving Throws for a while.
        if not standing & view.party_ids and dice.random() < 0.1:
            break
    state = [json.dumps(_plain(get_live(handle)))]
    rolled = [repr(registry[handle.handle_id].rng.getstate())]
    ended = await end_combat(handle)
    events += [event.model_dump_json() for event in ended.events]
    state.append(json.dumps(_plain(ended.outcome) | {"handle_id": ""}))
    return {"events": events, "state": state, "dice": rolled}


def fingerprint(played: dict[str, list[str]]) -> dict[str, str]:
    return {
        part: sha256("\n".join(lines).encode()).hexdigest()[:16] for part, lines in played.items()
    }


# ── the command ─────────────────────────────────────────────────────────────


def _compare(now: dict[str, dict[str, str]], before: dict[str, dict[str, str]]) -> int:
    differ = 0
    for number in sorted({*now, *before}, key=int):
        ours, theirs = now.get(number, {}), before.get(number, {})
        if parts := [
            part for part in ("events", "state", "dice") if ours.get(part) != theirs.get(part)
        ]:
            differ += 1
            print(f"fight {number} differs in: {', '.join(parts)}")
    print(f"{differ} of {len({*now, *before})} fights differ")
    return 1 if differ else 0


def main(arguments: Iterable[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--save", type=Path, metavar="FILE", help="keep the fingerprints")
    parser.add_argument("--against", type=Path, metavar="FILE", help="compare with kept ones")
    parser.add_argument("--show", type=int, metavar="N", help="print fight N in full and stop")
    options = parser.parse_args([*arguments])
    logging.disable()  # what the engine can't resolve is part of the fights
    if options.show is not None:
        for part, lines in asyncio.run(play(options.show)).items():
            print(f"== {part}", *lines, sep="\n")
        return 0
    now = {str(n): fingerprint(asyncio.run(play(n))) for n in range(FIGHTS)}
    if options.save:
        options.save.write_text(json.dumps(now, indent=1))
    if options.against:
        return _compare(now, json.loads(options.against.read_text()))
    for number, parts in now.items():
        print(number, *(f"{part}={value}" for part, value in parts.items()))
    return 0


if __name__ == "__main__":
    if "PYTHONHASHSEED" not in os.environ:
        # Python orders a set of strings anew in each process, unless it is told a seed.
        os.execve(
            sys.executable, [sys.executable, *sys.argv], {**os.environ, "PYTHONHASHSEED": "0"}
        )
    sys.exit(main(sys.argv[1:]))
