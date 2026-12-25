"""The three fight tools: start one, act in it, close it."""

from __future__ import annotations

import re
import secrets
from collections.abc import AsyncIterator, Iterable, Iterator, Sequence
from contextlib import asynccontextmanager
from itertools import count, takewhile
from string import ascii_lowercase, ascii_uppercase
from typing import Any, Literal, cast, get_args

from dnd5e_engine import (
    Adjudication,
    CombatEvent,
    EncounterMemberSpec,
    IntentRejectedError,
    LiveCombatView,
    PlayerIntent,
    ReactionOffer,
    can_use_mastery,
    later_activities,
    open_bonus_attacks,
    preview_area,
    unread_changes,
)
from dnd5e_engine.activities.conjuration import CONSTRUCTS, SUMMONS
from dnd5e_engine.activities.teleport import TELEPORT_FEATURES, TELEPORT_SPELLS
from dnd5e_engine.death_saves import DeathSaveState
from dnd5e_engine.events import (
    ActionOutcomeText,
    ActorMoved,
    AttackRolled,
    CombatantMoved,
    ConcentrationDropped,
    ConditionApplied,
    DamageApplied,
    Death,
    EffectApplied,
    HealingApplied,
    SaveRolled,
    SpellCast,
    Unconscious,
)
from dnd5e_engine.rest import SLOTLESS_CAST_COUNTER_PREFIX
from dnd5e_engine.rules.skills import SKILL_DISPLAY_NAMES
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.spellcasting import LEAPS_FT, on_hit_extra_damage
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect
from dnd5e_engine.views import WayOut
from nat20_bridge.encounter import monster_member
from nat20_bridge.models import full_ability
from nat20_bridge.narrate import act_names, narrate

from glitnir_mcp import grants, npcs, picks, srd
from glitnir_mcp import monsters as stat_blocks
from glitnir_mcp.actions import (
    NOT_PLAYED,
    ONE_OF_ITS_AREA,
    UNARMED,
    Request,
    Scene,
    block_attacks,
    build_intent,
    find_creature,
    over_an_edge,
    spell_cast_by,
    stat_block_of,
    what_a_smite_needs,
)
from glitnir_mcp.battle import Battle, Decision, ReplayError, replayed, rules_version
from glitnir_mcp.campaign import MAX_LIVING, Campaign, Character, Command, Fight, Npc, meant
from glitnir_mcp.errors import GameError
from glitnir_mcp.gear import roll_bonuses
from glitnir_mcp.kept import SHELF
from glitnir_mcp.map_file import map_code, read_map_file
from glitnir_mcp.maps import MapName, battle_map, draw, level, places
from glitnir_mcp.names import matching, several
from glitnir_mcp.prose import plain
from glitnir_mcp.roster import WAKES, castable, derive, discard_used_up, member_spec, summary

MAX_FOES = 12
# Heroes and allies together. Every map has as many start cells for the party.
MAX_AT_PARTY_SIDE = MAX_LIVING
MAX_COMMANDS = 300
# Characters of what happened in one reply. Twelve foes between two heroes' turns take less.
_MOST_TOLD = 12_000

# The events an accepted action always reports. An action that reports nothing
# else had no effect the engine applies.
_NO_EFFECT = frozenset(
    {"intent_submitted", "spell_cast", "turn_started", "turn_ended", "turn_phase", "round_started"}
)
# The engine's reason for a spell, item or feature it can't resolve at all.
_NOT_WORKED_OUT = "unsupported_activity"
_SAID_ANYWAY = frozenset({"attack", "cast_spell", "move", "pass", "use_feature", "use_item"})
_ENDINGS: dict[Decision, str] = {
    "victory": "The fight is over: every foe is down.",
    "defeat": "The fight is over: the whole party is down.",
    "stalled": "The fight is closed: neither side can finish it.",
}
# Why a recorded fight can't go on.
_UPDATED = "the rules were updated since it began"
_MISMATCHED = "its record no longer matches the characters"
_BROKEN = "its record no longer plays back"


# Said once, when a fight starts on a map from the map server.
_NOT_PLAYED_THERE = (
    "On a map from make_map, doors stand open, and things that block the way also block sight. "
    "Light, traps and the harm of fire or lava aren't played. make_ruling covers those."
)
# An app that keeps an old list of tools doesn't show the newer ones.
_OTHER_MAPS = (
    f"On open-field, with nothing in the way. Other maps: {', '.join(get_args(MapName)[1:])}."
)
_WITH_HEIGHTS = (
    "This map has heights. One goes up and down by the steps only. Distance counts the height, and "
    "higher ground hides what is behind it. Climbing, flying, jumping down and falling aren't "
    "played, and a push stops at the edge. make_ruling can deal the damage of a fall, but it can't "
    "move anybody."
)

# ── starting ─────────────────────────────────────────────────────────────────


async def start(
    campaign: Campaign,
    *,
    monsters: Sequence[str],
    allies: Sequence[str],
    characters: Sequence[str] | None,
    distance: int,
    map_name: str,
    surprised: Literal["party", "foes"] | None,
    map_file: Any = None,
) -> str:
    """Start a fight on the built-in map of this name, or on the map server's ``map_file``."""
    if campaign.fight is not None:
        raise GameError("A fight is already running. Act in it, or close it with end_fight.")
    if not 1 <= len(monsters) <= MAX_FOES:
        raise GameError(f"Name 1 to {MAX_FOES} monsters, one entry for each.")
    party = _fighters(campaign, characters)
    if len(party) + len(allies) > MAX_AT_PARTY_SIDE:
        raise GameError(
            f"At most {MAX_AT_PARTY_SIDE} fight on the party's side, heroes and allies together."
        )
    _once_each(campaign, [*monsters, *allies])
    together = len(party) + len(allies)
    if map_file is None:
        field = battle_map(cast(MapName, map_name), distance_ft=distance)
        ours, theirs = places(field.party, together), places(field.foes, len(monsters))
    else:
        field = read_map_file(map_file, party=together, foes=len(monsters))
        # In the map's own order, which gives everyone the letter they have on its picture.
        ours, theirs = [*field.party[:together]], [*field.foes[: len(monsters)]]
    numbers = count(1)
    foes = [
        _member(campaign, name, numbers, cell, "encounter", surprised)
        for cell, name in zip(theirs, monsters, strict=True)
    ]
    helpers = [
        _member(campaign, name, numbers, cell, "party", surprised)
        for cell, name in zip(ours[len(party) :], allies, strict=True)
    ]
    campaign.fight = Fight(
        rules=rules_version(),
        seed=secrets.randbits(32),
        party=[
            member_spec(
                character,
                zone_id=cell,
                is_surprised=surprised == "party",
            )
            for cell, character in zip(ours[: len(party)], party, strict=True)
        ],
        scene=field.scene,
        map_name=None if map_file is not None else map_name,
        map_code=map_code(map_file),
        effects=[
            *(effect for c in party for effect in roll_bonuses(c.id, c.build)),
            *(effect for member in (*foes, *helpers) for effect in _lasting(member)),
        ],
        foes=[*foes, *helpers],
    )
    async with replayed(campaign.fight) as battle:
        lead = [_initiative(battle, surprised), *_allies(battle, helpers)]
        if map_file is not None:
            lead.append(_NOT_PLAYED_THERE)
        elif map_name != "open-field":
            # A map that the player saved can have the same name.
            lead.append(f"On the built-in map {map_name}.")
        else:
            lead.append(_OTHER_MAPS)
        if battle.ground.has_heights:
            lead.append(_WITH_HEIGHTS)
        return _report(campaign, battle, lead="\n".join(filter(None, lead)), whole=True)


def _once_each(campaign: Campaign, names: Sequence[str]) -> None:
    seen: set[str] = set()
    for npc in filter(None, map(campaign.called_npc, names)):
        if npc.id in seen:
            raise GameError(f"{npc.name} is named twice. An NPC fights once, on one side.")
        seen.add(npc.id)


def _member(
    campaign: Campaign,
    name: str,
    numbers: Iterator[int],
    cell: str,
    side: Literal["party", "encounter"],
    surprised: Literal["party", "foes"] | None,
) -> EncounterMemberSpec:
    """Whoever a stat block plays: an NPC by name, or else a new creature of the block."""
    late = surprised == ("party" if side == "party" else "foes")
    npc = campaign.called_npc(name)
    if npc is None:
        block = srd.lookup("monsters", _stat_block(campaign, name))
        while True:
            member = monster_member(
                block, number=next(numbers), zone_id=cell, side=side, is_surprised=late
            )
            # Two of one name in a fight, and an attack on one could hit the other.
            if not (campaign.hero(member.name) or campaign.npc(member.name)):
                return member
    if npc.dead:
        raise GameError(f"{npc.name} is dead.")
    block = npcs.needed_block(npc)
    # The type stays "Monster": the engine works out an "NPC"'s spell numbers otherwise.
    member = monster_member(block, number=1, zone_id=cell, side=side, is_surprised=late)
    return member.model_copy(
        update={"entity_id": npc.id, "name": npc.name, "hp_current": npcs.hp(npc, block)}
    )


def _lasting(member: EncounterMemberSpec) -> list[ActiveEffect]:
    block = srd.lookup("monsters", member.monster_template_slug or "")
    return stat_blocks.lasting(member.entity_id, block)


def _stat_block(campaign: Campaign, name: str) -> str:
    """The slug of the monster called ``name``, or a refusal that says who else there is."""
    try:
        return srd.find("monsters", name)
    except GameError as exc:
        if hero := meant(name, campaign.characters):
            raise GameError(
                f"{hero.name} is one of the players' characters: `characters` says which of them "
                "fight."
            ) from exc
        kept = f" NPCs: {campaign.npc_names()}." if campaign.npcs else ""
        raise GameError(f"{exc}{kept}") from exc


def _allies(battle: Battle, helpers: Sequence[EncounterMemberSpec]) -> list[str]:
    """Who else is on the party's side, and what of their stat blocks goes unused."""
    if not helpers:
        return []
    names = ", ".join(battle.names[ally.entity_id] for ally in helpers)
    said = [f"At the party's side, played by the server: {names}."]
    for ally in helpers:
        block = srd.lookup("monsters", ally.monster_template_slug or "")
        if block.legendary_action_uses or block.legendary_resistance_uses:
            said.append(
                f"{battle.names[ally.entity_id]} uses no Legendary Actions and no Legendary "
                "Resistance as an ally."
            )
    return said


def _initiative(battle: Battle, surprised: Literal["party", "foes"] | None) -> str:
    """SRD 5.2 Surprise: "that combatant has Disadvantage on their Initiative roll"."""
    order = ", ".join(f"{battle.names[c.entity_id]} {c.initiative}" for c in battle.view.initiative)
    late = {"party": "The party is", "foes": "The foes are"}.get(surprised or "", "")
    return f"Initiative: {order}." + (
        f" {late} surprised and rolled with Disadvantage." if late else ""
    )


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
    if fight.rules != rules_version():
        return _lost(campaign, _UPDATED)
    try:
        async with replayed(fight) as battle:
            if not _matches(campaign, battle):
                return _lost(campaign, _MISMATCHED)
            if request.action not in ("react", "no_reaction"):
                _nothing_asked(battle)
                if len(fight.commands) >= MAX_COMMANDS:
                    raise GameError(
                        f"A fight takes {MAX_COMMANDS} actions. Close it with end_fight."
                    )
                return await _take(campaign, fight, battle, character, request)
            asked = _asked(character, battle)
            told = len(battle.events)
        answered = [*fight.reactions, request.action == "react"]
        async with replayed(fight.model_copy(update={"reactions": answered})) as battle:
            fight.reactions = answered
            battle.told(told)
            free = request.action == "react" and asked.slot_level is None
            note = _free_cast(campaign, battle, _reactor(battle, asked)) if free else ""
            return _report(campaign, battle, note=note)
    except ReplayError:
        return _lost(campaign, _BROKEN)


def _nothing_asked(battle: Battle) -> None:
    if battle.question is not None:
        raise GameError(
            f"Not now: a player has to answer first.\n{_question(battle, battle.question)}"
        )


def _asked(character: str | None, battle: Battle) -> ReactionOffer:
    """The open question, if it is ``character``'s to answer."""
    if battle.question is None:
        raise GameError(
            "No Reaction is being asked about. The fight stops by itself and asks when a "
            "character could cast Shield or Counterspell to some use."
        )
    who = battle.names[battle.question.reactor_id]
    if character is not None and not _means(character, battle.question.reactor_id, battle):
        raise GameError(f"This Reaction is {who}'s to answer, not {character[:60]}'s.")
    return battle.question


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
        return _lost(campaign, _UPDATED)
    try:
        async with replayed(fight) as battle:
            if not _matches(campaign, battle):
                return _lost(campaign, _MISMATCHED)
            _nothing_asked(battle)
            target_id = find_creature(target, battle.view, battle.names)
            ruling = Adjudication.model_validate({**decided, "target_id": target_id})
            try:
                await battle.rule(ruling)
            except IntentRejectedError as exc:
                raise GameError(f"This ruling changes nothing: {exc.detail}.") from exc
            fight.commands.append(ruling)
            battle.keep(fight, len(fight.commands))
            return _report(campaign, battle)
    except ReplayError:
        return _lost(campaign, _BROKEN)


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
        _check_turn(character, scene, battle)
    command = Command(actor=scene.actor.entity_id, intent=build_intent(request, scene))
    caught = _who_is_caught(command.intent, scene, battle)
    if request.preview:
        if caught is None:
            if _spares_too_many(command.intent, scene, battle):
                raise GameError(
                    _refused(scene, _whom_to_spare(command.intent, scene), _left(scene.actor))
                )
            where = _why_not_there(command.intent, scene, far=True)
            raise GameError(
                "The rules engine can't show whom this would catch: it works out no area for it, "
                f"or not there. Nothing was spent.{where}"
            )
        await _try(command, scene, battle)
        caught += _to_spare(command.intent, scene, caught)
        return (
            f"{caught} Nothing was done or spent yet: leave `preview` out to do it. "
            f"{scene.names[scene.actor.entity_id]} {_left(scene.actor)}."
        )
    free = scene.casts_free(command.intent.spell_id or "")
    await _try(command, scene, battle)
    fight.commands.append(command)
    battle.keep(fight, len(fight.commands))
    notes = [
        _free_cast(campaign, battle, scene.actor) if free else "",
        _mastered(command.intent, scene, battle),
        _unapplied(command.intent, battle),
    ]
    return _report(
        campaign, battle, lead=_used(command.intent, scene), note="\n".join(filter(None, notes))
    )


async def _try(command: Command, scene: Scene, battle: Battle) -> None:
    """Take the action in ``battle``, or say why the rules refuse it."""
    # What the action would have changed by the time the reply is written.
    left = _left(scene.actor)
    try:
        await battle.act(command)
    except IntentRejectedError as exc:
        raise GameError(_refused(scene, _in_plain_words(exc.detail, scene), left)) from exc
    if battle.refused():
        intent = command.intent
        reasons = {getattr(event, "reason", "") for event in battle.events}
        said = narrate(battle.events, battle.names)
        there = _why_not_there(intent, scene, far="out of range" in said)
        if "Behind " in there:
            said = said.replace("out of range", "no clear line to it")
        told = [said + there]
        if intent.intent_type == "move" and scene.ground.has_heights:
            told.append(over_an_edge(intent.target_zone_id or "", scene))
        told += [_what_stands_in_the_way(reason, intent, scene) for reason in sorted(reasons)]
        raise GameError(_refused(scene, " ".join(filter(None, told)), left))


def _in_plain_words(detail: str, scene: Scene) -> str:
    """What the engine says of a refusal, with names in place of its ids."""
    said = re.sub(
        r"(?:\w+_id=)?'([^']+)'",
        lambda found: scene.names.get(found[1], re.sub("[_-]", " ", found[1])),
        detail,
    )
    return f"{said}."


def _what_stands_in_the_way(reason: str, intent: PlayerIntent, scene: Scene) -> str:
    """What to know or to do about a refusal that the engine gives one word for."""
    me = scene.actor.entity_id
    if reason == "out_of_range" and intent.intent_type == "attack" and intent.spell_id:
        force, spec = scene.view.constructs, CONSTRUCTS[intent.spell_id]
        cell = next(f.zone_id for f in force.values() if f.owner_id == me)
        return (
            f"{srd.name_of('spells', intent.spell_id)} is at {cell}. It moves up to "
            f"{spec.move_ft} ft and strikes a creature within {spec.reach_ft} ft of it."
        )
    if reason in ("out_of_range", "target_invalid"):
        return _what_its_target_needs(intent, scene, far=reason == "out_of_range")
    if reason == _NOT_WORKED_OUT:
        return NOT_PLAYED.format("this").partition(". ")[2]
    if reason == "no_action_economy":
        return "What it takes was used this turn already."
    if reason == "speed_zero" and (way := _own_way_out(scene.view, me)) is not None:
        return f"{_held_by(way)}: use escape_grapple first."
    if reason == "no_spellcasting" and me in scene.view.transformations:
        return "Nobody casts spells in the form of a Beast."
    if reason == "no_spellcasting" and "rage" in scene.features:
        return "Nobody casts spells while raging."
    if reason == "invalid_form" and intent.spell_id:
        return (
            "`form` takes a Beast whose Challenge Rating is no higher than the target's, or than "
            "the level of a target without one. find_monsters lists Beasts."
        )
    if reason == "invalid_form":
        return (
            "`form` takes a Beast that the Druid's level allows: its text gives the highest "
            "Challenge Rating, and from which level it may fly."
        )
    return ""


def _what_its_target_needs(intent: PlayerIntent, scene: Scene, *, far: bool) -> str:
    """Why the engine turned down whom an action was aimed at."""
    if intent.excluded_target_ids:
        return _whom_to_spare(intent, scene)
    if intent.target_ids and (leap := LEAPS_FT.get(intent.spell_id or "")):
        first = scene.names[intent.target_ids[0]]
        return f"It leaps to the others from the first one named: up to {leap} ft from {first}."
    if not far and (intent.spell_id == "spare-the-dying" or intent.item_id == "healers-kit"):
        return "It is for a character at 0 HP who is neither dead nor stable."
    return what_a_smite_needs(intent.spell_id)


_SCULPTS = "sculpt-spells"


def _whom_to_spare(intent: PlayerIntent, scene: Scene) -> str:
    """What `spare` takes, and what is missing for it here."""
    rule = (
        "`spare` is for a spell that lets its caster choose, and for the Evocation spells of "
        "someone with Sculpt Spells: up to 1 + the spell's level creatures that they see."
    )
    spell = srd.library().get_spell(intent.spell_id or "")
    if spell is None:
        return rule
    if str(spell.school) != "evo":
        return f"{rule} {spell.name} is no Evocation spell."
    if _SCULPTS in scene.features:
        return rule
    evoker = srd.lookup("subclasses", "evoker")
    level = next(grant.level for grant in evoker.granted_features if grant.slug == _SCULPTS)
    name = scene.names[scene.actor.entity_id]
    return f"{rule} {name} doesn't have Sculpt Spells: an Evoker gets it at Wizard level {level}."


def _spares_too_many(intent: PlayerIntent, scene: Scene, battle: Battle) -> bool:
    """Whether the engine places the area once nobody is left out of it."""
    if not intent.excluded_target_ids:
        return False
    for_all = intent.model_copy(update={"excluded_target_ids": None, "target_ids": None})
    return preview_area(battle.handle, scene.actor.entity_id, for_all) is not None


def _to_spare(intent: PlayerIntent, scene: Scene, caught: str) -> str:
    """Tell an Evoker that a friend in the area can be kept safe."""
    spell = srd.library().get_spell(intent.spell_id or "")
    if (
        spell is None
        or str(spell.school) != "evo"
        or _SCULPTS not in scene.features
        or "(a friend)" not in caught
    ):
        return ""
    return " Sculpt Spells can keep friends safe: name them in `spare`."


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
        ground=battle.ground,
        names=battle.names,
        actor=actor,
        equipment=owner.build.equipment if owner else (),
        spells=tuple(castable(owner)) if owner else (),
        forms=tuple(picks.named(owner.picks, "form")) if owner else (),
        on_oneself=frozenset(grants.on_oneself(sheet) if sheet else ()),
        features=tuple(sheet.features) if sheet else (),
    )


def _check_turn(character: str, scene: Scene, battle: Battle) -> None:
    name = scene.names[scene.actor.entity_id]
    if not _means(character, scene.actor.entity_id, battle):
        raise GameError(f"It is {name}'s turn, not {character[:60]}'s.")


def _means(wanted: str, entity_id: str, battle: Battle) -> bool:
    """Whether ``wanted`` names this creature of the players. Refused when it fits another of
    theirs too. A part of a name is never a foe's here: "Stone" is Mira Stone, whatever Stone
    Giant she fights."""
    names, view = battle.names, battle.view
    played = {i: name for i, name in names.items() if battle.controlled(view, i)}
    found = matching(wanted, names, part=False) or matching(wanted, played)
    if entity_id in found and len(found) > 1:
        raise several(wanted, [names[i] for i in found])
    return entity_id in found


def _refused(scene: Scene, why: str, left: str) -> str:
    return (
        f"Not possible, and nothing was spent. {why}\n"
        f"It is still {scene.names[scene.actor.entity_id]}'s turn: {left}."
    )


def _who_is_caught(intent: PlayerIntent, scene: Scene, battle: Battle) -> str | None:
    """Everyone the area would catch, friends too, or ``None`` for an action without
    an area or with one the engine will refuse. Refuses an area that misses a creature
    or the cell the assistant named: a Cone too short, a Sphere that doesn't reach the
    second."""
    me = scene.actor.entity_id
    named = {*(intent.target_ids or filter(None, [intent.target_id]))} - {me}
    # A spell for "up to six creatures" in its area takes the ones named.
    area = preview_area(battle.handle, me, intent.model_copy(update={"target_ids": None}))
    if area is None:
        return None
    aimed_at = {scene.names[i]: scene.view.actor_zone[i] for i in named}
    if cell := intent.target_zone_id:
        aimed_at[cell] = cell
    missed = [name for name, zone in aimed_at.items() if zone not in area.cells]
    ground = scene.ground
    where = f"{area.size_ft}-ft {area.shape} from {area.origin}{_height(area.origin, ground)}"
    if missed:
        behind = scene.behind(area.origin, {name: aimed_at[name] for name in missed})
        solid = {"a wall": "something solid stands", "higher ground": "higher ground lies"}
        between = " and ".join(
            f"{solid[what]} between {area.origin} and {', '.join(sorted(names))}"
            for what, names in behind.items()
        )
        between = between and f": {between}"
        if area.shape == "emanation":
            instead = "Move first, or leave that name out."
        elif area.direction is not None:
            instead = (
                "It points in one of eight directions from its user. Move first, or name only "
                "creatures or a `cell` that it can reach."
            )
        else:
            instead = "Aim it at a `cell` that catches everyone meant, or leave that name out."
        raise GameError(
            _refused(
                scene,
                f"The {where} wouldn't reach {', '.join(sorted(missed))}{between}. {instead}",
                _left(scene.actor),
            )
        )
    caught = [
        f"{scene.names[i]} ({'the caster' if i == me else 'a friend'})"
        if i in scene.friends
        else scene.names[i]
        for i in area.affected_ids
    ]
    spared = [scene.names[i] for i in area.spared_ids]
    return (
        f"The {where} would catch {', '.join(caught) or 'no one'}"
        f"{f', and spare {", ".join(spared)}' if spared else ''}."
    )


def _why_not_there(intent: PlayerIntent, scene: Scene, *, far: bool) -> str:
    """What is in the way of the place or the creatures it was aimed at: the engine
    calls all of it out of range (``far``) or an invalid target."""
    zones, ground = scene.view.actor_zone, scene.ground
    here = zones[scene.actor.entity_id]
    targets = intent.target_ids or filter(None, [intent.target_id])
    aimed_at = {scene.names[t]: zones[t] for t in targets if t != scene.actor.entity_id}
    said = []
    if (cell := intent.target_zone_id) is not None:
        aimed_at[cell] = cell
        standing = [
            scene.names[c.entity_id]
            for c in scene.view.initiative
            if c.is_alive and zones[c.entity_id] == cell
        ]
        height = _height(cell, ground)
        said.append(f"{cell}{height and f'{height},'} is {ground.distance_ft(here, cell)} ft away.")
        said += [f"{name} stands at {cell}." for name in standing]
        if "blinded" in scene.view.active_conditions.get(scene.actor.entity_id, set()) and (
            _must_be_seen(intent)
        ):
            said.append(f"{scene.names[scene.actor.entity_id]} is Blinded and can't see it.")
    told = far or len(aimed_at) > 1
    for name, zone in aimed_at.items():
        if name != cell and (told or ground.elevation_ft(zone) != ground.elevation_ft(here)):
            away = ground.distance_ft(here, zone)
            said.append(f"{name}, at {zone}{_height(zone, ground)}, is {away} ft away.")
    for what, hidden in scene.behind(here, aimed_at).items():
        said.append(f"Behind {what} from here: {', '.join(hidden)}.")
    return "".join(f" {line}" for line in said)


def _must_be_seen(intent: PlayerIntent) -> bool:
    """Whether it goes to a place its user "can see", as a teleport and a conjured
    creature do."""
    slug = intent.spell_id or intent.feature_id or ""
    teleport = TELEPORT_SPELLS.get(slug) or TELEPORT_FEATURES.get(slug)
    return slug in SUMMONS or (teleport is not None and teleport.seen)


def _used(intent: PlayerIntent, scene: Scene) -> str:
    if intent.intent_type not in ("use_item", "use_feature"):
        return ""
    category, slug = _source(intent)
    mark = " (homebrew)" if srd.is_own(category, slug) else ""
    used = srd.shown(srd.lookup(category, slug).name)
    return f"{scene.names[scene.actor.entity_id]} uses {used}{mark}."


def _unapplied(intent: PlayerIntent, battle: Battle) -> str:
    """The text of a spell, item or feature the engine doesn't wholly apply, for
    the assistant to apply: one that changed nothing, one that left an effect
    with a name and nothing behind it or with changes no number reads, or a
    spell that goes on doing something on later turns."""
    if intent.intent_type not in ("cast_spell", "use_item", "use_feature"):
        return ""
    own = list(takewhile(lambda event: event.type != "turn_ended", battle.events))
    category, slug = _whose_text(intent)
    # The engine refuses a feature it doesn't resolve, so a silent one worked.
    silent = intent.intent_type != "use_feature" and all(map(_changes_nothing, own))
    if intent.spell_id in CONSTRUCTS:
        return f"On later turns it attacks with the Bonus Action: `attack` with `spell`: {slug!r}."
    if silent and any(a.kind == "heal" for a in srd.lookup(category, slug).activities):
        return "It was used, and healed nothing."
    if slug == "rage":
        return ""  # what is left is Advantage on Strength checks, which make_check counts
    where = f" at {intent.target_zone_id}" if intent.target_zone_id else ""
    name = srd.name_of(category, slug)
    missing = [f"what it does{where}"] if silent else _missing(own, battle, name)
    if unhurt := _failed_for_nothing(own, srd.lookup(category, slug)):
        who = ", ".join(battle.names[target] for target in unhurt)
        missing.append(f"what the failed save does to {who}")
    if category == "spells" and not silent:
        if slug in _UNSAID:
            missing.append(_UNSAID[slug])
        # What Dimension Door has for later is the damage of a teleport that fails.
        elif slug not in TELEPORT_SPELLS and later_activities(srd.lookup("spells", slug)):
            missing.append("what it does after this turn")
    if not missing:
        return ""
    done = any(isinstance(event, DamageApplied | HealingApplied) for event in own)
    return (
        f"{'The Hit Points in the story are changed already. ' if done else ''}"
        f"The rules engine doesn't work out {' or '.join(missing)}. Apply "
        f"{'only that' if done else 'it'} yourself from the text, and if it changes someone's Hit "
        f"Points or conditions, record that with make_ruling and rule {slug!r}: "
        f"{srd.text_of(category, slug)}"
    )


# What a spell with working effects does besides, which its data says nothing of.
_UNSAID = {
    "ice-knife": "the explosion and its saving throw",
    **dict.fromkeys(ONE_OF_ITS_AREA, "the saves of the others in its area"),
    **dict.fromkeys(
        ("blade-barrier", "wall-of-fire", "wall-of-thorns", "wind-wall"),
        "the saves of the others in its area, and what it does after this turn",
    ),
    "stinking-cloud": "the saves of the others in its area and of whoever starts a later turn "
    "there, and that a creature Poisoned by it can't take an action or a Bonus Action",
    "haste": "the extra action it gives each turn, and the lethargy when it ends",
    **dict.fromkeys(
        ("black-tentacles", "cloudkill", "insect-plague", "moonbeam"),
        "its area on later turns: who is harmed there, or as it moves",
    ),
    **dict.fromkeys(
        ("conjure-animals", "flaming-sphere", "guardian-of-faith"),
        "what stays there: whom it harms on later turns, and where it moves",
    ),
    **dict.fromkeys(
        ("dragons-breath", "flame-blade", "produce-flame", "vampiric-touch"),
        "using it again on later turns",
    ),
    "web": "who gets caught on a later turn, and the fire",
}


def _failed_for_nothing(own: list[CombatEvent], entry: Any) -> list[str]:
    """Who failed a save of ``entry`` that its data gives no result for, such as Command's."""
    if not any(
        a.kind == "save" and not a.effects and not (a.damage and a.damage.parts)
        for a in entry.activities
    ):
        return []
    failed = [
        e.target_id
        for e in own
        if isinstance(e, SaveRolled) and not e.succeeded and e.source_id == entry.slug
    ]
    changed = {
        e.effect.target_id if isinstance(e, EffectApplied) else e.target_id
        for e in own
        if isinstance(e, ConditionApplied | DamageApplied | EffectApplied)
    }
    return [target for target in dict.fromkeys(failed) if target not in changed]


def _missing(own: list[CombatEvent], battle: Battle, used: str) -> list[str]:
    """What the effects among ``own`` say and no number of the fight shows. ``used`` is what
    brought them about."""
    # What a new form changes stands on the creature, and its effect only ends it.
    forms = {shape.effect_id for shape in battle.view.transformations.values()}
    dead = {e.target_id for e in own if isinstance(e, Death)}
    effects = [
        e.effect
        for e in own
        if isinstance(e, EffectApplied)
        and e.effect.id not in forms
        and e.effect.target_id not in dead
    ]
    unread = {e.name: [_about(key) for key in unread_changes(e)] for e in effects}
    empty = dict.fromkeys(e.name for e in effects if _only_a_name(e) or None in unread[e.name])
    verb = "do" if len(empty) > 1 else "does"
    said = [f"what {'else ' if used in empty else ''}{_and(empty)} {verb}"] if empty else []
    for name, parts in unread.items():
        if parts and name not in empty:
            said.append(f"what {name} does to {' and '.join(dict.fromkeys(filter(None, parts)))}")
    return said


def _and(names: Iterable[str]) -> str:
    *most, last = names
    return f"{', '.join(most)} and {last}" if most else last


# What the changes the engine reads nowhere are about, by how their keys begin.
_ABOUT = {
    "system.attributes.hp": "the Hit Point maximum",
    "system.attributes.movement": "the ways of moving",
    "system.attributes.senses": "the senses",
    "system.attributes.death": "death saves",
    "system.attributes.init": "Initiative",
    "system.traits.ci": "the conditions it is immune to",
    "system.traits.languages": "the languages",
    "system.abilities": "ability checks that fight_action rolls (make_check counts it)",
    "system.skills": "skill checks that fight_action rolls, such as hide (make_check counts it)",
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


def _whose_text(intent: PlayerIntent) -> tuple[srd.Category, str]:
    """The entry that says what the action does: of an item that casts a spell, the spell."""
    category, slug = _source(intent)
    spell = spell_cast_by(slug, intent.activity_id) if category == "items" else None
    return ("spells", spell) if spell else (category, slug)


# ── reporting ────────────────────────────────────────────────────────────────


def _story(campaign: Campaign, battle: Battle) -> str:
    """What happened, one sentence each: a creature's steps joined into one
    move, and no line for what the next line says anyway."""
    told: list[CombatEvent] = []
    quoted: set[str] = set()
    for event in _dropped_once(_with_curses(battle)):
        if isinstance(event, ActionOutcomeText):
            told.append(_in_words(event, campaign, battle, quoted))
            continue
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
    told = [_with_heights(event, battle.ground) for event in told]
    if told and told[-1].type == "turn_started":
        told.pop()  # the line under the story says whose turn it is
    blocks = [foe.monster_template_slug or "" for foe in _running(campaign).foes]
    story = _shortened(narrate(told, battle.names | act_names(blocks)))
    return f"{story}\n{_YOURS}" if quoted else story


def _with_heights(event: CombatEvent, ground: GridTopology) -> CombatEvent:
    """A move from one height to another says how high it ends."""
    if not isinstance(event, ActorMoved | CombatantMoved):
        return event
    before, now = map(ground.elevation_ft, (event.from_zone, event.to_zone))
    if before == now:
        return event
    height = level(now) if now else "height 0 ft"
    return event.model_copy(update={"to_zone": f"{event.to_zone}, {height}"})


def _dropped_once(events: Iterable[CombatEvent]) -> Iterator[CombatEvent]:
    """The ``events`` with a lost concentration once: the engine tells it for each creature
    the spell was on."""
    dropped: set[tuple[str, str]] = set()
    for event in events:
        if isinstance(event, SpellCast):
            dropped.clear()
        elif isinstance(event, ConcentrationDropped):
            if (lost := (event.target_id, event.effect_name)) in dropped:
                continue
            dropped.add(lost)
        yield event


_WHEN_CURSED_FALL = re.compile(r"If the cursed target drops to 0 Hit Points,[^.]*\.")


def _with_curses(battle: Battle) -> Iterator[CombatEvent]:
    """What happened, and after the fall of a hero whom a lycanthrope cursed, what its text
    says of that. The curse can be many turns old."""
    curses: dict[str, ActionOutcomeText] = {}
    down: set[str] = set()
    old = len(battle.earlier)
    for place, event in enumerate([*battle.earlier, *battle.events]):
        if place >= old:
            yield event
        if isinstance(event, HealingApplied):
            down.discard(event.target_id)
        elif isinstance(event, Unconscious):
            down.add(event.target_id)
            curse = curses.pop(event.target_id, None)
            if curse and place >= old:
                yield curse
        elif isinstance(event, ActionOutcomeText):
            said = _WHEN_CURSED_FALL.findall(" ".join(event.text))
            # The bite that fells the hero quotes all of it.
            for target in {*event.target_ids} - down if said else ():
                curses[target] = event.model_copy(update={"target_ids": [target], "text": said})


def _shortened(story: str) -> str:
    """The start and the end of a story too long for one reply: once the heroes are down,
    their allies can fight on for many rounds."""
    if len(story) <= _MOST_TOLD:
        return story
    half = _MOST_TOLD // 2
    start, end = story[:half].rpartition("\n")[0], story[-half:].partition("\n")[2]
    cut = story.count("\n") - start.count("\n") - end.count("\n") - 1
    return f"{start}\n({cut} lines are left out here. What they changed is counted.)\n{end}"


# Under a story that quotes the text of a stat block.
_YOURS = (
    "What the story tells is applied. A stat block's text (also says) is yours to judge for what "
    "the story doesn't tell yet: where it holds, tell it, and record Hit Points and conditions "
    "with make_ruling."
)


def _in_words(
    event: ActionOutcomeText, campaign: Campaign, battle: Battle, quoted: set[str]
) -> ActionOutcomeText:
    """The event with its text written out, the first time ``quoted`` sees it."""
    foes = {f.entity_id: f.monster_template_slug for f in _running(campaign).foes}
    slug = stat_block_of(battle.view, event.actor_id) or foes.get(event.actor_id)
    said = "\n".join(event.text)
    text = plain(said)
    if slug and (monster := srd.library().get_monster(slug)):
        for act in (*monster.actions, *monster.legendary_actions):
            if act.slug == event.action_slug:
                text = srd.act_text(monster, act, said)
    seen = text in quoted
    quoted.add(text)
    return event.model_copy(update={"text": ["as above." if seen else text]})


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
    return all(hp.get(c.id, c.hp) == c.hp for c in campaign.characters) and all(
        (npc.wounds, npc.dead) == _hurt_in(foe, battle.view)
        for npc, foe in _fighting_npcs(campaign)
    )


def _fighting_npcs(campaign: Campaign) -> list[tuple[Npc, EncounterMemberSpec]]:
    foes = {foe.entity_id: foe for foe in _running(campaign).foes}
    return [(npc, foes[npc.id]) for npc in campaign.npcs if npc.id in foes]


def _hurt_in(foe: EncounterMemberSpec, view: LiveCombatView) -> tuple[int, bool]:
    """An NPC's Hit Points lost, and whether they died, as the fight stands."""
    left = max(0, view.tracked_hp.get(foe.entity_id, foe.hp_current))
    return max(0, foe.hp_max - left), foe.entity_id in view.dead_ids


def _report(
    campaign: Campaign, battle: Battle, *, lead: str = "", note: str = "", whole: bool = False
) -> str:
    """Save where the characters stand and write out what happened. A decided
    fight closes itself."""
    _save_characters(campaign, battle)
    story = [lead, _story(campaign, battle), note]
    if battle.question is not None:
        return "\n".join(filter(None, [*story, _question(battle, battle.question)]))
    decision = battle.decision()
    if decision is not None:
        return "\n".join(filter(None, [*story, _close(campaign, battle, _ENDINGS[decision])]))
    return "\n".join(filter(None, [*story, _standing(campaign, battle, whole=whole)]))


def _question(battle: Battle, asked: ReactionOffer) -> str:
    """The Reaction the fight stopped at, and what each answer does."""
    view, who = battle.view, battle.names[asked.reactor_id]
    health = health_of(battle, _reactor(battle, asked))
    foe = battle.names[asked.triggering_actor_id]
    spell = srd.lookup("spells", asked.spell_id).name
    if asked.trigger == "hit_by_attack":
        happens = f"{foe}'s attack roll of {asked.attack_total} hits {who}'s AC {asked.armor_class}"
        does = f"+5 AC until the start of {who}'s next turn, so this attack misses"
    else:
        cast = srd.lookup("spells", asked.triggering_spell_id or "").name
        happens = f"{foe} is casting {cast}"
        does = f"{foe} makes a Constitution saving throw, and on a failure the spell is wasted"
        if asked.trigger == "targeted_by_magic_missile":
            happens += f" at {who}"
            does = f"no damage from it, and +5 AC until the start of {who}'s next turn"
    pays = "without a slot"
    if asked.slot_level is not None:
        pools = (view.spell_slots_by_entity, view.pact_slots_by_entity)
        left = sum(pool.get(asked.reactor_id, {}).get(asked.slot_level, 0) for pool in pools)
        pays = f"a level {asked.slot_level} slot, {left} left"
    return (
        f"THE FIGHT WAITS FOR A PLAYER. {happens}.\n"
        f"{who} ({health}) can cast {spell} as a Reaction ({pays}): {does}.\n"
        f"Ask {who}'s player and wait for the answer. Then call fight_action with action react to "
        "cast it, or no_reaction to let it happen."
    )


def _reactor(battle: Battle, asked: ReactionOffer) -> Combatant:
    return next(c for c in battle.view.initiative if c.entity_id == asked.reactor_id)


def _save_characters(campaign: Campaign, battle: Battle) -> None:
    view = battle.view
    for npc, foe in _fighting_npcs(campaign):
        npc.wounds, npc.dead = _hurt_in(foe, view)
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
    SHELF.forget(fight)
    lines = [ending]
    if battle is not None:
        rounds = battle.view.round_number
        lines[0] += f" It took {rounds} round{'s' if rounds > 1 else ''}. Dice seed {fight.seed}."
    else:
        lines.append(_began_against(fight))
    if rulings := _rulings(fight):
        lines.append("Rulings in this fight, not from the rules engine:")
        lines += [f"- {ruling.reason}" for ruling in rulings]
    fought = {member.entity_id for member in fight.party}
    others = {foe.entity_id for foe in fight.foes}
    lasting = False
    for character in campaign.characters:
        if character.id in fought:
            used = discard_used_up(character)
            gone = f" Used up: {', '.join(map(srd.marked, used))}." if used else ""
            left = [] if character.dead else _left_with(character.id, not character.hp, battle)
            had = f" Still {', '.join(left)}." if left else ""
            lines.append(f"- {summary(character)}{_down(character, battle)}{gone}{had}")
            lasting = lasting or bool(left)
    for npc in campaign.npcs:
        if npc.id in others:
            out = battle is not None and npc.id in battle.view.knocked_out_ids
            left = [] if npc.dead else _left_with(npc.id, out, battle)
            had = f" Still {', '.join(left)}." if left else ""
            lines.append(f"- {npc.name} (NPC): {_KNOCKED_OUT if out else _fate(npc)}{had}")
            lasting = lasting or bool(left)
    return "\n".join([*lines, *([_AFTERWARDS] if lasting else [])])


# SRD 5.2 Knocking Out a Creature.
_KNOCKED_OUT = (
    "knocked out, with 1 HP. They start a Short Rest, and stay Unconscious until they regain any "
    "Hit Points or someone uses an action for first aid (a DC 10 Wisdom (Medicine) check)."
)


def _fate(npc: Npc) -> str:
    return f"{npcs.state(npc) or 'their stat block is out of use'}."


def _down(character: Character, battle: Battle | None) -> str:
    """What a character at 0 Hit Points needs as the fight ends. SRD 5.2: a Stable
    creature "regains 1 Hit Point after 1d4 hours"."""
    if character.dead or character.hp:
        return ""
    creature = battle and next(c for c in battle.view.initiative if c.entity_id == character.id)
    state = _dying(creature) if creature else "dying"
    return (
        f" At 0 HP and {state}: change_hp when somebody heals them. They can't rest before that."
        f"{f' {WAKES}' if state == 'stable' else ''}"
    )


# Under a closed fight that somebody left with a condition.
_AFTERWARDS = (
    "Conditions aren't kept outside a fight, and the next one starts without them. Tell the "
    "players how each ends. One that its cause gives no end, as Petrified often is, stays until "
    "something in the story ends it."
)


def _left_with(entity_id: str, out: bool, battle: Battle | None) -> list[str]:
    """The conditions somebody still has as the fight ends, besides Prone, which standing
    up ends, and those of being ``out``: at 0 Hit Points or knocked out."""
    if battle is None:
        return []
    told = {"prone", "unconscious", "incapacitated"} if out else {"prone"}
    return sorted(battle.view.active_conditions.get(entity_id, set()) - told)


def _lost(campaign: Campaign, why: str) -> str:
    text = _close(campaign, None, f"The fight had to be closed: {why}.")
    return (
        f"{text}\nThis action was not taken. The characters stand as they did after the last "
        "one. Tell the players how the fight ends, or start it again with the foes left."
    )


def _began_against(fight: Fight) -> str:
    """The foes of a fight that can't be played again, for whoever wants to start another."""
    foes = ", ".join(foe.name for foe in fight.foes if foe.side != "party")
    return f"It began against {foes}. Which of them have fallen can't be told any more."


def _standing(campaign: Campaign, battle: Battle, *, whole: bool) -> str:
    """Whose turn it is, what they can still do, and where everyone is. ``whole`` shows all
    of a big map."""
    if battle.question is not None:
        return _question(battle, battle.question)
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
    if actor.action_available:
        lines += _ways_out(battle)
    grid = _running(campaign).scene
    homebrew = _homebrew(_running(campaign))
    present = [c for c in view.initiative if c.entity_id not in view.dead_ids]
    letters = letters_of(battle, present)
    drawing = draw(grid, {view.actor_zone[i]: letter for i, letter in letters.items()}, whole=whole)
    code = _running(campaign).map_code
    lines += [f"On the map{f' {code}' if code else ''} (column,row; one cell is 5 ft):", *drawing]
    for creature in present:
        mark = f" ({letters[creature.entity_id]})" if drawing else ""
        placed = _placed(battle, creature, here, mark)
        # Its letter hides the ground below it on the map.
        rough = view.actor_zone[creature.entity_id] in grid.difficult_terrain_cells
        lines.append(
            f"{placed}{', on rough ground' if rough else ''}"
            f"{', homebrew' if creature.entity_id in homebrew else ''}"
        )
    lines += [
        f"- {srd.name_of('spells', f.spell_id)} of {battle.names[f.owner_id]}: at {f.zone_id}"
        f"{_height(f.zone_id, battle.ground)}"
        for f in view.constructs.values()
    ]
    if fallen := [battle.names[i] for i in sorted(view.dead_ids)]:
        lines.append(f"Dead: {', '.join(fallen)}.")
    out = view.dead_ids | view.knocked_out_ids
    foes = [c for c in present if c.entity_id in view.encounter_ids - out]
    if foes and all(c.has_fled for c in foes):
        lines.append("Every foe left is fleeing: if nobody goes after them, end_fight fits.")
    return "\n".join(lines)


def _homebrew(fight: Fight) -> set[str]:
    """The creatures with a stat block that isn't from the SRD."""
    return {
        foe.entity_id
        for foe in fight.foes
        if srd.is_own("monsters", foe.monster_template_slug or "")
    }


def letters_of(battle: Battle, present: list[Combatant]) -> dict[str, str]:
    """A letter for each creature on the map: capitals for the players' side,
    in an order that stays the same as others fall."""
    ours, theirs = iter(ascii_uppercase), iter(ascii_lowercase)
    marks = {
        entity_id: next(ours if battle.with_the_party(battle.view, entity_id) else theirs, "?")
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


def _own_way_out(view: LiveCombatView, entity_id: str) -> WayOut | None:
    """What escape_grapple tries for this creature."""
    return next((w for w in view.ways_out_by_entity.get(entity_id, []) if w.by_itself), None)


def _held_by(way: WayOut) -> str:
    return f"Held by {srd.name_of('spells', way.spell_id)}" if way.spell_id else "Grappled"


def _ways_out(battle: Battle) -> list[str]:
    """What the current creature can do about what holds it, or an ally of it."""
    view, me = battle.view, battle.current().entity_id
    lines = []
    if (way := _own_way_out(view, me)) is not None:
        lines.append(f"{_held_by(way)}: escape_grapple takes the action for {_roll_against(way)}.")
    for entity_id, ways in view.ways_out_by_entity.items():
        other = next((w for w in ways if w.by_others), None)
        if other is None or entity_id == me or not battle.with_the_party(view, entity_id):
            continue
        frees = f"{_roll_against(other)} that frees them" if other.ability else "freeing them"
        lines.append(
            f"{battle.names[entity_id]} is held by {srd.name_of('spells', other.spell_id or '')}: "
            f"help from someone within 5 ft of them takes the action for {frees}."
        )
    return lines


def _roll_against(way: WayOut) -> str:
    ability = full_ability(way.ability or "").title()
    skill = f" ({SKILL_DISPLAY_NAMES[way.skill]}) check" if way.skill else " saving throw"
    return f"{'an' if ability[0] in 'AI' else 'a'} {ability}{skill} against DC {way.dc}"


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
    if strikes := actor.flurry_strikes_remaining:
        text += f", with {strikes} Unarmed Strike{'s' if strikes > 1 else ''} of Flurry of Blows"
    return text


def _placed(battle: Battle, creature: Combatant, here: str, mark: str) -> str:
    view, entity_id = battle.view, creature.entity_id
    zone = view.actor_zone[entity_id]
    ground = battle.ground
    away = ground.distance_ft(here, zone)
    parts = [
        health_of(battle, creature),
        *(["ally"] if is_ally(battle, entity_id) else []),
        f"at {zone}{_height(zone, ground)}" + (f", {away} ft away" if away else ""),
        *_hidden(here, zone, battle),
        *sorted(view.active_conditions.get(entity_id, set())),
        *(["fleeing"] if creature.has_fled else []),
    ]
    if entity_id in view.knocked_out_ids:
        parts.append("knocked out")
    return f"- {battle.names[entity_id]}{mark}: {', '.join(parts)}"


def _height(zone: str, ground: GridTopology) -> str:
    """How high a place lies, unless it is the map's ground."""
    feet = ground.elevation_ft(zone)
    return f", {level(feet)}" if feet else ""


def is_ally(battle: Battle, entity_id: str) -> bool:
    """On the party's side and played by the server."""
    view = battle.view
    return battle.with_the_party(view, entity_id) and not battle.controlled(view, entity_id)


def _hidden(here: str, zone: str, battle: Battle) -> list[str]:
    if not battle.ground.has_line_of_sight(here, zone):
        return ["out of sight"]
    return ["behind half cover"] if battle.ground.cover_between(here, zone) == "half" else []


def health_of(battle: Battle, creature: Combatant) -> str:
    """The players' own creatures by the number, a foe as the players see it.
    SRD 5.2 Bloodied: "at half its Hit Points or fewer"."""
    view, entity_id = battle.view, creature.entity_id
    hp = view.tracked_hp.get(entity_id, creature.hp_current)
    if battle.with_the_party(view, entity_id):
        extra = view.tracked_temp_hp.get(entity_id, 0)
        dying = f", {_dying(creature)}" if hp <= 0 and entity_id in battle.characters else ""
        return f"{hp}/{creature.hp_max} HP{f' (+{extra} temporary)' if extra else ''}{dying}"
    if hp <= 0:
        return "down"
    if hp * 2 <= creature.hp_max:
        return "Bloodied"
    return "hurt" if hp < creature.hp_max else "unhurt"


def _dying(creature: Combatant) -> str:
    saves = DeathSaveState.from_dict(creature.death_saves)
    if saves.is_stable:
        return "stable"
    return f"dying with {saves.successes} of 3 death saves made and {saves.failures} of 3 failed"


# ── looking and closing ──────────────────────────────────────────────────────


@asynccontextmanager
async def as_it_stands(campaign: Campaign, *, keeps: bool = True) -> AsyncIterator[Battle | None]:
    """The running fight, for looking at, or ``None``. ``keeps`` as in ``replayed``."""
    fight = campaign.fight
    if fight is None:
        yield None
        return
    why = _UPDATED
    if fight.rules == rules_version():
        try:
            async with replayed(fight, keeps=keeps) as battle:
                if _matches(campaign, battle):
                    yield battle
                    return
                why = _MISMATCHED
        except ReplayError:
            why = _BROKEN
    raise GameError(
        f"A fight is open and can't go on: {why}. Close it with end_fight. The characters stand "
        "as they did after the last action, so it can be started again. "
        f"{_began_against(fight)}"
    )


async def show(campaign: Campaign) -> str:
    """Where a running fight stands, without changing anything."""
    _running(campaign)
    try:
        async with as_it_stands(campaign) as battle:
            return _standing(campaign, battle, whole=True) if battle is not None else ""
    except GameError as exc:
        return str(exc)


async def end(campaign: Campaign) -> str:
    """Close a fight the rules haven't decided: foes that flee, a truce."""
    ending = "The fight is closed."
    try:
        async with as_it_stands(campaign) as battle:
            return _close(campaign, battle, ending)
    except GameError:  # it can't go on
        return _close(campaign, None, ending)


__all__ = [
    "MAX_AT_PARTY_SIDE",
    "MAX_FOES",
    "act",
    "as_it_stands",
    "end",
    "health_of",
    "is_ally",
    "letters_of",
    "rule",
    "show",
    "start",
]
