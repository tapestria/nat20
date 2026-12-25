"""Tests for the CombatEvent narration renderer."""

from __future__ import annotations

from typing import Literal, get_args

from dnd5e_engine.events import (
    ActionOutcomeText,
    AreaTargeted,
    AttackRolled,
    CastFailed,
    CombatantJoined,
    CombatantLeft,
    CombatantMoved,
    CombatEvent,
    ConcentrationCheck,
    ConcentrationDropped,
    DamageApplied,
    DashTaken,
    Death,
    EffectApplied,
    EffectExpired,
    HealingApplied,
    IntentSubmitted,
    KnockedOut,
    RoundStarted,
    SaveRolled,
    SpellCast,
    TurnPhase,
    TurnStarted,
)
from dnd5e_engine.types import ActiveEffect, EffectSource
from pydantic import BaseModel

from nat20_bridge.narrate import _FORMATTERS, _SKIPPED_EVENT_TYPES, act_names, narrate

NAMES = {"char:elara": "Elara", "mon:gob-1": "Goblin 1"}


def test_attack_hit_line() -> None:
    text = narrate(
        [
            AttackRolled(
                attacker_id="char:elara",
                target_id="mon:gob-1",
                roll_total=18,
                advantage="normal",
                is_crit=False,
                is_hit=True,
            ),
            DamageApplied(target_id="mon:gob-1", amount=6, damage_type="fire", is_overkill=False),
        ],
        NAMES,
    )
    lines = text.splitlines()
    assert "Elara" in lines[0] and "Goblin 1" in lines[0] and "18" in lines[0]
    assert "hit" in lines[0].lower()
    assert "6" in lines[1] and "fire" in lines[1]


def test_a_creatures_own_refused_act_is_named() -> None:
    refused = CastFailed(
        actor_id="mon:gob-1", spell_id="", reason="unsupported_activity", action_slug="slam"
    )
    cast = refused.model_copy(update={"spell_id": "fear", "action_slug": "spellcasting"})
    assert narrate([refused, cast], NAMES).splitlines() == [
        "Goblin 1 can't use Slam (the rules engine can't work it out).",
        "Goblin 1 fails to cast Fear (the rules engine can't work it out).",
    ]


def test_a_miss_names_the_cover_it_had_to_beat() -> None:
    miss = AttackRolled(
        attacker_id="char:elara",
        target_id="mon:gob-1",
        roll_total=16,
        advantage="normal",
        is_crit=False,
        is_hit=False,
        target_cover="half",
    )
    behind_more = miss.model_copy(update={"target_cover": "three_quarters"})
    assert narrate([miss, behind_more], NAMES).splitlines() == [
        "Elara attacks Goblin 1: rolls 16, misses (half cover, +2 to AC).",
        "Elara attacks Goblin 1: rolls 16, misses (three-quarters cover, +5 to AC).",
    ]


def test_a_roll_tells_what_gave_it_advantage_or_disadvantage() -> None:
    attack = AttackRolled(
        attacker_id="mon:gob-1",
        target_id="char:elara",
        roll_total=9,
        advantage="disadvantage",
        is_crit=False,
        is_hit=False,
        causes=["Dodge"],
    )
    behind = attack.model_copy(update={"target_cover": "half"})
    cancelled = attack.model_copy(update={"advantage": "normal", "causes": ["Dodge", "Vex"]})
    unnamed = attack.model_copy(update={"causes": []})
    save = SaveRolled(
        target_id="char:elara",
        ability="dex",
        dc=14,
        roll_total=15,
        succeeded=True,
        advantage="advantage",
        natural=13,
        causes=["Dodge"],
    )
    assert narrate([attack, behind, cancelled, unnamed, save], NAMES).splitlines() == [
        "Goblin 1 attacks Elara: rolls 9, misses (Disadvantage: Dodge).",
        "Goblin 1 attacks Elara: rolls 9, misses (Disadvantage: Dodge; half cover, +2 to AC).",
        "Goblin 1 attacks Elara: rolls 9, misses "
        "(Advantage and Disadvantage cancel out: Dodge, Vex).",
        "Goblin 1 attacks Elara: rolls 9, misses (Disadvantage).",
        "Elara rolls a dex save: 15 vs DC 14, succeeds (Advantage: Dodge).",
    ]


def test_damage_tells_what_of_the_target_changed_it() -> None:
    hit = DamageApplied(
        target_id="mon:gob-1",
        amount=4,
        damage_type="fire",
        is_overkill=True,
        adjustments=["resistance", "vulnerability"],
    )
    none = hit.model_copy(update={"amount": 0, "is_overkill": False, "adjustments": ["immunity"]})
    assert narrate([hit, none], NAMES).splitlines() == [
        "Goblin 1 takes 4 fire damage (Resistance; Vulnerability; overkill).",
        "Goblin 1 takes 0 fire damage (Immunity).",
    ]


def test_attack_miss_line() -> None:
    text = narrate(
        [
            AttackRolled(
                attacker_id="char:elara",
                target_id="mon:gob-1",
                roll_total=8,
                advantage="disadvantage",
                is_crit=False,
                is_hit=False,
            ),
        ],
        NAMES,
    )
    assert "miss" in text.lower()
    assert "Elara" in text and "Goblin 1" in text


def test_attack_crit_line() -> None:
    text = narrate(
        [
            AttackRolled(
                attacker_id="char:elara",
                target_id="mon:gob-1",
                roll_total=20,
                advantage="advantage",
                is_crit=True,
                is_hit=True,
            ),
        ],
        NAMES,
    )
    assert "crit" in text.lower()


def test_an_opportunity_attack_says_so_and_names_the_weapon() -> None:
    attack = AttackRolled(
        attacker_id="char:elara",
        target_id="mon:gob-1",
        roll_total=19,
        advantage="normal",
        is_crit=False,
        is_hit=True,
        is_opportunity_attack=True,
        weapon_id="unarmed-strike",
    )
    assert narrate([attack, attack.model_copy(update={"weapon_id": None})], NAMES) == (
        "Elara's Opportunity Attack on Goblin 1 (unarmed strike): rolls 19, hits.\n"
        "Elara's Opportunity Attack on Goblin 1: rolls 19, hits."
    )


def test_round_turn_death_lines() -> None:
    text = narrate(
        [
            RoundStarted(round_number=2),
            TurnStarted(actor_id="mon:gob-1"),
            Death(target_id="mon:gob-1", reason="damage"),
        ],
        NAMES,
    )
    assert "Round 2" in text
    assert "Goblin 1" in text


def test_unknown_event_never_raises() -> None:
    from dnd5e_engine.events import DashTaken

    out = narrate(
        [
            DashTaken.model_construct(
                type="dash_taken",
                actor_id="char:elara",
                doubled_movement_remaining=60,
                budget_consumed="action",
            )
        ],
        NAMES,
    )
    assert out  # some line rendered


def test_unhandled_event_uses_generic_fallback() -> None:
    # Stands in for a type added to the engine's union after this module.
    class FutureEvent(BaseModel):
        type: Literal["future_event"] = "future_event"
        actor_id: str

    out = narrate([FutureEvent(actor_id="char:elara")], NAMES)  # type: ignore[list-item]
    assert out.startswith("[future_event]")
    assert "actor_id=char:elara" in out


def test_names_fallback_to_raw_id() -> None:
    text = narrate([TurnStarted(actor_id="unknown:1")], NAMES)
    assert "unknown:1" in text


def test_turn_phase_markers_produce_no_narration() -> None:
    """``turn_phase`` is a structural marker, not narration.

    Engine F3a emits two or three ``TurnPhase`` events at every turn boundary
    so a host can locate the boundary programmatically. This narration is fed
    to an LLM, and the boundary is already stated by the ``-- Round N --`` /
    turn-start lines, so rendering the marker through the generic fallback
    (``[turn_phase] actor_id=... phase=... round_number=...``) would spend
    tokens on pure noise. It must contribute no line at all.
    """
    text = narrate(
        [
            TurnPhase(actor_id="char:elara", phase="turn_end", round_number=1),
            RoundStarted(round_number=2),
            TurnPhase(actor_id=None, phase="round_start", round_number=2),
            TurnStarted(actor_id="char:elara"),
            TurnPhase(actor_id="char:elara", phase="turn_start", round_number=2),
        ],
        NAMES,
    )
    assert "turn_phase" not in text
    # Only the two real structural events survive — one line each, no blanks.
    lines = text.split("\n")
    assert len(lines) == 2
    assert all(line.strip() for line in lines)
    assert lines[0] == "-- Round 2 --"
    assert "Elara" in lines[1]


def test_narrating_only_markers_yields_empty_text() -> None:
    """The degenerate case: a delta containing nothing but markers narrates to
    the empty string rather than a run of blank lines."""
    assert narrate([TurnPhase(actor_id=None, phase="round_start", round_number=3)], NAMES) == ""


def test_concentration_save_narrates_exactly_one_line() -> None:
    """The engine reports a concentration save as one ``ConcentrationCheck``
    and nothing else, so it narrates as one readable line, never the raw
    ``[concentration_check] k=v`` fallback dump."""
    text = narrate(
        [ConcentrationCheck(target_id="char:elara", dc=10, roll_total=14, succeeded=True)],
        NAMES,
    )
    lines = text.splitlines()
    assert len(lines) == 1
    assert "concentration_check" not in text
    assert "Elara" in lines[0] and "concentration save" in lines[0]
    assert "14" in lines[0] and "DC 10" in lines[0] and "succeeds" in lines[0]


def test_a_failed_concentration_save_says_so() -> None:
    text = narrate(
        [ConcentrationCheck(target_id="char:elara", dc=12, roll_total=7, succeeded=False)],
        NAMES,
    )
    assert "fails" in text and "DC 12" in text


def test_a_teleport_is_told_apart_from_a_push() -> None:
    moved = {"actor_id": "char:elara", "from_zone": "0,0", "to_zone": "3,0", "distance_ft": 15}
    assert narrate([CombatantMoved(**moved, forced=False)], NAMES) == (
        "Elara teleports 15 ft (0,0 -> 3,0)."
    )
    assert narrate([CombatantMoved(**moved, forced=True)], NAMES) == (
        "Elara is pushed 15 ft (0,0 -> 3,0)."
    )


def test_an_area_names_whom_it_catches_and_spares() -> None:
    area = AreaTargeted(
        actor_id="char:elara",
        source_id="sleep",
        shape="sphere",
        size_ft=5,
        origin="5,5",
        direction=None,
        affected_ids=["mon:gob-1", "mon:gob-2"],
        excluded_ids=["char:elara"],
    )
    text = narrate([area], NAMES)
    assert text == (
        "Elara's Sleep fills a 5-ft sphere at 5,5: catches Goblin 1, mon:gob-2; spares Elara."
    )


def test_an_area_that_catches_no_one_says_so() -> None:
    area = AreaTargeted(
        actor_id="char:elara",
        source_id="burning-hands",
        shape="cone",
        size_ft=15,
        origin="0,0",
        direction=(1, 0),
        affected_ids=[],
        excluded_ids=[],
    )
    assert narrate([area], NAMES) == (
        "Elara's Burning Hands fills a 15-ft cone at 0,0: catches no one."
    )


_SPIRIT = "summon:char:elara:draconic-spirit:1"


def test_a_summon_joining_narrates_its_name_and_its_summoner() -> None:
    joined = CombatantJoined(
        entity_id=_SPIRIT,
        name="Draconic Spirit",
        stat_block_slug="draconic-spirit",
        origin_caster_id="char:elara",
        spell_id="summon-dragon",
        initiative_count=14,
        after_entity_id="char:elara",
        zone_id="0,1",
        hp_max=50,
        ac=19,
    )
    assert narrate([joined], NAMES) == "Draconic Spirit joins the fight, summoned by Elara."
    # A name the map already holds wins over the event's.
    assert narrate([joined], NAMES | {_SPIRIT: "Ember"}) == (
        "Ember joins the fight, summoned by Elara."
    )


def test_a_summon_leaving_narrates_why() -> None:
    left = CombatantLeft(entity_id=_SPIRIT, reason="zero_hp")
    names = NAMES | {_SPIRIT: "Draconic Spirit"}
    assert narrate([left], names) == "Draconic Spirit leaves the fight (zero hp)."


def test_a_knock_out_names_the_attacker() -> None:
    knocked = KnockedOut(target_id="mon:gob-1", attacker_id="char:elara")
    assert narrate([knocked], NAMES) == "Elara knocks Goblin 1 out."
    outside_a_turn = KnockedOut(target_id="mon:gob-1", attacker_id=None)
    assert narrate([outside_a_turn], NAMES) == "Goblin 1 is knocked out."


def test_every_event_type_has_a_formatter_or_is_skipped() -> None:
    # The `[type] k=v` fallback exists so narration never raises, but its dump
    # reaches the host's LLM verbatim; every type the engine emits today gets a
    # readable line or is deliberately dropped.
    union = get_args(CombatEvent)[0]
    emitted = {get_args(m.model_fields["type"].annotation)[0] for m in get_args(union)}
    assert emitted - _FORMATTERS.keys() - _SKIPPED_EVENT_TYPES == set()


def test_a_spell_cast_and_its_concentration_effect_read_as_prose() -> None:
    events = [
        IntentSubmitted(actor_id="char:elara", intent_type="cast_spell"),
        SpellCast(
            actor_id="char:elara",
            spell_id="summon-dragon",
            slot_level=5,
            ritual=True,  # the spell has the tag; no fight holds a ritual cast
            components=["V", "S", "M"],
            material="an object with the image of a dragon engraved on it worth 500+ GP",
            material_consumed=False,
            material_cost_gp=0,
        ),
        EffectApplied(
            effect=ActiveEffect(
                id="effect:summon-dragon",
                name="Summon Dragon",
                origin="cast:summon-dragon:char:elara",
                target_id="char:elara",
                flags={"concentration": True},
            )
        ),
    ]
    assert narrate(events, NAMES).splitlines() == [
        "Elara attempts cast spell.",
        "Elara casts Summon Dragon with a level 5 slot.",
        "Summon Dragon takes effect on Elara (concentration).",
    ]


def test_a_cantrip_names_no_slot() -> None:
    cast = SpellCast(
        actor_id="char:elara",
        spell_id="fire-bolt",
        slot_level=None,
        ritual=False,
        components=["V", "S"],
        material=None,
        material_consumed=False,
        material_cost_gp=0,
    )
    assert narrate([cast], NAMES) == "Elara casts Fire Bolt."


def test_the_end_of_an_effect_uses_its_display_name() -> None:
    bless = EffectSource(kind="spell", id="bless", name="Bless")
    dropped = {"target_id": "char:elara", "effect_name": "effect:blessed"}
    expired = {
        "effect_id": "effect:hunter's_mark",
        "target_id": "mon:gob-1",
        "origin": "cast:hunter's_mark:char:elara",
        "reason": "moved",
    }
    text = narrate(
        [
            ConcentrationDropped(**dropped, name="Blessed", source=bless),
            EffectExpired(**expired, name="Hunter's Mark"),
            ConcentrationDropped(**dropped),
            EffectExpired(**(expired | {"effect_id": "effect:rage"})),
        ],
        NAMES,
    )
    assert text.splitlines() == [
        "Elara loses concentration on Bless.",
        "Hunter's Mark on Goblin 1 ends (moved).",
        "Elara loses concentration on Blessed.",
        "Rage on Goblin 1 ends (moved).",
    ]


def test_a_refused_item_and_feature_are_named_without_slugs() -> None:
    item = CastFailed(
        actor_id="char:elara",
        spell_id="",
        reason="no_charges_remaining",
        item_id="wand-of-magic-missiles",
    )
    feature = CastFailed(
        actor_id="char:elara", spell_id="", reason="no_uses_remaining", feature_id="second-wind"
    )
    bare = CastFailed(actor_id="char:elara", spell_id="", reason="feature_not_granted")
    assert narrate([item, feature, bare], NAMES).splitlines() == [
        "Elara can't use Wand of Magic Missiles (no charges remaining).",
        "Elara can't use Second Wind (no uses remaining).",
        "Elara can't do that (feature not granted).",
    ]


def test_what_the_engine_leaves_to_the_host_is_quoted() -> None:
    event = ActionOutcomeText(
        actor_id="mon:gob-1",
        action_slug="gore",
        target_ids=["char:elara"],
        text=["The target falls.", "It rolls away."],
    )
    assert narrate([event], NAMES) == (
        "Goblin 1's Gore also says, for Elara: The target falls. It rolls away."
    )


def test_a_save_says_what_it_is_against_and_when_nobody_rolled() -> None:
    rolled = SaveRolled(
        target_id="mon:gob-1",
        ability="dex",
        roll_total=12,
        dc=14,
        succeeded=False,
        natural=10,
        modifier=2,
        source_id="fireball",
    )
    willing = rolled.model_copy(
        update={"target_id": "char:elara", "roll_total": 0, "natural": None, "modifier": 0}
    )
    assert narrate([rolled, willing], NAMES).splitlines() == [
        "Goblin 1 rolls a dex save: 12 vs DC 14 (Fireball), fails.",
        "Elara fails the dex save without rolling (Fireball).",
    ]


def test_healing_tells_what_was_regained() -> None:
    healing = [
        HealingApplied(target_id="char:elara", amount=7, regained=regained)
        for regained in (7, 3, 0, None)
    ]
    assert narrate(healing, NAMES).splitlines() == [
        "Elara heals 7 HP.",
        "Elara heals 3 HP (7 rolled, up to the maximum).",
        "Elara heals 0 HP (7 rolled, nothing to regain).",
        "Elara heals 7 HP.",
    ]


def test_a_hit_with_sneak_attack_says_so() -> None:
    hit = DamageApplied(target_id="mon:gob-1", amount=14, damage_type="piercing", is_overkill=False)
    text = narrate([hit.model_copy(update={"sneak_attack": True}), hit], NAMES)
    assert text.splitlines() == [
        "Goblin 1 takes 14 piercing damage, Sneak Attack included.",
        "Goblin 1 takes 14 piercing damage.",
    ]


def test_a_dash_is_told_once() -> None:
    dash = [
        IntentSubmitted(actor_id="char:elara", intent_type="dash"),
        DashTaken(actor_id="char:elara", budget_consumed="action", doubled_movement_remaining=60),
    ]
    assert narrate(dash, NAMES) == "Elara dashes (action); 60 ft of movement left."


def test_an_escape_says_what_it_is_from() -> None:
    def tries(spell_id: str | None) -> str:
        escape = IntentSubmitted(
            actor_id="char:elara", intent_type="escape_grapple", spell_id=spell_id
        )
        return narrate([escape], NAMES)

    assert tries(None) == "Elara tries to escape the grapple."
    assert tries("web") == "Elara tries to get free of Web."


def test_names_are_written_as_the_rules_write_them() -> None:
    def cast(spell: str) -> str:
        failed = CastFailed(actor_id="char:elara", spell_id=spell, reason="no_slot")
        return narrate([failed], NAMES)

    assert cast("shield-of-faith") == "Elara fails to cast Shield of Faith (no slot)."
    assert cast("hunters-mark") == "Elara fails to cast Hunter's Mark (no slot)."
    # One that the loaded content doesn't have.
    assert cast("song-of-the-deep") == "Elara fails to cast Song of the Deep (no slot)."


def test_an_act_is_called_what_its_stat_block_calls_it() -> None:
    def refused(act: str, names: dict[str, str]) -> str:
        failed = CastFailed(actor_id="mon:gob-1", spell_id="", action_slug=act, reason="no_slot")
        return narrate([failed], NAMES | names)

    names = act_names(["pirate-captain", "wereboar", "no-such-monster"])
    assert refused("captains-charm", names) == "Goblin 1 can't use Captain's Charm (no slot)."
    assert refused("captains-charm", {}) == "Goblin 1 can't use Captains Charm (no slot)."
    assert not any("(" in name for name in names.values())


def test_a_spell_that_goes_on_is_not_told_as_a_new_one() -> None:
    def told(**flags: bool) -> str:
        anchor = ActiveEffect(
            id="effect:web",
            name="Web",
            origin="cast:web:char:elara",
            target_id="char:elara",
            flags={"concentration": True, "concentration_anchor": True} | flags,
        )
        return narrate([EffectApplied(effect=anchor)], NAMES)

    assert told() == "Elara concentrates on Web."
    assert told(concentration_goes_on=True) == "Elara still concentrates on Web."
