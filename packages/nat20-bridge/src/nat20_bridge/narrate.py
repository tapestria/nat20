"""Render a sequence of ``dnd5e_engine`` ``CombatEvent``s as human-readable text.

One line per event, joined by ``\\n``. High-traffic event types get a
per-type formatter tuned for readability; every other event type — including
any future addition to the ``CombatEvent`` union — falls through to a
generic ``[type] k=v ...`` dump so this function never raises regardless of
which event it is handed. Purely structural markers (``_SKIPPED_EVENT_TYPES``)
contribute no line at all.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from dnd5e_engine.events import CombatEvent
from dnd5e_engine.lib_loader import get_lib_loader

# Dispatch table keyed by the event's discriminator (`type`). Formatters are
# typed loosely (`Any`) on purpose: each closes over one concrete event
# subclass's fields, but the shared registry has to hold them uniformly.
_Formatter = Callable[[Any, dict[str, str]], str]

_FORMATTERS: dict[str, _Formatter] = {}


def _register(event_type: str) -> Callable[[_Formatter], _Formatter]:
    def decorator(fn: _Formatter) -> _Formatter:
        _FORMATTERS[event_type] = fn
        return fn

    return decorator


def _who(entity_id: str, names: dict[str, str]) -> str:
    return names.get(entity_id, entity_id)


def _label(slug: str) -> str:
    """``cast_spell`` -> ``cast spell``; ``spell:summon-dragon`` -> ``summon dragon``."""
    return slug.rsplit(":", 1)[-1].replace("_", " ").replace("-", " ")


_SMALL_WORDS = re.compile(
    r"(?<= )(A|Against|An|And|At|By|For|From|In|Into|Of|On|Or|The|To|Via|With|Without)(?= |$)"
)


def act_names(stat_blocks: Iterable[str]) -> dict[str, str]:
    """What the actions of these monsters are called, by slug, for the ``names`` of
    ``narrate``: "Captain's Charm" can't be told from its slug. Without what stands in
    brackets after a name, such as "Bite (Wolf or Hybrid Form Only)"."""
    content = get_lib_loader()
    blocks = [content.get_monster(slug) for slug in dict.fromkeys(stat_blocks)]
    return {
        act.slug: act.name.partition("(")[0].strip()
        for block in blocks
        if block is not None
        for act in (*block.actions, *block.legendary_actions)
    }


def _title(slug: str, names: dict[str, str]) -> str:
    """The name of what has this slug: "Shield of Faith", "Hunter's Mark". What neither the
    loaded content nor ``names`` has is written as a title."""
    bare, content = slug.rsplit(":", 1)[-1], get_lib_loader()
    entry = content.get_spell(bare) or content.get_feature(bare) or content.get_item(bare)
    if entry is not None:
        return str(entry.name)
    if bare in names:
        return names[bare]
    return _SMALL_WORDS.sub(lambda word: word[0].lower(), _label(slug).title())


@_register("round_started")
def _fmt_round_started(e: Any, names: dict[str, str]) -> str:
    return f"-- Round {e.round_number} --"


@_register("round_ended")
def _fmt_round_ended(e: Any, names: dict[str, str]) -> str:
    return f"-- End of Round {e.round_number} --"


@_register("turn_started")
def _fmt_turn_started(e: Any, names: dict[str, str]) -> str:
    return f"{_who(e.actor_id, names)}'s turn begins."


@_register("turn_ended")
def _fmt_turn_ended(e: Any, names: dict[str, str]) -> str:
    return f"{_who(e.actor_id, names)}'s turn ends."


_INTENTS = {
    "reaction": "takes a Reaction",
    "disengage": "takes the Disengage action",
    "dodge": "takes the Dodge action",
    "help": "takes the Help action",
    "hide": "takes the Hide action",
    "stand_up": "stands up",
    "grapple": "tries to grapple",
    "shove": "tries to shove",
    "escape_grapple": "tries to escape the grapple",
    "drop_concentration": "stops concentrating",
}


@_register("intent_submitted")
def _fmt_intent_submitted(e: Any, names: dict[str, str]) -> str:
    who = _who(e.actor_id, names)
    if e.intent_type == "escape_grapple" and e.spell_id:
        return f"{who} tries to get free of {_title(e.spell_id, names)}."
    said = _INTENTS.get(e.intent_type)
    return f"{who} {said}." if said else f"{who} attempts {_label(e.intent_type)}."


def _mode(e: Any) -> list[str]:
    """What gave a roll Advantage or Disadvantage, as a list of one or none."""
    causes = ", ".join(getattr(e, "causes", ()))
    if e.advantage == "normal":
        # Named although neither counts: each cancelled the other out.
        return [f"Advantage and Disadvantage cancel out: {causes}"] if causes else []
    mode = e.advantage.capitalize()
    return [f"{mode}: {causes}" if causes else mode]


def _aside(notes: Sequence[str]) -> str:
    return f" ({'; '.join(notes)})" if notes else ""


# SRD 5.2 Cover, for an attack that it may have made a miss.
_COVER = {"half": "half cover, +2 to AC", "three_quarters": "three-quarters cover, +5 to AC"}


@_register("attack_rolled")
def _fmt_attack_rolled(e: Any, names: dict[str, str]) -> str:
    attacker = _who(e.attacker_id, names)
    target = _who(e.target_id, names)
    notes = _mode(e)
    if e.is_crit:
        outcome = "CRITS"
    elif e.is_hit:
        outcome = "hits"
    else:
        outcome = "misses"
        cover = _COVER.get(getattr(e, "target_cover", "none"))
        notes += [cover] if cover else []
    outcome += _aside(notes)
    if e.is_opportunity_attack:
        weapon = f" ({_label(e.weapon_id)})" if e.weapon_id else ""
        what = f"{attacker}'s Opportunity Attack on {target}{weapon}"
        return f"{what}: rolls {e.roll_total}, {outcome}."
    return f"{attacker} attacks {target}: rolls {e.roll_total}, {outcome}."


@_register("save_rolled")
def _fmt_save_rolled(e: Any, names: dict[str, str]) -> str:
    who = _who(e.target_id, names)
    outcome = "succeeds" if e.succeeded else "fails"
    against = f" ({_title(e.source_id, names)})" if e.source_id else ""
    if not e.succeeded and e.roll_total == 0 and e.natural is None and e.modifier == 0:
        return f"{who} fails the {e.ability} save without rolling{against}."
    roll = f"{e.roll_total} vs DC {e.dc}{against}"
    return f"{who} rolls a {e.ability} save: {roll}, {outcome}{_aside(_mode(e))}."


@_register("concentration_check")
def _fmt_concentration_check(e: Any, names: dict[str, str]) -> str:
    who = _who(e.target_id, names)
    outcome = "succeeds" if e.succeeded else "fails"
    return f"{who} rolls a concentration save: {e.roll_total} vs DC {e.dc}, {outcome}."


@_register("check_rolled")
def _fmt_check_rolled(e: Any, names: dict[str, str]) -> str:
    who = _who(e.actor_id, names)
    skill = f" ({e.skill})" if e.skill else ""
    if e.succeeded is None:
        outcome = f"rolls {e.roll_total}"
    else:
        outcome = f"rolls {e.roll_total}, {'succeeds' if e.succeeded else 'fails'}"
    return f"{who} makes a {e.ability}{skill} check: {outcome}{_aside(_mode(e))}."


@_register("damage_applied")
def _fmt_damage_applied(e: Any, names: dict[str, str]) -> str:
    who = _who(e.target_id, names)
    notes = [kind.capitalize() for kind in getattr(e, "adjustments", ())]
    notes += ["overkill"] if e.is_overkill else []
    sneak = ", Sneak Attack included" if getattr(e, "sneak_attack", False) else ""
    return f"{who} takes {e.amount} {e.damage_type} damage{sneak}{_aside(notes)}."


@_register("adjudicated")
def _fmt_adjudicated(e: Any, names: dict[str, str]) -> str:
    return f"RULING on {_who(e.target_id, names)}, not from the rules engine: {e.reason}"


@_register("healing_applied")
def _fmt_healing_applied(e: Any, names: dict[str, str]) -> str:
    who = _who(e.target_id, names)
    regained = getattr(e, "regained", None)
    if regained is None or regained == e.amount:
        return f"{who} heals {e.amount} HP."
    why = "up to the maximum" if regained else "nothing to regain"
    return f"{who} heals {regained} HP ({e.amount} rolled, {why})."


@_register("action_outcome_text")
def _fmt_action_outcome_text(e: Any, names: dict[str, str]) -> str:
    action = f"{_who(e.actor_id, names)}'s {_title(e.action_slug, names)}"
    targets = ", ".join(_who(i, names) for i in e.target_ids)
    return f"{action} also says, for {targets}: {' '.join(e.text)}"


@_register("condition_applied")
def _fmt_condition_applied(e: Any, names: dict[str, str]) -> str:
    who = _who(e.target_id, names)
    return f"{who} is now {e.condition}."


@_register("condition_removed")
def _fmt_condition_removed(e: Any, names: dict[str, str]) -> str:
    who = _who(e.target_id, names)
    return f"{who} is no longer {e.condition}."


@_register("area_targeted")
def _fmt_area_targeted(e: Any, names: dict[str, str]) -> str:
    who = _who(e.actor_id, names)
    caught = ", ".join(_who(i, names) for i in e.affected_ids) or "no one"
    spared = ", ".join(_who(i, names) for i in e.excluded_ids)
    tail = f"; spares {spared}" if spared else ""
    area = f"a {e.size_ft}-ft {e.shape} at {e.origin}"
    return f"{who}'s {_title(e.source_id, names)} fills {area}: catches {caught}{tail}."


def _why(reason: str) -> str:
    if reason == "unsupported_activity":
        return "the rules engine can't work it out"
    return _label(reason)


@_register("cast_failed")
def _fmt_cast_failed(e: Any, names: dict[str, str]) -> str:
    who = _who(e.actor_id, names)
    refused = e.action_slug or e.item_id or e.feature_id
    if refused and not e.spell_id:
        return f"{who} can't use {_title(refused, names)} ({_why(e.reason)})."
    if not e.spell_id:
        return f"{who} can't do that ({_why(e.reason)})."
    return f"{who} fails to cast {_title(e.spell_id, names)} ({_why(e.reason)})."


@_register("attack_failed")
def _fmt_attack_failed(e: Any, names: dict[str, str]) -> str:
    who = _who(e.actor_id, names)
    return f"{who}'s attack fails ({_label(e.reason)})."


@_register("unconscious")
def _fmt_unconscious(e: Any, names: dict[str, str]) -> str:
    who = _who(e.target_id, names)
    return f"{who} falls unconscious."


@_register("death")
def _fmt_death(e: Any, names: dict[str, str]) -> str:
    who = _who(e.target_id, names)
    return f"{who} dies."


@_register("knocked_out")
def _fmt_knocked_out(e: Any, names: dict[str, str]) -> str:
    who = _who(e.target_id, names)
    if e.attacker_id is None:
        return f"{who} is knocked out."
    return f"{_who(e.attacker_id, names)} knocks {who} out."


@_register("combatant_joined")
def _fmt_combatant_joined(e: Any, names: dict[str, str]) -> str:
    who = names.get(e.entity_id, e.name)
    return f"{who} joins the fight, summoned by {_who(e.origin_caster_id, names)}."


@_register("combatant_left")
def _fmt_combatant_left(e: Any, names: dict[str, str]) -> str:
    return f"{_who(e.entity_id, names)} leaves the fight ({_label(e.reason)})."


@_register("spell_cast")
def _fmt_spell_cast(e: Any, names: dict[str, str]) -> str:
    who = _who(e.actor_id, names)
    spell = _title(e.spell_id, names)
    if e.slot_level is None:
        return f"{who} casts {spell}."
    return f"{who} casts {spell} with a level {e.slot_level} slot."


def _effect_label(e: Any, effect_id: str, names: dict[str, str]) -> str:
    """The effect's display name, or its id made readable when the event has
    none (an effect the engine never held, or an engine without the field)."""
    return getattr(e, "name", None) or _title(effect_id, names)


def _concentration_label(e: Any, names: dict[str, str]) -> str:
    """What a creature concentrates on is the spell ("Bless"), not the effect
    it leaves ("Blessed"), whenever the event names it."""
    source = getattr(e, "source", None)
    return source.name if source is not None else _effect_label(e, e.effect_name, names)


@_register("effect_applied")
def _fmt_effect_applied(e: Any, names: dict[str, str]) -> str:
    who = _who(e.effect.target_id, names)
    if e.effect.flags.get("concentration_anchor"):
        # Of a spell that goes on once its last creature is free of it, such as Web.
        still = "still " if e.effect.flags.get("concentration_goes_on") else ""
        return f"{who} {still}concentrates on {e.effect.name}."
    concentration = " (concentration)" if e.effect.flags.get("concentration") else ""
    return f"{e.effect.name} takes effect on {who}{concentration}."


@_register("effect_expired")
def _fmt_effect_expired(e: Any, names: dict[str, str]) -> str:
    label = _effect_label(e, e.effect_id, names)
    return f"{label} on {_who(e.target_id, names)} ends ({_label(e.reason)})."


@_register("concentration_dropped")
def _fmt_concentration_dropped(e: Any, names: dict[str, str]) -> str:
    return f"{_who(e.target_id, names)} loses concentration on {_concentration_label(e, names)}."


@_register("actor_moved")
def _fmt_actor_moved(e: Any, names: dict[str, str]) -> str:
    return f"{_who(e.actor_id, names)} moves {e.distance_ft} ft ({e.from_zone} -> {e.to_zone})."


@_register("combatant_moved")
def _fmt_combatant_moved(e: Any, names: dict[str, str]) -> str:
    verb = "is pushed" if e.forced else "teleports"
    return f"{_who(e.actor_id, names)} {verb} {e.distance_ft} ft ({e.from_zone} -> {e.to_zone})."


@_register("zone_transit")
def _fmt_zone_transit(e: Any, names: dict[str, str]) -> str:
    return (
        f"{_who(e.actor_id, names)} crosses from {e.from_zone} to {e.to_zone} ({e.feet_spent} ft)."
    )


@_register("move_failed")
def _fmt_move_failed(e: Any, names: dict[str, str]) -> str:
    return f"{_who(e.actor_id, names)} can't move: {_label(e.reason)}."


@_register("dash_taken")
def _fmt_dash_taken(e: Any, names: dict[str, str]) -> str:
    who = _who(e.actor_id, names)
    left = e.doubled_movement_remaining
    return f"{who} dashes ({_label(e.budget_consumed)}); {left} ft of movement left."


@_register("death_save_started")
def _fmt_death_save_started(e: Any, names: dict[str, str]) -> str:
    return f"{_who(e.target_id, names)} is dying and starts making death saves."


@_register("death_save_rolled")
def _fmt_death_save_rolled(e: Any, names: dict[str, str]) -> str:
    who = _who(e.target_id, names)
    # A natural 1 counts as two failures, and the third is the last.
    made, failed = min(3, e.running_successes), min(3, e.running_failures)
    tally = (
        f"{made} success{'es' if made != 1 else ''}, {failed} failure{'s' if failed != 1 else ''}"
    )
    return f"{who} rolls a death save: {e.roll_total} ({_label(e.outcome)}; {tally})."


@_register("stabilized")
def _fmt_stabilized(e: Any, names: dict[str, str]) -> str:
    return f"{_who(e.target_id, names)} is stable."


@_register("temphp_applied")
def _fmt_temphp_applied(e: Any, names: dict[str, str]) -> str:
    return f"{_who(e.target_id, names)} gains {e.amount} temporary HP."


@_register("reaction_triggered")
def _fmt_reaction_triggered(e: Any, names: dict[str, str]) -> str:
    return f"{_who(e.actor_id, names)} reacts: {_title(e.reaction_name, names)}."


@_register("recharge_rolled")
def _fmt_recharge_rolled(e: Any, names: dict[str, str]) -> str:
    result = "recharges" if e.succeeded else "does not recharge"
    action = f"{_who(e.monster_id, names)}'s {_title(e.action_slug, names)}"
    return f"{action} {result} (rolled {e.roll}, needs {e.threshold})."


@_register("legendary_action_used")
def _fmt_legendary_action_used(e: Any, names: dict[str, str]) -> str:
    who = _who(e.actor_id, names)
    return f"{who} uses legendary action {_title(e.action_slug, names)} ({e.uses_remaining} left)."


@_register("legendary_resistance_used")
def _fmt_legendary_resistance_used(e: Any, names: dict[str, str]) -> str:
    who = _who(e.actor_id, names)
    return f"{who} uses Legendary Resistance to succeed instead ({e.uses_remaining} left)."


@_register("combat_ended")
def _fmt_combat_ended(e: Any, names: dict[str, str]) -> str:
    return f"-- Combat ends ({_label(e.reason)}) --"


def _fallback(event: Any, names: dict[str, str]) -> str:
    dump = " ".join(f"{k}={v}" for k, v in event.model_dump().items() if k != "type")
    return f"[{event.type}] {dump}"


def _render_one(event: Any, names: dict[str, str]) -> str:
    formatter = _FORMATTERS.get(event.type)
    if formatter is None:
        return _fallback(event, names)
    try:
        return formatter(event, names)
    except Exception:  # noqa: BLE001 - never let a formatter bug crash narration
        return _fallback(event, names)


# Structural markers with no narrative content — dropped rather than rendered.
# ``turn_phase`` (engine F3a) fires 2-3 times per turn boundary purely to tell a
# host WHERE the boundary is; the narration already marks it with the
# ``-- Round N --`` / ``It is X's turn.`` lines, and this text is fed to an LLM,
# so a raw ``[turn_phase] actor_id=... phase=...`` dump would be pure token noise.
_SKIPPED_EVENT_TYPES: frozenset[str] = frozenset({"turn_phase"})


def _says_nothing(event: Any) -> bool:
    """A structural marker, or the intent of a Dash, which ``dash_taken`` tells."""
    return event.type in _SKIPPED_EVENT_TYPES or (
        event.type == "intent_submitted" and event.intent_type == "dash"
    )


def narrate(events: Sequence[CombatEvent], names: dict[str, str]) -> str:
    """Render ``events`` as one narration line per event, joined by newlines.

    ``names`` maps entity id -> display name; ids missing from the map are
    rendered as-is. It may hold the ``act_names`` of the fight's monsters too.
    Event types without a dedicated formatter, including any type added to the
    ``CombatEvent`` union after this module was written, render via a generic
    ``[type] key=value ...`` fallback, except the purely structural types in
    ``_SKIPPED_EVENT_TYPES`` and the intent of a Dash, which
    contribute no line at all. This function never raises.
    """
    return "\n".join(_render_one(event, names) for event in events if not _says_nothing(event))
