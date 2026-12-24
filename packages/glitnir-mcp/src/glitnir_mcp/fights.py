"""The three fight tools: start one, act in it, close it."""

from __future__ import annotations

import secrets
from collections.abc import Sequence
from itertools import takewhile
from string import ascii_lowercase, ascii_uppercase
from typing import Any, Literal

from dnd5e_engine import (
    Adjudication,
    CombatEvent,
    IntentRejectedError,
    PlayerIntent,
    can_use_mastery,
    later_activities,
    open_bonus_attacks,
    unread_changes,
)
from dnd5e_engine.activities.conjuration import CONSTRUCTS
from dnd5e_engine.events import (
    ActorMoved,
    AttackRolled,
    DamageApplied,
    EffectApplied,
    SpellCast,
)
from dnd5e_engine.rest import SLOTLESS_CAST_COUNTER_PREFIX
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.spellcasting import on_hit_extra_damage
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect
from nat20_bridge.encounter import monster_member
from nat20_bridge.narrate import narrate

from glitnir_mcp import grants, picks, srd
from glitnir_mcp.actions import (
    UNARMED,
    Request,
    Scene,
    block_attacks,
    build_intent,
    distance_ft,
    find_creature,
    stat_block_of,
)
from glitnir_mcp.battle import Battle, Decision, ReplayError, replayed, rules_version
from glitnir_mcp.campaign import Campaign, Character, Command, Fight
from glitnir_mcp.errors import GameError
from glitnir_mcp.gear import roll_bonuses
from glitnir_mcp.maps import MapName, battle_map, draw, places
from glitnir_mcp.roster import castable, derive, discard_used_up, member_spec, summary

MAX_FOES = 12
MAX_COMMANDS = 300

# The events an accepted action always reports. An action that reports nothing
# else had no effect the engine applies.
_NO_EFFECT = frozenset(
    {"intent_submitted", "spell_cast", "turn_started", "turn_ended", "turn_phase", "round_started"}
)
# The engine's reason for a spell, item or feature it can't resolve at all.
_NOT_WORKED_OUT = "unsupported_activity"
_BY_HAND = (
    " The rules engine can't work this out. Tell what happens from its text, which "
    "get_srd_entry gives, and record Hit Points and conditions with make_ruling."
)
_SAID_ANYWAY = frozenset({"attack", "cast_spell", "move", "pass", "use_feature", "use_item"})
_ENDINGS: dict[Decision, str] = {
    "victory": "The fight is over: every foe is down.",
    "defeat": "The fight is over: the whole party is down.",
    "stalled": "The fight is closed: neither side can finish it.",
}


# ── starting ─────────────────────────────────────────────────────────────────


async def start(
    campaign: Campaign,
    *,
    monsters: Sequence[str],
    characters: Sequence[str] | None,
    distance: int,
    map_name: MapName,
    surprised: Literal["party", "foes"] | None,
) -> str:
    if campaign.fight is not None:
        raise GameError("A fight is already running. Act in it, or close it with end_fight.")
    if not 1 <= len(monsters) <= MAX_FOES:
        raise GameError(f"Name 1 to {MAX_FOES} monsters, one entry for each.")
    party = _fighters(campaign, characters)
    field = battle_map(map_name, distance_ft=distance)
    campaign.fight = Fight(
        rules=rules_version(),
        seed=secrets.randbits(32),
        party=[
            member_spec(
                character,
                zone_id=cell,
                is_surprised=surprised == "party",
            )
            for cell, character in zip(places(field.party, len(party)), party, strict=True)
        ],
        scene=field.scene,
        effects=[effect for c in party for effect in roll_bonuses(c.id, c.build)],
        foes=[
            monster_member(
                srd.lookup("monsters", srd.find("monsters", name)),
                number=number,
                zone_id=cell,
                is_surprised=surprised == "foes",
            )
            for number, (cell, name) in enumerate(
                zip(places(field.foes, len(monsters)), monsters, strict=True), start=1
            )
        ],
    )
    async with replayed(campaign.fight) as battle:
        return _report(campaign, battle)


def _fighters(campaign: Campaign, wanted: Sequence[str] | None) -> list[Character]:
    if not campaign.living():
        raise GameError("This campaign has no living character. Add one with add_character.")
    if wanted is None:
        standing = [c for c in campaign.living() if c.hp > 0]
        if not standing:
            raise GameError("Every character is at 0 HP. Heal one before a fight.")
        return standing
    chosen = {c.id: c for c in map(campaign.character, wanted)}
    down = [c.name for c in chosen.values() if c.dead or c.hp == 0]
    if down or not chosen:
        raise GameError(f"Can't fight: {', '.join(down) or 'nobody was named'}.")
    return list(chosen.values())


# ── acting ───────────────────────────────────────────────────────────────────


async def act(campaign: Campaign, character: str | None, request: Request) -> str:
    fight = _running(campaign)
    if len(fight.commands) >= MAX_COMMANDS:
        raise GameError(f"A fight takes {MAX_COMMANDS} actions. Close it with end_fight.")
    if fight.rules != rules_version():
        return _lost(campaign, "the rules were updated since it began")
    try:
        async with replayed(fight) as battle:
            if not _matches(campaign, battle):
                return _lost(campaign, "its record no longer matches the characters")
            return await _take(campaign, fight, battle, character, request)
    except ReplayError:
        return _lost(campaign, "its record no longer plays back")


async def rule(campaign: Campaign, target: str, decided: dict[str, Any], *, most: int) -> str:
    """Change the creature called ``target`` as ``decided`` (a ``Adjudication``'s
    fields). Ending a condition is always open, so that no ruling is for good."""
    fight = _running(campaign)
    made = [ruling for ruling in _rulings(fight) if ruling.kind != "end_condition"]
    if decided["kind"] != "end_condition" and len(made) >= most:
        raise GameError(
            f"This fight has had its {most} rulings. Go on with what the rules give, or close it "
            "with end_fight."
        )
    if fight.rules != rules_version():
        return _lost(campaign, "the rules were updated since it began")
    try:
        async with replayed(fight) as battle:
            if not _matches(campaign, battle):
                return _lost(campaign, "its record no longer matches the characters")
            target_id = find_creature(target, battle.view, battle.names)
            ruling = Adjudication.model_validate({**decided, "target_id": target_id})
            try:
                await battle.rule(ruling)
            except IntentRejectedError as exc:
                raise GameError(f"This ruling changes nothing: {exc.detail}.") from exc
            fight.commands.append(ruling)
            return _report(campaign, battle)
    except ReplayError:
        return _lost(campaign, "its record no longer plays back")


def _rulings(fight: Fight) -> list[Adjudication]:
    return [step for step in fight.commands if isinstance(step, Adjudication)]


def _running(campaign: Campaign) -> Fight:
    if campaign.fight is None:
        raise GameError(
            "No fight is running. Start one with start_fight. To cast a spell or use an item "
            "outside a fight, call cast_or_use."
        )
    return campaign.fight


async def _take(
    campaign: Campaign, fight: Fight, battle: Battle, character: str | None, request: Request
) -> str:
    scene = _scene(campaign, battle)
    if character is not None:
        _check_turn(character, scene)
    command = Command(actor=scene.actor.entity_id, intent=build_intent(request, scene))
    free = scene.casts_free(command.intent.spell_id or "")
    try:
        await battle.act(command)
    except IntentRejectedError as exc:
        raise GameError(_refused(scene, f"{exc.reason.replace('_', ' ')}: {exc.detail}")) from exc
    if battle.refused():
        why = f"{narrate(battle.events, battle.names)}{_behind_a_wall(command.intent, scene)}"
        if any(getattr(e, "reason", "") == _NOT_WORKED_OUT for e in battle.events):
            why += _BY_HAND
        raise GameError(_refused(scene, why))
    fight.commands.append(command)
    notes = [
        _free_cast(campaign, battle, scene.actor) if free else "",
        _mastered(command.intent, scene, battle),
        _unapplied(command.intent, battle),
    ]
    return _report(
        campaign, battle, lead=_used(command.intent, scene), note="\n".join(filter(None, notes))
    )


def _free_cast(campaign: Campaign, battle: Battle, actor: Combatant) -> str:
    """The engine reports a spell cast without a slot, as Magic Initiate gives, with
    the level of a slot. Take that level off the story and say what paid for it."""
    for place, event in enumerate(battle.events):
        if not isinstance(event, SpellCast) or event.actor_id != actor.entity_id:
            continue
        spell = srd.lookup("spells", event.spell_id)
        if event.slot_level != spell.level or spell.level == 0:
            return ""
        battle.events[place] = event.model_copy(update={"slot_level": None})
        counters = battle.view.custom_counters_by_entity.get(actor.entity_id, {})
        spent = counters.get(SLOTLESS_CAST_COUNTER_PREFIX + spell.slug, {}).get("spent", 0)
        total = 0 if spell.slug in actor.at_will_casts else actor.slotless_casts.count(spell.slug)
        chosen = next((c.picks for c in campaign.characters if c.id == actor.entity_id), [])
        return f"{spell.name} was cast {grants.slotless(chosen, spell.slug, total, spent)}."
    return ""


# What a hit with the weapon left behind, in the numbers of a later turn.
_MARKS = {
    "sap": "has Disadvantage on its next attack roll",
    "slow": "moves 10 ft less until {who}'s next turn",
    "vex": "gives {who} Advantage on the next attack roll against it",
}


def _mastered(intent: PlayerIntent, scene: Scene, battle: Battle) -> str:
    """The masteries that change only a later roll or move, which the engine
    applies and reports nowhere."""
    if intent.intent_type != "attack" or intent.weapon_id is None:
        return ""
    weapon = srd.library().get_weapon(intent.weapon_id)
    if weapon is None or weapon.mastery is None or not can_use_mastery(scene.actor, weapon):
        return ""
    mark = _MARKS.get(str(weapon.mastery))
    own = list(takewhile(lambda event: event.type != "turn_ended", battle.events))
    me = scene.actor.entity_id
    rolls = [e for e in own if isinstance(e, AttackRolled) and e.attacker_id == me]
    if mark is None or not rolls or not rolls[0].is_hit:
        return ""
    hit = rolls[0].target_id
    hurt = any(isinstance(e, DamageApplied) and e.target_id == hit and e.amount for e in own)
    if hit in battle.view.dead_ids or not (hurt or weapon.mastery == "sap"):
        return ""
    who = scene.names[me]
    return f"{str(weapon.mastery).title()}: {scene.names[hit]} {mark.format(who=who)}."


def _scene(campaign: Campaign, battle: Battle) -> Scene:
    actor = battle.current()
    owner = next((c for c in campaign.characters if c.id == actor.entity_id), None)
    sheet = derive(owner.build) if owner else None
    return Scene(
        view=battle.view,
        grid=_running(campaign).scene,
        names=battle.names,
        actor=actor,
        equipment=owner.build.equipment if owner else (),
        spells=tuple(castable(owner)) if owner else (),
        forms=tuple(picks.named(owner.picks, "form")) if owner else (),
        on_oneself=frozenset(grants.on_oneself(sheet) if sheet else ()),
        features=tuple(sheet.features) if sheet else (),
    )


def _check_turn(character: str, scene: Scene) -> None:
    name = scene.names[scene.actor.entity_id]
    if character.strip().casefold() not in (name.casefold(), scene.actor.entity_id.casefold()):
        raise GameError(f"It is {name}'s turn, not {character[:60]}'s.")


def _refused(scene: Scene, why: str) -> str:
    return (
        f"Not possible, and nothing was spent. {why}\n"
        f"It is still {scene.names[scene.actor.entity_id]}'s turn: {_left(scene.actor)}."
    )


def _behind_a_wall(intent: PlayerIntent, scene: Scene) -> str:
    """The engine calls a target it can't draw a line to out of range."""
    zones, ground = scene.view.actor_zone, GridTopology(scene.grid)
    here = zones[scene.actor.entity_id]
    targets = intent.target_ids or filter(None, [intent.target_id])
    hidden = [scene.names[t] for t in targets if not ground.has_line_of_sight(here, zones[t])]
    return f" Behind a wall from here: {', '.join(hidden)}." if hidden else ""


def _used(intent: PlayerIntent, scene: Scene) -> str:
    if intent.intent_type not in ("use_item", "use_feature"):
        return ""
    category, slug = _source(intent)
    mark = " (homebrew)" if srd.is_own(category, slug) else ""
    used = srd.lookup(category, slug).name
    return f"{scene.names[scene.actor.entity_id]} uses {used}{mark}."


def _unapplied(intent: PlayerIntent, battle: Battle) -> str:
    """The text of a spell, item or feature the engine doesn't wholly apply, for
    the assistant to apply: one that changed nothing, one that left an effect
    with a name and nothing behind it or with changes no number reads, or a
    spell that goes on doing something on later turns."""
    if intent.intent_type not in ("cast_spell", "use_item", "use_feature"):
        return ""
    own = list(takewhile(lambda event: event.type != "turn_ended", battle.events))
    category, slug = _source(intent)
    # The engine refuses a feature it doesn't resolve, so a silent one worked.
    silent = intent.intent_type != "use_feature" and all(map(_changes_nothing, own))
    if slug in CONSTRUCTS:
        return f"On later turns it attacks with the Bonus Action: `attack` with `spell`: {slug!r}."
    if silent and any(a.kind == "heal" for a in srd.lookup(category, slug).activities):
        return "It was used, and healed nothing."
    if slug == "rage":
        return ""  # what is left is Advantage on Strength checks, which make_check takes
    missing = ["what it does"] if silent else _missing(own, battle)
    if category == "spells" and not silent:
        if slug in _UNSAID:
            missing.append(_UNSAID[slug])
        if later_activities(srd.lookup("spells", slug)):
            missing.append("what it does after this turn")
    if not missing:
        return ""
    return (
        f"The rules engine doesn't work out {' or '.join(missing)}. "
        "Apply the text yourself, and if it changes someone's Hit Points or conditions, record "
        f"that with make_ruling and rule {slug!r}: {srd.text_of(category, slug)}"
    )


# What a spell with working effects does besides, which its data says nothing of.
_UNSAID = {"haste": "the extra action it gives each turn, and the lethargy when it ends"}


def _missing(own: list[CombatEvent], battle: Battle) -> list[str]:
    """What the effects among ``own`` say and no number of the fight shows."""
    # What a new form changes stands on the creature, and its effect only ends it.
    forms = {shape.effect_id for shape in battle.view.transformations.values()}
    effects = [e.effect for e in own if isinstance(e, EffectApplied) and e.effect.id not in forms]
    unread = {e.name: [_about(key) for key in unread_changes(e)] for e in effects}
    empty = dict.fromkeys(e.name for e in effects if _only_a_name(e) or None in unread[e.name])
    said = [f"what {' and '.join(empty)} does"] if empty else []
    for name, parts in unread.items():
        if parts and name not in empty:
            said.append(f"what {name} does to {' and '.join(dict.fromkeys(filter(None, parts)))}")
    return said


# What the changes the engine reads nowhere are about, by how their keys begin.
_ABOUT = {
    "system.attributes.hp": "the Hit Point maximum",
    "system.attributes.movement": "the ways of moving",
    "system.attributes.senses": "the senses",
    "system.attributes.death": "death saves",
    "system.attributes.init": "Initiative",
    "system.traits.ci": "the conditions it is immune to",
    "system.traits.languages": "the languages",
    "system.abilities": "ability checks",
    "system.skills": "skill checks",
}


def _about(key: str) -> str | None:
    return next((what for start, what in _ABOUT.items() if key.startswith(start)), None)


def _changes_nothing(event: CombatEvent) -> bool:
    """Whether the event says no more than that the action was taken. The effect
    that only marks what the caster concentrates on is such a one."""
    if isinstance(event, EffectApplied):
        return bool(event.effect.flags.get("concentration_anchor"))
    return event.type in _NO_EFFECT


def _only_a_name(effect: ActiveEffect) -> bool:
    real = srd.library().list_conditions()
    spell = effect.source.id if effect.source and effect.source.kind == "spell" else ""
    return (
        not effect.changes
        and not _hits_harder(spell)
        and not effect.flags.get("concentration_anchor")
        and not any(status in real for status in effect.statuses)
    )


def _hits_harder(spell: str) -> bool:
    """Whether the engine adds the spell's damage to later hits (Hunter's Mark)."""
    found = srd.library().get_spell(spell) if spell else None
    return found is not None and bool(on_hit_extra_damage(found))


def _source(intent: PlayerIntent) -> tuple[srd.Category, str]:
    if intent.spell_id is not None:
        return "spells", intent.spell_id
    if intent.item_id is not None:
        return "items", intent.item_id
    return "features", intent.feature_id or ""


# ── reporting ────────────────────────────────────────────────────────────────


def _story(battle: Battle) -> str:
    """What happened, one sentence each: a creature's steps joined into one
    move, and no line for what the next line says anyway."""
    told: list[CombatEvent] = []
    for event in battle.events:
        last = told[-1] if told else None
        if event.type == "turn_ended" or (
            event.type == "intent_submitted" and event.intent_type in _SAID_ANYWAY
        ):
            continue
        if not narrate([event], battle.names):
            continue  # nothing to say, so it doesn't make a turn look used
        if (
            isinstance(event, ActorMoved)
            and isinstance(last, ActorMoved)
            and last.actor_id == event.actor_id
        ):
            told[-1] = event.model_copy(
                update={
                    "from_zone": last.from_zone,
                    "distance_ft": last.distance_ft + event.distance_ft,
                }
            )
            continue
        if _idle_turn(event, last):
            told.pop()
        told.append(event)
    if told and told[-1].type == "turn_started":
        told.pop()  # the line under the story says whose turn it is
    return narrate(told, battle.names)


def _idle_turn(event: CombatEvent, last: CombatEvent | None) -> bool:
    """A turn that ends without a word: a dead creature's, or a pass."""
    return (
        last is not None
        and last.type == "turn_started"
        and event.type in ("turn_started", "round_started")
    )


def _matches(campaign: Campaign, battle: Battle) -> bool:
    """The replay stands where the last call left it."""
    hp = battle.view.tracked_hp
    return all(hp.get(c.id, c.hp) == c.hp for c in campaign.characters)


def _report(campaign: Campaign, battle: Battle, *, lead: str = "", note: str = "") -> str:
    """Save where the characters stand and write out what happened. A decided
    fight closes itself."""
    _save_characters(campaign, battle)
    story = [lead, _story(battle), note]
    decision = battle.decision()
    if decision is not None:
        return "\n".join(filter(None, [*story, _close(campaign, battle, _ENDINGS[decision])]))
    return "\n".join(filter(None, [*story, _standing(campaign, battle)]))


def _save_characters(campaign: Campaign, battle: Battle) -> None:
    view = battle.view
    for character in campaign.characters:
        if character.id not in battle.characters:
            continue
        character.hp = max(0, view.tracked_hp[character.id])
        character.dead = character.id in view.dead_ids
        character.spell_slots = dict(view.spell_slots_by_entity.get(character.id, {}))
        character.pact_slots = dict(view.pact_slots_by_entity.get(character.id, {}))
        character.counters = {
            key: dict(count)
            for key, count in view.custom_counters_by_entity.get(character.id, {}).items()
        }


def _close(campaign: Campaign, battle: Battle | None, ending: str) -> str:
    """End the fight: the characters keep what they have left."""
    fight = _running(campaign)
    campaign.fight = None
    lines = [ending]
    if battle is not None:
        rounds = battle.view.round_number
        lines[0] += f" It took {rounds} round{'s' if rounds > 1 else ''}. Dice seed {fight.seed}."
    if rulings := _rulings(fight):
        lines.append("Rulings in this fight, not from the rules engine:")
        lines += [f"- {ruling.reason}" for ruling in rulings]
    fought = {member.entity_id for member in fight.party}
    for character in campaign.characters:
        if character.id in fought:
            used = discard_used_up(character)
            gone = f" Used up: {', '.join(map(srd.marked, used))}." if used else ""
            lines.append(f"- {summary(character)}{gone}")
    return "\n".join(lines)


def _lost(campaign: Campaign, why: str) -> str:
    text = _close(campaign, None, f"The fight had to be closed: {why}.")
    return (
        f"{text}\nThis action was not taken. The characters stand as they did after the last "
        "one. Tell the players how the fight ends, or start it again with the foes left."
    )


def _standing(campaign: Campaign, battle: Battle) -> str:
    """Whose turn it is, what they can still do, and where everyone is."""
    view, actor = battle.view, battle.current()
    here = view.actor_zone[actor.entity_id]
    lines = [f"Round {view.round_number}, {battle.names[actor.entity_id]}'s turn: {_left(actor)}."]
    block = stat_block_of(view, actor.entity_id)
    if block is not None:
        lines.append(f"Attacks in this form: {', '.join(block_attacks(block).values())}.")
    if weapons := _bonus_weapons(campaign, battle):
        lines.append(
            f"A bonus attack is open with {', '.join(map(srd.marked, weapons))}: attack with "
            "bonus_action true."
        )
    grid = _running(campaign).scene
    homebrew = _homebrew(_running(campaign))
    present = [c for c in view.initiative if c.entity_id not in view.dead_ids]
    letters = _letters(battle, present)
    drawing = draw(grid, {view.actor_zone[i]: letter for i, letter in letters.items()})
    lines += ["On the map (column,row; one cell is 5 ft):", *drawing]
    ground = GridTopology(grid)
    for creature in present:
        mark = f" ({letters[creature.entity_id]})" if drawing else ""
        placed = _placed(battle, creature, here, mark, ground)
        lines.append(f"{placed}{', homebrew' if creature.entity_id in homebrew else ''}")
    fallen = [battle.names[i] for i in sorted(view.dead_ids)]
    return "\n".join([*lines, *([f"Dead: {', '.join(fallen)}."] if fallen else [])])


def _homebrew(fight: Fight) -> set[str]:
    """The foes that aren't from the SRD."""
    return {
        foe.entity_id
        for foe in fight.foes
        if srd.is_own("monsters", foe.monster_template_slug or "")
    }


def _letters(battle: Battle, present: list[Combatant]) -> dict[str, str]:
    """A letter for each creature on the map: capitals for the players' side,
    in an order that stays the same as others fall."""
    ours, theirs = iter(ascii_uppercase), iter(ascii_lowercase)
    marks = {
        entity_id: next(ours if battle.controlled(battle.view, entity_id) else theirs, "?")
        for entity_id in battle.names
    }
    return {creature.entity_id: marks[creature.entity_id] for creature in present}


def _bonus_weapons(campaign: Campaign, battle: Battle) -> list[str]:
    """The carried weapons a bonus attack could be made with now."""
    actor = battle.current().entity_id
    owner = next((c for c in campaign.characters if c.id == actor), None)
    if owner is None:
        return []
    carried = {*owner.build.equipment, UNARMED}
    opened = open_bonus_attacks(battle.handle, actor)
    return sorted({slug for attack in opened for slug in attack.weapon_ids} & carried)


def _left(actor: Combatant) -> str:
    parts = [
        "action" if actor.action_available else "",
        "additional action (not for a spell)" if actor.extra_actions_remaining else "",
        "bonus action" if actor.bonus_action_available else "",
        f"{actor.movement_remaining} ft of movement" if actor.movement_remaining else "",
        "reaction" if actor.reaction_available else "",
    ]
    text = f"has {', '.join(filter(None, parts)) or 'nothing'} left"
    if actor.attack_action_engaged and actor.attacks_remaining:
        more = actor.attacks_remaining
        text += f", with {more} more attack{'s' if more > 1 else ''} in the Attack action"
    return text


def _placed(battle: Battle, creature: Combatant, here: str, mark: str, ground: GridTopology) -> str:
    view, entity_id = battle.view, creature.entity_id
    zone = view.actor_zone[entity_id]
    away = distance_ft(here, zone)
    parts = [
        _health(battle, creature),
        f"at {zone}" + (f", {away} ft away" if away else ""),
        *_hidden(here, zone, ground),
        *sorted(view.active_conditions.get(entity_id, set())),
    ]
    if entity_id in view.knocked_out_ids:
        parts.append("knocked out")
    return f"- {battle.names[entity_id]}{mark}: {', '.join(parts)}"


def _hidden(here: str, zone: str, ground: GridTopology) -> list[str]:
    if not ground.has_line_of_sight(here, zone):
        return ["out of sight"]
    return ["behind half cover"] if ground.cover_between(here, zone) == "half" else []


def _health(battle: Battle, creature: Combatant) -> str:
    """The players' own creatures by the number, a foe as the players see it.
    SRD 5.2 Bloodied: "at half its Hit Points or fewer"."""
    view, entity_id = battle.view, creature.entity_id
    hp = view.tracked_hp.get(entity_id, creature.hp_current)
    if battle.controlled(view, entity_id):
        extra = view.tracked_temp_hp.get(entity_id, 0)
        return f"{hp}/{creature.hp_max} HP{f' (+{extra} temporary)' if extra else ''}"
    if hp <= 0:
        return "down"
    if hp * 2 <= creature.hp_max:
        return "Bloodied"
    return "hurt" if hp < creature.hp_max else "unhurt"


# ── looking and closing ──────────────────────────────────────────────────────


async def show(campaign: Campaign) -> str:
    """Where a running fight stands, without changing anything."""
    fight = _running(campaign)
    if fight.rules == rules_version():
        try:
            async with replayed(fight) as battle:
                if _matches(campaign, battle):
                    return _standing(campaign, battle)
        except ReplayError:
            pass
    return "A fight is open, but its record no longer plays back. Close it with end_fight."


def end(campaign: Campaign) -> str:
    """Close a fight the rules haven't decided: foes that flee, a truce."""
    return _close(campaign, None, "The fight is closed.")


__all__ = ["MAX_FOES", "act", "end", "rule", "show", "start"]
