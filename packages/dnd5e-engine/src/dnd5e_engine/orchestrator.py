"""The combat seam — open a combat, drive it turn by turn, close it.

This module owns the engine's stateful combat loop and every piece of runtime
state behind it. Four coroutines are the whole public contract:

- ``start_combat`` — roll initiative, materialize runtime state, return a
  ``CombatHandle`` you thread through every later call.
- ``submit_player_intent`` — validate and resolve one PC intent.
- ``advance_monster_turn`` — run the built-in monster AI for one turn.
- ``end_combat`` — close the encounter and project a ``CombatOutcome``.

Each call emits typed ``CombatEvent`` objects, which
you read with ``narration_events`` (streaming) or ``drain_pending_events``
(pull). Live state is readable only through ``get_live``, which returns an
immutable ``LiveCombatView`` snapshot — the private
``_LiveCombat`` dataclass is never handed out.

How an intent resolves
----------------------
``submit_player_intent`` reads the intent's ``intent_type`` to pick an asset
reference (``weapon_id`` / ``spell_id`` / ``item_id`` / ``feature_id``), fetches
that typed entity through ``get_lib_loader``, and
walks its activities via the per-kind resolvers in
``activities``. Before resolving, it projects the actor's
current active effects and conditions into the resolution context, so passive
attack/damage/save modifiers land uniformly regardless of which game object
triggered the activity.

Scope and constraints worth knowing up front
--------------------------------------------
- **Determinism.** Every in-combat die is drawn from the ``random.Random``
  seeded by ``start_combat(rng_seed=...)``. Same seed + same intent sequence
  reproduces the same combat exactly, independent of global ``random`` state.
- **Movement is one route per intent.** A ``"move"`` intent names any cell;
  the engine walks the cheapest legal route there and prices the whole
  route up front.
- **Reactions are pre-armed.** The engine never pauses mid-resolution to ask a
  host "do you want to react?". A reactor arms a reaction on its own turn with
  a ``"ready"`` intent, and the engine fires it automatically when the trigger
  occurs.
- **Effects are combat-scoped.** They live in memory for the encounter and are
  discarded at ``end_combat``; persisting anything across combats is the host's
  job.

See ``docs/capabilities.md`` for the per-mechanic matrix of what is and is not
resolved today.
"""

from __future__ import annotations

import asyncio
import functools
import itertools
import logging
import pickle  # nosec B403
import random
import re
import sys
import uuid
from collections import Counter, deque
from collections.abc import AsyncIterator, Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field, replace
from typing import Any, Final, Literal, NamedTuple, cast

from dnd5e_srd_data.schema.common import (
    ActivationBlock,
    AttackActivity,
    AttackBlock,
    AttackDamageBlock,
    CastActivity,
    DamageActivity,
    DamagePartBlock,
    EnchantActivity,
    HealActivity,
    RangeBlock,
    SaveActivity,
)
from dnd5e_srd_data.schema.item import ArmorCategory, Item, Weapon, WeaponProperty
from dnd5e_srd_data.schema.monster import (
    ActionCondition,
    ActionSave,
    CreatureSize,
    Monster,
    MonsterAction,
    MonsterActionKind,
    MonsterTraitMechanic,
)
from dnd5e_srd_data.schema.spell import (
    CastingTimeUnit,
    Spell,
    SpellComponent,
    SpellDurationUnits,
    SpellEnding,
    SpellRangeUnits,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator

from dnd5e_engine.activities.actor_stats import (
    ABILITY_CODES,
    ability_modifier_of,
    ability_scores_of,
    check_modifier,
    proficiency_bonus_of,
    save_modifier,
    skill_ability,
)
from dnd5e_engine.activities.apply import apply_damage
from dnd5e_engine.activities.attack import (
    expected_weapon_damage,
    is_melee_attack,
    is_monk_weapon,
)
from dnd5e_engine.activities.build_context import build_activity_context, spell_attack_magnitudes
from dnd5e_engine.activities.conjuration import (
    CONJURATION_ALLOWLIST,
    CONSTRUCTS,
    ENCHANTED_WEAPON_FLAG,
    SUMMONED_STAT_BLOCKS,
    SUMMONS,
    TRANSFORM_FORM_FLAG,
    TRANSFORM_RIDERS,
    UNSUMMONED_ROLL_DATA,
    ConjurationCarrier,
    StatBlockMagnitudes,
    SummonRequest,
    SummonRollData,
    TransformSource,
    construct_attack_activity,
    enchant_weapon,
    evaluate_summon_formula,
    summon_attack_count,
    summon_magnitudes,
    uses_summon_roll_data,
    wild_shape_tier,
)
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.d20 import AdvantageSources, roll_d20_test
from dnd5e_engine.activities.dice import roll_damage_part
from dnd5e_engine.activities.effects import effect_id_from_name, is_condition_immune
from dnd5e_engine.activities.forced_movement import FORCED_MOVEMENT_RIDERS
from dnd5e_engine.activities.formula import MissingSpellcastingAbilityError
from dnd5e_engine.activities.monster_actions import (
    MULTIATTACK_SLUG,
    Multiattack,
    Option,
    Step,
    is_offensive,
    is_spellcasting,
    multiattack_count,
    read_multiattack,
    resolved_activities,
)
from dnd5e_engine.activities.monster_choice import (
    CONDITION_TURNS,
    OTHER_EFFECT_TURNS,
    SAVE_FAILS,
    Act,
    Use,
    best_act,
    chance,
    condition_turns,
    turn_damage,
)
from dnd5e_engine.activities.passive_stats import (
    MOVE_WALK_KEY,
    CombatantMovementModes,
    CombatantSenses,
    interpret_passive_stats,
)
from dnd5e_engine.activities.preflight import average_damage, unresolvable_formula
from dnd5e_engine.activities.resolver import resolve_activity
from dnd5e_engine.activities.save import deal_failed_save_damage, spell_save_dc
from dnd5e_engine.activities.scale import build_scale_values, feature_owners
from dnd5e_engine.activities.teleport import TELEPORT_FEATURES, TELEPORT_SPELLS, Teleport
from dnd5e_engine.areas import (
    AreaAim,
    AreaTemplate,
    aim_through,
    area_activity,
    area_cells,
    area_template,
    best_aim,
    creature_count,
    is_choice,
    is_harmful,
    select_affected,
)
from dnd5e_engine.death_saves import DeathSaveState, roll_death_save
from dnd5e_engine.events import (
    Ability,
    ActionOutcomeText,
    ActorMoved,
    Adjudicated,
    AdvantageMode,
    AdvantageSource,
    AreaTargeted,
    AttackFailed,
    AttackRolled,
    CastFailed,
    CastFailedReason,
    CheckRolled,
    CombatantJoined,
    CombatantLeft,
    CombatantLeftReason,
    CombatantMoved,
    CombatEnded,
    CombatEvent,
    ConcentrationCheck,
    ConcentrationDropped,
    ConditionApplied,
    ConditionRemoved,
    ConditionType,
    DamageApplied,
    DamageType,
    DashTaken,
    Death,
    EffectApplied,
    EffectExpired,
    EffectExpiryReason,
    HealingApplied,
    IntentSubmitted,
    IntentType,
    KnockedOut,
    LegendaryActionUsed,
    LegendaryResistanceUsed,
    MoveFailed,
    ReactionTriggered,
    RechargeRolled,
    RoundStarted,
    SaveRolled,
    SpellCast,
    Stabilized,
    TempHpApplied,
    TurnEnded,
    TurnPhase,
    TurnStarted,
    Unconscious,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.outcome import (
    CombatOutcome,
    DeathRecord,
    KnockOutRecord,
    LootDrop,
)
from dnd5e_engine.rest import (
    FEATURE_USE_COUNTER_PREFIX,
    ITEM_USE_COUNTER_PREFIX,
    SLOTLESS_CAST_COUNTER_PREFIX,
)
from dnd5e_engine.rules.character import (
    extra_attack_count,
    leveled_feature_slugs,
    mastery_categories,
    names_weapon,
    styles_from_feats,
    weapon_mastery_count,
)
from dnd5e_engine.rules.conditions import (
    Condition,
    active_condition_names,
    conditions_block_actions,
    conditions_hindering_checks,
    d20_test_penalty,
    exhaustion_level_of,
    is_condition_active,
    project_passive_check_modifiers,
    project_passive_damage_modifiers,
    project_passive_save_modifiers,
    project_speed,
)
from dnd5e_engine.rules.dice import ability_modifier, proficiency_bonus
from dnd5e_engine.rules.effects import filter_changes_by_bucket
from dnd5e_engine.rules.skills import SKILL_CODE_TO_SLUG
from dnd5e_engine.rules.uses import UsesRollData, evaluate_uses_formula
from dnd5e_engine.spatial import CoverDegree, GridTopology, SpatialTopology, cell_id, parse_cell
from dnd5e_engine.specs import (
    Adjudication,
    EncounterMemberSpec,
    GridScene,
    PartyMemberSpec,
)
from dnd5e_engine.spellcasting import (
    LEAPS_FT,
    attack_count,
    cast_activities,
    counted_activity,
    creatures_affected,
    follows_a_hit,
    on_hit_extra_damage,
    only_on_its_caster,
    spell_component_metadata,
)
from dnd5e_engine.turn_lifecycle import (
    TurnLifecycle,
    run_round_start,
    run_turn_end,
    run_turn_start,
)
from dnd5e_engine.types.combat import BehaviorProfile, Combatant, MonsterActionUses, WornArmor
from dnd5e_engine.types.conditions import ActiveCondition
from dnd5e_engine.types.effects import (
    ActiveEffect,
    ActiveEffectChange,
    ActiveEffectDuration,
    EffectSource,
)
from dnd5e_engine.views import (
    AreaPreview,
    BonusAttack,
    BonusAttackKind,
    BonusAttackPayment,
    LiveCombatView,
    WayOut,
)

_LOGGER = logging.getLogger(__name__)


# ── Typed boundary-input models ─────────────────────────────────────────────
#
# PartyMemberSpec, EncounterMemberSpec, GridScene live in
# ``dnd5e_engine.specs`` (imported above). They are pure value-typed payloads
# the host passes into ``start_combat`` and have no app.* dependencies.

# SRD §Reactions — the closed set of trigger conditions the pre-armed reaction
# queue recognizes. Typed-semantics rule: a field over
# a closed set is a Literal, never bare str. These three are the exact values
# ``PlayerIntent.reaction_trigger``'s own docstring already named as its
# intended examples.
ReactionTrigger = Literal["cast_spell", "hit_by_attack", "targeted_by_magic_missile"]


@dataclass(frozen=True)
class ReactionOffer:
    """A Reaction a creature could take now: what ``start_combat``'s
    ``choose_reaction`` is asked about.

    ``slot_level`` is the lowest slot that pays for the spell, ``None`` for a cast
    without one. ``attack_total`` and ``armor_class`` are set for
    ``"hit_by_attack"``, the attack total having hit that Armor Class (cover
    included); ``triggering_spell_id`` for the other two triggers.
    """

    reactor_id: str
    spell_id: str
    slot_level: int | None
    trigger: ReactionTrigger
    triggering_actor_id: str
    attack_total: int | None = None
    armor_class: int | None = None
    triggering_spell_id: str | None = None


#: Answers a ``ReactionOffer``: does the creature take that Reaction?
type ReactionChoice = Callable[[ReactionOffer], bool]

# SRD 5.2 granted dice a creature spends on its own roll. One today: "That
# creature gains one of your Bardic Inspiration dice."
GrantedDie = Literal["feature_grant:bardic-inspiration"]


class PlayerIntent(BaseModel):
    """A PC's submitted intent for the current turn.

    The seam carries the union of optional asset references the intent-
    to-IR resolver consumes. The orchestrator chooses the right slot by
    ``intent_type`` (e.g. ``"attack"`` consumes ``weapon_id``;
    ``"cast_spell"`` consumes ``spell_id``; ``"use_item"`` consumes
    ``item_id``); ``feature_id`` rides alongside for class-feature
    activations (``"use_feature"``).
    """

    model_config = ConfigDict(extra="forbid")

    intent_type: IntentType
    spell_id: str | None = None
    target_id: str | None = None
    # C17 — SRD 5.2 "one creature or several": per-instance targets for a spell
    # whose activity carries a ``target.affects.count`` formula (Magic Missile
    # darts, Hold Person's extra Humanoids; duplicates = several darts on one
    # creature), or the creatures an area of "up to N creatures" affects (Slow,
    # Mass Cure Wounds: at most N, no repeats). Ignored (with ``target_id`` used)
    # for activities without a count.
    target_ids: tuple[str, ...] | None = None
    item_id: str | None = None
    weapon_id: str | None = None
    feature_id: str | None = None
    # SRD §Channel Divinity — the specific activity to resolve when a
    # USE_FEATURE names a multi-activity feature that is a repertoire of
    # ALTERNATIVES (Channel Divinity: Divine Spark Heal vs Save vs Turn Undead;
    # Cunning Strike's four options). Names one of the feature's activity ids.
    # ``None`` (the common case) leaves single-activity features unchanged and
    # keeps the safe no-op reject for a multi-activity feature (never guess).
    # On a ``cast_spell``: which of ``spellcasting.cast_options`` the caster
    # picks (Hex's ability, Enlarge or Reduce, a wall or a ring); ``None`` picks
    # the first.
    activity_id: str | None = None
    slot_level: int | None = None
    # Charges to spend on a variable-cost item invocation (wand upcast).
    # Validated by the use_item charge gate against consumption.scaling.
    charges_to_spend: int | None = Field(default=None, ge=1)
    # SRD 5.2 Lay on Hands: "draw power from the pool of healing to restore a
    # number of Hit Points to that creature, up to the maximum amount remaining
    # in the pool." The points a ``use_feature`` draws from an activity whose
    # own-pool cost scales by amount (Foundry ``consumption.scaling``): both its
    # ``@scaling`` value and what it spends. Omitted → 1. Refused with
    # ``CastFailed(reason="invalid_charge_spend")`` on an activity that doesn't
    # scale by amount, or above the points left. Ignored by other intent types.
    pool_points: int | None = Field(default=None, ge=1)
    # SRD 5.2 Bardic Inspiration: "Once within the next hour when the creature
    # fails a D20 Test, the creature can roll the Bardic Inspiration die and add
    # the number rolled to the d20, potentially turning the failure into a
    # success." On an ``attack``: roll the die the attacker holds if the attack
    # roll misses — a hit or a natural 1 keeps it banked. No die to roll →
    # ``AttackFailed(reason="no_granted_die")`` before anything is spent.
    # Ignored by other intent types (saves and checks carry no such choice).
    redeem_granted_die: GrantedDie | None = None
    # SRD §Reactions — the trigger condition a ``"ready"`` intent pre-arms
    # 's pending-reaction queue). Consumed by
    # ``_pop_pending_reaction`` / ``_drain_targeted_reactions`` when a
    # matching triggering intent is later submitted by any combatant.
    reaction_trigger: ReactionTrigger | None = None
    # SRD §Movement — the destination cell id (``cell_id(col, row)``) of a
    # ``"move"``; also the space a conjuration names (Spiritual Weapon's force,
    # Summon Dragon's spirit), where a teleport leads (Misty Step), and the point
    # of an area: where a Sphere, a Cylinder or a Cube within range is placed, or
    # what a Cone, a Line or a Cube that starts at the actor is aimed through. An
    # area's cell counts before ``target_id``.
    target_zone_id: str | None = None
    # C16 — SRD 5.2 §Areas of Effect: a Cone / Line / Cube "extends … in a
    # direction its creator chooses". Grid offset vector ``(dcol, drow)``; only
    # the sign of each component matters (one of the 8 grid directions). When
    # omitted for a directional template the orchestrator picks the direction that
    # covers ``target_zone_id`` or ``target_id``. A Cube within range is placed at
    # that point; given a direction and no ``target_zone_id``, it extends from the
    # actor's own space. Ignored for sphere / cylinder and non-AoE intents.
    direction: tuple[int, int] | None = None
    # SRD 5.2 "Each creature of your choice in a 5-foot-radius Sphere" — the
    # creatures an area of your choice spares. ``None`` (the default) spares
    # the actor's allies and the actor itself when the area harms (a save or
    # damage), and its enemies when it helps; ``()`` spares nobody, so the
    # actor opts itself in. Also whom an Evoker's Sculpt Spells protects from an
    # Evocation spell's area: at most 1 plus the spell's level, creatures it can
    # see, never itself. Refused with ``target_invalid`` before anything is
    # spent when an id is not in the combat, or when an attack, cast, item use
    # or feature use resolves neither. Other intents ignore it.
    excluded_target_ids: tuple[str, ...] | None = None
    # SRD 5.2 Saving Throws: "If you don't want to resist the effect, you can
    # choose to fail the save without rolling." The creatures that choose so for
    # every save this intent asks of them. An id that makes no save changes
    # nothing.
    willing_target_ids: tuple[str, ...] = ()
    # SRD §Combat — Dash / Disengage budget choice. False → Action (default).
    # True → Bonus Action: for ``dash`` and ``disengage`` only with Cunning
    # Action among the granted features (SRD 5.2 Rogue 2), else
    # ``IntentRejectedError("no_action_economy")``.
    # On an Unarmed Strike ``attack`` by an attacker whose Martial Arts is
    # active it asks for SRD 5.2's "Bonus Unarmed Strike. You can make an
    # Unarmed Strike as a Bonus Action.", before or after the Attack action
    # (which keeps the turn open for it); without Martial Arts it changes
    # nothing there (an Attack-action swing).
    use_bonus_action: bool = False
    # SRD 5.2 Unarmed Strike — Shove: "you either push it 5 feet away or
    # cause it to have the Prone condition" — the shover's pre-declared
    # choice (no player-facing choice prompt exists at this seam). False
    # (default) -> Prone; True -> a 5-ft forced push via ``push_combatant``.
    # Duck-typed hosts that never set this field keep the default Prone
    # behaviour unaffected.
    shove_push: bool = False
    # SRD 5.2 Versatile property — "The weapon deals that damage when used
    # with two hands to make a melee attack." The attacker's pre-declared
    # grip choice for THIS attack (no player-facing choice prompt exists at
    # this seam). False (default) keeps the one-handed die. Ignored unless
    # the weapon carries ``WeaponProperty.VERSATILE`` and the attack is an
    # actual melee swing (a two-handed grip declared on a thrown/ranged use
    # of the same weapon is ignored, per SRD "to make a melee attack").
    two_handed: bool = False
    # SRD 5.2 §Rituals: "To cast a spell as a Ritual, a spellcaster must have
    # it prepared" — the Ritual version "takes 10 minutes longer to cast than
    # normal, but it doesn't expend a spell slot." The turn economy has no
    # room to host that extra 10 minutes, so in combat this flag is a hard
    # reject (``CastFailed(reason="ritual_in_combat")``, slot untouched).
    # Out-of-combat rituals resolve via ``spellcasting.resolve_ritual_cast``.
    as_ritual: bool = False
    # SRD 5.2 Wild Shape: "you shape-shift into a Beast form that you have
    # learned for this feature"; Polymorph: "That form can be any Beast you
    # choose that has a Challenge Rating equal to or less than the target's".
    # The corpus monster slug of the chosen form, for a ``use_feature`` of
    # Wild Shape or a ``cast_spell`` of Polymorph; a missing or illegal form is
    # refused with ``CastFailed(reason="invalid_form")`` before anything is
    # spent. Ignored by other intents.
    form_id: str | None = None
    # SRD 5.2 Wild Shape: "Your game statistics are replaced by the Beast's
    # stat block". An action slug on the actor's current stat block (its Beast
    # form, or a monster's own): an ``attack`` that makes one attack with that
    # action instead of a weapon. An action the stat block lacks, or one that
    # makes no attack roll, is refused with
    # ``AttackFailed(reason="action_unavailable")``. Ignored by other intents.
    stat_block_action_id: str | None = None
    # SRD 5.2 Knocking Out a Creature: "When you would reduce a creature to 0
    # Hit Points with a melee attack, you can instead reduce the creature to 1
    # Hit Point. The creature then has the Unconscious condition." The
    # attacker's choice for THIS attack: every melee hit it lands this intent
    # pulls the blow. Refused with ``IntentRejectedError("knock_out_not_melee")``
    # before anything is spent when any attack it resolves is not a melee
    # attack: a ranged weapon, a Thrown melee weapon at a target beyond its
    # reach, a multiattack with a ranged part. A save-based rider after the hit
    # is not pulled. Ignored by other intent types.
    knock_out: bool = False
    # SRD 5.2 Divine Spark: "the creature takes Necrotic or Radiant damage (your
    # choice)". The damage type a ``use_feature`` activity deals when its damage
    # offers several; it must be one of them, or the intent is refused with
    # ``CastFailed(reason="invalid_damage_type")`` before anything is spent.
    # ``None`` takes the first type the data lists. Breath Weapon deals "the
    # type determined by your Draconic Ancestry trait": the user's
    # ``chosen_traits`` decide it when they hold one. Ignored by other intents.
    damage_type: DamageType | None = None

    @field_validator("direction")
    @classmethod
    def _direction_nonzero(cls, value: tuple[int, int] | None) -> tuple[int, int] | None:
        if value is not None and value == (0, 0):
            raise ValueError("direction must be a nonzero grid vector")
        return value

    @field_validator("excluded_target_ids")
    @classmethod
    def _excluded_ids_distinct(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if value is not None and ("" in value or len(set(value)) != len(value)):
            raise ValueError("excluded_target_ids must be distinct, non-empty ids")
        return value


# ── Public handle ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CombatHandle:
    """Opaque handle to a running combat (registry key)."""

    handle_id: str


# ── Typed seam exceptions ───────────────────────────────────────────────────


class CombatSeamError(Exception):
    """Base class for typed errors raised by the public combat seam."""


class UnknownHandleError(CombatSeamError):
    """Raised when a seam call references a handle not in the registry."""


class IntentRejectedError(CombatSeamError):
    """Raised when ``submit_player_intent`` rejects an intent.

    Carries a typed ``reason`` so callers can branch on the rejection
    cause without re-parsing the error message.
    """

    RejectionReason = Literal[
        "actor_not_in_initiative",
        "not_actor_turn",
        "combat_ended",
        "no_action_economy",
        "actor_incapacitated",
        # The actor is dead (``Combatant.is_alive`` False, so in
        # ``LiveCombatView.dead_ids``): its turn takes ``pass`` and nothing
        # else. A dying character is alive and Unconscious, which is
        # ``actor_incapacitated``.
        "actor_dead",
        "target_invalid",
        # A ``ready`` whose spell nothing would ever fire (``_reject_ready_that_never_fires``).
        "trigger_invalid",
        # SRD 5.2 Unarmed Strike — Grapple/Shove: the target must be within
        # reach (5 ft). Mirrors ``CastFailedReason``'s "out_of_range" but as
        # a direct raise (like Help's "target_invalid") since neither option
        # has a dedicated ``...Failed`` event.
        "out_of_range",
        # SRD 5.2 Prone, Restricted Movement — ``stand_up`` has no dedicated
        # ``...Failed`` event (like Grapple/Help above), so its two failure
        # modes raise directly. Mirrors ``MoveFailed.reason``'s identically
        # named members (a separate Literal on the move-intent event) —
        # same SRD rule, different seam.
        "speed_zero",
        "insufficient_movement",
        # C18 §Monster action economy — ``advance_monster_turn(legendary=True)``
        # when no encounter member currently qualifies (see
        # ``_eligible_legendary_actor``).
        "no_legendary_action",
        # C18 §Monster action economy — ``resolve_legendary_resistance``
        # when ``entity_id`` is not an encounter member with the Legendary
        # Resistance trait, or has no unarmed use left in its per-day pool.
        "no_legendary_resistance",
        # SRD 5.2 Knocking Out a Creature — ``PlayerIntent.knock_out`` on an
        # ``attack`` that is not a melee attack (a ranged weapon, a Thrown
        # weapon beyond its reach, or a spell's own attack).
        "knock_out_not_melee",
    ]

    def __init__(self, reason: RejectionReason, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def _weapon_attack_range_ft(weapon: Weapon | None) -> tuple[int, int] | None:
    """Resolve the effective attack range BANDS for a typed weapon, in feet.

    Returns ``(normal, max)`` — SRD 5.2 §Range: "Your attack roll has
    Disadvantage when your target is beyond normal range, and you can't
    attack a target beyond long range." A distance ``<= normal`` rolls
    plain; ``normal < distance <= max`` rolls with Disadvantage (a LEGAL
    attack — ``"range:long"`` in ``attack.py``); ``distance > max`` is
    illegal (``AttackFailed(reason="out_of_range")``).

    Reads the typed ``Weapon.range`` block (lib loader):

      * a melee weapon (``range.kind == "melee"``) WITHOUT the ``thrown``
        property reaches 5ft, or 10ft when it carries the ``reach``
        property (glaive/halberd/pike) — both bands equal, so an ordinary
        melee swing never rolls the disadvantage tier. ``range.value`` is
        NOT the melee reach — Foundry leaves it ``None`` for standard melee
        and reuses it for the THROWN range on thrown weapons (dagger=20,
        handaxe=20), so deriving reach from the ``reach`` property
        reproduces the old wrapper's ``reach_ft`` (5/10) faithfully;
      * a ranged weapon (crossbow/bow) carries ``range.value`` as its
        normal band and ``range.long`` as its max band (falling back to
        ``range.value`` when a weapon carries no distinct long band);
      * a MELEE weapon WITH the ``thrown`` property (dagger, handaxe) can
        also be thrown (SRD §Thrown): within melee reach it's an ordinary
        melee swing, and beyond reach out to ``range.value`` it's an
        ordinary (un-penalized) thrown attack, so its normal band is
        ``max(reach, range.value)``; the disadvantage tier then runs from
        there out to ``range.long`` (falling back to ``range.value`` — or
        ``reach`` if that too is absent). SRD §Thrown also pins the
        governing ability: "use the same ability modifier for the attack
        and damage rolls that you use for a melee attack with that
        weapon" — automatic here, since ``_weapon_default_ability`` keys
        off ``weapon_category``/``finesse``, not distance.

    Returns ``None`` when the weapon is missing or carries no usable
    range — the orchestrator skips the gate in that case.
    """
    if weapon is None:
        return None
    rng = weapon.range
    if rng.kind == "melee":
        reach = _weapon_melee_reach_ft(weapon)
        if WeaponProperty.THROWN not in weapon.properties:
            return reach, reach
        thrown_normal = rng.value if isinstance(rng.value, int) and rng.value > 0 else None
        if thrown_normal is None:
            return reach, reach
        thrown_band = max(reach, thrown_normal)
        thrown_long = rng.long if isinstance(rng.long, int) and rng.long > 0 else thrown_normal
        return thrown_band, max(thrown_band, thrown_long)
    ranged_normal = rng.value if isinstance(rng.value, int) and rng.value > 0 else None
    if ranged_normal is None:
        return None
    long_band = rng.long if isinstance(rng.long, int) and rng.long > 0 else ranged_normal
    return ranged_normal, max(ranged_normal, long_band)


def _weapon_melee_reach_ft(weapon: Weapon) -> int:
    """SRD 5.2 Reach property: "This weapon adds 5 feet to your reach when you
    attack with it" — 10 ft for a Reach weapon, 5 ft for any other."""
    return 10 if WeaponProperty.REACH in weapon.properties else 5


def _versatile_grip_applies(weapon: Weapon | None, distance_ft: int | None) -> bool:
    """SRD 5.2 Versatile — "The weapon deals that damage when used with two
    hands to make a melee attack."

    ``True`` only when ``weapon`` carries ``WeaponProperty.VERSATILE`` AND
    this particular swing is an actual melee attack, not a ranged one. A
    Versatile weapon is always melee-kind, but a handful (Spear, Trident)
    ALSO carry Thrown, so the same weapon can be thrown at range — reuses
    the reach-band classification from ``_weapon_attack_range_ft``: beyond
    melee reach (5ft, or 10ft with Reach) the swing is a thrown attack, and
    a two-handed grip declared for it is ignored (SRD "to make a melee
    attack"). ``distance_ft is None`` (an untracked position) is treated as
    within reach.
    """
    if weapon is None or WeaponProperty.VERSATILE not in weapon.properties:
        return False
    if WeaponProperty.THROWN in weapon.properties and distance_ft is not None:
        reach = 10 if WeaponProperty.REACH in weapon.properties else 5
        if distance_ft > reach:
            return False
    return True


def _target_beyond_normal_range_map(
    live: _LiveCombat, actor_id: str, weapon: Weapon | None, targets: Sequence[Combatant]
) -> dict[str, bool]:
    """Per-target SRD 5.2 §Range disadvantage flag — True iff the live
    attacker→target distance is beyond the weapon's NORMAL band (but, by
    construction, never beyond its MAX band: ``_pc_attack_out_of_range``
    already rejected that case upstream, before this map is even built).
    Threaded into ``ActivityResolutionContext.target_beyond_normal_range``
    so ``attack.py`` can append the ``"range:long"`` disadvantage source
    without importing the spatial seam — mirrors ``_target_distance_map``.

    ``None`` bands (no weapon, or a weapon with no usable range) and an
    unreachable/untracked pair simply produce an empty map (the row stays
    inert), matching every other per-target sidecar in this module.
    """
    bands = _weapon_attack_range_ft(weapon)
    if bands is None:
        return {}
    normal, _max_band = bands
    caster_zone = live.actor_zone.get(actor_id)
    if caster_zone is None:
        return {}
    out: dict[str, bool] = {}
    for target in targets:
        target_zone = live.actor_zone.get(target.entity_id)
        if target_zone is None:
            continue
        distance = live.topology.distance_ft(caster_zone, target_zone)
        if distance is not None:
            out[target.entity_id] = distance > normal
    return out


def _monster_attack_range_ft(activities: Sequence[Any], melee_reach_ft: int) -> int | None:
    """Resolve a monster turn's effective attack range from typed activities.

    The range gate keys off the FIRST offensive activity the turn will resolve
    (multiattack fans out to homogeneous sub-attacks, so the first activity's
    range governs the whole turn — matching the legacy single ``range_ft`` the
    loader wrapper carried). Only an explicit ``AttackActivity`` yields a
    finite reach the movement gate should honor:

      * an explicit numeric ``units == "ft"`` range (e.g. a ``"80"`` shortbow
        band) is used verbatim;
      * Foundry melee attacks ship ``units == "self"`` / no value (reach is
        implied), so they fall back to the monster's ``Combatant.melee_reach_ft``
        (5 by default, 10 for reach creatures) — reproducing the old
        ``range_ft == 5`` melee wrappers.

    A non-``AttackActivity`` offensive activity (a ``SaveActivity``)
    splits two ways:

      * a self-centered AoE (breath weapon: ``range.units == "self"`` OR a
        populated ``target.template.type``) carries NO movement reach — the
        monster resolves the save/effect from its current position, so we
        return ``None`` and the caller skips the gate (treating a self/template
        AoE as melee reach was the regression that forced dragons to close to
        5ft);
      * a ranged single-target save (giant-spider web ~60ft, mummy
        dreadful-glare ~30ft: ``range.units == "ft"`` with a real positive
        value and no measured template) is a genuine ranged gate — the monster
        must be within that range and closes the distance if it is not.

    Returns ``None`` when no offensive activity carries a usable finite reach —
    the caller then skips the movement gate (the legacy ``range_ft`` absence
    did the same).
    """
    for activity in activities:
        if not isinstance(activity, (AttackActivity, SaveActivity)):
            continue
        if not isinstance(activity, AttackActivity):
            # A non-attack offensive activity (SaveActivity). Two shapes:
            #   * self-centered AoE (breath weapon): ``range.units == "self"``
            #     OR a measured ``target.template.type`` — resolves from
            #     position, NO movement gate (return None);
            #   * ranged single-target save (giant-spider web ~60ft, mummy
            #     dreadful-glare ~30ft): ``range.units == "ft"`` with a real
            #     positive value and no measured template — a real ranged gate
            #     the monster must close to satisfy.
            rng = activity.range
            template_type = activity.target.template.type
            if rng.units == "self" or template_type:
                return None
            if rng.units == "ft" and rng.value is not None:
                try:
                    parsed = int(rng.value)
                except ValueError:
                    parsed = 0
                if parsed > 0:
                    return parsed
            return None
        rng = activity.range
        if rng.units == "ft":
            value = rng.value
            if value is not None:
                try:
                    parsed = int(value)
                except ValueError:
                    parsed = 0
                if parsed > 0:
                    return parsed
            # ``units == "ft"`` with an empty/zero value is an explicit "no
            # range" datum, not a melee attack — fall through to reach.
        # Foundry melee (``units == "self"``) or an unusable ft value: the
        # monster's reach governs.
        return melee_reach_ft if melee_reach_ft > 0 else None
    return None


def _recharge_threshold(notation: str) -> int:
    """``"5-6"`` -> 5, ``"6"`` -> 6 (the low end of the SRD 5.2 X–Y range)."""
    return int(notation.split("-", 1)[0])


def _hydrate_monster_action_uses(monster: Monster) -> dict[str, MonsterActionUses]:
    """Build the initial ``MonsterActionUses`` map for one monster template.

    One entry per action slug (in ``monster.actions`` / ``legendary_actions``)
    that carries a ``recharge`` notation, an N/Day of its own (keyed by the slug)
    or of an activity (``_cast_key``), or can't be taken twice in a round. Actions
    with none of these are omitted — nothing to track.
    """
    uses: dict[str, MonsterActionUses] = {}
    for action in (*monster.actions, *monster.legendary_actions):
        entry = MonsterActionUses()
        if action.uses_per_day is not None:
            entry.uses_remaining[action.slug] = action.uses_per_day
        for activity in action.activities:
            max_raw = activity.uses.max
            if max_raw.strip().isdigit():
                entry.uses_remaining[f"{action.slug}:{activity.id}"] = int(max_raw)
        if action.recharge or entry.uses_remaining or _ONCE_A_ROUND in action.description:
            uses[action.slug] = entry
    return uses


#: SRD 5.2 Adult Red Dragon, Fiery Rays: "The dragon can't take this action again
#: until the start of its next turn." Some records look up the time ("until the start
#: of the …"); no action says another one.
_ONCE_A_ROUND: Final = "can't take this action again"
#: SRD 5.2 Kraken, Toxic Ink: "originating from the kraken while it is underwater". The
#: grid has no water, so nothing is.
_UNDERWATER: Final = "while it is underwater"


def _legendary_resistance_max(monster: Monster) -> int:
    """SRD 5.2 Legendary Resistance's "N/Day" pool size.

    Prefers the typed ``Monster.legendary_resistance_uses`` (the dataset's
    translation of Foundry ``system.resources.legres.max`` — 3 for most
    bundled bearers, 4 for the non-gold ancient dragons, Kraken, Lich, Pit
    Fiend and Solar, 6 for the Tarrasque); then a typed ``uses_per_day`` on
    the trait; then a ``"N/Day"`` match in the trait's name; and only when
    none is present (a host-supplied template without the typed count)
    defaults to 3. ``0`` when the monster has no Legendary Resistance trait.
    """
    for trait in monster.special_abilities:
        if trait.mechanic == MonsterTraitMechanic.LEGENDARY_RESISTANCE:
            if monster.legendary_resistance_uses:
                return monster.legendary_resistance_uses
            if trait.uses_per_day:
                return int(trait.uses_per_day)
            match = re.search(r"(\d+)/Day", trait.name)
            return int(match.group(1)) if match else 3
    return 0


def _sync_legendary_resistance(live: _LiveCombat, pre_event_count: int) -> None:
    """C18 §Monster action economy — reconcile Legendary Resistance state
    after a resolution that may have rolled a save.

    Scans ``live.event_log[pre_event_count:]`` for ``LegendaryResistanceUsed``
    (the "read the events" pattern the reaction drains use) and, for each
    one not yet processed, decrements the AUTHORITATIVE
    ``Combatant.legendary_resistances_remaining`` and
    ``live.legendary_resistance_armed`` — the per-resolution hydration
    payload the primary conversion (``save_primitive.roll_save``) actually
    mutated was a disposable COPY (``_build_hydration_payload``), so this is
    the one place those two canonical stores are written down for THAT path.

    Idempotent: every processed event's log index is recorded in
    ``live.legendary_resistance_applied_event_indices`` and never processed
    again. The orchestrator-level save paths
    (``_emit_legendary_resistance_used``) record their index at emit time —
    they already decremented both stores directly — so a scan window that
    wraps one of them (the concentration check fires from INSIDE
    ``resolve_activity``) skips it, and two overlapping windows can never
    double-decrement either. The set is bounded by the combat's total
    Legendary Resistance uses.

    A no-op when the resolution converted nothing (the common case — every
    currently-legal combat is byte-identical).
    """
    for index, ev in enumerate(live.event_log[pre_event_count:], start=pre_event_count):
        if not isinstance(ev, LegendaryResistanceUsed):
            continue
        if index in live.legendary_resistance_applied_event_indices:
            continue
        live.legendary_resistance_applied_event_indices.add(index)
        armed = live.legendary_resistance_armed.get(ev.actor_id, 0)
        if armed > 0:
            live.legendary_resistance_armed[ev.actor_id] = armed - 1
        bearer = _find_combatant(live, ev.actor_id)
        if bearer is not None:
            bearer.legendary_resistances_remaining = ev.uses_remaining


def _consume_armed_legendary_resistance(live: _LiveCombat, target: Combatant) -> int | None:
    """SRD 5.2 Legendary Resistance ("If the monster fails a saving throw, it
    can choose to succeed instead") for the orchestrator-level save rolls
    that bypass the typed activity resolver entirely (the end-of-turn repeat
    save, the concentration check, and the Grapple/Shove unarmed-option save)
    — ``activities/save_primitive.roll_save`` never runs for any of these, so
    its conversion never sees them. Death saves are OUT OF SCOPE by design —
    a death save has no DC/pass-fail shape this gate applies to.

    Mirrors the primary conversion's gate exactly: a no-op (``None``) unless
    ``target`` has an armed use (``live.legendary_resistance_armed``) AND at
    least one use remains (``Combatant.legendary_resistances_remaining``). On
    a hit, decrements both AUTHORITATIVE stores directly (no disposable
    hydration copy is in play on these paths) and returns the NEW remaining
    count. It emits nothing: the caller flips its own ``succeeded`` flag,
    emits its roll (a ``SaveRolled``, or the concentration check's
    ``ConcentrationCheck``) with the converted outcome, THEN calls
    ``_emit_legendary_resistance_used`` — the event's documented "after the
    roll it converts" order. Draws no dice.
    """
    armed = live.legendary_resistance_armed.get(target.entity_id, 0)
    if armed <= 0 or target.legendary_resistances_remaining <= 0:
        return None
    live.legendary_resistance_armed[target.entity_id] = armed - 1
    target.legendary_resistances_remaining -= 1
    return target.legendary_resistances_remaining


def _emit_legendary_resistance_used(live: _LiveCombat, target_id: str, uses_remaining: int) -> None:
    """Emit the ``LegendaryResistanceUsed`` for a conversion
    ``_consume_armed_legendary_resistance`` already applied, and record its
    log index in ``live.legendary_resistance_applied_event_indices`` so an
    enclosing ``_sync_legendary_resistance`` window (the concentration check
    fires from INSIDE ``resolve_activity``) never decrements it a second
    time. Callers invoke this AFTER their own ``SaveRolled`` /
    ``ConcentrationCheck``.
    """
    _emit(live, LegendaryResistanceUsed(actor_id=target_id, uses_remaining=uses_remaining))
    live.legendary_resistance_applied_event_indices.add(len(live.event_log) - 1)


def _legendary_action_uses_max(monster: Monster) -> int:
    """SRD 5.2 Legendary Action Uses pool size.

    Prefers the typed ``Monster.legendary_action_uses`` (Foundry
    ``system.resources.legact.max`` — 3 for every bundled legendary-action
    monster); a stat block with a non-empty ``legendary_actions`` list but
    no typed count (a host-supplied template) falls back to 3. ``0`` when
    the monster has no legendary actions.
    """
    if not monster.legendary_actions:
        return 0
    return monster.legendary_action_uses or 3


def _run_monster_turn_start(live: _LiveCombat, current: Combatant) -> None:
    """SRD 5.2 "at the start of each of its turns" monster mechanics.

    Runs once per driven monster turn (idempotent on
    ``(round_number, entity_id)``): legendary-action pool reset,
    recharge rolls, then regeneration — in that fixed order. Lives here
    rather than as a ``turn_lifecycle`` ``turn_start`` hook because the
    engine emits ``TurnStarted`` at the PREVIOUS turn's end, before the
    legendary-action window a host drives afterwards; running
    from a ``turn_start`` hook would fire these too early relative to that
    window. Incapacitated and fleeing monsters still run all three — the SRD
    ties them to "the start of its turn", not to whether it acts. A DEAD
    monster (not alive, or at 0 HP) has no turn start at all: nothing runs, no
    recharge die is drawn and no ``RechargeRolled`` is emitted for a corpse.
    """
    key = (live.round_number, current.entity_id)
    if live.monster_turn_start_done == key:
        return
    live.monster_turn_start_done = key
    if not current.is_alive or current.hp_current <= 0:
        return
    if current.legendary_actions_max:
        current.legendary_actions_remaining = current.legendary_actions_max
    slug = live.monster_slug_by_entity.get(current.entity_id)
    monster = get_lib_loader().get_monster(slug) if slug else None
    if monster is None:
        return
    for action in monster.legendary_actions:
        if (
            entry := live.monster_action_uses_by_entity[current.entity_id].get(action.slug)
        ) is not None:
            entry.recharge_spent = False
    _roll_recharges(live, current, monster)
    _apply_regeneration(live, current, monster)


def _roll_recharges(live: _LiveCombat, current: Combatant, monster: Monster) -> None:
    """SRD 5.2 "Recharge X–Y": roll 1d6 for each SPENT recharge action.

    Only actions whose tracked ``MonsterActionUses.recharge_spent`` is True
    draw a die — an unspent part is never rolled for (Foundry parity).
    """
    uses = live.monster_action_uses_by_entity.get(current.entity_id, {})
    for action in monster.actions:
        entry = uses.get(action.slug)
        if not action.recharge or entry is None or not entry.recharge_spent:
            continue
        roll = live.rng.randint(1, 6)
        succeeded = roll >= _recharge_threshold(action.recharge)
        if succeeded:
            entry.recharge_spent = False
        _emit(
            live,
            RechargeRolled(
                monster_id=current.entity_id,
                action_slug=action.slug,
                roll=roll,
                threshold=action.recharge,
                succeeded=succeeded,
            ),
        )


# The Troll's: "If the troll takes Acid or Fire damage, this trait doesn't function
# on the troll's next turn."
_REGENERATION_STOPS_RE = re.compile(r"takes (\w+(?: or \w+)*) damage, this trait doesn't function")


def _regeneration_is_stopped(live: _LiveCombat, creature_id: str, trait: MonsterAction) -> bool:
    """Whether the creature took damage that stops its Regeneration from the start of
    its last turn until this one began."""
    stops = _REGENERATION_STOPS_RE.search(trait.description)
    if stops is None:
        return False
    kinds = stops[1].lower().split(" or ")
    turns = 0
    for event in reversed(live.event_log):
        if isinstance(event, TurnStarted) and event.actor_id == creature_id:
            turns += 1
            if turns == 2:
                break
        elif (
            turns == 1
            and isinstance(event, DamageApplied)
            and event.target_id == creature_id
            and event.amount > 0
            and event.damage_type in kinds
        ):
            return True
    return False


def _apply_regeneration(live: _LiveCombat, current: Combatant, monster: Monster) -> None:
    """SRD 5.2 Regeneration: "regains N Hit Points at the start of each of
    its turns if it has at least 1 Hit Point," capped at ``hp_max``. The Troll's
    works at 0 Hit Points too, but here it is dead by then (BACKLOG.md).

    Reuses the ``HealingApplied`` emission path (``_emit`` ->
    ``_emit_apply_healing``) for the tracked-HP write instead of a second HP
    updater; emits nothing when the trait isn't present, the monster is at
    or below 0 HP, or it is already at full HP (no heal actually occurs).
    """
    if MonsterTraitMechanic.REGENERATION not in current.trait_mechanics:
        return
    if not current.is_alive or current.hp_current < 1:
        return
    if current.hp_current >= current.hp_max:
        return
    # C18 §Monster action economy — SRD 5.2 stat-block trait "Swarm": "The
    # swarm can't regain Hit Points or gain Temporary Hit Points." A
    # Regeneration bearer that is ALSO a Swarm (no bundled monster combines
    # the two today) never heals from either trait.
    if MonsterTraitMechanic.SWARM in current.trait_mechanics:
        _LOGGER.info("swarm_no_hp_gain target_id=%s", current.entity_id)
        return
    for trait in monster.special_abilities:
        if trait.mechanic != MonsterTraitMechanic.REGENERATION:
            continue
        if _regeneration_is_stopped(live, current.entity_id, trait):
            return
        for activity in trait.activities:
            if not isinstance(activity, HealActivity):
                continue
            amount = roll_damage_part(activity.healing, live.rng)
            healed = min(amount, current.hp_max - current.hp_current)
            if healed <= 0:
                return
            _emit(live, HealingApplied(target_id=current.entity_id, amount=healed))
            return


def _monster_is_fleeing(monster: Combatant) -> bool:
    """Replicate the legacy behavior-based flee / low-HP gate.

    Faithful port of ``monster_ai.select_monster_action`` (monster_ai.py:163-171):
    an AGGRESSIVE monster passes below 10% HP, a RANGED one below 25%; DEFENSIVE
    monsters never flee. Asked before an act is chosen.
    """
    try:
        profile = BehaviorProfile(monster.behavior_profile)
    except ValueError:
        profile = BehaviorProfile.AGGRESSIVE
    hp_ratio = monster.hp_current / monster.hp_max if monster.hp_max > 0 else 0.0
    flee_threshold = 0.25 if profile == BehaviorProfile.RANGED else 0.10
    return profile != BehaviorProfile.DEFENSIVE and hp_ratio < flee_threshold


def _in_range_with_los(topology: SpatialTopology, a: str, b: str, range_ft: int) -> bool:
    """True iff ``b`` is within ``range_ft`` of ``a``, ``a`` has line of sight to
    ``b``, AND ``b`` does not have total cover from ``a``.

    The single range+LoS+cover predicate every attack/cast gate routes
    through. SRD 5.2 §Cover: a target with total cover "can't be targeted
    directly" — reuses the same rejection surface (``AttackFailed(reason=
    "out_of_range")``) every other range/LoS rejection already uses. On a
    scene with no wall or cover geometry, ``has_line_of_sight`` is
    always True and ``cover_between`` is always ``"none"``, so this is
    behaviour-identical to a bare ``within_range`` (byte-for-byte preserved).
    """
    return (
        topology.within_range(a, b, range_ft)
        and topology.has_line_of_sight(a, b)
        and topology.cover_between(a, b) != "total"
    )


def _occupied_cells(live: _LiveCombat, *, exclude: Collection[str]) -> set[str]:
    """Cells currently occupied by alive combatants other than ``exclude``
    (entity ids). SRD 5.2 §Cover — "another creature" is a half-cover source;
    §Moving Around Other Creatures — an enemy's space blocks movement."""
    excluded = set(exclude)
    return {
        zone
        for c in live.initiative
        if c.is_alive
        and c.entity_id not in excluded
        and (zone := live.actor_zone.get(c.entity_id)) is not None
    }


def _spaces_in_the_way(live: _LiveCombat, mover_id: str) -> tuple[set[str], set[str]]:
    """The cells ``mover_id`` can't enter and those it enters as Difficult Terrain,
    for the creatures that stand there. SRD 5.2 Moving Around Other Creatures: "you
    can pass through the space of an ally, a creature that has the Incapacitated
    condition [...]. Another creature's space is Difficult Terrain for you unless
    that creature is Tiny or your ally." The sizes the rule also names aren't
    looked at (BACKLOG.md)."""
    allies = _allied_ids(live, mover_id)
    barred: set[str] = set()
    slow: set[str] = set()
    for other in live.initiative:
        cell = live.actor_zone.get(other.entity_id)
        if other.entity_id not in allies and other.is_alive and cell is not None:
            down = conditions_block_actions(_condition_names(other))
            (slow if down else barred).add(cell)
    return barred, slow - barred


def _target_cover_map(
    live: _LiveCombat,
    caster_id: str,
    targets: Sequence[Combatant],
    *,
    origin_cell: str | None = None,
) -> dict[str, CoverDegree]:
    """SRD 5.2 §Cover — per-target cover degree between the point of origin and
    each target, from scene geometry AND creature occupancy (every other alive
    combatant's cell grants half cover when it lies on the line; ally or enemy
    makes no difference).

    The origin is ``caster_id``'s own cell for an attack or a single-target
    cast. For an AREA of effect the SRD measures cover from the area's point of
    origin instead — a Fireball centred forty feet away shields its victims
    from the BURST POINT, not from the wizard — so an area passes its resolved
    point of origin as ``origin_cell`` (see ``_area_cover_origin``).
    When ``origin_cell`` is given the caster is no longer assumed to stand on
    the origin, so it is no longer excluded from the occupancy sweep: a caster
    standing between the burst point and a victim grants that victim half cover
    like any other creature. ``cover_between`` skips the origin cell itself, so
    a self-origin template (cone, Thunderwave's cube) is unaffected.

    DEGENERATE CASE — the burst point coincides with the one creature it
    affects (a small sphere centred on a lone target, e.g. Acid Splash cast
    at a single foe): ``origin == target_zone``, so ``cover_between``'s line
    walk (which always excludes its own ``a`` endpoint) would see nothing at
    all and silently drop a cover tag sitting on that shared cell. SRD 5.2
    §Cover ("an object that covers at least half of the target") still
    shields a creature standing in or behind an obstruction in its own
    space, so this case reads the tag directly off that cell
    (``cover_on_cell``) instead of walking a line to itself. A genuine
    multi-target burst (the origin differs from at least one victim's cell)
    is unaffected — each OTHER target still measures cover from the true
    burst point via the ordinary line walk.

    Threaded into ``ActivityResolutionContext.target_cover`` so
    ``activities/attack.py`` (AC) and ``activities/save_primitive.py``
    (Dexterity saves) can fold the SRD +2/+5 bonus without either resolver
    importing the spatial seam directly. A caster or target with no tracked
    cell contributes no entry (no cover).
    """
    origin = origin_cell if origin_cell is not None else live.actor_zone.get(caster_id)
    if origin is None:
        return {}
    out: dict[str, CoverDegree] = {}
    for target in targets:
        target_zone = live.actor_zone.get(target.entity_id)
        if target_zone is None:
            continue
        if origin_cell is not None and origin == target_zone:
            out[target.entity_id] = live.topology.cover_on_cell(target_zone)
            continue
        exclude = (target.entity_id,) if origin_cell is not None else (caster_id, target.entity_id)
        occupied = _occupied_cells(live, exclude=exclude)
        out[target.entity_id] = live.topology.cover_between(origin, target_zone, occupied)
    return out


def _target_visibility_maps(
    live: _LiveCombat, caster: Combatant, targets: Sequence[Combatant]
) -> tuple[dict[str, bool], dict[str, bool]]:
    """SRD 5.2 "Unseen Attackers and Targets" — per target, (attacker cannot
    see target, target cannot see attacker), from ``SpatialTopology.can_see``
    with each viewer's own ``Combatant.senses``. Untracked positions ⇒ seen.

    Threaded into ``ActivityResolutionContext.target_unseen`` /
    ``.attacker_unseen_by`` so ``activities/attack.py`` can add the ``"unseen"``
    disadvantage / advantage source without importing the spatial seam. A
    scene with no lighting data yields all-False maps ⇒ ``normal``.
    """
    caster_zone = live.actor_zone.get(caster.entity_id)
    target_unseen: dict[str, bool] = {}
    attacker_unseen_by: dict[str, bool] = {}
    if caster_zone is None:
        return target_unseen, attacker_unseen_by
    for target in targets:
        target_zone = live.actor_zone.get(target.entity_id)
        if target_zone is None:
            continue
        target_unseen[target.entity_id] = not live.topology.can_see(
            caster_zone, target_zone, caster.senses
        )
        attacker_unseen_by[target.entity_id] = not live.topology.can_see(
            target_zone, caster_zone, target.senses
        )
    return target_unseen, attacker_unseen_by


def _target_distance_map(
    live: _LiveCombat, caster_id: str, targets: Sequence[Combatant]
) -> dict[str, int]:
    """Per-target attacker→target distance in feet (``SpatialTopology.distance_ft``),
    threaded into ``ActivityResolutionContext.target_distance_ft`` for the
    distance-aware condition rows (SRD 5.2 Prone). A participant without a
    tracked position, or an unreachable pair, is simply absent (the rows stay
    inert) — mirrors ``_target_cover_map``.
    """
    caster_zone = live.actor_zone.get(caster_id)
    if caster_zone is None:
        return {}
    out: dict[str, int] = {}
    for target in targets:
        target_zone = live.actor_zone.get(target.entity_id)
        if target_zone is None:
            continue
        distance = live.topology.distance_ft(caster_zone, target_zone)
        if distance is not None:
            out[target.entity_id] = distance
    return out


def _side_of(live: _LiveCombat, entity_id: str) -> set[str] | None:
    """The side (``live.party_ids`` or ``live.encounter_ids``) ``entity_id``
    belongs to, or ``None`` for an unregistered id. A summon fights on its
    owner's side without joining its side set (C21). SRD 5.2 Summon Dragon:
    "The creature is an ally to you and your allies."
    """
    summon = live.summons.get(entity_id)
    if summon is not None:
        return _side_of(live, summon.owner_id)
    if entity_id in live.party_ids:
        return live.party_ids
    if entity_id in live.encounter_ids:
        return live.encounter_ids
    return None


def _allied_ids(live: _LiveCombat, entity_id: str) -> set[str]:
    """Every combatant in the initiative order on ``entity_id``'s side, itself
    included: its side set's members and the summons they own (C21). Empty
    for an unregistered id. Without summons it is exactly the side set."""
    side = _side_of(live, entity_id)
    if side is None:
        return set()
    return {c.entity_id for c in live.initiative if _side_of(live, c.entity_id) is side}


def _is_enemy(live: _LiveCombat, entity_id: str, other_id: str) -> bool:
    """``other_id`` fights on the other side from ``entity_id``
    (``live.party_ids`` / ``live.encounter_ids``)."""
    side = _side_of(live, entity_id)
    other_side = _side_of(live, other_id)
    return side is not None and other_side is not None and other_side is not side


def _target_help_advantage_map(
    live: _LiveCombat, attacker_id: str, targets: Sequence[Combatant]
) -> dict[str, bool]:
    """SRD 5.2 §Actions in Combat — Help, Assist an Attack Roll:
    per-TARGET, does an outstanding ``live.help_grants`` entry against this
    target belong to an ALLY of ``attacker_id`` (same side: both in
    ``party_ids`` or both in ``encounter_ids``, or a summon of that side —
    ``_allied_ids``)? ``target == attacker_id``
    never qualifies — Help assists an ALLY's attack roll, not the
    helped-against target's own. Threaded into
    ``ActivityResolutionContext.target_help_advantage``; the one-use pop
    happens after resolution (``_pop_help_grant``) — this is a read-only
    projection.
    """
    allies = _allied_ids(live, attacker_id)
    if not allies:
        return {}
    out: dict[str, bool] = {}
    for target in targets:
        if target.entity_id == attacker_id:
            continue
        helpers = live.help_grants.get(target.entity_id)
        if helpers and any(h in allies for h in helpers):
            out[target.entity_id] = True
    return out


def _pop_help_grant(
    live: _LiveCombat, attacker_id: str, targets: Sequence[Combatant], pre_event_count: int
) -> None:
    """One-use pop for a consumed Help grant (SRD 5.2 "giving Advantage to
    the NEXT attack roll"). For each target ``attacker_id`` attacked this
    resolution under an ally-of-a-helper grant, if an ``AttackRolled``
    against that target by ``attacker_id`` with ``"help"`` among its
    sources landed in this resolution's event slice, remove exactly ONE
    matching helper from that target's grant list.

    Consumed even on a miss, and even when the advantage was cancelled to
    normal by a disadvantage source: ``roll_d20_test`` folds every
    ``AdvantageSources.advantage`` entry into ``AttackRolled.sources``
    regardless of the resolved mode, so "help" is present whenever the
    grant applied to the roll at all — the SRD reading is "the next attack
    roll" (singular, unconditional), not "the next attack roll that
    resolves with advantage".
    """
    allies = _allied_ids(live, attacker_id)
    if not allies:
        return
    recent = live.event_log[pre_event_count:]
    for target in targets:
        helpers = live.help_grants.get(target.entity_id)
        if not helpers:
            continue
        fired = any(
            isinstance(ev, AttackRolled)
            and ev.target_id == target.entity_id
            and ev.attacker_id == attacker_id
            and "help" in ev.sources
            for ev in recent
        )
        if not fired:
            continue
        for idx, helper_id in enumerate(helpers):
            if helper_id in allies:
                del helpers[idx]
                break
        if not helpers:
            del live.help_grants[target.entity_id]


def _attacker_vex_advantage_map(
    live: _LiveCombat, attacker_id: str, targets: Sequence[Combatant]
) -> dict[str, bool]:
    """SRD 5.2 §Weapon Mastery — Vex: per-TARGET, does
    ``attacker_id`` hold a live Vex grant against that target
    (``live.vex_grants[attacker_id]``)? Threaded into
    ``ActivityResolutionContext.attacker_vex_advantage``; the one-use pop
    happens after resolution (``_pop_vex_grants``) — this is a read-only
    projection, mirrors ``_target_help_advantage_map``.
    """
    grants = live.vex_grants.get(attacker_id)
    if not grants:
        return {}
    return {t.entity_id: True for t in targets if t.entity_id in grants}


def _pop_vex_grants(
    live: _LiveCombat, attacker_id: str, targets: Sequence[Combatant], pre_event_count: int
) -> None:
    """One-use pop for a consumed Vex grant (SRD "your NEXT attack roll
    against that creature"). For each target ``attacker_id`` held a live
    grant against, if an ``AttackRolled`` by ``attacker_id`` against that
    target landed in this resolution's event slice, the grant is spent
    (removed) regardless of hit/miss/cancellation — mirrors
    ``_pop_help_grant``.
    """
    grants = live.vex_grants.get(attacker_id)
    if not grants:
        return
    recent = live.event_log[pre_event_count:]
    for target in targets:
        if target.entity_id not in grants:
            continue
        fired = any(
            isinstance(ev, AttackRolled)
            and ev.attacker_id == attacker_id
            and ev.target_id == target.entity_id
            for ev in recent
        )
        if fired:
            del grants[target.entity_id]
    if not grants:
        del live.vex_grants[attacker_id]


def _pop_sap_mark(live: _LiveCombat, attacker_id: str, pre_event_count: int) -> None:
    """One-use pop for a consumed Sap mark (SRD "its NEXT attack roll").

    If ``attacker_id`` (the potentially-sapped creature) rolled ANY attack
    in this resolution's event slice, its outstanding mark is spent —
    mirrors ``_pop_help_grant`` / ``_pop_vex_grants``.
    """
    if attacker_id not in live.sap_marks:
        return
    recent = live.event_log[pre_event_count:]
    fired = any(isinstance(ev, AttackRolled) and ev.attacker_id == attacker_id for ev in recent)
    if fired:
        del live.sap_marks[attacker_id]


def _consume_attack_roll_grants(
    live: _LiveCombat,
    current: Combatant,
    target_list: list[Combatant],
    pre_event_count: int,
) -> None:
    """SRD 5.2 §Actions in Combat — Help; §Weapon Mastery — Vex / Sap: pop
    the one-use grants an ATTACK ROLL this resolution may have consumed.

    Shared by the mundane monster-attack site and a monster stat-block cast
    whose resolved spell includes an ``AttackActivity``, so the two
    branches cannot drift apart. A save-only resolution
    must never call this: the three pop helpers only remove a grant when an
    ``AttackRolled`` by ``current`` actually fired in this resolution's
    event slice, so calling them here is a correctness-relevant gate, not
    a redundant no-op.

    Mastery-proc FOLDING (``_fold_mastery_procs``) is deliberately NOT
    included here — it needs the resolved ``ActivityResolutionContext`` and
    only ever matters for an actual ``Weapon`` swing, which neither a
    monster attack nor a monster cast ever has; callers fold it separately.
    """
    _pop_help_grant(live, current.entity_id, target_list, pre_event_count)
    _pop_vex_grants(live, current.entity_id, target_list, pre_event_count)
    _pop_sap_mark(live, current.entity_id, pre_event_count)


def _fold_mastery_procs(
    live: _LiveCombat, attacker_id: str, ctx: ActivityResolutionContext
) -> None:
    """SRD 5.2 §Weapon Mastery — proc writeback. Fold
    every ``(mastery_slug, target_id)`` the pure resolver
    appended to ``ctx.mastery_procs`` this resolution into live combat
    state:

    * ``"vex"`` -> ``live.vex_grants[attacker_id][target_id] = 2, or 1 for a
      proc on another creature's turn`` ("before the end of your NEXT turn"
      — decremented at the attacker's own turn end, see
      ``_end_turn_and_advance``).
    * ``"sap"`` -> ``live.sap_marks[target_id] = attacker_id`` ("before the
      start of your next turn" — cleared at the attacker's own next
      ``TurnStarted``, see ``_emit_apply_turn_started``).
    * ``"slow"`` -> ``live.slow_marks[target_id] |= {attacker_id}``
      then ``_clamp_movement_budget`` on the target (a slowed creature
      mid-turn loses budget above its new cap). Flat -10 ft while ANY mark
      is outstanding — never stacks (SRD "doesn't exceed 10 feet").
    * ``"push"`` -> ``push_combatant(live, target_id, <attacker's
      cell>, 10)`` — always the full 10 ft straight away from the attacker,
      a no-op when the attacker has no tracked
      cell or the target is boxed in.
    * ``"cleave"`` -> the chain FIRED marker: flip the attacker's
      ``cleave_spent_this_turn`` ("only once per turn"). Not a target
      effect — ``attack.py`` already resolved the chained roll.

    Non-stacking: a re-proc REFRESHES the grant/mark (overwrite, not
    append/increment).
    """
    attacker_cell = live.actor_zone.get(attacker_id)
    for mastery_slug, target_id in ctx.mastery_procs:
        if mastery_slug == "vex":
            # "before the end of your next turn": on the attacker's own turn
            # that is two of its turn ends; on another creature's turn (an
            # opportunity attack) only its next one.
            live.vex_grants.setdefault(attacker_id, {})[target_id] = (
                2 if live.current_actor_id == attacker_id else 1
            )
        elif mastery_slug == "sap":
            live.sap_marks[target_id] = attacker_id
        elif mastery_slug == "slow":
            live.slow_marks.setdefault(target_id, set()).add(attacker_id)
            _clamp_movement_budget(live, target_id)
        elif mastery_slug == "push":
            if attacker_cell is not None:
                push_combatant(live, target_id, attacker_cell, 10)
        elif mastery_slug == "cleave":
            _set_cleave_spent(live, attacker_id)


def _set_cleave_spent(live: _LiveCombat, actor_id: str) -> None:
    """SRD 5.2 §Weapon Mastery — Cleave: "You can make this extra attack only
    once per turn." Flip the actor's per-turn cap via the standard
    initiative-list model_copy write (reset at the actor's own TurnStarted).
    """
    for idx, c in enumerate(live.initiative):
        if c.entity_id == actor_id:
            live.initiative[idx] = c.model_copy(update={"cleave_spent_this_turn": True})
            break


def _cleave_candidate(
    live: _LiveCombat, attacker: Combatant, weapon: Weapon | None, targets: Sequence[Combatant]
) -> Combatant | None:
    """SRD 5.2 §Weapon Mastery — Cleave: the deterministic
    "second creature within 5 feet of the first that is also within your
    reach": a LIVING hostile (opposite side of
    ``attacker``) other than the first target, within 5 ft of the FIRST
    target AND within the attacker's melee reach (5 ft, or 10 ft with the
    Reach property); among several, the one NEAREST TO THE ATTACKER, ties
    broken by ascending ``entity_id``. ``None`` when the weapon is not a
    cleave weapon, positions are untracked, or nothing qualifies. A pure
    spatial read owned here so ``attack.py`` never touches the seam.
    """
    if weapon is None or weapon.mastery != "cleave" or not targets:
        return None
    allies = _allied_ids(live, attacker.entity_id)
    attacker_zone = live.actor_zone.get(attacker.entity_id)
    first = targets[0]
    first_zone = live.actor_zone.get(first.entity_id)
    if not allies or attacker_zone is None or first_zone is None:
        return None
    reach = 10 if WeaponProperty.REACH in weapon.properties else 5
    # F4 — exclude EVERY primary target's id, not just ``first``'s: a
    # multi-target swing (should one ever exist) must never offer a
    # creature that is already being attacked directly as its own cleave
    # chain candidate.
    primary_target_ids = {t.entity_id for t in targets}
    best: tuple[int, str, Combatant] | None = None
    for other in live.initiative:
        if other.entity_id in primary_target_ids or other.entity_id in allies or not other.is_alive:
            continue
        other_zone = live.actor_zone.get(other.entity_id)
        if other_zone is None or not live.topology.within_range(first_zone, other_zone, 5):
            continue
        distance = live.topology.distance_ft(attacker_zone, other_zone)
        if distance is None or distance > reach:
            continue
        if best is None or (distance, other.entity_id) < best[:2]:
            best = (distance, other.entity_id, other)
    return None if best is None else best[2]


def _cleave_available(
    current: Combatant, weapon: Weapon | None, main_target_distance_ft: int | None
) -> bool:
    """SRD 5.2 §Weapon Mastery — Cleave gate: the swung weapon carries
    ``cleave``, the attacker has not already cleaved this turn, and the
    swing is a MELEE attack within reach ("hit a creature with a melee attack
    roll"). A cleave weapon is never Thrown in the corpus, but the reach
    check keeps a hypothetical thrown use from chaining. ``None`` distance
    (untracked) counts as within reach, mirroring ``_versatile_grip_applies``.
    """
    if weapon is None or weapon.mastery != "cleave" or current.cleave_spent_this_turn:
        return False
    if weapon.weapon_category in {"simple_ranged", "martial_ranged"}:
        return False
    reach = 10 if WeaponProperty.REACH in weapon.properties else 5
    return main_target_distance_ft is None or main_target_distance_ft <= reach


#: ``ActiveEffect.origin`` prefixes whose THIRD ``:``-segment is the entity that
#: created the effect: ``cast:<slug>:<caster_id>`` for a spell,
#: ``grapple:<slug>:<grappler_id>`` for a grapple (an Unarmed Strike's, or the
#: stat-block action's that holds), ``action:<slug>:<creature_id>`` for any
#: other condition a stat-block action causes (``_impose_action_condition``).
_ENTITY_ORIGIN_PREFIXES: frozenset[str] = frozenset({"cast", "grapple", "action"})


def _origin_entity(origin: str | None) -> str | None:
    """The creature an effect ``origin`` names (``_ENTITY_ORIGIN_PREFIXES``)."""
    parts = (origin or "").split(":", 2)
    return parts[2] if len(parts) == 3 and parts[0] in _ENTITY_ORIGIN_PREFIXES else None


def _condition_source_entity(live: _LiveCombat, combatant: Combatant, condition: str) -> str | None:
    """Who imposed ``condition`` on ``combatant`` (the grappler, the charmer)?
    The first of ``_condition_source_entities``; ``None`` when unknown — every
    consumer treats unknown as "no restriction"."""
    return next(_condition_source_entities(live, combatant, condition), None)


def _condition_source_entities(
    live: _LiveCombat, combatant: Combatant, condition: str
) -> Iterator[str]:
    """Everyone known to impose ``condition`` on ``combatant``: two monsters can
    have hold of it.

    Per entry: an ``ActiveCondition.source_entity_id`` that is a real
    entity id (not an ``implied:*`` marker); else the imposing ``ActiveEffect``
    (via ``source_effect_id``) whose ``origin`` encodes its creator.
    """
    for ac in combatant.conditions:
        if ac.condition != condition:
            continue
        if not ac.source_entity_id.startswith("implied:"):
            yield ac.source_entity_id
        if ac.source_effect_id is None:
            continue
        for eff in live.active_effects.get(combatant.entity_id, []):
            if eff.id != ac.source_effect_id:
                continue
            if creator := _origin_entity(eff.origin):
                yield creator


def _condition_sources(live: _LiveCombat, combatant: Combatant) -> dict[str, str]:
    """Every condition on ``combatant`` whose imposing creature is known, mapped
    to that creature's id by ``_condition_source_entity``: the projection
    ``LiveCombatView.condition_sources_by_entity`` shows a host, so the source
    it reads is the one the rules here enforce."""
    return {
        condition: source_id
        for condition in dict.fromkeys(ac.condition for ac in combatant.conditions)
        if (source_id := _condition_source_entity(live, combatant, condition)) is not None
    }


def _sneak_ally_adjacent_map(
    live: _LiveCombat, caster: Combatant, targets: Sequence[Combatant]
) -> dict[str, bool]:
    """SRD §Sneak Attack (Rogue), ally-adjacent alternative — per target, is at
    least one of the caster's allies within 5 ft of that target and NOT
    Incapacitated?

    A new CONSUMER of the ``spatial.py`` distance seam (``within_range`` at 5
    ft), NOT a new spatial primitive. "Ally" = a living combatant on the
    caster's own side (party vs encounter; a summon is on its owner's —
    ``_allied_ids``) other than the caster and the target itself. The
    Incapacitated read uses the SRD condition-implication chain (Paralyzed /
    Stunned / Petrified / Unconscious all imply Incapacitated). Threaded into
    ``ActivityResolutionContext.sneak_attack_ally_adjacent`` so the pure
    resolver never touches the spatial seam. Absent cell data for the caster's
    side, a target, or every ally contributes no entry (⇒ no adjacent ally).
    """
    side = _allied_ids(live, caster.entity_id)
    if not side:
        return {}
    allies = [
        c
        for c in live.initiative
        if c.entity_id in side
        and c.entity_id != caster.entity_id
        and c.is_alive
        and not is_condition_active(Condition.INCAPACITATED, active_condition_names(c.conditions))
    ]
    if not allies:
        return {}
    out: dict[str, bool] = {}
    for target in targets:
        target_zone = live.actor_zone.get(target.entity_id)
        if target_zone is None:
            continue
        for ally in allies:
            if ally.entity_id == target.entity_id:
                continue
            ally_zone = live.actor_zone.get(ally.entity_id)
            if ally_zone is not None and live.topology.within_range(ally_zone, target_zone, 5):
                out[target.entity_id] = True
                break
    return out


def _grappled_by_map(
    live: _LiveCombat, attacker: Combatant, targets: Sequence[Combatant]
) -> dict[str, bool]:
    """SRD 5.2 Grappler — "a creature Grappled by you": per target, is it
    Grappled by ``attacker`` (``_condition_source_entity``)? Threaded into
    ``ActivityResolutionContext.target_grappled_by_attacker``; ``attack.py``
    applies it only to an attacker with the feat."""
    return {
        t.entity_id: True
        for t in targets
        if _condition_source_entity(live, t, "grappled") == attacker.entity_id
    }


def _pack_tactics_map(
    live: _LiveCombat, attacker: Combatant, targets: Sequence[Combatant]
) -> dict[str, bool]:
    """SRD 5.2 stat-block trait "Pack Tactics" — per target, is at
    least one of the ATTACKER's allies (any OTHER living combatant on its
    own side — the encounter for a monster attacker, a summon on its
    owner's) within 5 ft of that target and not Incapacitated?

    Mirrors ``_sneak_ally_adjacent_map``'s geometry (same spatial-seam
    consumer shape) with two differences: the ally gate is
    ``is_alive and hp_current > 0`` (not just ``is_alive``) plus
    ``conditions_block_actions`` (the Incapacitated helper shared with the
    rest of the engine, rather than the raw ``is_condition_active`` call),
    and the reach test is ``distance_ft(...) <= 5`` against the TARGET
    rather than ``within_range``. Threaded into
    ``ActivityResolutionContext.pack_tactics_ally_adjacent`` so the pure
    resolver never touches the spatial seam. Absent cell data for the
    attacker's side, a target, or every ally contributes no entry (⇒ no
    qualifying ally).
    """
    side = _allied_ids(live, attacker.entity_id)
    if not side:
        return {}
    allies = [
        c
        for c in live.initiative
        if c.entity_id in side
        and c.entity_id != attacker.entity_id
        and c.is_alive
        and c.hp_current > 0
        and not conditions_block_actions(active_condition_names(c.conditions))
    ]
    if not allies:
        return {}
    out: dict[str, bool] = {}
    for target in targets:
        target_zone = live.actor_zone.get(target.entity_id)
        if target_zone is None:
            continue
        for ally in allies:
            ally_zone = live.actor_zone.get(ally.entity_id)
            if ally_zone is None:
                continue
            distance = live.topology.distance_ft(ally_zone, target_zone)
            if distance is not None and distance <= 5:
                out[target.entity_id] = True
                break
    return out


def _special_sense_reaches(live: _LiveCombat, viewer: Combatant, target: Combatant) -> bool:
    """SRD 5.2 Blindsight — "you can see anything that isn't behind Total Cover
    even if you have the Blinded condition or are in Darkness. Moreover, in
    that range, you can see something has the Invisible condition." Truesight
    — "You see creatures and objects that have the Invisible condition."
    Reach test only (``within_range`` on the viewer's blindsight / truesight);
    line of sight is re-checked by ``SpatialTopology.can_see``. Untracked
    positions ⇒ False. Darkvision is NOT a special sense here (it only
    re-grades light — SRD 5.2 Darkvision)."""
    target_zone = live.actor_zone.get(target.entity_id)
    return target_zone is not None and _special_sense_reaches_zone(live, viewer, target_zone)


def _special_sense_reaches_zone(live: _LiveCombat, viewer: Combatant, zone: str) -> bool:
    """``_special_sense_reaches`` for a space rather than a creature: the
    viewer's Blindsight or Truesight range reaches ``zone``. Untracked viewer
    position ⇒ False."""
    viewer_zone = live.actor_zone.get(viewer.entity_id)
    if viewer_zone is None:
        return False
    for range_ft in (viewer.senses.blindsight, viewer.senses.truesight):
        if range_ft and live.topology.within_range(viewer_zone, zone, range_ft):
            return True
    return False


def _blindsight_reaches_zone(live: _LiveCombat, viewer: Combatant, zone: str) -> bool:
    """The one sense that works through the Blinded condition. SRD 5.2
    Blindsight: "you can see anything that isn't behind Total Cover even if
    you have the Blinded condition"; Truesight is enhanced vision ("your
    vision pierces through" Darkness and Invisibility), and a Blinded creature
    "can't see". Untracked viewer position ⇒ False."""
    viewer_zone = live.actor_zone.get(viewer.entity_id)
    reach = viewer.senses.blindsight
    if viewer_zone is None or not reach:
        return False
    return live.topology.within_range(viewer_zone, zone, reach)


def _combatant_can_see(live: _LiveCombat, viewer: Combatant, target: Combatant) -> bool:
    """C16b composite "can see" predicate for every SRD 5.2
    "can see" conjunct: Dodge, Ranged Attacks in Close Combat, Opportunity
    Attacks, Hide's line-of-sight gate, Frightened's line-of-sight gate.

    1. Untracked position on either side ⇒ True (a scene with no positional
       data can never impose a penalty — same convention as
       ``_target_visibility_maps``).
    2. Blinded viewer (SRD 5.2 Blinded: "You can't see") ⇒ False unless its
       Blindsight reaches (``_blindsight_reaches_zone``; Truesight is sight).
    3. Invisible target (SRD 5.2 Invisible: "If a creature can somehow see
       you, you don't gain this benefit against that creature") ⇒ False
       unless a special sense reaches. A creature hidden
       via Hide carries the Invisible condition, so this covers it.
    4. Otherwise the scene vision model: ``SpatialTopology.can_see`` with
       the viewer's own projected senses (line of sight, light, obscurement).

    NOT used by ``_target_visibility_maps`` (the ``"unseen"`` producer) —
    Blinded / Invisible already emit their own ``condition:*`` sources.
    """
    viewer_zone = live.actor_zone.get(viewer.entity_id)
    target_zone = live.actor_zone.get(target.entity_id)
    if viewer_zone is None or target_zone is None:
        return True
    if is_condition_active(
        Condition.BLINDED, _condition_names(viewer)
    ) and not _blindsight_reaches_zone(live, viewer, target_zone):
        return False
    if is_condition_active(
        Condition.INVISIBLE, _condition_names(target)
    ) and not _special_sense_reaches(live, viewer, target):
        return False
    return live.topology.can_see(viewer_zone, target_zone, viewer.senses)


def _fear_source_in_sight(live: _LiveCombat, combatant: Combatant) -> bool:
    """SRD 5.2 Frightened: "You have Disadvantage on ability checks and attack
    rolls while the source of fear is within line of sight." The flag both
    rows read (``conditions_grant_advantage_on_attack``,
    ``conditions_grant_disadvantage_on_ability_checks``), "within line of
    sight" read as "can see". True (penalty stays) when ``combatant`` isn't
    Frightened, when its fear source is unknown (``_condition_source_entity``
    returns ``None``), or when the source is untracked/no longer in the
    initiative order (SRD-conservative — can't prove it's out of sight).
    False only for a known, tracked source that ``_combatant_can_see`` says
    the Frightened creature cannot currently see. A dead source is read the
    same way, by whether its body is in sight: the sentence asks for line of
    sight, not for a living source.
    """
    if not is_condition_active(Condition.FRIGHTENED, _condition_names(combatant)):
        return True
    source_id = _condition_source_entity(live, combatant, "frightened")
    if source_id is None:
        return True
    source = next((c for c in live.initiative if c.entity_id == source_id), None)
    if source is None:
        return True
    return _combatant_can_see(live, combatant, source)


def _condition_check_sources(live: _LiveCombat, actor: Combatant) -> AdvantageSources:
    """The condition rows on an ability check the engine rolls outside an
    activity (Hide's Stealth, escaping a grapple): SRD 5.2 Poisoned, "You have
    Disadvantage on attack rolls and ability checks", and Frightened, while
    the source of fear is in sight. A ``CheckActivity`` reads the same rows
    through ``project_passive_check_modifiers``."""
    hindering = conditions_hindering_checks(
        _condition_names(actor), fear_source_in_sight=_fear_source_in_sight(live, actor)
    )
    if not hindering:
        return AdvantageSources()
    return AdvantageSources(
        disadvantage=("condition:attacker",), causes=tuple(name.title() for name in hindering)
    )


def _cell_feared(live: _LiveCombat, mover: Combatant) -> str | None:
    """SRD 5.2 Frightened: "You can't willingly move closer to the source of
    fear." The cell ``mover`` may not move closer to, or ``None``. Unlike the
    disadvantage sentence, this one has no line-of-sight clause, so a source
    the mover can't see still counts. An unknown, dead or untracked source
    leaves nothing to move closer to, though ``_fear_source_in_sight`` keeps
    its Disadvantage.
    """
    if not is_condition_active(Condition.FRIGHTENED, _condition_names(mover)):
        return None
    source_id = _condition_source_entity(live, mover, "frightened")
    if source_id is None:
        return None
    source = next((c for c in live.initiative if c.entity_id == source_id), None)
    if source is None or not source.is_alive:
        return None
    return live.actor_zone.get(source_id)


def _pierces_invisibility(live: _LiveCombat, viewer: Combatant, target: Combatant) -> bool:
    """Does ``viewer`` pierce ``target``'s Invisible condition
    (whether or not ``target`` actually carries it — the maps below are
    computed unconditionally; the SRD row in ``rules/conditions.py`` gates on
    the condition itself)? SRD 5.2 Blindsight: "in that range, you can see
    something has the Invisible condition ... even if you have the Blinded
    condition." Truesight: "You see creatures and objects that have the
    Invisible condition" — enhanced vision, not an exemption from Blinded's
    "You can't see". So a Blinded viewer pierces only through Blindsight
    (``_blindsight_reaches_zone``); an unblinded viewer through either sense
    (``_special_sense_reaches_zone``) — the same split ``_combatant_can_see``
    applies. Either way REACH AND line of sight (``SpatialTopology.can_see``
    with the viewer's own senses) are both required — Darkvision never
    pierces (it only re-grades light). Untracked positions ⇒ False (mirrors
    ``_special_sense_reaches``; an untracked pair never grants a piercing
    benefit, unlike the "everyone seen" convention used for the raw
    visibility maps).
    """
    target_zone = live.actor_zone.get(target.entity_id)
    if target_zone is None:
        return False
    if is_condition_active(Condition.BLINDED, _condition_names(viewer)):
        reaches = _blindsight_reaches_zone(live, viewer, target_zone)
    else:
        reaches = _special_sense_reaches_zone(live, viewer, target_zone)
    if not reaches:
        return False
    viewer_zone = live.actor_zone.get(viewer.entity_id)
    if viewer_zone is None:
        return False
    return live.topology.can_see(viewer_zone, target_zone, viewer.senses)


def _invisibility_pierced_maps(
    live: _LiveCombat, caster: Combatant, targets: Sequence[Combatant]
) -> tuple[dict[str, bool], dict[str, bool]]:
    """SRD 5.2 Invisible "can somehow see you" carve-out.
    Per target: (does the TARGET pierce the CASTER's Invisible condition,
    does the CASTER pierce the TARGET's Invisible condition), via
    ``_pierces_invisibility`` in each direction. Computed regardless of
    whether anyone is actually Invisible — cheap, and the SRD row in
    ``rules/conditions.py`` gates on the condition. Threaded into
    ``ActivityResolutionContext.attacker_invisibility_pierced_by`` /
    ``.target_invisibility_pierced`` so ``activities/attack.py`` can drop the
    Invisible advantage/disadvantage without importing the spatial seam.
    Untracked caster position ⇒ both maps empty (mirrors
    ``_target_visibility_maps``).
    """
    caster_zone = live.actor_zone.get(caster.entity_id)
    attacker_invisibility_pierced_by: dict[str, bool] = {}
    target_invisibility_pierced: dict[str, bool] = {}
    if caster_zone is None:
        return attacker_invisibility_pierced_by, target_invisibility_pierced
    for target in targets:
        target_zone = live.actor_zone.get(target.entity_id)
        if target_zone is None:
            continue
        attacker_invisibility_pierced_by[target.entity_id] = _pierces_invisibility(
            live, target, caster
        )
        target_invisibility_pierced[target.entity_id] = _pierces_invisibility(live, caster, target)
    return attacker_invisibility_pierced_by, target_invisibility_pierced


def _hostile_adjacent_to_attacker(live: _LiveCombat, caster: Combatant) -> bool:
    """SRD 5.2 "Ranged Attacks in Close Combat": "you have Disadvantage on
    the roll if you are within 5 feet of an enemy who can see you and
    doesn't have the Incapacitated condition."

    Scans ``live.initiative`` for a LIVING hostile (any combatant outside
    ``_allied_ids(caster)``, so an allied summon never counts) within 5 ft of
    the ATTACKER's own cell. The attack's TARGET is never special-cased — if it
    happens to be adjacent it's simply one more entry in ``live.initiative``
    and counts like any other hostile (SRD: "an enemy", not "an enemy other
    than your target"). Excludes an Incapacitated hostile
    (``conditions_block_actions`` — the SRD conjunct) and one that cannot
    see the attacker (the C16b composite ``_combatant_can_see`` — a Blinded
    hostile or an Invisible attacker no longer imposes the disadvantage,
    same call shape as ``_target_visibility_maps`` otherwise). Threaded
    into ``ActivityResolutionContext.attacker_ranged_in_melee`` so
    ``activities/attack.py`` can add the ``"ranged_in_melee"`` disadvantage
    source without importing the spatial seam. An unregistered side or an
    untracked attacker position yields ``False``.
    """
    allies = _allied_ids(live, caster.entity_id)
    if not allies:
        return False
    attacker_zone = live.actor_zone.get(caster.entity_id)
    if attacker_zone is None:
        return False
    for hostile in live.initiative:
        if hostile.entity_id in allies or not hostile.is_alive:
            continue
        if conditions_block_actions(_condition_names(hostile)):
            continue
        hostile_zone = live.actor_zone.get(hostile.entity_id)
        if hostile_zone is None:
            continue
        if not live.topology.within_range(attacker_zone, hostile_zone, 5):
            continue
        if not _combatant_can_see(live, hostile, caster):
            continue
        return True
    return False


def push_combatant(live: _LiveCombat, target_id: str, origin_cell: str, distance_ft: int) -> None:
    """Forced movement primitive — move ``target_id`` up to ``distance_ft``
    straight away from ``origin_cell`` and emit ``CombatantMoved(forced=True)``
    for the distance actually covered. Consumes no movement budget and
    provokes no opportunity attack (SRD 5.2 §Opportunity Attacks). A dead or
    untracked target is never moved, and a target sharing ``origin_cell`` with
    the pusher has no direction to be pushed along: no move and no event."""
    topology = live.topology
    target_cell = live.actor_zone.get(target_id)
    if target_cell is None or target_id in live.dead_ids:
        return
    occupied = _occupied_cells(live, exclude=(target_id,))
    path = topology.push_path(origin_cell, target_cell, distance_ft, occupied_cells=occupied)
    if not path:
        return
    live.actor_zone[target_id] = path[-1]
    _emit(
        live,
        CombatantMoved(
            actor_id=target_id,
            from_zone=target_cell,
            to_zone=path[-1],
            distance_ft=len(path) * topology.cell_size_ft,
            forced=True,
        ),
    )


def _apply_forced_movement_riders(
    live: _LiveCombat, caster: Combatant, intent: PlayerIntent, pre_event_count: int
) -> None:
    """After a cast resolves, apply the spell's typed forced-movement rider to
    every target whose save against the SPELL failed (trigger ``failed_save``).

    Only the FIRST ``SaveRolled`` per target in this resolution's event slice
    is the spell's own save: the damage can trigger a later one (Undead
    Fortitude's Constitution save), and a target that SAVED against the spell
    must not be shoved because of it. The save resolver always emits before
    ``DamageApplied``, so "first per target" is well defined; keying on it also
    caps each target at one push.

    Pushes happen after all saves/damage so the rider never perturbs the
    seeded roll order."""
    rider = FORCED_MOVEMENT_RIDERS.get(intent.spell_id or "")
    if rider is None or rider.trigger != "failed_save" or rider.direction != "away_from_caster":
        return
    origin_cell = live.actor_zone.get(caster.entity_id)
    if origin_cell is None:
        return
    seen: set[str] = set()
    for ev in list(live.event_log[pre_event_count:]):
        if not isinstance(ev, SaveRolled) or ev.target_id in seen:
            continue
        seen.add(ev.target_id)
        if not ev.succeeded:
            push_combatant(live, ev.target_id, origin_cell, rider.distance_ft)


def _record_sneak_attack_spent(
    live: _LiveCombat, caster: Combatant, actx: ActivityResolutionContext
) -> None:
    """SRD §Sneak Attack, "Once per turn" — flip the caster's per-turn
    ``sneak_attack_spent_this_turn`` once the resolver added its dice (it marks
    ``actx.sneak_attack_spent``). The flag clears at every ``TurnStarted``
    (``_emit_apply_turn_started``), so an opportunity attack on another
    creature's turn can deal Sneak Attack again."""
    if actx.sneak_attack_spent.get(caster.entity_id):
        _update_combatant(live, caster.entity_id, sneak_attack_spent_this_turn=True)


def _record_savage_attacker_spent(
    live: _LiveCombat, caster: Combatant, actx: ActivityResolutionContext
) -> None:
    """SRD 5.2 Savage Attacker, "Once per turn" — flip the caster's
    ``savage_attacker_spent_this_turn`` once the resolver rolled a weapon's
    damage dice twice (it marks ``actx.savage_attacker_spent``). The flag
    clears at every ``TurnStarted`` (``_emit_apply_turn_started``)."""
    if actx.savage_attacker_spent.get(caster.entity_id):
        _update_combatant(live, caster.entity_id, savage_attacker_spent_this_turn=True)


def _path_total_distance(
    topology: SpatialTopology, path: Sequence[str], *, slow: Collection[str] = ()
) -> int | None:
    """Sum a shortest-path's edge distances; ``None`` if any step is missing.

    ``path`` is the cell sequence ``shortest_path`` returns (``path[0]``
    is the start). A one-element or empty path costs ``0``.
    """
    if len(path) < 2:
        return 0
    total = 0
    for a, b in itertools.pairwise(path):
        step = topology.edge_distance(a, b, slow=slow)
        if step is None:
            return None
        total += step
    return total


def _monster_dash_movement_budget(
    total_path_distance: int | None,
    movement_remaining: int,
    base_speed: int,
) -> int | None:
    """SRD §Actions in Combat, Dash — decide whether a monster gambit should
    Dash to close a gap it cannot otherwise cross this turn.

    Returns the doubled movement budget (``movement_remaining + base_speed``,
    mirroring ``_handle_dash``'s additive convention) when the path to the
    target exceeds the current budget but fits within a single Dash; ``None``
    when no Dash is needed (already in reach) or a Dash still wouldn't be
    enough (the monster gives up on closing the gap, same as today).
    """
    if total_path_distance is None or base_speed <= 0:
        return None
    if total_path_distance <= movement_remaining:
        return None  # already affordable — no Dash needed
    dashed_budget = movement_remaining + base_speed
    if total_path_distance > dashed_budget:
        return None  # even a Dash can't close this gap
    return dashed_budget


def _plan_flee_route(
    grid: GridTopology,
    start: str,
    threat_cells: Collection[str],
    budget_ft: int,
    *,
    enemy_cells: Collection[str],
    occupied_cells: Collection[str],
    slow_cells: Collection[str] = (),
) -> list[str] | None:
    """The route a fleeing monster standing on ``start`` walks to get as far
    from its threats as ``budget_ft`` allows (``route[0]`` is ``start``), or
    ``None`` when it holds: cornered, out of movement, or nowhere farther.
    Monster AI, DM-adjudicated rather than SRD text; it draws no dice.

    The candidates are the cells ``GridTopology.reachable_cells`` reaches
    without entering an enemy's space, except ``start`` and any cell a
    creature stands on (SRD 5.2: "You can't willingly end a move in a space
    occupied by another creature"). A candidate scores its Chebyshev distance
    to the NEAREST threat, the same measure as reach, and only a cell that
    scores above ``start`` qualifies. The best has the highest score, then
    the cheapest route, then the lowest ``(column, row)`` compared as
    integers (the string ``"10,0"`` sorts before ``"2,0"``).
    """

    def nearest_threat_ft(cell: str) -> int:
        return min(grid.distance_ft(cell, threat) or 0 for threat in threat_cells)

    reached = grid.reachable_cells(start, budget_ft, avoid=enemy_cells, slow=slow_cells)
    occupied = set(occupied_cells)
    baseline = nearest_threat_ft(start)
    candidates = [
        (-score, cost, parse_cell(cell), cell)
        for cell, (cost, _previous) in reached.items()
        if cell != start and cell not in occupied and (score := nearest_threat_ft(cell)) > baseline
    ]
    if not candidates:
        return None
    route = [min(candidates)[3]]
    while (previous := reached[route[-1]][1]) is not None:
        route.append(previous)
    return route[::-1]


@dataclass(frozen=True)
class _ClosingRoute:
    """A monster's planned closing walk: the cells to walk (``route[0]`` is its
    own cell; a one-cell route stays put) and, when the walk needs a Dash, the
    doubled movement budget the Dash grants."""

    route: list[str]
    dashed_budget: int | None


def _plan_closing_route(
    live: _LiveCombat, mover: Combatant, target_zone: str, range_ft: int
) -> _ClosingRoute:
    """The walk that brings ``mover`` within ``range_ft`` of ``target_zone``,
    with line of sight, on a free cell. Monster AI, DM-adjudicated; it draws no
    dice. SRD 5.2 Moving Around Other Creatures: "You can't willingly end a
    move in a space occupied by another creature." Whose spaces it
    may pass on the way is ``_spaces_in_the_way``'s.

    Two kinds of destination, tried in this order:

    1. The route stop: on the cheapest route to the target (every enemy's
       space avoided but the target's own), the first cell in range, when no
       creature stands on it. Whenever nothing is in the way this is the walk
       that ignores occupancy, cell for cell.
    2. The cheapest free cell in range by movement cost (difficult terrain
       counted), then the lowest ``(column, row)`` compared as integers.

    Each is tried first within the movement left, so a walk that reaches
    range without a Dash never takes one; then, when the Action is available
    and the effective Speed is above 0, within the movement a Dash grants
    (``_monster_dash_movement_budget``, priced to the destination, not to the
    target's own cell). When neither fits, the mover walks the route as far
    as its movement goes and stops on the last free cell of it, without a
    Dash, its attack left for a later turn. Where no route leads to the target
    itself, and always on ground of different heights, that route leads to the
    cheapest cell in range, however far: an archer finds the gap it can shoot
    through, and a foe on a ledge can be in reach from its foot, with the way up to
    it far away or missing. A free cell comes first, then one that a creature
    stands on, which may move on. When an enemy's space bars every way, it comes
    up to that enemy; with no way at all it stays where it is. A creature too slow for
    the first free cell of its route (over a body, in a bog) Dashes there, or else goes
    round the bodies: it would stand before them for good.
    """
    mover_id = mover.entity_id
    start = live.actor_zone[mover_id]
    grid = live.topology
    enemy_cells, slow = _spaces_in_the_way(live, mover_id)
    occupied = _occupied_cells(live, exclude=(mover_id,))
    movement = mover.movement_remaining
    speed = _effective_speed(mover, live)

    def in_range(cell: str) -> bool:
        return _in_range_with_los(grid, cell, target_zone, range_ft)

    def cheapest_cell(budget_ft: int, taken: Collection[str] = occupied) -> list[str] | None:
        reached = grid.reachable_cells(start, budget_ft, avoid=enemy_cells, slow=slow)
        free = sorted(
            (cost, parse_cell(cell), cell)
            for cell, (cost, _previous) in reached.items()
            if cell not in taken
        )
        nearest = next((cell for _, _, cell in free if in_range(cell)), None)
        if nearest is None:
            return None
        route = [nearest]
        while (previous := reached[route[-1]][1]) is not None:
            route.append(previous)
        return route[::-1]

    path = grid.shortest_path(start, target_zone, avoid=enemy_cells - {target_zone}, slow=slow)
    stop = next((i for i in range(1, len(path)) if in_range(path[i])), None)
    stop_cost = (
        _path_total_distance(grid, path[: stop + 1], slow=slow)
        if stop is not None and path[stop] not in occupied
        else None
    )
    if stop is not None and stop_cost is not None and stop_cost <= movement:
        return _ClosingRoute(path[: stop + 1], None)
    if (route := cheapest_cell(movement)) is not None:
        return _ClosingRoute(route, None)
    if mover.action_available:
        dashed_budget = _monster_dash_movement_budget(stop_cost, movement, speed)
        if stop is not None and dashed_budget is not None:
            return _ClosingRoute(path[: stop + 1], dashed_budget)
        if speed > 0 and (route := cheapest_cell(movement + speed)) is not None:
            return _ClosingRoute(route, movement + speed)
    if grid.has_heights or not path:
        path = (
            cheapest_cell(sys.maxsize)
            or cheapest_cell(sys.maxsize, ())
            or [
                *itertools.takewhile(
                    lambda cell: cell not in enemy_cells, grid.shortest_path(start, target_zone)
                )
            ]
        )
    walked = _free_prefix(grid, path, movement, occupied, slow)
    if len(walked) < 2 and len(path) > 1:
        if mover.action_available:
            dashed = _free_prefix(grid, path, movement + speed, occupied, slow)
            if len(dashed) > 1:
                return _ClosingRoute(dashed, movement + speed)
        round_bodies = grid.shortest_path(
            start, target_zone, avoid=(enemy_cells | slow) - {target_zone}
        )
        walked = _free_prefix(grid, round_bodies, movement, occupied, slow)
    return _ClosingRoute(walked, None)


def _has_a_way(
    live: _LiveCombat,
    mover_id: str,
    target_id: str,
    range_ft: int | None,
    *,
    past_enemies: bool = False,
) -> bool:
    """Whether ``mover_id`` can walk to a cell from which ``range_ft`` reaches
    ``target_id``, however many turns it takes. An enemy who stands in the only way
    closes it, unless the question is asked ``past_enemies``; an ally there may move
    on. The walk is looked for from ``mover_id`` outward and ends at the first such
    cell, so a yes costs little."""
    grid = live.topology
    start, target_zone = live.actor_zone.get(mover_id), live.actor_zone.get(target_id)
    if range_ft is None or start is None or target_zone is None:
        return True
    closed = set() if past_enemies else _spaces_in_the_way(live, mover_id)[0]
    return any(
        _in_range_with_los(grid, cell, target_zone, range_ft)
        for cell in grid.cells_from(start, avoid=closed)
    )


def _free_prefix(
    grid: GridTopology,
    path: Sequence[str],
    budget_ft: int,
    occupied: Collection[str],
    slow: Collection[str],
) -> list[str]:
    """The longest start of ``path`` that ``budget_ft`` pays for, cut back to
    its last cell no creature stands on (``path[0]``, the mover's own cell,
    always qualifies). ``[]`` for an empty path."""
    if not path:
        return []
    end, spent = 0, 0
    for i in range(1, len(path)):
        step = grid.edge_distance(path[i - 1], path[i], slow=slow)
        if step is None or spent + step > budget_ft:
            break
        spent += step
        end = i
    while end > 0 and path[end] in occupied:
        end -= 1
    return list(path[: end + 1])


def _take_walk_step(live: _LiveCombat, mover_id: str, next_cell: str) -> bool:
    """One step of a monster's walk (the closing walk, the flee walk): fire the
    opportunity attacks it provokes, then pay the step out of
    ``movement_remaining``, move, and emit its own ``ActorMoved``.

    Returns ``False``, without moving, when the walk ends here instead: the
    step is illegal or no longer affordable (an opportunity attack's rider can
    cut the budget), or an opportunity attack stopped the mover
    (``_walk_must_stop``)."""
    mover = _find_combatant(live, mover_id)
    from_cell = live.actor_zone.get(mover_id)
    if mover is None or from_cell is None:
        return False
    slow = _spaces_in_the_way(live, mover_id)[1]
    step_distance = live.topology.edge_distance(from_cell, next_cell, slow=slow)
    if step_distance is None or mover.movement_remaining < step_distance:
        return False
    if _fire_opportunity_attacks_on_step(
        live, mover_id=mover_id, from_cell=from_cell, to_cell=next_cell
    ):
        return False
    mover = _find_combatant(live, mover_id)
    if mover is None or mover.movement_remaining < step_distance:
        return False
    _update_combatant(live, mover_id, movement_remaining=mover.movement_remaining - step_distance)
    live.actor_zone[mover_id] = next_cell
    _emit(
        live,
        ActorMoved(
            actor_id=mover_id, from_zone=from_cell, to_zone=next_cell, distance_ft=step_distance
        ),
    )
    return True


def _walk_path(live: _LiveCombat, mover_id: str, path: Sequence[str]) -> None:
    """Walk ``mover_id`` along ``path`` (``path[0]`` is its own cell) one
    ``_take_walk_step`` at a time, stopping at the first step that can't be
    taken. Both monster walks use it: the flee route and the closing route
    (``_plan_closing_route``)."""
    for next_cell in path[1:]:
        if not _take_walk_step(live, mover_id, next_cell):
            return


def _execute_flee_retreat(
    live: _LiveCombat, monster: Combatant, enemies: Sequence[Combatant]
) -> None:
    """A fleeing monster spends its movement getting away from ``enemies``,
    every living enemy it would otherwise attack (a charmer excluded): the
    route ``_plan_flee_route`` picks, walked by ``_walk_path``. Fleeing takes
    no Disengage or Dash, so each step out of an enemy's reach provokes its
    opportunity attack. Monster-AI plumbing (DM-adjudicated, not SRD text):
    ``_monster_is_fleeing`` decides the monster wants to get away; this gives
    that decision teeth. A monster with nowhere farther to go stays.
    """
    start = live.actor_zone.get(monster.entity_id)
    threat_cells = [
        cell for enemy in enemies if (cell := live.actor_zone.get(enemy.entity_id)) is not None
    ]
    if start is None or not threat_cells:
        return
    barred, slow = _spaces_in_the_way(live, monster.entity_id)
    route = _plan_flee_route(
        live.topology,
        start,
        threat_cells,
        monster.movement_remaining,
        enemy_cells=barred,
        occupied_cells=_occupied_cells(live, exclude=(monster.entity_id,)),
        slow_cells=slow,
    )
    if route is not None:
        _walk_path(live, monster.entity_id, route)


def _apply_monster_flee_stance(
    live: _LiveCombat, current: Combatant, enemies: Sequence[Combatant]
) -> Combatant:
    """Persist ``Combatant.has_fled`` across turns.

    A live, conscious monster over the flee threshold (``_monster_is_fleeing``)
    that is not Incapacitated (SRD 5.2: "You can't take any action, Bonus
    Action, or Reaction"; an Incapacitated monster takes no flee stance at
    all) spends its movement retreating (``_execute_flee_retreat``), first trying to
    escape what holds it (``_escape_hold``), and is marked
    ``has_fled=True`` whether or not that moved it: the flag records the monster's
    STANCE this turn. One at bay, that could get no farther from an enemy beside it,
    turns to fight and hasn't fled. A live, conscious monster that is NOT
    fleeing this turn — including one healed back above the threshold after
    an earlier flee — is marked ``has_fled=False``, so ``_derive_ended_reason``'s
    "every living foe has fled" check reflects current stance rather than a
    stale flag. Dead/unconscious monsters take no turn and are left
    untouched either way.

    Returns the (possibly replaced, per ``model_copy``) ``Combatant`` so the
    caller's ``current`` stays in sync with ``live.initiative``.
    """
    if not (current.is_alive and current.hp_current > 0):
        return current
    fleeing = _monster_is_fleeing(current) and not conditions_block_actions(
        _condition_names(current)
    )
    if fleeing:
        start = live.actor_zone.get(current.entity_id)
        tried = _escape_hold(live, current)
        _execute_flee_retreat(live, _find_combatant(live, current.entity_id) or current, enemies)
        current = next(c for c in live.initiative if c.entity_id == current.entity_id)
        at_bay = (
            not tried
            and _still_acting(live, current.entity_id) is not None
            and live.actor_zone.get(current.entity_id) == start
            and any(_reaches(live, current, enemy, 5) for enemy in enemies)
        )
        fleeing = not at_bay
    for idx, c in enumerate(live.initiative):
        if c.entity_id == current.entity_id:
            live.initiative[idx] = c.model_copy(update={"has_fled": fleeing})
            return live.initiative[idx]
    return current


def _pc_attack_out_of_range(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> bool:
    """True iff the PC attack would be rejected by the weapon-reach gate.

    Returns ``False`` when the gate doesn't apply (no target, no weapon
    id, unknown weapon, no extractable reach/range, or no tracked cell
    for one of the participants) — those cases fall through to the
    resolver, which then either synthesizes IR or returns empty.
    """
    if intent.target_id is None or not intent.weapon_id:
        return False
    weapon = get_lib_loader().get_weapon(intent.weapon_id)
    weapon_bands = _weapon_attack_range_ft(weapon)
    if weapon_bands is None:
        return False
    # SRD 5.2 §Range — the reject gate reads the MAX (long) band only; the
    # narrower normal/long distinction lives in ``_target_beyond_normal_range_map``
    # and is folded into a Disadvantage source (``attack.py``), never a reject.
    _normal_band, max_band = weapon_bands
    attacker_zone = live.actor_zone.get(actor_id)
    target_zone = live.actor_zone.get(intent.target_id)
    if attacker_zone is None or target_zone is None:
        return False
    return not _in_range_with_los(live.topology, attacker_zone, target_zone, max_band)


def _attack_out_of_range_failure(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent
) -> CombatEvent | None:
    """``AttackFailed(reason="out_of_range")`` when ``intent`` is a
    weapon-reach-gated attack; ``None`` otherwise. One of the
    ``pre_resolution_gates`` failure-builders consumed by
    ``submit_player_intent``."""
    if intent.intent_type != "attack" or not _pc_attack_out_of_range(live, actor_id, intent):
        return None
    return AttackFailed(actor_id=actor_id, target_id=intent.target_id, reason="out_of_range")


def _loading_weapon_already_fired_failure(
    current: Combatant, actor_id: str, intent: PlayerIntent, weapon: Weapon | None
) -> CombatEvent | None:
    """SRD 5.2 Loading — "You can fire only one piece of ammunition from a
    Loading weapon when you use an action, a Bonus Action, or a Reaction to
    fire it, regardless of the number of attacks you can normally make."
    Engine reading: one fire per TURN (no PC reaction-attack path exists,
    so action/bonus/reaction collapse to the turn boundary); the cap is
    per-actor, not per-weapon (SRD ambiguity resolved toward "you", the
    actor). Applies to BOTH the main-hand and off-hand attack path — one
    of the ``pre_resolution_gates`` failure-builders consumed by
    ``submit_player_intent``, so a rejected shot spends no Action/Bonus
    Action and leaves ``attacks_remaining`` untouched."""
    if (
        intent.intent_type != "attack"
        or weapon is None
        or WeaponProperty.LOADING not in weapon.properties
        or not current.loading_weapon_fired_this_turn
    ):
        return None
    return AttackFailed(
        actor_id=actor_id, target_id=intent.target_id, reason="weapon_already_fired"
    )


_HARMFUL_ACTIVITY_KINDS: frozenset[str] = frozenset({"attack", "damage", "save"})


def _spell_is_harmful(spell: Spell) -> bool:
    """SRD 5.2 Charmed's "damaging abilities or magical effects" — a spell with
    any attack / damage / save activity. Heal- and utility-only spells are
    not restricted."""
    return any(a.kind in _HARMFUL_ACTIVITY_KINDS for a in spell.activities)


def _charmed_target_violation(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> str | None:
    """The charmer's id when ``intent`` would attack / harmfully target the
    creature that charmed ``current``; ``None`` otherwise (not charmed, unknown
    charmer, other target, beneficial spell, non-targeting intent)."""
    if intent.target_id is None or not is_condition_active(
        Condition.CHARMED, _condition_names(current)
    ):
        return None
    charmer = _condition_source_entity(live, current, "charmed")
    if charmer is None or charmer != intent.target_id:
        return None
    if intent.intent_type == "attack":
        return charmer
    if intent.intent_type == "cast_spell" and intent.spell_id:
        spell = get_lib_loader().get_spell(intent.spell_id)
        if spell is not None and _spell_is_harmful(spell):
            return charmer
    return None


def _charmed_target_failure(
    live: _LiveCombat, actor_id: str, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """The typed Charmed-target rejection (``AttackFailed`` / ``CastFailed``,
    reason ``target_is_charmer``) when ``intent`` would attack or harmfully
    target the charmer; ``None`` when the gate doesn't apply. One of the
    ``pre_resolution_gates`` failure-builders consumed by
    ``submit_player_intent``."""
    charmer = _charmed_target_violation(live, current, intent)
    if charmer is None:
        return None
    if intent.intent_type == "attack":
        return AttackFailed(actor_id=actor_id, target_id=charmer, reason="target_is_charmer")
    return CastFailed(actor_id=actor_id, spell_id=intent.spell_id or "", reason="target_is_charmer")


def _synthesize_attack_from_weapon(weapon: Weapon) -> AttackActivity:
    """Build a base-weapon ``AttackActivity`` for a weapon with no
    activities of its own.

    A handful of magic weapons (frost-brand, flame-tongue, …) ship empty
    ``activities`` because their attack rides the base mundane weapon they
    enchant. A bare ``AttackActivity`` (empty ``attack.ability`` ⇒ the
    resolver picks the weapon's SRD default ability; empty ``damage.parts``
    with ``include_base=True`` ⇒ the handler rolls ``weapon.damage_parts``)
    reproduces the OLD ``_synthesize_weapon_attack`` behavior: one melee/ranged
    swing dealing the weapon's own dice plus the governing-ability mod.
    """
    return AttackActivity(
        id=f"synth:{weapon.slug}",
        activation=ActivationBlock(type="action", value=1),
    )


def _attuned_to(item: Item, wielder: Combatant) -> bool:
    """SRD 5.2 Attunement: "Some magic items require a creature to form a
    bond—called Attunement—with them before the creature can use an item's
    magical properties." True unless ``item`` requires attunement and
    ``wielder`` is not attuned to it."""
    return not item.requires_attunement or item.slug in wielder.attuned_items


def can_use_mastery(wielder: Combatant, weapon: Weapon) -> bool:
    """SRD 5.2 Weapon Mastery: "Your training with weapons allows you to use the
    mastery properties of two kinds of weapons of your choice with which you have
    proficiency". No stat block has the feature."""
    if wielder.entity_type != "Character":
        return False
    if wielder.weapon_masteries is None:
        return True
    return names_weapon(wielder.weapon_masteries, weapon) and _is_proficient_with_weapon(
        wielder, weapon
    )


def _wielded(weapon: Weapon, wielder: Combatant) -> Weapon:
    """``weapon`` as ``wielder`` swings it. SRD 5.2 Attunement: "Without
    becoming attuned to an item that requires Attunement, you gain only its
    nonmagical benefits". Unattuned, the weapon is the mundane weapon it is
    made from: no ``magical_bonus``, not magical, only the first of its own
    ``damage_parts`` (a part past the first is the item's magic), and its attacks
    keep their range and ability but lose their extra damage parts, attack bonus,
    critical overrides and riders; an activity that is not an attack (a rider the
    hit triggers, an ability the wielder activates) is dropped. A weapon left
    with no attack swings its base damage (``_synthesize_attack_from_weapon``).
    Its mastery property stays only if the wielder can use it
    (``can_use_mastery``)."""
    if weapon.mastery is not None and not can_use_mastery(wielder, weapon):
        weapon = weapon.model_copy(update={"mastery": None})
    if _attuned_to(weapon, wielder):
        return weapon
    attacks = [
        AttackActivity(
            id=activity.id,
            activation=ActivationBlock(type="action", value=1),
            range=activity.range,
            target=activity.target,
            attack=AttackBlock(ability=activity.attack.ability, type=activity.attack.type),
        )
        for activity in weapon.activities
        if isinstance(activity, AttackActivity)
    ]
    return weapon.model_copy(
        update={
            "magical_bonus": 0,
            "magical": False,
            "damage_parts": weapon.damage_parts[:1],
            "activities": attacks,
            "passive_effects": [],
        }
    )


_LEGACY_DICE_RE = re.compile(r"(\d+)d(\d+)([+-]\d+)?$")


def _synthesize_attack_from_legacy_fields(current: Combatant) -> AttackActivity | None:
    """Legacy-fixture fallback (SRD §Attack Rolls / §Damage Rolls): one typed
    ``AttackActivity`` built from the spec-supplied ``attack_bonus`` /
    ``damage_dice`` / ``damage_type`` for a monster with no
    ``monster_template_slug``. ``specs.py`` has always documented this
    fallback on the field; without it, template-less foes would silently
    no-op every turn. The synthesized
    activity flows through the normal gambit (movement, range gate,
    condition rows, concentration checks): to-hit magnitude comes from
    ``build_activity_context``'s Monster branch (``attack_bonus``), damage
    from the parsed dice parts. ``None`` when ``damage_dice`` doesn't parse
    — the turn stays the pre-existing no-op pass.
    """
    # The whitespace strip is deliberate: host-supplied damage_dice strings
    # are tolerated in loosely-spaced forms too (e.g. "2 d 6", "2d6 +3"),
    # not just the canonical "2d6+3".
    m = _LEGACY_DICE_RE.match((current.damage_dice or "").replace(" ", ""))
    if m is None:
        return None
    return AttackActivity(
        id="synth:legacy-swing",
        activation=ActivationBlock(type="action", value=1),
        damage=AttackDamageBlock(
            include_base=False,
            parts=[
                DamagePartBlock(
                    number=int(m.group(1)),
                    denomination=int(m.group(2)),
                    bonus=m.group(3) or "",
                    types=[current.damage_type or "bludgeoning"],
                )
            ],
        ),
    )


# ── Monster areas of effect ─────────────────────────────────────────────────

#: One activity a monster's turn resolves, with the stat-block action it comes
#: from (``None`` for a legacy fixture's synthesized attack).
_MonsterPart = tuple[MonsterAction | None, Any]

# SRD 5.2 stat blocks name "which creatures make the save" ("each creature in a
# 60-foot Cone", "each enemy in a 20-foot-radius Sphere"), and a monster places
# its own area: the built-in AI aims it where it affects the most enemies minus
# allies (``areas.best_aim``), never on itself, and only when it affects an
# enemy — else that action or spell is not an option this turn, and the monster
# takes its next one. The same holds for a stat-block action, a monster's spell
# and a legendary action.


def _monster_area(
    activities: Sequence[Any], spell: Spell | None = None
) -> tuple[Any, AreaTemplate] | None:
    """The area a monster's activities place, as its area activity and grid
    template; ``None`` when they resolve against the turn's one target: no
    templated save, damage or heal; an attack among them (an attack roll
    targets one creature); a template the grid can't place (a ``wall``, a
    formula size); or "one creature" (a count of one keeps that one target).
    ``spell`` is the one whose activities they are."""
    if any(a.kind == "attack" for a in activities):
        return None
    activity = area_activity(activities)
    if activity is None:
        return None
    reach = _range_ft(activity.range if spell is None else spell.range)
    template = area_template(activity, at_a_point=reach is not None)
    if template is None or creature_count(activity) == 1:
        return None
    return activity, template


def _range_ft(block: Any) -> int | None:
    """A range block's reach in whole feet, or ``None`` for one given in other
    units ("self", "touch") or as a formula."""
    value, unit_ft = str(block.value or ""), {"ft": 1, "mi": 5280}.get(block.units)
    if unit_ft is None or not value.isdigit() or int(value) == 0:
        return None
    return int(value) * unit_ft


def _spell_reach_ft(spell: Spell, caster: Combatant, *, touch_ft: int = 5) -> int | None:
    """How far from ``caster`` a creature may be for ``spell`` to be on it, in feet;
    ``None`` for one that sets no distance. A spell with a Range of Self that harms
    others says in its text how near they are: "a 15-foot Emanation" (Spirit
    Guardians), "one creature within reach" (Vampiric Touch). Its area, if it has one,
    has its own size."""
    if spell.slug == "spare-the-dying":
        # "The range doubles when you reach levels 5 (30 feet), 11 (60 feet), and 17
        # (120 feet)": the data gives none.
        return 15 << sum(caster.character_level >= level for level in (5, 11, 17))
    if spell.range.units == SpellRangeUnits.TOUCH:
        return touch_ft
    if spell.range.units != SpellRangeUnits.SELF:
        return _range_ft(spell.range)
    reaches = [
        _range_ft(activity.range) or (touch_ft if activity.kind == "attack" else 0)
        for activity in cast_activities(spell)
        if activity.kind in ("attack", "damage", "save") and not activity.target.template.type
    ]
    return max(reaches, default=0) or None


def _monster_aim(
    live: _LiveCombat,
    monster: Combatant,
    activity: Any,
    template: AreaTemplate,
    range_ft: int | None,
) -> AreaAim | None:
    """Where ``monster`` places ``activity``'s area, and whom it then affects.

    ``areas.best_aim`` scores each candidate placement against ``monster``'s
    own targets (``_select_monster_targets``: living, above 0 Hit Points, a
    charmer excepted) — a Sphere or Cylinder centres on one it can see
    within ``range_ft`` — and picks the aim with the most of those targets
    minus allies, never the monster itself, requiring at least one of them
    among the affected. An area that harms is never placed where it affects a
    character on the monster's own side, down or not: that is an ally's judgment,
    not a rule. That scored selection is valid only for the
    population it was scored against: once an origin and direction are
    chosen this way, whom the area actually affects is recomputed at that
    placement against every living creature it catches there, 0 Hit Points
    included (SRD 5.2: a creature at 0 Hit Points in an area still makes its
    save or takes its damage). There an enemy is any creature on the other
    side; a charmer is spared only where the monster chooses whom the area
    affects (a choice or counted area)."""
    actor_cell = live.actor_zone[monster.entity_id]
    enemies = _select_monster_targets(live, monster)
    target_cells = [
        cell
        for enemy in enemies
        if range_ft is not None
        and (cell := live.actor_zone.get(enemy.entity_id)) is not None
        and live.topology.within_range(actor_cell, cell, range_ft)
        and _combatant_can_see(live, monster, enemy)
    ]
    creatures = [
        (c.entity_id, cell)
        for c in live.initiative
        if c.is_alive and (cell := live.actor_zone.get(c.entity_id)) is not None
    ]
    enemy_ids = {c.entity_id for c in enemies}
    allies = _allied_ids(live, monster.entity_id)
    heroes = {
        c.entity_id
        for c in live.initiative
        if c.entity_type == "Character" and c.entity_id in allies
    }
    aim = best_aim(
        live.topology,
        activity,
        template,
        actor_id=monster.entity_id,
        actor_cell=actor_cell,
        target_cells=target_cells,
        creatures=creatures,
        is_enemy=enemy_ids.__contains__,
        is_ally=allies.__contains__,
        never=heroes if is_harmful([activity]) else (),
    )
    if aim is None:
        return None
    charmer_id = (
        _condition_source_entity(live, monster, "charmed")
        if is_choice(activity) or creature_count(activity) is not None
        else None
    )

    def affected_is_enemy(other_id: str) -> bool:
        return _is_enemy(live, monster.entity_id, other_id) and other_id != charmer_id

    standing = [cell for _, cell in creatures]
    cells = area_cells(live.topology, template, aim.origin, aim.direction, among=standing)
    selection = select_affected(
        [entity_id for entity_id, cell in creatures if cell in cells],
        affects_type=activity.target.affects.type,
        choice=is_choice(activity),
        count=creature_count(activity),
        harmful=is_harmful([activity]),
        excluded_ids=None,
        is_enemy=affected_is_enemy,
        is_ally=allies.__contains__,
    )
    return AreaAim(aim.origin, aim.direction, selection)


def _place_monster_area(
    live: _LiveCombat, monster: Combatant, source_id: str, template: AreaTemplate, aim: AreaAim
) -> list[Combatant]:
    """Report a monster's area (``AreaTargeted``) and return the creatures it
    affects, in initiative order."""
    _emit(
        live,
        AreaTargeted(
            actor_id=monster.entity_id,
            source_id=source_id,
            shape=template.shape,
            size_ft=template.size_ft,
            origin=aim.origin,
            direction=aim.direction,
            affected_ids=list(aim.selection.affected_ids),
            excluded_ids=list(aim.selection.spared_ids),
        ),
    )
    by_id = {c.entity_id: c for c in live.initiative}
    return [by_id[i] for i in aim.selection.affected_ids]


def _action_area_aim(
    live: _LiveCombat, monster: Combatant, area: tuple[Any, AreaTemplate]
) -> AreaAim | None:
    """``_monster_aim`` for a stat-block or legendary action's area, within
    its area activity's own range."""
    activity, template = area
    return _monster_aim(live, monster, activity, template, _range_ft(activity.range))


def _resolve_monster_area(
    live: _LiveCombat,
    monster: Combatant,
    action: MonsterAction,
    template: AreaTemplate,
    aim: AreaAim,
    activities: Sequence[Any],
) -> None:
    """Resolve ``action``'s ``activities`` against the creatures ``aim``
    affects, reported in an ``AreaTargeted`` naming the action."""
    affected = _place_monster_area(live, monster, action.slug, template, aim)
    _resolve_monster_attack_activities(
        live,
        monster,
        affected,
        [(action, activity) for activity in activities],
        cover_origin=aim.origin,
    )


def _resolve_monster_parts(
    live: _LiveCombat,
    current: Combatant,
    target: Combatant,
    parts: Sequence[_MonsterPart],
) -> None:
    """Resolve a monster turn's chosen act part by part — SRD 5.2
    Multiattack: the attacks it makes and the actions it uses, in order.
    Consecutive parts that place no area resolve together against
    ``target``, as one action; a part whose action places an area resolves
    against the creatures that area affects (``_resolve_monster_area``), and
    is skipped when, from where the monster ended its move, that is no enemy;
    a spell is cast (``_resolve_monster_cast``). Once ``target`` is down, what
    is left goes to another enemy (``_still_aimed``).
    What it resolves is spent."""

    def set_apart(part: _MonsterPart) -> MonsterAction | None:
        action, activity = part
        if isinstance(activity, CastActivity):
            return action
        if action is None or _monster_area(action.activities) is None:
            return None
        return action

    for action, group in itertools.groupby(parts, key=set_apart):
        members, taken = list(group), 0
        activities = [activity for _, activity in members]
        if action is not None and isinstance(activities[0], CastActivity):
            for part in members:
                aimed = _still_aimed(live, current, target, [part])
                if aimed is None:
                    continue
                (target, _), cast, taken = aimed, part[1], taken + 1
                spell = _build_cast_spell_book([cast])[cast.spell.uuid]
                actor = _find_combatant(live, current.entity_id) or current
                _resolve_monster_cast(live, actor, target, action, cast, spell)
        elif action is None or (area := _monster_area(action.activities)) is None:
            left = members
            while aimed := _still_aimed(live, current, target, left):
                target, left = aimed
                did = _resolve_monster_attack_activities(live, current, [target], left)
                left, taken = left[did:], taken + did
        else:
            # "Uses Holy Burst twice" is two areas, each aimed.
            for each in itertools.batched(activities, len(resolved_activities(action))):
                if (aim := _action_area_aim(live, current, area)) is not None:
                    _resolve_monster_area(live, current, action, area[1], aim, each)
                    taken += 1
        if not taken:
            continue
        for owner in {id(a): a for a, _ in members if a is not None}.values():
            _mark_monster_action_used(live, current, owner)


def _still_aimed(
    live: _LiveCombat, actor: Combatant, target: Combatant, parts: list[_MonsterPart]
) -> tuple[Combatant, list[_MonsterPart]] | None:
    """Whom ``actor`` goes on to with ``parts``, and which of them it can use there:
    ``target`` as it is now, and once that is down or dead another enemy within
    their range. The SRD leaves a monster's choice of target to the GM; here it
    never picks one who is down (``_select_monster_targets``), in the middle of a
    Multiattack either."""
    if not parts:
        return None
    now = _find_combatant(live, target.entity_id)
    if now is not None and now.hp_current > 0:
        return now, parts

    def reaching(other: Combatant) -> list[_MonsterPart]:
        return [
            part
            for part in parts
            if (feet := _part_range_ft(actor, part)) is None or _reaches(live, actor, other, feet)
        ]

    others = [(c, use) for c in _select_monster_targets(live, actor) if (use := reaching(c))]
    return min(others, key=lambda each: each[0].hp_current, default=None)


def _part_range_ft(actor: Combatant, part: _MonsterPart) -> int | None:
    action, activity = part
    if isinstance(activity, CastActivity):
        spell = _build_cast_spell_book([activity])[activity.spell.uuid]
        return _spell_reach_ft(spell, actor, touch_ft=actor.melee_reach_ft)
    if action is None:
        return _monster_attack_range_ft([activity], actor.melee_reach_ft)
    return _monster_use_range_ft(action, [activity], actor.melee_reach_ft)


# ── Monster action selection, casts and legendary actions ───────────────────


def _cast_key(action: MonsterAction, activity: CastActivity) -> str:
    """How one spell of a stat-block action is told apart: the key of its
    per-day use, and of its refusal this turn."""
    return f"{action.slug}:{activity.id}"


def _uses_left(live: _LiveCombat, current: Combatant, slug: str, key: str) -> int | None:
    """How often ``current`` can still use ``key`` of its action ``slug`` today;
    ``None`` for what isn't counted."""
    entry = live.monster_action_uses_by_entity.get(current.entity_id, {}).get(slug)
    return entry.uses_remaining.get(key) if entry is not None else None


def _monster_action_spent(live: _LiveCombat, current: Combatant, action: MonsterAction) -> bool:
    """SRD 5.2 "Recharge X-Y", used and not yet rolled back in; "N/Day", all used;
    a Legendary Action it "can't take again until the start of its next turn"."""
    entry = live.monster_action_uses_by_entity.get(current.entity_id, {}).get(action.slug)
    if entry is not None and entry.recharge_spent:
        return True
    return _uses_left(live, current, action.slug, action.slug) == 0


def _mark_monster_action_used(live: _LiveCombat, current: Combatant, action: MonsterAction) -> None:
    """Spend what ``action`` itself is limited by (``_monster_action_spent``). A
    spell's own uses are spent as it is cast (``_resolve_monster_cast``)."""
    entry = live.monster_action_uses_by_entity.get(current.entity_id, {}).get(action.slug)
    if entry is None:
        return
    if action.recharge or _ONCE_A_ROUND in action.description:
        entry.recharge_spent = True
    if action.slug in entry.uses_remaining:
        entry.uses_remaining[action.slug] = max(0, entry.uses_remaining[action.slug] - 1)


def _select_monster_targets(live: _LiveCombat, current: Combatant) -> list[Combatant]:
    """Target pool for ``current``'s attack/legendary action: every living
    enemy of ``current`` — the party's members and the summons they own
    (C21: "The creature is an ally to you and your allies") — minus a
    knocked-out creature and a
    charmer (SRD 5.2 Charmed — "You can't attack the charmer"). Extracted
    from the main-turn targeting block so a legendary action can share it
    byte-for-byte.
    """
    enemies = [
        c
        for c in live.initiative
        if _is_enemy(live, current.entity_id, c.entity_id)
        and c.is_alive
        and c.hp_current > 0
        # SRD 5.2 Knocking Out a Creature: out of the fight until it wakes.
        and c.entity_id not in live.knocked_out_ids
    ]
    charmer_id = _condition_source_entity(live, current, "charmed")
    if charmer_id is not None:
        enemies = [c for c in enemies if c.entity_id != charmer_id]
    return enemies


def _lowest_hp_target(enemies: list[Combatant]) -> Combatant | None:
    """SRD 5.2 monster gambit targeting — lowest current HP among ``enemies``,
    or ``None`` when the list is empty."""
    return min(enemies, key=lambda c: c.hp_current) if enemies else None


def _validated_monster_target(
    live: _LiveCombat, actor: Combatant, target_id: str | None
) -> Combatant | None:
    """The creature a host named for ``actor``'s attack or cast, or ``None``
    when it named none. Legal means in ``actor``'s own target pool
    (``_select_monster_targets``); a summon's turn never takes one (SRD 5.2
    Summon Dragon: uncommanded, "it takes the Dodge action"). Callers run
    this before anything is rolled or emitted, so a refusal spends nothing.
    """
    if target_id is None:
        return None
    if actor.entity_id not in live.summons:
        for c in _select_monster_targets(live, actor):
            if c.entity_id == target_id:
                return c
    raise IntentRejectedError(
        "target_invalid", f"target_id={target_id!r} is not a legal target for {actor.entity_id!r}"
    )


def _scratch_context_args() -> dict[str, Any]:
    """The stream and emitter of a context built only to ask whether an act can
    be evaluated: neither the combat's dice nor its events."""
    return {
        "rng": random.Random(0),  # nosec B311 - never the combat's stream
        "event_emitter": lambda _event: None,
    }


def _formula_error(
    build: Callable[[], ActivityResolutionContext],
    activities: Sequence[Any],
    weapon: Weapon | None = None,
) -> ValueError | None:
    """The error an act would raise: from projecting its context (``build``, a
    malformed bonus an effect carries) or from its own formulas."""
    try:
        ctx = build()
    except ValueError as exc:
        return exc
    return unresolvable_formula(activities, ctx, weapon=weapon)


def _refuse_act(
    live: _LiveCombat,
    actor: Combatant,
    action_slug: str,
    error: ValueError,
    spell: Spell | None = None,
) -> None:
    """Report that ``actor``'s own act can't be evaluated, before anything is
    spent on it, once a fight. The reasons are those of a submitted intent
    (``_unresolvable_formula_failure``)."""
    spell_id = spell.slug if spell is not None else ""
    if any(
        isinstance(event, CastFailed)
        and (event.actor_id, event.action_slug, event.spell_id)
        == (actor.entity_id, action_slug, spell_id)
        for event in live.event_log
    ):
        return
    _LOGGER.warning(
        "activity_formula_unresolvable actor=%s action=%s spell=%s error=%s",
        actor.entity_id,
        action_slug,
        spell.slug if spell is not None else None,
        error,
    )
    no_ability = spell is not None and isinstance(error, MissingSpellcastingAbilityError)
    _emit(
        live,
        CastFailed(
            actor_id=actor.entity_id,
            spell_id=spell_id,
            reason="no_spellcasting" if no_ability else "unsupported_activity",
            action_slug=action_slug,
        ),
    )


def _monster_act_refused(
    live: _LiveCombat,
    actor: Combatant,
    target: Combatant,
    action_slug: str,
    activities: Sequence[Any],
    *,
    is_opportunity_attack: bool = False,
) -> bool:
    """Whether the engine can't evaluate ``actor``'s stat-block act, reported if
    so (``_refuse_act``). An act that places an area is asked against every
    creature in the combat: whom it catches isn't settled yet."""
    area = _monster_area(activities)
    targets = [target] if area is None else [c for c in live.initiative if c.is_alive]
    error = _formula_error(
        lambda: _monster_attack_context(
            live,
            actor,
            targets,
            _build_hydration_payload(live, caster=actor),
            is_opportunity_attack=is_opportunity_attack,
            **_scratch_context_args(),
        ),
        activities,
    )
    if error is not None:
        _refuse_act(live, actor, action_slug, error)
    return error is not None


@dataclass(frozen=True)
class _MonsterPlan:
    """What a monster does with its turn's action (``_plan_monster_act``)."""

    parts: list[_MonsterPart]
    #: How near it must be to its target, or ``None`` when that doesn't matter.
    reach_ft: int | None
    #: How near it would rather be, for an act worth more than this one.
    rather_ft: int | None = None
    #: Whether it does the target any harm (``Act.gains``).
    gains: bool = True


#: When a monster would act on a target: from where it stands; this turn, after a walk
#: without a Dash if it needs one; on a later turn, once it has walked there; or once
#: the enemies who bar every way are gone.
_When = Literal["here", "this_turn", "later", "past_enemies"]


_Cast = tuple[CastActivity, Spell] | tuple[None, None]


@dataclass(frozen=True)
class _FromHere:
    """What is the same whichever enemy a creature means, found once as it weighs them
    from where it stands."""

    #: Where it would place each of its areas, by what places it.
    aims: dict[str, AreaAim | None] = field(default_factory=dict)
    #: What it can cast through each of its actions (``_castable``).
    casts: dict[str, list[_Cast]] = field(default_factory=dict)
    #: Everybody's modifiers (``_build_hydration_payload``). To weigh an act changes none.
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class _Options:
    """What a creature could do to one target with its action, near or far."""

    uses: Sequence[Use] = ()
    multiattack: Multiattack | None = None
    #: What an act is measured in (``monster_choice.turn_damage``).
    unit: float = 1.0
    #: The attack of a creature without a stat block.
    swing: AttackActivity | None = None


def _options_against(
    live: _LiveCombat, current: Combatant, target: Combatant, from_here: _FromHere
) -> _Options:
    slug = live.monster_slug_by_entity.get(current.entity_id)
    if slug is None:
        # Legacy-fixture fallback — see _synthesize_attack_from_legacy_fields.
        swing = _synthesize_attack_from_legacy_fields(current)
        if swing is None or _monster_act_refused(live, current, target, swing.id, [swing]):
            return _Options()
        return _Options(swing=swing)
    monster = get_lib_loader().get_monster(slug)
    if monster is None:
        # Slug absent from the lib — no action this turn. Loud, never
        # silent; the turn still advances through the pass shape.
        _LOGGER.warning("monster_unresolved slug=%s", slug)
        return _Options()
    uses = _measure_uses(
        live, current, target, monster.actions, MonsterActionKind.ACTION, from_here
    )
    multiattack = _multiattack_of(monster)
    return _Options(uses, multiattack, turn_damage(uses, multiattack))


def _plan_monster_act(
    live: _LiveCombat, current: Combatant, target: Combatant, options: _Options, when: _When
) -> _MonsterPlan | None:
    """The act ``current`` takes against ``target``: the best of its ``options``
    (``monster_choice``) that it can use ``when`` asked, or ``None``.

    A creature with the ``RANGED`` profile doesn't walk when it can act from here."""

    @functools.cache
    def in_time(reach_ft: int | None) -> bool:
        if reach_ft is None or _reaches(live, current, target, reach_ft):
            return True
        if when == "here":
            return False
        if when == "this_turn":
            return _walks_into_reach(live, current, target, reach_ft)
        return _has_a_way(
            live,
            current.entity_id,
            target.entity_id,
            reach_ft,
            past_enemies=when == "past_enemies",
        )

    if options.swing is not None:
        reach_ft = _monster_attack_range_ft([options.swing], current.melee_reach_ft)
        return _MonsterPlan([(None, options.swing)], reach_ft) if in_time(reach_ft) else None
    stays = when == "this_turn" and current.behavior_profile == "RANGED"
    act = _best_option(options, _in_reach) if stays else None
    if act is None or not act.gains:
        act = _best_option(options, lambda use: in_time(use.reach_ft))
    if act is None:
        return None
    _LOGGER.debug(
        "monster_act monster=%s when=%s act=%s uses=%s",
        current.entity_id,
        when,
        [use.action.slug for use in act.uses],
        options.uses,
    )
    rather_ft = None
    if when in ("here", "this_turn") and current.behavior_profile != "RANGED":
        rather_ft = _rather_ft(live, current, target, options, act)
    return _MonsterPlan(_parts_of(act), act.reach_ft, rather_ft, gains=act.gains)


def _best_option(options: _Options, usable: Callable[[Use], bool]) -> Act | None:
    return best_act(options.uses, options.multiattack, options.unit, usable)


def _rather_ft(
    live: _LiveCombat, current: Combatant, target: Combatant, options: _Options, act: Act
) -> int | None:
    """How near ``current`` comes to ``target`` with the movement left over from
    ``act``: for an act worth more, once it has walked there."""

    @functools.cache
    def has_a_way(reach_ft: int | None) -> bool:
        return _has_a_way(live, current.entity_id, target.entity_id, reach_ft)

    best = _best_option(options, lambda use: True)
    if best is None or best.worth <= act.worth:
        return None
    best = _best_option(options, lambda use: has_a_way(use.reach_ft))
    return best.reach_ft if best is not None and best.worth > act.worth else None


def _choose_monster_act(
    live: _LiveCombat,
    current: Combatant,
    enemies: Sequence[Combatant],
    whens: Sequence[_When] = ("this_turn", "later", "past_enemies"),
) -> tuple[Combatant | None, _MonsterPlan | None]:
    """The target of ``current``'s turn and its act. Monster AI, DM-adjudicated:

    1. of the enemies it can harm this turn, the one with the fewest Hit Points. An
       enemy it can harm now comes before a weaker one it can't: who stands in the only
       door, holds it in a Grapple or is simply nearer is fought;
    2. else the one with the fewest Hit Points that it can walk to in time;
    3. else the one whom only other enemies' spaces keep it from.

    ``enemies`` is the one creature a host named, or its whole pool
    (``_select_monster_targets``)."""
    foes = sorted(enemies, key=lambda c: c.hp_current)
    from_here = _FromHere()
    options: dict[str, _Options] = {}
    for when in whens:
        useless = None
        for foe in foes:
            if foe.entity_id not in options:
                options[foe.entity_id] = _options_against(live, current, foe, from_here)
            plan = _plan_monster_act(live, current, foe, options[foe.entity_id], when)
            if plan is not None and plan.gains:
                return foe, plan
            if plan is not None and useless is None:
                useless = foe, plan
        if useless is not None:
            return useless
    return (foes[0] if foes else None), None


def _parts_of(act: Act) -> list[_MonsterPart]:
    return [(use.action, activity) for use in act.uses for activity in use.activities]


def _walks_into_reach(
    live: _LiveCombat, current: Combatant, target: Combatant, range_ft: int
) -> bool:
    """Whether ``current`` gets within ``range_ft`` of ``target`` this turn without
    a Dash."""
    here, target_zone = (live.actor_zone.get(c.entity_id) for c in (current, target))
    if here is None or target_zone is None:
        return True
    # No step brings it nearer by more than it costs, so most enemies on a large map
    # need no look at the ways there.
    if not live.topology.within_range(here, target_zone, range_ft + current.movement_remaining):
        return False
    barred, slow = _spaces_in_the_way(live, current.entity_id)
    occupied = _occupied_cells(live, exclude=(current.entity_id,))
    return any(
        cell not in occupied and _in_range_with_los(live.topology, cell, target_zone, range_ft)
        for cell in live.topology.reachable_cells(
            here, current.movement_remaining, avoid=barred, slow=slow
        )
    )


def _measure_uses(
    live: _LiveCombat,
    actor: Combatant,
    target: Combatant,
    actions: Sequence[MonsterAction],
    kind: MonsterActionKind,
    from_here: _FromHere,
) -> list[Use]:
    """What ``actor`` could do now with ``actions``, measured for
    ``monster_choice``: each action that attacks, forces a save or deals damage,
    and each harmful spell of a spellcasting one, that isn't spent and whose area
    affects an enemy from where it stands (``_monster_aim``).

    ``kind`` is the kind it takes one of; the others are there for a Multiattack
    that uses them. What the engine can't evaluate is left out and reported once a
    fight (``_refuse_act``)."""
    if not from_here.payload:
        from_here.payload.update(_build_hydration_payload(live, caster=actor))
    payload = from_here.payload
    in_close_combat = _hostile_adjacent_to_attacker(live, actor)

    swings: dict[tuple[str, ...], ActivityResolutionContext] = {}

    def context(
        caught: list[Combatant], cast: CastActivity | None, spell: Spell | None
    ) -> ActivityResolutionContext:
        if cast is not None and spell is not None:
            return _monster_cast_context(
                live, actor, caught, cast, spell, payload, **_scratch_context_args()
            )
        ids = tuple(c.entity_id for c in caught)
        if ids not in swings:
            swings[ids] = _monster_attack_context(
                live, actor, caught, payload, **_scratch_context_args()
            )
        return swings[ids]

    def measure(
        action: MonsterAction, cast: CastActivity | None, spell: Spell | None
    ) -> Use | None:
        if spell is not None and cast is not None:
            activities = cast_activities(spell)
            reach = _spell_reach_ft(spell, actor, touch_ft=actor.melee_reach_ft)
            area = _monster_area(spell.activities, spell)
        else:
            activities = resolved_activities(action)
            reach = _monster_use_range_ft(action, activities, actor.melee_reach_ft)
            area = _monster_area(action.activities)
        caught, allies = [target], 0
        if area is not None:
            placed_by = _cast_key(action, cast) if cast is not None else action.slug
            if placed_by not in from_here.aims:
                feet = _range_ft((spell or area[0]).range)
                from_here.aims[placed_by] = _monster_aim(live, actor, *area, feet)
            aim = from_here.aims[placed_by]
            if aim is None:
                return None
            # Who is down can be caught, but isn't a reason to use it.
            hit = [
                c
                for c in live.initiative
                if c.entity_id in aim.selection.affected_ids and c.hp_current > 0
            ]
            caught = [c for c in hit if _is_enemy(live, actor.entity_id, c.entity_id)]
            if not caught:
                return None
            allies, reach = len(hit) - len(caught), None
        try:
            ctx = context(caught, cast, spell)
            damage = _volley(actor, cast, spell) * sum(
                average_damage(activity, ctx) * chance(activity, close_combat=in_close_combat)
                for activity in activities
            )
        except ValueError as error:
            _refuse_act(live, actor, action.slug, error, spell)
            return None
        effects = (
            _spell_effects(live, caught, activities, spell, close_combat=in_close_combat)
            if spell is not None
            else _action_effects(live, actor, caught, action, close_combat=in_close_combat)
        )
        limited = action.recharge is not None or action.uses_per_day is not None
        if cast is not None:
            limited = limited or cast.uses.max.strip().isdigit()
        applies = _may_be_used_on(live, actor, target, action)
        # An ally caught costs what an enemy caught is worth.
        net = len(caught) - allies if applies else 0
        return Use(
            action=action,
            activities=[cast] if cast is not None else activities,
            spell=spell,
            damage=damage * net,
            effects={name: turns * net / len(caught) for name, turns in effects.items()},
            limited=limited,
            alone=applies
            and action.kind == kind
            # Damage without a roll is part of something else (the Remorhaz's Heat
            # Aura), unless a Multiattack uses it.
            and (spell is not None or any(not isinstance(a, DamageActivity) for a in activities)),
            reach_ft=reach,
            in_reach=reach is None or _reaches(live, actor, target, reach),
            on_target=any(c.entity_id == target.entity_id for c in caught),
        )

    def casts(action: MonsterAction) -> list[_Cast]:
        if action.slug not in from_here.casts:
            from_here.casts[action.slug] = _castable(live, actor, action)
        return from_here.casts[action.slug]

    measured = [
        measure(action, cast, spell)
        for action in actions
        if not _monster_action_spent(live, actor, action) and _UNDERWATER not in action.description
        for cast, spell in casts(action)
    ]
    return [use for use in measured if use is not None]


def _monster_use_range_ft(
    action: MonsterAction, activities: Sequence[Any], melee_reach_ft: int
) -> int | None:
    """How near an action that aims at one creature needs it: what its attack or save
    says ("one creature the aboleth can see within 30 feet"), and its reach for one
    that says no distance ("one creature in the swarm's space"). ``None`` for one on a
    creature it already holds: the grapple says how near that is."""
    reach = _monster_attack_range_ft(activities, melee_reach_ft)
    if reach is not None:
        return reach
    for activity in activities:
        within = _range_ft(activity.range) or _range_ft(
            RangeBlock(value=activity.target.template.size, units="ft")
        )
        if within is not None:
            return within
    held = action.only_against is not None and action.only_against.from_it
    return None if held else melee_reach_ft


def _volley(actor: Combatant, cast: CastActivity | None, spell: Spell | None) -> int:
    """How often a spell's attack is made (Scorching Ray); 1 for anything else."""
    if cast is None or spell is None:
        return 1
    level = _monster_cast_level(cast, spell)
    return attack_count(spell, cast_level=level, caster_level=actor.character_level) or 1


def _reaches(live: _LiveCombat, actor: Combatant, target: Combatant, range_ft: int) -> bool:
    here, there = live.actor_zone.get(actor.entity_id), live.actor_zone.get(target.entity_id)
    if here is None or there is None:
        return True
    return _in_range_with_los(live.topology, here, there, range_ft)


def _castable(live: _LiveCombat, actor: Combatant, action: MonsterAction) -> list[_Cast]:
    """The spells ``actor`` can harm an enemy with through ``action`` now: with a use
    left, cast in a turn, and not one that would end its Concentration on another.
    ``(None, None)`` for an action that is no spellcasting."""
    if not is_spellcasting(action):
        return [(None, None)] if is_offensive(action.activities) else []
    found: list[_Cast] = []
    for activity in action.activities:
        if not isinstance(activity, CastActivity):  # pragma: no cover - is_spellcasting
            continue
        if _uses_left(live, actor, action.slug, _cast_key(action, activity)) == 0:
            continue
        spell = _build_cast_spell_book([activity]).get(activity.spell.uuid)
        if spell is None:
            _LOGGER.warning("cast_spell_unresolved uuid=%s", activity.spell.uuid)
            continue
        concentrating = spell.concentration and live.concentration_chain.get(actor.entity_id)
        if (
            spell.casting_time.unit in ("action", "bonus")
            and is_offensive(cast_activities(spell))
            and not concentrating
        ):
            found.append((activity, spell))
    return found


def _action_effects(
    live: _LiveCombat,
    actor: Combatant,
    targets: Sequence[Combatant],
    action: MonsterAction,
    *,
    close_combat: bool,
) -> dict[str, float]:
    """What ``action`` does to ``targets`` beyond its damage (``MonsterAction.
    outcome``), in turns, by condition: to those that lack it and can have it. Its
    text, which the host applies, counts for whom it hasn't been handed over yet."""
    outcome = action.outcome
    if outcome is None:
        return {}
    primary = next((a for a in action.activities if a.kind in ("attack", "save")), None)
    if primary is None:
        hits = 1.0
    elif isinstance(primary, SaveActivity):
        hits = SAVE_FAILS
    else:
        hits = chance(primary, close_combat=close_combat)
        if outcome.save is not None:
            hits *= SAVE_FAILS
    subjects = [t for t in targets if outcome.save is None or _is_subject(t, outcome.save)]
    effects: dict[str, float] = {}
    for given in outcome.conditions:
        statuses = [given.condition, *given.with_it]
        gain = sum(
            condition_turns(_lacking(target, statuses))
            for target in subjects
            if given.max_size is None
            or _SIZES.index(_size_of(live, target)) <= _SIZES.index(given.max_size)
        )
        if gain:
            effects[given.condition] = hits * gain
    if outcome.text and not outcome.conditions:
        had = {
            target_id
            for event in live.event_log
            if isinstance(event, ActionOutcomeText)
            and (event.actor_id, event.action_slug) == (actor.entity_id, action.slug)
            for target_id in event.target_ids
        }
        named = condition_turns(_conditions_at_stake(action)) or OTHER_EFFECT_TURNS
        gain = named * sum(target.entity_id not in had for target in subjects)
        if gain:
            effects[action.slug] = hits * gain
    return effects


def _spell_effects(
    live: _LiveCombat,
    targets: Sequence[Combatant],
    activities: Sequence[Any],
    spell: Spell,
    *,
    close_combat: bool,
) -> dict[str, float]:
    """``_action_effects`` for a spell: the conditions of the effects it puts on a
    target, and an effect without one that the target doesn't have from it."""
    by_id = {effect.id: effect for effect in spell.passive_effects}
    effects: dict[str, float] = {}
    for activity in activities:
        hits = (
            SAVE_FAILS
            if isinstance(activity, SaveActivity)
            else chance(activity, close_combat=close_combat)
        )
        for ref in getattr(activity, "effects", ()):
            effect = by_id.get(ref.id)
            if effect is None:
                continue
            statuses = [str(status) for status in effect.statuses]
            gain = sum(
                condition_turns(_lacking(target, statuses)) if statuses else OTHER_EFFECT_TURNS
                for target in targets
                if (statuses or effect.changes)
                and not any(
                    e.source is not None and e.source.id == spell.slug
                    for e in live.active_effects.get(target.entity_id, [])
                )
            )
            if gain:
                name = statuses[0] if statuses else spell.slug
                effects[name] = max(effects.get(name, 0.0), hits * gain)
    return effects


def _lacking(target: Combatant, statuses: Sequence[str]) -> list[str]:
    has = _condition_names(target)
    return [
        status
        for status in statuses
        if status in CONDITION_TURNS
        and not is_condition_active(Condition(status), has)
        and not is_condition_immune(target, status, imposed=statuses)
    ]


def _on_hit_extra_damage(
    live: _LiveCombat, attacker_id: str
) -> dict[str, tuple[DamagePartBlock, ...]]:
    """Per creature ``attacker_id`` has Hunter's Mark or Hex on, the damage each
    of its attack rolls that hit adds (``spellcasting.on_hit_extra_damage``).
    Read from the live effects, so it follows a moved mark and ends with the
    spell; Hex lands several effects and still adds its damage once."""
    extra: dict[str, tuple[DamagePartBlock, ...]] = {}
    for target_id, effects in live.active_effects.items():
        slugs = {
            effect.source.id: None
            for effect in effects
            if effect.source is not None
            and effect.source.kind == "spell"
            and effect.origin.split(":", 2)[2:] == [attacker_id]
        }
        spells = [get_lib_loader().get_spell(slug) for slug in slugs]
        parts = tuple(p for spell in spells if spell for p in on_hit_extra_damage(spell))
        if parts:
            extra[target_id] = parts
    return extra


def _monster_context_kwargs(
    live: _LiveCombat,
    current: Combatant,
    target_list: list[Combatant],
    payload: dict[str, Any],
    *,
    origin_cell: str | None = None,
) -> dict[str, Any]:
    """The ``build_activity_context`` keyword block shared by every monster
    resolution path (the mundane attack site; the stat-block
    spellcast path) — every argument that depends only on the caster + its
    target list + the per-entity hydration ``payload`` the caller already
    computed, never on the specific activity/spell being resolved (those
    stay per-call: ``slot_level``, ``base_spell_level``,
    ``spellcasting_ability``, ``concentration``, ``source_passive_effects``,
    ``spell_book``). Extracted from the historical single monster attack
    site so a second monster resolution branch can share it byte-for-byte
    rather than re-deriving it (and to hold ``advance_monster_turn`` under
    the McCabe ceiling). ``origin_cell`` is an area's point of origin, which
    cover is measured from (``_target_cover_map``).
    """
    target_unseen, attacker_unseen_by = _target_visibility_maps(live, current, target_list)
    attacker_invisibility_pierced_by, target_invisibility_pierced = _invisibility_pierced_maps(
        live, current, target_list
    )
    return {
        "on_hit_extra_damage": _on_hit_extra_damage(live, current.entity_id),
        "passive_damage_modifiers": payload["passive_damage_modifiers"],
        "save_modifiers": payload["save_modifiers"],
        "check_modifiers": payload["check_modifiers"],
        "d20_test_penalty": payload["d20_test_penalty"],
        "target_cover": _target_cover_map(
            live, current.entity_id, target_list, origin_cell=origin_cell
        ),
        "target_distance_ft": _target_distance_map(live, current.entity_id, target_list),
        # SRD 5.2 §Actions in Combat — Dodge: a dodging target imposes
        # disadvantage only while it can also see THIS attacker (C16b's
        # "can see the attacker" conjunct).
        "target_dodging": {
            t.entity_id: _dodge_benefit_active(live, t) and _combatant_can_see(live, t, current)
            for t in target_list
        },
        # SRD 5.2 §Actions in Combat — Help: a monster attacker
        # can be granted Help by one of ITS OWN allies (another monster).
        "target_help_advantage": _target_help_advantage_map(live, current.entity_id, target_list),
        "attacker_grappler_id": _condition_source_entity(live, current, "grappled"),
        "target_unseen": target_unseen,
        "attacker_unseen_by": attacker_unseen_by,
        "attacker_invisibility_pierced_by": attacker_invisibility_pierced_by,
        "target_invisibility_pierced": target_invisibility_pierced,
        # SRD 5.2 Frightened line-of-sight gate (C16b): PRE-RESOLVED
        # attacker-own-perception flag.
        "attacker_fear_source_in_sight": _fear_source_in_sight(live, current),
        # SRD 5.2 "Ranged Attacks in Close Combat": per-attacker
        # flag for the shared attack.py penalty gate.
        "attacker_ranged_in_melee": _hostile_adjacent_to_attacker(live, current),
        # SRD 5.2 §Weapon Mastery — Vex / Sap: a monster attack
        # never PRODUCES a proc itself (no ``Weapon``), but it can be a
        # vex-grant target or sap-mark holder from a prior PC weapon hit.
        "attacker_vex_advantage": _attacker_vex_advantage_map(live, current.entity_id, target_list),
        "attacker_sapped": current.entity_id in live.sap_marks,
        # C18 §Monster action economy — Legendary Resistance sidecars:
        # a monster's own attack/cast/legendary-action resolution
        # can roll a save against IT (e.g. a Counterspell-style effect, or
        # this same monster as the target of another monster's save-kind
        # activity) just as readily as the PC path can.
        "legendary_resistance_armed": payload["legendary_resistance_armed"],
        "legendary_resistances_remaining_by_entity": payload[
            "legendary_resistances_remaining_by_entity"
        ],
        # C18 §Monster action economy — Pack Tactics / Sunlight Sensitivity:
        # a monster attack/cast is the only path either trait's
        # bearer resolves through today, so both sidecars are projected
        # here rather than at the PC-only sneak-attack call site.
        "pack_tactics_ally_adjacent": _pack_tactics_map(live, current, target_list),
        "attacker_in_sunlight": live.scene_sunlight,
        # C18 §Monster action economy — Undead Fortitude is a
        # TARGET-side trait (a monster attacker can just as easily be
        # SWINGING AT a zombie ally as fielding one), so this handshake
        # dict is threaded at every ``build_activity_context`` call site,
        # not just the monster-attacker ones. See ``_LiveCombat.
        # undead_fortitude_holds`` / the ``ActivityResolutionContext``
        # field docstring for the full contract — this MUST be the live
        # object itself, never a copy.
        "undead_fortitude_holds": live.undead_fortitude_holds,
        # C21: a transformed monster's turn rolls at its form's real
        # scores and Proficiency Bonus. A template monster's own actions take
        # its stat block's instead (``_monster_attack_context``); its spells
        # keep the spellcasting model (``build_context._casts_from_stat_block``).
        "stat_block_magnitudes": _stat_block_magnitudes_of(live, current),
        # A summon stat block seated with no summoner (an Animated Object
        # fought as a foe) reads the level its spell prints it at.
        "summon_roll_data": UNSUMMONED_ROLL_DATA.get(
            _current_stat_block_slug(live, current.entity_id) or ""
        ),
    }


def _monster_attack_context(
    live: _LiveCombat,
    actor: Combatant,
    target_list: list[Combatant],
    payload: dict[str, Any],
    *,
    rng: random.Random,
    event_emitter: Callable[[CombatEvent], None],
    is_opportunity_attack: bool = False,
    cover_origin: str | None = None,
) -> ActivityResolutionContext:
    """The context a stat-block action's activities resolve in.

    A creature with a stat block rolls with that block's numbers
    (``_own_attack_magnitudes_of``). Without one, the uniform magnitudes (save
    DC = 8 + attack_bonus, mod = attack_bonus) are reproduced by
    ``build_activity_context``'s ``entity_type == "Monster"`` branch.
    No per-call slot/spell parameters apply to a mundane monster attack. SRD
    5.2 §Weapon Proficiency — "A monster is proficient with any weapon in its
    stat block": left on the default (True) — a monster's
    ``Combatant.weapon_proficiencies`` is never explicitly set (the unset
    sentinel), so it would resolve to True via ``_is_proficient_with_weapon``
    anyway; the SRD rule makes the gate a no-op for every monster."""
    return build_activity_context(
        actor,
        target_list,
        rng=rng,
        event_emitter=event_emitter,
        slot_level=None,
        base_spell_level=None,
        spellcasting_ability=None,
        concentration=False,
        source_passive_effects=[],
        # Monster/reaction paths don't delegate casts yet — PC-path
        # delegation lives in _build_cast_spell_book; extending it here
        # is a recorded follow-up.
        spell_book={},
        is_opportunity_attack=is_opportunity_attack,
        **(
            _monster_context_kwargs(live, actor, target_list, payload, origin_cell=cover_origin)
            | {"stat_block_magnitudes": _own_attack_magnitudes_of(live, actor)}
        ),
    )


def _monster_cast_level(activity: CastActivity, spell: Spell) -> int:
    """The level a stat block casts ``spell`` at: its own printed one
    (``activity.spell.level``, the mage's Fireball at level 4), else the
    spell's."""
    return activity.spell.level if activity.spell.level is not None else spell.level


def _monster_cast_context(
    live: _LiveCombat,
    current: Combatant,
    target_list: list[Combatant],
    activity: CastActivity,
    spell: Spell,
    payload: dict[str, Any],
    *,
    rng: random.Random,
    event_emitter: Callable[[CombatEvent], None],
    cover_origin: str | None = None,
) -> ActivityResolutionContext:
    """The context a stat-block spellcast's activities resolve in
    (``_resolve_monster_cast``)."""
    return build_activity_context(
        current,
        target_list,
        rng=rng,
        event_emitter=event_emitter,
        slot_level=_monster_cast_level(activity, spell),
        base_spell_level=spell.level,
        spellcasting_ability=activity.spell.ability or current.spellcasting_ability,
        concentration=spell.concentration,
        source_passive_effects=list(spell.passive_effects),
        effect_source=EffectSource(kind="spell", id=spell.slug, name=spell.name),
        spell_book=_build_cast_spell_book(spell.activities),
        **_monster_context_kwargs(live, current, target_list, payload, origin_cell=cover_origin),
    )


#: SRD 5.2 Couatl, Spellcasting: "requiring no spell components". Counterspell
#: answers "a spell with Verbal, Somatic, or Material components".
_NO_COMPONENTS: Final = "requiring no spell components"


def _resolve_monster_cast(
    live: _LiveCombat,
    current: Combatant,
    chosen_target: Combatant,
    action: MonsterAction,
    activity: CastActivity,
    spell: Spell,
) -> None:
    """Resolve a stat-block spellcast (SRD 5.2 §Spellcasting)
    chosen by ``_plan_monster_act``.

    Mirrors the PC on-turn ``cast_spell`` path structurally — the same
    ``build_activity_context`` + ``resolve_activity`` loop over
    ``spell.activities``, the same ``_emit_spell_cast`` metadata event — but
    against the monster's OWN stat block instead of a slot pool:
    ``spell_slots_by_entity`` (PC-only) is never touched here. ``slot_level``
    is the stat block's own PRINTED cast level (``activity.spell.level``,
    e.g. the mage's Fireball at level 4) when set, else the spell's own
    base ``level`` — the same "wrapper override, else the referenced
    spell's own level" split ``resolve_cast`` (``activities/cast.py``) uses
    for an item wrapper. Spellcasting ability precedence:
    ``activity.spell.ability`` when the stat-block entry forces one
    (Foundry's "" sentinel means "use the caster's own"), else the
    monster's own ``Combatant.spellcasting_ability`` (hydrated from
    ``Monster.spellcasting_ability`` in ``_build_foe_combatants``).

    A spell that places an area resolves against the creatures its best aim
    affects (``_monster_aim``; the aim's point of origin is where cover is
    measured from), reported in an ``AreaTargeted`` whose ``source_id`` is
    the spell's slug; any other spell resolves against ``chosen_target``, within
    whose range the caster is by now (``Use.reach_ft``).
    """
    # SRD §Innate/Prepared Spellcasting "N/Day" — spend the chosen
    # activity's per-day use, countered or not: SRD 5.2 Counterspell spares a
    # spell slot alone. A ``None`` lookup (no tracked entry — an at-will spell)
    # is a no-op.
    entry = live.monster_action_uses_by_entity.get(current.entity_id, {}).get(action.slug)
    key = _cast_key(action, activity)
    if entry is not None and key in entry.uses_remaining:
        entry.uses_remaining[key] = max(0, entry.uses_remaining[key] - 1)
    if _NO_COMPONENTS not in action.description and _counterspelled(live, current, spell.slug):
        return
    target_list = [chosen_target]
    cover_origin: str | None = None
    shielded = (
        _drain_targeted_reactions(
            live,
            trigger="targeted_by_magic_missile",
            triggering_actor_id=current.entity_id,
            targets=target_list,
        )
        if spell.slug == "magic-missile"
        else set()
    )
    payload = _build_hydration_payload(live, caster=current)
    _apply_magic_missile_shield_carveout(payload, shielded)
    pre_event_count = len(live.event_log)
    _emit_spell_cast(live, current.entity_id, spell, _monster_cast_level(activity, spell))
    area = _monster_area(spell.activities, spell)
    aim = None if area is None else _monster_aim(live, current, *area, _range_ft(spell.range))
    if area is not None and aim is not None:
        target_list = _place_monster_area(live, current, spell.slug, area[1], aim)
        cover_origin = aim.origin
    rays = attack_count(
        spell,
        cast_level=_monster_cast_level(activity, spell),
        caster_level=current.character_level,
    )
    target_list = target_list * (rays or 1)
    actx = _monster_cast_context(
        live,
        current,
        target_list,
        activity,
        spell,
        payload,
        rng=live.rng,
        event_emitter=_resolution_emitter(live, current),
        cover_origin=cover_origin,
    )
    actx = replace(actx, hit_reaction=_shield_reaction(live, current))
    for child_activity in cast_activities(spell):
        resolve_activity(child_activity, actx)

    # SRD 5.2 §Actions in Combat — Help; §Weapon Mastery — Vex / Sap: a
    # monster cast whose resolved spell includes an ``AttackActivity``
    # (e.g. Scorching Ray, reached via a Fiery Rays legendary
    # action) is an attack roll like any other — a Help/Vex grant folded
    # into it above must be consumed here too, or it leaks into a later,
    # unrelated roll. A save-only spell (Fireball, Cone of Cold, ...) never
    # calls this: the shared helper's pop functions only remove a grant
    # when an ``AttackRolled`` actually fired, but gating on the activity
    # SHAPE here (rather than relying on that) keeps a save-only cast from
    # even attempting the lookup. No mastery-proc fold either way — a
    # monster cast has no ``Weapon``.
    if any(isinstance(a, AttackActivity) for a in spell.activities):
        _consume_attack_roll_grants(live, current, target_list, pre_event_count)

    # The PC path's fold; ``concentration_max_rounds`` stays on the default
    # here — the same recorded follow-up as the mundane monster-attack site.
    _fold_resolution_outcome(live, current, spell=spell, actx=actx, pre_event_count=pre_event_count)
    _sync_legendary_resistance(live, pre_event_count)


def _eligible_legendary_actor(live: _LiveCombat, actor_id: str | None) -> Combatant:
    """SRD 5.2 §Legendary Actions — which encounter member (if any) may
    spend a legendary action right now.

    A candidate qualifies when: it is an encounter member with a
    legendary-action pool (``legendary_actions_max > 0``); it is alive and
    above 0 HP; it is not Incapacitated (``conditions_block_actions``); it
    has at least one use left; a turn has ended ("immediately after
    another creature's turn") and that turn was NOT the candidate's own;
    and that turn-end window hasn't already spent a legendary action
    ("only one of these actions can be taken at a time").

    ``actor_id=None`` picks the first eligible member in initiative order;
    an explicit ``actor_id`` picks that member or nothing. Either way,
    raises ``IntentRejectedError("no_legendary_action", ...)`` when the
    result is empty.
    """
    if live.last_ended_turn is None:
        raise IntentRejectedError("no_legendary_action", "no turn has ended yet")
    ended_round, ended_actor_id = live.last_ended_turn

    def qualifies(monster: Combatant) -> bool:
        if monster.entity_id not in live.encounter_ids:
            return False
        if monster.legendary_actions_max <= 0:
            return False
        if not monster.is_alive or monster.hp_current <= 0:
            return False
        if conditions_block_actions(_condition_names(monster)):
            return False
        if monster.legendary_actions_remaining < 1:
            return False
        if ended_actor_id == monster.entity_id:
            return False
        return (ended_round, ended_actor_id, monster.entity_id) not in live.legendary_windows_used

    if actor_id is not None:
        candidate = next((c for c in live.initiative if c.entity_id == actor_id), None)
        if candidate is None or not qualifies(candidate):
            raise IntentRejectedError(
                "no_legendary_action",
                f"actor_id={actor_id!r} is not eligible for a legendary action right now",
            )
        return candidate

    for combatant in live.initiative:
        if qualifies(combatant):
            return combatant
    raise IntentRejectedError(
        "no_legendary_action", "no encounter member is eligible for a legendary action right now"
    )


def _spend_legendary_use(live: _LiveCombat, monster: Combatant, action_slug: str) -> None:
    """SRD 5.2 §Legendary Actions — "expends one use whenever it takes a
    Legendary Action": decrement the pool, close the turn-end window
    (``live.legendary_windows_used``), then emit ``LegendaryActionUsed``
    BEFORE the chosen action's own events (per ``_take_legendary_action``).
    """
    assert live.last_ended_turn is not None  # narrowed by the eligibility gate
    monster.legendary_actions_remaining -= 1
    live.legendary_windows_used.add((*live.last_ended_turn, monster.entity_id))
    _emit(
        live,
        LegendaryActionUsed(
            actor_id=monster.entity_id,
            action_slug=action_slug,
            uses_remaining=monster.legendary_actions_remaining,
        ),
    )


def _resolve_monster_attack_activities(
    live: _LiveCombat,
    actor: Combatant,
    target_list: list[Combatant],
    parts: Sequence[_MonsterPart],
    *,
    is_opportunity_attack: bool = False,
    cover_origin: str | None = None,
) -> int:
    """Resolve a monster's own attack/save ``Activity`` list against
    ``target_list``, until nobody of it is up, and return how many of ``parts``
    that took: Shield drain, ``build_activity_context`` (via
    ``_monster_context_kwargs``), the ``resolve_activity`` loop,
    Help/Vex/Sap grant consumption, mastery-proc fold, the Hide break
    clause, and concentration/effect-lifecycle writeback — the ONE
    resolution sequence shared by the mundane monster-attack branch of
    ``advance_monster_turn`` (which may close distance with a move before
    calling this, through ``_resolve_monster_parts``) and a legendary
    action's own attack/save entry
    (``_take_legendary_action``, which never moves and always resolves
    from the monster's current position — same as a stat-block spellcast,
    ``_resolve_monster_cast``) and a stat-block creature's opportunity attack
    (``is_opportunity_attack``). Extracted so a
    future hook added to one caller can't silently miss the other.
    ``cover_origin`` is an area's point of origin (``_resolve_monster_area``).
    ``parts`` pairs each activity with its stat-block action, a multiattack's
    from several; what an action does beyond its damage follows each hit and
    failed save (``_apply_action_outcome``).
    """
    # SRD §Reactions — drain the attacked PC's pending ``hit_by_attack``
    # reaction (Shield) BEFORE the sidecar projection below, so the
    # just-applied +5 AC effect folds into THIS attack's hydration
    # payload — the monster-attacker / PC-defender direction. Shield's own
    # resolution draws no dice, so the attack's d20 keeps its seed-stream
    # position. SRD 5.2 Shield answers "being hit by an attack roll": a
    # save action (a Breath Weapon) leaves it readied.
    if any(isinstance(activity, AttackActivity) for _, activity in parts):
        _drain_targeted_reactions(
            live,
            trigger="hit_by_attack",
            triggering_actor_id=actor.entity_id,
            targets=target_list,
        )
    pre_event_count = len(live.event_log)

    def context(targets: list[Combatant]) -> ActivityResolutionContext:
        # The orchestrator owns the per-entity passive sidecars; project them
        # and hand the two dicts ``build_activity_context`` needs in (it
        # stays pure — no orchestrator import, no double-compute). Mirrors the
        # PC site.
        actx = _monster_attack_context(
            live,
            actor,
            targets,
            _build_hydration_payload(live, caster=actor),
            rng=live.rng,
            event_emitter=_resolution_emitter(live, actor),
            is_opportunity_attack=is_opportunity_attack,
            cover_origin=cover_origin,
        )
        return replace(actx, hit_reaction=_shield_reaction(live, actor))

    actx = context(target_list)
    taken = 0
    for action, activity in parts:
        taken += 1
        if action is not None and not any(
            _may_be_used_on(live, actor, target, action) for target in target_list
        ):
            continue
        since = len(live.event_log)
        source = replace(
            actx,
            activity_source_id=action.slug if action else None,
            save_conditions=_conditions_at_stake(action),
            spared_failure_damage=_too_frail_for_damage(live, action, target_list),
        )
        # Monster attacks carry their damage on the AttackActivity itself,
        # not a separate Weapon (unlike the PC weapon path).
        resolve_activity(activity, source, weapon=None)
        if action is not None:
            _apply_action_outcome(live, actor, action, source, since)
        # The next attack of a Multiattack finds the target as this one left it:
        # Prone, Restrained, or no longer up.
        now = [_find_combatant(live, target.entity_id) for target in target_list]
        up = [target for target in now if target is not None and target.hp_current > 0]
        if not up and cover_origin is None:
            break
        actx = context([target for target in now if target is not None and target.is_alive])
    # SRD 5.2 §Actions in Combat — Help; §Weapon Mastery — Vex / Sap:
    # one-use pops, shared with the C18 monster-cast
    # attack-roll branch via ``_consume_attack_roll_grants``. A monster
    # attack never produces a Vex/Sap proc itself (no ``Weapon``), so
    # the fold below is a no-op here in practice — wired for symmetry /
    # future monster weapons.
    _consume_attack_roll_grants(live, actor, target_list, pre_event_count)
    _fold_mastery_procs(live, actor.entity_id, actx)
    # SRD 5.2 §Actions in Combat — Hide, break clause: mirrors the PC
    # site. A monster hidden via a prior Hide loses Invisible the
    # moment IT makes an attack roll (no monster gambit currently
    # issues a Hide intent, so this is defensive symmetry, not a
    # reachable path today).
    _break_hide(live, actor.entity_id)
    # Symmetric concentration writeback for spellcaster monsters
    # (mirrors the PC path; no-op for non-caster monsters).
    _writeback_concentration(live, actor, pre_event_count)
    # ``concentration_max_rounds`` stays on the default (None) here: the
    # monster path has no typed ``Spell`` in scope (monster stat-block
    # casts resolve straight off the monster's own activities, not a
    # fetched Spell). Monster concentration effects therefore remain
    # cascade-governed only — no timed expiry.
    _record_effect_lifecycle_links(live, actor, pre_event_count, actx=actx)
    _sync_legendary_resistance(live, pre_event_count)
    return taken


# ── What a stat-block action does beyond its damage ─────────────────────────
#
# ``MonsterAction.outcome`` is what the dataset reads out of the action's own
# text: the conditions a hit or a failed save gives with their limits, the save a
# hit forces, and the sentences no field states. The first two are resolved here;
# the last are handed to the host at that moment (``ActionOutcomeText``).

#: ``ActiveEffect.flags`` key: the effect ends when its target takes damage.
_ENDS_ON_DAMAGE_FLAG: Final = "ends_on_damage"

#: ``ActiveEffect.flags`` key: the action its creator can't use on its target.
_SPARED_FROM_FLAG: Final = "spared_from"

_SIZES: Final = tuple(CreatureSize)

#: A condition in the dataset's markup: "&amp;Reference[Charmed apply=false]".
_NAMED_CONDITION_RE: Final = re.compile(r"Reference\[(\w+)")


def _apply_action_outcome(
    live: _LiveCombat,
    actor: Combatant,
    action: MonsterAction,
    actx: ActivityResolutionContext,
    since: int,
) -> None:
    """Resolve ``action.outcome`` for the creatures the events from ``since`` on
    say it hit, that failed its save, or that it hurt without either. ``actx`` is
    the context the action itself resolved in."""
    outcome = action.outcome
    if outcome is None:
        return
    results = live.event_log[since:]
    hit = [
        event.target_id
        for event in results
        if isinstance(event, AttackRolled) and event.is_hit and event.attacker_id == actor.entity_id
    ]
    if not any(isinstance(a, (AttackActivity, SaveActivity)) for a in action.activities):
        hit = [event.target_id for event in results if isinstance(event, DamageApplied)]
    if outcome.save is not None:
        since = len(live.event_log)
        forced = next(a for a in action.activities if a.id == outcome.save.activity_id)
        for target in [_find_combatant(live, target_id) for target_id in hit]:
            if target is not None and target.is_alive and _is_subject(target, outcome.save):
                at_stake = _conditions_at_stake(action)
                resolve_activity(
                    forced, replace(actx, targets=[target], save_conditions=at_stake), weapon=None
                )
        hit = []
        results = live.event_log[since:]
    failed = {
        event.target_id: event
        for event in results
        if isinstance(event, SaveRolled) and event.cause == "activity" and not event.succeeded
    }
    left_to_host: list[str] = []
    for target_id in dict.fromkeys([*hit, *failed]):
        target = _find_combatant(live, target_id)
        if target is None or not target.is_alive:
            continue
        imposed = [
            _impose_action_condition(
                live, actor.entity_id, target_id, action, condition, save=failed.get(target_id)
            )
            for condition in outcome.conditions
        ]
        if outcome.hp_at_most is not None and target_id not in actx.spared_failure_damage:
            continue
        # The rest of a grapple's text is about the hold it didn't take.
        if any(imposed) or all(c.condition != "grappled" for c in outcome.conditions):
            left_to_host.append(target_id)
    _emit_outcome_text(live, actor.entity_id, action, left_to_host, outcome.text)


def _emit_outcome_text(
    live: _LiveCombat, actor_id: str, action: MonsterAction, target_ids: list[str], text: list[str]
) -> None:
    if target_ids and text:
        _emit(
            live,
            ActionOutcomeText(
                actor_id=actor_id, action_slug=action.slug, target_ids=target_ids, text=text
            ),
        )


def _conditions_at_stake(action: MonsterAction | None) -> frozenset[str]:
    """The conditions a save against ``action`` avoids: those its outcome gives,
    and those its text names where one save is all it asks for (the Aboleth's
    Dominate Mind; the Sphinx of Valor's Roar has three)."""
    if action is None or action.outcome is None:
        return frozenset()
    given = {c for each in action.outcome.conditions for c in (each.condition, *each.with_it)}
    if sum(isinstance(activity, SaveActivity) for activity in action.activities) == 1:
        named = _NAMED_CONDITION_RE.findall(" ".join(action.outcome.text))
        given.update(name.lower() for name in named)
    return frozenset(given)


def _too_frail_for_damage(
    live: _LiveCombat, action: MonsterAction | None, targets: Sequence[Combatant]
) -> frozenset[str]:
    """Whom a failed save against ``action`` does something else to than damage
    (``ActionOutcome.hp_at_most``)."""
    most = action.outcome.hp_at_most if action is not None and action.outcome is not None else None
    if most is None:
        return frozenset()
    now = [_find_combatant(live, target.entity_id) for target in targets]
    return frozenset(c.entity_id for c in now if c is not None and c.hp_current <= most)


def _may_be_used_on(
    live: _LiveCombat, actor: Combatant, target: Combatant, action: MonsterAction
) -> bool:
    """Whether ``target`` is in the state ``action`` asks for (SRD 5.2 Behir,
    Swallow: "one Large or smaller creature Grappled by the behir"), and not held
    by ``actor`` in a way that spares it (Giant Crocodile, Bite: "can't be targeted
    by the giant crocodile's Tail")."""
    asked = action.only_against
    now = _find_combatant(live, target.entity_id)
    if now is None:
        return True
    if any(
        effect.flags.get(_SPARED_FROM_FLAG) == action.slug
        and _origin_entity(effect.origin) == actor.entity_id
        for effect in live.active_effects.get(target.entity_id, [])
    ):
        return False
    if asked is None:
        return True
    if asked.at_zero_hp:
        return now.is_alive and now.hp_current == 0
    return any(
        is_condition_active(Condition(condition), _condition_names(now))
        and (
            not asked.from_it or actor.entity_id in _condition_source_entities(live, now, condition)
        )
        for condition in asked.has_any
    )


def _is_subject(target: Combatant, save: ActionSave) -> bool:
    """Whether a hit forces ``save`` on ``target``: SRD 5.2 Ghoul, Claw, "If the
    target is a creature that isn't an Undead or elf". A character without a
    creature type is its species' (Humanoid in SRD 5.2)."""
    species = get_lib_loader().get_species(target.species_slug) if target.species_slug else None
    creature_type = target.creature_type or (
        species.creature_type.value if species is not None else "humanoid"
    )
    if save.only_types and creature_type not in save.only_types:
        return False
    if creature_type in save.except_types:
        return False
    return (target.species_slug or "").partition("-")[0] not in save.except_species


def _size_of(live: _LiveCombat, creature: Combatant) -> CreatureSize:
    """The size of ``creature``'s current stat block, else of its species; Medium
    for one with neither."""
    slug = _current_stat_block_slug(live, creature.entity_id)
    monster = get_lib_loader().get_monster(slug) if slug else None
    if monster is not None:
        return monster.creature_size
    species = get_lib_loader().get_species(creature.species_slug) if creature.species_slug else None
    return species.size if species is not None else CreatureSize.MEDIUM


def _impose_action_condition(
    live: _LiveCombat,
    source_id: str,
    target_id: str,
    action: MonsterAction,
    given: ActionCondition,
    *,
    save: SaveRolled | None,
) -> bool:
    """Give ``target_id`` one condition of ``action``'s outcome, within the
    limits the text sets: the target's size, its immunities, how many creatures
    can be held at once. ``save`` is the one the target failed, which a repeated
    save rolls against. Whether it landed."""
    target = _find_combatant(live, target_id)
    if target is None or not target.is_alive:
        return False
    if given.max_size is not None and _SIZES.index(_size_of(live, target)) > _SIZES.index(
        given.max_size
    ):
        return False
    statuses = cast(list[ConditionType], [given.condition, *given.with_it])
    if is_condition_immune(target, given.condition, imposed=statuses):
        return False
    if given.condition == "grappled":
        return _hold(live, source_id, target, action, given, statuses)
    if given.condition == "prone":
        # Prone lasts until the creature stands up: no effect owns it.
        if is_condition_active(Condition.PRONE, _condition_names(target)):
            return False
        return _emit_condition_applied(live, target, "prone")
    flags: dict[str, Any] = {}
    if given.ends_on_damage:
        flags[_ENDS_ON_DAMAGE_FLAG] = True
    if given.lasts == "target_turn_end":
        flags["until_end_of_next_turn_of"] = target_id
    elif given.lasts == "source_turn_end":
        flags["until_end_of_next_turn_of"] = source_id
    effect = ActiveEffect(
        id=f"effect:{action.slug}:{given.condition}",
        name=action.name,
        origin=f"action:{action.slug}:{source_id}",
        target_id=target_id,
        statuses=set(statuses),
        duration=ActiveEffectDuration(rounds=given.minutes * 10 if given.minutes else None),
        flags=flags,
    )
    identity = (target_id, effect.id, effect.origin)
    # Again from the same creature: it starts over.
    live.active_effects[target_id] = [
        e
        for e in live.active_effects.get(target_id, [])
        if (e.id, e.origin) != (effect.id, effect.origin)
    ]
    _emit(live, EffectApplied(effect=effect))
    for condition in statuses:
        if not is_condition_immune(target, condition, imposed=statuses):
            _emit(live, ConditionApplied(target_id=target_id, condition=condition))
    if given.lasts == "source_turn_start":
        live.reaction_effects_pending_expiry.setdefault(source_id, []).append(identity)
    if given.repeats_save is not None and save is not None:
        spec: dict[str, Any] = {
            "ability": save.ability,
            "dc": save.dc,
            "effect_name": effect.name,
            "condition": given.condition,
            "caster_id": source_id,
            "source_id": action.slug,
        }
        if given.repeats_save == "once":
            spec["once"] = (action, given.then)
        live.repeat_save_on_turn_end[identity] = [spec]
    return True


def _hold(
    live: _LiveCombat,
    source_id: str,
    target: Combatant,
    action: MonsterAction,
    given: ActionCondition,
    statuses: Sequence[ConditionType],
) -> bool:
    """A stat-block action's grapple, unless ``source_id`` holds ``target`` with
    it already or has no limb left ("from one of two claws")."""
    grappler = _find_combatant(live, source_id)
    if grappler is None:
        return False
    holding = _held_by(live, source_id, action.slug)
    if target.entity_id in holding or (given.at_most is not None and len(holding) >= given.at_most):
        return False
    _impose_grapple(
        live,
        source_id,
        target,
        source=action.slug,
        statuses=statuses,
        # SRD 5.2 prints 10 plus the stat block's Athletics bonus: the
        # Crocodile's "escape DC 12" with Strength 15. The Aboleth's is another.
        escape_dc=given.escape_dc or 10 + _stat_block_athletics(live, grappler),
        range_ft=_monster_attack_range_ft(action.activities, grappler.melee_reach_ft)
        or grappler.melee_reach_ft,
        spared_from=given.spared_from,
    )
    return True


def _stat_block_athletics(live: _LiveCombat, creature: Combatant) -> int:
    """The Strength (Athletics) bonus ``creature``'s current stat block prints,
    its Strength modifier when it prints none."""
    slug = _current_stat_block_slug(live, creature.entity_id)
    monster = get_lib_loader().get_monster(slug) if slug else None
    if monster is None:  # pragma: no cover - the action that holds is a stat block's
        return ability_modifier(creature.strength)
    printed = monster.skills.athletics
    return printed if printed is not None else ability_modifier(monster.ability_scores.str)


def _expire_effect(live: _LiveCombat, effect: ActiveEffect, reason: EffectExpiryReason) -> None:
    _emit(
        live,
        EffectExpired(
            target_id=effect.target_id, effect_id=effect.id, origin=effect.origin, reason=reason
        ),
    )


def _take_legendary_action(
    live: _LiveCombat, monster: Combatant, chosen: Combatant | None = None
) -> None:
    """SRD 5.2 §Legendary Actions — spend one of ``monster``'s legendary-action
    uses on the entry of its ``legendary_actions`` worth most to it now
    (``monster_choice``), from where it stands.

    An entry with no attack, save or spell of its own that takes one of the stat
    block's actions ("it makes one Rend attack") takes that; the engine doesn't
    make the move such an entry also allows. One the engine can't evaluate is
    reported and another is taken. Only entries whose ``legendary_cost`` is unset
    or ``1`` are considered — the bundled corpus carries no multi-point legendary
    action today (see BACKLOG for the point-pool follow-up).

    ``chosen`` is a host-named target already validated against the same
    pool (``_validated_monster_target``); ``None`` takes the enemy with the fewest Hit
    Points among those it can harm from where it stands.

    Raises ``IntentRejectedError("no_legendary_action", ...)`` when the
    monster's template is unresolvable, no PC target is legal, or nothing
    on the list qualifies.
    """
    slug = live.monster_slug_by_entity.get(monster.entity_id)
    template = get_lib_loader().get_monster(slug) if slug else None
    if template is None:
        raise IntentRejectedError(
            "no_legendary_action",
            f"actor_id={monster.entity_id!r} has no resolvable monster template",
        )
    foes = [chosen] if chosen is not None else _select_monster_targets(live, monster)
    if not foes:
        raise IntentRejectedError(
            "no_legendary_action", f"actor_id={monster.entity_id!r} has no legal target"
        )
    from_here = _FromHere()
    found: tuple[Combatant, MonsterAction, Act] | None = None
    for foe in sorted(foes, key=lambda c: c.hp_current):
        best = _best_legendary_act(live, monster, template, foe, from_here)
        if best is not None and (found is None or best[1].gains):
            found = foe, *best
        if found is not None and found[2].gains:
            break
    if found is None:
        raise IntentRejectedError(
            "no_legendary_action", f"actor_id={monster.entity_id!r} has no usable legendary action"
        )
    target, action, act = found
    _spend_legendary_use(live, monster, action.slug)
    _mark_monster_action_used(live, monster, action)
    _resolve_monster_parts(live, monster, target, _parts_of(act))


def _best_legendary_act(
    live: _LiveCombat,
    monster: Combatant,
    template: Monster,
    target: Combatant,
    from_here: _FromHere,
) -> tuple[MonsterAction, Act] | None:
    """The entry of ``template``'s legendary actions worth most against ``target``
    from where ``monster`` stands, and what it does with it."""
    own = [
        action
        for action in template.legendary_actions
        if action.legendary_cost in (None, 1) and not _monster_action_spent(live, monster, action)
    ]
    turn = _measure_uses(
        live, monster, target, template.actions, MonsterActionKind.ACTION, from_here
    )
    unit = turn_damage(turn, _multiattack_of(template))
    uses = [
        replace(use, alone=False)
        for use in (
            *_measure_uses(live, monster, target, own, MonsterActionKind.LEGENDARY, from_here),
            *turn,
        )
    ]
    acts: list[tuple[MonsterAction, Act]] = []
    for action in own:
        entry = (
            read_multiattack(template, action)
            if all(activity.kind == "utility" for activity in action.activities)
            else Multiattack(((Step((Option(action.slug),), 1, False),),))
        )
        act = best_act(uses, entry, unit, _in_reach)
        if act is not None:
            acts.append((action, act))
    return max(acts, key=lambda each: round(each[1].worth, 6), default=None)


def _in_reach(use: Use) -> bool:
    return use.in_reach


def _multiattack_of(monster: Monster) -> Multiattack | None:
    action = next((a for a in monster.actions if a.slug == MULTIATTACK_SLUG), None)
    return read_multiattack(monster, action) if action is not None else None


# ── Internal live-combat state ──────────────────────────────────────────────


@dataclass
class _Volley:
    """A volley whose darts all strike at once, while it resolves
    (``_simultaneous_volley``)."""

    #: The events of each creature's drop to 0 Hit Points, not yet reported.
    #: One entry per creature hit, in the order they were first hit.
    held: dict[str, list[CombatEvent]] = field(default_factory=dict)
    #: The creature whose drop is being folded now: what ``_publish`` holds.
    dropping_id: str | None = None


@dataclass
class _OpenHit:
    """The damage one hit has dealt so far, while its ``DamageApplied`` events
    (one per damage type) are folded."""

    #: The target's Hit Points before the hit.
    hp_before: int
    #: Damage taken, and the part of it Temporary Hit Points did not absorb.
    damage: int = 0
    damage_after_temp: int = 0
    #: SRD 5.2 Knocking Out a Creature: the hit would have dropped the creature
    #: and was pulled.
    pulled: bool = False


@dataclass
class _LiveCombat:
    """Per-combat state held by the orchestrator.

    In-memory only: keeping it here lets the boundary surface be exercised
    standalone, without coupling to a host's storage.
    """

    handle_id: str
    session_id: str
    initiative: list[Combatant]
    # The two sides. ``party_ids`` holds the characters and every encounter
    # member seated with ``side="party"``; a rule meant for characters only
    # tests ``entity_type == "Character"`` instead.
    party_ids: set[str]
    encounter_ids: set[str]
    topology: GridTopology
    rng: random.Random
    event_queue: asyncio.Queue[CombatEvent | None]
    scene_location_id: str
    # C18 §Monster action economy — SRD 5.2 stat-block trait "Sunlight
    # Sensitivity": whole-scene sunlight flag, projected from
    # ``GridScene.sunlight`` at ``start_combat``. Read by ``_monster_context_
    # kwargs`` into ``ActivityResolutionContext.attacker_in_sunlight``.
    scene_sunlight: bool = False
    current_turn_index: int = 0
    round_number: int = 1
    ended: bool = False
    final_outcome: CombatOutcome | None = None
    # each combatant's cell, per entity_id (read through ``topology``)
    actor_zone: dict[str, str] = field(default_factory=dict)
    # SRD 5.2 Opportunity Attacks: the weapon slug the host named for a
    # character's opportunity attacks; one absent from it uses the best it
    # carries (``_opportunity_attack_weapon``).
    opportunity_attack_weapons: dict[str, str] = field(default_factory=dict)
    # monster-template slug, per entity_id (drives gambit lookup in
    # ``advance_monster_turn``). Absent for PCs and slug-less NPCs.
    monster_slug_by_entity: dict[str, str] = field(default_factory=dict)
    # SRD §Encounter XP — monster.xp_value per encounter member, indexed by
    # entity_id. Used by ``end_combat`` to compute total XP awarded.
    xp_value_by_entity: dict[str, int] = field(default_factory=dict)
    # Outcome-population running state (Agent 03). The event listener wired in
    # ``_emit`` mutates these as each ``CombatEvent`` flows through, so
    # ``end_combat`` can project a populated outcome from a single source of
    # truth. Per-effect handlers do NOT mutate ``Combatant.hp_current`` /
    # ``temp_hp`` / ``is_alive`` directly — the orchestrator owns end-state
    # derivation from the event stream.
    event_log: list[CombatEvent] = field(default_factory=list)
    tracked_hp: dict[str, int] = field(default_factory=dict)
    tracked_temp_hp: dict[str, int] = field(default_factory=dict)
    # C18 §Monster action economy — SRD 5.2 stat-block trait
    # "Undead Fortitude" live write-back handshake (see
    # ``ActivityResolutionContext.undead_fortitude_holds`` for the full
    # contract). THE SAME dict object is threaded into every
    # ``build_activity_context`` call (never a disposable per-resolution
    # copy) so ``activities/apply.py`` mutating it from inside a resolution
    # is visible here; ``_emit_apply_damage`` pops the entry at the end of the
    # hit the save fired for. Private — never surfaced on a public event or view.
    undead_fortitude_holds: dict[str, bool] = field(default_factory=dict)
    # The hit being folded, between its first ``DamageApplied`` and its last
    # (``DamageApplied.hit_continues``).
    open_hit: _OpenHit | None = None
    # active condition set per target_id; final outcome lifts permanent ones.
    active_conditions: dict[str, set[str]] = field(default_factory=dict)
    # active effect: target_id → list of full ActiveEffect documents.
    # Foundry-shaped: identity is (target_id, effect.id, effect.origin),
    # so two PCs both casting Bless on the same target produce two
    # entries (distinct origins) rather than collapsing into one record.
    active_effects: dict[str, list[ActiveEffect]] = field(default_factory=dict)
    # Every effect that left ``active_effects`` by expiring or with its
    # creature (``_purge_entity_state``), by ``(target_id, effect.id,
    # effect.origin)``. An end can be reported after the effect is gone: a
    # caster's concentration outlives a target that left the fight. Read only
    # by ``_known_effect``, to name it; no rule consults it.
    ended_effects: dict[tuple[str, str, str], ActiveEffect] = field(default_factory=dict)
    # dead encounter members, in death order (drives loot + XP projection).
    deaths_recorded: list[DeathRecord] = field(default_factory=list)
    # SRD 5.2 Knocking Out a Creature — the creatures a pulled blow left
    # Unconscious at 1 Hit Point, out of the fight until they wake or die; and
    # their records, in knock-out order (``CombatOutcome.knock_outs``).
    knocked_out_ids: set[str] = field(default_factory=set)
    knock_outs: list[KnockOutRecord] = field(default_factory=list)
    # pc_id → {slot_or_feature_label: count_used} (from EffectApplied with
    # concentration / known feature names — projected onto expended_resources).
    expended_resources: dict[str, dict[str, int]] = field(default_factory=dict)
    # current actor (set at TurnStarted). Kill and knock-out credit go to the
    # creature that dealt the damage instead (``_resolution_emitter``).
    current_actor_id: str | None = None
    # The movement Speed 0 keeps from the current actor this turn: what it had
    # left when its Speed became 0, or its whole Speed when the turn opened at
    # Speed 0. Given back if its Speed returns before the turn ends
    # (``_restore_withheld_movement``); reset at every ``TurnStarted``.
    movement_withheld: int = 0
    # The Dashes the current actor has taken this turn, each of which adds its
    # Speed to its movement (``_movement_cap``); reset at every ``TurnStarted``.
    dashes_this_turn: int = 0
    # SRD §Spellcasting + class features — caster resource pools, indexed by
    # entity_id. Populated at ``start_combat`` from ``PartyMemberSpec``;
    # consumed by ``_build_hydration_payload`` to project the per-caster
    # sidecar payload before each evaluator invocation. Non-PCs are absent
    # from these maps (treated as "no spells / no counters" by the handlers).
    spell_slots_by_entity: dict[str, dict[int, int]] = field(default_factory=dict)
    # SRD §Multiclassing — Pact Magic: a second, independent slot pool
    # (Warlock's Pact Magic feature); a cast draws from Spellcasting first,
    # then Pact — see ``_take_spell_slot``.
    pact_slots_by_entity: dict[str, dict[int, int]] = field(default_factory=dict)
    spells_known_by_entity: dict[str, list[str]] = field(default_factory=dict)
    custom_counters_by_entity: dict[str, dict[str, dict[str, int]]] = field(default_factory=dict)
    # SRD §Concentration — persistent IEffect parent/child lifecycle graph.
    # ``concentration_chain[caster_id] = [(target_id, effect.id, effect.origin), …]``
    # — full Foundry-shaped identity tuple per emitted effect so two PCs
    # both casting Bless never collapse into a single record. Survives
    # across turns; the transient ``ctx.parent_chain`` on RuntimeContext
    # is per-evaluation only and cannot be relied on for cross-turn
    # cascade walks. Written by ``_record_effect_lifecycle_links`` after
    # each evaluator run; read by ``_drop_concentration`` when a
    # concentration drop must cascade EffectExpired + ConditionRemoved.
    concentration_chain: dict[str, list[tuple[str, str, str]]] = field(default_factory=dict)
    # SRD 5.2 §Concentration — "up to 1 minute, 1 hour, or some other
    # duration": the caster-keyed countdown of the concentration spell's own
    # MAXIMUM duration, in rounds, decremented by the
    # ``engine:concentration-expiry`` turn_end hook at the CASTER's turn end
    # (Bless on three allies is 10 rounds total, not per-target). Sourced
    # from the typed Spell.duration at cast time — the per-effect Foundry
    # ``duration.rounds`` is display-only and unreliable (Bane ships 1).
    # Seeded effects (cross-combat persistence, a host concern) carry no
    # counter and remain cascade-governed only.
    concentration_rounds_remaining: dict[str, int] = field(default_factory=dict)
    # SRD §Conditions — per-effect condition lineage. Keyed by the
    # Foundry-shaped identity tuple ``(target_id, effect.id, effect.origin)``;
    # value is the list of ConditionType values that the named
    # effect-instance applied to that target. Walked on EffectExpired
    # (concentration_drop) to synthesize the matching ConditionRemoved
    # cascade. ``ActiveCondition.source_effect_id`` carries the same link on
    # each condition; this map is the orchestrator's per-effect index of it.
    conditions_by_effect: dict[tuple[str, str, str], list[str]] = field(default_factory=dict)
    # How a creature gets free of an effect before its duration is over: the
    # save it repeats (SRD 5.2 Hold Person), the check it can take an action
    # to make (Entangle), damage or somebody who shakes it awake (Sleep).
    # Keyed by the Foundry-shaped identity tuple ``(target_id, effect.id,
    # effect.origin)``. Each spec carries the DC, the caster_id and, for a
    # spell, its ``Spell.ending`` with every effect that ends together; for a
    # stat-block action the ability and condition of its save. Written by
    # ``_record_effect_lifecycle_links`` and ``_impose_action_condition``.
    repeat_save_on_turn_end: dict[tuple[str, str, str], list[dict[str, Any]]] = field(
        default_factory=dict
    )
    # Per-call event subscribers — ``start_combat`` and ``end_combat`` push a
    # local list's ``append`` here to capture events emitted during their
    # body, then pop it on return. This is how those entry points surface
    # an ``events`` list on the result envelope without changing the
    # canonical queue-based delivery for ``narration_events``.
    event_listeners: list[Any] = field(default_factory=list)
    # The volley being resolved, ``None`` outside one (``_simultaneous_volley``).
    volley: _Volley | None = None
    # The intent ``submit_player_intent`` is resolving, ``None`` between
    # submissions: ``_emit`` reads what a refusal refused from it.
    submitted_intent: PlayerIntent | None = None
    # SRD §Reactions — 's pre-armed reaction queue (see
    # docs/dev/reaction-queue.md). Populated by a ``"ready"`` intent; drained
    # (popped + resolved) by ``_pop_pending_reaction`` when a matching trigger
    # is observed from another combatant's intent.
    pending_reactions: list[_PendingReaction] = field(default_factory=list)
    # The host's answer to a Reaction nobody armed (``start_combat``).
    choose_reaction: ReactionChoice | None = None
    # SRD §Reactions / one-round buffs — a reaction-applied effect (Shield)
    # fires DURING another actor's turn, so the generic caster-turn-end
    # duration tick (``_tick_durations_at_turn_end``) won't recur until the
    # reactor's own NEXT turn ends — one full turn too late for a "until the
    # start of your next turn" effect. Keyed by the effect owner/caster's
    # entity_id -> list of (target_id, effect.id, effect.origin) identities to
    # expire the moment that owner's OWN next TurnStarted fires (see
    # ``_emit_apply_turn_started``). Populated by ``_resolve_readied_spell_cast``.
    reaction_effects_pending_expiry: dict[str, list[tuple[str, str, str]]] = field(
        default_factory=dict
    )
    # SRD 5.2 §Actions in Combat — Help, "Assist an Attack Roll":
    # *"You momentarily distract an enemy within 5 feet of you, giving
    # Advantage to the next attack roll by one of your allies against that
    # enemy. This benefit expires at the start of your next turn."* Keyed by
    # the HELPED-AGAINST target's entity_id -> the list of helper entity_ids
    # who have an outstanding, unconsumed grant against that target (one
    # entry per ``help`` intent — a second helper against the same target
    # queues a second grant, each independently consumable by one ally
    # attack). Populated by the ``"help"`` intent branch in
    # ``submit_player_intent``; consumed (popped) after an allied attack
    # against the target rolls in this resolution (see the one-use pop
    # comment near the PC/monster attack-context build sites); expired per
    # helper at that helper's OWN next ``TurnStarted``
    # (``_emit_apply_turn_started``), never at the target's turn.
    help_grants: dict[str, list[str]] = field(default_factory=dict)
    # SRD 5.2 §Actions in Combat — Hide: the set of entity_ids
    # currently benefiting from a successful Hide check's Invisible
    # condition. Populated by ``_handle_hide`` on a successful DC 15
    # Dexterity (Stealth) check (mirrors the ``ConditionApplied`` fold onto
    # ``Combatant.conditions``); consumed (discarded, with a matching
    # ``ConditionRemoved``) the moment its member "makes an attack roll" or
    # "casts a spell with a Verbal component" (SRD 5.2 Hide's break clause).
    # The found-DC / check total is intentionally NOT stored — the SRD's
    # "an enemy finds you" and "a sound louder than a whisper" break clauses
    # are host/Search concerns out of this engine's scope (no Search action
    # or perception-vs-stealth contest is modeled here).
    hidden_entities: set[str] = field(default_factory=set)
    # SRD 5.2 §Weapon Mastery — Vex: *"If you hit a creature
    # with this weapon and deal damage to the creature, you have Advantage
    # on your next attack roll against that creature before the end of your
    # next turn."* Keyed ATTACKER entity_id -> {TARGET entity_id ->
    # rounds-remaining}. A fresh proc sets rounds-remaining to 2, or 1 for a
    # proc on another creature's turn ("before the end of your NEXT turn"
    # spans this turn's remainder plus the attacker's whole next turn, but an
    # off-turn proc has no remainder of the attacker's own turn left to
    # span); re-procing the SAME attacker/target pair REFRESHES to that same
    # value rather than stacking (riders are
    # non-stacking). Decremented for the ENDING actor's own grants at
    # ``_end_turn_and_advance`` (dropping entries that reach 0); the
    # one-use consumption pop (after that attacker's next attack roll vs
    # the SAME target lands) happens at the PC/monster attack-context build
    # sites, mirroring ``help_grants``' ``_pop_help_grant``. Populated by
    # folding ``ActivityResolutionContext.mastery_procs`` post-resolution.
    vex_grants: dict[str, dict[str, int]] = field(default_factory=dict)
    # SRD 5.2 Rage — "Take a Bonus Action to extend your Rage." The barbarians
    # who took that Bonus Action this turn. The ``engine:rage-extension`` hook
    # reads and clears the mark at that barbarian's turn end; the other two
    # extensions (an attack roll against an enemy, an enemy's saving throw)
    # are read from ``event_log``.
    rage_bonus_extensions: set[str] = field(default_factory=set)
    # SRD 5.2 Breath Weapon: "you can replace one of your attacks with an
    # exhalation". The creatures whose Attack action under way already holds
    # an exhalation; cleared when a new Attack action starts.
    exhalations: set[str] = field(default_factory=set)
    # SRD 5.2 §Weapon Mastery — Sap: *"If you hit a creature
    # with this weapon, that creature has Disadvantage on its next attack
    # roll before the start of your next turn."* Keyed SAPPED-entity
    # entity_id -> the SOURCE attacker's entity_id (single mark; a re-proc
    # from a DIFFERENT attacker overwrites rather than stacking).
    # Cleared for the source attacker's outstanding marks at that
    # attacker's OWN next ``TurnStarted`` (``_emit_apply_turn_started``,
    # beside the Help-grant expiry sweep); the one-use consumption pop
    # (after the sapped entity's own next attack roll resolves) happens at
    # the PC/monster attack-context build sites. Populated by folding
    # ``ActivityResolutionContext.mastery_procs`` post-resolution.
    sap_marks: dict[str, str] = field(default_factory=dict)
    # SRD 5.2 §Weapon Mastery — Slow: *"If you hit a creature
    # with this weapon and deal damage to it, you can reduce its Speed by 10
    # feet until the start of your next turn. If the creature is hit more
    # than once by weapons that have this property, the Speed reduction
    # doesn't exceed 10 feet."* Keyed SLOWED-entity entity_id -> the set of
    # SOURCE attacker entity_ids whose marks are outstanding. The reduction
    # is a FLAT -10 ft in ``_effective_speed`` whenever the set is non-empty
    # (the SRD's non-stacking cap — a re-proc
    # refreshes, never stacks); ``_clamp_movement_budget`` re-projects the
    # target's unspent budget on application. Each source's marks are
    # cleared at that SOURCE attacker's own next ``TurnStarted``
    # (``_emit_apply_turn_started``, beside the Sap sweep); an entry whose
    # set empties is dropped. Populated by folding
    # ``ActivityResolutionContext.mastery_procs`` post-resolution.
    slow_marks: dict[str, set[str]] = field(default_factory=dict)
    # C18 §Monster action economy — per-entity, per-action-slug limited-use
    # state (recharge actions, N/Day trait uses). Hydrated at ``start_combat``
    # from the monster template (``_hydrate_monster_action_uses``); mutated by
    # ``_roll_recharges`` at the owner's own turn start. Absent for PCs and
    # template-less foes.
    monster_action_uses_by_entity: dict[str, dict[str, MonsterActionUses]] = field(
        default_factory=dict
    )
    # C18 — idempotency guard for ``_run_monster_turn_start``: the
    # ``(round_number, entity_id)`` pair the turn-start mechanics (legendary
    # reset, recharge rolls, regeneration) last ran for. ``None`` before the
    # first driven monster turn. Keyed by the creature, not its slot: a
    # creature that leaves the initiative order mid-round (C21) shifts every
    # later slot back by one, and a slot key would then skip the next
    # monster's turn start or run one twice.
    monster_turn_start_done: tuple[int, str] | None = None
    # C18 §Monster action economy — legendary actions. The
    # ``(round_number, actor_id)`` of the LAST turn to end (recorded in
    # ``_end_turn_and_advance`` before the round/turn-index bump), read by
    # ``_eligible_legendary_actor``'s "immediately after ANOTHER creature's
    # turn" gate. ``None`` before any turn has ended.
    last_ended_turn: tuple[int, str] | None = None
    # The current actor that left the initiative order while an intent or a
    # legendary action was resolving (C21). The turn passes on only once that
    # resolution completes (``_hand_off_departed_turn``), so every event it
    # emits precedes the next ``TurnStarted``. While it is set no turn is
    # running: the pointer names the next creature to open.
    departed_actor_id: str | None = None
    # C18 §Monster action economy — one-shot guard for "only one of these
    # actions can be taken at a time": every ``(round, ended_actor_id,
    # monster_id)`` window that has already spent a legendary action.
    # Never cleared — a window is identified by the (round, ended actor)
    # pair, which never repeats, so old entries are simply inert going
    # forward rather than needing eviction.
    legendary_windows_used: set[tuple[int, str, str]] = field(default_factory=set)
    # C18 §Monster action economy — Legendary Resistance. SRD 5.2:
    # "If the monster fails a saving throw, it can choose to succeed
    # instead." The engine has no mid-resolution round-trip to a host, so the
    # choice is a PRE-ARMED declaration: ``resolve_legendary_resistance``
    # increments the bearer's count here BEFORE the save it will convert is
    # even rolled. Keyed entity_id -> armed-but-not-yet-consumed use count.
    # ``activities/save_primitive.roll_save`` consults + decrements a
    # per-resolution COPY of this dict (projected by
    # ``_build_hydration_payload``); ``_sync_legendary_resistance`` reconciles
    # this authoritative dict (and ``Combatant.legendary_resistances_remaining``)
    # from the ``LegendaryResistanceUsed`` events a resolution actually
    # emitted (the "read the events" pattern the reaction drains use).
    legendary_resistance_armed: dict[str, int] = field(default_factory=dict)
    # C18 §Monster action economy — Legendary Resistance. Idempotency guard
    # for the single authoritative writer: the ``live.event_log`` index of
    # every ``LegendaryResistanceUsed`` whose decrement has already been
    # applied to ``legendary_resistance_armed`` /
    # ``Combatant.legendary_resistances_remaining``. The orchestrator-level
    # save paths (repeat save, concentration check, Grapple/Shove) decrement
    # synchronously (``_consume_armed_legendary_resistance``) and record their
    # index at emit (``_emit_legendary_resistance_used``);
    # ``_sync_legendary_resistance`` records every index it processes. Any
    # index found here is skipped, so overlapping scan windows (the
    # concentration check fires INSIDE ``resolve_activity``) never
    # double-decrement. Bounded by the combat's total uses.
    legendary_resistance_applied_event_indices: set[int] = field(default_factory=set)
    # Turn-boundary hook registry (``dnd5e_engine.turn_lifecycle``). Populated
    # by ``_register_default_turn_hooks`` in ``start_combat``; run by
    # ``_end_turn_and_advance`` / ``_begin_turn``. Every rule that fires "at the
    # start/end of a turn" registers here rather than being open-coded into the
    # advance path.
    lifecycle: TurnLifecycle = field(default_factory=TurnLifecycle)
    # C21 — caster-owned spell constructs (SRD 5.2 Spiritual Weapon's force),
    # keyed ``_construct_id(owner, spell)``. Never combatants: absent from
    # ``initiative`` and ``actor_zone``, never occupants or targets.
    constructs: dict[str, _Construct] = field(default_factory=dict)
    # C21 — live transformations (SRD 5.2 Wild Shape, Polymorph) keyed by the
    # transformed creature's entity id: at most one per creature.
    transforms: dict[str, _Transform] = field(default_factory=dict)
    # C21 — roster summons (SRD 5.2 Summon Dragon's Draconic Spirit) keyed by
    # entity id. Never in ``party_ids`` / ``encounter_ids``: a summon's
    # allegiance is its owner's (``_side_of``), so every reader of the side
    # sets as "the PCs" / "the foes" stays correct.
    summons: dict[str, _Summon] = field(default_factory=dict)
    # C21 — roster summons each owner has made: never reset and never purged,
    # so a summon id is never reused.
    summon_counts: dict[str, int] = field(default_factory=dict)

    @property
    def dead_ids(self) -> frozenset[str]:
        """The dead creatures in the initiative order: every combatant whose
        ``is_alive`` is False. Derived, never stored, so it cannot disagree
        with the combatants; ``_record_death`` is what makes a creature dead.
        A dying character (0 Hit Points, still rolling death saves) is alive."""
        return frozenset(c.entity_id for c in self.initiative if not c.is_alive)


@dataclass(frozen=True)
class _PendingReaction:
    """One armed-but-not-yet-fired reaction — 's queue entry.

    Registered by a ``"ready"`` intent (``owner_id`` spends their Action to
    arm it); popped + resolved by ``_pop_pending_reaction`` the moment a
    matching ``trigger`` is next observed from any OTHER combatant's
    intent. See ``docs/dev/reaction-queue.md``.
    """

    owner_id: str
    trigger: ReactionTrigger
    spell_id: str | None
    slot_level: int | None


@dataclass
class _Construct:
    """One live spell construct. ``anchor`` is its concentration anchor's
    ``(target_id, effect_id, origin)`` identity: the construct ends when that
    effect expires. ``cast_round`` is the round of the cast that made the
    construct's immediate attack ("As a Bonus Action on your later turns")."""

    construct_id: str
    owner_id: str
    spell_id: str
    cell: str
    slot_level: int
    anchor: tuple[str, str, str]
    cast_round: int


@dataclass
class _Transform:
    """One live transformation. ``stash`` holds the original value of every
    ``Combatant`` field the form replaced; ``original_monster_slug`` /
    ``original_action_uses`` the monster target's own stat block (``None`` for
    a Character, or a Monster with no template). ``(effect_id, origin)`` names
    the effect whose expiry reverts it."""

    entity_id: str
    form_slug: str
    source: TransformSource
    effect_id: str
    origin: str
    stash: dict[str, Any]
    original_monster_slug: str | None
    original_action_uses: dict[str, MonsterActionUses] | None
    form_proficiency_bonus: int
    attacks_per_action: int
    clears_temp_hp_on_end: bool


@dataclass
class _Summon:
    """One summoned creature in the initiative order (C21): SRD 5.2 Summon
    Dragon's Draconic Spirit. ``anchor`` is its caster's concentration-anchor
    ``(target_id, effect_id, origin)`` identity: the creature disappears when
    that effect expires ("when the spell ends"). ``magnitudes`` and
    ``attacks_per_action`` are fixed when it is seated, from the slot level
    and its caster ("Use the spell slot's level for the spell's level in the
    stat block")."""

    entity_id: str
    owner_id: str
    spell_id: str
    stat_block_slug: str
    slot_level: int
    anchor: tuple[str, str, str]
    magnitudes: StatBlockMagnitudes
    attacks_per_action: int


_REGISTRY: dict[str, _LiveCombat] = {}

# Builds the one RNG a combat draws every die from. Only the test-support
# ``dnd5e_engine.testing.rng_factory`` swaps it, so a host suite can script or
# record rolls (Initiative included) without patching this module's ``random``.
_rng_factory: Callable[[int], random.Random] = random.Random

#: How many ended combats stay readable after ``end_combat`` (a repeat close,
#: a late ``drain_pending_events`` / ``narration_events`` drain, a last
#: ``get_live``) before the oldest is released, so a long-running host holds a
#: bounded number of them rather than every combat it ever ran.
_ENDED_COMBATS_KEPT: Final = 64
#: The ended combats still in ``_REGISTRY``, oldest first, each with the handle
#: id it was registered under.
_ENDED: deque[tuple[str, _LiveCombat]] = deque()


def _get_live(handle: CombatHandle) -> _LiveCombat:
    live = _REGISTRY.get(handle.handle_id)
    if live is None:
        raise UnknownHandleError(f"No live combat for handle {handle.handle_id!r}")
    return live


# Public read-only live-combat accessor. Host-side resolvers that run alongside
# the engine's dispatch consume this snapshot view of the live state the engine
# owns. Engine-internal callers use _get_live (the private _LiveCombat).
def get_live(handle: CombatHandle) -> LiveCombatView:
    """The fight as it stands now, read-only."""
    return LiveCombatView.from_live(_get_live(handle))


def resolve_legendary_resistance(handle: CombatHandle, entity_id: str) -> int:
    """SRD 5.2 Legendary Resistance — *"If the monster fails a saving throw,
    it can choose to succeed instead."*

    A PRE-ARMED declaration: the engine has no mid-resolution round-trip to a
    host, so a monster's Legendary Resistance choice must be committed
    BEFORE the save it will convert is even rolled — call this any time
    before submitting the intent that will force ``entity_id``'s save.
    Synchronous (no roll, no I/O): it only arms a declaration that
    ``activities/save_primitive.roll_save`` consults the next time this
    entity's save fails.

    Validates: the combat is live (``IntentRejectedError("combat_ended", …)``,
    mirroring every other seam entry point); ``entity_id`` is an encounter
    member carrying the Legendary Resistance trait
    (``MonsterTraitMechanic.LEGENDARY_RESISTANCE in combatant.trait_mechanics``);
    and its REMAINING per-day pool exceeds the count already armed (arming a
    4th use against a 3/day pool is rejected, not silently capped). On
    success, increments ``live.legendary_resistance_armed[entity_id]`` and
    returns the new armed count; otherwise raises
    ``IntentRejectedError("no_legendary_resistance", …)``.
    """
    live = _get_live(handle)
    if live.ended:
        raise IntentRejectedError("combat_ended", f"handle={handle.handle_id}")
    bearer = _find_combatant(live, entity_id)
    if (
        bearer is None
        or entity_id not in live.encounter_ids
        or MonsterTraitMechanic.LEGENDARY_RESISTANCE not in bearer.trait_mechanics
    ):
        raise IntentRejectedError(
            "no_legendary_resistance",
            f"entity_id={entity_id!r} has no Legendary Resistance trait",
        )
    already_armed = live.legendary_resistance_armed.get(entity_id, 0)
    if bearer.legendary_resistances_remaining <= already_armed:
        raise IntentRejectedError(
            "no_legendary_resistance",
            f"entity_id={entity_id!r} has no unarmed Legendary Resistance use "
            f"left (remaining={bearer.legendary_resistances_remaining}, "
            f"already_armed={already_armed})",
        )
    new_armed = already_armed + 1
    live.legendary_resistance_armed[entity_id] = new_armed
    return new_armed


def get_actor_active_effects(handle: CombatHandle, entity_id: str) -> tuple[ActiveEffect, ...]:
    """Read-only snapshot of one combatant's active effects.

    Public API for host-side resolvers (e.g. a host's own flee or item
    dispatch) that run alongside the engine's own resolution and need to
    see the same active_effects the engine resolvers consume internally. The
    engine is the single source of truth for in-combat effect state; this
    accessor lets the host read it without re-implementing the registry.

    Returns an empty tuple if the handle has no live combat (caller
    should treat as out-of-combat — per spec, no effects apply).
    """
    live = _REGISTRY.get(handle.handle_id)
    if live is None:
        return ()
    return tuple(live.active_effects.get(entity_id, []))


def resolved_feature_activities() -> frozenset[tuple[str, str]]:
    """Every feature activity a ``use_feature`` intent resolves, as
    ``(feature_id, activity_id)`` pairs: the values ``PlayerIntent.feature_id``
    and ``PlayerIntent.activity_id`` take.

    A host reads it to offer only what works. Any other feature activity is
    refused before anything is spent, with a ``CastFailed`` whose reason is
    ``unsupported_activity``, or ``not_in_combat`` for one that takes a minute
    or longer or happens at a rest.

    The answer is the same in every combat and depends on no creature: whether
    one has the feature, a use left, the action to pay for it or a legal target
    is still decided when the intent is submitted. It changes only with the
    engine's version.
    """
    return _RESOLVED_FEATURE_ACTIVITIES | {
        (_CUNNING_ACTION, activity_id) for activity_id in _CUNNING_ACTION_ACTIVITIES
    }


def preview_area(handle: CombatHandle, actor_id: str, intent: PlayerIntent) -> AreaPreview | None:
    """Where ``intent`` would place its area of effect, and whom that would
    affect, were ``actor_id`` to submit it now. Read-only: it emits no events,
    draws no dice and changes nothing, so a host may call it as often as it
    likes, to show who a Fireball would hit before the player commits.

    It runs the selection ``submit_player_intent`` runs, on the live grid: walls
    and Total Cover, each creature's side (summons fight on their owner's),
    whether the area harms or helps, and ``PlayerIntent.excluded_target_ids``.
    The submission's ``AreaTargeted`` reports the same origin, direction and
    creatures.

    Returns ``None`` when the intent places no area:

    - it resolves against named targets: an attack, a single-target spell, a
      counted area whose creatures it names;
    - its template is one the engine can't place (a wall), which affects its
      named target only;
    - its aim would be refused: a target out of range or out of sight, a harmful
      spell aimed at the creature's charmer, a Cone, Cube or Line with no
      direction, an exclusion the area does not allow;
    - the engine does not resolve it: a feature activity ``use_feature`` refuses
      (``resolved_feature_activities``), a spell or an item the dataset does
      not hold, a formula it cannot evaluate.

    It does not check whether the actor could pay for the intent or act now. It
    answers on another creature's turn, and with no action, spell slot, charge
    or use left; the submission still refuses those.

    Raises ``UnknownHandleError`` for an unknown handle, and
    ``IntentRejectedError`` with ``combat_ended`` or ``actor_not_in_initiative``.
    """
    live = _get_live(handle)
    if live.ended:
        raise IntentRejectedError("combat_ended", f"handle={handle.handle_id}")
    actor = _find_combatant(live, actor_id)
    if actor is None:
        raise IntentRejectedError(
            "actor_not_in_initiative", f"actor_id={actor_id!r} not in initiative order"
        )
    if intent.intent_type not in _AREA_INTENTS:
        return None
    invocation = _intent_feature_invocation(live, actor, intent) if intent.feature_id else None
    if isinstance(invocation, str):
        return None
    resolved = _resolve_intent_activities(intent, invocation, actor)
    plan = _area_plan(intent, resolved.activities)
    if plan is None or plan.template is None or not plan.places_template:
        return None
    refused = (
        _spell_out_of_range_failure(live, actor_id, intent, resolved.cast_spell)
        or _charmed_target_failure(live, actor_id, actor, intent)
        or _area_target_failure(live, actor, actor_id, intent, invocation)
        or _feature_out_of_range_failure(live, actor_id, intent, invocation)
        or _unknown_content_failure(actor, intent)
        or _unresolvable_formula_failure(live, actor, intent)
    )
    return None if refused else _placed_area(live, actor, intent, plan, plan.template)


def open_bonus_attacks(handle: CombatHandle, actor_id: str) -> tuple[BonusAttack, ...]:
    """The bonus attacks ``actor_id`` could make now, each with what pays for
    it: the Light property's extra attack, a Monk's Bonus Unarmed Strike, and
    the Unarmed Strikes a Flurry of Blows still owes. Read-only: it emits no
    events, draws no dice and changes nothing.

    A host reads it to offer these attacks, or to hold a turn open while one is
    left. To make one, submit an ``attack`` with one of its ``weapon_ids`` and
    ``use_bonus_action=True``. The answer comes from the checks that submission
    runs, so an attack listed here is one it accepts and pays for as
    ``BonusAttack.paid_by`` says. Only the target is left to check: its reach,
    line of sight, or a charmer the creature can't attack.

    The Light extra attack is listed once for each way to pay. Weapons with the
    Nick mastery are paid by the Attack action and stay open once the Bonus
    Action is spent; other Light weapons need the Bonus Action. The weapon the
    creature already swung is listed only when ``Combatant.equipment`` holds a
    second copy of it.

    Empty when there is none, when it is not ``actor_id``'s turn, and for a
    creature that is dead, Incapacitated or in another form. Not listed: a
    Flurry of Blows not used yet (a ``use_feature``), and a spell's repeat
    attack (Spiritual Weapon).

    Raises ``UnknownHandleError`` for an unknown handle, and
    ``IntentRejectedError`` with ``combat_ended`` or ``actor_not_in_initiative``.
    """
    live = _get_live(handle)
    try:
        current = _validate_intent_preconditions(
            live, handle, actor_id, intent=PlayerIntent(intent_type="attack")
        )
    except IntentRejectedError as refused:
        if refused.reason in _NO_BONUS_ATTACK_REASONS:
            return ()
        raise
    loader = get_lib_loader()

    def wielded(weapon_id: str) -> Weapon | None:
        weapon = loader.get_weapon(weapon_id)
        return None if weapon is None else _wielded(weapon, current)

    # Reading every weapon is only worth it while the Light window is open.
    light_weapons = loader.list_slugs("items") if _offhand_window_open(current) else ()
    found: dict[tuple[BonusAttackKind, BonusAttackPayment], list[str]] = {}
    for weapon_id in dict.fromkeys((_UNARMED_STRIKE, *light_weapons)):
        intent = PlayerIntent(intent_type="attack", weapon_id=weapon_id, use_bonus_action=True)
        attack = _bonus_attack_of(live, current, intent, wielded(weapon_id))
        if attack is not None:
            found.setdefault(attack, []).append(weapon_id)
    return tuple(
        BonusAttack(
            kind=kind,
            paid_by=paid_by,
            weapon_ids=tuple(weapon_ids),
            count=current.flurry_strikes_remaining if kind == "flurry" else 1,
        )
        for (kind, paid_by), weapon_ids in found.items()
    )


# The refusals that mean "this creature can make no attack now", which
# ``open_bonus_attacks`` answers with nothing rather than raising.
_NO_BONUS_ATTACK_REASONS: Final[frozenset[str]] = frozenset(
    {"not_actor_turn", "actor_dead", "actor_incapacitated"}
)


def _bonus_attack_of(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent, weapon: Weapon | None
) -> tuple[BonusAttackKind, BonusAttackPayment] | None:
    """The bonus attack this ``attack`` intent would make and what would pay for
    it, or ``None`` for an Attack-action swing or a refused one. Asks what the
    submission asks: the funding (``_classify_attack_funding``) and every
    refusal that does not depend on the target."""
    funding = _classify_attack_funding(current, intent, weapon)
    if funding == "action" or funding == "construct_bonus":
        return None
    refused = (
        _loading_weapon_already_fired_failure(current, current.entity_id, intent, weapon)
        or _conjuration_gate_failure(live, current, intent)
        or _intent_economy_failure(current, intent, _classify_action_cost(intent, None), funding)
    )
    if refused is not None:
        return None
    if funding == "flurry":
        return funding, "already_paid"
    if funding == "light_offhand" and _is_nick_weapon(weapon):
        return funding, "attack_action"
    return funding, "bonus_action"


def _current_actor(live: _LiveCombat) -> Combatant:
    return live.initiative[live.current_turn_index]


def _condition_names(c: Combatant) -> list[str]:
    """The combatant's active condition slugs (``is_condition_active`` resolves
    ``CONDITION_IMPLIES`` from the names, so implied conditions need not be
    materialised on ``Combatant.conditions``)."""
    return active_condition_names(c.conditions)


def _effective_speed(c: Combatant, live: _LiveCombat | None = None) -> int:
    """SRD 5.2 walking Speed under the combatant's conditions
    (``rules.conditions.project_speed``): 0 under a Speed-0 condition, else
    ``base_speed`` plus its live ``speed.walk.bonus`` effects and what a spell
    on it changes (``_spell_speed``), minus ``5 x exhaustion level``.

    SRD 5.2 §Weapon Mastery, Slow: when ``live`` is supplied
    and ``c`` carries any outstanding ``live.slow_marks`` entry, a FLAT
    10 ft comes off on top ("the Speed reduction doesn't exceed 10 feet" —
    one deduction regardless of how many slow-weapon hits landed), floored
    at 0. ``live=None`` (unit-test / pre-combat callers) projects
    conditions only.
    """
    walk = c.base_speed
    if live is not None:
        effects = live.active_effects.get(c.entity_id, ())
        walk = _spell_speed(walk + _walk_speed_bonus(effects), effects)
    speed = project_speed(walk, _condition_names(c), exhaustion_level_of(c.conditions))
    if live is not None and live.slow_marks.get(c.entity_id):
        speed = max(0, speed - 10)
    return speed


def _spell_speed(walk: int, effects: Sequence[ActiveEffect]) -> int:
    """``walk`` under the spells among ``effects`` that change a Speed.

    SRD 5.2 Haste: "the target's Speed is doubled"; Slow: "Its Speed is
    halved"; Ray of Frost: "its Speed is reduced by 10 feet"; Longstrider adds
    10; Haste's lethargy and Flesh to Stone leave 0. What adds counts before
    what multiplies, and a Speed set to 0 stays 0. A feature's or an item's own
    change is already in ``base_speed`` (``interpret_passive_stats``) and is
    not read again.
    """
    changes = [
        (change.mode, value)
        for effect in effects
        if _from_spell(effect)
        for change in effect.changes
        if change.key == MOVE_WALK_KEY and (value := _speed_value(change.value)) is not None
    ]
    speed = walk + sum(value for mode, value in changes if mode == "add")
    for mode, value in changes:
        if mode == "multiply":
            speed *= value
    for mode, value in changes:
        if mode == "downgrade":
            speed = min(speed, value)
    return max(0, int(speed))


def _from_spell(effect: ActiveEffect) -> bool:
    return effect.source is not None and effect.source.kind == "spell"


def _speed_value(value: bool | int | str) -> float | None:
    """The number a Speed change carries ("2", "0.5", "-10"), if it is one."""
    try:
        return float(value)
    except ValueError:
        return None


def _walk_speed_bonus(effects: Sequence[ActiveEffect]) -> int:
    """The flat walking-Speed bonus a combatant's live effects grant.

    Read on every Speed query rather than folded into ``base_speed`` so an
    effect that starts or ends mid-combat moves Speed from then on, and so the
    build-derived bonus ``base_speed`` already carries is never counted twice.
    Only ``add`` changes with an integer value count: the key names an
    additive bonus, and a dice value would draw from the seeded stream on a
    read-only query (determinism contract).
    """
    return sum(
        amount
        for change in filter_changes_by_bucket(effects, "speed.walk.bonus")
        if change.mode == "add" and (amount := _flat_change_value(change.value)) is not None
    )


def _set_dodging(live: _LiveCombat, actor_id: str) -> None:
    """SRD 5.2 §Actions in Combat — Dodge: flip ``actor_id``'s ``dodging``
    flag live via the standard initiative-list model_copy write. Split out
    of ``submit_player_intent`` purely to keep that dispatcher's cyclomatic
    complexity under the lint ceiling."""
    for idx, c in enumerate(live.initiative):
        if c.entity_id == actor_id:
            live.initiative[idx] = c.model_copy(update={"dodging": True})
            break


def _set_hide_attempted(live: _LiveCombat, actor_id: str) -> None:
    """SRD 5.2 §Actions in Combat — Hide (F3): flip ``actor_id``'s
    ``hide_attempted_this_turn`` flag live, mirroring ``_set_dodging``. Called
    once a Hide intent has cleared the cover/obscurement gate — a second
    attempt this turn is rejected before any dice are drawn."""
    for idx, c in enumerate(live.initiative):
        if c.entity_id == actor_id:
            live.initiative[idx] = c.model_copy(update={"hide_attempted_this_turn": True})
            break


def _help_target_invalid(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> bool:
    """SRD 5.2 §Actions in Combat — Help, Assist an Attack Roll: *"an enemy
    within 5 feet of you"*. True (reject) unless ``intent.target_id`` names a
    living combatant within 5 ft of ``actor_id``, using the same
    ``SpatialTopology.distance_ft`` measure ``_target_distance_map`` threads
    into attack resolution (Chebyshev on the grid backend)."""
    target_id = intent.target_id
    if not target_id:
        return True
    target = _find_combatant(live, target_id)
    if target is None or not target.is_alive or target.hp_current <= 0:
        return True
    return not _within_5_ft(live, actor_id, target_id)


def _within_5_ft(live: _LiveCombat, actor_id: str, target_id: str | None) -> bool:
    actor_zone = live.actor_zone.get(actor_id)
    target_zone = live.actor_zone.get(target_id or "")
    if actor_zone is None or target_zone is None:
        return False
    distance = live.topology.distance_ft(actor_zone, target_zone)
    return distance is not None and distance <= 5


def _help_stabilizes(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> bool:
    """SRD 5.2 Stabilizing a Character: "You can take the Help action to try to
    stabilize a creature with 0 Hit Points, which requires a successful DC 10 Wisdom
    (Medicine) check." The hand is laid on: within 5 feet, as for an attack."""
    return _is_dying(live, intent.target_id) and _within_5_ft(live, actor_id, intent.target_id)


def _reject_invalid_help_target(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """Raise ``IntentRejectedError("target_invalid")`` for an out-of-range /
    dead / missing Help target; a no-op for every other intent type. Unlike
    a cast or attack, ``help`` has no dedicated ``...Failed`` event to emit,
    so an invalid target raises directly — mirrors the generic
    ``no_action_economy`` raise ``_action_economy_gate_failure`` uses for
    intents without a typed failure event of their own. Split out of
    ``submit_player_intent`` purely to keep that dispatcher's cyclomatic
    complexity under the lint ceiling (mirrors ``_set_dodging``)."""
    if (
        intent.intent_type == "help"
        and _help_target_invalid(live, actor_id, intent)
        and not _help_stabilizes(live, actor_id, intent)
    ):
        raise IntentRejectedError(
            "target_invalid",
            f"actor_id={actor_id!r} help target {intent.target_id!r} is not a living "
            "combatant within 5 ft",
        )


def _reject_invalid_grapple_target(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """Raise ``IntentRejectedError("out_of_range")`` for an out-of-reach /
    dead / missing Grapple target, or ``"target_invalid"`` for the actor itself; a
    no-op for every other intent type.

    SRD 5.2 Unarmed Strike — Grapple has the same 5-ft reach shape as Help's
    "an enemy within 5 feet of you", so this reuses ``_help_target_invalid``'s
    liveness/distance predicate — only the rejection reason differs (Grapple
    has no dedicated ``...Failed`` event either, so — like Help — an invalid
    target raises directly rather than emitting one). Split out purely to
    keep ``submit_player_intent``'s cyclomatic complexity under the lint
    ceiling (mirrors ``_reject_invalid_help_target`` / ``_set_dodging``).
    """
    if intent.intent_type == "grapple" and (
        intent.target_id == actor_id or _help_target_invalid(live, actor_id, intent)
    ):
        raise IntentRejectedError(
            "target_invalid" if intent.target_id == actor_id else "out_of_range",
            f"actor_id={actor_id!r} grapple target {intent.target_id!r} is not another "
            "living combatant within reach (5 ft)",
        )


def _reject_invalid_shove_target(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """Raise ``IntentRejectedError("target_invalid")`` for an out-of-reach /
    dead / missing Shove target, or the actor itself; a no-op for every other
    intent type.

    SRD 5.2 Unarmed Strike — Shove has the same 5-ft reach shape as Grapple,
    so this reuses ``_help_target_invalid``'s liveness/distance predicate,
    as Grapple does. Split out purely to keep
    ``submit_player_intent``'s cyclomatic complexity under the lint ceiling
    (mirrors ``_reject_invalid_grapple_target``)."""
    if intent.intent_type == "shove" and (
        intent.target_id == actor_id or _help_target_invalid(live, actor_id, intent)
    ):
        raise IntentRejectedError(
            "target_invalid",
            f"actor_id={actor_id!r} shove target {intent.target_id!r} is not another "
            "living combatant within reach (5 ft)",
        )


def _dodge_benefit_active(live: _LiveCombat, c: Combatant) -> bool:
    """SRD 5.2 §Actions in Combat — Dodge. True while ``c``'s
    Dodge benefit is live: the combatant took the Dodge action this turn (or
    a prior turn, "until the start of your next turn") AND has not lost it
    under the SRD loss clause — *"You lose these benefits if you have the
    Incapacitated condition or if your Speed is 0."* ``live`` feeds the
    Slow-mastery Speed projection. This predicate does NOT
    itself apply the SRD "if you can see the attacker" conjunct on the
    attack-disadvantage half — callers building a ``target_dodging`` map
    (C16b) AND this result with ``_combatant_can_see(live, dodger,
    attacker)`` at the call site, since only the caller has the attacker in
    scope.
    """
    return (
        c.dodging
        and not conditions_block_actions(_condition_names(c))
        and _effective_speed(c, live) > 0
    )


def _movement_cap(live: _LiveCombat, c: Combatant) -> int:
    """The most movement ``c`` can have left: its effective Speed, once more
    for each Dash it has taken this turn."""
    dashes = live.dashes_this_turn if c.entity_id == live.current_actor_id else 0
    return _effective_speed(c, live) * (1 + dashes)


def _clamp_movement_budget(live: _LiveCombat, entity_id: str) -> None:
    """Re-project one combatant's ``movement_remaining`` after its conditions
    changed mid-turn: never above ``_movement_cap`` (a creature grappled
    mid-move loses the rest of its budget; the budget is never RAISED here —
    only the turn-start reset, Dash and ``_restore_withheld_movement`` add
    movement). What Speed 0 takes from the current actor is withheld, not
    lost."""
    for idx, c in enumerate(live.initiative):
        if c.entity_id != entity_id:
            continue
        cap = _movement_cap(live, c)
        if c.movement_remaining > cap:
            if cap == 0 and entity_id == live.current_actor_id:
                live.movement_withheld = c.movement_remaining
            live.initiative[idx] = c.model_copy(update={"movement_remaining": cap})
        break


def _restore_withheld_movement(live: _LiveCombat, entity_id: str) -> None:
    """Give the current actor back the movement Speed 0 withheld, once its
    Speed is above 0 again. SRD 5.2 Unconscious, Grappled, Restrained,
    Paralyzed and Petrified set Speed 0 "while you have the ... condition", so
    a creature freed on its own turn has its Speed for the rest of it, less
    the movement it already spent. A no-op for any other creature, and while
    another source still holds its Speed at 0."""
    if entity_id != live.current_actor_id or live.movement_withheld == 0:
        return
    c = _find_combatant(live, entity_id)
    if c is None:
        return
    cap = _movement_cap(live, c)
    if cap == 0:
        return
    _update_combatant(live, entity_id, movement_remaining=min(cap, live.movement_withheld))
    live.movement_withheld = 0


#: SRD 5.2 Incapacitated — intents that spend NO action, Bonus Action or
#: Reaction and therefore stay legal: ending the turn, and plain movement
#: (Speed is governed separately — see ``_handle_move``'s speed gate).
_INCAPACITATED_ALLOWED_INTENTS: frozenset[str] = frozenset({"pass", "move", "drop_concentration"})


def _find_combatant(live: _LiveCombat, entity_id: str) -> Combatant | None:
    """Locate a combatant in the live initiative by entity id."""
    for c in live.initiative:
        if c.entity_id == entity_id:
            return c
    return None


def _fold_condition_onto_combatant(
    live: _LiveCombat,
    entity_id: str,
    condition: str,
    *,
    save_dc: int | None = None,
    source_effect_id: str | None = None,
) -> None:
    """Materialise a condition on **both** condition stores: the coarse
    ``live.active_conditions`` name set (what ``views.py`` shows a host) and
    ``Combatant.conditions``,
    the typed list every projection reads (speed, incapacitated gate, save
    auto-fail, attack rows).

    Writing both here — rather than leaving ``active_conditions`` to each
    caller — is what makes this helper safe to call from OUTSIDE the
    ``ConditionApplied`` fold (``start_combat``'s 0-HP hydration is one such
    caller). A caller that set only one store would leave the two views
    disagreeing, which is exactly the class of bug the condition-immunity gates
    exist to prevent. The ``active_conditions`` write is deliberately BEFORE the
    idempotence guard, so it still lands for a combatant that is unknown or
    already carries the typed entry — preserving the pre-existing
    unconditional-write semantics of the ``ConditionApplied`` branch of
    ``_emit``.

    Idempotent per condition name, or per name and ``source_effect_id`` when one
    is given (two monsters can hold one creature); implied conditions are NOT materialised —
    ``is_condition_active`` resolves ``CONDITION_IMPLIES`` from the names.

    ``save_dc`` / ``source_effect_id`` are optional keyword-only overrides for
    the newly-materialised ``ActiveCondition`` — C14's Grapple option threads
    the escape DC and the imposing effect's id here (via
    ``_impose_grapple``) so later escape attempts read the
    STORED DC rather than recomputing it. Every other call site (the generic
    ``ConditionApplied`` fold in ``_emit``, ``start_combat``'s 0-HP hydration)
    leaves both at their ``None`` default — unchanged behavior.
    """
    live.active_conditions.setdefault(entity_id, set()).add(condition)
    c = _find_combatant(live, entity_id)
    if c is None or any(
        ac.condition == condition and source_effect_id in (None, ac.source_effect_id)
        for ac in c.conditions
    ):
        return
    new = [
        *c.conditions,
        ActiveCondition(
            condition=condition,
            source_entity_id="implied:event",
            scope="combat",
            applied_round=live.round_number,
            save_dc=save_dc,
            source_effect_id=source_effect_id,
        ),
    ]
    for idx, slot in enumerate(live.initiative):
        if slot.entity_id == entity_id:
            live.initiative[idx] = slot.model_copy(update={"conditions": new})
            break
    _clamp_movement_budget(live, entity_id)
    _end_what_incapacitation_ends(live, entity_id, condition)


def _emit_condition_applied(live: _LiveCombat, target: Combatant, condition: ConditionType) -> bool:
    """Emit ``ConditionApplied`` for a condition an action applies (Shove's
    Prone, Hide's Invisible) unless the target is immune — SRD 5.2: "If you
    have Immunity to a damage type or a condition, it doesn't affect you in any
    way." Takes the ``Combatant`` directly: both callers already hold it, so
    there is no need for a second lookup. Returns whether the condition
    landed."""
    if is_condition_immune(target, condition):
        _LOGGER.info(
            "condition_immune_suppressed status=%s target_id=%s", condition, target.entity_id
        )
        return False
    _emit(live, ConditionApplied(target_id=target.entity_id, condition=condition))
    return True


def _end_what_incapacitation_ends(live: _LiveCombat, entity_id: str, condition: str) -> None:
    """What ``condition`` ends as it first lands on ``entity_id``, when it is
    Incapacitated or implies it (Paralyzed / Petrified / Stunned / Unconscious
    via ``CONDITION_IMPLIES``).

    Keyed to the condition's first materialisation on ``Combatant.conditions``,
    not a raw HP threshold. Two folds write that store, and whichever writes
    the condition first calls this, so it runs once however the condition
    arrives: ``_emit_apply_effect_applied`` for an effect's status (Hold
    Person's Paralyzed, whose ``ConditionApplied`` then finds the condition
    already there) and ``_fold_condition_onto_combatant`` for a bare
    ``ConditionApplied`` (0 HP's Unconscious).
    """
    if not is_condition_active(Condition.INCAPACITATED, [condition]):
        return
    # SRD 5.2 Incapacitated — "No Concentration. Your Concentration is broken."
    _drop_concentration(live, entity_id)
    # SRD 5.2 "Ending a Grapple" — "The condition also ends if the grappler has
    # the Incapacitated condition." Release every victim this newly
    # incapacitated combatant is grappling.
    _release_grapple_victims_of(live, entity_id)
    _end_rage_on_incapacitation(live, entity_id, condition)
    # SRD 5.2 Wild Shape: the form lasts "until you ... have the Incapacitated
    # condition".
    _end_wild_shape(live, entity_id, "incapacitated")


def _strip_condition_from_combatant(live: _LiveCombat, entity_id: str, condition: str) -> None:
    """Drop the ``Combatant.conditions`` entries named ``condition`` after a
    ``ConditionRemoved``.

    Multi-source stacking guard (same rule ``_emit_apply_effect_expired``
    honours): an entry bridged from an effect that is STILL active is kept —
    ``_drop_concentration`` emits one ``ConditionRemoved`` per condition its
    dropped effect installed, and that must not clear a condition another live
    effect keeps imposing. The invariant: ``live.active_conditions``'s coarse
    name for ``condition`` agrees with whether a typed entry for it survives.
    ``_emit`` discards that name before calling us, so the name is re-added
    whenever an entry survives, whether or not this filter dropped any.
    """
    c = _find_combatant(live, entity_id)
    if c is None or not any(ac.condition == condition for ac in c.conditions):
        return
    live_effect_ids = {eff.id for eff in live.active_effects.get(entity_id, [])}
    new = [
        ac
        for ac in c.conditions
        if ac.condition != condition
        or (ac.source_effect_id is not None and ac.source_effect_id in live_effect_ids)
        or _is_own_unconscious_entry(live, entity_id, ac)
    ]
    if len(new) != len(c.conditions):
        for idx, slot in enumerate(live.initiative):
            if slot.entity_id == entity_id:
                live.initiative[idx] = slot.model_copy(update={"conditions": new})
                break
    if any(ac.condition == condition for ac in new):
        live.active_conditions.setdefault(entity_id, set()).add(condition)


def _drop_concentration(
    live: _LiveCombat, caster_id: str, *, reason: EffectExpiryReason = "concentration_drop"
) -> None:
    """Cascade a concentration drop: ``ConcentrationDropped`` + per-target
    ``EffectExpired(reason=...)`` + ``ConditionRemoved`` for every
    condition the dropped effect installed.

    ``reason`` distinguishes a broken concentration ("concentration_drop")
    from the spell's own maximum duration running out ("duration"); the
    ``ConcentrationDropped`` marker fires either way.

    Reads the persistent ``live.concentration_chain[caster_id]`` (the
    caster's owned-effects-by-name map) and
    ``live.conditions_by_effect[(target_id, effect_name)]`` (the
    persistent effect→condition bijection the orchestrator maintains in
    lieu of the transient ``ctx.parent_chain``). Clears both on
    completion + removes any matching ``repeat_save_on_turn_end`` specs
    so a paralyzed target whose source effect is gone stops rolling
    end-of-turn saves on the next turn.

    Idempotent against an empty chain — calling on a non-concentrating
    caster is a no-op.
    """
    entries = list(live.concentration_chain.get(caster_id) or ())
    if not entries:
        return
    for target_id, effect_id, origin in entries:
        # ``ConcentrationDropped.effect_name`` carries the effect *id*
        # (``effect:<slug>``) — the single representation the rest of the
        # lifecycle uses: ``concentration_chain`` / ``conditions_by_effect`` key
        # on ``effect.id`` and ``_build_hydration_payload`` projects
        # ``existing_concentration[caster]["effect_name"] = concentration_effect_id``
        # (the id). Resolving the human-readable ``ActiveEffect.name`` here only
        # when the effect was still in ``active_effects`` produced two divergent
        # representations from one emit site; the id is canonical. The display
        # name rides ``ConcentrationDropped.name``.
        effect = _known_effect(live, target_id, effect_id, origin)
        _emit(
            live,
            ConcentrationDropped(
                target_id=caster_id,
                effect_name=effect_id,
                name=effect.name if effect is not None else None,
                source=effect.source if effect is not None else None,
            ),
        )
        _emit(
            live,
            EffectExpired(
                target_id=target_id,
                effect_id=effect_id,
                origin=origin,
                reason=reason,
            ),
        )
        identity = (target_id, effect_id, origin)
        conditions = live.conditions_by_effect.pop(identity, [])
        for cond in conditions:
            # Cast back to the literal type expected by ConditionRemoved.
            _emit(
                live,
                ConditionRemoved(
                    target_id=target_id,
                    condition=cond,
                ),
            )
        # Drop any pending repeat-save spec keyed off this expired effect.
        live.repeat_save_on_turn_end.pop(identity, None)
    live.concentration_chain.pop(caster_id, None)
    live.concentration_rounds_remaining.pop(caster_id, None)
    # Clear ``Combatant.concentration_effect_id`` so subsequent hydration
    # payloads project an empty ``existing_concentration`` for this
    # caster. The ``_writeback_concentration`` path only fires when the
    # caster is the active turn-actor, but damage-driven drops happen on
    # arbitrary turns — clear inline so the canonical session-state field
    # stays consistent with the lifecycle event stream.
    for idx, c in enumerate(live.initiative):
        if c.entity_id == caster_id and c.concentration_effect_id is not None:
            live.initiative[idx] = c.model_copy(update={"concentration_effect_id": None})
            break


# SRD 5.2 armor categories a creature can wear; a Shield is tracked
# separately (``Combatant.shield_equipped``). Keyed off the dataset's
# ``ArmorCategory`` so an unhandled category surfaces as a KeyError rather
# than a silently-dropped armor slug.
_BODY_ARMOR: Final[dict[ArmorCategory, WornArmor]] = {
    ArmorCategory.LIGHT: "light",
    ArmorCategory.MEDIUM: "medium",
    ArmorCategory.HEAVY: "heavy",
}
_MARTIAL_ARTS: Final = "martial-arts"


def _worn_armor(equipment: Sequence[str]) -> tuple[WornArmor | None, bool]:
    """Body armor category and Shield among ``equipment``: armor and Shields a
    host lists there are worn (the ``derive_sheet`` convention)."""
    loader = get_lib_loader()
    body: WornArmor | None = None
    shield = False
    for slug in equipment:
        armor = loader.get_armor(slug)
        if armor is None:
            continue
        if armor.armor_category == ArmorCategory.SHIELD:
            shield = True
        else:
            body = _BODY_ARMOR[armor.armor_category]
    return body, shield


def _martial_arts_active(c: Combatant) -> bool:
    """SRD 5.2 Martial Arts: "You gain the following benefits while you are
    unarmed or wielding only Monk weapons and you aren't wearing armor or
    wielding a Shield." The weapon half is checked per attack (``attack.py``);
    what the other hand holds is not modelled."""
    return (
        c.worn_armor is None
        and not c.shield_equipped
        and _MARTIAL_ARTS in _granted_feature_slugs(c)
    )


# ── Unarmed Strike: the Grapple option + escape ─────────────────────────────
#
# SRD 5.2 (Unarmed Strike, "Grapple"): "The target must succeed on a Strength
# or Dexterity saving throw (it chooses which), or it has the Grappled
# condition. The DC for the saving throw and any escape attempts equals 8
# plus your Strength modifier and Proficiency Bonus."
#
# A deterministic-choice policy, since the engine has no player-facing
# choice prompt: the target saves with whichever of STR/DEX
# has the higher save modifier (tie -> STR); the escaper picks Athletics vs
# Acrobatics by higher check modifier (tie -> Athletics/STR).
#
# Out of scope (BACKLOG.md): the size gate ("a creature can grapple
# no more than one size larger than itself"), the free-hand gate (SRD
# requires "a hand free") and dragging a grappled creature along: a grappler
# that moves out of range lets go (``_end_stretched_grapples``).


def _unarmed_option_dc(attacker: Combatant) -> int:
    """SRD 5.2 Unarmed Strike — Grapple / Shove: "The DC ... equals 8 plus
    your Strength modifier and Proficiency Bonus." Shared by both options.
    Martial Arts (Dexterous Attacks):
    "you can use your Dexterity modifier instead of your Strength modifier
    to determine the save DC"."""
    ability_mod = ability_modifier(attacker.strength)
    if _martial_arts_active(attacker):
        ability_mod = max(ability_mod, ability_modifier(attacker.dexterity))
    return 8 + ability_mod + proficiency_bonus_of(attacker)


#: ``ActiveEffect.flags`` key of a grapple: its range in feet.
_GRAPPLE_RANGE_FLAG: Final = "grapple_range_ft"


def _held_by(live: _LiveCombat, grappler_id: str, source: str) -> set[str]:
    """Whom ``grappler_id`` holds with ``source`` (``_impose_grapple``)."""
    origin = f"grapple:{source}:{grappler_id}"
    return {
        c.entity_id
        for c in live.initiative
        if c.is_alive and any(e.origin == origin for e in live.active_effects.get(c.entity_id, []))
    }


def _impose_grapple(
    live: _LiveCombat,
    grappler_id: str,
    target: Combatant,
    *,
    source: str,
    statuses: Sequence[ConditionType],
    escape_dc: int,
    range_ft: int,
    spared_from: str | None = None,
) -> None:
    """Grapple ``target``: one effect owning every one of ``statuses`` (Grappled
    first, then what the hold also causes), so they end together
    (``_end_grapple``). ``source`` is the slug of what grapples
    (``unarmed-strike`` or a stat-block action). The escape DC is stored on the
    ``ActiveCondition``, so ``escape_grapple`` reads it instead of recomputing
    it; that store is written here, and the ``ConditionApplied`` fold in
    ``_emit`` then finds it done."""
    target_id = target.entity_id
    landing = [c for c in statuses if not is_condition_immune(target, c, imposed=statuses)]
    effect = ActiveEffect(
        id=f"effect:grapple:{live.round_number}:{grappler_id}:{target_id}",
        name="Grappled",
        origin=f"grapple:{source}:{grappler_id}",
        target_id=target_id,
        statuses=set(landing),
        flags={_GRAPPLE_RANGE_FLAG: range_ft, _SPARED_FROM_FLAG: spared_from},
    )
    live.active_effects.setdefault(target_id, []).append(effect)
    for condition in landing:
        _fold_condition_onto_combatant(
            live, target_id, condition, save_dc=escape_dc, source_effect_id=effect.id
        )
        _emit(live, ConditionApplied(target_id=target_id, condition=condition))


def _end_grapple(live: _LiveCombat, victim_id: str, effect_id: str | None) -> None:
    """End the grapple that ``effect_id`` keeps on ``victim_id``, with everything
    it caused. The effect goes BEFORE the ``ConditionRemoved``:
    ``_strip_condition_from_combatant`` keeps an entry whose effect is still
    there. A condition something else keeps on the victim is not reported as
    ended."""
    effects = live.active_effects.get(victim_id, [])
    ended = next((e for e in effects if e.id == effect_id), None)
    if ended is not None:
        live.active_effects[victim_id] = [e for e in effects if e is not ended]
    for condition in sorted(ended.statuses if ended is not None else {"grappled"}):
        _strip_condition_from_combatant(live, victim_id, condition)
        victim = _find_combatant(live, victim_id)
        if victim is not None and condition not in _condition_names(victim):
            _emit(
                live,
                ConditionRemoved(target_id=victim_id, condition=cast(ConditionType, condition)),
            )


def _release_grapple_victims_of(live: _LiveCombat, grappler_id: str) -> None:
    """SRD 5.2 "Ending a Grapple" — "The condition also ends if the grappler
    has the Incapacitated condition." Called from
    ``_end_what_incapacitation_ends`` (beside the concentration drop) whenever
    ``grappler_id`` newly becomes Incapacitated, however the condition arrives,
    and when it dies or leaves: release every creature it has Grappled."""
    for victim in list(live.initiative):
        for effect in list(live.active_effects.get(victim.entity_id, [])):
            if (
                effect.origin.startswith("grapple:")
                and _origin_entity(effect.origin) == grappler_id
            ):
                _end_grapple(live, victim.entity_id, effect.id)
        if _condition_source_entity(live, victim, "grappled") == grappler_id:
            _end_grapple(live, victim.entity_id, None)


def _end_stretched_grapples(live: _LiveCombat, mover_id: str) -> None:
    """SRD 5.2 "Ending a Grapple": the condition ends "if the distance between
    the Grappled target and the grappler exceeds the grapple's range". Asked
    whenever ``mover_id``, either of the two, has moved."""
    for victim_id, effects in list(live.active_effects.items()):
        for effect in list(effects):
            range_ft = effect.flags.get(_GRAPPLE_RANGE_FLAG)
            grappler_id = _origin_entity(effect.origin)
            if range_ft is None or grappler_id is None or mover_id not in (victim_id, grappler_id):
                continue
            cells = live.actor_zone.get(grappler_id), live.actor_zone.get(victim_id)
            if cells[0] is None or cells[1] is None:
                continue
            if not live.topology.within_range(cells[0], cells[1], range_ft):
                _end_grapple(live, victim_id, effect.id)


def _end_webs_left(live: _LiveCombat, mover_id: str) -> None:
    """SRD 5.2 Web: "the Restrained condition while in the webs or until it breaks
    free". Asked whenever ``mover_id`` has moved, by a teleport or a push."""
    for effect in list(live.active_effects.get(mover_id, [])):
        if (
            "restrained" not in effect.statuses
            or effect.source is None
            or effect.source.id != "web"
        ):
            continue
        # The area is reported right before the effects of whoever failed in it. Its
        # source is the spell, or whichever item cast it.
        caught = next(
            (
                n
                for n, e in reversed(list(enumerate(live.event_log)))
                if isinstance(e, EffectApplied)
                and (e.effect.id, e.effect.target_id) == (effect.id, mover_id)
            ),
            0,
        )
        webs = next(
            (e for e in reversed(live.event_log[:caught]) if isinstance(e, AreaTargeted)), None
        )
        if webs is None or mover_id not in webs.affected_ids:
            continue
        cube = AreaTemplate(webs.shape, "cube", webs.size_ft, "target", includes_origin=True)
        if live.actor_zone.get(mover_id) not in area_cells(live.topology, cube, webs.origin, None):
            identity = (mover_id, effect.id, effect.origin)
            for spec in live.repeat_save_on_turn_end.get(identity, []):
                _end_hold(live, identity, spec, reason="moved")


def _resolve_grapple_save_ability(target: Combatant) -> Ability:
    """The target saves with whichever of STR/DEX has
    the higher save modifier (tie -> STR)."""
    str_total = save_modifier(target, "str").total
    dex_total = save_modifier(target, "dex").total
    return "str" if str_total >= dex_total else "dex"


def _roll_unarmed_option_save(
    live: _LiveCombat,
    attacker: Combatant,
    target: Combatant,
    option: Literal["grapple", "shove"],
) -> SaveRolled:
    """SRD 5.2 Unarmed Strike — Grapple/Shove: the shared save roll both
    options make against ``_unarmed_option_dc(attacker)``. Extracted
    out of ``_handle_grapple``/``_handle_shove`` (byte-identical
    behaviour, same draw order, same emitted ``SaveRolled`` fields) so a
    future save-logic change lands once, not twice.

    Rolls through the same primitives ``_run_end_of_turn_saves`` uses
    outside the activity walk (auto-fail conditions + exhaustion penalty
    come free; no advantage source of its own — a plain D20 Test), so
    Paralyzed/Stunned/Petrified/Unconscious targets auto-fail with zero
    draws. A deterministic-choice policy, since the engine has no
    player-facing choice prompt: the target saves with
    whichever of STR/DEX has the higher save modifier (tie -> STR), via
    ``_resolve_grapple_save_ability``.

    Emits the ``SaveRolled`` event and returns it so callers can branch on
    ``.succeeded`` (and read back the resolved ``.dc``) without recomputing
    either.

    This save bypasses ``activities/save_primitive.roll_save``
    just like the repeat save and concentration check, so it never saw the
    C18 Legendary Resistance conversion — an armed target would be
    grappled/shoved on a failed save with its armed use silently leaking
    into a LATER save. Wired via the shared
    ``_consume_armed_legendary_resistance`` helper, BEFORE the caller
    (``_handle_grapple``/``_handle_shove``) branches on the outcome, so
    ``SaveRolled`` carries the final (possibly converted) result;
    ``LegendaryResistanceUsed`` follows it."""
    target_id = target.entity_id
    dc = _unarmed_option_dc(attacker)
    ability = _resolve_grapple_save_ability(target)
    save_proj = project_passive_save_modifiers(_condition_names(target))
    ability_upper = ability.upper()
    if ability_upper in save_proj.get("passive_save_auto_fail", []):
        roll_total, succeeded = 0, False
        mode: AdvantageMode = "normal"
        natural: int | None = None
        roll_modifier = 0
        roll_sources: list[AdvantageSource] = []
        causes: list[str] = []
        dice: list[int] = []
    else:
        modifier = save_modifier(target, ability).total + d20_test_penalty(target.conditions)
        dis: tuple[AdvantageSource, ...] = (
            ("condition:target",) if ability_upper in save_proj.get("passive_save_dis", []) else ()
        )
        sources = AdvantageSources(disadvantage=dis, causes=("Restrained",) if dis else ())
        roll = roll_d20_test(live.rng, modifier, sources)
        roll_total, succeeded = roll.total, roll.total >= dc
        mode, natural, roll_modifier = roll.mode, roll.kept, roll.modifier
        roll_sources = list(roll.sources)
        causes = list(roll.causes)
        dice = list(roll.dice)
    lr_remaining = None if succeeded else _consume_armed_legendary_resistance(live, target)
    if lr_remaining is not None:
        succeeded = True
    event = SaveRolled(
        target_id=target_id,
        ability=ability,
        dc=dc,
        roll_total=roll_total,
        succeeded=succeeded,
        advantage=mode,
        natural=natural,
        modifier=roll_modifier,
        sources=roll_sources,
        causes=causes,
        dice=dice,
        source_entity_id=attacker.entity_id,
        source_id=f"contest:{option}",
        cause="contest",
    )
    _emit(live, event)
    if lr_remaining is not None:
        _emit_legendary_resistance_used(live, target_id, lr_remaining)
    return event


def _after_unarmed_option(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """What follows a Grapple or a Shove. SRD 5.2 Unarmed Strike: "Whenever you use
    your Unarmed Strike, choose one of the following options", so it was one attack of
    the Attack action, and the turn goes on or ends as after any other."""
    if not _attack_action_is_spent(live, _current_actor(live)) or _bonus_unarmed_strike_open(
        live, actor_id, intent, get_lib_loader().get_weapon(_UNARMED_STRIKE)
    ):
        _keep_turn(live)
        return
    _end_action(live, actor_id, intent)


def _handle_grapple(live: _LiveCombat, attacker: Combatant, intent: PlayerIntent) -> None:
    """SRD 5.2 Unarmed Strike — Grapple. Rolls the target's save via
    ``_roll_unarmed_option_save`` (shared with ``_handle_shove`` — auto-fail
    conditions + exhaustion penalty come free; no advantage source of its
    own — a plain D20 Test), so Paralyzed/Stunned/Petrified/Unconscious
    targets auto-fail with zero draws. On failure, applies the engine-owned
    Grappled condition with the escape DC + source effect stored on the
    ``ActiveCondition`` (see ``_impose_grapple``) — unless
    the target is immune to it (``is_condition_immune``: the Ghost). The
    attack is already spent (budget consumed by the caller); Grapple
    resolves no other activities (``_after_unarmed_option``)."""
    assert intent.target_id is not None  # narrowed by the range gate above
    target_id = intent.target_id
    target = _find_combatant(live, target_id)
    assert target is not None  # narrowed by the range gate above
    save = _roll_unarmed_option_save(live, attacker, target, "grapple")
    if not save.succeeded:
        if is_condition_immune(target, "grappled"):
            _LOGGER.info(
                "condition_immune_suppressed status=%s target_id=%s", "grappled", target_id
            )
        elif target_id not in _held_by(live, attacker.entity_id, "unarmed-strike"):
            _impose_grapple(
                live,
                attacker.entity_id,
                target,
                source="unarmed-strike",
                statuses=["grappled"],
                escape_dc=save.dc,
                range_ft=attacker.melee_reach_ft,
            )
    _after_unarmed_option(live, attacker.entity_id, intent)


# SRD 5.2 Unarmed Strike, "Shove": "The target must succeed on a Strength or
# Dexterity saving throw (it chooses which), or you either push it 5 feet
# away or cause it to have the Prone condition. The DC for the saving throw
# equals 8 plus your Strength modifier and Proficiency Bonus. This shove is
# possible only if the target is no more than one size larger than you."
#
# Reuses Grapple's save shape byte-for-byte (``_unarmed_option_dc``, the
# higher-of-STR/DEX target save via ``_resolve_grapple_save_ability``, the
# ``_run_end_of_turn_saves``-style auto-fail/exhaustion machinery) — only the
# on-failure OUTCOME differs, per the shover's pre-declared
# ``intent.shove_push`` choice (no player-facing choice prompt exists at
# this seam, so the choice rides the intent).
#
# Out of scope (BACKLOG.md): the size gate ("no more than one size
# larger than you").


def _handle_shove(live: _LiveCombat, attacker: Combatant, intent: PlayerIntent) -> None:
    """SRD 5.2 Unarmed Strike — Shove. Rolls the target's save via the same
    ``_roll_unarmed_option_save`` helper ``_handle_grapple`` uses (auto-fail
    conditions + exhaustion penalty come free; no advantage source of its
    own — a plain D20 Test). On failure: Prone (default; withheld from a
    creature immune to it, ``_emit_condition_applied``) or a 5-ft forced push
    away from the shover, per ``intent.shove_push``. No damage either way.
    The attack is already spent (budget consumed by the caller); Shove
    resolves no other activities (``_after_unarmed_option``)."""
    assert intent.target_id is not None  # narrowed by the range gate above
    target_id = intent.target_id
    target = _find_combatant(live, target_id)
    assert target is not None  # narrowed by the range gate above
    save = _roll_unarmed_option_save(live, attacker, target, "shove")
    if not save.succeeded:
        if intent.shove_push:
            origin_cell = live.actor_zone.get(attacker.entity_id)
            assert origin_cell is not None  # the attacker is on the live grid
            push_combatant(live, target_id, origin_cell=origin_cell, distance_ft=5)
        else:
            _emit_condition_applied(live, target, "prone")
    _after_unarmed_option(live, attacker.entity_id, intent)


def _escapable_grapple(current: Combatant) -> ActiveCondition | None:
    """The Grappled entry an escape rolls against: the first one storing an
    escape DC. Only a Grapple stores one; a Grappled an effect imposes (a
    seeded one, or one still kept by another effect after the grapple ends)
    carries none, so it gives an escape nothing to roll against."""
    return next(
        (ac for ac in current.conditions if ac.condition == "grappled" and ac.save_dc is not None),
        None,
    )


class _Hold(NamedTuple):
    """What an action can free a creature from: the way out, and the entry of
    ``_LiveCombat.repeat_save_on_turn_end`` it ends, ``None`` for a grapple."""

    way: WayOut
    spell: tuple[tuple[str, str, str], dict[str, Any]] | None


def _ways_out(live: _LiveCombat, held: Combatant) -> list[_Hold]:
    """What an action can free ``held`` from, a grapple first.

    SRD 5.2 "Ending a Grapple": the escaper picks Athletics or Acrobatics, by
    whichever check modifier is higher (tie -> Athletics). The escape DC is the
    STORED one, never recomputed: the grappler's Strength may have changed since."""
    holds: list[_Hold] = []
    if (grapple := _escapable_grapple(held)) is not None:
        athletics, acrobatics = (
            check_modifier(held, "str", "athletics").total,
            check_modifier(held, "dex", "acrobatics").total,
        )
        ability: Ability = "str" if athletics >= acrobatics else "dex"
        skill = "athletics" if athletics >= acrobatics else "acrobatics"
        way = WayOut(None, ability, skill, grapple.save_dc, by_itself=True, by_others=False)
        holds.append(_Hold(way, None))
    for identity, spec in _endings_of(live, held.entity_id):
        ending: SpellEnding | None = spec.get("ending")
        if ending is None:
            continue
        check, others = ending.check, ending.by_others
        repeats = ending.save is not None and "action" in ending.save.when
        if check is not None:
            way = WayOut(
                spec["spell_id"],
                cast(Ability, check.ability),
                SKILL_CODE_TO_SLUG[check.skill],
                check.dc or spec["dc"],
                by_itself=True,
                by_others=others,
            )
        elif repeats:
            way = WayOut(
                spec["spell_id"], spec["ability"], None, spec["dc"], by_itself=True, by_others=False
            )
        elif others:
            way = WayOut(spec["spell_id"], None, None, None, by_itself=False, by_others=True)
        else:
            continue
        holds.append(_Hold(way, (identity, spec)))
    return holds


def _own_way_out(live: _LiveCombat, held: Combatant) -> _Hold | None:
    """What ``escape_grapple`` tries: the first of ``held``'s holds that it can end."""
    return next((hold for hold in _ways_out(live, held) if hold.way.by_itself), None)


def _way_out_for_another(live: _LiveCombat, actor_id: str, target_id: str | None) -> _Hold | None:
    """What ``actor_id``'s Help frees a creature within 5 feet from, one that isn't its
    enemy: SRD 5.2 Sleep, "someone within 5 feet of it takes an action to shake it out of
    the spell's effect"."""
    target = _find_combatant(live, target_id or "")
    if (
        target is None
        or target.entity_id == actor_id
        or _is_enemy(live, actor_id, target.entity_id)
    ):
        return None
    return next((hold for hold in _ways_out(live, target) if hold.way.by_others), None)


def _named_escape(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> PlayerIntent:
    """An ``escape_grapple`` with the spell it is from in ``spell_id``, which stays empty
    for a grapple; every other intent as it is. Raises
    ``IntentRejectedError("target_invalid")`` for an actor that nothing holds."""
    if intent.intent_type != "escape_grapple":
        return intent
    hold = _own_way_out(live, current)
    if hold is None:
        raise IntentRejectedError(
            "target_invalid",
            f"actor_id={current.entity_id!r} is not Grappled by a grapple with an escape DC, nor "
            "held by a spell that an action ends; nothing to escape",
        )
    return intent.model_copy(update={"spell_id": hold.way.spell_id})


def _escape_hold(live: _LiveCombat, monster: Combatant) -> bool:
    """A creature the engine plays spends its action on getting free of the grapple or the
    spell that holds it (``_own_way_out``), if one does. Whether it tried."""
    hold = _own_way_out(live, monster)
    if hold is None or not monster.action_available:
        return False
    _update_combatant(live, monster.entity_id, action_available=False)
    _emit(
        live,
        IntentSubmitted(
            actor_id=monster.entity_id, intent_type="escape_grapple", spell_id=hold.way.spell_id
        ),
    )
    _break_free(live, monster, hold)
    return True


def _break_free(live: _LiveCombat, actor: Combatant, hold: _Hold) -> None:
    """``actor``'s action against ``hold``, on itself or on somebody beside it: the check
    or the save it takes, and the end of the hold on a success. Poisoned, and Frightened
    while its source is in sight, roll the check at Disadvantage
    (``_condition_check_sources``)."""
    way, spell = hold
    if spell is not None and way.ability is not None and way.skill is None:
        _repeat_save(live, *spell)
        return
    if way.ability is not None and way.skill is not None:
        assert way.dc is not None  # every check has one
        modifier = check_modifier(actor, way.ability, way.skill).total
        if not _roll_skill_check(live, actor, way.ability, way.skill, modifier, dc=way.dc):
            return
    if spell is not None:
        _end_hold(live, *spell)
    elif (grapple := _escapable_grapple(actor)) is not None:
        _end_grapple(live, actor.entity_id, grapple.source_effect_id)


def _roll_skill_check(
    live: _LiveCombat, current: Combatant, ability: str, skill: str, modifier: int, *, dc: int
) -> bool:
    """One ability check of an action, reported; whether it succeeded."""
    # SRD 5.2 Exhaustion — "the roll is reduced by 2 times your Exhaustion
    # level" on EVERY D20 Test, ability checks included. The grapple SAVE
    # already threads this (mirroring ``_run_end_of_turn_saves``); the
    # escape check must too.
    modifier += d20_test_penalty(current.conditions)
    roll = roll_d20_test(live.rng, modifier, _condition_check_sources(live, current))
    succeeded = roll.total >= dc
    _emit(
        live,
        CheckRolled(
            actor_id=current.entity_id,
            ability=ability,
            skill=skill,
            dc=dc,
            roll_total=roll.total,
            succeeded=succeeded,
            advantage=roll.mode,
            natural=roll.kept,
            modifier=roll.modifier,
            sources=list(roll.sources),
            causes=list(roll.causes),
            dice=list(roll.dice),
        ),
    )
    return succeeded


def _dispatch_simple_turn_ending_intent(
    live: _LiveCombat, current: Combatant, actor_id: str, intent: PlayerIntent
) -> bool:
    """Route the turn-ending intents that resolve no activities of their own
    — Dodge, Help, Grapple, Shove, ``escape_grapple`` — to their handlers and
    report whether one fired. Every gate (5-ft reach / Grappled-state) has
    already run in ``submit_player_intent`` before this is reached.
    Collapsing the dispatch into one call site (mirrors ``_dispatch_turn_
    nonending_intent``'s shape) keeps that function's cyclomatic complexity
    under the lint ceiling."""
    if intent.intent_type == "dodge":
        _set_dodging(live, actor_id)
        _end_action(live, actor_id, intent)
        return True
    if intent.intent_type == "help":
        assert intent.target_id is not None  # mypy: narrowed by the gate above
        if _help_stabilizes(live, actor_id, intent):
            medicine = check_modifier(current, "wis", "medicine").total
            if _roll_skill_check(live, current, "wis", "medicine", medicine, dc=10):
                _emit(live, Stabilized(target_id=intent.target_id))
        elif (hold := _way_out_for_another(live, actor_id, intent.target_id)) is not None:
            _break_free(live, current, hold)
        else:
            live.help_grants.setdefault(intent.target_id, []).append(actor_id)
        _end_action(live, actor_id, intent)
        return True
    if intent.intent_type == "grapple":
        _handle_grapple(live, current, intent)
        return True
    if intent.intent_type == "shove":
        _handle_shove(live, current, intent)
        return True
    if intent.intent_type == "escape_grapple":
        hold = _own_way_out(live, current)
        assert hold is not None  # ``_named_escape``
        _break_free(live, current, hold)
        _end_action(live, actor_id, intent)
        return True
    return False


_CUNNING_ACTION: Final = "cunning-action"


def _require_cunning_action(
    current: Combatant, action: Literal["Dash", "Disengage", "Hide"]
) -> None:
    """SRD 5.2 Cunning Action (Rogue 2): "On your turn, you can take one of the
    following actions as a Bonus Action: Dash, Disengage, or Hide." Taking
    ``action`` as a Bonus Action needs the feature among the granted ones —
    each class at its own level, so neither a Rogue 1 nor a non-Rogue has it —
    and an unspent Bonus Action; else ``IntentRejectedError("no_action_economy")``."""
    actor_id = current.entity_id
    if _CUNNING_ACTION not in _granted_feature_slugs(current):
        raise IntentRejectedError(
            "no_action_economy",
            f"actor_id={actor_id!r} cannot {action} as a Bonus Action without Cunning Action",
        )
    if not current.bonus_action_available:
        raise IntentRejectedError(
            "no_action_economy",
            f"actor_id={actor_id!r} has no Bonus Action remaining for Cunning Action {action}",
        )


# Cunning Action's activities (Foundry ids) -> the action each takes.
_CUNNING_ACTION_ACTIVITIES: Final[Mapping[str, Literal["dash", "disengage", "hide"]]] = {
    "NtS3iThuWWwm8O62": "dash",
    "AeCciDTvw3kS583a": "disengage",
    "NiI5qEhg9TepZxMh": "hide",
}


def _cunning_action_intent(current: Combatant, intent: PlayerIntent) -> PlayerIntent | None:
    """A ``use_feature`` of a granted Cunning Action's Dash, Disengage or Hide
    activity, as the ``dash`` / ``disengage`` / ``hide`` intent with
    ``use_bonus_action``: the same handlers, gates and events as those intents,
    each paid with the Bonus Action. ``None`` for
    every other intent, and for a Cunning Action the actor lacks, which the
    ``use_feature`` path refuses."""
    if intent.intent_type != "use_feature" or intent.feature_id != _CUNNING_ACTION:
        return None
    action = _CUNNING_ACTION_ACTIVITIES.get(intent.activity_id or "")
    if action is None or _CUNNING_ACTION not in _granted_feature_slugs(current):
        return None
    return intent.model_copy(
        update={
            "intent_type": action,
            "use_bonus_action": True,
            "feature_id": None,
            "activity_id": None,
        }
    )


def _disengage_as_bonus_action(live: _LiveCombat, current: Combatant) -> None:
    """Cunning Action's Disengage: the Bonus Action instead of the Action, with
    the same effect — movement provokes no Opportunity Attacks for the rest of
    the turn."""
    _require_cunning_action(current, "Disengage")
    _update_combatant(
        live, current.entity_id, bonus_action_available=False, disengaging_this_turn=True
    )
    _emit(live, IntentSubmitted(actor_id=current.entity_id, intent_type="disengage"))


def _handle_dash(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> None:
    """SRD §Combat — Dash: double the actor's movement budget for this turn.

    Adds ``base_speed`` to ``movement_remaining`` and consumes either the
    Action (default; the Action path pays with the base Action, else an
    Action Surge extra action) or the Bonus Action (Cunning Action, when
    ``intent.use_bonus_action`` is True). Dash does NOT advance the turn.
    Emits ``IntentSubmitted`` then ``DashTaken``.

    Rejections raise ``IntentRejectedError("no_action_economy")``:
      * ``use_bonus_action=True`` without Cunning Action among the granted
        features (``_require_cunning_action``)
      * the chosen budget slot is already spent
    """
    actor_id = current.entity_id
    budget_consumed: Literal["action", "bonus_action"]
    if intent.use_bonus_action:
        _require_cunning_action(current, "Dash")
        budget_consumed = "bonus_action"
    elif not (current.action_available or _extra_action_funds(current, "dash")):
        raise IntentRejectedError(
            "no_action_economy",
            f"actor_id={actor_id!r} has no Action remaining for Dash",
        )
    else:
        budget_consumed = "action"

    # SRD 5.2 Dash adds the creature's (current) Speed; a Speed of 0 "can't increase".
    new_movement = current.movement_remaining + _effective_speed(current, live)
    payment: dict[str, Any] = (
        {"bonus_action_available": False}
        if budget_consumed == "bonus_action"
        else _action_payment(current, "dash")
    )
    for idx, c in enumerate(live.initiative):
        if c.entity_id == actor_id:
            live.initiative[idx] = c.model_copy(
                update={**payment, "movement_remaining": new_movement}
            )
            break
    live.dashes_this_turn += 1
    _emit(live, IntentSubmitted(actor_id=actor_id, intent_type="dash"))
    _emit(
        live,
        DashTaken(
            actor_id=actor_id,
            doubled_movement_remaining=new_movement,
            budget_consumed=budget_consumed,
        ),
    )


def _handle_drop_concentration(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> None:
    """SRD 5.2 §Concentration — "The creator can end Concentration at any
    time (no action required)." (Foundry actor.mjs:1065-1108
    ``endConcentration``: callable at any time, no action-economy gate.)

    Emits ``IntentSubmitted`` then cascades the drop via
    ``_drop_concentration``. Touches NO Action / Bonus Action / Reaction /
    movement budget and keeps the actor on turn. Idempotent: a caster with
    no active concentration gets only the ``IntentSubmitted`` marker.
    """
    _emit(
        live,
        IntentSubmitted(actor_id=current.entity_id, intent_type="drop_concentration"),
    )
    _drop_concentration(live, current.entity_id)


def _walled_off_from_enemies(live: _LiveCombat, entity_id: str) -> bool:
    """A wall or other solid thing stands between ``entity_id`` and every
    living enemy: Total Cover from each (SRD 5.2 §Point of Origin: "To block a
    line, an obstruction must provide Total Cover"). False with no enemy left
    to be behind cover from."""
    cell = live.actor_zone.get(entity_id)
    if cell is None:
        return False
    allies = _allied_ids(live, entity_id)
    enemy_cells = [
        zone
        for c in live.initiative
        if c.is_alive
        and c.entity_id not in allies
        and (zone := live.actor_zone.get(c.entity_id)) is not None
    ]
    return bool(enemy_cells) and not any(
        live.topology.has_line_of_sight(zone, cell) for zone in enemy_cells
    )


def _handle_hide(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> None:
    """SRD 5.2 §Actions in Combat — Hide.

    *"You must succeed on a DC 15 Dexterity (Stealth) check while you're
    Heavily Obscured or behind Three-Quarters Cover or Total Cover, and
    you must be out of any enemy's line of sight... On a successful
    check, you have the Invisible condition while hidden."*

    The plain Hide costs NO Action-economy budget at all — the same zero-cost,
    turn-keeping shape as ``_handle_drop_concentration``. The SRD actually
    costs an Action; this divergence is deliberately UNENFORCED pending
    strict Attack-action accounting (an Action-consuming Hide would make a
    hide-then-attack turn impossible against the hard Action gate the first
    attack swing enforces) — see BACKLOG.md.

    Gate: the hider's own cell must be behind Three-Quarters/Total cover,
    Heavily Obscured, or in Darkness (SRD 5.2 §Vision and Light glossary:
    "An area of darkness is Heavily Obscured."), or a wall must stand between
    the hider and every enemy (``_walled_off_from_enemies``). The
    "out of any enemy's line of sight" conjunct then scans every living,
    non-Incapacitated hostile via ``_combatant_can_see`` — but ONLY when
    the hider's cell cover is not already Three-Quarters/Total, since
    per-cell cover is omnidirectional and already breaks every enemy's
    line of sight (SRD 5.2 §Cover). A failed gate raises
    ``IntentRejectedError("target_invalid")`` with NO d20 draw (zero
    stream perturbation on rejection).

    The Stealth check carries the hider's Poisoned / Frightened
    Disadvantage (``_condition_check_sources``).

    On success (unless the hider is immune to Invisible): emits
    ``ConditionApplied(condition="invisible")`` (the C12
    Invisible wiring already grants the hider's next attack Advantage and
    imposes Disadvantage on attacks against it) and records the hider in
    ``live.hidden_entities`` so the break-on-attack /
    break-on-verbal-cast hooks (attack path / cast_spell path) can end it.
    The found-DC / check total is intentionally NOT stored — Search
    (the SRD's "an enemy finds you" break clause) is a host concern out
    of this engine's scope.

    Cunning Action's Hide (``intent.use_bonus_action``, which a
    ``use_feature`` of its Hide activity sets) spends the Bonus Action once the
    gates pass: SRD 5.2 Cunning Action, "you can take one of the following
    actions as a Bonus Action: Dash, Disengage, or Hide". Without Cunning
    Action or with the Bonus Action spent it raises
    ``IntentRejectedError("no_action_economy")`` before any draw.

    One Hide attempt per turn. Zero-cost + turn-
    keeping with no repeat gate would otherwise let a host loop ``hide``
    against the DC 15 check until it lands. A SECOND attempt this turn
    raises ``IntentRejectedError("no_action_economy")`` before the cover
    gate even runs — zero draws either way.
    """
    actor_id = current.entity_id
    if intent.use_bonus_action:
        _require_cunning_action(current, "Hide")
    if current.hide_attempted_this_turn:
        raise IntentRejectedError(
            "no_action_economy",
            f"actor_id={actor_id!r} has already attempted Hide this turn",
        )
    cell = live.actor_zone.get(actor_id)
    cover = live.topology.cover_on_cell(cell) if cell is not None else "none"
    obscurement = live.topology.obscurement_on_cell(cell) if cell is not None else "none"
    light = live.topology.light_on_cell(cell) if cell is not None else "bright"
    if (
        cover not in ("three_quarters", "total")
        and obscurement != "heavy"
        and light != "dark"
        and not _walled_off_from_enemies(live, actor_id)
    ):
        raise IntentRejectedError(
            "target_invalid",
            f"actor_id={actor_id!r} is not behind Three-Quarters/Total cover, "
            "Heavily Obscured, or in Darkness: Hide requires one of those",
        )

    # C16b — "you must be out of any enemy's line of sight".
    # Per-cell cover is omnidirectional, so Three-Quarters/Total cover on the
    # hider's cell already breaks every enemy's line; the conjunct bites only
    # for a hider relying on obscurement/darkness alone.
    if cover not in ("three_quarters", "total"):
        hider_side = _allied_ids(live, actor_id)
        for hostile in live.initiative:
            if hostile.entity_id in hider_side or not hostile.is_alive:
                continue
            if conditions_block_actions(_condition_names(hostile)):
                continue
            if _combatant_can_see(live, hostile, current):
                raise IntentRejectedError(
                    "target_invalid",
                    f"actor_id={actor_id!r} is within line of sight of {hostile.entity_id!r}: "
                    "Hide requires being out of every enemy's line of sight",
                )

    # F3 — this attempt has cleared the cover gate and is now committed to
    # rolling; record it BEFORE the roll so a same-turn retry (success or
    # failure) is rejected regardless of this attempt's outcome.
    _set_hide_attempted(live, actor_id)
    if intent.use_bonus_action:
        _update_combatant(live, actor_id, bonus_action_available=False)

    _emit(
        live,
        IntentSubmitted(actor_id=actor_id, intent_type="hide"),
    )

    modifier = check_modifier(current, "dex", "stealth").total + d20_test_penalty(
        current.conditions
    )
    roll = roll_d20_test(live.rng, modifier, _condition_check_sources(live, current))
    dc = 15
    succeeded = roll.total >= dc
    _emit(
        live,
        CheckRolled(
            actor_id=actor_id,
            ability="dex",
            skill="stealth",
            dc=dc,
            roll_total=roll.total,
            succeeded=succeeded,
            advantage=roll.mode,
            natural=roll.kept,
            modifier=roll.modifier,
            sources=list(roll.sources),
            causes=list(roll.causes),
            dice=list(roll.dice),
        ),
    )
    if succeeded and _emit_condition_applied(live, current, "invisible"):
        live.hidden_entities.add(actor_id)


def _handle_stand_up(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> None:
    """SRD 5.2 Prone, "Restricted Movement": *"you can spend an amount of
    movement equal to half your Speed (round down) to right yourself and
    thereby end the condition. If your Speed is 0, you can't right
    yourself."*

    Touches NO Action/Bonus Action budget (turn-KEEPING, like Hide/Dash) —
    only movement. Gates, in order: the actor must be Prone
    (``IntentRejectedError("target_invalid")``, mirrors ``_reject_invalid_
    escape_grapple_actor``'s "nothing to do this from" shape); effective
    Speed must be nonzero (``"speed_zero"``); the remaining movement budget
    must cover half Speed, rounded down (``"insufficient_movement"``). Every
    rejection draws no dice and leaves the Prone condition (and movement
    budget) untouched. On success, decrements ``movement_remaining`` by the
    cost and emits ``IntentSubmitted``, then ``ConditionRemoved(prone)``
    through ``_emit`` — a plain fold, since Prone (unlike Grappled) carries no
    stored ``save_dc``."""
    del intent  # stand_up carries no target/spell/item fields.
    actor_id = current.entity_id
    if not any(ac.condition == "prone" for ac in current.conditions):
        raise IntentRejectedError(
            "target_invalid",
            f"actor_id={actor_id!r} is not Prone; nothing to stand up from",
        )
    speed = _effective_speed(current, live)
    if speed == 0:
        raise IntentRejectedError(
            "speed_zero",
            f"actor_id={actor_id!r} has Speed 0; can't right themself (SRD 5.2 Prone)",
        )
    cost = speed // 2
    if current.movement_remaining < cost:
        raise IntentRejectedError(
            "insufficient_movement",
            f"actor_id={actor_id!r} has {current.movement_remaining} ft remaining, "
            f"needs {cost} ft (half Speed) to stand up",
        )
    _update_combatant(live, actor_id, movement_remaining=current.movement_remaining - cost)
    _emit(live, IntentSubmitted(actor_id=actor_id, intent_type="stand_up"))
    _emit(live, ConditionRemoved(target_id=actor_id, condition="prone"))


def _stand_monster_up(live: _LiveCombat, current: Combatant) -> Combatant:
    """A Prone creature the engine plays rights itself as its turn begins, when
    it can act and has the movement (``_handle_stand_up`` states the rule). On
    its feet it attacks without the Disadvantage of Prone and walks as far on
    the movement left as it would have crawled on all of it. Emits
    ``ConditionRemoved`` alone: the turn's one ``IntentSubmitted`` names what it
    came to. Returns ``current`` as it is now."""
    names = _condition_names(current)
    speed = _effective_speed(current, live)
    if (
        "prone" not in names
        or not current.is_alive
        or current.hp_current <= 0
        or conditions_block_actions(names)
        or speed == 0
        or current.movement_remaining < speed // 2
    ):
        return current
    _update_combatant(
        live, current.entity_id, movement_remaining=current.movement_remaining - speed // 2
    )
    _emit(live, ConditionRemoved(target_id=current.entity_id, condition="prone"))
    return _current_actor(live)


def _break_hide_on_attack_or_verbal_cast(
    live: _LiveCombat,
    current: Combatant,
    intent: PlayerIntent,
    cast_spell: Spell | None,
) -> None:
    """SRD 5.2 Hide's break clause, the "attack roll" and "Verbal component"
    conjuncts: ends the hider's Invisible condition the instant they make
    an attack roll (any swing, main-hand or off-hand) or cast a spell whose
    typed ``components`` carry ``SpellComponent.VOCAL``. No-op for a
    non-hidden actor or any other intent kind. The loud-sound / found-by-
    Search break clauses are out of this engine's scope (host/Search
    concern); see ``_handle_hide``'s docstring.
    """
    if current.entity_id not in live.hidden_entities:
        return
    breaks = intent.intent_type == "attack" or (
        intent.intent_type == "cast_spell"
        and cast_spell is not None
        and SpellComponent.VOCAL in cast_spell.components
    )
    if breaks:
        _break_hide(live, current.entity_id)


def _break_hide(live: _LiveCombat, entity_id: str) -> None:
    """SRD 5.2 Hide: end the Invisible condition a successful Hide gave
    ``entity_id`` ("the condition ends on you immediately after ... you make
    an attack roll"); a no-op for a creature that isn't hidden."""
    if entity_id not in live.hidden_entities:
        return
    _emit(live, ConditionRemoved(target_id=entity_id, condition="invisible"))
    live.hidden_entities.discard(entity_id)


def _handle_disengage(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> None:
    """SRD §Actions in Combat, Disengage — *"Your movement doesn't provoke
    Opportunity Attacks for the rest of the turn."*

    Consumes the Action — or, with ``intent.use_bonus_action``, the Bonus
    Action through Cunning Action (``_disengage_as_bonus_action``) — and sets
    ``disengaging_this_turn`` so ``_opportunity_attackers`` lets no one, on
    either side, make an opportunity attack against it for the rest of the
    turn. Does NOT advance the turn (mirrors Dash) so a
    same-turn Disengage→Move sequence works. Rejects with
    ``IntentRejectedError("no_action_economy")`` when neither the Action nor
    an Action Surge extra action is left, or when the Bonus Action is asked
    for without Cunning Action.
    """
    if intent.use_bonus_action:
        _disengage_as_bonus_action(live, current)
        return
    actor_id = current.entity_id
    payment = _action_payment(current, "disengage")
    if not payment:
        raise IntentRejectedError(
            "no_action_economy",
            f"actor_id={actor_id!r} has no Action remaining for Disengage",
        )
    for idx, c in enumerate(live.initiative):
        if c.entity_id == actor_id:
            live.initiative[idx] = c.model_copy(update={**payment, "disengaging_this_turn": True})
            break
    _emit(live, IntentSubmitted(actor_id=actor_id, intent_type="disengage"))


# The move_mark seam must align with the effect the typed cast emits. The typed
# Hunter's Mark PassiveEffect is named "Hunter's Mark", so the resolver
# synthesizes ``ActiveEffect.id = effect:hunter's_mark`` (via
# ``_effect_id_from_name``). The concentration-chain lookup matches on this id, so
# move_mark's identity tuples must use the SAME id/name the original cast records.
_MOVE_MARK_EFFECT_NAME = "Hunter's Mark"
_MOVE_MARK_EFFECT_ID = "effect:hunter's_mark"
# The slug used only for the (now-empty) legacy loader range lookup below.
_MOVE_MARK_SPELL_SLUG = "hunters-mark"


async def _handle_move_mark(live: _LiveCombat, caster: Combatant, intent: PlayerIntent) -> None:
    """Retarget the caster's live Hunter's Mark to a new combatant.

    SRD §Hunter's Mark — bonus action affordance triggered when the
    currently-marked target drops to 0 HP. Does not consume a fresh
    spell slot; concentration is unbroken.

    Emits ``CastFailed(reason=target_invalid)`` on any of:
      - caster not concentrating on hunters-mark
      - no live mark on any previously-marked target
      - the previously-marked target is still above 0 Hit Points
      - the new target is missing / dead / out of range
      - no bonus action available
    """
    if not caster.bonus_action_available:
        _emit(
            live,
            CastFailed(
                actor_id=caster.entity_id,
                spell_id=_MOVE_MARK_EFFECT_NAME,
                reason="no_action_economy",
            ),
        )
        return

    chain = live.concentration_chain.get(caster.entity_id) or []
    # Pull every prior-marked target carrying a hunters-mark identity
    # tuple from this caster's concentration chain.
    old_mark_entries = [
        (target_id, effect_id, origin)
        for target_id, effect_id, origin in chain
        if effect_id == _MOVE_MARK_EFFECT_ID
    ]
    old_targets = [target_id for target_id, _eid, _o in old_mark_entries]
    if not old_targets:
        _emit(
            live,
            CastFailed(
                actor_id=caster.entity_id,
                spell_id=_MOVE_MARK_EFFECT_NAME,
                reason="target_invalid",
            ),
        )
        return

    new_target_id = intent.target_id
    new_target = next(
        (c for c in live.initiative if c.entity_id == new_target_id),
        None,
    )
    if new_target_id is None or new_target is None or not new_target.is_alive:
        _emit(
            live,
            CastFailed(
                actor_id=caster.entity_id,
                spell_id=_MOVE_MARK_EFFECT_NAME,
                reason="target_invalid",
            ),
        )
        return

    # SRD 5.2 Hunter's Mark: "If the target drops to 0 Hit Points before this
    # spell ends, you can take a Bonus Action to move the mark to a new
    # creature": the trigger is 0 Hit Points, so a dying character frees the
    # mark as a dead monster does. A target that left the combat does too.
    prior_standing = [
        tid
        for tid in old_targets
        if any(c.entity_id == tid and c.is_alive and c.hp_current > 0 for c in live.initiative)
    ]
    if prior_standing:
        _emit(
            live,
            CastFailed(
                actor_id=caster.entity_id,
                spell_id=_MOVE_MARK_EFFECT_NAME,
                reason="target_invalid",
            ),
        )
        return

    # SRD §Hunter's Mark range 90ft — same gate as the original cast. The
    # typed ``Spell.range`` carries the band; only feet-valued ranges gate
    # (self/touch/special are not a metric distance). A missing
    # spell or non-feet range disables the gate exactly as the old
    # ``.get("range_ft")`` None did. Mirrors the casting-time/range gating
    # pattern in submit_player_intent.
    move_mark_spell = get_lib_loader().get_spell(_MOVE_MARK_SPELL_SLUG)
    range_ft = (
        move_mark_spell.range.value
        if move_mark_spell is not None and move_mark_spell.range.units == SpellRangeUnits.FEET
        else None
    )
    if isinstance(range_ft, int) and range_ft > 0:
        caster_zone = live.actor_zone.get(caster.entity_id)
        target_zone = live.actor_zone.get(new_target_id)
        if (
            caster_zone is not None
            and target_zone is not None
            and not live.topology.within_range(caster_zone, target_zone, range_ft)
        ):
            _emit(
                live,
                CastFailed(
                    actor_id=caster.entity_id,
                    spell_id=_MOVE_MARK_EFFECT_NAME,
                    reason="out_of_range",
                ),
            )
            return

    # Consume the bonus action.
    for idx, c in enumerate(live.initiative):
        if c.entity_id == caster.entity_id:
            live.initiative[idx] = c.model_copy(update={"bonus_action_available": False})
            break

    _emit(
        live,
        IntentSubmitted(
            actor_id=caster.entity_id,
            intent_type="move_mark",
            spell_id=_MOVE_MARK_EFFECT_NAME,
            target_id=new_target_id,
        ),
    )

    # Expire the old mark(s) on every prior target. Effect-lifecycle
    # discipline: state mutations flow through EffectExpired /
    # EffectApplied via _emit, so a host that mirrors effects sees both.
    for old_target_id, old_effect_id, old_origin in old_mark_entries:
        _emit(
            live,
            EffectExpired(
                target_id=old_target_id,
                effect_id=old_effect_id,
                origin=old_origin,
                reason="moved",
            ),
        )

    # Re-target the persistent concentration chain so the rider-damage
    # projection finds the new marked target. Hunters-mark is the only
    # concentration effect this caster carries after move_mark; replace
    # any prior hunters-mark identity tuples wholesale.
    #
    # This bypasses ``_record_effect_lifecycle_links``'s one-at-a-time
    # enforcement (the "cascade the prior chain and drop it" branch)
    # DELIBERATELY: the initial Hunter's Mark cast already went through
    # ``cast_spell`` and set up the chain/counter there; a move_mark
    # re-target is not a new cast, it's the SAME concentration effect
    # continuing on a new target, so it must preserve the original
    # ``concentration_rounds_remaining`` countdown rather than restart or
    # clear it. A future change touching either path should keep this
    # divergence intentional, not reintroduce the general-cast gap here.
    new_origin = f"cast:{_MOVE_MARK_EFFECT_NAME}:{caster.entity_id}"
    new_identity = (new_target_id, _MOVE_MARK_EFFECT_ID, new_origin)
    surviving_chain = [
        entry
        for entry in (live.concentration_chain.get(caster.entity_id) or [])
        if entry[1] != _MOVE_MARK_EFFECT_ID
    ]
    surviving_chain.append(new_identity)
    live.concentration_chain[caster.entity_id] = surviving_chain

    new_effect = ActiveEffect(
        id=_MOVE_MARK_EFFECT_ID,
        name=_MOVE_MARK_EFFECT_NAME,
        origin=new_origin,
        target_id=new_target_id,
        duration=ActiveEffectDuration(seconds=600),
        flags={"concentration": True},
        source=EffectSource(kind="spell", id=_MOVE_MARK_SPELL_SLUG, name=_MOVE_MARK_EFFECT_NAME),
    )
    _emit(
        live,
        EffectApplied(effect=new_effect),
    )

    # Bonus action — caster keeps the turn (SRD §Action Economy).


def _resolution_emitter(live: _LiveCombat, dealer: Combatant) -> Callable[[CombatEvent], None]:
    """The ``event_emitter`` of a resolution context whose actor (the
    context's ``caster``) is ``dealer``: every ``DamageApplied`` it emits is
    folded as dealt by that creature, so a death or knock-out it causes names
    the creature that resolved it (an opportunity attack's reactor, a
    legendary action's monster), not whoever's turn it is."""
    dealer_id = dealer.entity_id

    def emit(event: CombatEvent) -> None:
        # A dead creature regains nothing (``_emit_apply_healing``), so a
        # resolution reports no heal or Temporary Hit Points on one: a host
        # that folds the events would otherwise show the dead healed.
        if isinstance(event, HealingApplied | TempHpApplied) and event.target_id in live.dead_ids:
            return
        _emit(live, event, dealer_id=dealer_id)

    return emit


def _known_effect(
    live: _LiveCombat, target_id: str, effect_id: str, origin: str
) -> ActiveEffect | None:
    """The effect with this identity: the live one the ``EffectExpired`` fold
    pops, else the last one that ended or left with its creature
    (``_LiveCombat.ended_effects``), else ``None``."""
    return next(
        (
            eff
            for eff in live.active_effects.get(target_id, [])
            if eff.id == effect_id and eff.origin == origin
        ),
        live.ended_effects.get((target_id, effect_id, origin)),
    )


def _named_expiry(live: _LiveCombat, event: EffectExpired) -> EffectExpired:
    """``event`` with the ending effect's display name and source, unless it
    already carries a name or names an effect the engine never held."""
    if event.name is not None:
        return event
    effect = _known_effect(live, event.target_id, event.effect_id, event.origin)
    if effect is None:
        return event
    return event.model_copy(update={"name": effect.name, "source": effect.source})


def _named_refusal(live: _LiveCombat, event: CastFailed) -> CastFailed:
    """``event`` with the item or feature the submitted ``use_item`` or
    ``use_feature`` named, so no gate has to repeat it. An act nobody submitted
    (``action_slug``) is not that intent's."""
    intent = live.submitted_intent
    if intent is None or event.action_slug is not None:
        return event
    if intent.intent_type == "use_item":
        return event.model_copy(update={"item_id": intent.item_id})
    if intent.intent_type == "use_feature":
        return event.model_copy(update={"feature_id": intent.feature_id})
    return event


def _publish(live: _LiveCombat, event: CombatEvent) -> None:
    """Report ``event`` to the host, in order: the log, the queue, the
    listeners. The one place that does. What a creature's drop to 0 Hit Points
    causes inside a volley is held instead, and reported when the volley ends
    (``_simultaneous_volley``)."""
    if live.volley is not None and live.volley.dropping_id is not None:
        live.volley.held[live.volley.dropping_id].append(event)
        return
    live.event_log.append(event)
    live.event_queue.put_nowait(event)
    for listener in live.event_listeners:
        listener(event)


@contextmanager
def _simultaneous_volley(live: _LiveCombat, *, simultaneous: bool) -> Iterator[None]:
    """Resolve a volley that strikes at once; does nothing unless
    ``simultaneous`` (``_strikes_simultaneously``).

    Every dart's damage is reported first. What reaching 0 Hit Points caused
    (death, falling Unconscious, a knock-out, a summon leaving, and whatever
    those end) follows, one creature after the other in the order they were
    first hit, so no creature is reported hit after its death. Only the report
    waits: each dart is folded as it lands, so the draws, the concentration
    checks, the death save failures and who is alive are those of darts
    resolved one by one."""
    if not simultaneous:
        yield
        return
    volley = live.volley = _Volley()
    try:
        yield
    finally:
        live.volley = None
        for held in volley.held.values():
            for event in held:
                _publish(live, event)


@contextmanager
def _dropping_to_zero_hp(live: _LiveCombat, target_id: str) -> Iterator[None]:
    """The events published inside are caused by ``target_id`` reaching 0 Hit
    Points; a volley reports them after its last dart."""
    if live.volley is None:
        yield
        return
    live.volley.dropping_id = target_id
    try:
        yield
    finally:
        live.volley.dropping_id = None


def _emit(live: _LiveCombat, event: CombatEvent, *, dealer_id: str | None = None) -> None:
    """Append to the event log, update outcome-tracking running state, then enqueue.

    ``dealer_id`` is the creature that dealt a ``DamageApplied``: the actor
    of the resolution context that emitted it (``_resolution_emitter``).
    ``None`` for a ``DamageApplied`` emitted outside a resolution, which
    then credits no killer. Ignored for every other event.

    Per Agent 03 (outcome-population): the orchestrator is the single source
    of truth for end-state derivation. Per-effect handlers emit canonical
    ``CombatEvent`` instances; this listener folds them into running totals
    so ``end_combat`` can project a populated ``CombatOutcome`` without
    re-reading per-effect state.

    Side-effect: when a non-PC combatant's running HP drops to ≤0 from a
    ``DamageApplied`` (and we have not already recorded its death), the
    orchestrator synthesizes a ``Death(reason="damage")`` event. This mirrors
    legacy combat semantics — monsters die immediately at 0 HP (SRD §Damage
    at 0 Hit Points); only PCs route through death saves.

    An ``EffectExpired`` is named here, before anyone sees it
    (``_named_expiry``), so no path that ends an effect can leave it nameless.
    A ``CastFailed`` gets the refused item or feature the same way
    (``_named_refusal``).
    """
    if isinstance(event, EffectExpired):
        event = _named_expiry(live, event)
    elif isinstance(event, CastFailed):
        event = _named_refusal(live, event)
    elif isinstance(event, HealingApplied):
        event = event.model_copy(update={"regained": _regained(live, event)})
    _publish(live, event)

    if isinstance(event, TurnStarted):
        _emit_apply_turn_started(live, event)
        return

    if isinstance(event, DamageApplied):
        _emit_apply_damage(live, event, dealer_id=dealer_id)
        return

    if isinstance(event, HealingApplied):
        _emit_apply_healing(live, event)
        return

    if isinstance(event, TempHpApplied):
        _emit_apply_temp_hp(live, event)
        return

    if isinstance(event, Stabilized):
        state = DeathSaveState()
        state.stabilize()
        _update_combatant(live, event.target_id, death_saves=state.to_dict())
        return

    if isinstance(event, ConditionApplied):
        # Both stores are written by the helper — see its docstring.
        _fold_condition_onto_combatant(live, event.target_id, event.condition)
        return

    if isinstance(event, ConditionRemoved):
        live.active_conditions.get(event.target_id, set()).discard(event.condition)
        _strip_condition_from_combatant(live, event.target_id, event.condition)
        _restore_withheld_movement(live, event.target_id)
        return

    if isinstance(event, (ActorMoved, CombatantMoved)):
        _end_stretched_grapples(live, event.actor_id)
        _end_webs_left(live, event.actor_id)
        return

    if isinstance(event, EffectApplied):
        _emit_apply_effect_applied(live, event)
        return

    if isinstance(event, EffectExpired):
        _emit_apply_effect_expired(live, event)
        _restore_withheld_movement(live, event.target_id)
        return

    if isinstance(event, Death):
        if event.target_id in live.dead_ids:
            return
        # A ``Death`` reaches this fold only from a failed death save, rolled
        # by the dying creature on its own turn: nobody dealt it.
        _record_death(live, event, killer_id=None)


def _emit_apply_turn_started(live: _LiveCombat, event: TurnStarted) -> None:
    """Fold a ``TurnStarted`` into running state: set the current actor and
    refresh that actor's per-turn Action / Bonus Action / Reaction / movement
    budgets on the initiative slot."""
    live.current_actor_id = event.actor_id
    live.movement_withheld = 0
    live.dashes_this_turn = 0
    # SRD §Action Economy — refresh the actor's per-turn budgets on the
    # start of their own turn. The reaction line ("You regain your
    # reaction at the start of your turn") and the Action/Bonus Action
    # budgets all reset here; consumption sites in submit_player_intent
    # (and, for reactions, future off-turn intent paths) are the only
    # writers that flip these False.
    for idx, c in enumerate(live.initiative):
        if c.entity_id == event.actor_id:
            speed = _effective_speed(c, live)
            if speed == 0:
                # Nothing is spent yet: the whole Speed the creature has
                # without its conditions waits for the Speed 0 to end.
                live.movement_withheld = _effective_speed(
                    c.model_copy(update={"conditions": []}), live
                )
            live.initiative[idx] = c.model_copy(
                update={
                    "action_available": True,
                    "bonus_action_available": True,
                    "reaction_available": True,
                    # SRD §Movement — the budget refreshes to the actor's
                    # EFFECTIVE Speed (Speed-0 conditions, Exhaustion) at the
                    # start of their turn; this is the only reset.
                    "movement_remaining": speed,
                    # SRD §Disengage — "for the rest of the turn"; this is
                    # the start of a NEW turn, so the suppression lapses.
                    "disengaging_this_turn": False,
                    # SRD §Extra Attack / §Two-Weapon Fighting — refresh the
                    # per-Action attack budget and clear the TWF window at
                    # the start of the actor's own turn.
                    "attacks_remaining": _attacks_per_action(live, c),
                    "attack_action_engaged": False,
                    "light_weapon_swing_slug": None,
                    "offhand_attack_spent": False,
                    # SRD §Actions in Combat — Dodge: "until the start of
                    # your next turn". The reset here, at the dodger's OWN
                    # turn start, is the exact SRD expiry point.
                    "dodging": False,
                    # SRD 5.2 §Actions in Combat — Hide (F3): one attempt per
                    # turn; the gate resets alongside Dodge at the actor's own
                    # TurnStarted.
                    "hide_attempted_this_turn": False,
                    # SRD 5.2 Loading — the one-fire-per-turn cap resets at
                    # the actor's own TurnStarted, alongside the other
                    # per-turn attack-economy fields.
                    "loading_weapon_fired_this_turn": False,
                    # SRD 5.2 §Weapon Mastery — Cleave: "only once per turn";
                    # the cap resets at the actor's own TurnStarted.
                    "cleave_spent_this_turn": False,
                    # SRD 5.2 Flurry of Blows — strikes still owed lapse at
                    # the actor's own turn start.
                    "flurry_strikes_remaining": 0,
                    # SRD 5.2 Action Surge — an unspent additional action and
                    # the once-per-turn mark lapse at the actor's turn start.
                    "extra_actions_remaining": 0,
                    "action_surge_used_this_turn": False,
                }
            )
            break
    # SRD 5.2 Sneak Attack and Savage Attacker: "Once per turn" — any creature's
    # turn, not only the attacker's own: an opportunity attack on another
    # creature's turn can use them again.
    for idx, c in enumerate(live.initiative):
        if c.sneak_attack_spent_this_turn or c.savage_attacker_spent_this_turn:
            live.initiative[idx] = c.model_copy(
                update={
                    "sneak_attack_spent_this_turn": False,
                    "savage_attacker_spent_this_turn": False,
                }
            )
    # SRD 5.2 §Actions in Combat — Help: "This benefit expires at the start
    # of your next turn" — the HELPER's own next turn, not the helped-
    # against target's. Strip this actor's entity_id out of every grant
    # list (an unconsumed grant simply lapses); drop any list left empty so
    # ``help_grants`` never accumulates dead keys.
    for target_id in list(live.help_grants):
        helpers = [h for h in live.help_grants[target_id] if h != event.actor_id]
        if helpers:
            live.help_grants[target_id] = helpers
        else:
            del live.help_grants[target_id]
    # SRD 5.2 §Weapon Mastery — Sap: "before the start of your
    # next turn" — the SOURCE ATTACKER's own next turn, not the sapped
    # creature's. Clear every outstanding mark this actor sourced (an
    # unconsumed mark simply lapses), mirroring the Help sweep above.
    for sapped_id in [sid for sid, src in live.sap_marks.items() if src == event.actor_id]:
        del live.sap_marks[sapped_id]
    # SRD 5.2 §Weapon Mastery — Slow: "until the start of your
    # next turn" — again the SOURCE attacker's own next turn. Drop this
    # actor out of every slowed creature's source set; a creature whose set
    # empties is no longer slowed (its Speed projects normally from the
    # next read; an in-flight budget is never RAISED — only its own next
    # TurnStarted refreshes it).
    for slowed_id in list(live.slow_marks):
        sources = live.slow_marks[slowed_id]
        sources.discard(event.actor_id)
        if not sources:
            del live.slow_marks[slowed_id]


def _hook_expire_reaction_effects(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_start`` hook — SRD Shield / one-round reaction buffs.

    An effect this actor cast off-turn (via the reaction queue) with a
    round-scoped duration expires at the OWNER's own next turn start, rather
    than waiting for a ``TurnEnded`` that may be a full round later (see
    ``docs/dev/reaction-queue.md``, "Duration-fix semantics"). Before F3a this
    ran inline inside ``_emit_apply_turn_started``; it is now a registered
    lifecycle hook and therefore fires just after the ``TurnPhase(turn_start)``
    marker instead of during the ``TurnStarted`` fold — the relative order of
    the ``EffectExpired`` events against every pre-existing event is unchanged.
    """
    if actor_id is None:
        return
    pending_expiry = live.reaction_effects_pending_expiry.pop(actor_id, None)
    if not pending_expiry:
        return
    for target_id, effect_id, origin in pending_expiry:
        still_present = any(
            eff.id == effect_id and eff.origin == origin
            for eff in live.active_effects.get(target_id, [])
        )
        if still_present:
            _emit(
                live,
                EffectExpired(
                    effect_id=effect_id,
                    target_id=target_id,
                    origin=origin,
                    reason="duration",
                ),
            )


def _hook_expire_at_turn_start(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_start`` hook. SRD 5.2 "until the start of your next turn", of the
    creature that ``flags["until_start_of_next_turn_of"]`` names (Ray of Frost's
    slower Speed, Sunbeam's Blinded)."""
    if actor_id is None:
        return
    ending = [
        effect
        for effects in live.active_effects.values()
        for effect in effects
        if effect.flags.get("until_start_of_next_turn_of") == actor_id
    ]
    for effect in ending:
        _expire_effect(live, effect, "duration")


def _emit_apply_damage(
    live: _LiveCombat, event: DamageApplied, *, dealer_id: str | None = None
) -> None:
    """Fold a ``DamageApplied`` into running state: temp-HP absorption, HP
    tracking + initiative sync, ``last_damaged_by`` attribution, and, once the
    hit's last ``DamageApplied`` is in (``hit_continues``), what the whole hit
    causes: the concentration CON save cascade and the drop to 0 Hit Points. A
    death or knock-out this damage causes credits ``dealer_id`` (``_emit``)."""
    if live.volley is not None:
        live.volley.held.setdefault(event.target_id, [])
    tracked = live.tracked_hp.get(event.target_id)
    if tracked is None:
        return
    hit = live.open_hit or _OpenHit(hp_before=tracked)
    live.open_hit = hit if event.hit_continues else None
    # Temp HP absorbs first (SRD §Temporary Hit Points).
    temp = live.tracked_temp_hp.get(event.target_id, 0)
    remaining = event.amount
    if temp > 0:
        absorbed = min(temp, remaining)
        live.tracked_temp_hp[event.target_id] = temp - absorbed
        remaining -= absorbed
    # SRD 5.2 Polymorph ends the moment its Temporary Hit Points are gone; the
    # rest of this hit then lands on the creature's own Hit Points.
    _end_polymorph_on_depletion(live, event.target_id)
    new_hp = max(0, tracked - remaining)
    # C18 §Monster action economy — SRD 5.2 stat-block trait
    # "Undead Fortitude": "On a successful save, the [monster] drops to 1
    # Hit Point instead." ``activities/apply.py`` already rolled the save
    # and reported the FULL, unmodified ``event.amount`` (so the
    # narration keeps saying "took 12 damage"); THIS is the one place that
    # full amount would otherwise drop ``tracked_hp`` to ≤0 and (below)
    # synthesize a ``Death``. Popped at the end of every hit, whether or not it
    # changes the outcome, so a stale flag never leaks into a later one.
    if not event.hit_continues and live.undead_fortitude_holds.pop(event.target_id, False):
        new_hp = max(1, new_hp)
    # SRD 5.2 Knocking Out a Creature: "When you would reduce a creature to 0
    # Hit Points with a melee attack, you can instead reduce the creature to 1
    # Hit Point." Only a creature that has Hit Points to lose can be reduced
    # to 0, and a summon "disappears when it drops to 0 Hit Points" whatever
    # the attacker chose. ``activities/apply.py`` skips Undead Fortitude's
    # save on the same test (``ActivityResolutionContext.knock_out_exempt_ids``).
    if (
        event.knock_out
        and new_hp <= 0
        and tracked > 0
        and event.target_id not in live.dead_ids
        and event.target_id not in live.summons
    ):
        new_hp = 1
        hit.pulled = True
    live.tracked_hp[event.target_id] = new_hp
    # Sync hp_current / temp_hp on the initiative slot so downstream
    # readers (monster gambit targeting, OA HP checks, hydration
    # passive projection) observe the post-damage state instead of the
    # opening snapshot. Combined into the same model_copy as the
    # ``last_damaged_by`` update below.
    new_temp_hp = live.tracked_temp_hp.get(event.target_id, 0)
    update_payload: dict[str, Any] = {
        "hp_current": new_hp,
        "temp_hp": new_temp_hp,
    }
    # SRD 5.2 Hellish Rebuke — "The creature that damaged you": the dealer,
    # the same creature a kill or knock-out by this damage credits, so an
    # opportunity attack's reactor counts though it is not the current actor.
    # Self-damage is excluded so Hellish Rebuke's validation can't ping-pong.
    if dealer_id and dealer_id != event.target_id:
        update_payload["last_damaged_by"] = dealer_id
    for idx, c in enumerate(live.initiative):
        if c.entity_id == event.target_id:
            live.initiative[idx] = c.model_copy(update=update_payload)
            break
    hit.damage += event.amount
    hit.damage_after_temp += remaining
    if event.hit_continues:
        return
    if hit.damage > 0:
        for effect in list(live.active_effects.get(event.target_id, [])):
            if effect.flags.get(_ENDS_ON_DAMAGE_FLAG):
                _expire_effect(live, effect, "damage")
        _answer_damage(live, event.target_id, dealer_id)
    # "The creature then has the Unconscious condition": a creature immune to
    # it is left at 1 Hit Point and is not knocked out (SRD 5.2 Immunity: "it
    # doesn't affect you in any way").
    target_now = _find_combatant(live, event.target_id) if hit.pulled else None
    knocked_out = target_now is not None and not is_condition_immune(target_now, "unconscious")
    # SRD §Concentration on Damage — *"You must make a Constitution
    # saving throw … DC = 10 or half the damage taken, whichever is
    # higher. On a failed save, the spell ends."* One save for the hit, on all
    # its damage; damage an immunity reduced to 0 was not taken. If the damaged
    # combatant is concentrating on an effect (tracked in
    # ``concentration_chain``), roll the CON save and cascade on
    # failure. The save applies the concentrating creature's real CON
    # modifier + proficiency bonus (F1c, via ``actor_stats``) and goes
    # through the shared ``roll_d20_test`` primitive (F2c) with no
    # advantage source, so it is still a single draw.
    # Capped at 30 — SRD 5.2 "up to a maximum DC of 30" (2024-specific; the 2014
    # formula has no cap).
    # Done BEFORE death synthesis so a dropped-conc + slain caster
    # still surface the cascade before the Death event.
    caster_chain = live.concentration_chain.get(event.target_id)
    if caster_chain and hit.damage > 0:
        dc = min(30, max(10, hit.damage // 2))
        concentrator = _find_combatant(live, event.target_id)
        # The ``else 0`` cannot fire in practice: ``concentration_chain`` is
        # only ever keyed by an entity that is in ``live.initiative``, and the
        # damage that got us here was applied to that same combatant. It stays
        # because ``_emit_apply_damage`` is contractually non-throwing — a
        # missing combatant degrades to an unmodified save rather than
        # aborting damage application mid-flight.
        # SRD 5.2 Exhaustion — the concentration CON save is a D20 Test.
        modifier = (
            save_modifier(concentrator, "con").total + d20_test_penalty(concentrator.conditions)
            if concentrator
            else 0
        )
        roll = roll_d20_test(live.rng, modifier, AdvantageSources())
        roll_total = roll.total
        succeeded = roll_total >= dc
        # C18 §Monster action economy — Legendary Resistance: the
        # concentration check bypasses ``activities/save_primitive.roll_save``
        # (it rolls its own d20 above), so the conversion is decided before
        # its ``ConcentrationCheck`` carries ``succeeded`` and
        # ``LegendaryResistanceUsed`` is emitted after it — via the same
        # shared helpers the repeat save uses.
        lr_remaining = (
            _consume_armed_legendary_resistance(live, concentrator)
            if not succeeded and concentrator is not None
            else None
        )
        if lr_remaining is not None:
            succeeded = True
        _emit(
            live,
            ConcentrationCheck(
                target_id=event.target_id,
                dc=dc,
                roll_total=roll_total,
                succeeded=succeeded,
                advantage=roll.mode,
                natural=roll.kept,
                modifier=roll.modifier,
                sources=list(roll.sources),
                dice=list(roll.dice),
            ),
        )
        if lr_remaining is not None:
            _emit_legendary_resistance_used(live, event.target_id, lr_remaining)
        if not succeeded:
            _drop_concentration(live, event.target_id)
    with _dropping_to_zero_hp(live, event.target_id):
        if knocked_out:
            _knock_out(live, event.target_id, attacker_id=dealer_id)
        elif new_hp <= 0 and event.target_id not in live.dead_ids:
            _end_knock_out(live, event.target_id)
            if event.target_id in live.summons:
                # SRD 5.2 Summon Dragon: "The creature disappears when it drops to
                # 0 Hit Points" — no death, death save or XP. Its caster keeps
                # concentrating (the SRD is silent; a host can drop it).
                _leave_roster(live, event.target_id, "zero_hp")
            elif _target_kind_for(live, event.target_id) == "character":
                _apply_zero_hp_to_character(
                    live,
                    event,
                    hp_before=hit.hp_before,
                    damage_after_temp=hit.damage_after_temp,
                    dealer_id=dealer_id,
                )
            else:
                # SRD 5.2 "Monster Death" — a monster dies the instant it drops to
                # 0 HP. Recursion guard: _emit re-enters here for the Death, but
                # ``_record_death`` ignores a creature already dead, and Death's
                # only running-state effect is to record the death.
                death_event = Death(target_id=event.target_id, reason="damage")
                _record_death(live, death_event, killer_id=dealer_id)
                _publish(live, death_event)


def _knock_out(live: _LiveCombat, target_id: str, *, attacker_id: str | None) -> None:
    """SRD 5.2 Knocking Out a Creature: "The creature then has the Unconscious
    condition." The pulled blow already left it at 1 Hit Point. ``KnockedOut``
    names ``attacker_id``, the creature that dealt the blow, then Unconscious applies every
    rule of the condition at once (Incapacitated, Prone, Speed 0, Advantage
    against it, the auto-crit within 5 feet). No ``Unconscious`` marker and no
    death saves: the creature is not dying. A creature knocked out again moves
    to the end of the knock-out order with its new attacker."""
    _end_knock_out(live, target_id)
    live.knocked_out_ids.add(target_id)
    live.knock_outs.append(
        KnockOutRecord(
            target_id=target_id,
            target_kind=_target_kind_for(live, target_id),
            attacker_id=attacker_id,
        )
    )
    _emit(live, KnockedOut(target_id=target_id, attacker_id=attacker_id))
    target = _find_combatant(live, target_id)
    if target is None:
        return
    if "unconscious" not in _condition_names(target):
        _emit(live, ConditionApplied(target_id=target_id, condition="unconscious"))
        return
    _hold_own_unconscious(live, target_id)


def _hold_own_unconscious(live: _LiveCombat, entity_id: str) -> None:
    """Give ``entity_id`` an Unconscious entry no effect owns, when an effect
    already holds it Unconscious: a knock-out or a drop to 0 Hit Points keeps
    the creature Unconscious after that effect ends
    (``_is_own_unconscious_entry``). No event: the creature already has the
    condition."""
    c = _find_combatant(live, entity_id)
    if c is None or any(_is_own_unconscious_entry(live, entity_id, ac) for ac in c.conditions):
        return
    entry = ActiveCondition(
        condition="unconscious",
        source_entity_id="implied:event",
        scope="combat",
        applied_round=live.round_number,
    )
    for idx, slot in enumerate(live.initiative):
        if slot.entity_id == entity_id:
            live.initiative[idx] = slot.model_copy(update={"conditions": [*slot.conditions, entry]})
            break
    live.active_conditions.setdefault(entity_id, set()).add("unconscious")


def _is_own_unconscious_entry(live: _LiveCombat, entity_id: str, ac: ActiveCondition) -> bool:
    """Whether ``ac`` is the Unconscious entry no effect owns, held while the
    creature is knocked out or dying (alive at 0 Hit Points). SRD 5.2
    Knocking Out a Creature: "The creature remains Unconscious until it
    regains any Hit Points or until someone uses an action to administer
    first aid to it"; Dropping to 0 Hit Points: "you have the Unconscious
    condition until you regain any Hit Points". Only regaining Hit Points
    (``_emit_apply_healing``, a natural 20 on a death save, both of which
    raise Hit Points above 0 first) or death ends it, never another source's
    removal."""
    return (
        ac.condition == "unconscious"
        and ac.source_effect_id is None
        and (
            entity_id in live.knocked_out_ids
            or (live.tracked_hp.get(entity_id) == 0 and entity_id not in live.dead_ids)
        )
    )


def _end_knock_out(live: _LiveCombat, target_id: str) -> bool:
    """Drop ``target_id`` from the knocked-out creatures (it woke or dropped
    to 0 Hit Points); ``True`` when it was one."""
    if target_id not in live.knocked_out_ids:
        return False
    live.knocked_out_ids.discard(target_id)
    live.knock_outs = [r for r in live.knock_outs if r.target_id != target_id]
    return True


def _apply_zero_hp_to_character(
    live: _LiveCombat,
    event: DamageApplied,
    *,
    hp_before: int,
    damage_after_temp: int,
    dealer_id: str | None = None,
) -> None:
    """SRD 5.2 "Dropping to 0 Hit Points" for a Character, once per hit.

    * Massive Damage: "When damage reduces a character to 0 Hit Points and
      damage remains, the character dies if the remainder equals or exceeds
      their Hit Point maximum." -> ``Death(reason="instant_kill")``.
    * Falling Unconscious: otherwise the character gains the Unconscious
      condition (``ConditionApplied``; the legacy ``Unconscious`` marker is
      emitted first for hosts that narrate it) and death saves begin on their
      next turn (``_maybe_roll_death_save``).
    * Damage at 0 Hit Points: "If you take any damage while you have 0 Hit
      Points, you suffer a Death Saving Throw failure. ... If the damage
      equals or exceeds your Hit Point maximum, you die." A Critical Hit
      counts as TWO failures instead of one (C15 — ``DamageApplied.is_crit``
      threaded into ``DeathSaveState.apply_damage_while_unconscious``).

    A character already Unconscious (knocked out, or held by an effect such
    as a sleep) keeps that condition and now starts dying: the
    ``Unconscious`` marker is emitted alone, and it holds an Unconscious entry
    of its own so the effect ending does not wake it. A death here credits
    ``dealer_id``, the creature that dealt the damage.
    """
    target = _find_combatant(live, event.target_id)
    if target is None:
        return
    hp_max = _hp_max_for(live, event.target_id)
    remainder = damage_after_temp - hp_before if hp_before > 0 else damage_after_temp
    if remainder >= hp_max:
        death_event = Death(target_id=event.target_id, reason="instant_kill")
        _record_death(live, death_event, killer_id=dealer_id)
        _publish(live, death_event)
        return
    if hp_before > 0:
        if "unconscious" not in _condition_names(target):
            _emit(live, Unconscious(target_id=event.target_id))
            _emit(live, ConditionApplied(target_id=event.target_id, condition="unconscious"))
        else:
            _emit(live, Unconscious(target_id=event.target_id))
            _hold_own_unconscious(live, event.target_id)
        return
    # SRD 5.2 charges a failure for damage TAKEN: an immune damage type (or a
    # hit fully absorbed by temp HP) reaches this fold with nothing left, and
    # ``activities/apply.py`` emits ``DamageApplied`` unconditionally.
    if damage_after_temp <= 0:
        return
    state = DeathSaveState.from_dict(target.death_saves) if target.death_saves else DeathSaveState()
    # SRD 5.2 "Damage at 0 Hit Points" — the Critical-Hit two-failure clause:
    # a Critical Hit against a creature already at 0 HP counts
    # as TWO death-save failures instead of one. ``DamageApplied.is_crit``
    # (this event) now carries that flag straight from the attack resolver.
    outcome = state.apply_damage_while_unconscious(event.is_crit)
    _update_combatant(live, event.target_id, death_saves=state.to_dict())
    if outcome == "dead":
        death_event = Death(target_id=event.target_id, reason="death_saves")
        _record_death(live, death_event, killer_id=dealer_id)
        _publish(live, death_event)


def _regained(live: _LiveCombat, event: HealingApplied) -> int:
    """How many Hit Points ``event`` gives back: up to the maximum, and none to a
    dead creature."""
    tracked = live.tracked_hp.get(event.target_id)
    if tracked is None or event.target_id in live.dead_ids:
        return 0
    return min(event.amount, _hp_max_for(live, event.target_id) - tracked)


def _emit_apply_healing(live: _LiveCombat, event: HealingApplied) -> None:
    """Fold a ``HealingApplied`` into running state: HP tracking (capped at
    max), initiative sync, and the 0→positive revive (clear death saves +
    unconscious condition), which also wakes a knocked-out creature.

    A dead creature (``live.dead_ids``) regains nothing: SRD 5.2 Death Saving
    Throws revives only "a creature with 0 Hit Points" that is dying, and no
    activity the engine resolves returns the dead to life."""
    tracked = live.tracked_hp.get(event.target_id)
    if tracked is None or event.target_id in live.dead_ids:
        return
    new_hp = tracked + _regained(live, event)
    live.tracked_hp[event.target_id] = new_hp
    # SRD §Death Saves — "If a creature with 0 hit points regains any
    # hit points, it becomes conscious again." When tracked HP
    # transitions 0 → positive, clear the death-save counters and drop the
    # ``unconscious`` ActiveCondition bridged by the dying state (a dying
    # creature was never dead, so ``is_alive`` is already True). HP sync runs
    # unconditionally so downstream readers (monster gambit targeting,
    # hydration) observe the post-heal state even when the heal didn't cross
    # the 0->1 revive boundary.
    # SRD 5.2 Knocking Out a Creature: "The creature remains Unconscious until
    # it regains any Hit Points" — any heal wakes it as a revive does.
    woken = event.amount > 0 and _end_knock_out(live, event.target_id)
    revived = (tracked == 0 and new_hp > 0) or woken
    revived_ids: list[str] = []
    live_effect_ids = {eff.id for eff in live.active_effects.get(event.target_id, [])}
    for idx, c in enumerate(live.initiative):
        if c.entity_id == event.target_id:
            heal_update: dict[str, Any] = {"hp_current": new_hp}
            if revived:
                heal_update["death_saves"] = {}
                # Regaining Hit Points ends the dying or knocked-out
                # Unconscious, not one a still-running effect imposes.
                kept = [
                    cond
                    for cond in c.conditions
                    if cond.condition != "unconscious" or cond.source_effect_id in live_effect_ids
                ]
                if any(cond.condition == "unconscious" for cond in kept):
                    heal_update["conditions"] = kept
                    live.initiative[idx] = c.model_copy(update=heal_update)
                    break
                # SRD 5.2 Unconscious: "When this condition ends, you remain Prone."
                if not any(cond.condition == "prone" for cond in kept):
                    kept.append(
                        ActiveCondition(
                            condition="prone",
                            source_entity_id="implied:revive",
                            scope="combat",
                            applied_round=live.round_number,
                        )
                    )
                heal_update["conditions"] = kept
                revived_ids.append(c.entity_id)
            live.initiative[idx] = c.model_copy(update=heal_update)
            break
    for entity_id in revived_ids:
        _emit(live, ConditionRemoved(target_id=entity_id, condition="unconscious"))
        _emit(live, ConditionApplied(target_id=entity_id, condition="prone"))


def _emit_apply_temp_hp(live: _LiveCombat, event: TempHpApplied) -> None:
    """Fold a ``TempHpApplied`` into running state: max-not-additive temp-HP
    tracking + initiative slot sync."""
    # SRD §Temporary Hit Points — new amount replaces existing if higher,
    # not additive.
    current = live.tracked_temp_hp.get(event.target_id, 0)
    new_temp = max(current, event.amount)
    live.tracked_temp_hp[event.target_id] = new_temp
    # Sync the initiative slot's temp_hp so downstream readers
    # (hydration, passive projection) observe the post-grant state.
    for idx, c in enumerate(live.initiative):
        if c.entity_id == event.target_id:
            live.initiative[idx] = c.model_copy(update={"temp_hp": new_temp})
            break


def _emit_apply_effect_applied(live: _LiveCombat, event: EffectApplied) -> None:
    """Fold an ``EffectApplied`` into running state: track the active effect,
    stamp one ``ActiveCondition`` entry per (status, effect) — the same key
    the ``start_combat`` seed stamps (``_seed_active_effects``) — onto the
    target's conditions, and record concentration spell-slot expenditure
    for PCs."""
    applied = event.effect
    live.active_effects.setdefault(applied.target_id, []).append(applied)
    # One entry per (status, effect), the seed's key: an effect that lands a
    # condition the target already holds from another effect gets its own
    # entry, so losing either effect later (``_emit_apply_effect_expired`` /
    # ``_strip_condition_from_combatant``, both keyed on ``source_effect_id``)
    # removes only its entry and the condition survives on the other's.
    # Passive projections (advantage/disadvantage on attack, save, etc.)
    # observe the new state immediately.
    target_combatant = _find_combatant(live, applied.target_id)
    added: list[str] = []
    if target_combatant is not None and applied.statuses:
        # Captured BEFORE any entry below is added: the first-landing hooks
        # near the end of this function fire once per condition NAME newly
        # held, not once per owning effect — a second effect landing a
        # condition the creature already has isn't a new incapacitation
        # (``_end_what_incapacitation_ends``'s own invariant: "runs once
        # however the condition arrives").
        already_named = {ac.condition for ac in target_combatant.conditions}
        existing_keys = {(ac.condition, ac.source_effect_id) for ac in target_combatant.conditions}
        new_conditions = list(target_combatant.conditions)
        dirty = False
        for status in sorted(applied.statuses):
            # SRD §Condition Immunity — an immune target never acquires the
            # condition. ``activities/effects.py::apply_activity_effects``
            # already SUPPRESSES the matching ``ConditionApplied``; without the
            # same gate here the status would still land on
            # ``Combatant.conditions`` and drive every C12 projection (the
            # Incapacitated action block, ``project_speed``, the STR/DEX save
            # auto-fail, the within-5-ft auto-crit) against a creature that
            # cannot have the condition — and would diverge from
            # ``live.active_conditions``, the store ``views.py`` shows the host.
            # The shared predicate, so a condition-granted immunity counts
            # too: Petrified — held, or arriving in this same effect — keeps
            # Poisoned off. Runs for every status regardless of whether the
            # NAME is already held — being already Paralyzed grants no
            # immunity to Paralyzed, so a second genuine source must still
            # clear this gate on its own.
            if is_condition_immune(target_combatant, status, imposed=applied.statuses):
                _LOGGER.info(
                    "condition_immune_not_folded status=%s target_id=%s",
                    status,
                    applied.target_id,
                )
                continue
            # The seed's (status, effect id) key. Effect ids derive from the
            # effect's name, so one spell from two casters lands two effects
            # with one id: they share this entry, which the expiry and
            # ConditionRemoved folds keep while either effect lasts.
            if (status, applied.id) in existing_keys:
                continue
            # The implied-source marker: ``source_effect_id`` leads to the
            # effect, whose origin tag names its creator
            # (``_condition_source_entity``).
            source_entity_id = "implied:effect"
            new_conditions.append(
                ActiveCondition(
                    condition=status,
                    source_entity_id=source_entity_id,
                    scope="combat",
                    source_effect_id=applied.id,
                )
            )
            dirty = True
            if status not in already_named:
                added.append(status)
        if dirty:
            for idx, c in enumerate(live.initiative):
                if c.entity_id == applied.target_id:
                    live.initiative[idx] = c.model_copy(update={"conditions": new_conditions})
                    break
        # C12 — a newly applied Speed-0 / Exhaustion condition immediately
        # caps whatever movement the target had left this turn.
        _clamp_movement_budget(live, applied.target_id)
    # SRD spell-slot consumption: spell effects with concentration imply
    # a slot was spent. The slot level is not on the event; we record under a
    # coarse "slots" label keyed by name.
    is_concentration = bool(applied.flags.get("concentration"))
    if is_concentration and applied.target_id in live.party_ids:
        bucket = live.expended_resources.setdefault(applied.target_id, {})
        bucket[applied.name] = bucket.get(applied.name, 0) + 1
    # This fold, not the ``ConditionApplied`` that follows, first writes an
    # effect's status onto the combatant, so this is where an Incapacitated
    # status ends concentration, grapples and Rage. The effect is fully folded
    # first.
    for status in added:
        _end_what_incapacitation_ends(live, applied.target_id, status)


def _emit_apply_effect_expired(live: _LiveCombat, event: EffectExpired) -> None:
    """Fold an ``EffectExpired`` into running state: pop the matching effect,
    then clear each status it imposed from both ``live.active_conditions`` and
    the target's conditions — unless that status's own ``ActiveCondition``
    entry is owned by a DIFFERENT effect still in ``live.active_effects``
    (``source_effect_id``: the same per-entry signal
    ``_strip_condition_from_combatant`` reads for ``ConditionRemoved``, so the
    two folds agree without a second bookkeeping structure). Merely listing
    the status in another effect's raw ``statuses`` does not count: SRD
    Immunity means a withheld status (Petrified's Poisoned, see
    ``is_condition_immune``) never gets an entry, so an effect that lists a
    status it never landed can't keep a different, now-expiring effect's
    status alive."""
    target_effects = live.active_effects.get(event.target_id, [])
    expired_effect: ActiveEffect | None = None
    for i, eff in enumerate(target_effects):
        if eff.id == event.effect_id and eff.origin == event.origin:
            expired_effect = target_effects.pop(i)
            live.ended_effects[(event.target_id, eff.id, eff.origin)] = expired_effect
            live.repeat_save_on_turn_end.pop((event.target_id, eff.id, eff.origin), None)
            break
    if expired_effect is not None and expired_effect.statuses:
        combatant = _find_combatant(live, event.target_id)
        remaining_effect_ids = {eff.id for eff in live.active_effects.get(event.target_id, [])}
        surviving_statuses: set[str] = set()
        if combatant is not None:
            new_conditions = [
                ac
                for ac in combatant.conditions
                if ac.condition not in expired_effect.statuses
                or (ac.source_effect_id is not None and ac.source_effect_id in remaining_effect_ids)
                or _is_own_unconscious_entry(live, event.target_id, ac)
            ]
            if len(new_conditions) != len(combatant.conditions):
                for idx, c in enumerate(live.initiative):
                    if c.entity_id == event.target_id:
                        live.initiative[idx] = c.model_copy(update={"conditions": new_conditions})
                        break
            surviving_statuses = {ac.condition for ac in new_conditions}
        # Also clear the status from live.active_conditions — the coarse
        # per-entity name set a host mirrors into its own storage. Without
        # this, a host's mirror re-attaches the expired status to its own
        # state on the next sync. Derived from the same ``surviving_statuses``
        # the typed list above just computed, so the two stores cannot
        # disagree.
        active_cond_set = live.active_conditions.get(event.target_id)
        if active_cond_set is not None:
            for status in expired_effect.statuses:
                if status not in surviving_statuses:
                    active_cond_set.discard(status)
        # SRD 5.2 Unconscious: "When this condition ends, you remain Prone."
        if "unconscious" in expired_effect.statuses - surviving_statuses:
            target = _find_combatant(live, event.target_id)
            if target is not None and target.is_alive:
                _emit_condition_applied(live, target, "prone")
    _end_anchor_dependents(live, event)
    _revert_transform_on_expiry(live, event)


def _maybe_roll_death_save(live: _LiveCombat) -> None:
    """SRD §Dying — when a PC starts their turn at 0 HP, roll a death save.

    Called immediately after a ``TurnStarted`` is emitted for a PC. If the
    active combatant is a Character whose tracked HP is ≤ 0 and who is not
    yet recorded dead, roll one death save via
    ``roll_death_save``, emit the returned events
    through ``_emit`` (so a host receives them), and apply the
    returned ``Combatant`` mutation back into the live initiative slot.

    The death-save state machine in ``death_saves`` owns
    the success/failure counters; this orchestrator helper is the wiring
    that turns its outcome into emitted ``CombatEvent`` instances.
    """
    actor = _current_actor(live)
    if actor.entity_type != "Character":
        return
    if actor.entity_id in live.dead_ids:
        return
    tracked = live.tracked_hp.get(actor.entity_id, actor.hp_current)
    if tracked > 0:
        return
    # SRD §Death Saving Throws — stabilized PCs do not roll further death
    # saves until they take damage or are healed. The death-save helper's
    # docstring declares "not yet stable" a caller-owned precondition.
    if actor.death_saves and actor.death_saves.get("is_stable"):
        return
    # PC is at 0 HP — roll one death save.
    result = roll_death_save(actor, live.rng)
    for ev in result.events:
        _emit(live, ev)
    # Replace the combatant in initiative with the updated copy.
    for idx, c in enumerate(live.initiative):
        if c.entity_id == actor.entity_id:
            live.initiative[idx] = result.combatant
            break
    # On crit_success (nat-20), HP resets to 1 — sync the tracker so the
    # PC can act on their next turn, and mirror the healing revive's condition
    # events so ``live.active_conditions`` (read by ``views.py`` and by effect
    # expiry) does not keep a stale ``unconscious``. SRD 5.2 Unconscious:
    # "When this condition ends, you remain Prone." Its Speed 0 ends with it:
    # the ``ConditionRemoved`` fold gives the turn's movement back.
    if result.outcome == "critical_success":
        live.tracked_hp[actor.entity_id] = result.combatant.hp_current
        _emit(live, ConditionRemoved(target_id=actor.entity_id, condition="unconscious"))
        _emit(live, ConditionApplied(target_id=actor.entity_id, condition="prone"))


def _hp_max_for(live: _LiveCombat, entity_id: str) -> int:
    for c in live.initiative:
        if c.entity_id == entity_id:
            return c.hp_max or c.hp_current
    return 0


def _target_kind_for(live: _LiveCombat, entity_id: str) -> Literal["character", "npc", "monster"]:
    for c in live.initiative:
        if c.entity_id == entity_id:
            if c.entity_type == "Character":
                return "character"
            if c.entity_type == "NPC":
                return "npc"
            return "monster"
    return "monster"


def _record_death(live: _LiveCombat, event: Death, *, killer_id: str | None) -> None:
    """Mark the entity dead and append its DeathRecord. Every death passes
    here (damage to 0, massive damage, a third failed death save): it is the
    one place a live creature becomes dead, and ``Combatant.is_alive`` the one
    place that is stored (``_LiveCombat.dead_ids`` reads it). No path sets it
    back: nothing the engine resolves returns the dead to life.

    Killer attribution: ``killer_id`` is the creature that dealt the killing
    damage (the actor of the resolution that emitted it, ``_emit``), whoever's
    turn it is: an opportunity attack's reactor, a legendary action's monster,
    a commanded summon, the owner of a spell's construct. A death by death
    saves credits the creature whose damage at 0 Hit Points added the final
    failure (``_apply_zero_hp_to_character``), and ``None`` when the failing
    save was rolled on the dying creature's own turn (``_emit``'s ``Death``
    fold); ``None`` too for a creature that killed itself.
    Synthesized deaths from ``DamageApplied`` reuse this path.
    """
    if event.target_id in live.dead_ids:
        return
    _update_combatant(live, event.target_id, is_alive=False)
    _end_knock_out(live, event.target_id)
    live.deaths_recorded.append(
        DeathRecord(
            target_id=event.target_id,
            target_kind=_target_kind_for(live, event.target_id),
            location_id=live.scene_location_id,
            reason=event.reason,
            killer_id=killer_id if killer_id != event.target_id else None,
        )
    )
    # SRD 5.2 §Concentration — "Your Concentration ends if ... you die."
    # Idempotent for non-concentrating dead (empty-chain no-op), and safe
    # inside the _emit fold: the cascade emits no DamageApplied/Death, so
    # it cannot recurse into death synthesis.
    _drop_concentration(live, event.target_id)
    _release_grapple_victims_of(live, event.target_id)
    # SRD 5.2 Wild Shape: "...or die"; shape-shifting: "You revert to your true
    # form if you die."
    _end_wild_shape(live, event.target_id, "source_dead")


# ── Sidecar hydration (per-evaluation projection of session state) ──────────
#
# The per-effect handlers read sidecar surfaces off the hydration
# payload — passive damage modifiers, save /
# check modifiers, existing temp-HP, counter pools, narrative text sink,
# spell book, available slots, active concentration, IEffect graph. The
# orchestrator projects from ``_LiveCombat`` (the in-memory combat state)
# and hands the payload to the active-effect projection immediately
# before invoking the evaluator. ``set_sidecar_state`` resets ``_text_sink``
# each call, so the per-evaluation narrative bag is fresh.
#
# Follow-ups (not in scope here):
#   * passive damage / save / check modifiers projection requires reading
#     active effect modifiers, which is async (a host's effect store). Today we
#     project empty dicts; handlers tolerate the absent state by returning
#     defaults (0 modifier, no resistances, no advantage/disadvantage).
#   * spell_book / available_slots / existing_concentration are not yet
#     carried on _LiveCombat. Project empty; spell-cast handler treats
#     empty as ``CastFailed(no_slot)`` — the safe behavior.
#   * counter pools (custom counters + spell-slot pool) likewise not yet
#     on session state. Empty pools mean ``UseCounter`` warns rather than
#     decrements.
#   * ieffect_graph is hydrated empty; the per-evaluation ``triggering_ieffect``
#     payload still flows through ``ctx.variables``.


# Foundry-native attack-CATEGORY to-hit bonus change keys. An attack roll is melee
# or ranged and made with a weapon or a spell, so each key folds into its OWN
# category-scoped sidecar and ``attack.py`` reads the one of the attack it rolls:
# a Wand of the War Mage ("a bonus to spell attack rolls", ``msak`` + ``rsak``)
# never reaches a weapon attack, and Bless, which carries all four keys, adds its
# die once.
_FOUNDRY_ATTACK_BONUS_KEY_TO_SIDECAR = {
    "system.bonuses.mwak.attack": "passive_melee_to_hit_bonus",
    "system.bonuses.rwak.attack": "passive_ranged_to_hit_bonus",
    "system.bonuses.msak.attack": "passive_melee_spell_to_hit_bonus",
    "system.bonuses.rsak.attack": "passive_ranged_spell_to_hit_bonus",
}
_FOUNDRY_SPELL_ATTACK_BONUS_KEYS = frozenset(
    {"system.bonuses.msak.attack", "system.bonuses.rsak.attack"}
)

# Foundry-native attack-CATEGORY damage-bonus change keys (Rage's Rage Damage
# rides ``mwak``; 's ranged analog rides ``rwak``; melee/ranged SPELL
# attack damage bonuses ride ``msak``/``rsak``). A creature attacks in exactly
# one category at a time (mirrors the to-hit fold above), so each key folds
# into its OWN category-scoped sidecar (never a shared bucket) — the consumer
# (``attack.py``) gates each on the swing's own melee/ranged + weapon/spell
# shape.
_FOUNDRY_DAMAGE_BONUS_KEY_TO_SIDECAR = {
    "system.bonuses.mwak.damage": "passive_melee_damage_bonus",
    "system.bonuses.rwak.damage": "passive_ranged_damage_bonus",
    "system.bonuses.msak.damage": "passive_melee_spell_damage_bonus",
    "system.bonuses.rsak.damage": "passive_ranged_spell_damage_bonus",
}

# Foundry-native flat/dice bonus to the CASTER's own spell save DC (e.g. a Rod
# of the Pact Keeper). Folds into the save-DC path (item 1's real
# spellcasting-ability formula) via ``build_context.py::_spell_dc_bonus``.
_FOUNDRY_SPELL_DC_BONUS_KEY = "system.bonuses.spell.dc"

# Foundry-native damage-RESISTANCE trait key on an ACTIVE effect (Rage's
# activation-gated ``dr``: bludgeoning/piercing/slashing while raging). Foundry
# ``mode=2`` here means "add this damage-type to the resistance SET", NOT "add to
# a numeric bucket" — so the value is a damage-type STRING, not a signed number.
# Handled at the very top of the change loop, BEFORE the numeric mode guard and
# the signed-string coercion, appending into the ``resistances`` sidecar list
# ``apply.py`` already reads (see docs/dev/passive-projection.md).
_FOUNDRY_RESISTANCE_KEY = "system.traits.dr.value"

# F1d — the three D20-test bonus buckets that land on the per-actor CHECK sidecar
# (``check_modifiers[id]``) and the per-ability SAVE sidecar
# (``save_modifiers[id]["saves"]``). Both the engine's short internal key form and
# the Foundry-native ``system.bonuses.*`` / ``system.abilities.*`` form are
# accepted, mirroring the ``system.bonuses.abilities.save`` → ``save.bonus``
# aliasing above.
#
# ``abilities.check`` — a bonus to EVERY ability check (Guidance-shaped); it
# reaches skill checks too, because a skill check IS an ability check (SRD 5.2
# §Ability Checks).
_FOUNDRY_CHECK_BONUS_KEYS = frozenset({"abilities.check", "system.bonuses.abilities.check"})
# ``abilities.skill`` — a bonus to skill checks only.
_FOUNDRY_SKILL_BONUS_KEYS = frozenset({"abilities.skill", "system.bonuses.abilities.skill"})
# ``abilities.<ab>.save`` — a bonus to ONE ability's saving throw (the per-ability
# counterpart of the generic ``system.bonuses.abilities.save`` bucket, which stays
# on the action-agnostic ``passive_save_bonus`` dice sidecar).
_FOUNDRY_PER_ABILITY_SAVE_KEYS: dict[str, str] = {
    key: ability
    for ability in ("str", "dex", "con", "int", "wis", "cha")
    for key in (f"abilities.{ability}.save", f"system.abilities.{ability}.bonuses.save")
}

# Advantage (a positive value) or Disadvantage on ONE ability's saving throws:
# Haste's Dexterity, Enlarge's and Reduce's Strength. Lands on the UPPER-case
# ability lists the save resolver reads.
_FOUNDRY_SAVE_MODE_KEYS: dict[str, str] = {
    f"system.abilities.{ability}.save.roll.mode": ability.upper() for ability in ABILITY_CODES
}

# The two ways a spell sets an Armor Class outright instead of adding to it
# (``_set_ac_gain``): Mage Armor's formula and Barkskin's floor.
_FOUNDRY_AC_FORMULA_KEY = "system.attributes.ac.calc"
_FOUNDRY_AC_FLOOR_KEY = "system.attributes.ac.min"
_FOUNDRY_AC_BONUS_KEYS = frozenset({"ac.bonus", "system.attributes.ac.bonus"})

_ENCHANTMENT_KEYS = frozenset({"system.magicalBonus", "system.properties"})
_ADDED_KEYS = (
    frozenset(_FOUNDRY_ATTACK_BONUS_KEY_TO_SIDECAR)
    | frozenset(_FOUNDRY_DAMAGE_BONUS_KEY_TO_SIDECAR)
    | frozenset(_FOUNDRY_PER_ABILITY_SAVE_KEYS)
    | frozenset(_FOUNDRY_SAVE_MODE_KEYS)
    | _FOUNDRY_CHECK_BONUS_KEYS
    | _FOUNDRY_SKILL_BONUS_KEYS
    | _FOUNDRY_AC_BONUS_KEYS
    | {
        _FOUNDRY_SPELL_DC_BONUS_KEY,
        "attack.roll.bonus",
        "damage.bonus",
        "save.bonus",
        "speed.walk.bonus",
        "system.bonuses.abilities.save",
    }
)
# What a change says about how an item is shown, not what it does.
_MOVEMENT = "system.attributes.movement."
_COSMETIC_KEYS = frozenset({"img", "name", "system.description.value"})


def unread_changes(effect: ActiveEffect) -> tuple[str, ...]:
    """The keys of ``effect``'s changes that nothing in a combat reads, each
    once and in order: what the effect says and the numbers do not show (a
    doubled Speed, a raised Hit Point maximum, Disadvantage on ability checks).
    A host tells its table to apply them. Empty for an effect wholly applied,
    and for one with no changes at all. An effect that changes a walking Speed
    changes the others with it (Haste's Fly, Climb, Swim and Burrow Speeds):
    combat moves on foot, so those are not told apart."""
    unread = dict.fromkeys(
        change.key
        for change in effect.changes
        if change.key not in _COSMETIC_KEYS and not _is_read(change, effect)
    )
    walks = any(c.key == MOVE_WALK_KEY and _is_read(c, effect) for c in effect.changes)
    return tuple(key for key in unread if not (walks and key.startswith(_MOVEMENT)))


def _is_read(change: ActiveEffectChange, effect: ActiveEffect) -> bool:
    key = change.key
    if key in _ENCHANTMENT_KEYS:
        return bool(effect.flags.get(ENCHANTED_WEAPON_FLAG))
    if key == _FOUNDRY_AC_FORMULA_KEY:
        return change.value == "mage"
    if key == MOVE_WALK_KEY:
        return _from_spell(effect) and change.mode in ("add", "multiply", "downgrade")
    if key.startswith(("flags.advantage.", "flags.disadvantage.")):
        return change.mode == "override"
    return key in (_FOUNDRY_RESISTANCE_KEY, _FOUNDRY_AC_FLOOR_KEY) or (
        change.mode == "add" and key in _ADDED_KEYS
    )


def _set_ac_gain(c: Combatant, active: Sequence[ActiveEffect]) -> int:
    """What the effects that set ``c``'s Armor Class add to ``c.ac``.

    SRD 5.2 Mage Armor: "Until the spell ends, the target's base AC becomes 13
    plus its Dexterity modifier" for a creature "who isn't wearing armor"; a
    Shield's 2 stays on top. Barkskin: "the target has an Armor Class of 17 if
    its AC is lower than that", whatever raises it. Neither lowers an Armor
    Class that is better already.
    """
    changes = [change for effect in active for change in effect.changes]
    ac = c.ac
    if c.worn_armor is None and any(
        change.key == _FOUNDRY_AC_FORMULA_KEY and change.value == "mage" for change in changes
    ):
        ac = max(ac, 13 + ability_modifier(c.dexterity) + (2 if c.shield_equipped else 0))
    floors = [
        floor
        for change in changes
        if change.key == _FOUNDRY_AC_FLOOR_KEY
        and (floor := _flat_change_value(change.value)) is not None
    ]
    if floors:
        added = sum(
            _flat_change_value(change.value) or 0
            for change in changes
            if change.key in _FOUNDRY_AC_BONUS_KEYS and change.mode == "add"
        )
        ac = max(ac, max(floors) - added)
    return ac - c.ac


def _flat_change_value(value: bool | int | str) -> int | None:
    """The int a D20-test bonus change contributes, or ``None`` to skip it.

    ``check_modifiers[id]["ability_mods"/"skills"]`` and
    ``save_modifiers[id]["saves"]`` are RESOLVED INTEGER sidecars — the consumers
    (``activities/check.py::resolve_check``, ``activities/save.py``) add them to a
    natural d20 with no dice parser. So unlike the neighbouring
    ``passive_save_bonus`` / ``passive_to_hit_bonus`` sidecars (signed dice
    STRINGS their consumers roll), a dice-valued change on these buckets is
    dropped rather than folded: rolling it here would both mis-type the sidecar
    and consume RNG draws inside a projection that must stay draw-free
    (determinism contract). Plain integer strings ("2", "-1") still fold.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(value.strip())
    except ValueError:
        return None


def _fold_d20_test_bonus(
    change: ActiveEffectChange,
    per_target_check: dict[str, Any],
    per_target_entry: dict[str, Any],
) -> None:
    """Fold one ``abilities.check`` / ``abilities.skill`` / ``abilities.<ab>.save``
    ``add`` change into the per-actor check + per-ability save sidecars.

    SRD 5.2 §Ability Checks — a skill check IS an ability check, so an
    ``abilities.check`` bonus reaches both the six ability-check modifiers and
    every proficient skill; ``abilities.skill`` reaches skills only.
    """
    amount = _flat_change_value(change.value)
    if amount is None:
        return
    key = change.key
    if key in _FOUNDRY_CHECK_BONUS_KEYS or key in _FOUNDRY_SKILL_BONUS_KEYS:
        skills = per_target_check.setdefault("skills", {})
        for skill in skills:
            skills[skill] += amount
        if key in _FOUNDRY_CHECK_BONUS_KEYS:
            ability_mods = per_target_check.setdefault("ability_mods", {})
            for ability in ability_mods:
                ability_mods[ability] += amount
        return
    ability = _FOUNDRY_PER_ABILITY_SAVE_KEYS[key]
    saves = per_target_entry.setdefault("saves", {})
    saves[ability] = saves.get(ability, 0) + amount


def _name_save_mode(entry: dict[str, Any], ability: str, cause: str) -> None:
    """Note what gives Advantage or Disadvantage on these saves (``SaveRolled.causes``)."""
    causes = entry.setdefault("save_mode_causes", {}).setdefault(ability, [])
    if cause not in causes:
        causes.append(cause)


def _fold_active_effect_changes(
    active: Sequence[ActiveEffect],
    per_target_dmg: dict[str, Any],
    per_target_entry: dict[str, Any],
    per_target_check: dict[str, Any],
) -> bool:
    """Fold each live effect's Foundry-shaped ``changes`` into the per-target
    ``per_target_dmg`` (attack/damage sidecar), ``per_target_entry`` (save/ac
    sidecar) and ``per_target_check`` (ability/skill-check sidecar) dicts in
    place. Returns whether ``per_target_dmg`` was mutated
    (``dmg_dirty``) so the caller knows to re-store it.

    Pure projection over the passed dicts — no ``live`` mutation.
    """
    dmg_dirty = False
    for active_effect in active:
        # Equipped enchantments and other
        # ActiveEffects carry mechanically-relevant `changes` entries
        # (Foundry-shaped: attack.roll.bonus / damage.bonus /
        # ac.bonus / save.bonus / save.<ability>.bonus). Fold their
        # int-valued mode=add changes into the engine's attack and
        # save sidecar surfaces so the resolvers see them on
        # monster-driven turns. Dice formulas ("1d4") pass through as
        # additive strings — the handler's existing parser already
        # handles them.
        #
        # An ``applicable_action_types`` restriction containing
        # ``"attack"`` (a +1 weapon) routes the effect's
        # attack.roll.bonus / damage.bonus to the weapon-only sidecars
        # below, so it never buffs a spell attack.
        applicable = active_effect.flags.get("applicable_action_types")
        applicable_set: set[str] | None = None
        if isinstance(applicable, list) and applicable:
            applicable_set = {str(a).lower() for a in applicable}
        for change in active_effect.changes:
            # Rage's ``system.traits.dr.value`` resistance change.
            # Foundry ``mode=2`` on this key means "add to the resistance SET"
            # (value is a damage-type string like ``"bludgeoning"``), not a
            # numeric bonus — so it must bypass BOTH the ``mode != "add"`` guard
            # and the signed-string coercion below. Append the cleaned type into
            # the ``resistances`` sidecar list ``apply.py`` unions with the
            # target's static resistances. Producer-only fix.
            if change.key == _FOUNDRY_RESISTANCE_KEY:
                dmg_type = str(change.value).strip().strip('"').strip()
                if dmg_type:
                    existing = per_target_dmg.get("resistances")
                    resist_list = list(existing) if existing else []
                    if dmg_type not in resist_list:
                        resist_list.append(dmg_type)
                    per_target_dmg["resistances"] = resist_list
                    dmg_dirty = True
                continue
            if change.mode != "add":
                continue
            if change.key in _FOUNDRY_SAVE_MODE_KEYS:
                step = _flat_change_value(change.value) or 0
                side = "passive_save_adv" if step > 0 else "passive_save_dis"
                ability = _FOUNDRY_SAVE_MODE_KEYS[change.key]
                per_target_entry.setdefault(side, []).append(ability)
                _name_save_mode(per_target_entry, ability, active_effect.name)
                continue
            # F1d — the three D20-test buckets land on INT sidecars, so they are
            # folded before the signed-dice-string coercion below.
            if (
                change.key in _FOUNDRY_CHECK_BONUS_KEYS
                or change.key in _FOUNDRY_SKILL_BONUS_KEYS
                or change.key in _FOUNDRY_PER_ABILITY_SAVE_KEYS
            ):
                _fold_d20_test_bonus(change, per_target_check, per_target_entry)
                continue
            val = change.value
            if isinstance(val, bool):
                continue
            if isinstance(val, int):
                signed_str = f"{val:+d}"
            elif isinstance(val, str) and val:
                signed_str = val if val.startswith("-") else f"+{val}"
            else:
                continue
            key = change.key
            # Route attack/damage by action-type tag. Effects
            # tagged ["attack"] (right-hand weapon enchantments)
            # write to a weapon-only sidecar surface
            # (passive_weapon_to_hit_bonus / passive_weapon_damage_bonus);
            # untagged effects write to the
            # broadly-applicable passive_to_hit_bonus /
            # passive_damage_bonus that buff weapon AND spell
            # attacks alike. Defensive buckets (ac/save) ignore
            # the tag — they apply against any attacker.
            weapon_only = applicable_set is not None and "attack" in applicable_set
            if key in _FOUNDRY_ATTACK_BONUS_KEY_TO_SIDECAR:
                # Foundry-native attack-bonus keys: each normalizes into its OWN
                # category-scoped to-hit sidecar. An effect restricted to weapon
                # attacks adds nothing to a spell attack, whatever keys it has.
                if weapon_only and key in _FOUNDRY_SPELL_ATTACK_BONUS_KEYS:
                    continue
                to_hit_field = _FOUNDRY_ATTACK_BONUS_KEY_TO_SIDECAR[key]
                existing = per_target_dmg.get(to_hit_field)
                per_target_dmg[to_hit_field] = (
                    f"{existing} {signed_str}" if existing else signed_str.lstrip("+")
                )
                dmg_dirty = True
                continue
            elif key in _FOUNDRY_DAMAGE_BONUS_KEY_TO_SIDECAR:
                # Rage's ``system.bonuses.mwak.damage`` (melee weapon attack
                # damage) and its ``rwak``/``msak``/``rsak`` siblings
                # 's ranged-weapon analog + melee/ranged spell-attack
                # damage). Each normalizes into its OWN category-scoped
                # damage-bonus sidecar; attack.py gates each on the swing's
                # own melee/ranged + weapon/spell shape.
                sidecar_field = _FOUNDRY_DAMAGE_BONUS_KEY_TO_SIDECAR[key]
                existing = per_target_dmg.get(sidecar_field)
                per_target_dmg[sidecar_field] = (
                    f"{existing} {signed_str}" if existing else signed_str.lstrip("+")
                )
                dmg_dirty = True
                continue
            elif key == _FOUNDRY_SPELL_DC_BONUS_KEY:
                # A flat/dice bonus to the CASTER's own spell save DC (e.g. a
                # Rod of the Pact Keeper). Folds into the save-DC path
                # (build_context.py::_spell_dc_bonus) on top of the real
                # spellcasting-ability formula from item 1.
                existing = per_target_dmg.get("passive_spell_dc_bonus")
                per_target_dmg["passive_spell_dc_bonus"] = (
                    f"{existing} {signed_str}" if existing else signed_str.lstrip("+")
                )
                dmg_dirty = True
                continue
            elif key == "system.bonuses.abilities.save":
                key = "save.bonus"
            elif key == "system.attributes.ac.bonus":
                # SRD Shield's own change key (Foundry-native path). Alias to
                # the existing "ac.bonus" branch below — not a new branch
                # the branch already existed, the key never matched).
                key = "ac.bonus"
            if key == "attack.roll.bonus":
                field = "passive_weapon_to_hit_bonus" if weapon_only else "passive_to_hit_bonus"
                existing = per_target_dmg.get(field)
                per_target_dmg[field] = (
                    f"{existing} {signed_str}" if existing else signed_str.lstrip("+")
                )
                dmg_dirty = True
            elif key == "save.bonus":
                # project ONLY the
                # generic save.bonus into the action-agnostic
                # sidecar. Per-ability buckets (save.wisdom.bonus,
                # save.dexterity.bonus) would silently leak into
                # every saving throw via passive_save_bonus.
                # combat.saving_throw and resolve_check read
                # per-ability buckets directly from active_effects
                # via apply_changes_to_check so the
                # per-ability path is functional without the
                # sidecar projection.
                existing = per_target_entry.get("passive_save_bonus")
                per_target_entry["passive_save_bonus"] = (
                    f"{existing} {signed_str}" if existing else signed_str.lstrip("+")
                )
            elif key == "ac.bonus":
                existing = per_target_entry.get("passive_ac_bonus")
                per_target_entry["passive_ac_bonus"] = (
                    f"{existing} {signed_str}" if existing else signed_str.lstrip("+")
                )
            elif key == "damage.bonus":
                field = "passive_weapon_damage_bonus" if weapon_only else "passive_damage_bonus"
                existing = per_target_dmg.get(field)
                per_target_dmg[field] = (
                    f"{existing} {signed_str}" if existing else signed_str.lstrip("+")
                )
                dmg_dirty = True
    return dmg_dirty


def _project_target_modifiers(
    c: Combatant,
    live: _LiveCombat,
    passive_damage_modifiers: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Project one combatant's per-target save/check entries, folding SRD
    conditions, per-creature resistances/immunities, and active-effect changes.

    Mutates ``passive_damage_modifiers[c.entity_id]`` in place (the damage
    projection lands there directly). Returns ``(save_entry, check_entry)``;
    both are always present (F1d — every combatant carries the six ability-check
    modifiers, so the check entry is no longer condition-gated).
    """
    cond_names = [ac.condition for ac in c.conditions]
    damage_proj = project_passive_damage_modifiers(cond_names)
    save_proj = project_passive_save_modifiers(cond_names)
    check_proj = project_passive_check_modifiers(
        cond_names, fear_source_in_sight=_fear_source_in_sight(live, c)
    )
    # Merge per-creature damage_resistances / damage_immunities (from the
    # monster/character stat block) into the condition-derived projection.
    # SRD §Damage Resistance / §Damage Immunity — both sources are
    # additive (resistance + resistance does not stack per SRD, but
    # union-set membership reflects that correctly: the handler only
    # checks set membership, not count).
    if c.damage_resistances:
        merged_res = list(damage_proj.get("resistances", []) or [])
        for dt in c.damage_resistances:
            if dt not in merged_res:
                merged_res.append(dt)
        damage_proj["resistances"] = merged_res
    if c.damage_immunities:
        merged_imm = list(damage_proj.get("immunities", []) or [])
        for dt in c.damage_immunities:
            if dt not in merged_imm:
                merged_imm.append(dt)
        damage_proj["immunities"] = merged_imm
    # fold the creature's static damage vulnerabilities into the same
    # sidecar (the ONLY producer — vulnerability has no condition-derived
    # source). ``apply.py`` reads ``sidecar["vulnerabilities"]`` and doubles a
    # matching hit. Mirrors the resistances/immunities merge above exactly.
    if c.damage_vulnerabilities:
        merged_vuln = list(damage_proj.get("vulnerabilities", []) or [])
        for dt in c.damage_vulnerabilities:
            if dt not in merged_vuln:
                merged_vuln.append(dt)
        damage_proj["vulnerabilities"] = merged_vuln
    if any(damage_proj.values()):
        passive_damage_modifiers[c.entity_id] = dict(damage_proj)
    # Per-target ``saves`` ability-code → modifier projection. SRD 5.2
    # §Saving Throws: ``d20 + ability modifier + proficiency bonus (if
    # proficient in that save)``. All six abilities project through
    # ``actor_stats.save_modifier`` (F1c), which reads the hydrated
    # ability scores, ``save_proficiencies`` and the level/CR-derived
    # proficiency bonus off the ``Combatant``. save.py reads
    # ``entry["saves"][ability]`` on the lower-case ability key.
    per_target_entry: dict[str, Any] = dict(save_proj)
    per_target_entry["saves"] = {ab: save_modifier(c, ab).total for ab in ABILITY_CODES}
    for hindered in save_proj["passive_save_dis"]:
        # Restrained; the other conditions on this list fail the save without a roll.
        _name_save_mode(per_target_entry, hindered, "Restrained")

    # Active-effect projection: fold each live effect's Foundry-shaped
    # ``changes`` (Bless +1d4 save, Bane −1d4 save, +1 weapon, etc.) into
    # the per-target save_modifiers and attack-side
    # passive_damage_modifiers. The canonical store is
    # ``live.active_effects[entity_id]`` (event-log-derived). The typed
    # change-fold below is the sole source of these passive modifiers;
    # condition-derived save adv/dis comes from the SRD-condition
    # projection (``project_passive_save_modifiers``).
    # Per-actor ability/skill CHECK projection. SRD 5.2 §D20 Tests: an ability
    # check is ``d20 + ability modifier``, plus the proficiency bonus when the
    # actor is proficient in the skill used (doubled with Expertise). All six
    # ability modifiers and every proficient skill project through
    # ``actor_stats.check_modifier`` (F1a); the condition-derived adv/dis lists
    # (``passive_check_adv`` / ``passive_check_dis``) are MERGED, not replaced,
    # and ``disadvantage`` is their resolved boolean for consumers that want the
    # answer rather than the list. ``activities/check.py`` reads
    # ``entry["skills"][slug]`` first, falling back to
    # ``entry["ability_mods"][ability]``.
    check_entry: dict[str, Any] = dict(check_proj)
    check_entry["ability_mods"] = {ab: check_modifier(c, ab).total for ab in ABILITY_CODES}
    skills: dict[str, int] = {}
    for skill in c.skill_proficiencies:
        ability = skill_ability(skill)
        if ability is None:
            # Not an SRD skill slug (a tool proficiency, or a Foundry 3-letter
            # code): no governing ability to project, so the check falls back to
            # the ability modifier rather than guessing.
            continue
        skills[skill] = check_modifier(c, ability, skill).total
    check_entry["skills"] = skills
    check_entry["disadvantage"] = bool(check_proj.get("passive_check_dis"))
    check_entry["disadvantage_causes"] = list(_condition_check_sources(live, c).causes)

    active = live.active_effects.get(c.entity_id, [])
    if active:
        per_target_dmg = passive_damage_modifiers.get(c.entity_id, dict(damage_proj))
        dmg_dirty = _fold_active_effect_changes(
            active, per_target_dmg, per_target_entry, check_entry
        )
        if dmg_dirty:
            passive_damage_modifiers[c.entity_id] = per_target_dmg
        gain = _set_ac_gain(c, active)
        if gain:
            added = per_target_entry.get("passive_ac_bonus")
            per_target_entry["passive_ac_bonus"] = f"{added} +{gain}" if added else str(gain)

    return per_target_entry, check_entry


def _project_caster_pools(
    live: _LiveCombat, caster: Combatant
) -> tuple[dict[Any, dict[str, Any]], dict[str, dict[str, int]], dict[str, Any]]:
    """Project the active caster's spell book, available slots, and counter
    pool. Pure — reads ``live`` and ``caster``, mutates nothing.

    Returns ``(spell_book, available_slots, counter_state)``.
    """
    spell_book: dict[Any, dict[str, Any]] = {}
    available_slots: dict[str, dict[str, int]] = {}
    counter_state: dict[str, Any] = {"custom_counters": {}, "spell_slots": {}}
    # Slots — handler keys by str(level); CharacterSpec carries int keys.
    slots = live.spell_slots_by_entity.get(caster.entity_id, {})
    if slots:
        slot_str_keyed = {str(level): int(count) for level, count in slots.items()}
        available_slots[caster.entity_id] = slot_str_keyed
        counter_state["spell_slots"] = dict(slot_str_keyed)
    # Spell book — resolve slugs through the bundled lib corpus. Unknown
    # slugs are silently dropped (the lib is the source of truth for what
    # can be cast). This maps to typed ``Spell`` instances; the
    # live ``cast``-delegation seam (``_build_cast_spell_book``) keys spells
    # by Foundry uuid off the resolved intent's own activities instead, so
    # this projection is not that seam's source — it is kept as a per-caster
    # known-spells view (narration/UI), separate from delegation.
    spells_known = live.spells_known_by_entity.get(caster.entity_id, [])
    if spells_known:
        lib_loader = get_lib_loader()
        caster_book: dict[str, Any] = {}
        for slug in spells_known:
            spell = lib_loader.get_spell(slug)
            if spell is not None:
                caster_book[slug] = spell
        if caster_book:
            spell_book[caster.entity_id] = caster_book
    # Custom counters — per-caster bag flowed into the single-caster
    # counter_state dict (the handler reads the global accessor).
    counters = live.custom_counters_by_entity.get(caster.entity_id, {})
    if counters:
        counter_state["custom_counters"] = {k: dict(v) for k, v in counters.items()}
    return spell_book, available_slots, counter_state


#: Species traits: "You have Advantage on saving throws you make to avoid or end
#: the Poisoned [Frightened, Charmed] condition."
_ADVANTAGE_TO_AVOID: Final = {
    "dwarven-resilience": "poisoned",
    "brave": "frightened",
    "fey-ancestry": "charmed",
}


def _avoided_with_advantage(live: _LiveCombat, c: Combatant) -> list[str]:
    """The conditions ``c`` has Advantage on saves to avoid or end. A shape-shifted
    creature has none: species traits aren't among what SRD 5.2 Wild Shape and
    Polymorph let it retain."""
    if c.species_slug is None or c.entity_id in live.transforms:
        return []
    granted = _granted_feature_slugs(c)
    return [condition for trait, condition in _ADVANTAGE_TO_AVOID.items() if trait in granted]


def _build_hydration_payload(live: _LiveCombat, caster: Combatant | None = None) -> dict[str, Any]:
    """Project the hydration-payload kwargs from live combat state.

    Two projection scopes:

    * **Per-combatant** (keyed by ``entity_id``): ``existing_temp_hp``,
      ``passive_damage_modifiers``, ``save_modifiers``, ``check_modifiers``,
      ``existing_concentration``. Derived from canonical
      ``Combatant`` fields (``temp_hp``,
      ``conditions``, ``concentration_effect_id``) plus the SRD-condition
      projection in ``conditions``.

    * **Per-caster** (single dict for the current evaluator turn): the
      ``_counter_state`` accessor is a single dict the handler reads as
      "the active caster's pool", so we project from ``caster``'s
      ``spell_slots`` and ``custom_counters`` only. ``spell_book`` and
      ``available_slots`` are also per-caster maps (``{caster_id: {...}}``)
      but the spell handler only ever reads the active caster's row, so
      we narrow projection to ``caster`` to avoid loading the SRD asset
      corpus for every combatant.

    Active-effect modifier projection (Bless +1d4, Bane −1d4, +1 weapon,
    etc.) is folded in from each combatant's
    ``active_effects`` row by reading the effects'
    Foundry-shaped ``changes`` directly (the typed change-fold). The
    int/dice ``add`` changes surface on the per-target ``save_modifiers`` /
    ``passive_damage_modifiers`` entries under ``passive_save_bonus`` /
    ``passive_to_hit_bonus`` / ``passive_ac_bonus`` / ``passive_damage_bonus``
    keys. Condition-derived save adv/dis come from the SRD-condition
    projection (``project_passive_save_modifiers`` →
    ``passive_save_adv`` / ``passive_save_dis``).

    ``caster=None`` (e.g. the start-of-combat hydration test path)
    projects per-combatant surfaces only; per-caster pools resolve to
    the canonical empty shape.
    """
    existing_temp_hp: dict[str, int] = {c.entity_id: int(c.temp_hp) for c in live.initiative}

    # ── Per-target passive modifiers (from SRD conditions) ──────────────────
    passive_damage_modifiers: dict[str, dict[str, Any]] = {}
    save_modifiers: dict[str, dict[str, Any]] = {}
    check_modifiers: dict[str, dict[str, Any]] = {}
    for c in live.initiative:
        per_target_entry, check_entry = _project_target_modifiers(c, live, passive_damage_modifiers)
        save_modifiers[c.entity_id] = per_target_entry
        check_modifiers[c.entity_id] = check_entry

    # SRD 5.2 §Actions in Combat — Dodge: "you make Dexterity saving throws
    # with Advantage" while the benefit is active. Folded onto the SAME
    # per-target ``passive_save_adv`` list ``build_context.py`` reshapes
    # into ``ActivityResolutionContext.passive_save_adv`` — no separate
    # sidecar. SRD 5.2 gives this DEX-save half no "can see" conjunct at
    # all — unlike the sibling attack-disadvantage half, whose "if you can
    # see the attacker" conjunct is applied at the ``target_dodging`` ctx
    # sites (C16b, ``_combatant_can_see``), this half stays unconditioned
    # on vision.
    for c in live.initiative:
        if _dodge_benefit_active(live, c):
            save_modifiers[c.entity_id]["passive_save_adv"].append("DEX")
            _name_save_mode(save_modifiers[c.entity_id], "DEX", "Dodge")
        if avoided := _avoided_with_advantage(live, c):
            save_modifiers[c.entity_id]["save_adv_against"] = avoided

    # ── C12 — SRD 5.2 Exhaustion ``-2 x level`` on every D20 Test, per entity ─
    # Only exhausted entities get a row, so an unexhausted combat hands the
    # resolvers an EMPTY dict and every d20 is byte-identical to before.
    d20_penalty: dict[str, int] = {}
    for c in live.initiative:
        penalty = d20_test_penalty(c.conditions)
        if penalty != 0:
            d20_penalty[c.entity_id] = penalty

    # ── Per-combatant concentration map ─────────────────────────────────────
    # SRD §Concentration — surface ``{effect_name, effect_id}`` per the
    # spell-handler contract (it reads ``effect_name``). The orchestrator
    # does not yet carry effect-name metadata on Combatant; we mirror
    # ``effect_id`` as the name so the single-conc check fires (matching
    # the stub-fixture behavior in ``test_orchestrator_hydration``).
    existing_concentration: dict[str, dict[str, Any]] = {}
    for c in live.initiative:
        if c.concentration_effect_id:
            existing_concentration[c.entity_id] = {
                "effect_id": c.concentration_effect_id,
                "effect_name": c.concentration_effect_id,
            }

    # ── Per-caster spell book + slots + counter pool ───────────────────────
    if caster is not None:
        spell_book, available_slots, counter_state = _project_caster_pools(live, caster)
    else:
        spell_book = {}
        available_slots = {}
        counter_state = {"custom_counters": {}, "spell_slots": {}}

    # IEffect parent/child graph: empty initially; the per-evaluation
    # ``triggering_ieffect`` flows through ``ctx.variables`` for now.
    ieffect_graph: dict[str, Any] = {}

    # C18 §Monster action economy — Legendary Resistance. Fresh
    # COPIES per resolution: ``activities/save_primitive.roll_save`` mutates
    # both dicts in place on a conversion, and ``_sync_legendary_resistance``
    # reads the resulting ``LegendaryResistanceUsed`` events afterward rather
    # than these dicts directly, so mutating a throwaway copy here is safe.
    legendary_resistance_armed = dict(live.legendary_resistance_armed)
    legendary_resistances_remaining_by_entity = {
        c.entity_id: c.legendary_resistances_remaining
        for c in live.initiative
        if MonsterTraitMechanic.LEGENDARY_RESISTANCE in c.trait_mechanics
    }
    return {
        "passive_damage_modifiers": passive_damage_modifiers,
        "save_modifiers": save_modifiers,
        "check_modifiers": check_modifiers,
        "d20_test_penalty": d20_penalty,
        "existing_temp_hp": existing_temp_hp,
        "counter_state": counter_state,
        "spell_book": spell_book,
        "available_slots": available_slots,
        "existing_concentration": existing_concentration,
        "ieffect_graph": ieffect_graph,
        "legendary_resistance_armed": legendary_resistance_armed,
        "legendary_resistances_remaining_by_entity": legendary_resistances_remaining_by_entity,
    }


# ── Areas of effect ─────────────────────────────────────────────────────────

# SRD 5.2 §Areas of Effect — an activity that resolves against creatures and
# carries a measured template (Foundry ``target.template``: Fireball's
# sphere/20, Burning Hands' cone/15) affects the creatures in its area, whatever
# the intent: a spell, a feature (a Breath Weapon) or an item (the Pipes of
# Haunting). ``dnd5e_engine.areas`` holds the pure geometry and selection; this
# section places the area, applies it and reports it (``AreaTargeted``).

# The intents that resolve activities: the ones whose area, or whose
# excluded_target_ids, the gate checks. An attack never places an area (_area_plan).
_AREA_INTENTS: Final[frozenset[IntentType]] = frozenset(
    {"attack", "cast_spell", "use_item", "use_feature"}
)


@dataclass(frozen=True)
class _AreaPlan:
    """How an intent's area activity resolves (``_area_plan``)."""

    activity: Any
    #: ``None`` for a template the engine can't place (a ``wall``, a formula size).
    template: AreaTemplate | None
    #: How far from the actor its point of origin can be; ``None`` for an area
    #: that starts at the actor or has no range in feet.
    range_ft: int | None
    #: "up to N creatures" (``areas.creature_count``).
    count: int | None
    #: The creatures a counted area names: ``target_ids``, else a lone
    #: ``target_id`` for a count of one ("a creature you can see").
    named_ids: tuple[str, ...]
    #: Whether its text leaves the actor out wherever the area lies.
    spares_actor: bool

    @property
    def places_template(self) -> bool:
        """The engine enumerates the template's cells: a template it can place,
        unless the intent names the creatures a counted area affects."""
        return self.template is not None and not (self.count is not None and self.named_ids)

    @property
    def placed_at_a_point(self) -> bool:
        """The area appears at a point within a range, and so needs no path to the
        creatures in it. One for a single creature is that creature's (Phantasmal
        Force: "in the mind of a creature that you can see within range")."""
        return self.template is not None and self.template.anchor == "target" and self.count != 1


#: The one SRD 5.2 area at a point that spares its caster, which the data has no field
#: for. Entangle: "Each creature (other than you) in the area when you cast the spell".
_AREAS_SPARING_THE_CASTER: Final = frozenset({"entangle"})


def _area_plan(intent: PlayerIntent, activities: Sequence[Any]) -> _AreaPlan | None:
    """The intent's area activity and how it resolves, or ``None`` when its
    activities resolve against a named target.

    SRD 5.2 §Making an Attack: an attack roll always targets one creature or
    object, so no intent whose resolved activities include an attack roll
    ever area-expands — an ``attack`` intent itself, or a multi-function item
    or feature (the Rod of Lordly Might's buttons, Javelin of Lightning's
    thrown attack alongside its Lightning Bolt) that bundles one with a
    templated save, damage or heal. A ``use_item`` that resolves more than
    one activity because no ``activity_id`` picked one and none is charged
    is itself ambiguous and never area-expands either (Horn of Blasting's
    Blow Horn alongside its other functions); an item whose area activity is
    chosen via ``activity_id`` or is the charged one still gets its area. A
    feature with several activities never gets here without ``activity_id``
    (``_resolve_feature_invocation``).

    An item whose one resolved activity casts a spell (a Wand of Fireballs, a
    Necklace of Fireballs bead) places that spell's area, as the spell would
    (``_delegated_cast``), or the area the item states for it
    (``_with_item_template``).
    """
    if intent.intent_type == "attack":
        return None
    if intent.intent_type == "use_item" and not intent.activity_id and len(activities) > 1:
        return None
    wrapper: CastActivity | None = None
    delegated = _delegated_cast(intent, activities)
    if delegated is not None:
        [wrapper], activities = activities, delegated[0].activities
    if any(a.kind == "attack" for a in activities):
        return None
    activity = area_activity(activities)
    if activity is None:
        return None
    if wrapper is not None:
        activity = _with_item_template(activity, wrapper)
    spell = delegated[0] if delegated is not None else None
    if intent.intent_type == "cast_spell":
        spell = get_lib_loader().get_spell(intent.spell_id or "")
    if wrapper is not None and wrapper.range.override:
        range_ft = _range_ft(wrapper.range)
    elif spell is not None:
        range_ft = _range_ft(spell.range)
    else:
        range_ft = _range_ft(activity.range)
    # A direction alone asks for a Cube from the actor's own space.
    at_a_point = range_ft is not None and (
        intent.direction is None or intent.target_zone_id is not None
    )
    count = creature_count(activity)
    named: tuple[str, ...] = ()
    if count is not None:
        if intent.target_ids:
            named = tuple(intent.target_ids)
        elif count == 1 and intent.target_id:
            named = (intent.target_id,)
    return _AreaPlan(
        activity=activity,
        template=area_template(activity, at_a_point=at_a_point),
        range_ft=range_ft,
        count=count,
        named_ids=named,
        spares_actor=spell is not None and spell.slug in _AREAS_SPARING_THE_CASTER,
    )


def _with_item_template(activity: Any, wrapper: CastActivity) -> Any:
    """``activity``, the area of the spell an item casts, with the template (and
    the range, where it states one) of the item's own ``cast`` activity in place
    of the spell's. ``activity`` itself when the item overrides no template.

    SRD 5.2 Cloak of Arachnida: "You can cast Web (save DC 13). The web created
    by the spell fills twice its normal area." Whom the area affects stays the
    spell's to say: the override's ``affects`` is not read."""
    if not (wrapper.target.override and wrapper.target.template.type):
        return activity
    update: dict[str, Any] = {
        "target": activity.target.model_copy(update={"template": wrapper.target.template})
    }
    if wrapper.range.override:
        update["range"] = wrapper.range
    return activity.model_copy(update=update)


def _aimed_cell(live: _LiveCombat, intent: PlayerIntent) -> str | None:
    """The cell an area is aimed at: the one the intent names, else its target's."""
    if intent.target_zone_id is not None:
        return intent.target_zone_id
    return live.actor_zone.get(intent.target_id) if intent.target_id else None


def _aoe_direction(
    live: _LiveCombat, caster_id: str, intent: PlayerIntent, template: AreaTemplate
) -> tuple[int, int] | None:
    """Aim vector for a directional template: the intent's ``direction``, else
    the one that covers the cell it is aimed at (``aim_through``); ``None`` when
    neither exists."""
    if intent.direction is not None:
        return intent.direction
    caster_cell = live.actor_zone.get(caster_id)
    cell = _aimed_cell(live, intent)
    if caster_cell is None or cell is None:
        return None
    return aim_through(live.topology, template, caster_cell, cell)


def _area_origin(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent, template: AreaTemplate
) -> str:
    """The area's SRD 5.2 point of origin: the cell a Sphere, a Cylinder or a Cube
    within range is aimed at (Fireball, Web), else the actor's cell (Burning Hands,
    Thunderwave, an Emanation)."""
    actor_cell = live.actor_zone[actor_id]
    if template.anchor == "target":
        return _aimed_cell(live, intent) or actor_cell
    return actor_cell


def _area_cover_origin(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent, activities: Sequence[Any]
) -> str | None:
    """SRD 5.2 §Cover — "if a target is behind an area of effect's point of
    origin, measure cover from that point": the placed area's origin, or
    ``None`` (the actor's cell) when the intent places no template."""
    plan = _area_plan(intent, activities)
    if plan is None or plan.template is None or not plan.places_template:
        return None
    return _area_origin(live, actor_id, intent, plan.template)


def _area_target_failure(
    live: _LiveCombat,
    current: Combatant,
    actor_id: str,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
) -> CombatEvent | None:
    """``target_invalid`` for an area the intent can't resolve, ``out_of_range``
    for one whose point of origin is out of its range or has no clear path to it,
    before anything is spent; ``None`` otherwise. One of the
    ``pre_resolution_gates``.

    - A Cone, Cube or Line with no aim: no ``direction``, no cell and no other
      named creature (SRD 5.2: it extends "in a direction its creator chooses").
    - A named cell that isn't on the map, or is blocked.
    - ``excluded_target_ids`` naming a creature not in the combat, or sent with
      an intent that resolves no area of your choice and none that the actor can
      sculpt (``_sculpts_around``).
    - A counted area naming more creatures than it affects, one creature
      twice, a creature not in the combat, or one outside the area around a
      named cell.
    """
    if intent.intent_type not in _AREA_INTENTS:
        return None
    if intent.intent_type == "attack":
        if intent.excluded_target_ids is None:
            return None
        return AttackFailed(actor_id=actor_id, target_id=intent.target_id, reason="target_invalid")
    activities = _resolve_intent_activities(
        intent,
        feature_invocation,
        current,
        stat_block_slug=_current_stat_block_slug(live, actor_id),
    ).activities
    plan = _area_plan(intent, activities)
    in_combat = {c.entity_id for c in live.initiative}
    placed = (
        plan.template
        if plan is not None
        and (plan.places_template or (plan.placed_at_a_point and intent.target_zone_id is not None))
        else None
    )
    invalid = (
        (placed is not None and _area_unaimed(live, actor_id, intent, placed))
        or (
            intent.excluded_target_ids is not None
            and (
                plan is None
                or not set(intent.excluded_target_ids) <= in_combat
                or not (is_choice(plan.activity) or _sculpts_around(live, current, intent, plan))
            )
        )
        or (
            plan is not None
            and plan.count is not None
            and (
                len(plan.named_ids) > plan.count
                or len(set(plan.named_ids)) != len(plan.named_ids)
                or not set(plan.named_ids) <= in_combat
                or (placed is not None and _names_outside(live, intent, plan, placed))
            )
        )
    )
    if invalid:
        reason: CastFailedReason = "target_invalid"
    elif (
        plan is not None
        and placed is not None
        and placed.anchor == "target"
        and plan.range_ft is not None
        and not _in_range_with_los(
            live.topology,
            live.actor_zone[actor_id],
            _area_origin(live, actor_id, intent, placed),
            plan.range_ft,
        )
    ):
        reason = "out_of_range"
    else:
        return None
    return CastFailed(actor_id=actor_id, spell_id=intent.spell_id or "", reason=reason)


def _sculpts_around(
    live: _LiveCombat, caster: Combatant, intent: PlayerIntent, plan: _AreaPlan
) -> bool:
    """SRD 5.2 Sculpt Spells: "When you cast an Evocation spell that affects other
    creatures that you can see, you can choose a number of them equal to 1 plus the
    spell's level. The chosen creatures automatically succeed on their saving throws
    against the spell, and they take no damage if they would normally take half
    damage on a successful save." Nothing is left of such an area for a creature
    that succeeds and takes no damage, so the chosen ones count as excluded."""
    spell = get_lib_loader().get_spell(intent.spell_id or "")
    chosen = intent.excluded_target_ids or ()
    if (
        intent.intent_type != "cast_spell"
        or spell is None
        or spell.school != "evo"
        or plan.activity.kind != "save"
        or _SCULPT_SPELLS not in _granted_feature_slugs(caster)
    ):
        return False
    return (
        len(chosen) <= 1 + (intent.slot_level or spell.level)
        and caster.entity_id not in chosen
        and all(
            _combatant_can_see(live, caster, c) for c in live.initiative if c.entity_id in chosen
        )
    )


def _names_outside(
    live: _LiveCombat, intent: PlayerIntent, plan: _AreaPlan, template: AreaTemplate
) -> bool:
    """Whether a counted area at a named cell names a creature that isn't in it."""
    if intent.target_zone_id is None or not plan.named_ids:
        return False
    cells = area_cells(live.topology, template, intent.target_zone_id, None)
    return any(live.actor_zone.get(named) not in cells for named in plan.named_ids)


def _area_unaimed(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent, template: AreaTemplate
) -> bool:
    """Whether an area that needs an aim has none, or one off the map."""
    if intent.target_zone_id is not None and not _is_map_cell(live, intent.target_zone_id):
        return True
    if template.directional:
        return _aoe_direction(live, actor_id, intent, template) is None
    return (
        template.shape == "cube"
        and template.anchor == "target"
        and _aimed_cell(live, intent) is None
    )


def _activities_bear_effects(activities: Sequence[Any]) -> bool:
    """True iff any activity carries effect riders (``effects[]``).

    A self-buff (Shield, Mirror Image, Disguise Self) hangs its mechanical
    payload as effect riders on a ``UtilityActivity``; with no riders there is
    nothing to apply to the caster and the self-target default is a no-op we
    should skip.
    """
    return any(getattr(a, "effects", None) for a in activities)


def _activities_target_self(activities: Sequence[Any]) -> bool:
    """True iff every activity's ``target.affects.type`` is ``"self"``, or it
    is a check, which its user makes (Fast Hands: "Make a Dexterity (Sleight
    of Hand) check").

    A class-feature invocation (Rage's self-buff, Second Wind's self-heal) names
    no foe, so the named-target filter yields ``[]`` and the rider/heal would
    apply to nobody. The typed ``target.affects.type == "self"`` is the
    authoritative self-target signal (mirrors the spell self-target default).
    """
    return all(
        getattr(a, "kind", None) == "check"
        or getattr(getattr(a.target, "affects", None), "type", None) == "self"
        for a in activities
    )


def _item_damages_its_user(intent: PlayerIntent, activities: Sequence[Any]) -> bool:
    """True iff a ``use_item`` resolves only damage whose ``target.affects`` is
    its user (the Staff of Power's and the Staff of the Magi's Retributive
    Strike)."""
    return (
        intent.intent_type == "use_item"
        and bool(activities)
        and all(a.kind == "damage" and a.target.affects.type == "self" for a in activities)
    )


def _spell_is_self_or_targetless(cast_spell: Spell | None, named_target_id: str | None) -> bool:
    """True iff a cast resolves onto the caster rather than a named foe.

    Two shapes qualify: a spell whose typed ``range.units`` is ``self``/``touch``
    (Shield, Mirror Image, Disguise Self), OR any cast that named no target and
    is not an AoE (the AoE branch sets its own target list from the template), nor
    a spell with an area at a point within its range that the resolved activities
    don't carry or place (Stinking Cloud, Silence).
    """
    if cast_spell is not None and cast_spell.range.units in (
        SpellRangeUnits.SELF,
        SpellRangeUnits.TOUCH,
    ):
        return True
    return named_target_id is None and not (
        cast_spell is not None
        and _range_ft(cast_spell.range) is not None
        and any(activity.target.template.type for activity in cast_spell.activities)
    )


def _placed_area(
    live: _LiveCombat,
    actor: Combatant,
    intent: PlayerIntent,
    plan: _AreaPlan,
    template: AreaTemplate,
) -> AreaPreview:
    """Where an intent's template lies and whom it affects: the one selection
    behind both the resolution (``_area_targets``) and ``preview_area``. Emits
    nothing, draws no dice and changes nothing.

    The template is placed at its point of origin, aimed and trimmed to the
    cells with line of effect; ``areas.select_affected`` then applies the
    activity's ``affects`` (an "each enemy" type, "of your choice", "up to N"),
    the caster included only where the geometry and the choice say so —
    Fireball still hits the caster in its own radius.
    """
    origin = _area_origin(live, actor.entity_id, intent, template)
    # The ``_area_target_failure`` gate already refused an unaimed Cone, Cube
    # or Line before anything was spent.
    direction = (
        _aoe_direction(live, actor.entity_id, intent, template) if template.directional else None
    )
    cells = area_cells(live.topology, template, origin, direction)
    in_area = [
        c.entity_id
        for c in live.initiative
        if c.is_alive
        and live.actor_zone.get(c.entity_id) in cells
        and not (plan.spares_actor and c.entity_id == actor.entity_id)
    ]
    allies = _allied_ids(live, actor.entity_id)
    selection = select_affected(
        in_area,
        affects_type=plan.activity.target.affects.type,
        choice=is_choice(plan.activity),
        count=plan.count,
        harmful=is_harmful([plan.activity]),
        excluded_ids=intent.excluded_target_ids,
        is_enemy=lambda other: _is_enemy(live, actor.entity_id, other),
        is_ally=allies.__contains__,
    )
    return AreaPreview(
        shape=template.shape,
        size_ft=template.size_ft,
        origin=origin,
        direction=direction,
        cells=tuple(sorted(cells, key=parse_cell)),
        affected_ids=selection.affected_ids,
        spared_ids=selection.spared_ids,
    )


def _area_targets(
    live: _LiveCombat, actor: Combatant, intent: PlayerIntent, plan: _AreaPlan
) -> list[Combatant]:
    """The creatures an intent's area affects (SRD 5.2 §Areas of Effect).

    A template the engine can place is placed (``_placed_area``) and reported
    in an ``AreaTargeted``. A counted area whose creatures the intent names
    affects exactly those. A template the engine can't place (a ``wall``, a
    formula size) affects the named target only.
    """
    alive = [c for c in live.initiative if c.is_alive]
    excluded = intent.excluded_target_ids or ()
    if plan.template is None:
        _LOGGER.warning(
            "aoe_template_unsupported type=%s size=%r — falling back to the named target",
            plan.activity.target.template.type,
            plan.activity.target.template.size,
        )
        return [c for c in alive if c.entity_id == intent.target_id and c.entity_id not in excluded]
    by_id = {c.entity_id: c for c in alive}
    if not plan.places_template:
        return [by_id[i] for i in plan.named_ids if i in by_id and i not in excluded]
    area = _placed_area(live, actor, intent, plan, plan.template)
    _emit(
        live,
        AreaTargeted(
            actor_id=actor.entity_id,
            source_id=_area_source_id(intent),
            shape=area.shape,
            size_ft=area.size_ft,
            origin=area.origin,
            direction=area.direction,
            affected_ids=list(area.affected_ids),
            excluded_ids=list(area.spared_ids),
        ),
    )
    return [by_id[i] for i in area.affected_ids]


def _area_source_id(intent: PlayerIntent) -> str:
    """The slug of what makes the area: the spell, item or feature the intent
    names."""
    source = {
        "cast_spell": intent.spell_id,
        "use_item": intent.item_id,
        "use_feature": intent.feature_id,
    }
    return source.get(intent.intent_type) or ""


# ── Teleporting (SRD 5.2 Teleportation) ─────────────────────────────────────


def _teleport_of(intent: PlayerIntent, activities: Sequence[Any]) -> Teleport | None:
    """The teleport an intent makes: a spell's own, that of the spell an item
    casts (Cape of the Mountebank), or a feature's."""
    if intent.intent_type == "use_feature":
        return TELEPORT_FEATURES.get(intent.feature_id or "")
    if intent.intent_type == "cast_spell":
        return TELEPORT_SPELLS.get(intent.spell_id or "")
    delegated = _delegated_cast(intent, activities)
    return TELEPORT_SPELLS.get(delegated[0].slug) if delegated is not None else None


def _companion_cell(live: _LiveCombat, travelers: Collection[str], destination: str) -> str | None:
    """The space next to ``destination`` a companion arrives in: the first free
    one in a fixed order."""
    taken = {destination, *_occupied_cells(live, exclude=travelers)}
    near = _grid_cells_by_distance(live.topology, destination, 5)
    return next((cell for cell in near if cell not in taken), None)


def _teleport_failure(
    live: _LiveCombat,
    current: Combatant,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
) -> CombatEvent | None:
    """Why a teleport can't lead to ``target_zone_id``, before anything is spent:
    ``target_invalid`` for a space off the map, blocked or occupied, or a companion
    who can't come along; ``out_of_range`` for one too far away or, where the text
    asks for it, out of sight. ``None`` otherwise.

    Dimension Door names what happens in an occupied space ("each take 4d6 Force
    damage, and the teleportation fails"). The map shows which spaces are, so the
    cast is refused instead. A spell that names no cell moves nobody."""
    if intent.intent_type not in ("cast_spell", "use_item", "use_feature"):
        return None
    activities = _resolve_intent_activities(intent, feature_invocation, current).activities
    teleport = _teleport_of(intent, activities)
    cell = intent.target_zone_id
    if teleport is None or (cell is None and intent.intent_type != "use_feature"):
        return None
    reason: CastFailedReason | None = None
    here = live.actor_zone[current.entity_id]
    if cell is None or not _is_free_cell(live, cell):
        reason = "target_invalid"
    elif not (
        _sees_cell(live, current, cell, teleport.range_ft)
        if teleport.seen
        else live.topology.within_range(here, cell, teleport.range_ft)
    ):
        reason = "out_of_range"
    elif teleport.takes_a_companion and intent.target_id not in (None, current.entity_id):
        companion = _find_combatant(live, intent.target_id or "")
        if (
            companion is None
            or not companion.is_alive
            or _is_enemy(live, current.entity_id, companion.entity_id)
            or not live.topology.within_range(here, live.actor_zone[companion.entity_id], 5)
            or _companion_cell(live, (current.entity_id, companion.entity_id), cell) is None
        ):
            reason = "target_invalid"
    if reason is None:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id=intent.spell_id or "", reason=reason)


def _apply_teleport(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent, activities: Sequence[Any]
) -> None:
    """Move the actor, and its companion, where ``_teleport_failure`` found that
    they can go. It costs no movement and provokes no Opportunity Attack."""
    teleport, cell = _teleport_of(intent, activities), intent.target_zone_id
    if teleport is None or cell is None:
        return
    travelers = {current.entity_id: cell}
    if teleport.takes_a_companion and intent.target_id not in (None, current.entity_id):
        companion = intent.target_id or ""
        beside = _companion_cell(live, (current.entity_id, companion), cell)
        travelers[companion] = cast(str, beside)
    left = {traveler: live.actor_zone[traveler] for traveler in travelers}
    # Both arrive before either is told of: a grapple between them holds.
    live.actor_zone.update(travelers)
    for traveler, there in travelers.items():
        _emit(
            live,
            CombatantMoved(
                actor_id=traveler,
                from_zone=left[traveler],
                to_zone=there,
                distance_ft=live.topology.distance_ft(left[traveler], there) or 0,
                forced=False,
            ),
        )


# ── Concentration writeback ─────────────────────────────────────────────────


def _begins_concentration(event: CombatEvent) -> bool:
    """Whether ``event`` applies an effect its caster now concentrates on. The anchor of
    a spell that goes on without a creature in it (``_end_hold``) begins nothing."""
    return (
        isinstance(event, EffectApplied)
        and bool(event.effect.flags.get("concentration"))
        and not event.effect.flags.get(_GOES_ON_FLAG)
    )


def _writeback_concentration(live: _LiveCombat, caster: Combatant, pre_event_count: int) -> None:
    """Project post-evaluation concentration events onto the caster's Combatant.

    Per SRD §Concentration the caster carries at most one concentration
    effect at a time. When the evaluator emits ``EffectApplied(is_concentration=True)``
    during this turn, the caster's ``concentration_effect_id`` must be
    updated so the next ``_build_hydration_payload`` projects the existing
    concentration onto the sidecar (the ieffect2 handler's single-conc
    rule reads it). Symmetric: when ``ConcentrationDropped`` or an
    ``EffectExpired`` for the caster's tracked effect fires, clear it.

    ``EffectApplied`` does not carry the caster's id; we rely on the
    canonical pairing — the *current actor* (active caster on this turn)
    is the one who emits the concentration spell. Events on prior turns
    are ignored via ``pre_event_count`` slicing.
    """
    new_events = live.event_log[pre_event_count:]
    tracked_name: str | None = None
    for ev in new_events:
        if isinstance(ev, EffectApplied) and _begins_concentration(ev):
            # The active caster is the one who initiated this concentration
            # spell. ``EffectApplied`` carries ``target_id`` on the
            # embedded ActiveEffect (the affected combatant) but not the
            # source caster — pairing by "active turn" is the canonical
            # projection here.
            tracked_name = ev.effect.id
        elif isinstance(ev, ConcentrationDropped) and ev.target_id == caster.entity_id:
            tracked_name = None
    # Find caster's index in initiative and update in place. ``Combatant``
    # is a pydantic model; ``model_copy`` returns a new instance.
    for idx, c in enumerate(live.initiative):
        if c.entity_id == caster.entity_id:
            if tracked_name is not None and c.concentration_effect_id != tracked_name:
                live.initiative[idx] = c.model_copy(
                    update={"concentration_effect_id": tracked_name}
                )
            elif tracked_name is None and c.concentration_effect_id is not None:
                # Only clear if a ConcentrationDropped was observed this turn —
                # not when no conc events fired at all (the absent EffectApplied
                # case is "nothing happened", not "concentration dropped").
                cleared = any(
                    isinstance(ev, ConcentrationDropped) and ev.target_id == caster.entity_id
                    for ev in new_events
                )
                if cleared:
                    live.initiative[idx] = c.model_copy(update={"concentration_effect_id": None})
            break


# ── Persistent IEffect-graph lifecycle linkage ──────────────────────────────


def _record_effect_lifecycle_links(
    live: _LiveCombat,
    caster: Combatant,
    pre_event_count: int,
    *,
    actx: ActivityResolutionContext | None = None,
    concentration_max_rounds: int | None = None,
) -> None:
    """Project this turn's effect-application events into persistent lifecycle state.

    The ieffect2 handler's ``ctx.parent_chain`` is per-evaluation; the
    cross-turn cascade walks (concentration drop → expire dependent
    effects → remove sourced conditions) need a persistent index. We
    walk the slice of ``live.event_log`` produced by this evaluator
    call and fold three pieces of structure into ``_LiveCombat``:

    * ``concentration_chain[caster_id][effect_name] = [target_ids]`` —
      every ``EffectApplied(is_concentration=True)`` emitted while
      ``caster`` was the active actor is owned by that caster. The
      damage-driven concentration save in ``_emit`` consults this map
      to decide whether to roll a save; ``_drop_concentration`` walks
      it to cascade EffectExpired across every target.

    * ``conditions_by_effect[(target_id, effect_name)] = [conditions]``
      — every ``ConditionApplied`` that lands on a target within the
      same evaluator call as an ``EffectApplied`` for that target is
      attributed to that effect. SRD §Hold Person installs the
      paralyzed condition as a structured passive on the ieffect2 node,
      so the canonical pairing in the event stream is *(EffectApplied,
      ConditionApplied)* on the same target inside the save's fail
      branch. The orchestrator does not need IR-level parent links to
      observe this — the emit order is the load-bearing signal.

    * ``repeat_save_on_turn_end[identity]`` — for an effect of a spell whose
      text gives a way out of it (``Spell.ending``), that way, with the DC of
      the save that let the effect in, else the caster's spell save DC out of
      ``actx``. Effects that end together share one spec.

    Linkage scope: only events emitted by THIS evaluator call (the
    ``pre_event_count`` slice). Events from prior turns have already
    been folded in; re-walking them would double-count.
    """
    new_events = live.event_log[pre_event_count:]
    # SRD 5.2 §Concentration — "You lose Concentration on an effect the
    # moment you start casting a spell that requires Concentration."
    # (Foundry mixin.mjs:470-476 ends the oldest effect before beginning
    # the new one; attributes.concentration.limit is 1 for every SRD
    # creature.) When THIS resolution applied a new concentration effect
    # and the caster already had a chain from a PRIOR resolution, cascade
    # the old drop first. Identities applied within this same slice (one
    # multi-target cast) are never dropped against each other, and a
    # same-spell/same-target recast (identical identity tuple) is a
    # silent refresh rather than a drop-and-reapply.
    new_conc_identities = [
        (ev.effect.target_id, ev.effect.id, ev.effect.origin)
        for ev in new_events
        if isinstance(ev, EffectApplied) and _begins_concentration(ev)
    ]
    if new_conc_identities:
        prior = [
            entry
            for entry in live.concentration_chain.get(caster.entity_id, [])
            if entry not in new_conc_identities
        ]
        if prior:
            live.concentration_chain[caster.entity_id] = prior
            _drop_concentration(live, caster.entity_id)
        if concentration_max_rounds is not None:
            live.concentration_rounds_remaining[caster.entity_id] = concentration_max_rounds
        else:
            live.concentration_rounds_remaining.pop(caster.entity_id, None)
    # Per-target tracking within this slice.
    last_failed_save_by_target: dict[str, SaveRolled] = {}
    last_effect_by_target: dict[str, ActiveEffect] = {}
    for ev in new_events:
        if isinstance(ev, SaveRolled) and ev.cause == "activity" and not ev.succeeded:
            last_failed_save_by_target[ev.target_id] = ev
            continue
        if isinstance(ev, EffectApplied):
            applied = ev.effect
            _record_ending(
                live, caster, applied, last_failed_save_by_target.get(applied.target_id), actx
            )
            if _begins_concentration(ev):
                chain = live.concentration_chain.setdefault(caster.entity_id, [])
                identity = (applied.target_id, applied.id, applied.origin)
                if identity not in chain:
                    chain.append(identity)
            last_effect_by_target[applied.target_id] = applied
            continue
        if isinstance(ev, ConditionApplied):
            eff = last_effect_by_target.get(ev.target_id)
            if eff is None:
                continue
            key = (ev.target_id, eff.id, eff.origin)
            live.conditions_by_effect.setdefault(key, []).append(ev.condition)
            continue
    # _writeback_concentration ran before this fold and pointed
    # concentration_effect_id at the new effect; _drop_concentration's
    # inline clear (correct for every other drop path) wiped it. Restore.
    if new_conc_identities:
        new_effect_id = new_conc_identities[-1][1]
        for idx, c in enumerate(live.initiative):
            if c.entity_id == caster.entity_id:
                if c.concentration_effect_id != new_effect_id:
                    live.initiative[idx] = c.model_copy(
                        update={"concentration_effect_id": new_effect_id}
                    )
                break


def _record_ending(
    live: _LiveCombat,
    caster: Combatant,
    applied: ActiveEffect,
    failed_save: SaveRolled | None,
    actx: ActivityResolutionContext | None,
) -> None:
    """Keep how ``applied``'s target gets free of it, if its spell's text says how. An
    effect whose conditions the target is immune to holds nobody."""
    ending = _spell_ending(applied)
    target = _find_combatant(live, applied.target_id)
    if actx is None or ending is None or target is None:
        return
    if applied.statuses and all(ac.source_effect_id != applied.id for ac in target.conditions):
        return
    assert applied.source is not None  # ``_spell_ending`` read it
    identity = (applied.target_id, applied.id, applied.origin)
    # Caught again by the same spell: one hold, and one save against it.
    live.active_effects[applied.target_id] = [
        *(
            e
            for e in live.active_effects[applied.target_id]
            if (e.id, e.origin) != (applied.id, applied.origin)
        ),
        applied,
    ]
    for (target_id, *_), specs in live.repeat_save_on_turn_end.items():
        for spec in specs:
            if (
                target_id == applied.target_id
                and spec.get("spell_id") == applied.source.id
                and spec["caster_id"] == caster.entity_id
                and identity not in spec["effects"]
            ):
                spec["effects"].append(identity)
                return
    live.repeat_save_on_turn_end[identity] = [
        {
            "ability": ending.save.ability if ending.save is not None else None,
            "dc": failed_save.dc if failed_save is not None else spell_save_dc(actx),
            "caster_id": caster.entity_id,
            "source_id": failed_save.source_id if failed_save is not None else applied.source.id,
            "spell_id": applied.source.id,
            "slot_level": actx.slot_level,
            "ending": ending,
            "effects": [identity],
            "successes": 0,
            "failures": 0,
        }
    ]


def _spell_ending(effect: ActiveEffect) -> SpellEnding | None:
    """``Spell.ending`` of the spell ``effect`` comes from, if that is about ``effect``."""
    if effect.source is None or effect.source.kind != "spell":
        return None
    spell = get_lib_loader().get_spell(effect.source.id)
    if spell is None or spell.ending is None:
        return None
    held = {
        effect_id_from_name(pe.name)
        for pe in spell.passive_effects
        if pe.id in spell.ending.effects
    }
    return spell.ending if effect.id in held else None


#: ``ActiveEffect.flags`` key marking a concentration anchor: the caster-side
#: effect a concentration spell holds when its resolution applied no
#: concentration effect of its own.
_ANCHOR_FLAG: Final = "concentration_anchor"

#: ``ActiveEffect.flags`` key of the anchor a running spell keeps its caster's
#: concentration on once its last creature is free of it.
_GOES_ON_FLAG: Final = "concentration_goes_on"


def _anchor_identity(spell_slug: str, caster_id: str) -> tuple[str, str, str]:
    """``caster_id``'s anchor for ``spell_slug`` as a ``concentration_chain``
    entry, ``(target_id, effect_id, origin)``: the caster holds it."""
    return (caster_id, f"effect:{spell_slug}", f"cast:{spell_slug}:{caster_id}")


def _apply_concentration_anchor(
    live: _LiveCombat, caster: Combatant, spell: Spell | None, pre_event_count: int
) -> None:
    """Anchor a concentration spell whose resolution applied no concentration
    effect (a summon, a construct, a save every target passed) on its caster.

    Concentration begins only from an applied concentration effect, yet SRD 5.2
    holds for every such spell: "You lose Concentration on an effect the moment
    you start casting a spell that requires Concentration". The anchor carries
    no changes and no duration of its own, so C13 governs it like any other
    concentration effect: one at a time, the damage CON save, Incapacitated and
    death, the spell's maximum duration and the drop intent. C13 keeps an
    identical chain entry across resolutions, so a recast of the same spell
    first ends the running one — otherwise its dependents would outlive it."""
    if spell is None or not spell.concentration:
        return
    if any(_begins_concentration(ev) for ev in live.event_log[pre_event_count:]):
        return
    if _anchor_identity(spell.slug, caster.entity_id) in live.concentration_chain.get(
        caster.entity_id, []
    ):
        _drop_concentration(live, caster.entity_id)
    _emit_anchor(live, caster.entity_id, spell)


def _emit_anchor(live: _LiveCombat, caster_id: str, spell: Spell, **flags: bool) -> None:
    target_id, effect_id, origin = _anchor_identity(spell.slug, caster_id)
    _emit(
        live,
        EffectApplied(
            effect=ActiveEffect(
                id=effect_id,
                name=spell.name,
                origin=origin,
                target_id=target_id,
                flags={"concentration": True, _ANCHOR_FLAG: True} | flags,
                source=EffectSource(kind="spell", id=spell.slug, name=spell.name),
            )
        ),
    )


def _fold_resolution_outcome(
    live: _LiveCombat,
    caster: Combatant,
    *,
    spell: Spell | None,
    actx: ActivityResolutionContext | None,
    pre_event_count: int,
    concentration_max_rounds: int | None = None,
) -> None:
    """Fold one resolution into live state, the same way at every cast site
    (on-turn, monster, readied). The anchor comes first so C13's writeback and
    lifecycle links see it like any concentration effect: they record the
    chain and end a different concentration the caster held before this
    resolution. ``actx`` is the resolution's context, ``None`` when nothing
    resolved."""
    _apply_transform_requests(live, caster, actx)
    _apply_transform_riders(live, caster, actx, pre_event_count)
    _end_superseded_enchantments(live, caster, actx, pre_event_count)
    _apply_concentration_anchor(live, caster, spell, pre_event_count)
    _apply_construct_requests(live, caster, actx)
    _apply_summon_requests(live, caster, actx)
    _writeback_concentration(live, caster, pre_event_count)
    _record_effect_lifecycle_links(
        live,
        caster,
        pre_event_count,
        actx=actx,
        concentration_max_rounds=concentration_max_rounds,
    )


def _hook_run_end_of_turn_saves(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_end`` hook — adapt ``_run_end_of_turn_saves`` to ``TurnHook``."""
    if actor_id is None:
        return
    _run_end_of_turn_saves(live, actor_id)


def _hook_tick_durations(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_end`` hook — adapt ``_tick_durations_at_turn_end`` to ``TurnHook``."""
    if actor_id is None:
        return
    _tick_durations_at_turn_end(live, actor_id)


def _hook_expire_timed_effects(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_end`` hook — adapt ``_expire_timed_effects_at_turn_end`` to ``TurnHook``."""
    if actor_id is None:
        return
    _expire_timed_effects_at_turn_end(live, actor_id)


def _hook_concentration_expiry(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_end`` hook — SRD 5.2 §Concentration maximum duration.

    Decrements the caster-keyed rounds counter at the CASTER's own turn end
    and cascades the drop (reason="duration") at zero. The cast turn's own
    turn end counts as round 1 of the duration. No RNG."""
    if actor_id is None:
        return
    remaining = live.concentration_rounds_remaining.get(actor_id)
    if remaining is None:
        return
    if remaining > 1:
        live.concentration_rounds_remaining[actor_id] = remaining - 1
        return
    _drop_concentration(live, actor_id, reason="duration")


def _hook_expire_vex_grants(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_end`` hook — SRD 5.2 §Weapon Mastery / Vex:
    "before the end of your NEXT turn". Decrements every rounds-remaining
    counter under the ENDING actor's own ``live.vex_grants`` entry (this
    actor is the GRANTOR, never the grantee); a counter reaching 0 drops —
    the grant fired the moment its holder made ITS next attack roll against
    that target (``_pop_vex_grants``) before this can ever be reached in
    the common case, so this hook is chiefly the "never attacked again"
    lapse path. No RNG."""
    if actor_id is None:
        return
    grants = live.vex_grants.get(actor_id)
    if not grants:
        return
    for target_id in list(grants):
        grants[target_id] -= 1
        if grants[target_id] <= 0:
            del grants[target_id]
    if not grants:
        del live.vex_grants[actor_id]


_RAGE_FEATURE: Final = "rage"
_PERSISTENT_RAGE_FEATURE: Final = "persistent-rage"
# The id ``passive_effect_to_active_effect`` gives the corpus effect named
# "Rage"; a Rage a host seeds through ``start_combat`` carries it too.
_RAGE_EFFECT_ID: Final = "effect:rage"

_WILD_SHAPE_FEATURE: Final = "wild-shape"
# The effect a Wild Shape form rides (C21): not concentration; it ends through
# ``_end_wild_shape``.
_WILD_SHAPE_EFFECT_ID: Final = "effect:wild-shape"


def _rage_effect(live: _LiveCombat, entity_id: str) -> ActiveEffect | None:
    """``entity_id``'s live Rage, or ``None`` when it isn't raging."""
    return _live_effect(live, entity_id, _RAGE_EFFECT_ID)


def _end_rage(live: _LiveCombat, entity_id: str, reason: EffectExpiryReason) -> None:
    """End ``entity_id``'s Rage, if it has one."""
    rage = _rage_effect(live, entity_id)
    if rage is not None:
        _emit(
            live,
            EffectExpired(
                effect_id=rage.id, target_id=entity_id, origin=rage.origin, reason=reason
            ),
        )


def _has_persistent_rage(live: _LiveCombat, entity_id: str) -> bool:
    """SRD 5.2 Persistent Rage (Barbarian 15): "your Rage is so fierce that it
    now lasts for 10 minutes without you needing to do anything to extend it
    from round to round." """
    c = _find_combatant(live, entity_id)
    return c is not None and _PERSISTENT_RAGE_FEATURE in _granted_feature_slugs(c)


def _end_rage_on_incapacitation(live: _LiveCombat, entity_id: str, condition: str) -> None:
    """SRD 5.2 Rage: "it ends early if you don Heavy armor or have the
    Incapacitated condition." ``condition`` is Incapacitated or implies it.
    Persistent Rage: "Your Rage ends early if you have the Unconscious
    condition (not just the Incapacitated condition)"."""
    if _rage_effect(live, entity_id) is None:
        return
    unconscious = is_condition_active(Condition.UNCONSCIOUS, [condition])
    if not unconscious and _has_persistent_rage(live, entity_id):
        return
    _end_rage(live, entity_id, "incapacitated")


def _extends_rage(live: _LiveCombat, actor_id: str, event: CombatEvent) -> bool:
    """One of SRD 5.2 Rage's roll extensions: "Make an attack roll against an
    enemy. Force an enemy to make a saving throw." ``SaveRolled`` names no
    source, so an enemy's save rolled during the barbarian's own turn counts as
    one it forced. An enemy's ``ConcentrationCheck`` does not: the attack or
    save that dealt the damage already extends Rage."""
    if isinstance(event, AttackRolled):
        return event.attacker_id == actor_id and _is_enemy(live, actor_id, event.target_id)
    return isinstance(event, SaveRolled) and _is_enemy(live, actor_id, event.target_id)


def _hook_rage_extension(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_end`` hook — SRD 5.2 Rage: "The Rage lasts until the end of your
    next turn ... Each time the Rage is extended, it lasts until the end of
    your next turn." At the barbarian's own turn end its Rage survives when
    this turn entered it or extended it — the Bonus Action, or a roll
    ``_extends_rage`` accepts — and otherwise ends with
    ``reason="not_extended"``. A Rage seeded through ``start_combat`` wasn't
    entered this turn, so its first turn must extend it. A Persistent Rage
    (Barbarian 15) needs no extension (``_has_persistent_rage``). No RNG."""
    if actor_id is None:
        return
    extended_by_bonus_action = actor_id in live.rage_bonus_extensions
    live.rage_bonus_extensions.discard(actor_id)
    rage = _rage_effect(live, actor_id)
    if (
        rage is None
        or extended_by_bonus_action
        or _effect_applied_during_current_turn(live, actor_id, (actor_id, rage.id, rage.origin))
        or any(_extends_rage(live, actor_id, ev) for ev in _current_turn_events(live, actor_id))
        or _has_persistent_rage(live, actor_id)
    ):
        return
    _end_rage(live, actor_id, "not_extended")


def _register_default_turn_hooks(live: _LiveCombat) -> None:
    """Register the engine's built-in turn-boundary hooks on ``live``.

    Registration order IS execution order. The two F3a hooks (duration tick,
    reaction-effect expiry) reproduce exactly where each used to run inline, so
    seeded replays are byte-identical apart from the new ``TurnPhase`` markers.
    F3b's ``engine:timed-effect-expiry`` is appended AFTER the round tick, so an
    effect carrying both a ``rounds`` counter and a ``seconds`` duration is
    resolved by the ``rounds`` counter first and the seconds branch then sees
    ``rounds is not None`` and stands down ("rounds wins" — see
    ``_expire_timed_effects_at_turn_end``).
    ``engine:concentration-expiry`` (C13) is appended LAST of the ``turn_end``
    hooks, after ``engine:timed-effect-expiry``, so a same-boundary repeat save
    (``engine:repeat-save``, registered first) still rolls against a live
    effect before the concentration cap can cascade its drop.
    ``engine:rage-extension`` (C20) is appended LAST among the ``turn_end``
    hooks: it reads only the ending turn's own events and Bonus-Action mark,
    and it runs after the ``rounds`` tick, so the corpus Rage's ``rounds: 10``
    stays the outer cap.
    ``engine:repeat-save`` is registered FIRST among the ``turn_end`` hooks: the
    SRD repeat save (Hold Person, Slow, Confusion) must resolve
    while its source effect is still live, so it runs before
    ``engine:duration-tick`` could expire that effect on the same boundary.
    Before F3a-follow-up this ran as a hand-placed call at two sites *above* the
    ``TurnPhase(turn_end)`` marker, which also let a bonus action trigger a
    second repeat save in the same turn; as a hook it runs exactly once per turn
    end, inside the phase it belongs to.
    Monster-side "start of turn" mechanics (recharge rolls, regeneration,
    legendary-action reset) do NOT append here — they run once per driven
    turn from ``_run_monster_turn_start``, called at the top of
    ``advance_monster_turn`` BEFORE the ``TurnStarted`` a host's legendary-
    action window is driven from. Later ongoing-damage-style clusters that
    genuinely fire on the engine's own ``TurnStarted``/``TurnEnded`` boundary
    append here rather than editing the advance path.
    """
    live.lifecycle.register("turn_end", _hook_run_end_of_turn_saves, key="engine:repeat-save")
    live.lifecycle.register("turn_end", _hook_tick_durations, key="engine:duration-tick")
    live.lifecycle.register(
        "turn_end", _hook_expire_timed_effects, key="engine:timed-effect-expiry"
    )
    live.lifecycle.register(
        "turn_end", _hook_concentration_expiry, key="engine:concentration-expiry"
    )
    live.lifecycle.register("turn_end", _hook_expire_vex_grants, key="engine:vex-expiry")
    live.lifecycle.register("turn_end", _hook_rage_extension, key="engine:rage-extension")
    live.lifecycle.register(
        "turn_start", _hook_expire_reaction_effects, key="engine:reaction-effect-expiry"
    )
    live.lifecycle.register(
        "turn_start", _hook_expire_at_turn_start, key="engine:turn-start-expiry"
    )


def _tick_durations_at_turn_end(live: _LiveCombat, actor_id: str) -> None:
    """Decrement ``ActiveEffect.duration.rounds`` on the actor's owned
    maintained effects at turn-end and emit ``EffectExpired``
    (reason=duration) when a count reaches zero.

    SRD §Combat: spells with a "rounds" duration count down once per
    round, at the **caster's** turn-end. Bless cast on three allies
    should still last 10 rounds total — not 10/3 ≈ 3 — so the tick is
    keyed to the caster, not each affected target. Effects without an
    active rounds counter (``rounds is None`` — permanent / item-
    equipped / non-rounds duration) skip the tick.

    Caster identification: effect ``origin`` follows the convention
    ``"cast:<slug>:<caster_id>"`` for spells; ``"item:<item_id>:<id>"``
    for equipped items. Only the cast-origin effects tick here, only
    when their caster's turn ends.

    For non-cast-origin effects with rounds (e.g. environmental traps
    or a future seed pattern that doesn't carry a caster), fall back to
    the target-turn-end tick so they still expire eventually.

    Pure on ``live.active_effects``: ``_emit`` consumes the
    ``EffectExpired`` we emit and removes the effect from the
    registry. We snapshot identities first so in-loop emissions don't
    invalidate the iteration.
    """
    to_expire: list[tuple[str, str, str]] = []
    # Walk every (target_id, effect) pair. Tick when the caster (parsed
    # from origin) matches the actor whose turn ended; for orphan
    # origins (no "cast:" prefix), tick at the target's turn-end as the
    # fallback.
    for target_id, target_effects in list(live.active_effects.items()):
        for idx, eff in enumerate(list(target_effects)):
            if eff.duration.rounds is None:
                continue
            # Concentration-gated effects (Bless, Bane, Faerie Fire, Hold
            # Person, Hunter's Mark) live and die with the caster's
            # concentration, not a round counter — SRD §Concentration. The
            # Foundry packs carry a ``duration.rounds`` purely for the
            # turn-tracker display (and some packs ship a too-short value,
            # e.g. Bane's ``rounds: 1``), so ticking it would expire the
            # spell prematurely. The concentration cascade (_drop_concentration
            # on a failed CON save / caster death) and the per-turn repeat
            # save own these effects' lifetimes.
            if eff.flags.get("concentration"):
                continue
            # Caster-keyed, with a target-keyed fallback for item /
            # environment / non-spell origins so they still expire (see
            # ``_duration_tick_matches_actor`` — F3b extracted this predicate
            # verbatim so the seconds branch keys off the same owner).
            if not _duration_tick_matches_actor(
                origin=eff.origin or "", target_id=target_id, actor_id=actor_id
            ):
                continue
            new_rounds = eff.duration.rounds - 1
            if new_rounds > 0:
                # Immutable replacement: previously-emitted EffectApplied
                # events hold references to the same ActiveEffect instance,
                # so in-place mutation would silently mutate captured event
                # payloads. Replace the slot in active_effects with a fresh
                # copy via model_copy and leave the original intact.
                new_duration = eff.duration.model_copy(update={"rounds": new_rounds})
                new_eff = eff.model_copy(update={"duration": new_duration})
                target_effects[idx] = new_eff
                continue
            identity = (target_id, eff.id, eff.origin)
            # A one-round spell effect is there for the round after the cast, so
            # it must reach the target's turn. Most say themselves on whose turn
            # they end, and carry a flag in place of this counter.
            if eff.origin.startswith("cast:") and _effect_applied_during_current_turn(
                live, actor_id, identity
            ):
                continue
            to_expire.append(identity)

    for target_id, effect_id, origin in to_expire:
        _emit(
            live,
            EffectExpired(
                effect_id=effect_id,
                target_id=target_id,
                origin=origin,
                reason="duration",
            ),
        )


#: SRD 5.2 §Duration — "a round represents about 6 seconds in the game world".
#: The conversion factor for ``ActiveEffectDuration.seconds`` -> rounds.
_SECONDS_PER_ROUND = 6


def _concentration_max_rounds(spell: Spell | None) -> int | None:
    """SRD 5.2 §Concentration maximum duration, in rounds (6 s each, SRD
    §Duration). ``None`` = no engine-tracked cap: non-concentration spells,
    the monster/no-spell paths, and non-metric durations (instantaneous /
    until-dispelled / until-destroyed / permanent / special)."""
    if spell is None or not spell.concentration:
        return None
    duration = spell.duration
    if duration.value is None:
        return None
    per_unit = {
        SpellDurationUnits.ROUND: 1,
        SpellDurationUnits.MINUTE: 10,
        SpellDurationUnits.HOUR: 600,
        SpellDurationUnits.DAY: 14400,
    }.get(duration.units)
    if per_unit is None:
        return None
    return duration.value * per_unit


def _duration_tick_matches_actor(*, origin: str, target_id: str, actor_id: str) -> bool:
    """Whether a round-scoped duration ticks now, at ``actor_id``'s turn end.

    Effect ``origin`` follows ``"cast:<slug>:<caster_id>"`` for spells,
    ``"action:<slug>:<creature_id>"`` for stat-block actions and
    ``"item:<item_id>:<id>"`` for equipped items. Cast- and action-origin
    effects tick at the CASTER's turn end (SRD §Combat: Bless on three allies still lasts ten
    rounds, not ten thirds). Everything else — item, environment, or a seeded
    effect with no caster in its origin — falls back to the TARGET's turn end
    so it still expires eventually.
    """
    if origin.startswith(("cast:", "action:")):
        return _origin_entity(origin) == actor_id
    return target_id == actor_id


def _current_turn_events(live: _LiveCombat, actor_id: str) -> list[CombatEvent]:
    """The events since ``actor_id``'s most recent ``TurnStarted`` — from a
    ``turn_end`` hook, the turn now ending. Empty before its first turn."""
    for i in range(len(live.event_log) - 1, -1, -1):
        ev = live.event_log[i]
        if isinstance(ev, TurnStarted) and ev.actor_id == actor_id:
            return live.event_log[i + 1 :]
    return []


def _effect_applied_during_current_turn(
    live: _LiveCombat, actor_id: str, identity: tuple[str, str, str]
) -> bool:
    """Was ``identity`` applied during the turn of ``actor_id`` that is ending?

    Read-only over ``live.event_log``: find the most recent
    ``TurnStarted(actor_id)`` (the turn now ending, since this is only called
    from a ``turn_end`` hook) and look for a matching ``EffectApplied`` after
    it. This is how "until the end of your NEXT turn" gets its one-turn grace
    without a side table — an effect applied on your own turn survives that
    turn's end; one applied on somebody else's turn dies at your very next
    one. Effects seeded into ``start_combat`` emit no ``EffectApplied`` and so
    read as "not applied this turn", which is the right answer for them.
    """
    target_id, effect_id, origin = identity
    return any(
        isinstance(ev, EffectApplied)
        and ev.effect.target_id == target_id
        and ev.effect.id == effect_id
        and ev.effect.origin == origin
        for ev in _current_turn_events(live, actor_id)
    )


def _expire_timed_effects_at_turn_end(live: _LiveCombat, actor_id: str) -> None:
    """F3b — the three duration shapes ``_tick_durations_at_turn_end`` does not own.

    Registered as the ``engine:timed-effect-expiry`` ``turn_end`` hook, right
    after the ``rounds`` tick. Every branch emits
    ``EffectExpired(reason="duration")`` and, like the round tick, snapshots the
    identities first so in-loop ``_emit`` calls (which pop the effect out of
    ``live.active_effects``) cannot invalidate the iteration. No RNG.

    ``turns`` — SRD durations counted in the *subject's* turns ("until the end
    of its next turn", Foundry's ``duration.turns``). Decremented at the
    TARGET's own turn end, not the caster's, and independent of any ``rounds``
    counter: whichever counter reaches zero first expires the effect.

    ``seconds`` — SRD §Duration puts a round at 6 seconds, so a seconds-valued
    duration is ``ceil(seconds / 6)`` rounds ticked exactly like ``rounds``
    (caster-keyed, via ``_duration_tick_matches_actor``). The derived counter is
    materialised ONCE into ``duration.rounds`` — decremented in the same pass,
    so ``seconds=12`` is indistinguishable from ``rounds=2`` — after which the
    pre-existing round tick owns it and this branch stands down. ``seconds`` is
    never mutated; it stays readable as the effect's narrative-time duration.
    An effect that arrives with BOTH ``rounds`` and ``seconds`` (Bless ships
    ``rounds=10, seconds=60``) is governed by ``rounds``: the seconds branch
    only fires when ``rounds is None``.

    ``flags["until_end_of_next_turn_of"] = <actor_id>`` — "until the end of
    your next turn". Expires at that actor's next turn end, with a one-turn
    grace when the effect was applied during that same actor's turn
    (``_effect_applied_during_current_turn``).

    Concentration-flagged effects are exempt from all three branches, exactly
    as they are from the round tick: the concentration cascade and the
    spell's own ways out own their lifetime, and the Foundry packs ship
    display-only counters on them (Hunter's Mark's ``seconds=600``).
    """
    to_expire: list[tuple[str, str, str]] = []
    for target_id, target_effects in list(live.active_effects.items()):
        for idx, eff in enumerate(list(target_effects)):
            if eff.flags.get("concentration"):
                continue
            duration = eff.duration
            expired = False

            # (1) turns — the TARGET's own turn end.
            if duration.turns is not None and target_id == actor_id:
                turns_left = duration.turns - 1
                if turns_left > 0:
                    duration = duration.model_copy(update={"turns": turns_left})
                else:
                    expired = True

            # (2) seconds -> ceil(seconds / 6) rounds, caster-keyed. Skipped
            # entirely once a rounds counter exists (rounds wins).
            if (
                not expired
                and duration.rounds is None
                and duration.seconds is not None
                and _duration_tick_matches_actor(
                    origin=eff.origin or "", target_id=target_id, actor_id=actor_id
                )
            ):
                whole_rounds = -(-duration.seconds // _SECONDS_PER_ROUND)
                rounds_left = whole_rounds - 1
                if rounds_left > 0:
                    duration = duration.model_copy(update={"rounds": rounds_left})
                else:
                    expired = True

            # (3) until the end of <actor>'s next turn.
            if (
                not expired
                and eff.flags.get("until_end_of_next_turn_of") == actor_id
                and not _effect_applied_during_current_turn(
                    live, actor_id, (target_id, eff.id, eff.origin)
                )
            ):
                expired = True

            if expired:
                to_expire.append((target_id, eff.id, eff.origin))
            elif duration is not eff.duration:
                # Immutable replacement — previously emitted EffectApplied
                # events hold the same ActiveEffect instance (see the round
                # tick's note), so never mutate the duration in place.
                target_effects[idx] = eff.model_copy(update={"duration": duration})

    for target_id, effect_id, origin in to_expire:
        _emit(
            live,
            EffectExpired(
                effect_id=effect_id,
                target_id=target_id,
                origin=origin,
                reason="duration",
            ),
        )


def _run_end_of_turn_saves(live: _LiveCombat, actor_id: str) -> None:
    """The saves ``actor_id`` repeats as its turn ends, one for each spell or
    stat-block action that holds it. SRD 5.2 Hold Person: "At the end of each of
    its turns, the target repeats the save, ending the spell on itself on a
    success"."""
    for identity, spec in _endings_of(live, actor_id):
        if _repeats_now(live, identity, spec):
            _repeat_save(live, identity, spec)


def _endings_of(
    live: _LiveCombat, entity_id: str
) -> Iterator[tuple[tuple[str, str, str], dict[str, Any]]]:
    """Each way out of what holds ``entity_id``, as long as the ones before it leave it
    alive and held."""
    for identity, specs in list(live.repeat_save_on_turn_end.items()):
        for spec in list(specs) if identity[0] == entity_id else ():
            held = live.repeat_save_on_turn_end.get(identity, ())
            if entity_id not in live.dead_ids and any(spec is each for each in held):
                yield identity, spec


def _repeats_now(live: _LiveCombat, identity: tuple[str, str, str], spec: dict[str, Any]) -> bool:
    """Whether the save of ``spec`` comes at the end of the turn that is ending."""
    ending: SpellEnding | None = spec.get("ending")
    if ending is None:
        when = ["next_turn_end" if spec.get("once") else "turn_end"]
    else:
        when = list(ending.save.when) if ending.save is not None else []
    if "next_turn_end" in when:
        return not _effect_applied_during_current_turn(live, identity[0], identity)
    if "turn_end_out_of_sight" in when:
        here, caster = (live.actor_zone.get(i) for i in (identity[0], spec["caster_id"]))
        if here is None or caster is None:
            return False
        return not live.topology.has_line_of_sight(here, caster)
    return "turn_end" in when


def _answer_damage(live: _LiveCombat, entity_id: str, dealer_id: str | None) -> None:
    """What damage does to the spells that hold ``entity_id``. SRD 5.2 Hypnotic
    Pattern: "The spell ends for an affected creature if it takes any damage";
    Suggestion: "until you or your allies deal damage to the target"; Dominate
    Person: "Whenever the target takes damage, it repeats the save"."""
    if live.tracked_hp[entity_id] <= 0 and _target_kind_for(live, entity_id) != "character":
        return
    for identity, spec in _endings_of(live, entity_id):
        ending: SpellEnding | None = spec.get("ending")
        if ending is None:
            continue
        by_casters_side = dealer_id in _allied_ids(live, spec["caster_id"])
        if ending.ends_on_damage == "any" or (
            ending.ends_on_damage == "casters_side" and by_casters_side
        ):
            _end_hold(live, identity, spec, reason="damage")
        elif ending.save is not None and "damage" in ending.save.when:
            _repeat_save(live, identity, spec, better=ending.save.advantage_on_damage)


def _repeat_save(
    live: _LiveCombat,
    identity: tuple[str, str, str],
    spec: dict[str, Any],
    *,
    better: bool = False,
) -> None:
    """One more save of ``identity``'s target against ``spec``, and what follows."""
    target = _find_combatant(live, identity[0])
    if target is None:  # pragma: no cover - whoever leaves takes its effects along
        return
    ending: SpellEnding | None = spec.get("ending")
    repeated = ending.save if ending is not None else None
    save = _roll_repeated_save(live, target, identity, spec, better=better)
    if save.succeeded:
        if repeated is None or not repeated.of_three or _third(spec, "successes"):
            _end_hold(live, identity, spec)
        return
    if "once" in spec:
        action, then = spec["once"]
        for effect in list(live.active_effects.get(target.entity_id, [])):
            if (effect.id, effect.origin) == identity[1:]:
                _expire_effect(live, effect, "duration")
        worse = _impose_action_condition(
            live, spec["caster_id"], target.entity_id, action, then, save=save
        )
        if worse and action.outcome is not None:
            _emit_outcome_text(
                live, spec["caster_id"], action, [target.entity_id], action.outcome.then_text
            )
        return
    if repeated is None or (repeated.of_three and not _third(spec, "failures")):
        return
    if repeated.failure_damage_activity is not None:
        _hurt_again(live, target, spec, repeated.failure_damage_activity)
    if repeated.failure_condition is not None:
        _worsen(live, identity, spec, cast(ConditionType, repeated.failure_condition))
    elif repeated.of_three:
        # SRD 5.2 Contagion: "If the target fails three of the saves, the spell
        # lasts for 7 days on it."
        live.repeat_save_on_turn_end.pop(identity, None)


def _third(spec: dict[str, Any], outcome: Literal["successes", "failures"]) -> bool:
    spec[outcome] += 1
    return bool(spec[outcome] >= 3)


def _roll_repeated_save(
    live: _LiveCombat,
    target: Combatant,
    identity: tuple[str, str, str],
    spec: dict[str, Any],
    *,
    better: bool,
) -> SaveRolled:
    """The target's real ability modifier and proficiency bonus, under the
    conditions it has now: SRD 5.2 Paralyzed and its like fail a Strength or
    Dexterity save without a die, Restrained rolls Dexterity at Disadvantage.
    Advantage comes from a species trait (``_avoided_with_advantage``), or from
    the spell when damage asked for the save (``better``)."""
    ability: Ability = spec["ability"]
    dc = int(spec["dc"])
    conditions = live.conditions_by_effect.get(identity) or [spec.get("condition", "")]
    save_proj = project_passive_save_modifiers(_condition_names(target))
    ability_upper = ability.upper()
    if ability_upper in save_proj.get("passive_save_auto_fail", []):
        roll = None
        succeeded = False
    else:
        modifier = save_modifier(target, ability).total + d20_test_penalty(target.conditions)
        hindered = ability_upper in save_proj.get("passive_save_dis", [])
        kept_from = [c for c in conditions if c in _avoided_with_advantage(live, target)]
        sources = AdvantageSources(
            advantage=(*(("trait",) if kept_from else ()), *(("effect",) if better else ())),
            disadvantage=("condition:target",) if hindered else (),
            causes=(
                *(("Restrained",) if hindered else ()),
                *(f"to end {condition.title()}" for condition in kept_from),
                *(("damaged",) if better else ()),
            ),
        )
        roll = roll_d20_test(live.rng, modifier, sources)
        succeeded = roll.total >= dc
    # C18 §Monster action economy — Legendary Resistance: this save bypasses
    # ``activities/save_primitive.roll_save``, so the conversion is decided here,
    # BEFORE ``SaveRolled`` is emitted (``LegendaryResistanceUsed`` follows it).
    lr_remaining = None if succeeded else _consume_armed_legendary_resistance(live, target)
    save = SaveRolled(
        target_id=target.entity_id,
        ability=ability,
        dc=dc,
        roll_total=roll.total if roll else 0,
        succeeded=succeeded or lr_remaining is not None,
        advantage=roll.mode if roll else "normal",
        natural=roll.kept if roll else None,
        modifier=roll.modifier if roll else 0,
        sources=list(roll.sources) if roll else [],
        causes=list(roll.causes) if roll else [],
        dice=list(roll.dice) if roll else [],
        source_entity_id=spec["caster_id"],
        source_id=spec.get("source_id"),
        cause="repeat",
    )
    _emit(live, save)
    if lr_remaining is not None:
        _emit_legendary_resistance_used(live, target.entity_id, lr_remaining)
    return save


def _hurt_again(
    live: _LiveCombat, target: Combatant, spec: dict[str, Any], activity_id: str
) -> None:
    """The damage a repeated save deals on a failure (SRD 5.2 Weird, Phantasmal Killer),
    as strong as the slot the spell was cast with."""
    caster = _find_combatant(live, spec["caster_id"])
    spell = get_lib_loader().get_spell(spec["spell_id"])
    if caster is None or spell is None:  # pragma: no cover - both held as the spell began
        return
    payload = _build_hydration_payload(live, caster=caster)
    ctx = build_activity_context(
        caster,
        [target],
        rng=live.rng,
        event_emitter=_resolution_emitter(live, caster),
        slot_level=spec["slot_level"],
        base_spell_level=spell.level,
        spellcasting_ability=None,
        concentration=False,
        source_passive_effects=[],
        spell_book={},
        passive_damage_modifiers=payload["passive_damage_modifiers"],
        save_modifiers=payload["save_modifiers"],
        undead_fortitude_holds=live.undead_fortitude_holds,
    )
    [activity] = [a for a in spell.activities if a.id == activity_id]
    deal_failed_save_damage(cast(SaveActivity, activity), ctx)


def _worsen(
    live: _LiveCombat,
    identity: tuple[str, str, str],
    spec: dict[str, Any],
    condition: ConditionType,
) -> None:
    """A failure turns what the spell gave into ``condition``, for the rest of its
    duration: SRD 5.2 Sleep's Unconscious, Flesh to Stone's Petrified."""
    target = _find_combatant(live, identity[0])
    effect = _known_effect(live, *identity)
    if target is None or effect is None or is_condition_immune(target, condition):
        _end_hold(live, identity, spec)
        return
    _expire_identity(live, identity, "duration")
    worse = effect.model_copy(update={"statuses": {condition}, "changes": []})
    _emit(live, EffectApplied(effect=worse))
    _emit(live, ConditionApplied(target_id=target.entity_id, condition=condition))
    live.conditions_by_effect[identity] = [condition]
    ending: SpellEnding = spec["ending"]
    live.repeat_save_on_turn_end[identity] = [
        spec | {"ending": ending.model_copy(update={"save": None})}
    ]


def _end_hold(
    live: _LiveCombat,
    identity: tuple[str, str, str],
    spec: dict[str, Any],
    *,
    reason: EffectExpiryReason = "freed",
) -> None:
    """``identity``'s target is free of the spell or action of ``spec``: all of its
    effects end together. The caster's concentration ends with the last creature it
    held, unless the spell goes on without one (``SpellEnding.spell_goes_on``): then
    the caster concentrates on the spell itself, as after a cast that caught nobody."""
    ended = spec.get("effects", [identity])
    caster_id = spec["caster_id"]
    chain = live.concentration_chain.get(caster_id, [])
    left = [entry for entry in chain if entry not in ended]
    last = len(left) < len(chain) and not any(_still_holds(live, *entry) for entry in left)
    ending: SpellEnding | None = spec.get("ending")
    goes_on = ending is not None and ending.spell_goes_on
    if last and not goes_on:
        _drop_concentration(live, caster_id, reason=reason)
    elif len(left) < len(chain):
        live.concentration_chain[caster_id] = left
    for each in ended:
        _expire_identity(live, each, reason)
    spell = get_lib_loader().get_spell(spec["spell_id"]) if last and goes_on else None
    if spell is not None:
        _emit_anchor(live, caster_id, spell, **{_GOES_ON_FLAG: True})
        anchor = _anchor_identity(spell.slug, caster_id)
        live.concentration_chain[caster_id] = [anchor]
        _update_combatant(live, caster_id, concentration_effect_id=anchor[1])


def _still_holds(live: _LiveCombat, target_id: str, effect_id: str, origin: str) -> bool:
    return target_id not in live.dead_ids and any(
        (e.id, e.origin) == (effect_id, origin) for e in live.active_effects.get(target_id, [])
    )


def _expire_identity(
    live: _LiveCombat, identity: tuple[str, str, str], reason: EffectExpiryReason
) -> None:
    """End one effect, and report the end of each condition it gave."""
    for effect in list(live.active_effects.get(identity[0], [])):
        if (effect.id, effect.origin) == identity[1:]:
            _expire_effect(live, effect, reason)
    live.repeat_save_on_turn_end.pop(identity, None)
    for condition in dict.fromkeys(live.conditions_by_effect.pop(identity, [])):
        _emit(
            live,
            ConditionRemoved(target_id=identity[0], condition=cast(ConditionType, condition)),
        )


# ── Public seam ─────────────────────────────────────────────────────────────


def _pc_condition_immunities(pc: PartyMemberSpec) -> list[str]:
    """Union the PC spec's ``condition_immunities`` with those projected from
    its always-on granted-feature ``system.traits.ci.value`` changes.

    A PC built via ``build_party_member`` already carries its projected
    condition immunities on the spec; a host that constructs a raw
    ``PartyMemberSpec`` (as the S02 druid does) still gets its always-on
    subclass/class condition immunities projected here at combat-build time —
    Nature's Ward on a level-10 Circle-of-Land druid. Idempotent: the union
    dedupes, so re-projecting a ``build_party_member`` PC is a no-op. Scoped to
    condition immunities only — a brand-new field, so this cannot change any
    existing combat's damage/senses behavior; resistances/senses/movement stay
    owned by ``build_party_member`` (re-projecting them here would double-count
    the walk-speed bonus).
    """
    immunities = list(pc.condition_immunities)
    classes = _class_levels(pc)
    if not (classes or pc.subclass_slug or pc.species_slug):
        return immunities
    loader = get_lib_loader()
    owners = feature_owners(
        classes=classes,
        subclass_slug=pc.subclass_slug,
        species_slug=pc.species_slug,
        level=pc.character_level,
        loader=loader,
    )
    changes: list[Any] = []
    for slug in leveled_feature_slugs([(doc, level) for _, doc, level in owners]):
        feature = loader.get_feature(slug)
        if feature is None:
            continue
        for passive in feature.passive_effects:
            if passive.transfer and not passive.disabled:
                changes.extend(passive.changes)
    derived = interpret_passive_stats(changes=changes, trait_grants=(), species_senses=None)
    for ci in derived.condition_immunities:
        if ci not in immunities:
            immunities.append(ci)
    return immunities


def _is_proficient_with_weapon(current: Combatant, weapon: Weapon | None) -> bool:
    """SRD 5.2 §Weapon Proficiency — "Anyone can wield a weapon, but you must
    have proficiency with it to add your Proficiency Bonus to an attack roll
    you make with it." (packs/_source/content24/chapter-6/equipment.yml, id
    dWQ2ZTLOuKr3PMAx). "A monster is proficient with any weapon in its stat
    block" (same source) — monsters never carry an explicit
    ``weapon_proficiencies`` list, so ``current.weapon_proficiencies is None``
    covers them for free.

    ``current.weapon_proficiencies is None`` is the unset sentinel: the host
    never opted into enforcement (``PartyMemberSpec.weapon_proficiencies``
    unset), so proficiency is assumed — this reproduces every pre-C15
    fixture byte-identically. ``weapon is None`` covers non-weapon resolution
    paths (spells, features) where proficiency never applies. Otherwise,
    proficient iff the caster's explicit list (empty for "proficient
    in nothing") names the weapon (``names_weapon``: its category, its slug or
    the kind it is).
    """
    if current.weapon_proficiencies is None or weapon is None:
        return True
    return names_weapon(current.weapon_proficiencies, weapon)


def _pc_weapon_masteries(pc: PartyMemberSpec) -> list[str] | None:
    """The weapons whose mastery property ``pc`` can use. When the spec names
    none, its classes decide: every weapon a Weapon Mastery feature could have
    chosen, since that choice is free to change after any Long Rest and a host
    that never made it is owed the feature. ``None`` (any weapon) for a class the
    dataset doesn't have, or no class."""
    if pc.weapon_masteries is not None:
        return list(pc.weapon_masteries)
    loader = get_lib_loader()
    classes = [(slug, loader.get_class(slug), level) for slug, level in _class_levels(pc).items()]
    if not classes or any(cls is None for _, cls, _ in classes):
        return None
    return sorted(
        {
            category
            for slug, cls, level in classes
            if cls is not None and weapon_mastery_count(cls, level)
            for category in mastery_categories(slug)
        }
    )


def _build_pc_combatants(
    party: list[PartyMemberSpec],
    combatants: list[Combatant],
    actor_zone: dict[str, str],
    tracked_hp: dict[str, int],
    spell_slots_by_entity: dict[str, dict[int, int]],
    pact_slots_by_entity: dict[str, dict[int, int]],
    spells_known_by_entity: dict[str, list[str]],
    custom_counters_by_entity: dict[str, dict[str, dict[str, int]]],
) -> None:
    """Append a ``Combatant`` per party member and populate the passed
    accumulator dicts (actor_zone, tracked_hp, spell_slots/pact_slots/
    spells_known/custom_counters) in place. Mutation-only helper — returns
    ``None``.
    """
    for pc in party:
        worn_armor, shield_equipped = _worn_armor(pc.equipment)
        combatants.append(
            Combatant(
                entity_id=pc.entity_id,
                entity_type="Character",
                name=pc.name,
                initiative=pc.initiative,
                hp_current=pc.hp_current,
                hp_max=pc.hp_max,
                ac=pc.ac,
                # C15 sentinel (mirrors weapon_proficiencies below): ``None``
                # when the host never explicitly set
                # ``PartyMemberSpec.attack_bonus`` — lets a bare-ability PC's
                # weapon attack fall through to the real ability-mod +
                # proficiency-bonus computation instead of being pinned to a
                # 0 override. See ``Combatant.attack_bonus``.
                attack_bonus=(pc.attack_bonus if "attack_bonus" in pc.model_fields_set else None),
                strength=pc.strength,
                dexterity=pc.dexterity,
                constitution=pc.constitution,
                intelligence=pc.intelligence,
                wisdom=pc.wisdom,
                charisma=pc.charisma,
                concentration_effect_id=pc.concentration_effect_id,
                creature_type=pc.creature_type,
                damage_resistances=list(pc.damage_resistances),
                physical_resistances_nonmagical_only=pc.physical_resistances_nonmagical_only,
                damage_immunities=list(pc.damage_immunities),
                damage_vulnerabilities=list(pc.damage_vulnerabilities),
                condition_immunities=_pc_condition_immunities(pc),
                senses=pc.senses,
                character_level=pc.character_level,
                base_speed=pc.base_speed,
                movement_remaining=pc.base_speed,
                movement_modes=pc.movement_modes,
                melee_reach_ft=pc.reach_ft,
                class_slug=pc.class_slug,
                classes=dict(pc.classes),
                fighting_styles=styles_from_feats(pc.feats, pc.fighting_style),
                feats=tuple(pc.feats),
                chosen_features=tuple(pc.chosen_features),
                chosen_traits=tuple(pc.chosen_traits),
                attuned_items=tuple(pc.attuned_items),
                equipment=tuple(pc.equipment),
                spell_abilities=dict(pc.spell_abilities),
                slotless_casts=tuple(pc.slotless_casts),
                at_will_casts=tuple(pc.at_will_casts),
                worn_armor=worn_armor,
                shield_equipped=shield_equipped,
                subclass_slug=pc.subclass_slug,
                species_slug=pc.species_slug,
                save_proficiencies=list(pc.save_proficiencies),
                skill_proficiencies=list(pc.skill_proficiencies),
                skill_expertise=list(pc.skill_expertise),
                # The unset sentinel: thread ``None`` when the host never
                # explicitly set the spec field (legacy "assume proficient"
                # behaviour, byte-identical to every pre-C15 fixture);
                # thread the real (possibly empty) list only when the host
                # opted in. See ``Combatant.weapon_proficiencies``.
                weapon_proficiencies=(
                    list(pc.weapon_proficiencies)
                    if "weapon_proficiencies" in pc.model_fields_set
                    else None
                ),
                weapon_masteries=_pc_weapon_masteries(pc),
            )
        )
        actor_zone[pc.entity_id] = pc.zone_id
        tracked_hp[pc.entity_id] = pc.hp_current
        if pc.spell_slots:
            spell_slots_by_entity[pc.entity_id] = dict(pc.spell_slots)
        if pc.pact_slots:
            pact_slots_by_entity[pc.entity_id] = dict(pc.pact_slots)
        if pc.spells_known:
            spells_known_by_entity[pc.entity_id] = list(pc.spells_known)
        if pc.custom_counters:
            custom_counters_by_entity[pc.entity_id] = {
                k: dict(v) for k, v in pc.custom_counters.items()
            }


def _build_foe_combatants(
    encounter: list[EncounterMemberSpec],
    combatants: list[Combatant],
    actor_zone: dict[str, str],
    tracked_hp: dict[str, int],
    monster_slug_by_entity: dict[str, str],
    xp_value_by_entity: dict[str, int],
) -> None:
    """Append a ``Combatant`` per encounter foe and populate the passed
    accumulator dicts (actor_zone, tracked_hp, monster_slug, xp_value) in
    place. Mutation-only helper — returns ``None``.
    """
    for foe in encounter:
        # hydrate the monster's SRD-canonical damage vulnerabilities
        # from its template when the spec leaves the field empty (the Skeleton's
        # ``["bludgeoning"]``). Scoped to vulnerabilities — the field is new, so
        # this cannot change any existing combat's behavior; resistances/
        # immunities stay host-populated by the existing convention.
        vulnerabilities = list(foe.damage_vulnerabilities)
        # C18 — hydrate damage resistances/immunities from the SRD 5.2
        # template when the spec leaves BOTH empty (host never authored
        # them). SRD 5.2 stat blocks are unconditional (no "from nonmagical
        # attacks" carve-out), so a template-hydrated resistance list always
        # pairs with ``physical_resistances_nonmagical_only=False`` — unlike
        # ``foe.physical_resistances_nonmagical_only`` (host-authored,
        # defaults True for the SRD 5.1 convention).
        resistances = list(foe.damage_resistances)
        immunities = list(foe.damage_immunities)
        nonmagical_only = foe.physical_resistances_nonmagical_only
        # F1b (2026-08-26) — hydrate the five non-DEX ability scores,
        # proficiency bonus, and save/skill proficiencies from the SRD
        # monster template when one is set. Dexterity is spec-authoritative
        # only when the host moved it away from the ``10`` default sentinel
        # (an EncounterMemberSpec can't distinguish "left at 10" from
        # "explicitly set to 10", so 10 always defers to the template).
        # Read by ``activities/actor_stats`` on every save/check path (F1c/F1d);
        # a foe with no ``monster_template_slug`` keeps the spec's values.
        # SRD 5.2 stat blocks list Senses and Condition Immunities: the
        # template supplies both unless the host set them (``senses`` not
        # ``None``; a non-empty ``condition_immunities``).
        template_kw: dict[str, Any] = {}
        senses = foe.senses
        condition_immunities = list(foe.condition_immunities)
        if foe.monster_template_slug:
            monster = get_lib_loader().get_monster(foe.monster_template_slug)
            if monster is not None:
                if senses is None:
                    senses = _monster_senses(monster)
                if not condition_immunities:
                    condition_immunities = list(monster.condition_immunities)
                if not vulnerabilities:
                    vulnerabilities = list(monster.damage_vulnerabilities)
                if not resistances and not immunities:
                    resistances = list(monster.damage_resistances)
                    immunities = list(monster.damage_immunities)
                    nonmagical_only = False
                sc = monster.ability_scores
                template_kw = {
                    "strength": sc.str,
                    "constitution": sc.con,
                    "intelligence": sc.int,
                    "wisdom": sc.wis,
                    "charisma": sc.cha,
                    "proficiency_bonus_override": monster.proficiency_bonus,
                    "save_proficiencies": [
                        a
                        for a in ("str", "dex", "con", "int", "wis", "cha")
                        if getattr(monster.saving_throws, a) is not None
                    ],
                    "skill_proficiencies": [
                        k for k, v in monster.skills.model_dump().items() if v is not None
                    ],
                    "trait_mechanics": [
                        a.mechanic for a in monster.special_abilities if a.mechanic is not None
                    ],
                    # SRD §Spellcasting — the ability a monster's innate/
                    # prepared spells key off. ``None`` for a
                    # template with no cast-bearing actions (unchanged
                    # ``Combatant`` default).
                    "spellcasting_ability": monster.spellcasting_ability,
                }
                legendary_actions_max = _legendary_action_uses_max(monster)
                if legendary_actions_max:
                    template_kw["legendary_actions_max"] = legendary_actions_max
                    template_kw["legendary_actions_remaining"] = legendary_actions_max
                legendary_resistances_max = _legendary_resistance_max(monster)
                if legendary_resistances_max:
                    template_kw["legendary_resistances_max"] = legendary_resistances_max
                    template_kw["legendary_resistances_remaining"] = legendary_resistances_max
                if foe.dexterity == 10:
                    template_kw["dexterity"] = sc.dex
        combatants.append(
            Combatant(
                entity_id=foe.entity_id,
                entity_type=foe.entity_type,
                name=foe.name,
                initiative=foe.initiative,
                hp_current=foe.hp_current,
                hp_max=foe.hp_max,
                ac=foe.ac,
                attack_bonus=foe.attack_bonus,
                damage_dice=foe.damage_dice,
                damage_type=foe.damage_type,
                behavior_profile=foe.behavior_profile,
                dexterity=template_kw.pop("dexterity", foe.dexterity),
                creature_type=foe.creature_type,
                damage_resistances=resistances,
                damage_immunities=immunities,
                damage_vulnerabilities=vulnerabilities,
                condition_immunities=condition_immunities,
                senses=senses if senses is not None else CombatantSenses(),
                physical_resistances_nonmagical_only=nonmagical_only,
                base_speed=foe.base_speed,
                movement_remaining=foe.base_speed,
                **template_kw,
            )
        )
        actor_zone[foe.entity_id] = foe.zone_id
        tracked_hp[foe.entity_id] = foe.hp_current
        if foe.monster_template_slug:
            monster_slug_by_entity[foe.entity_id] = foe.monster_template_slug
        if foe.xp_value > 0:
            xp_value_by_entity[foe.entity_id] = foe.xp_value


def _resolve_topology(
    party: list[PartyMemberSpec],
    encounter: list[EncounterMemberSpec],
    grid_scene: GridScene,
) -> GridTopology:
    """The combat's ``GridTopology``, after validating every start cell. Raises
    ``ValueError`` when ``grid_scene`` is missing or a start cell is out of
    bounds or blocked.
    """
    if grid_scene is None:
        raise ValueError("start_combat: grid_scene is required")
    grid = GridTopology(grid_scene)
    # Reject combatants whose start cell is out of bounds or impassable —
    # an illegal start position would silently disable the range/move gates
    # for that actor (they read actor_zone, which would hold a bad cell).
    members: list[PartyMemberSpec | EncounterMemberSpec] = [*party, *encounter]
    for spec in members:
        if not grid.is_valid_cell(spec.zone_id):
            raise ValueError(
                f"start_combat: {spec.entity_id} start cell {spec.zone_id!r} "
                f"is out of bounds or blocked"
            )
    return grid


def _seed_active_effects(live: _LiveCombat, active_effects: Sequence[ActiveEffect]) -> None:
    """Seed ``live`` from caller-supplied ActiveEffects, mutating ``live`` in
    place: append to active_effects, parse the concentration chain (and write
    the caster's concentration_effect_id), build conditions_by_effect, and
    project active_conditions + per-combatant Combatant.conditions.
    """
    for eff in active_effects:
        live.active_effects.setdefault(eff.target_id, []).append(eff)

        # Concentration chain: parse caster_id from origin convention
        # "cast:<slug>:<caster_id>". Equipped-item enchantments use
        # "item:<item_id>:<effect_id>" — no caster, skipped.
        if eff.flags.get("concentration"):
            origin = eff.origin or ""
            caster_id: str | None = None
            if origin.startswith("cast:"):
                parts = origin.split(":", 2)
                if len(parts) == 3:
                    caster_id = parts[2]
            if caster_id:
                chain = live.concentration_chain.setdefault(caster_id, [])
                identity = (eff.target_id, eff.id, eff.origin)
                if identity not in chain:
                    chain.append(identity)
                # also write the caster's
                # Combatant.concentration_effect_id so _build_hydration_payload
                # can derive existing_concentration. Without this, a seeded
                # concentration effect (Bless carried over from a prior
                # combat, future cross-combat persistence) looks like
                # the caster isn't concentrating and the next cast won't
                # drop the old one.
                for idx, c in enumerate(live.initiative):
                    if c.entity_id != caster_id:
                        continue
                    if c.concentration_effect_id is None:
                        live.initiative[idx] = c.model_copy(
                            update={"concentration_effect_id": eff.id}
                        )
                    break

        # SRD §Condition Immunity — the same gate the runtime
        # ``EffectApplied`` fold and ``activities/effects.py`` apply: a status
        # the target is immune to never attaches, on EITHER store. A seeded
        # effect is the one path that writes ``live.active_conditions``
        # directly, so without this the host-facing view (``views.py``) and
        # ``Combatant.conditions`` would BOTH carry a condition the creature
        # cannot suffer. The ActiveEffect itself is still seeded (its non-
        # condition riders stay live), exactly as the emit-path keeps the
        # ``EffectApplied`` and drops only the ``ConditionApplied``.
        target_combatant = _find_combatant(live, eff.target_id)
        statuses = [
            s
            for s in sorted(eff.statuses)
            if target_combatant is None
            or not is_condition_immune(target_combatant, s, imposed=eff.statuses)
        ]

        # Conditions-by-effect: every status the effect imposes is
        # attributed to (target_id, id, origin), so expire/concentration
        # cascade can find them.
        if statuses:
            key = (eff.target_id, eff.id, eff.origin)
            existing = live.conditions_by_effect.get(key)
            if existing is None:
                live.conditions_by_effect[key] = statuses
            else:
                for status in statuses:
                    if status not in existing:
                        existing.append(status)

        if not statuses:
            continue
        # Also project into live.active_conditions — the coarse per-entity
        # name set a host mirrors into its own storage — so a seeded status
        # is there on the next sync. Without this, statuses only land on
        # initiative[*].conditions (set below) and are silently dropped when
        # a host rebuilds its own condition storage from active_conditions.
        live.active_conditions.setdefault(eff.target_id, set()).update(statuses)
        for idx, c in enumerate(live.initiative):
            if c.entity_id != eff.target_id:
                continue
            current_conditions = c.conditions
            existing_keys = {(ac.condition, ac.source_effect_id) for ac in current_conditions}
            new_conditions = list(current_conditions)
            dirty = False
            for status in statuses:
                if (status, eff.id) in existing_keys:
                    continue
                new_conditions.append(
                    ActiveCondition(
                        condition=status,
                        source_entity_id="implied:effect",
                        scope="combat",
                        source_effect_id=eff.id,
                    )
                )
                dirty = True
            if dirty:
                live.initiative[idx] = c.model_copy(update={"conditions": new_conditions})
            break


def _seeded_incapacitated_ids(active_effects: Sequence[ActiveEffect]) -> frozenset[str]:
    """Entity ids whose SEEDED ``active_effects`` (passed into ``start_combat``,
    before any ``Combatant`` exists) carry a status that is Incapacitated or
    implies it (Paralyzed / Petrified / Stunned / Unconscious — SRD 5.2
    ``CONDITION_IMPLIES``). Reuses the same implication chain
    ``is_condition_active`` walks for the live-combat Incapacitated read
    (``_sneak_ally_adjacent_map`` et al.), applied here to the pre-seat
    effect statuses rather than ``Combatant.conditions``.
    """
    ids: set[str] = set()
    for eff in active_effects:
        if is_condition_active(Condition.INCAPACITATED, list(eff.statuses)):
            ids.add(eff.target_id)
    return frozenset(ids)


def _resolve_initiative(
    spec: PartyMemberSpec | EncounterMemberSpec,
    rng: random.Random,
    seeded_incapacitated: frozenset[str],
) -> int:
    """SRD 5.2 Initiative: "every participant rolls Initiative; they make a
    Dexterity check". ``spec.initiative`` being an explicit int always wins
    (zero RNG draws — the legacy / host-supplied path). ``None`` opts into an
    engine-rolled d20 + ``_initiative_modifier``. Surprise (and Incapacitated at roll
    time — both SRD-cited on the spec fields / ``_seeded_incapacitated_ids``)
    impose Disadvantage per SRD 5.2 Surprise / the Incapacitated glossary
    entry.
    """
    if spec.initiative is not None:
        return spec.initiative
    disadvantage = spec.is_surprised or spec.entity_id in seeded_incapacitated
    sources = AdvantageSources(disadvantage=("condition:attacker",) if disadvantage else ())
    return roll_d20_test(rng, _initiative_modifier(spec), sources).total


# SRD 5.2 feat slugs this module applies (``PartyMemberSpec.feats``).
_ALERT: Final = "alert"


def _initiative_modifier(spec: PartyMemberSpec | EncounterMemberSpec) -> int:
    """What an engine-rolled Initiative adds. A character's Dexterity modifier,
    and with SRD 5.2 Alert its Proficiency Bonus: "When you roll Initiative, you
    can add your Proficiency Bonus to the roll." An encounter member with a
    resolvable ``monster_template_slug`` and its Dexterity, or the ``10`` that
    defers to it (``_build_foe_combatants``), adds what that stat block prints
    ("Initiative +12 (22)"); any other one its Dexterity modifier."""
    if isinstance(spec, PartyMemberSpec):
        alert = proficiency_bonus(spec.character_level) if _ALERT in spec.feats else 0
        return ability_modifier(spec.dexterity) + alert
    slug = spec.monster_template_slug
    monster = get_lib_loader().get_monster(slug) if slug else None
    if monster is None or spec.dexterity not in (10, monster.ability_scores.dex):
        return ability_modifier(spec.dexterity)
    if monster.initiative_bonus is None:
        return ability_modifier(monster.ability_scores.dex)
    return monster.initiative_bonus


async def start_combat(
    *,
    session_id: str,
    party: list[PartyMemberSpec],
    encounter: list[EncounterMemberSpec],
    grid_scene: GridScene,
    rng_seed: int,
    scene_location_id: str = "loc:unknown",
    active_effects: Sequence[ActiveEffect] = (),
    choose_reaction: ReactionChoice | None = None,
) -> StartCombatResult:
    """Open a combat, materialize runtime state, kick off the initiative loop.

    Returns a ``StartCombatResult`` envelope wrapping the ``CombatHandle``
    the caller threads through subsequent seam calls and the events emitted
    during open (round-start + first turn-start).

    ``grid_scene`` is the battlefield: every ``zone_id`` on ``party`` and
    ``encounter`` must name one of its in-bounds, unblocked cells.

    An ``encounter`` member seated with ``side="party"`` fights with the
    party (it joins ``party_ids``); at least one member must fight on the
    encounter side, else ``ValueError``. So is an ``entity_id`` two of them
    share: it keys a combatant's cell, Hit Points and turn.

    ``choose_reaction`` is asked when a creature could cast Shield or
    Counterspell and it would matter (``ReactionOffer``); ``True`` casts it there
    and then. Without it only a Reaction armed with a ``"ready"`` intent fires.
    An exception it raises reaches the caller of the act that asked, and leaves
    the combat in the middle of that act: drop the handle and play the combat
    again from its start, with an answer.
    """
    if not party:
        raise ValueError("start_combat: party must be non-empty")
    if not encounter:
        raise ValueError("start_combat: encounter must be non-empty")
    if not any(e.side == "encounter" for e in encounter):
        raise ValueError(
            "start_combat: encounter must hold at least one member on the encounter side"
        )
    ids = Counter([*(p.entity_id for p in party), *(e.entity_id for e in encounter)])
    if shared := sorted(entity_id for entity_id, count in ids.items() if count > 1):
        raise ValueError(f"start_combat: entity_id used by more than one combatant: {shared}")

    # Hoisted so the SAME instance seeds both the initiative-rolling draws
    # below and every subsequent in-combat draw via ``_LiveCombat.rng``.
    rng = _rng_factory(rng_seed)

    # SRD 5.2 Initiative: "every participant rolls Initiative; they make a
    # Dexterity check". Entities with a fixed int ``initiative`` skip the
    # RNG entirely (zero draws — every host-int-initiative caller keeps its
    # exact pre-C14 draw sequence). ``None`` entities roll in SPEC ORDER
    # (party first, then encounter) so results are reproducible per seed.
    seeded_incapacitated = _seeded_incapacitated_ids(active_effects)
    party = [
        p.model_copy(update={"initiative": _resolve_initiative(p, rng, seeded_incapacitated)})
        for p in party
    ]
    encounter = [
        e.model_copy(update={"initiative": _resolve_initiative(e, rng, seeded_incapacitated)})
        for e in encounter
    ]

    # Initiative order: descending by initiative, ties broken by dex then
    # by entity_id for deterministic order. Mirrors the existing session
    # path's deterministic-tie-break convention.
    combatants: list[Combatant] = []
    actor_zone: dict[str, str] = {}
    monster_slug_by_entity: dict[str, str] = {}
    xp_value_by_entity: dict[str, int] = {}
    tracked_hp: dict[str, int] = {}
    tracked_temp_hp: dict[str, int] = {}
    spell_slots_by_entity: dict[str, dict[int, int]] = {}
    pact_slots_by_entity: dict[str, dict[int, int]] = {}
    spells_known_by_entity: dict[str, list[str]] = {}
    custom_counters_by_entity: dict[str, dict[str, dict[str, int]]] = {}
    _build_pc_combatants(
        party,
        combatants,
        actor_zone,
        tracked_hp,
        spell_slots_by_entity,
        pact_slots_by_entity,
        spells_known_by_entity,
        custom_counters_by_entity,
    )
    _build_foe_combatants(
        encounter,
        combatants,
        actor_zone,
        tracked_hp,
        monster_slug_by_entity,
        xp_value_by_entity,
    )

    combatants.sort(
        key=lambda c: (-c.initiative, -c.dexterity, c.entity_id),
    )

    topology = _resolve_topology(party, encounter, grid_scene)

    handle_id = f"combat:{session_id}:{rng_seed:08x}"
    live = _LiveCombat(
        handle_id=handle_id,
        session_id=session_id,
        initiative=combatants,
        party_ids={p.entity_id for p in party}
        | {e.entity_id for e in encounter if e.side == "party"},
        encounter_ids={e.entity_id for e in encounter if e.side == "encounter"},
        topology=topology,
        rng=rng,
        event_queue=asyncio.Queue(),
        scene_location_id=scene_location_id,
        scene_sunlight=grid_scene.sunlight,
        actor_zone=actor_zone,
        monster_slug_by_entity=monster_slug_by_entity,
        xp_value_by_entity=xp_value_by_entity,
        tracked_hp=tracked_hp,
        tracked_temp_hp=tracked_temp_hp,
        spell_slots_by_entity=spell_slots_by_entity,
        pact_slots_by_entity=pact_slots_by_entity,
        spells_known_by_entity=spells_known_by_entity,
        custom_counters_by_entity=custom_counters_by_entity,
        choose_reaction=choose_reaction,
        opportunity_attack_weapons={
            pc.entity_id: slug
            for pc in party
            if (slug := _named_opportunity_attack_weapon(pc)) is not None
        },
    )
    # C18 — per-foe limited-use state (recharge actions, N/Day trait uses),
    # hydrated from the same monster template each foe's other stats came
    # from. Absent for foes with no resolvable ``monster_template_slug``.
    for entity_id, slug in monster_slug_by_entity.items():
        monster = get_lib_loader().get_monster(slug)
        if monster is not None:
            live.monster_action_uses_by_entity[entity_id] = _hydrate_monster_action_uses(monster)
    _REGISTRY[handle_id] = live
    _register_default_turn_hooks(live)

    # Seed _LiveCombat.active_effects from the caller: the equipped-magic-item
    # enchantments a host projects, or any other effect it carries in.
    #
    # Lifecycle bookkeeping: in addition to active_effects + combatant
    # conditions, seeded effects must also populate the concentration_chain
    # and conditions_by_effect indexes that runtime EffectApplied events
    # would have set via _record_effect_lifecycle_links. Without this,
    # a seeded concentration effect (Bless cast pre-combat, Hold Person
    # carried over) would never trigger concentration-drop on caster damage
    # and end-of-turn repeat saves would never fire. repeat_save_on_turn_end
    # is NOT seeded here — it requires a failed-save record we don't have
    # at seed time; the next runtime save will repopulate as needed.
    _seed_active_effects(live, active_effects)

    # C12 — a Character HYDRATED into combat already at 0 HP is Unconscious
    # (SRD 5.2 "Dropping to 0 Hit Points"). The runtime fold hangs off the
    # damage path, so without this a host resuming a saved combat with a downed
    # PC would get a PC that can act. ``_fold_condition_onto_combatant`` writes
    # BOTH condition stores, so the host-facing ``active_conditions`` view
    # agrees with ``Combatant.conditions``. The condition write itself is
    # state-only, no event — this is hydration of a state the host already
    # knows about, not a transition — and the death-save state stays exactly
    # as the host supplied it (the condition is what makes
    # ``_maybe_roll_death_save`` fire on the PC's turn; no failure is charged
    # here). Since C13, though, ``_fold_condition_onto_combatant`` also drops
    # concentration for any condition that implies Incapacitated (SRD 5.2:
    # "No Concentration. Your Concentration is broken."), so a 0-HP-hydrated
    # PC with a pre-seeded concentration effect on their sheet DOES emit here
    # — ``ConcentrationDropped`` / ``EffectExpired`` / ``ConditionRemoved`` —
    # which is SRD-correct, not a regression of the "no event" note above;
    # those events reach the queue (``narration_events``), not
    # ``StartCombatResult.events``, which only captures the seeding-loop slice
    # further up this function. Monsters are excluded — a monster at 0 HP is
    # dead, never Unconscious.
    for c in list(live.initiative):
        if c.entity_type == "Character" and c.is_alive and c.hp_current <= 0:
            _fold_condition_onto_combatant(live, c.entity_id, "unconscious")
            _hold_own_unconscious(live, c.entity_id)

    # C12 — the seeded conditions may already zero or reduce a Speed; project
    # every combatant's opening movement budget before the first turn opens.
    for c in list(live.initiative):
        _clamp_movement_budget(live, c.entity_id)

    # Emit the round-start + first turn-start so a consumer of
    # ``narration_events`` sees combat actually open. The evaluator
    # itself is invoked only from inside ``submit_player_intent`` once
    # an intent arrives — this matches the scaffold's
    # "RuntimeContext per evaluation" frozen-context model.
    start_events: list[CombatEvent] = []
    live.event_listeners.append(start_events.append)
    try:
        _begin_turn(live, new_round=True)
    finally:
        live.event_listeners.remove(start_events.append)

    return StartCombatResult(
        handle=CombatHandle(handle_id=handle_id),
        events=start_events,
    )


def _own_attacks_per_action(current: Combatant) -> int:
    """SRD 5.2 Extra Attack: one attack plus the highest qualifying tier's extra
    attacks (``rules.character.extra_attack_count``; tiers never add)."""
    if current.class_slug is None:
        return 1
    return 1 + extra_attack_count(_granted_feature_slugs(current))


def _attacks_per_action(live: _LiveCombat, current: Combatant) -> int:
    """The swings one Attack action gives ``current``: its form's count while
    it is transformed (C21 — the form's Multiattack, or for Wild Shape the
    higher of that and the creature's own Extra Attack, as ``_apply_transform``
    fixed it), a summon's Multiattack count at its spell's level (fixed when it
    was seated), else its own (``_own_attacks_per_action``)."""
    transform = _transform_of(live, current.entity_id)
    if transform is not None:
        return transform.attacks_per_action
    summon = live.summons.get(current.entity_id)
    if summon is not None:
        return summon.attacks_per_action
    return _own_attacks_per_action(current)


def _offhand_window_open(current: Combatant) -> bool:
    """SRD 5.2 Light property — True while the "extra attack with a
    different Light weapon" is still available this turn, REGARDLESS of how
    it is funded: a Light main-hand weapon was swung and no off-hand swing
    has been spent yet. Governs whether the main-hand attack tail keeps the
    turn. Nick: a wielder whose Bonus
    Action is already spent may still make the extra attack with a Nick
    weapon ("as part of the Attack action instead of as a Bonus Action"),
    and the orchestrator cannot know which off-hand weapon the host will
    submit until the intent arrives, so the turn must stay open. The
    Bonus-Action-FUNDED window is ``_twf_window_open``."""
    return current.light_weapon_swing_slug is not None and not current.offhand_attack_spent


def _twf_window_open(current: Combatant) -> bool:
    """SRD §Two-Weapon Fighting — True while a Bonus-Action off-hand swing
    is still available this turn: the Light extra-attack window is open
    (``_offhand_window_open``) AND the Bonus Action is unspent. A NON-Nick
    off-hand weapon needs this; a Nick weapon only needs the broader
    window (``_is_offhand_attack_swing``)."""
    return _offhand_window_open(current) and current.bonus_action_available


def _attack_action_is_spent(live: _LiveCombat, current: Combatant) -> bool:
    """SRD §Extra Attack — the Attack action is fully spent (and so the
    turn should end after a main-hand attack) only when NO swings remain
    this Action, the actor gets exactly one attack per Action (multi-attack
    actors always keep the turn until their budget is exhausted), and no
    Light off-hand window is open (Bonus-Action-funded OR Nick —
    ``_offhand_window_open``). Flurry of Blows strikes still owed
    keep the turn open the same way: the Focus Point and the Bonus Action
    already paid for them."""
    return (
        current.attacks_remaining <= 0
        and _attacks_per_action(live, current) == 1
        and not _offhand_window_open(current)
        and current.flurry_strikes_remaining <= 0
    )


def _bonus_unarmed_strike_open(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent, weapon: Weapon | None
) -> bool:
    """SRD 5.2 Martial Arts: "Bonus Unarmed Strike. You can make an Unarmed
    Strike as a Bonus Action." True while ``actor_id`` can still make it after
    the Attack-action ``intent`` it just resolved, so a one-attack Monk keeps
    its turn: the Bonus Action is unspent and usable, and Martial Arts is
    active — "while you are unarmed or wielding only Monk weapons and you
    aren't wearing armor or wielding a Shield". The attack itself shows what
    the Monk wields: ``weapon``, which must be a Monk weapon (the Unarmed
    Strike is filed as one), or nothing for a feature that replaced the attack
    (Breath Weapon). An attack naming neither a known weapon nor such a
    feature, a stat-block action included, opens nothing."""
    actor = _find_combatant(live, actor_id)
    return (
        actor is not None
        and actor.is_alive
        and actor.bonus_action_available
        and not conditions_block_actions(_condition_names(actor))
        and _martial_arts_active(actor)
        and (intent.intent_type == "use_feature" or is_monk_weapon(weapon))
    )


def _class_levels(c: Combatant | PartyMemberSpec) -> dict[str, int]:
    """Per-class levels: the host's ``classes`` map, else the one class at the
    total character level (every host before 0.6)."""
    if c.classes:
        return dict(c.classes)
    return {c.class_slug: c.character_level} if c.class_slug else {}


def _scale_values_of(c: Combatant) -> dict[str, int | str]:
    """``c``'s ``@scale.*`` values: each class and its subclass at that class's
    level, the species at the character level (``build_scale_values``)."""
    return build_scale_values(
        class_slug=c.class_slug,
        subclass_slug=c.subclass_slug,
        species_slug=c.species_slug,
        level=c.character_level,
        loader=get_lib_loader(),
        classes=_class_levels(c),
    )


_POTENT_CANTRIP: Final = "potent-cantrip"
_SCULPT_SPELLS: Final = "sculpt-spells"
_DISCIPLE_OF_LIFE: Final = "disciple-of-life"
_BLESSED_HEALER: Final = "blessed-healer"


def _granted_feature_slugs(caster: Combatant) -> frozenset[str]:
    """Feature slugs the caster's class(es) (+ subclass) + species grants at/below
    each source's own level, plus the options picked from their feature-choice
    pools (``Combatant.chosen_features``: an Eldritch Invocation, a Metamagic
    option, a Giant Ancestry boon).

    The USE_FEATURE repertoire gate: a PC may only invoke a feature its
    class, subclass, or species ``granted_features`` list grants at a level no
    higher than that source's own level — each class at its own level, the
    subclass at its class's level, the species at character level. A host
    routes both class AND species features through USE_FEATURE, so the
    gate must accept either source. Monsters / casters with no classes and no
    ``species_slug`` grant nothing (empty set ⇒ every USE_FEATURE rejected,
    the correct default).
    """
    owners = feature_owners(
        classes=_class_levels(caster),
        subclass_slug=caster.subclass_slug,
        species_slug=caster.species_slug,
        level=caster.character_level,
        loader=get_lib_loader(),
    )
    leveled = leveled_feature_slugs([(doc, level) for _, doc, level in owners])
    return frozenset(leveled) | frozenset(caster.chosen_features)


# The kinds of a ``special``-activation activity that costs nothing: it only
# marks or grants (Action Surge's extra action, Sacred Weapon's enchantment).
# Brutal Strike's ``special`` damage rides a Reckless Attack hit; invoked on its
# own it has no attack to ride, so it keeps the Action a feature use costs
# rather than dealing its 1d10 for free, again and again.
_FREE_SPECIAL_ACTIVITY_KINDS: Final[frozenset[str]] = frozenset({"utility", "enchant"})


@dataclass(frozen=True)
class _FeatureInvocation:
    """A USE_FEATURE intent resolved to ONE concrete activity, after the
    repertoire gate + single-activity validation pass.

    ``is_bonus_action`` is read by the action-economy block to decide whether
    the invocation spends the Bonus Action (Rage, Second Wind) or the Action.
    Resolving this BEFORE consuming any budget is the fix for the economy
    ordering bug: a gate-rejected or multi-activity-no-op feature returns
    ``None`` from ``_resolve_feature_invocation`` and spends nothing.
    """

    activities: list[Any]
    passive_effects: list[Any]
    effect_source: EffectSource
    is_bonus_action: bool
    # SRD 5.2 — an activity used as part of something else
    # (``activation.type == "special"``) that resolves nothing by itself
    # (``_FREE_SPECIAL_ACTIVITY_KINDS``: Action Surge, Sacred Weapon) takes no
    # Action, Bonus Action or Reaction and keeps the turn.
    is_free_action: bool = False
    # SRD 5.2 Rage — a ``rage`` invocation by a creature already raging is the
    # Bonus-Action extension, not a new Rage: it applies nothing
    # (``_resolve_intent_activities``) and spends no use (``use_cost`` 0).
    extends_rage: bool = False
    # SRD 5.2 Wild Shape — "You can also leave the form early as a Bonus
    # Action." A ``wild-shape`` invocation without ``form_id`` by a creature in
    # a Wild Shape form: it applies nothing (``_resolve_intent_activities``),
    # spends no use (``use_cost`` 0), and ``_leave_wild_shape`` ends the form.
    leaves_form: bool = False
    # SRD 5.2 §Limited-Use Features — the per-rest use cap resolved
    # from the feature's typed ``uses`` block (a literal or a ``@scale.*`` max
    # resolved against the caster's ScaleValue map), or ``None`` when the feature
    # is uncapped: no ``uses`` block, empty ``max``, or a symbolic ``max`` that
    # cannot be resolved. See ``_feature_use_cap``.
    use_cap: int | None = None
    # Uses this invocation spends — ``_feature_activity_cost``.
    use_cost: int = 1
    # ``@scaling`` for this invocation: the pool points drawn, when the
    # activity scales by amount.
    scaling_value: int | None = None
    # The spellcasting ability of the class granting the feature
    # (``_feature_spellcasting_ability``): a ``spellcasting`` save DC reads it.
    spellcasting_ability: str | None = None


def _uses_roll_data(caster: Combatant, scale_values: Mapping[str, int | str]) -> UsesRollData:
    """The caster's numbers for a ``uses.max`` formula."""
    return UsesRollData(
        proficiency_bonus=proficiency_bonus_of(caster),
        ability_modifiers={code: ability_modifier_of(caster, code) for code in ABILITY_CODES},
        class_levels=_class_levels(caster),
        scale_values=scale_values,
    )


def _feature_use_cap(feature: Any, roll_data: UsesRollData) -> int | None:
    """Resolve a feature's per-rest use cap from its typed ``uses`` block.

    ``None`` — UNCAPPED, never gated — for no ``uses`` block, an empty
    ``uses.max``, a formula ``rules.uses.evaluate_uses_formula`` can't
    evaluate, or a result below 1 (no SRD feature has zero uses).
    """
    uses = getattr(feature, "uses", None)
    if uses is None:
        return None
    max_raw = str(getattr(uses, "max", "") or "").strip()
    if not max_raw:
        return None
    cap = evaluate_uses_formula(max_raw, roll_data)
    return cap if cap is not None and cap > 0 else None


def _feature_use_counter_key(feature_id: str) -> str:
    """The ``custom_counters`` sidecar key namespacing a feature's use tally."""
    return f"{FEATURE_USE_COUNTER_PREFIX}{feature_id}"


def _feature_use_spent(live: _LiveCombat, entity_id: str, feature_id: str) -> int:
    """Uses of ``feature_id`` already spent by ``entity_id`` this rest cycle."""
    return (
        live.custom_counters_by_entity.get(entity_id, {})
        .get(_feature_use_counter_key(feature_id), {})
        .get("spent", 0)
    )


def _increment_feature_use(
    live: _LiveCombat, entity_id: str, feature_id: str, amount: int = 1
) -> None:
    """Record ``amount`` spent uses of ``feature_id`` on the caster's sidecar counter."""
    counters = live.custom_counters_by_entity.setdefault(entity_id, {})
    counter = counters.setdefault(_feature_use_counter_key(feature_id), {"spent": 0})
    counter["spent"] = counter.get("spent", 0) + amount


def _feature_spend_fits_cap(
    live: _LiveCombat, actor_id: str, feature_id: str, *, cap: int | None, cost: int
) -> bool:
    """True when spending ``cost`` more uses stays within ``cap`` — the one
    comparison ``_feature_uses_exhausted`` and ``_feature_pool_request_failure``
    both gate on, kept in a single place so it can't drift between them. An
    uncapped feature (``cap is None``) always fits.
    """
    return cap is None or _feature_use_spent(live, actor_id, feature_id) + cost <= cap


def _feature_uses_exhausted(
    live: _LiveCombat,
    actor_id: str,
    feature_id: str,
    feature_invocation: _FeatureInvocation,
) -> bool:
    """SRD §Limited-Use Features — True (after emitting ``CastFailed``) when a
    capped feature's per-rest uses are spent with no intervening rest.

    Emits ``CastFailed(reason="no_uses_remaining")`` — the ``no_action_economy``
    reject shape, extended from a per-turn budget to a per-rest one. Uncapped
    features (``use_cap is None``) never gate.
    """
    cost = feature_invocation.use_cost
    if cost == 0 or _feature_spend_fits_cap(
        live, actor_id, feature_id, cap=feature_invocation.use_cap, cost=cost
    ):
        return False
    _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="no_uses_remaining"))
    return True


def _record_capped_feature_use(
    live: _LiveCombat,
    actor_id: str,
    feature_id: str | None,
    feature_invocation: _FeatureInvocation | None,
) -> None:
    """Increment the per-rest use counter for a committed capped-feature invocation.

    No-op for a non-feature intent (``feature_id`` / ``feature_invocation`` is
    ``None``), an uncapped feature (``use_cap is None``), or a free activity
    (``use_cost == 0`` — Patient Defense's Disengage-only option) — only a
    within-cap, cost-bearing invocation reaches here past the early exhaustion
    gate.
    """
    if (
        feature_id is not None
        and feature_invocation is not None
        and feature_invocation.use_cap is not None
        and feature_invocation.use_cost > 0
    ):
        _increment_feature_use(live, actor_id, feature_id, feature_invocation.use_cost)


def _record_rage_extension(
    live: _LiveCombat, actor_id: str, feature_invocation: _FeatureInvocation | None
) -> None:
    """Mark a committed Bonus-Action Rage extension for this turn's
    ``engine:rage-extension`` hook; a no-op for every other intent."""
    if feature_invocation is not None and feature_invocation.extends_rage:
        live.rage_bonus_extensions.add(actor_id)


def _end_concentration_on_rage(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
) -> None:
    """SRD 5.2 Rage: "No Concentration or Spells. You can't maintain
    Concentration, and you can't cast spells." A committed Rage that starts
    (not one that extends a Rage already running) ends the barbarian's
    Concentration, and with it any spell it readied: Concentration holds a
    readied spell, and every armed reaction releases a spell, which a raging
    creature can't cast. A no-op for every other intent."""
    if (
        intent.feature_id == _RAGE_FEATURE
        and feature_invocation is not None
        and not feature_invocation.extends_rage
    ):
        _drop_concentration(live, actor_id)
        live.pending_reactions[:] = [r for r in live.pending_reactions if r.owner_id != actor_id]


def _leave_wild_shape(
    live: _LiveCombat, actor_id: str, feature_invocation: _FeatureInvocation | None
) -> None:
    """End the form of a committed Bonus-Action Wild Shape leave; a no-op for
    every other intent."""
    if feature_invocation is not None and feature_invocation.leaves_form:
        _end_wild_shape(live, actor_id, "remove_ieffect")


def _item_use_counter_key(item_id: str) -> str:
    """The ``custom_counters`` sidecar key namespacing an item's charge tally."""
    return f"{ITEM_USE_COUNTER_PREFIX}{item_id}"


def _activity_item_use_cost(item_slug: str, activity: Any) -> int:
    """Positive literal ``itemUses`` cost of ONE activity.

    Symbolic or negative targets (``-3d4``, ``-@item.uses.spent``,
    ``@item.uses.max``) are recharge/whole-pool semantics, not a spend
    cost — skipped, never coerced.
    """
    cost = 0
    for target in activity.consumption.targets:
        if target.type != "itemUses":
            continue
        try:
            value = int(str(target.value).strip())
        except ValueError:
            _LOGGER.info("item_charge_target_symbolic slug=%s value=%r", item_slug, target.value)
            continue
        if value > 0:
            cost += value
    return cost


def _own_pool_targets(activity: Any) -> list[Any]:
    """The activity's ``itemUses`` consumption targets on its OWN feature's pool
    (an empty ``target``); a target naming another feature (Stunning Strike →
    Monk's Focus) spends a different pool."""
    return [t for t in activity.consumption.targets if t.type == "itemUses" and not t.target]


def _literal_int(value: str) -> int | None:
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def _feature_activity_cost(
    activities: Sequence[Any], activity: Any, *, scaling_value: int | None
) -> int:
    """Uses one invocation of ``activity`` spends from its feature's pool.

    Foundry ``consumption.targets``: each literal ``itemUses`` value on the
    feature's own pool, plus one per step above the first when the target
    scales by amount (Lay on Hands' Heal spends the points it draws). An
    activity declaring no own-pool cost is free when a sibling activity does
    declare one — SRD 5.2 Patient Defense: "You can take the Disengage action as
    a Bonus Action. Alternatively, you can expend 1 Focus Point…" — and
    otherwise spends one use: a lone activity with no declared cost
    (Indomitable) is Foundry leaving the decrement to the player, and the SRD
    still limits the feature. A formula cost the engine can't evaluate (Font of
    Magic's slot conversion) spends one use.
    """
    own = _own_pool_targets(activity)
    if not own:
        declared_elsewhere = any(_own_pool_targets(a) for a in activities if a is not activity)
        return 0 if declared_elsewhere else 1
    cost = 0
    for target in own:
        value = _literal_int(target.value)
        if value is None:
            _LOGGER.info(
                "feature_use_cost_symbolic activity_id=%s value=%r", activity.id, target.value
            )
            return 1
        if value <= 0:
            continue
        steps = scaling_value - 1 if scaling_value and target.scaling.mode == "amount" else 0
        cost += value + steps
    return cost


def _scales_by_amount(activity: Any) -> bool:
    """True when the caster chooses how many own-pool uses to spend (Foundry
    ``consumption.scaling`` with an ``amount`` target) — Lay on Hands' Heal,
    whose ``@scaling`` is the points drawn."""
    return bool(activity.consumption.scaling.allowed) and any(
        target.scaling.mode == "amount" and _literal_int(target.value) is not None
        for target in _own_pool_targets(activity)
    )


def _feature_pool_request_failure(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation,
) -> bool:
    """True (after emitting ``CastFailed(reason="invalid_charge_spend")``) when
    ``pool_points`` names an activity that doesn't scale by amount, or asks for
    more than the pool has left — SRD 5.2 Lay on Hands: "up to the maximum
    amount remaining in the pool"."""
    if intent.pool_points is None or intent.feature_id is None:
        return False
    fits = _feature_spend_fits_cap(
        live,
        actor_id,
        intent.feature_id,
        cap=feature_invocation.use_cap,
        cost=feature_invocation.use_cost,
    )
    if feature_invocation.scaling_value is not None and fits:
        return False
    _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="invalid_charge_spend"))
    return True


def _item_charge_activity(item: Any, activity_id: str | None) -> Any | None:
    """The activity ``_item_charge_cost`` prices for this intent: the
    explicitly selected activity, else the first consuming activity
    (Foundry activities are alternative invocations, never a batch).

    Shared with charge-scaling validation so the cost and the scaling
    ceiling are always evaluated against the SAME activity.
    """
    if activity_id:
        for activity in item.activities:
            if activity.id == activity_id:
                return activity
        return None
    consuming = [
        activity for activity in item.activities if _activity_item_use_cost(item.slug, activity) > 0
    ]
    if len(consuming) > 1:
        _LOGGER.warning(
            "item_charge_ambiguous_activity slug=%s charging_first_of=%d",
            item.slug,
            len(consuming),
        )
    return consuming[0] if consuming else None


def _item_charge_cost(item: Any, activity_id: str | None) -> int:
    """Cost of ONE invocation: the selected activity's cost, else the first
    consuming activity's (Foundry activities are alternative invocations,
    never a batch)."""
    activity = _item_charge_activity(item, activity_id)
    if activity is None:
        return 0
    return _activity_item_use_cost(item.slug, activity)


# The highest level a spell is cast at (``activities/cast.py::delegate_cast``
# resolves nothing above it; ``spellcasting.SPELL_SLOT_TABLE`` ends there).
_MAX_SPELL_LEVEL: Final = 9

_CONSUMPTION_MAX_MIN_RE = re.compile(r"^min\(\s*([^,]+?)\s*,\s*([^)]+?)\s*\)$")


def _eval_consumption_max(expr: str, *, remaining: int, cap: int | None) -> int | None:
    """Evaluate the closed ``consumption.scaling.max`` grammar of the SRD item corpus."""
    text = expr.strip()
    if not text:
        return None

    def _term(tok: str) -> int | None:
        tok = tok.strip()
        if tok == "@item.uses.value":
            return remaining
        if tok == "@item.uses.max":
            return cap
        try:
            return int(tok)
        except ValueError:
            return None

    match = _CONSUMPTION_MAX_MIN_RE.match(text)
    if match:
        left, right = _term(match.group(1)), _term(match.group(2))
        if left is None or right is None:
            _LOGGER.warning("consumption_max_unparseable expr=%r", expr)
            return None
        return min(left, right)
    value = _term(text)
    if value is None:
        _LOGGER.warning("consumption_max_unparseable expr=%r", expr)
    return value


def _item_charge_cap(item: Any) -> int | None:
    """Resolve an item's charge pool cap from its typed ``uses`` block.

    ``None`` — meaning UNCAPPED, never gated — for an item with no ``uses``
    block or an unparseable ``max``. Mirrors ``_feature_use_cap``'s
    fail-open contract: a capped resource is never wrongly rejected.
    """
    uses = getattr(item, "uses", None)
    if uses is None or not uses.max:
        return None
    try:
        return int(str(uses.max).strip())
    except ValueError:
        _LOGGER.warning("item_charge_cap_unparseable slug=%s max=%r", item.slug, uses.max)
        return None


def _carried_charge_cap(live: _LiveCombat, actor_id: str, item: Any) -> int | None:
    """``_item_charge_cap`` for what ``actor_id`` carries. An item destroyed when
    it is used up (``uses.auto_destroy``: a potion, "used up when it takes
    effect") has its uses once per copy in ``Combatant.equipment``: two
    Potions of Healing are two drinks. Any other item has one pool."""
    cap = _item_charge_cap(item)
    if cap is None or not item.uses.auto_destroy:
        return cap
    actor = _find_combatant(live, actor_id)
    return cap * max(1, actor.equipment.count(item.slug) if actor is not None else 0)


def _item_charges_spent(live: _LiveCombat, entity_id: str, item_id: str) -> int:
    """Charges of ``item_id`` already spent by ``entity_id`` this rest cycle."""
    return (
        live.custom_counters_by_entity.get(entity_id, {})
        .get(_item_use_counter_key(item_id), {})
        .get("spent", 0)
    )


def _item_uses_remaining(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> int | None:
    """The uses the item a ``use_item`` names has left (``@item.uses.value``):
    its cap minus what ``actor_id`` has spent. Read before
    ``_record_item_charge_spend`` deducts this use's own charge
    (``activities/formula.py`` quotes why). ``None`` for any other intent and
    for an item with no numeric cap."""
    if intent.intent_type != "use_item" or not intent.item_id:
        return None
    item = get_lib_loader().get_item(intent.item_id)
    cap = _carried_charge_cap(live, actor_id, item) if item is not None else None
    if cap is None:
        return None
    return max(0, cap - _item_charges_spent(live, actor_id, intent.item_id))


def _resolve_charge_request(
    live: _LiveCombat,
    actor_id: str,
    item_id: str,
    item: Any,
    intent: PlayerIntent,
    base_cost: int,
    cap: int,
) -> int | None:
    """Validate ``intent.charges_to_spend`` against the SAME activity
    ``_item_charge_cost`` priced. Returns the effective (requested) cost, or
    ``None`` after emitting ``CastFailed(reason="invalid_charge_spend")``
    when the activity doesn't allow scaling, the request is out of the
    evaluated bounds, or it buys a cast above spell level 9
    (``_item_cast_level_override``), which ``delegate_cast`` would resolve to
    nothing with the charges gone.

    I1: scaling is only honored on a ``kind == "cast"`` activity. Charge
    scaling on a non-cast activity (staff-of-striking's damage, ring-of-
    the-ram's attack) would need "extra dice per charge" semantics the
    resolver doesn't implement — honest reject rather than silently
    charging N and delivering the base effect.

    I3: also rejected when ``base_cost <= 0`` — an activity whose only
    ``itemUses`` targets are negative/symbolic (recharge, not spend; see
    ``_activity_item_use_cost``) has nothing for ``charges_to_spend`` to
    scale against (rope-of-climbing's scaling utility activity), so a
    request there would deduct charges for no effect. Already implied for
    most cases by the cast-only rule above (those are ``kind == "utility"``),
    but kept as an explicit guard — cheap, and a belt for host content packs
    whose "cast" activities might ship a zero/negative cost.
    """
    requested = intent.charges_to_spend
    activity = _item_charge_activity(item, intent.activity_id)
    scaling = activity.consumption.scaling if activity is not None else None
    if (
        scaling is None
        or not scaling.allowed
        or getattr(activity, "kind", "") != "cast"
        or base_cost <= 0
    ):
        _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="invalid_charge_spend"))
        return None
    remaining = cap - _item_charges_spent(live, actor_id, item_id)
    ceiling = _eval_consumption_max(scaling.max, remaining=remaining, cap=cap)
    upper_bound = min(ceiling, remaining) if ceiling is not None else remaining
    cast_level = _item_cast_level_override(intent)
    if (
        requested is None
        or requested < base_cost
        or requested > upper_bound
        or (cast_level is not None and cast_level > _MAX_SPELL_LEVEL)
    ):
        _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="invalid_charge_spend"))
        return None
    return requested


def _item_charge_gate(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> bool:
    """True (after emitting ``CastFailed``) when a capped item's remaining
    charges cannot cover this invocation's cost — reject before any budget
    is consumed. Items with no ``uses`` pool (``cap is None``) never gate,
    preserving today's fully ungated ``use_item`` behavior — UNLESS the
    intent carries ``charges_to_spend``, which has nothing to scale against
    on a pool-less item and rejects ``invalid_charge_spend``.
    """
    if intent.intent_type != "use_item" or not intent.item_id:
        return False
    item = get_lib_loader().get_item(intent.item_id)
    if item is None:
        return False  # refused by ``_unknown_content_failure``
    cap = _carried_charge_cap(live, actor_id, item)
    requested = intent.charges_to_spend
    if cap is None:
        if requested is not None:
            _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="invalid_charge_spend"))
            return True
        return False
    cost = _item_charge_cost(item, intent.activity_id)
    if requested is not None:
        resolved = _resolve_charge_request(live, actor_id, intent.item_id, item, intent, cost, cap)
        if resolved is None:
            return True
        cost = resolved
    elif cost <= 0:
        return False
    if _item_charges_spent(live, actor_id, intent.item_id) + cost > cap:
        _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="no_charges_remaining"))
        return True
    return False


def _gate_feature_and_item_uses(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
) -> bool:
    """True (rejects) when a capped feature invocation's per-rest uses, or a
    capped item's charge pool, cannot cover this intent.

    Extracted out of ``submit_player_intent`` to keep it under the C901
    complexity ceiling; groups both gates at their shared placement point —
    after feature resolution, BEFORE any action-economy budget is consumed.
    """
    if (
        intent.feature_id
        and feature_invocation is not None
        and (
            _feature_pool_request_failure(live, actor_id, intent, feature_invocation)
            or _feature_uses_exhausted(live, actor_id, intent.feature_id, feature_invocation)
        )
    ):
        return True
    return _item_attunement_gate(live, actor_id, intent) or _item_charge_gate(
        live, actor_id, intent
    )


def _item_attunement_gate(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> bool:
    """True (after emitting ``CastFailed(reason="not_attuned")``) when a
    ``use_item`` names an item that requires attunement and the user is not
    attuned to it. SRD 5.2 Attunement: without it "you gain only its
    nonmagical benefits", and an ability the user activates is a magical
    property. Rejects before any budget or charge is spent."""
    if intent.intent_type != "use_item" or not intent.item_id:
        return False
    item = get_lib_loader().get_item(intent.item_id)
    user = _find_combatant(live, actor_id)
    if item is None or user is None or _attuned_to(item, user):
        return False
    _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="not_attuned"))
    return True


def _record_item_charge_spend(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """Commit the charge spend once every gate has passed. No-op for a non-
    ``use_item`` intent or an uncapped item — only a within-cap invocation
    reaches here past the early exhaustion gate.
    """
    if intent.intent_type != "use_item" or not intent.item_id:
        return
    item = get_lib_loader().get_item(intent.item_id)
    if item is None or _item_charge_cap(item) is None:
        return
    cost = (
        intent.charges_to_spend
        if intent.charges_to_spend is not None
        else _item_charge_cost(item, intent.activity_id)
    )
    if cost <= 0:
        return
    counters = live.custom_counters_by_entity.setdefault(actor_id, {})
    counter = counters.setdefault(_item_use_counter_key(intent.item_id), {"spent": 0})
    counter["spent"] = counter.get("spent", 0) + cost


# Activations that take a minute or longer, or happen at a rest: SRD 5.2
# Magical Cunning's "esoteric rite for 1 minute", Arcane Recovery's "When you
# finish a Short Rest". No combat round holds them.
_OUT_OF_COMBAT_ACTIVATIONS: Final[frozenset[str]] = frozenset(
    {"minute", "hour", "day", "shortRest", "longRest"}
)

# The feature activities ``use_feature`` resolves, as (feature, Foundry
# activity id): each one does what its SRD 5.2 text says, which
# ``tests/test_feature_activity_conformance.py`` proves against SRD values.
# Every other feature activity is refused, with ``unsupported_activity``,
# before anything is spent; ``BACKLOG.md`` records why for each group.
# ``resolved_feature_activities`` publishes it, with Cunning Action's activities
# (``_CUNNING_ACTION_ACTIVITIES``), which run as their standard actions.
_RESOLVED_FEATURE_ACTIVITIES: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("action-surge", "jtpVG47zPBUI0CZ5"),
        ("bardic-inspiration", "dnd5eactivity000"),  # Inspire
        ("breath-weapon", "dxCRYmNSSGp6L2yh"),  # Cone
        ("breath-weapon", "iyK44COq6gbdbkc2"),  # Line
        ("channel-divinity-cleric", "UdbUwbvrWwgDuNy9"),  # Divine Spark: Heal
        ("channel-divinity-cleric", "OY9UrTXvlRL0JUoI"),  # Divine Spark: Save
        ("clouds-jaunt", "t4npBWLqABsnPZwL"),
        ("font-of-magic", "rYDgagyWjp6f3jtO"),  # Regain Spell Slot
        ("font-of-magic", "qAphJay1yKd7VWxH"),  # Regain Sorcery Points
        ("fast-hands", "G2QVu7o56FSQvuhy"),  # Sleight of Hand
        ("lay-on-hands", "gXZh9aGHcywV9huC"),  # Heal
        ("lay-on-hands", "K6UeXQwTyDHWvis8"),  # Remove Poison
        ("monks-focus", "2ghJTBhilLrFn9xT"),  # Flurry of Blows
        ("rage", "dnd5eactivity000"),
        ("second-wind", "zumaUC11cpntqme1"),
        ("wholeness-of-body", "CoatPmjognJHbfZ6"),
        ("wild-shape", "FsDnynyqno8XNHgf"),
    }
)


def _feature_spellcasting_ability(caster: Combatant, feature_id: str) -> str | None:
    """The spellcasting ability of the class that grants ``feature_id``: SRD 5.2
    Channel Divinity, "If a Channel Divinity effect requires a saving throw, the
    DC equals the spell save DC from this class's Spellcasting feature". A
    subclass feature reads its class's. ``None`` for a species feature or a
    class without Spellcasting."""
    loader = get_lib_loader()
    owners = feature_owners(
        classes=_class_levels(caster),
        subclass_slug=caster.subclass_slug,
        species_slug=caster.species_slug,
        level=caster.character_level,
        loader=loader,
    )
    for slug, doc, level in owners:
        if feature_id not in leveled_feature_slugs([(doc, level)]):
            continue
        cls = loader.get_class(getattr(doc, "class_identifier", None) or slug)
        if cls is not None and cls.spellcasting.ability:
            return cls.spellcasting.ability
    return None


def _resolve_feature_invocation(
    caster: Combatant,
    feature_id: str,
    activity_id: str | None = None,
    *,
    pool_points: int | None = None,
    slot_level: int | None = None,
    raging: bool = False,
    leaving_form: bool = False,
) -> _FeatureInvocation | CastFailedReason:
    """Resolve a USE_FEATURE intent to its single concrete activity, or to the
    reason it is refused.

    Applies the REPERTOIRE GATE (class / subclass / species ``granted_features``
    at/below the caster's level) and the SINGLE-ACTIVITY contract. Refuses —
    after a loud, tracked warning — a feature out of repertoire or absent from
    the lib (``feature_not_granted``) and one with no typed activities
    (``no_feature_activity``); the caller emits the ``CastFailed`` before any
    action-economy budget is consumed.

    A multi-activity feature is a repertoire of ALTERNATIVES (Channel Divinity:
    Divine Spark Heal vs Save vs Turn Undead). When ``activity_id`` names one of
    them, resolve EXACTLY that activity; when it is absent or names none of them,
    refuse (``activity_not_selected``; never guess).

    An activity no combat round holds (``_OUT_OF_COMBAT_ACTIVATIONS``) refuses
    ``not_in_combat``; any other activity outside ``_RESOLVED_FEATURE_ACTIVITIES``
    refuses ``unsupported_activity``.

    Rage / Second Wind activate as a Bonus Action (``activation.type ==
    "bonus"``); that does NOT end the turn, so the actor may rage then swing on
    the same turn. ``raging``: the caster already has a live Rage (see
    ``_FeatureInvocation.extends_rage``). ``leaving_form``: the caster is in a
    Wild Shape form and names none (see ``_FeatureInvocation.leaves_form``).
    """
    if feature_id not in _granted_feature_slugs(caster):
        _LOGGER.warning(
            "feature_not_in_repertoire feature_id=%s class_slug=%s subclass_slug=%s "
            "species_slug=%s level=%d",
            feature_id,
            caster.class_slug,
            caster.subclass_slug,
            caster.species_slug,
            caster.character_level,
        )
        return "feature_not_granted"
    feature = get_lib_loader().get_feature(feature_id)
    if feature is None:
        _LOGGER.warning("feature_not_in_lib feature_id=%s", feature_id)
        return "feature_not_granted"
    all_activities = list(feature.activities)
    if not all_activities:
        _LOGGER.warning("class_feature_no_typed_activities feature_id=%s", feature_id)
        return "no_feature_activity"
    selected = all_activities[0]
    if len(all_activities) > 1:
        # Repertoire of ALTERNATIVES — resolve the caller-selected activity, or
        # refuse with a loud, tracked warning when no valid selection is supplied
        # (firing all of them is wrong; guessing one is worse).
        chosen = next((a for a in all_activities if a.id == activity_id), None)
        if chosen is None:
            _LOGGER.warning(
                "feature_multi_activity_selection_deferred feature_id=%s count=%d activity_id=%s",
                feature_id,
                len(all_activities),
                activity_id,
            )
            return "activity_not_selected"
        selected = chosen
    activation = getattr(selected.activation, "type", None)
    if activation in _OUT_OF_COMBAT_ACTIVATIONS:
        return "not_in_combat"
    if (feature_id, selected.id) not in _RESOLVED_FEATURE_ACTIVITIES:
        _LOGGER.warning(
            "feature_activity_unsupported feature_id=%s activity_id=%s", feature_id, selected.id
        )
        return "unsupported_activity"
    scaling_value = (pool_points or 1) if _scales_by_amount(selected) else None
    # The per-rest cap resolves against the caster's real ScaleValue map, so a
    # ``@scale.*`` maximum (Second Wind's ``@scale.fighter.second-wind``, 3 at
    # Fighter 5) gives its level-scaled cap rather than a conservative floor.
    scale_values = _scale_values_of(caster)
    invocation = _FeatureInvocation(
        activities=[selected],
        # Rage's melee damage bonus and resistances ride a PassiveEffect on the
        # feature; threading it lets the UtilityActivity's effect rider resolve
        # to a runtime ActiveEffect.
        passive_effects=list(feature.passive_effects),
        effect_source=EffectSource(kind="feature", id=feature.slug, name=feature.name),
        is_bonus_action=activation == "bonus",
        is_free_action=(activation == "special" and selected.kind in _FREE_SPECIAL_ACTIVITY_KINDS)
        or (feature_id, selected.id) == _FONT_OF_MAGIC_CONVERT,
        use_cap=_feature_use_cap(feature, _uses_roll_data(caster, scale_values)),
        use_cost=_feature_activity_cost(all_activities, selected, scaling_value=scaling_value),
        scaling_value=scaling_value,
        spellcasting_ability=_feature_spellcasting_ability(caster, feature_id),
    )
    if (feature_id, selected.id) == _FONT_OF_MAGIC_CREATE:
        # A slot the table refuses costs nothing here: ``_feature_activity_failure``
        # refuses it, as ``invalid_slot_level``, before anything is spent.
        invocation = replace(invocation, use_cost=_font_of_magic_slot_cost(caster, slot_level) or 0)
    elif (feature_id, selected.id) == _FONT_OF_MAGIC_CONVERT:
        # The conversion regains points (``_apply_feature_resources``); it spends none.
        invocation = replace(invocation, use_cost=0)
    if raging and feature_id == _RAGE_FEATURE:
        # SRD 5.2 Rage: "Take a Bonus Action to extend your Rage." Already
        # raging, the invocation extends it: the Bonus Action, no use, nothing
        # applied.
        return replace(invocation, use_cost=0, extends_rage=True)
    if leaving_form and feature_id == _WILD_SHAPE_FEATURE:
        return replace(invocation, use_cost=0, leaves_form=True)
    return invocation


def _intent_feature_invocation(
    live: _LiveCombat, caster: Combatant, intent: PlayerIntent
) -> _FeatureInvocation | CastFailedReason:
    """``_resolve_feature_invocation`` for the feature ``intent`` names, with
    what ``caster``'s live state says of its Rage and its form."""
    return _resolve_feature_invocation(
        caster,
        intent.feature_id or "",
        intent.activity_id,
        pool_points=intent.pool_points,
        slot_level=intent.slot_level,
        raging=_rage_effect(live, caster.entity_id) is not None,
        leaving_form=intent.form_id is None and _is_wild_shaped(live, caster.entity_id),
    )


# SRD 5.2 Bardic Inspiration. The die a creature holds is the "Inspired" effect
# the Inspire activity applies to it (id from its name, origin
# ``cast:inspired:<bard>``).
_BARDIC_INSPIRATION: Final = "bardic-inspiration"
_INSPIRED_EFFECT_ID: Final = "effect:inspired"
_INSPIRED_ORIGIN_PREFIX: Final = "cast:inspired:"


def _live_effect(live: _LiveCombat, entity_id: str, effect_id: str) -> ActiveEffect | None:
    """``entity_id``'s live effect with id ``effect_id``, or ``None``."""
    return next((e for e in live.active_effects.get(entity_id, []) if e.id == effect_id), None)


def _inspiration_effect(live: _LiveCombat, entity_id: str) -> ActiveEffect | None:
    """The Bardic Inspiration die ``entity_id`` holds — SRD 5.2: "A creature can
    have only one Bardic Inspiration die at a time."""
    return _live_effect(live, entity_id, _INSPIRED_EFFECT_ID)


def _granted_die(live: _LiveCombat, holder: Combatant) -> str | None:
    """The Bardic Inspiration die ``holder`` can roll, as ``"1d6"`` … ``"1d12"``.

    It is "one of your Bardic Inspiration dice": the granting bard's
    ``@scale.bard.inspiration`` at its Bard level, read now. A die whose bard is
    not in this combat cannot be sized, so it is not redeemable (``None``, like
    no die at all).
    """
    effect = _inspiration_effect(live, holder.entity_id)
    if effect is None:
        return None
    bard = _find_combatant(live, effect.origin.removeprefix(_INSPIRED_ORIGIN_PREFIX))
    if bard is None:
        return None
    die = _scale_values_of(bard).get("bard.inspiration.die")
    return f"1{die}" if isinstance(die, str) else None


def _redeemed_die(live: _LiveCombat, attacker: Combatant, intent: PlayerIntent) -> str | None:
    """The die this ``attack`` asks to roll on a miss (``redeem_granted_die``);
    ``None`` when it asks for none, and for every other intent type."""
    if intent.intent_type != "attack" or intent.redeem_granted_die is None:
        return None
    return _granted_die(live, attacker)


def _granted_die_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``AttackFailed(reason="no_granted_die")`` when an ``attack`` asks to
    redeem a die its attacker cannot roll; ``None`` otherwise. One of the
    ``pre_resolution_gates``, so the refusal spends nothing."""
    if intent.intent_type != "attack" or intent.redeem_granted_die is None:
        return None
    if _granted_die(live, current) is not None:
        return None
    return AttackFailed(
        actor_id=current.entity_id, target_id=intent.target_id, reason="no_granted_die"
    )


def _bardic_inspiration_target_failure(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` for a Bardic Inspiration on a
    creature already holding a die — SRD 5.2: "A creature can have only one
    Bardic Inspiration die at a time." ``_feature_target_failure`` refuses a
    missing, absent, dead or self target first. ``None`` otherwise."""
    if intent.feature_id != _BARDIC_INSPIRATION or intent.target_id is None:
        return None
    if _inspiration_effect(live, intent.target_id) is None:
        return None
    return CastFailed(actor_id=actor_id, spell_id="", reason="target_invalid")


def _expend_granted_die(
    live: _LiveCombat, holder: Combatant, actx: ActivityResolutionContext
) -> None:
    """SRD 5.2: "A Bardic Inspiration die is expended when it's rolled." Ends the
    holder's "Inspired" effect once ``attack.py`` rolled the die; a hit or a
    natural 1 left it unrolled and banked."""
    effect = _inspiration_effect(live, holder.entity_id)
    if not actx.granted_die_rolls or effect is None:
        return
    _emit(
        live,
        EffectExpired(
            effect_id=effect.id,
            target_id=holder.entity_id,
            origin=effect.origin,
            reason="expended",
        ),
    )


def _begin_turn(live: _LiveCombat, *, new_round: bool) -> None:
    """Open the turn ``live.current_turn_index`` now points at.

    The second half of the turn boundary, shared by ``start_combat`` (which has
    no turn to end) and ``_end_turn_and_advance``. Emits the round-start pair
    when ``new_round``, then ``TurnStarted`` (whose ``_emit`` fold performs the
    action-economy resets), the ``turn_start`` marker + hooks, and finally any
    pending death save.
    """
    if new_round:
        _emit(live, RoundStarted(round_number=live.round_number))
        _emit(
            live,
            TurnPhase(actor_id=None, phase="round_start", round_number=live.round_number),
        )
        run_round_start(live)
    actor_id = _current_actor(live).entity_id
    _emit(live, TurnStarted(actor_id=actor_id))
    _emit(
        live,
        TurnPhase(actor_id=actor_id, phase="turn_start", round_number=live.round_number),
    )
    run_turn_start(live, actor_id)
    _maybe_roll_death_save(live)


def _open_turn_at_current_index(live: _LiveCombat) -> None:
    """Open the turn ``live.current_turn_index`` names, wrapping to a new
    round when the index has run past the last slot.

    Shared by ``_end_turn_and_advance`` (after the ending actor's turn-end
    phase) and ``_hand_off_departed_turn`` (a current actor that left the
    initiative order, whose removal already moved the pointer on, C21), so
    neither path skips the next creature's turn.
    """
    new_round = live.current_turn_index >= len(live.initiative)
    if new_round:
        live.current_turn_index = 0
        live.round_number += 1
    _begin_turn(live, new_round=new_round)


def _end_turn_and_advance(live: _LiveCombat, actor_id: str) -> None:
    """SRD §Action Economy — end ``actor_id``'s turn and start the next.

    The ONE turn-advance implementation in the engine: ``submit_player_intent``
    (both the spell-slot reject paths and the normal post-resolution path) and
    ``advance_monster_turn`` all route through here, ``start_combat`` runs
    the second half via ``_begin_turn``, and ``_hand_off_departed_turn``
    reuses both halves for a creature that left mid-turn (C21). Before F3a
    each of those three sites carried its own copy of the emit-and-wrap block.

    Event order at the boundary is fixed and pinned by
    ``tests/test_turn_lifecycle.py``::

        TurnPhase(turn_end, A) -> [turn_end hooks: repeat-save, duration tick,
                                    timed-effect expiry] -> TurnEnded(A)
        -> (on wrap) RoundStarted -> TurnPhase(round_start) -> [round_start hooks]
        -> TurnStarted(B) -> TurnPhase(turn_start, B) -> [turn_start hooks]
        -> pending death save

    The marker precedes its hooks so a host reading the stream sees the phase
    announced before anything that phase causes. That includes the SRD repeat
    save (Hold Person & co.), which is the ``engine:repeat-save`` ``turn_end``
    hook rather than a call at the intent sites — so it fires exactly once per
    turn end and never on the bonus-action path, which returns before reaching
    here.

    A creature that left the initiative order during its own turn (C21) is
    no longer in it: its removal already moved the pointer to the next
    creature, so ending its turn is the pending hand-off
    (``_hand_off_departed_turn``), done once.
    """
    if _find_combatant(live, actor_id) is None:
        _hand_off_departed_turn(live)
        return
    _close_turn(live, actor_id)
    live.current_turn_index += 1
    _open_turn_at_current_index(live)


def _close_turn(live: _LiveCombat, actor_id: str) -> None:
    """The first half of the turn boundary: ``actor_id``'s turn-end phase and
    hooks, ``TurnEnded``, and the legendary-action window after it."""
    _emit(
        live,
        TurnPhase(actor_id=actor_id, phase="turn_end", round_number=live.round_number),
    )
    run_turn_end(live, actor_id)
    _emit(live, TurnEnded(actor_id=actor_id))
    # C18 §Monster action economy — record the window a legendary action may
    # be taken in, BEFORE the caller's round/turn-index bump moves
    # ``live.round_number`` past the round this turn just ended in.
    live.last_ended_turn = (live.round_number, actor_id)


def _hand_off_departed_turn(live: _LiveCombat, *, turn_began: bool = True) -> None:
    """Open the next creature's turn after the current actor left the
    initiative order (C21), once the intent or legendary action that removed
    it has resolved, so all of that resolution's events precede the next
    ``TurnStarted``. Its removal already moved the pointer to the next
    creature, so the pointer is not bumped. A no-op when nothing is pending.

    A creature that left during its own intent had a turn, and it ends as any
    turn does — the ``turn_end`` phase and hooks, ``TurnEnded``, and the
    window SRD 5.2 Legendary Actions open "immediately after another
    creature's turn". ``turn_began=False`` is a legendary action's removal:
    taken in the window after the previous creature's turn, before this one
    acted, so the departed creature had no turn to end and opens no window.
    """
    departed = live.departed_actor_id
    if departed is None:
        return
    if turn_began:
        _close_turn(live, departed)
    live.departed_actor_id = None
    _open_turn_at_current_index(live)


def _keep_turn(live: _LiveCombat) -> None:
    """The tail of an intent that keeps its actor's turn: roll the actor's
    pending death save — unless the actor left the initiative order during
    the intent, whose turn is then handed on instead (the pointer already
    names the next creature, whose own turn start rolls its death save)."""
    if live.departed_actor_id is not None:
        _hand_off_departed_turn(live)
        return
    _maybe_roll_death_save(live)


def _end_action(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """End ``actor_id``'s turn after an Action-costed intent, unless an Action
    Surge extra action is still unspent — SRD 5.2: "On your turn, you can take
    one additional action" — so the turn stays open for it (an unused one
    lapses at the actor's next turn start). ``pass`` always ends the turn."""
    actor = _find_combatant(live, actor_id)
    if intent.intent_type != "pass" and actor is not None and actor.extra_actions_remaining > 0:
        _maybe_roll_death_save(live)
        return
    _end_turn_and_advance(live, actor_id)


def _insert_into_roster(
    live: _LiveCombat, combatant: Combatant, index: int, *, zone_id: str
) -> None:
    """Seat ``combatant`` at ``index`` of the initiative order (C21).

    A positional insert, never a re-sort: SRD 5.2 Summon Dragon, "the
    creature shares your Initiative count, but it takes its turn immediately
    after yours". An insert at or before the current slot moves the pointer
    on by one, so the creature whose turn it is keeps it. Registers the
    creature's zone and tracked Hit Points; emits nothing (the caller emits
    ``CombatantJoined`` with the seat's own fields).
    """
    live.initiative.insert(index, combatant)
    if index <= live.current_turn_index:
        live.current_turn_index += 1
    live.actor_zone[combatant.entity_id] = zone_id
    live.tracked_hp[combatant.entity_id] = combatant.hp_current


def _purge_entity_state(live: _LiveCombat, entity_id: str) -> None:
    """Drop every trace of a creature that left the initiative order (C21):
    its own per-entity state, the marks and grants it holds or sourced, the
    constructs it owns, and the effect identities that target it.

    Another caster's concentration on it keeps running (its
    ``concentration_chain`` entry is kept): SRD 5.2 is silent on a spell whose
    target vanishes, so when that concentration ends its cascade still runs
    and may name the departed id. Its own chain is only dropped here: its
    concentration must already have ended through ``_drop_concentration``
    (``_leave_roster`` runs it first), or the effects it maintained on other
    creatures would outlive it with nothing left to end them.
    """
    per_entity: tuple[dict[str, Any], ...] = (
        live.actor_zone,
        live.monster_slug_by_entity,
        live.xp_value_by_entity,
        live.tracked_hp,
        live.tracked_temp_hp,
        live.undead_fortitude_holds,
        live.active_conditions,
        live.active_effects,
        live.expended_resources,
        live.spell_slots_by_entity,
        live.pact_slots_by_entity,
        live.spells_known_by_entity,
        live.custom_counters_by_entity,
        live.concentration_chain,
        live.concentration_rounds_remaining,
        live.reaction_effects_pending_expiry,
        live.help_grants,
        live.vex_grants,
        live.sap_marks,
        live.slow_marks,
        live.monster_action_uses_by_entity,
        live.legendary_resistance_armed,
        live.transforms,
        live.summons,
    )
    for eff in live.active_effects.get(entity_id, []):
        live.ended_effects[(entity_id, eff.id, eff.origin)] = eff
    for state in per_entity:
        state.pop(entity_id, None)
    live.hidden_entities.discard(entity_id)
    live.rage_bonus_extensions.discard(entity_id)
    live.exhalations.discard(entity_id)
    by_identity: tuple[dict[tuple[str, str, str], Any], ...] = (
        live.conditions_by_effect,
        live.repeat_save_on_turn_end,
    )
    for identities in by_identity:
        for identity in [key for key in identities if key[0] == entity_id]:
            del identities[identity]
    live.pending_reactions[:] = [r for r in live.pending_reactions if r.owner_id != entity_id]
    for construct_id in [k for k, c in live.constructs.items() if c.owner_id == entity_id]:
        del live.constructs[construct_id]
    _purge_references_to(live, entity_id)


def _purge_references_to(live: _LiveCombat, entity_id: str) -> None:
    """Drop ``entity_id`` where it appears inside another creature's entry: a
    Help grant it gave, a Vex grant against it, a Sap mark it sourced, a Slow
    mark it sourced. An entry left empty goes with it."""
    for target in list(live.help_grants):
        helpers = [h for h in live.help_grants[target] if h != entity_id]
        if helpers:
            live.help_grants[target] = helpers
        else:
            del live.help_grants[target]
    for attacker in list(live.vex_grants):
        live.vex_grants[attacker].pop(entity_id, None)
        if not live.vex_grants[attacker]:
            del live.vex_grants[attacker]
    for sapped in [s for s, source in live.sap_marks.items() if source == entity_id]:
        del live.sap_marks[sapped]
    for slowed in list(live.slow_marks):
        live.slow_marks[slowed].discard(entity_id)
        if not live.slow_marks[slowed]:
            del live.slow_marks[slowed]


def _remove_from_roster(live: _LiveCombat, entity_id: str) -> bool:
    """Splice ``entity_id`` out of the initiative order and purge its state
    (C21); return whether it was the current actor.

    A removal before the current slot moves the pointer back by one, so the
    current actor keeps its turn. Removing the current actor leaves the
    pointer where it is: that slot now names the next creature, or runs past
    the last slot (the caller opens that turn). Precondition: ``entity_id``
    is in the roster.
    """
    index = next(i for i, c in enumerate(live.initiative) if c.entity_id == entity_id)
    del live.initiative[index]
    _purge_entity_state(live, entity_id)
    was_current = index == live.current_turn_index
    if index < live.current_turn_index:
        live.current_turn_index -= 1
    return was_current


def _leave_roster(live: _LiveCombat, entity_id: str, reason: CombatantLeftReason) -> None:
    """A creature disappears from the combat (C21). SRD 5.2 Summon Dragon:
    "The creature disappears when it drops to 0 Hit Points or when the spell
    ends."

    Ends whatever it concentrates on through the drop cascade (nothing it
    maintained outlives it) and lets go of whom it grapples, then splices it out and emits
    ``CombatantLeft``. When it was the current
    actor, the turn passes on — nobody skipped — once the resolution in
    progress completes (``_hand_off_departed_turn``), so the rest of that
    resolution never lands inside the next turn. While that hand-off is
    pending no turn is running, so a creature removed from the slot the
    pointer names never had a turn to end. A no-op for an id not in the
    roster, so two expiries in one cascade never remove it twice. Draws
    nothing.
    """
    if _find_combatant(live, entity_id) is None:
        return
    _drop_concentration(live, entity_id)
    _release_grapple_victims_of(live, entity_id)
    was_current = _remove_from_roster(live, entity_id)
    _emit(live, CombatantLeft(entity_id=entity_id, reason=reason))
    if was_current and live.departed_actor_id is None:
        live.departed_actor_id = entity_id


def _validate_intent_preconditions(
    live: _LiveCombat,
    handle: CombatHandle,
    actor_id: str,
    *,
    intent: PlayerIntent | None = None,
) -> Combatant:
    """Validate that combat is live, ``actor_id`` is in initiative, it is
    currently ``actor_id``'s turn, and — when ``intent`` is given — the actor
    is not dead (a dead creature's turn takes ``pass`` alone) and not
    Incapacitated for an action/bonus/reaction-shaped intent. Raises
    ``IntentRejectedError`` on any failure; returns the current actor's
    ``Combatant`` on success."""
    if live.ended:
        raise IntentRejectedError("combat_ended", f"handle={handle.handle_id}")

    in_initiative = any(c.entity_id == actor_id for c in live.initiative)
    if not in_initiative:
        raise IntentRejectedError(
            "actor_not_in_initiative",
            f"actor_id={actor_id!r} not in initiative order",
        )

    current = _current_actor(live)
    if current.entity_id != actor_id:
        raise IntentRejectedError(
            "not_actor_turn",
            f"current_turn={current.entity_id!r}, submitted={actor_id!r}",
        )

    # A dead creature does nothing. Death leaves no condition on it (one
    # killed outright never fell Unconscious), so ``is_alive`` is what says so.
    # ``pass`` stays open: a host ends the dead creature's turn with it.
    if intent is not None and intent.intent_type != "pass" and not current.is_alive:
        raise IntentRejectedError(
            "actor_dead", f"actor_id={actor_id!r} is dead and cannot take {intent.intent_type!r}"
        )

    # SRD 5.2 Incapacitated: "You can't take any action, Bonus Action, or
    # Reaction." (implied by Paralyzed / Petrified / Stunned / Unconscious).
    if (
        intent is not None
        and intent.intent_type not in _INCAPACITATED_ALLOWED_INTENTS
        and conditions_block_actions(_condition_names(current))
    ):
        raise IntentRejectedError(
            "actor_incapacitated",
            f"actor_id={actor_id!r} is Incapacitated and cannot take {intent.intent_type!r}",
        )
    return current


def _reject_knock_out_not_melee(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> None:
    """SRD 5.2 Knocking Out a Creature works only "with a melee attack". An
    ``attack`` asking for it must resolve only melee attack activities at a
    distance where its weapon is not a ranged weapon nor a Thrown weapon
    beyond its reach (``activities.attack.is_melee_attack``, the rule the
    resolver applies to the damage), so no attack of it deals unpulled
    damage; a save-based rider after the hit is not an attack and is not
    pulled. A
    spell's own attack (a construct's repeat) is not a weapon swing and is
    refused too. Raises before anything is spent."""
    if intent.intent_type != "attack" or not intent.knock_out:
        return
    resolved = _resolve_intent_activities(
        intent,
        None,
        current,
        stat_block_slug=_current_stat_block_slug(live, current.entity_id),
    )
    target = _find_combatant(live, intent.target_id) if intent.target_id else None
    distance_ft = (
        _target_distance_map(live, current.entity_id, [target]).get(target.entity_id)
        if target is not None
        else None
    )
    # Every attack the intent resolves (a multiattack's Pistol as much as its
    # Scimitar) must be a melee attack: one that is not would deal its damage
    # unpulled.
    attacks = [a for a in resolved.activities if isinstance(a, AttackActivity)]
    melee = (
        intent.spell_id is None
        and bool(attacks)
        and all(is_melee_attack(a, resolved.fetched_weapon, distance_ft) for a in attacks)
    )
    if not melee:
        raise IntentRejectedError(
            "knock_out_not_melee",
            f"actor_id={current.entity_id!r}: only a melee attack can knock a creature out",
        )


def _handle_move(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> None:
    """SRD 5.2 §Movement and Position — move ``current`` to ``target_zone_id``
    along the cheapest legal route (``shortest_path``), paying each leg's
    ``edge_distance`` (difficult terrain doubles) out of ``movement_remaining``.
    An accepted move emits ``IntentSubmitted``, then one ``ActorMoved`` for each
    uninterrupted run of steps (see below). Movement does NOT end the turn.

    Rejections (``MoveFailed``, nothing mutated): ``not_adjacent`` — no
    destination / untracked position / destination is the current cell (the
    legacy reason is retained for hosts); ``occupied`` — "You can't willingly
    end a move in a space occupied by another creature"; ``blocked_path`` —
    the destination is adjacent, the direct step crosses a wall or cuts a
    blocked corner, and no route goes around (a detour that exists is walked
    and priced like any other route); ``unreachable`` — no legal route (whose spaces bar the
    way is ``_spaces_in_the_way``'s); ``insufficient_movement`` — the
    whole route costs more than the remaining budget, and nothing moves;
    ``frightened`` — SRD 5.2 Frightened: "You can't willingly move closer to
    the source of fear" (C16b): no route the mover can pay for avoids every
    step closer to the living source of its fear (``_cell_feared``).

    Every opportunity attack a step provokes, from either side, fires before
    the mover leaves its cell (``_fire_opportunity_attacks_on_step``). A step
    that provokes closes the ``ActorMoved`` run walked so far, so the attack
    lands between two events. A mover an attack stops (0 HP, Speed 0, gone)
    stays on the cell it was leaving; a mover an attack pushes stops where
    the push leaves it, keeping its unspent movement.
    """
    actor_id = current.entity_id
    # SRD 5.2 "Speed 0. Your Speed is 0 and can't increase." (Grappled /
    # Restrained / Paralyzed / Petrified / Unconscious) and Exhaustion's
    # ``-5 ft x level``: a creature whose effective Speed is 0 cannot move at
    # all — distinct from ``insufficient_movement`` (budget spent this turn).
    if _effective_speed(current, live) == 0:
        _emit(live, MoveFailed(actor_id=actor_id, reason="speed_zero"))
        return
    destination = intent.target_zone_id
    start_zone = live.actor_zone.get(actor_id)
    if destination is None or start_zone is None or destination == start_zone:
        _emit(live, MoveFailed(actor_id=actor_id, reason="not_adjacent"))
        return
    # SRD §Moving Around Other Creatures — a move may not END in another
    # creature's space, ally or enemy alike.
    if destination in _occupied_cells(live, exclude=(actor_id,)):
        _emit(live, MoveFailed(actor_id=actor_id, reason="occupied"))
        return
    barred, slow = _spaces_in_the_way(live, actor_id)
    path = live.topology.shortest_path(start_zone, destination, avoid=barred, slow=slow)
    if not path:
        # Adjacency alone doesn't guarantee a legal step — a wall crossing the
        # segment or a diagonal cutting a blocked corner yields None from
        # edge_distance (SRD 5.2 "Corners"); with no way around either, the
        # refusal names the blocked step.
        blocked_step = (
            live.topology.is_adjacent(start_zone, destination)
            and live.topology.edge_distance(start_zone, destination) is None
        )
        _emit(
            live,
            MoveFailed(actor_id=actor_id, reason="blocked_path" if blocked_step else "unreachable"),
        )
        return
    # "To enter a square, you must have enough movement left to pay for
    # entering" — the whole route is priced up front so a rejection is atomic.
    total_cost = _path_total_distance(live.topology, path, slow=slow)
    if total_cost is None or current.movement_remaining < total_cost:
        _emit(live, MoveFailed(actor_id=actor_id, reason="insufficient_movement"))
        return
    # SRD 5.2 Frightened: "You can't willingly move closer to the source of
    # fear." (C16b) — checked before any budget is spent or opportunity
    # attack fires, so a rejection here is as atomic as the ones above.
    feared = _cell_feared(live, current)
    if feared is not None:
        path = live.topology.shortest_path(
            start_zone, destination, avoid=barred, slow=slow, never_nearer_to=feared
        )
        total_cost = _path_total_distance(live.topology, path, slow=slow)
        if not path or total_cost is None or current.movement_remaining < total_cost:
            _emit(live, MoveFailed(actor_id=actor_id, reason="frightened"))
            return
    # Accepted: every gate has passed. Recorded before the first step, so an
    # opportunity attack the walk provokes follows the move that provoked it.
    _emit(live, IntentSubmitted(actor_id=actor_id, intent_type="move"))
    # SRD 5.2 Opportunity Attacks: "The attack occurs right before the
    # creature leaves your reach." One ``ActorMoved`` per uninterrupted run of
    # steps: a step that provokes first closes the run walked so far, so the
    # attack lands between the two events.
    run_start, run_ft, position = start_zone, 0, start_zone
    for next_cell in path[1:]:
        step_distance = live.topology.edge_distance(position, next_cell, slow=slow)
        if step_distance is None:  # pragma: no cover - route is legal by construction
            break
        if run_ft and _opportunity_attackers(
            live, mover_id=actor_id, from_cell=position, to_cell=next_cell
        ):
            _emit(
                live,
                ActorMoved(
                    actor_id=actor_id, from_zone=run_start, to_zone=position, distance_ft=run_ft
                ),
            )
            run_start, run_ft = position, 0
        if _fire_opportunity_attacks_on_step(
            live, mover_id=actor_id, from_cell=position, to_cell=next_cell
        ):
            break
        mover = _find_combatant(live, actor_id)
        if mover is None or mover.movement_remaining < step_distance:
            break
        _update_combatant(
            live, actor_id, movement_remaining=mover.movement_remaining - step_distance
        )
        live.actor_zone[actor_id] = next_cell
        position = next_cell
        run_ft += step_distance
    # A summon dropped to 0 HP on the way has left the order, and its
    # departure already opened the next turn: no ActorMoved.
    if run_ft and _find_combatant(live, actor_id) is not None:
        _emit(
            live,
            ActorMoved(
                actor_id=actor_id, from_zone=run_start, to_zone=position, distance_ft=run_ft
            ),
        )
    # Turn stays live — no TurnEnded, no current_turn_index advance.


# ── C21 conjurations: the shared pre-spend gate and the enchant ─────────────

_ConjurationGate = Callable[[_LiveCombat, Combatant, PlayerIntent], CombatEvent | None]


def _conjuration_gate_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """The first C21 conjuration refusal for ``intent``, or ``None``. The last
    of ``submit_player_intent``'s ``pre_resolution_gates``, so a refused
    conjuration spends no slot, use or action. Each check is a no-op for an
    intent it does not govern."""
    # A shape-shifted actor is refused first: it cannot cast any spell at all,
    # nor make a weapon attack — so a form's weapon attack is refused here,
    # before the stat-block check below ever sees it. A summon's own limits
    # come next, for the same reason: it casts nothing, so a readied
    # conjuration of its reports that, and only its stat block's attacks reach
    # the stat-block check. A readied conjuration is refused before the
    # enchant gate reads its (absent) weapon; the rest govern disjoint intents
    # (a construct's attack names a spell, a stat-block swing names an action,
    # Wild Shape and Polymorph each their own allowlisted source), so their
    # order only fixes which reason a malformed intent reports.
    checks: tuple[_ConjurationGate, ...] = (
        _shape_shifted_failure,
        _raging_cast_failure,
        _summon_command_failure,
        _readied_conjuration_failure,
        _enchant_cast_failure,
        _construct_cast_failure,
        _summon_cast_failure,
        _construct_attack_failure,
        _stat_block_attack_failure,
        _wild_shape_failure,
        _polymorph_form_failure,
    )
    for check in checks:
        failure = check(live, current, intent)
        if failure is not None:
            return failure
    return None


def _readied_conjuration_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` for a ``ready`` naming an
    allowlisted conjuration. A readied cast resolves from ``_PendingReaction``,
    which carries only the spell and its slot level, never the weapon, form or
    cell the conjuration needs."""
    if intent.intent_type != "ready" or (intent.spell_id or "") not in CONJURATION_ALLOWLIST:
        return None
    return CastFailed(
        actor_id=current.entity_id, spell_id=intent.spell_id or "", reason="target_invalid"
    )


def _enchant_cast_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` for an allowlisted enchant cast
    whose ``weapon_id`` its ``EnchantActivity.restrictions`` refuse.

    SRD 5.2 Magic Weapon: "You touch a nonmagical weapon." The weapon must be
    a corpus ``Weapon`` (``restrictions.type == "weapon"``) and, under
    ``allow_magical: false``, neither magical nor a +N weapon. An Unarmed
    Strike is not a weapon ("Instead of using a weapon to make a melee attack,
    you can use a punch, kick, headbutt, or similar forceful blow"). Whether
    the target carries the weapon is not checked: equipment is optional on a
    hand-built spec.
    """
    spell_id = intent.spell_id or ""
    if intent.intent_type != "cast_spell" or CONJURATION_ALLOWLIST.get(spell_id) != "enchant":
        return None
    loader = get_lib_loader()
    weapon = loader.get_weapon(intent.weapon_id) if intent.weapon_id else None
    spell = loader.get_spell(spell_id)
    enchant = next(
        (a for a in (spell.activities if spell else ()) if isinstance(a, EnchantActivity)), None
    )
    if (
        weapon is not None
        and weapon.slug != _UNARMED_STRIKE
        and enchant is not None
        and enchant.restrictions.type == "weapon"
        and (enchant.restrictions.allow_magical or not (weapon.magical or weapon.magical_bonus))
    ):
        return None
    return CastFailed(actor_id=current.entity_id, spell_id=spell_id, reason="target_invalid")


def _conjuration_carrier(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> ConjurationCarrier | None:
    """The pre-validated inputs an allowlisted conjuration resolves with, or
    ``None`` for every other intent (its activities stay narrative). Echoes
    what ``_conjuration_gate_failure`` already accepted."""
    source = (
        intent.spell_id
        if intent.intent_type == "cast_spell"
        else intent.feature_id
        if intent.intent_type == "use_feature"
        else None
    ) or ""
    kind = CONJURATION_ALLOWLIST.get(source)
    if kind == "enchant":
        return ConjurationCarrier(source_slug=source, weapon_slug=intent.weapon_id)
    if kind == "construct":
        return ConjurationCarrier(source_slug=source, cell=_construct_cell(live, current, intent))
    if kind == "summon":
        # SRD 5.2 Summon Dragon: the space ``_summon_cast_failure`` accepted.
        return ConjurationCarrier(
            source_slug=source, cell=_summon_placement(live, current, intent)[0]
        )
    if kind == "transform":
        # SRD 5.2 Wild Shape: the Beast form ``_wild_shape_failure`` accepted;
        # a leave names none and resolves nothing.
        return (
            ConjurationCarrier(source_slug=source, form_slug=intent.form_id)
            if intent.form_id
            else None
        )
    if kind == "transform_rider":
        # SRD 5.2 Polymorph: the Beast form ``_polymorph_form_failure`` accepted;
        # fold step 2 applies it on a failed save.
        return ConjurationCarrier(source_slug=source, form_slug=intent.form_id)
    return None


def _end_superseded_enchantments(
    live: _LiveCombat,
    caster: Combatant,
    actx: ActivityResolutionContext | None,
    pre_event_count: int,
) -> None:
    """SRD 5.2 Magic Weapon: "The spell ends early if you cast it again." After
    an enchant cast, every other live enchantment this caster made ends
    (``remove_ieffect``), whichever weapon or creature it is on. A recast at
    the same tier on the same creature has the same identity as the old
    effect; the expiry fold pops the first match, which is the older one."""
    if actx is None or actx.conjuration is None or actx.conjuration.weapon_slug is None:
        return
    applied_now = {
        id(ev.effect) for ev in live.event_log[pre_event_count:] if isinstance(ev, EffectApplied)
    }
    superseded = [
        effect
        for effects in live.active_effects.values()
        for effect in effects
        if ENCHANTED_WEAPON_FLAG in effect.flags
        and effect.origin.startswith("cast:")
        and effect.origin.split(":", 2)[2:] == [caster.entity_id]
        and id(effect) not in applied_now
    ]
    for effect in superseded:
        _emit(
            live,
            EffectExpired(
                effect_id=effect.id,
                target_id=effect.target_id,
                origin=effect.origin,
                reason="remove_ieffect",
            ),
        )


def _enchanted_weapon(
    live: _LiveCombat, attacker: Combatant, weapon: Weapon | None
) -> Weapon | None:
    """``weapon`` with the attacker's live enchantments applied (the weapon
    itself when none names it); ``None`` for a weapon-less intent."""
    if weapon is None:
        return None
    return enchant_weapon(weapon, live.active_effects.get(attacker.entity_id, ()))


def _weapon_enchantment_to_hit(
    attacker: Combatant, base: Weapon | None, enchanted: Weapon | None
) -> int:
    """The enchantment's to-hit a host-pinned ``attack_bonus`` would drop:
    ``_attack_bonus`` returns a pinned value verbatim, before the weapon's
    ``magical_bonus``, so the delta rides on top of the pin (as Archery does).
    0 for an unpinned attacker, whose ``magical_bonus`` already counts."""
    if attacker.attack_bonus is None or base is None or enchanted is None:
        return 0
    return enchanted.magical_bonus - base.magical_bonus


# ── C21 constructs (SRD 5.2 Spiritual Weapon) ─────────────────────────────


def _construct_id(owner_id: str, spell_id: str) -> str:
    """One construct per owner and spell: a recast replaces it."""
    return f"construct:{owner_id}:{spell_id}"


def _repeated_construct(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> _Construct | None:
    """The live construct an ``attack`` repeats: the one its ``spell_id`` names
    that ``current`` owns. The field names a force only to that force's owner;
    on any other attack it is not read."""
    if intent.intent_type != "attack" or not intent.spell_id:
        return None
    return live.constructs.get(_construct_id(current.entity_id, intent.spell_id))


def _construct_cell(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> str | None:
    """Where a construct cast places its force. SRD 5.2 Spiritual Weapon: "The
    force appears within range in a space of your choice" — the intent's
    ``target_zone_id``; else the named target's space (the immediate attack is
    against "one creature within 5 feet of the force"); else the caster's."""
    if intent.target_zone_id is not None:
        return intent.target_zone_id
    target_cell = live.actor_zone.get(intent.target_id) if intent.target_id else None
    return target_cell or live.actor_zone.get(current.entity_id)


def _construct_cast_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="out_of_range")`` for a construct cast whose force
    cannot be placed: an explicit ``target_zone_id`` the caster cannot reach
    with the spell (off the map, beyond its range, out of sight or behind total
    cover), or a named target farther from the force's space than its reach.
    With no ``target_zone_id`` the force appears in the named target's space,
    which ``_spell_out_of_range_failure`` has already range-checked."""
    spell_id = intent.spell_id or ""
    spec = CONSTRUCTS.get(spell_id)
    if intent.intent_type != "cast_spell" or spec is None:
        return None
    caster_cell = live.actor_zone.get(current.entity_id)
    spell = get_lib_loader().get_spell(spell_id)
    range_ft = (
        spell.range.value
        if spell is not None and spell.range.units == SpellRangeUnits.FEET
        else None
    )
    in_range = intent.target_zone_id is None or (
        caster_cell is not None
        and range_ft is not None
        and _in_range_with_los(live.topology, caster_cell, intent.target_zone_id, range_ft)
    )
    cell = _construct_cell(live, current, intent)
    target_cell = live.actor_zone.get(intent.target_id) if intent.target_id else None
    reach = live.topology.distance_ft(cell, target_cell) if cell and target_cell else None
    in_reach = target_cell is None or (reach is not None and reach <= spec.reach_ft)
    if in_range and in_reach:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id=spell_id, reason="out_of_range")


def _construct_attack_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """The refusal for a construct's Bonus-Action repeat, or ``None`` (also for
    an attack that repeats no construct: ``_repeated_construct``).

    SRD 5.2 Spiritual Weapon: "As a Bonus Action on your later turns, you can
    move the force up to 20 feet and repeat the attack against a creature
    within 5 feet of it." ``action_unavailable``: the construct was cast this
    round (the cast made its attack), or the repeat also names a weapon — the
    force's attack is the whole of it, and a weapon swing riding the Bonus
    Action would be a free attack. ``target_invalid``: the target is unknown or
    dead. ``out_of_range``: the new ``target_zone_id`` cannot be measured or is
    more than the construct's move away (the force floats: distance, not a
    path), or the target is beyond its reach from the force's (moved) space.
    """
    construct = _repeated_construct(live, current, intent)
    if construct is None:
        return None
    spec = CONSTRUCTS[construct.spell_id]
    if intent.weapon_id or construct.cast_round == live.round_number:
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="action_unavailable"
        )
    target = _find_combatant(live, intent.target_id) if intent.target_id else None
    if target is None or target.entity_id in live.dead_ids:
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="target_invalid"
        )
    cell = intent.target_zone_id or construct.cell
    moved = live.topology.distance_ft(construct.cell, cell)
    target_cell = live.actor_zone.get(target.entity_id)
    reach = live.topology.distance_ft(cell, target_cell) if target_cell else None
    if moved is None or moved > spec.move_ft or reach is None or reach > spec.reach_ft:
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="out_of_range"
        )
    return None


def _stat_block_attack_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """Stat-block commands (C21): an ``attack`` naming ``stat_block_action_id`` is one
    swing of an attack action on the actor's current stat block (its form's
    while transformed). ``AttackFailed(reason="action_unavailable")`` when
    there is nothing to swing — no stat block, no such action, an action with
    no attack roll (the Multiattack itself, since each swing is its own
    intent, and save actions such as a Breath Weapon, which can't be
    commanded yet), or a command that also names a weapon or a spell;
    ``"out_of_range"`` when the target is beyond the action's reach or range.
    ``None`` for every other intent. A refusal spends nothing."""
    if intent.intent_type != "attack" or not intent.stat_block_action_id:
        return None
    found = _stat_block_action(
        _current_stat_block_slug(live, current.entity_id), intent.stat_block_action_id
    )
    activities = list(found[1].activities) if found is not None else []
    if (
        intent.weapon_id
        or intent.spell_id
        or not any(isinstance(a, AttackActivity) for a in activities)
    ):
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="action_unavailable"
        )
    if _stat_block_target_out_of_range(live, current, intent.target_id, activities):
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="out_of_range"
        )
    return None


def _wild_shape_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """SRD 5.2 Wild Shape (C21): ``use_feature`` of the allowlisted
    ``"transform"`` feature names its Beast form in ``form_id``, checked
    against the Beast Shapes table before anything is spent.
    ``CastFailed(spell_id="", reason="invalid_form")`` for no ``form_id``
    outside a Wild Shape form; a slug that is no usable Beast
    (``_validated_beast_form``); a form above the Druid level's Max CR, or with
    a Fly Speed below Druid level 8; or a creature under Polymorph, whose game
    statistics — class features included — are its Beast's. No ``form_id``
    inside a Wild Shape form is the Bonus-Action leave. ``None`` for every
    other intent."""
    if (
        intent.intent_type != "use_feature"
        or CONJURATION_ALLOWLIST.get(intent.feature_id or "") != "transform"
        or (intent.form_id is None and _is_wild_shaped(live, current.entity_id))
    ):
        return None
    form = _validated_beast_form(intent.form_id)
    tier = wild_shape_tier(_class_levels(current).get("druid", 0))
    transform = _transform_of(live, current.entity_id)
    if (
        form is None
        or tier is None
        or form.cr > tier.max_cr
        or (bool(form.movement.fly) and not tier.fly_allowed)
        or (transform is not None and transform.source == "polymorph")
    ):
        return CastFailed(actor_id=current.entity_id, spell_id="", reason="invalid_form")
    return None


def _polymorph_form_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """SRD 5.2 Polymorph (C21): the cast names its Beast form in ``form_id``,
    checked before the slot is spent. ``CastFailed(reason="invalid_form")``
    for a slug that is no usable Beast (``_validated_beast_form``), a target
    with neither a Challenge Rating nor a level (``_challenge_rating_of``),
    or a form whose Challenge Rating is above it. ``None`` for every other
    intent."""
    spell_id = intent.spell_id or ""
    if (
        intent.intent_type != "cast_spell"
        or CONJURATION_ALLOWLIST.get(spell_id) != "transform_rider"
    ):
        return None
    form = _validated_beast_form(intent.form_id)
    ceiling = _challenge_rating_of(live, intent.target_id) if intent.target_id else None
    if form is None or ceiling is None or form.cr > ceiling:
        return CastFailed(actor_id=current.entity_id, spell_id=spell_id, reason="invalid_form")
    return None


def _apply_construct_requests(
    live: _LiveCombat, caster: Combatant, actx: ActivityResolutionContext | None
) -> None:
    """Fold step 5: seat each construct this resolution requested and make its
    immediate attack (SRD 5.2 Spiritual Weapon: "you can immediately make one
    melee spell attack against one creature within 5 feet of the force").

    Runs after the concentration anchor, so the construct records a live
    identity, and a same-spell recast's drop has already ended the old
    construct. A living named target is attacked; with none, the force waits."""
    if actx is None:
        return
    for request in actx.construct_requests:
        construct = _Construct(
            construct_id=_construct_id(request.owner_id, request.spell_id),
            owner_id=request.owner_id,
            spell_id=request.spell_id,
            cell=request.cell,
            slot_level=request.slot_level,
            anchor=_anchor_identity(request.spell_id, request.owner_id),
            cast_round=live.round_number,
        )
        live.constructs[construct.construct_id] = construct
        for target_id in request.target_ids:
            target = _find_combatant(live, target_id)
            if target is not None and target_id not in live.dead_ids:
                _resolve_construct_attack(live, caster, construct, target)


def _construct_spellcasting_ability(owner: Combatant, spell_id: str) -> str | None:
    """The ability a construct's or summon's attack uses: the owner's ability
    for ``spell_id`` (``_spellcasting_ability_for``: its own entry in
    ``spell_abilities``, else its class's), else its stat block's (a monster),
    else ``None`` (the legacy fallbacks of a classless caster)."""
    return _spellcasting_ability_for(owner, spell_id) or owner.spellcasting_ability


def _resolve_construct_attack(
    live: _LiveCombat, owner: Combatant, construct: _Construct, target: Combatant
) -> None:
    """One melee spell attack by ``owner`` from ``construct``'s space against
    ``target``: the owner's spell attack bonus and spellcasting modifier
    (``spell_attack_magnitudes``), its hydration payload and conditions, with
    cover and distance measured from the force. The slot level scales the dice
    and the spell's level makes the hit magical. Draws the d20, then the damage
    dice on a hit, through the ordinary attack path; the one-use Help / Vex /
    Sap grants pop after. The target's readied reactions (Shield) have already
    fired, before the resolution's event slice, as for every attack: inside
    it, C13's fold would record a readied concentration spell as the
    owner's."""
    spec = CONSTRUCTS[construct.spell_id]
    target_list = [target]
    ability = _construct_spellcasting_ability(owner, construct.spell_id)
    attack_bonus, modifier = spell_attack_magnitudes(owner, ability)
    payload = _build_hydration_payload(live, caster=owner)
    pre_event_count = len(live.event_log)
    target_cell = live.actor_zone.get(target.entity_id)
    distance = live.topology.distance_ft(construct.cell, target_cell) if target_cell else None
    geometry = {
        "target_cover": _target_cover_map(
            live, owner.entity_id, target_list, origin_cell=construct.cell
        ),
        "target_distance_ft": {} if distance is None else {target.entity_id: distance},
    }
    actx = build_activity_context(
        owner,
        target_list,
        rng=live.rng,
        event_emitter=_resolution_emitter(live, owner),
        slot_level=construct.slot_level,
        base_spell_level=spec.base_level,
        spellcasting_ability=ability,
        concentration=False,
        source_passive_effects=[],
        spell_book={},
        active_effects=tuple(live.active_effects.get(owner.entity_id, [])),
        **(_monster_context_kwargs(live, owner, target_list, payload) | geometry),
    )
    resolve_activity(
        construct_attack_activity(
            spec,
            slot_level=construct.slot_level,
            attack_bonus=attack_bonus,
            damage_bonus=modifier,
        ),
        actx,
    )
    _consume_attack_roll_grants(live, owner, target_list, pre_event_count)


def _resolve_construct_attack_intent(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> None:
    """A construct's Bonus-Action repeat: move the force to ``target_zone_id``
    (when given), attack, and end the owner's Hide (SRD 5.2 Hide: the
    condition ends "immediately after ... you make an attack roll"). A no-op
    for every other intent; ``_construct_attack_failure`` validated this one
    before anything was spent."""
    construct = _repeated_construct(live, current, intent)
    target = _find_combatant(live, intent.target_id) if intent.target_id else None
    if construct is None or target is None:
        return
    if intent.target_zone_id is not None:
        construct.cell = intent.target_zone_id
    _resolve_construct_attack(live, current, construct, target)
    _break_hide_on_attack_or_verbal_cast(live, current, intent, None)


def _end_anchor_dependents(live: _LiveCombat, event: EffectExpired) -> None:
    """Remove every construct and summon whose concentration anchor just
    expired: the force "lasts for the duration" of its concentration spell,
    and a summoned creature "disappears ... when the spell ends", so a broken
    or dropped concentration, the spell's end, its owner's death or
    Incapacitated condition, and a recast all end them here. A summon leaves
    with ``spell_ended`` at the spell's maximum duration and with
    ``concentration_drop`` on every other path."""
    identity = (event.target_id, event.effect_id, event.origin)
    for construct_id in [cid for cid, c in live.constructs.items() if c.anchor == identity]:
        del live.constructs[construct_id]
    reason: CombatantLeftReason = (
        "spell_ended" if event.reason == "duration" else "concentration_drop"
    )
    for summon_id in [sid for sid, s in live.summons.items() if s.anchor == identity]:
        _leave_roster(live, summon_id, reason)


# ── C21 roster summons (SRD 5.2 Summon Dragon) ─────────────────────────────


def _grid_cells_by_distance(topology: GridTopology, origin: str, radius_ft: int) -> list[str]:
    """Every valid cell within ``radius_ft`` of ``origin`` (Chebyshev), nearest
    first, ties broken by row, then column: a fixed scan order, so the same
    combat always places a summon in the same space."""
    col, row = parse_cell(origin)
    reach = radius_ft // topology.cell_size_ft
    ranked = sorted(
        (distance, r, c)
        for r in range(row - reach, row + reach + 1)
        for c in range(col - reach, col + reach + 1)
        if topology.is_valid_cell(cid := cell_id(c, r))
        and (distance := topology.distance_ft(origin, cid) or 0) <= radius_ft
    )
    return [cell_id(c, r) for _, r, c in ranked]


def _is_map_cell(live: _LiveCombat, cell: str) -> bool:
    """One of the grid's own cell ids (``col,row``) that nothing blocks.
    ``is_valid_cell`` parses with ``int()``, which also reads "1, 1": a creature
    placed there would match no other position check."""
    try:
        return live.topology.is_valid_cell(cell) and cell == cell_id(*parse_cell(cell))
    except ValueError:
        return False


def _is_free_cell(live: _LiveCombat, cell: str) -> bool:
    """SRD 5.2: "A space is unoccupied if no creatures are in it and it isn't
    completely filled by objects." """
    return _is_map_cell(live, cell) and cell not in _occupied_cells(live, exclude=())


def _sees_cell(live: _LiveCombat, creature: Combatant, cell: str, range_ft: int) -> bool:
    """ "A space that you can see within range": in line of sight, not behind total
    cover, and the creature is not Blinded (SRD 5.2: "You can't see") unless its
    Blindsight reaches there (``_blindsight_reaches_zone``)."""
    return _in_range_with_los(
        live.topology, live.actor_zone[creature.entity_id], cell, range_ft
    ) and (
        not is_condition_active(Condition.BLINDED, _condition_names(creature))
        or _blindsight_reaches_zone(live, creature, cell)
    )


def _summon_placement(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> tuple[str | None, CastFailedReason | None]:
    """Where a summon cast seats its creature, ``(cell, None)``, or why it
    cannot, ``(None, reason)``.

    SRD 5.2 Summon Dragon: "It manifests in an unoccupied space that you can
    see within range". A space is legal when the caster can measure it, it is
    within the spell's range with line of sight and not behind total cover,
    the caster is not Blinded (SRD 5.2: "You can't see") unless its Blindsight
    reaches the space (``_blindsight_reaches_zone``), and it is one of the
    grid's own cell ids (``col,row``) that no living creature occupies. An
    explicit ``target_zone_id`` must be legal: an invalid, non-canonical or
    occupied cell is ``"target_invalid"``, one beyond range or out of sight
    ``"out_of_range"``. Without one, the first legal cell of the fixed scan
    outward from the caster. A creature ``target_id`` plays no part: the
    spell targets a space.
    """
    caster_cell = live.actor_zone.get(current.entity_id)
    spell = get_lib_loader().get_spell(intent.spell_id or "")
    range_ft = (
        spell.range.value
        if spell is not None and spell.range.units == SpellRangeUnits.FEET
        else None
    )
    if caster_cell is None or range_ft is None:
        return None, "out_of_range"
    if intent.target_zone_id is not None:
        if not _is_free_cell(live, intent.target_zone_id):
            return None, "target_invalid"
        if not _sees_cell(live, current, intent.target_zone_id, range_ft):
            return None, "out_of_range"
        return intent.target_zone_id, None
    cell = next(
        (
            c
            for c in _grid_cells_by_distance(live.topology, caster_cell, range_ft)
            if _is_free_cell(live, c) and _sees_cell(live, current, c, range_ft)
        ),
        None,
    )
    return (cell, None) if cell is not None else (None, "out_of_range")


def _summon_cast_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed`` for a summon cast whose creature has no legal space
    (``_summon_placement``'s reason), so the refusal spends no slot and no
    Action; ``None`` for every other intent."""
    spell_id = intent.spell_id or ""
    if intent.intent_type != "cast_spell" or CONJURATION_ALLOWLIST.get(spell_id) != "summon":
        return None
    _, reason = _summon_placement(live, current, intent)
    if reason is None:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id=spell_id, reason=reason)


def _summon_command_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """What a summoned creature cannot be commanded to do (C21): anything off
    its stat block. ``None`` for every other creature.

    ``CastFailed(reason="no_spellcasting")`` for a cast or a readied spell:
    the Draconic Spirit's stat block has no Spellcasting, and SRD 5.2 Ready
    says "When you Ready a spell, you cast it as normal".
    ``AttackFailed(reason="action_unavailable")`` for an attack that names no
    stat-block action — a plain attack, a weapon, or an Unarmed Strike ("a
    melee attack that involves you using your body to damage, grapple, or
    shove a target"), so a Grapple or a Shove too: its attacks are its stat
    block's (``_stat_block_attack_failure`` vets the one a command names).
    Every other action stands — SRD 5.2 Monsters: "A monster can take the
    actions in this section or take one of the actions available to all
    creatures", Dash, Disengage, Dodge, Help and Hide among them. A refusal
    spends nothing.
    """
    if current.entity_id not in live.summons:
        return None
    if intent.intent_type == "cast_spell" or (intent.intent_type == "ready" and intent.spell_id):
        return CastFailed(
            actor_id=current.entity_id, spell_id=intent.spell_id or "", reason="no_spellcasting"
        )
    if intent.intent_type in ("grapple", "shove") or (
        intent.intent_type == "attack" and not intent.stat_block_action_id
    ):
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="action_unavailable"
        )
    return None


def _summon_id(live: _LiveCombat, owner_id: str, stat_block_slug: str) -> str:
    """``summon:<owner>:<stat block>:<n>``, ``n`` counting the owner's summons
    from 1: a recast or a re-summon never reuses an id."""
    count = live.summon_counts.get(owner_id, 0) + 1
    live.summon_counts[owner_id] = count
    return f"summon:{owner_id}:{stat_block_slug}:{count}"


def _summon_insert_index(live: _LiveCombat, owner_id: str) -> int:
    """The roster slot a new summon of ``owner_id`` takes: right after its
    owner and after the owner's summons already acting there. SRD 5.2 Summon
    Dragon: "the creature shares your Initiative count, but it takes its turn
    immediately after yours" — a slot, never a re-sort (the tie-break by
    Dexterity could put the creature ahead of its caster)."""
    ids = [c.entity_id for c in live.initiative]
    index = ids.index(owner_id) + 1
    while (
        index < len(ids)
        and (summon := live.summons.get(ids[index])) is not None
        and summon.owner_id == owner_id
    ):
        index += 1
    return index


def _summon_combatant(
    owner: Combatant,
    monster: Monster,
    *,
    entity_id: str,
    ac: int,
    hp: int,
    magnitudes: StatBlockMagnitudes,
) -> Combatant:
    """The summoned creature as a ``Monster`` combatant acting from
    ``monster``'s stat block at its summoner's numbers: ``ac`` and ``hp`` as
    the spell's bonuses made them, the magnitudes' Proficiency Bonus, and the
    flat to-hit on the legacy ``attack_bonus`` too. It shares its owner's
    Initiative count and enters with its full walking Speed."""
    return Combatant(
        entity_id=entity_id,
        entity_type="Monster",
        name=monster.name,
        initiative=owner.initiative,
        hp_current=hp,
        hp_max=hp,
        creature_type=monster.creature_type.value,
        attack_bonus=magnitudes.attack_bonus,
        movement_remaining=monster.movement.walk or 0,
        **(
            _stat_block_fields(monster)
            | {"ac": ac, "proficiency_bonus_override": magnitudes.proficiency_bonus}
        ),
    )


def _seat_summon(live: _LiveCombat, caster: Combatant, request: SummonRequest) -> None:
    """Seat the creature ``request`` summons and announce it with
    ``CombatantJoined``. Draws nothing.

    SRD 5.2 Summon Dragon: "Use the spell slot's level for the spell's level in
    the stat block." The spell's ``bonuses`` give the Draconic Spirit's "AC 14
    + the spell's level" and "HP 50 + 10 for each spell level above 5", and its
    ``match`` flags the summoner's spell attack and Proficiency Bonus; the
    Multiattack count reads the slot level. The creature records its caster's
    concentration anchor, so it leaves when that concentration ends."""
    monster = get_lib_loader().get_monster(SUMMONS[request.spell_id].stat_block_slug)
    # The registry test pins that every ``SUMMONS`` stat block loads with an AC.
    assert monster is not None
    assert monster.ac is not None
    ability = _construct_spellcasting_ability(caster, request.spell_id)
    spell_attack, modifier = spell_attack_magnitudes(caster, ability)
    roll_data = SummonRollData(level=request.slot_level, mod=modifier)
    ac = monster.ac + evaluate_summon_formula(request.bonuses.ac, roll_data)
    hp = monster.hp + evaluate_summon_formula(request.bonuses.hp, roll_data)
    magnitudes = summon_magnitudes(
        monster,
        request.match,
        spell_attack_bonus=spell_attack,
        proficiency_bonus=proficiency_bonus_of(caster),
        attack_damage_bonus=evaluate_summon_formula(request.bonuses.attack_damage, roll_data),
    )
    count = summon_attack_count(monster, roll_data)
    entity_id = _summon_id(live, caster.entity_id, monster.slug)
    index = _summon_insert_index(live, caster.entity_id)
    after = live.initiative[index - 1].entity_id
    _insert_into_roster(
        live,
        _summon_combatant(
            caster, monster, entity_id=entity_id, ac=ac, hp=hp, magnitudes=magnitudes
        ),
        index,
        zone_id=request.cell,
    )
    live.monster_slug_by_entity[entity_id] = monster.slug
    live.monster_action_uses_by_entity[entity_id] = _hydrate_monster_action_uses(monster)
    live.summons[entity_id] = _Summon(
        entity_id=entity_id,
        owner_id=caster.entity_id,
        spell_id=request.spell_id,
        stat_block_slug=monster.slug,
        slot_level=request.slot_level,
        anchor=_anchor_identity(request.spell_id, caster.entity_id),
        magnitudes=magnitudes,
        attacks_per_action=count if count is not None else multiattack_count(monster),
    )
    _emit(
        live,
        CombatantJoined(
            entity_id=entity_id,
            name=monster.name,
            stat_block_slug=monster.slug,
            origin_caster_id=caster.entity_id,
            spell_id=request.spell_id,
            initiative_count=caster.initiative,
            after_entity_id=after,
            zone_id=request.cell,
            hp_max=hp,
            ac=ac,
        ),
    )


def _run_uncommanded_summon_turn(live: _LiveCombat, current: Combatant) -> None:
    """A summon's turn with no command. SRD 5.2 Summon Dragon: "It obeys your
    verbal commands (no action required by you). If you don't issue any, it
    takes the Dodge action and uses its movement to avoid danger." A summon
    that cannot take the Action (Incapacitated, or its Action already spent on
    a command) passes instead. It moves nowhere and draws nothing."""
    actor_id = current.entity_id
    if current.action_available and not conditions_block_actions(_condition_names(current)):
        _emit(live, IntentSubmitted(actor_id=actor_id, intent_type="dodge"))
        _set_dodging(live, actor_id)
    else:
        _emit(live, IntentSubmitted(actor_id=actor_id, intent_type="pass"))
    _end_turn_and_advance(live, actor_id)


def _apply_summon_requests(
    live: _LiveCombat, caster: Combatant, actx: ActivityResolutionContext | None
) -> None:
    """Fold step 6: seat each creature this resolution summoned. Runs after the
    concentration anchor, so the creature records a live identity, and a
    same-spell recast's drop has already dismissed the old creature."""
    if actx is None:
        return
    for request in actx.summon_requests:
        _seat_summon(live, caster, request)


# ── C21 transformations (SRD 5.2 Wild Shape, Polymorph) ────────────────────


def _transform_of(live: _LiveCombat, entity_id: str) -> _Transform | None:
    return live.transforms.get(entity_id)


def _stat_block_fields(monster: Monster) -> dict[str, Any]:
    """The ``Combatant`` fields of a creature acting wholly from ``monster``'s
    stat block: its physical statistics (``_physical_stat_fields``) and its
    INT / WIS / CHA, Proficiency Bonus, proficiencies, spellcasting ability and
    legendary pools. A Polymorph form (SRD 5.2: "The target's game statistics
    are replaced by the stat block of the chosen Beast") and a summoned
    creature both take all of them."""
    scores = monster.ability_scores
    legendary_actions = _legendary_action_uses_max(monster)
    legendary_resistances = _legendary_resistance_max(monster)
    return _physical_stat_fields(monster) | {
        "intelligence": scores.int,
        "wisdom": scores.wis,
        "charisma": scores.cha,
        "proficiency_bonus_override": monster.proficiency_bonus,
        "save_proficiencies": [
            a for a in ABILITY_CODES if getattr(monster.saving_throws, a) is not None
        ],
        "skill_proficiencies": [k for k, v in monster.skills.model_dump().items() if v is not None],
        "skill_expertise": [],
        "spellcasting_ability": monster.spellcasting_ability,
        "legendary_actions_max": legendary_actions,
        "legendary_actions_remaining": legendary_actions,
        "legendary_resistances_max": legendary_resistances,
        "legendary_resistances_remaining": legendary_resistances,
    }


def _monster_senses(monster: Monster) -> CombatantSenses:
    """A stat block's special senses (SRD 5.2 §Senses: Blindsight, Darkvision,
    Tremorsense, Truesight), without its Passive Perception."""
    return CombatantSenses(
        darkvision=monster.senses.darkvision,
        blindsight=monster.senses.blindsight,
        tremorsense=monster.senses.tremorsense,
        truesight=monster.senses.truesight,
    )


def _physical_stat_fields(form: Monster) -> dict[str, Any]:
    """AC, STR / DEX / CON, Speed and movement modes, senses, damage and
    condition traits, trait mechanics, and a 5-ft reach (the corpus carries no
    melee reach) — the stat block every transformation swaps in."""
    scores = form.ability_scores
    return {
        "ac": form.ac,
        "strength": scores.str,
        "dexterity": scores.dex,
        "constitution": scores.con,
        "base_speed": form.movement.walk or 0,
        "movement_modes": CombatantMovementModes(
            climb=form.movement.climb,
            swim=form.movement.swim,
            fly=form.movement.fly,
            burrow=form.movement.burrow,
        ),
        "senses": _monster_senses(form),
        "melee_reach_ft": 5,
        "damage_resistances": list(form.damage_resistances),
        "damage_immunities": list(form.damage_immunities),
        "damage_vulnerabilities": list(form.damage_vulnerabilities),
        "condition_immunities": list(form.condition_immunities),
        "physical_resistances_nonmagical_only": False,
        "trait_mechanics": [a.mechanic for a in form.special_abilities if a.mechanic is not None],
    }


def _form_stat_fields(target: Combatant, form: Monster, source: TransformSource) -> dict[str, Any]:
    """The ``Combatant`` fields a transformation into ``form`` replaces, with
    the form's values.

    Both sources swap the physical stat block: AC, STR / DEX / CON, Speed and
    movement modes, senses, damage and condition traits, trait mechanics, and a
    5-ft reach (the corpus carries no melee reach). SRD 5.2 Polymorph: "The
    target's game statistics are replaced by the stat block of the chosen
    Beast, but the target retains its alignment, personality, creature type,
    Hit Points, and Hit Point Dice" — so it also takes the form's INT / WIS /
    CHA, Proficiency Bonus, proficiencies, spellcasting ability and legendary
    pools. SRD 5.2 Wild Shape: "you retain your creature type; Hit Points; Hit
    Point Dice; Intelligence, Wisdom, and Charisma scores; class features;
    languages; and feats. You also retain your skill and saving throw
    proficiencies and use your Proficiency Bonus for them, in addition to
    gaining the proficiencies of the creature." A druid's Proficiency Bonus is
    never below a CR 1 or lower Beast's, so the union already gives "the one in
    the stat block" whenever that is higher.
    """
    if source == "polymorph":
        return _stat_block_fields(form)
    saves = [a for a in ABILITY_CODES if getattr(form.saving_throws, a) is not None]
    skills = [k for k, v in form.skills.model_dump().items() if v is not None]
    return _physical_stat_fields(form) | {
        "save_proficiencies": [
            *target.save_proficiencies,
            *(a for a in saves if a not in target.save_proficiencies),
        ],
        "skill_proficiencies": [
            *target.skill_proficiencies,
            *(k for k in skills if k not in target.skill_proficiencies),
        ],
    }


def _apply_transform(
    live: _LiveCombat,
    target_id: str,
    form: Monster,
    *,
    source: TransformSource,
    effect: ActiveEffect,
    temp_hp: int,
) -> None:
    """Shape-shift ``target_id`` into ``form`` (which has an AC: the form gates
    check it), carried by ``effect``.

    An earlier transformation of the target ends first (Wild Shape used again;
    a second Polymorph). Then the effect lands, the replaced fields are stashed
    and swapped, a monster target acts from the form's actions, and the
    creature gains ``temp_hp`` Temporary Hit Points in its one bucket.
    Polymorph's grant vanishes when the spell ends ("These Temporary Hit Points
    vanish if any remain when the spell ends"), but only a bucket the grant
    raised is the grant's. The form's Multiattack sets the Attack action's
    count; Wild Shape keeps the creature's own Extra Attack when that is more,
    since it retains its class features.
    """
    _end_transform(live, target_id, "remove_ieffect")
    target = _find_combatant(live, target_id)
    if target is None:
        return
    _emit(live, EffectApplied(effect=effect))
    fields = _form_stat_fields(target, form, source)
    is_monster = target.entity_type != "Character"
    attacks = multiattack_count(form)
    live.transforms[target_id] = _Transform(
        entity_id=target_id,
        form_slug=form.slug,
        source=source,
        effect_id=effect.id,
        origin=effect.origin,
        stash={name: getattr(target, name) for name in fields},
        original_monster_slug=live.monster_slug_by_entity.get(target_id) if is_monster else None,
        original_action_uses=(
            live.monster_action_uses_by_entity.get(target_id) if is_monster else None
        ),
        form_proficiency_bonus=form.proficiency_bonus,
        attacks_per_action=(
            max(attacks, _own_attacks_per_action(target)) if source == "wild-shape" else attacks
        ),
        clears_temp_hp_on_end=(
            source == "polymorph" and temp_hp > live.tracked_temp_hp.get(target_id, 0)
        ),
    )
    _update_combatant(live, target_id, **fields)
    if is_monster:
        live.monster_slug_by_entity[target_id] = form.slug
        live.monster_action_uses_by_entity[target_id] = _hydrate_monster_action_uses(form)
    _clamp_movement_budget(live, target_id)
    _emit(live, TempHpApplied(target_id=target_id, amount=temp_hp))


def _end_transform(live: _LiveCombat, entity_id: str, reason: EffectExpiryReason) -> None:
    """End ``entity_id``'s transformation, if any, through its effect: a
    transformation its caster concentrates on (Polymorph) ends that
    concentration, the one path C13 cascades; any other (Wild Shape) expires
    its effect directly. Either way ``_revert_transform_on_expiry`` reverts it."""
    transform = live.transforms.get(entity_id)
    if transform is None:
        return
    identity = (entity_id, transform.effect_id, transform.origin)
    caster_id = transform.origin.split(":", 2)[-1]
    if identity in live.concentration_chain.get(caster_id, []):
        _drop_concentration(live, caster_id, reason=reason)
        return
    _emit(
        live,
        EffectExpired(
            effect_id=transform.effect_id,
            target_id=entity_id,
            origin=transform.origin,
            reason=reason,
        ),
    )


def _revert_transform_on_expiry(live: _LiveCombat, event: EffectExpired) -> None:
    """Revert the creature whose transformation effect just expired: restore
    every stashed field and the monster's own actions, re-clamp its movement,
    and — for Polymorph's own grant — empty its Temporary Hit Points ("These
    Temporary Hit Points vanish if any remain when the spell ends"). Wild
    Shape's Temporary Hit Points stay."""
    transform = live.transforms.get(event.target_id)
    if transform is None or (transform.effect_id, transform.origin) != (
        event.effect_id,
        event.origin,
    ):
        return
    del live.transforms[event.target_id]
    _update_combatant(live, event.target_id, **transform.stash)
    if transform.original_monster_slug is None:
        live.monster_slug_by_entity.pop(event.target_id, None)
    else:
        live.monster_slug_by_entity[event.target_id] = transform.original_monster_slug
    if transform.original_action_uses is None:
        live.monster_action_uses_by_entity.pop(event.target_id, None)
    else:
        live.monster_action_uses_by_entity[event.target_id] = transform.original_action_uses
    _clamp_movement_budget(live, event.target_id)
    if transform.clears_temp_hp_on_end:
        live.tracked_temp_hp[event.target_id] = 0
        _update_combatant(live, event.target_id, temp_hp=0)


def _validated_beast_form(form_id: str | None) -> Monster | None:
    """The corpus Beast ``form_id`` names when a shape-shift can take it (C21:
    Wild Shape and Polymorph turn a creature into "a Beast form"): a Beast
    stat block with an Armor Class that is not a summon stat block. ``None``
    for an unknown slug, a non-Beast or an unusable stat block."""
    form = get_lib_loader().get_monster(form_id) if form_id else None
    if (
        form is None
        or form.creature_type != "beast"
        or form.ac is None
        or uses_summon_roll_data(form)
    ):
        return None
    return form


def _is_wild_shaped(live: _LiveCombat, entity_id: str) -> bool:
    """``entity_id`` is in a Wild Shape form; a polymorphed creature has no
    form of its own to leave."""
    transform = _transform_of(live, entity_id)
    return transform is not None and transform.source == "wild-shape"


def _end_wild_shape(live: _LiveCombat, entity_id: str, reason: EffectExpiryReason) -> None:
    """End ``entity_id``'s Wild Shape form, if it is in one. SRD 5.2: "You stay
    in that form ... until you use Wild Shape again, have the Incapacitated
    condition, or die. You can also leave the form early as a Bonus Action."
    A Polymorph form is its spell's to end."""
    if _is_wild_shaped(live, entity_id):
        _end_transform(live, entity_id, reason)


def _apply_transform_requests(
    live: _LiveCombat, caster: Combatant, actx: ActivityResolutionContext | None
) -> None:
    """Fold step 1 (C21): shape-shift every creature this resolution's
    ``transform`` activity asked for — Wild Shape, into the form
    ``_wild_shape_failure`` validated. SRD 5.2: "When you assume a Wild Shape
    form, you gain a number of Temporary Hit Points equal to your Druid
    level." The form is not concentration; ``_end_wild_shape`` ends it."""
    for request in actx.transform_requests if actx is not None else ():
        form = _validated_beast_form(request.form_slug)
        if form is None:  # validated before anything was spent
            continue
        _apply_transform(
            live,
            request.target_id,
            form,
            source=request.source,
            effect=ActiveEffect(
                id=_WILD_SHAPE_EFFECT_ID,
                name="Wild Shape",
                origin=f"cast:{_WILD_SHAPE_FEATURE}:{request.target_id}",
                target_id=request.target_id,
                flags={TRANSFORM_FORM_FLAG: request.form_slug},
                source=actx.effect_source if actx is not None else None,
            ),
            temp_hp=_class_levels(caster).get("druid", 0),
        )


def _challenge_rating_of(live: _LiveCombat, entity_id: str) -> float | None:
    """The Challenge Rating a Polymorph form is measured against. SRD 5.2: "a
    Challenge Rating equal to or less than the target's (or the target's level
    if it doesn't have a Challenge Rating)" — a Character's level; a monster's
    template CR (its own, not its form's, while it is transformed); ``None``
    for a template-less creature, which is refused rather than guessed, and
    for a summoned creature, whose stat block reads "CR None" (the Draconic
    Spirit's dataset ``cr`` of 0 cannot say so)."""
    target = _find_combatant(live, entity_id)
    if target is None or entity_id in live.summons:
        return None
    if target.entity_type == "Character":
        return float(target.character_level)
    transform = _transform_of(live, entity_id)
    slug = (
        transform.original_monster_slug
        if transform is not None
        else live.monster_slug_by_entity.get(entity_id)
    )
    monster = get_lib_loader().get_monster(slug) if slug else None
    return monster.cr if monster is not None else None


def _apply_transform_riders(
    live: _LiveCombat,
    caster: Combatant,
    actx: ActivityResolutionContext | None,
    pre_event_count: int,
) -> None:
    """Fold step 2 (C21): a ``TRANSFORM_RIDERS`` spell's failed save
    shape-shifts its target into the form ``_polymorph_form_failure``
    accepted. SRD 5.2 Polymorph: "The target must succeed on a Wisdom saving
    throw or shape-shift into a Beast form for the duration" and "gains a
    number of Temporary Hit Points equal to the Hit Points of the Beast form".
    A target's FIRST ``SaveRolled`` in the resolution is the spell's own; a
    later one is a roll the damage triggered (the
    ``_apply_forced_movement_riders`` rule). The form rides the spell's
    concentration effect (id and origin by the spell-effect convention), so
    C13 governs it; a successful save applies nothing and the concentration
    anchor follows."""
    carrier = actx.conjuration if actx is not None else None
    rider = TRANSFORM_RIDERS.get(carrier.source_slug) if carrier is not None else None
    if carrier is None or rider is None:
        return
    form = _validated_beast_form(carrier.form_slug)
    if form is None:  # validated before the slot was spent
        return
    judged: set[str] = set()
    for event in live.event_log[pre_event_count:]:
        if not isinstance(event, SaveRolled) or event.target_id in judged:
            continue
        judged.add(event.target_id)
        if event.succeeded:
            continue
        _apply_transform(
            live,
            event.target_id,
            form,
            source=rider.source,
            effect=ActiveEffect(
                id=f"effect:{carrier.source_slug}",
                name=carrier.source_slug.title(),
                origin=f"cast:{carrier.source_slug}:{caster.entity_id}",
                target_id=event.target_id,
                flags={"concentration": True, TRANSFORM_FORM_FLAG: form.slug},
                source=actx.effect_source if actx is not None else None,
            ),
            temp_hp=form.hp,
        )


def _end_polymorph_on_depletion(live: _LiveCombat, target_id: str) -> None:
    """SRD 5.2 Polymorph: "The spell ends early on the target if it has no
    Temporary Hit Points left." The damage fold calls this after Temporary Hit
    Points absorb a hit and before it writes Hit Points, so the rest of that
    hit lands on the creature's own Hit Points. A Wild Shape form is kept: it
    does not end with its Temporary Hit Points."""
    transform = _transform_of(live, target_id)
    if (
        transform is not None
        and transform.source == "polymorph"
        and live.tracked_temp_hp.get(target_id, 0) == 0
    ):
        _end_transform(live, target_id, "temp_hp_depleted")


def _stat_block_magnitudes_of(live: _LiveCombat, current: Combatant) -> StatBlockMagnitudes | None:
    """A transformed actor's stat-block numbers: its current six scores (the
    form's physical ones; Wild Shape keeps its own INT / WIS / CHA) and the
    form's Proficiency Bonus, which its stat-block attacks use. A summon's are
    the ones fixed when it was seated, its summoner's to-hit and damage bonus
    included. ``None`` for any other creature."""
    transform = live.transforms.get(current.entity_id)
    if transform is None:
        summon = live.summons.get(current.entity_id)
        return summon.magnitudes if summon is not None else None
    return StatBlockMagnitudes(
        ability_scores=ability_scores_of(current),
        proficiency_bonus=transform.form_proficiency_bonus,
    )


def _own_attack_magnitudes_of(live: _LiveCombat, current: Combatant) -> StatBlockMagnitudes | None:
    """The numbers ``current``'s own stat-block actions roll with: a transformed
    creature's or a summon's (``_stat_block_magnitudes_of``), else a template
    monster's current six scores and its stat block's Proficiency Bonus. SRD 5.2
    prints an action's to-hit, damage modifier and save DC from those: the
    Tough's Mace is "+4 ... 1d6 + 2", the Adult Red Dragon's Fire Breath DC 21.
    A to-hit the host pinned (``EncounterMemberSpec.attack_bonus``) replaces the
    attacks' own and nothing else. ``None``, which keeps the uniform
    ``attack_bonus`` model, for a creature with no stat block and for one whose
    block prints its summoner's numbers (Draconic Spirit: "Bonus equals your
    spell attack modifier"), fought with no summoner."""
    magnitudes = _stat_block_magnitudes_of(live, current)
    if (
        magnitudes is not None
        or current.proficiency_bonus_override is None
        or live.monster_slug_by_entity.get(current.entity_id) in SUMMONED_STAT_BLOCKS
    ):
        return magnitudes
    return StatBlockMagnitudes(
        ability_scores=ability_scores_of(current),
        proficiency_bonus=current.proficiency_bonus_override,
        attack_bonus=current.attack_bonus,
    )


def _current_stat_block_slug(live: _LiveCombat, entity_id: str) -> str | None:
    """The stat block ``entity_id`` acts from: its form's while it is
    transformed (C21), else its monster template's; ``None`` with neither (a
    PC, a template-less foe)."""
    transform = _transform_of(live, entity_id)
    if transform is not None:
        return transform.form_slug
    return live.monster_slug_by_entity.get(entity_id)


def _stat_block_action(
    stat_block_slug: str | None, action_id: str | None
) -> tuple[Monster, MonsterAction] | None:
    """Stat block ``stat_block_slug`` and its action ``action_id``, or ``None``
    when either is missing."""
    if not stat_block_slug or not action_id:
        return None
    monster = get_lib_loader().get_monster(stat_block_slug)
    if monster is None:
        return None
    action = next((a for a in monster.actions if a.slug == action_id), None)
    return None if action is None else (monster, action)


def _stat_block_target_out_of_range(
    live: _LiveCombat, current: Combatant, target_id: str | None, activities: Sequence[Any]
) -> bool:
    """True iff ``target_id`` is beyond the stat-block attack's reach or range
    from ``current``, out of its line of sight or behind total cover — the
    monster path's reading of the action (``_monster_attack_range_ft``: an
    explicit ``ft`` range, else the attacker's melee reach). ``False`` with no
    target or an untracked position, as the weapon-reach gate does."""
    range_ft = _monster_attack_range_ft(activities, current.melee_reach_ft)
    attacker_zone = live.actor_zone.get(current.entity_id)
    target_zone = live.actor_zone.get(target_id) if target_id is not None else None
    if range_ft is None or attacker_zone is None or target_zone is None:
        return False
    return not _in_range_with_los(live.topology, attacker_zone, target_zone, range_ft)


def _raging_cast_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="no_spellcasting")`` for a cast or a readied spell
    while raging — SRD 5.2 Rage: "No Concentration or Spells. You can't
    maintain Concentration, and you can't cast spells." ``None`` otherwise."""
    if _rage_effect(live, current.entity_id) is None:
        return None
    if intent.intent_type == "cast_spell" or (intent.intent_type == "ready" and intent.spell_id):
        return CastFailed(
            actor_id=current.entity_id, spell_id=intent.spell_id or "", reason="no_spellcasting"
        )
    return None


def _shape_shifted_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """The refusal for what a shape-shifted creature cannot do, or ``None``.

    ``CastFailed(reason="no_spellcasting")`` for a cast or a readied spell —
    SRD 5.2 Wild Shape: "You can't cast spells, but shapeshifting doesn't
    break your Concentration"; Polymorph: "it can't speak or cast spells";
    Ready: "When you Ready a spell, you cast it as normal". A running
    concentration is untouched. ``AttackFailed(reason="action_unavailable")``
    for a weapon attack — Wild Shape: "Your ability to handle objects is
    determined by the form's limbs rather than your own"; Polymorph: "The
    target's gear melds into the new form"."""
    if current.entity_id not in live.transforms:
        return None
    if intent.intent_type == "cast_spell" or (intent.intent_type == "ready" and intent.spell_id):
        return CastFailed(
            actor_id=current.entity_id, spell_id=intent.spell_id or "", reason="no_spellcasting"
        )
    if intent.intent_type == "attack" and intent.weapon_id:
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="action_unavailable"
        )
    return None


@dataclass
class _ActionCost:
    """Action-economy classification for an intent: which budget it consumes
    and whether it is a reaction cast (which additionally emits
    ``ReactionTriggered``). ``cast_spell_for_timing`` is the timing-only spell
    fetch reused by the slot gate downstream."""

    is_bonus_action: bool
    is_reaction_cast: bool
    cast_spell_for_timing: Spell | None
    # A free ``special``-activation feature (``_FeatureInvocation.is_free_action``):
    # spends nothing and keeps the turn.
    is_free_action: bool = False


def _classify_action_cost(
    intent: PlayerIntent, feature_invocation: _FeatureInvocation | None
) -> _ActionCost:
    """SRD §Action Economy — classify an intent's action cost BEFORE emitting
    IntentSubmitted. Cast spells consult their asset's typed
    ``casting_time.unit``; a feature invocation reads its resolved cost; an
    item use reads its activities' ``activation.type``; all other intents
    are Actions."""
    cast_spell_for_timing = (
        get_lib_loader().get_spell(intent.spell_id)
        if intent.intent_type == "cast_spell" and intent.spell_id
        else None
    )
    casting_unit = (
        cast_spell_for_timing.casting_time.unit if cast_spell_for_timing is not None else None
    )
    is_bonus_action = casting_unit == CastingTimeUnit.BONUS
    # SRD §Action Economy — a class feature is a Bonus Action when its (single)
    # activity's ``activation.type`` is ``"bonus"`` (Rage, Second Wind). A bonus
    # action does NOT end the turn, so the actor may rage then swing on the same
    # turn — the very flow exercises. ``feature_invocation`` is already
    # resolved (gate + single-activity validation) above; read its cost here.
    if feature_invocation is not None and feature_invocation.is_bonus_action:
        is_bonus_action = True
    # SRD 5.2 §Bonus Actions — an item whose activity activates as a Bonus
    # Action (a Potion of Healing) costs the Bonus Action, not the Action.
    # Read off the very activities the use resolves (``_item_activities``).
    if intent.intent_type == "use_item" and intent.item_id:
        item = get_lib_loader().get_item(intent.item_id)
        item_activities = _item_activities(item, intent.activity_id) if item is not None else []
        if item_activities and all(a.activation.type == "bonus" for a in item_activities):
            is_bonus_action = True
    is_reaction_cast = casting_unit == CastingTimeUnit.REACTION
    return _ActionCost(
        is_bonus_action=is_bonus_action,
        is_reaction_cast=is_reaction_cast,
        cast_spell_for_timing=cast_spell_for_timing,
        is_free_action=feature_invocation is not None and feature_invocation.is_free_action,
    )


def _spell_out_of_range(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    cast_spell_for_timing: Spell | None,
) -> bool:
    """SRD §Spell Range — return ``True`` if this is a targeted cast one of whose
    targets, or the point it names, lies beyond the spell's metric range.
    ``self``/``special`` ranges carry no metric distance and never gate, and an
    area's is to its point of origin alone, the first creature named. A
    conjuration and a teleport check the space they name themselves
    (``_construct_cast_failure``, ``_summon_placement``, ``_teleport_failure``),
    and a construct placed so has no range to its target: SRD 5.2 Spiritual
    Weapon's force "appears within range", and its target need only be "within 5
    feet of the force". Nor has an area at a named point to the creatures in it."""
    spell = cast_spell_for_timing
    if intent.intent_type != "cast_spell" or spell is None:
        return False
    range_ft = _spell_reach_ft(spell, _current_actor(live))
    caster_zone = live.actor_zone.get(actor_id)
    if range_ft is None or caster_zone is None:
        return False
    plan = _area_plan(intent, cast_activities(spell, intent.activity_id))
    placed = intent.target_zone_id is not None and (
        spell.slug in CONSTRUCTS or (plan is not None and plan.placed_at_a_point)
    )
    aimed_at = [
        live.actor_zone[i] for i in ([] if placed else _named_ids(intent)) if i in live.actor_zone
    ]
    if plan is not None:
        aimed_at = aimed_at[:1]
    if spell.slug in LEAPS_FT and aimed_at:
        first, *others = aimed_at
        return not _in_range_with_los(live.topology, caster_zone, first, range_ft) or any(
            not _in_range_with_los(live.topology, first, zone, LEAPS_FT[spell.slug])
            for zone in others
        )
    if (
        intent.target_zone_id is not None
        and spell.slug not in CONJURATION_ALLOWLIST
        and spell.slug not in TELEPORT_SPELLS
    ):
        aimed_at.append(intent.target_zone_id)
    return any(
        not _in_range_with_los(live.topology, caster_zone, zone, range_ft) for zone in aimed_at
    )


def _spell_out_of_range_failure(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    cast_spell_for_timing: Spell | None,
) -> CombatEvent | None:
    """``CastFailed(reason="out_of_range")`` when ``intent`` is a spell-range-
    gated cast; ``None`` otherwise. One of the ``pre_resolution_gates``
    failure-builders consumed by ``submit_player_intent``."""
    if not _spell_out_of_range(live, actor_id, intent, cast_spell_for_timing):
        return None
    return CastFailed(actor_id=actor_id, spell_id=intent.spell_id or "", reason="out_of_range")


def _hellish_rebuke_target_invalid(current: Combatant, intent: PlayerIntent) -> bool:
    """SRD §Hellish Rebuke — return ``True`` if this is a Hellish Rebuke cast
    whose target is not the most-recent damager tracked on the caster."""
    return (
        intent.intent_type == "cast_spell"
        and intent.spell_id == "hellish-rebuke"
        and (current.last_damaged_by is None or intent.target_id != current.last_damaged_by)
    )


def _last_hits(live: _LiveCombat, actor_id: str) -> list[AttackRolled]:
    """The hits of the last attack ``actor_id`` made this turn, a Cleave's second one too."""
    rolled: list[AttackRolled] = []
    for event in reversed(live.event_log):
        if isinstance(event, TurnStarted) or (rolled and isinstance(event, IntentSubmitted)):
            break
        if isinstance(event, AttackRolled) and event.attacker_id == actor_id:
            rolled.append(event)
    return [event for event in rolled if event.is_hit]


def _goes_with(spell: Spell, hit: AttackRolled) -> bool:
    """Whether ``hit`` is one that ``spell`` follows (``spellcasting.follows_a_hit``)."""
    if hit.weapon_id is None:
        return False
    weapon = get_lib_loader().get_weapon(hit.weapon_id)
    ranged = weapon is not None and weapon.weapon_category.endswith("ranged")
    return not (ranged and follows_a_hit(spell) == "melee")


def _lacks_its_hit(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> bool:
    """Whether this is a spell that goes with a hit and its target was not just hit so
    by its caster."""
    spell = get_lib_loader().get_spell(intent.spell_id) if intent.spell_id else None
    if intent.intent_type != "cast_spell" or spell is None or follows_a_hit(spell) is None:
        return False
    return not any(
        _named_ids(intent) == [hit.target_id] and _goes_with(spell, hit)
        for hit in _last_hits(live, actor_id)
    )


def _spells_after_the_hit(live: _LiveCombat, actor_id: str) -> bool:
    """Whether ``actor_id`` has just hit somebody and can follow it with a spell such as
    Divine Smite, so that the attack doesn't end the turn: the Bonus Action is unspent,
    and the spell known and payable."""
    actor = _find_combatant(live, actor_id)
    hits = _last_hits(live, actor_id)
    if actor is None or not hits or not actor.bonus_action_available:
        return False
    if not actor.is_alive or conditions_block_actions(_condition_names(actor)):
        return False
    known = map(get_lib_loader().get_spell, live.spells_known_by_entity.get(actor_id, ()))
    return any(
        spell is not None
        and follows_a_hit(spell) is not None
        and any(_goes_with(spell, hit) for hit in hits)
        and any(_cast_payable(live, actor, spell, level) for level in range(spell.level, 10))
        for spell in known
    )


def _is_dying(live: _LiveCombat, entity_id: str | None) -> bool:
    """Whether somebody can be made Stable: a character with 0 Hit Points, neither dead
    nor Stable. A monster dies at 0 Hit Points."""
    target = _find_combatant(live, entity_id) if entity_id else None
    return (
        target is not None
        and target.entity_type == "Character"
        and target.is_alive
        and live.tracked_hp.get(target.entity_id, target.hp_current) <= 0
        and not DeathSaveState.from_dict(target.death_saves or {}).is_stable
    )


def _stabilizes(intent: PlayerIntent) -> bool:
    """SRD 5.2 Spare the Dying: "Choose a creature within range that has 0 Hit Points
    and isn't dead. The creature becomes Stable"; Healer's Kit: "you can expend one of
    its uses to stabilize an Unconscious creature that has 0 Hit Points"."""
    return (intent.intent_type == "cast_spell" and intent.spell_id == "spare-the-dying") or (
        intent.intent_type == "use_item" and intent.item_id == "healers-kit"
    )


def _stabilizing_failure(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed`` for a spell or kit that would make somebody Stable who isn't
    dying, or for a kit used on somebody out of reach."""
    if not _stabilizes(intent):
        return None
    reason: CastFailedReason = "target_invalid"
    if _is_dying(live, intent.target_id):
        if intent.intent_type == "cast_spell" or _within_5_ft(live, actor_id, intent.target_id):
            return None
        reason = "out_of_range"
    return CastFailed(actor_id=actor_id, spell_id=intent.spell_id or "", reason=reason)


def _cast_target_invalid_failure(
    live: _LiveCombat, current: Combatant, actor_id: str, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` for every pre-slot illegal
    cast target (Hellish Rebuke's fixed target, a smite without its hit, another
    creature for a spell that is on its caster only); ``None`` otherwise. An
    area's own refusals (an unaimed Cone/Line/Cube, exclusions) are
    ``_area_target_failure``'s, which covers every intent kind. One of the
    ``pre_resolution_gates`` failure-builders consumed by
    ``submit_player_intent``."""
    spell = get_lib_loader().get_spell(intent.spell_id) if intent.spell_id else None
    others = (
        intent.intent_type == "cast_spell"
        and spell is not None
        and only_on_its_caster(spell)
        and any(i != actor_id for i in _named_ids(intent))
    )
    if not (
        others
        or _hellish_rebuke_target_invalid(current, intent)
        or _lacks_its_hit(live, actor_id, intent)
    ):
        return None
    return CastFailed(actor_id=actor_id, spell_id=intent.spell_id or "", reason="target_invalid")


# SRD 5.2 Magic action: "When you take the Magic action, you cast a spell that
# has a casting time of an action or use a feature or magic item that requires
# a Magic action to be activated." The corpus does not mark which features or
# items need it, so every Action-costed cast, item use and feature use counts,
# except a feature activity that replaces an attack (``_economy_intent_type``).
# Of the resolved feature activities only Divine Spark costs an Action, and it
# is "a Magic action".
_MAGIC_ACTION_INTENTS: Final[frozenset[IntentType]] = frozenset(
    {"cast_spell", "use_item", "use_feature"}
)

# The Foundry trait key a damage resistance choice carries, as in the
# Dragonborn's "Damage Resistance" pool (``dr:fire``): the Draconic Ancestry.
_DAMAGE_RESISTANCE_TRAIT: Final = "dr:"

# SRD 5.2 Breath Weapon: "When you take the Attack action on your turn, you can
# replace one of your attacks with an exhalation". The exhalation is one swing
# of the Attack action: it starts that action if none is under way, and an
# Extra Attack swing remains after it. One per Attack action
# (``_second_exhalation_failure``); Action Surge's extra action is another
# Attack action, which may hold one more.
_ATTACK_REPLACING_ACTIVITIES: Final[frozenset[tuple[str, str]]] = frozenset(
    {("breath-weapon", "dxCRYmNSSGp6L2yh"), ("breath-weapon", "iyK44COq6gbdbkc2")}
)


_UNARMED_OPTIONS: Final[frozenset[IntentType]] = frozenset({"grapple", "shove"})


def _economy_intent_type(intent: PlayerIntent) -> IntentType:
    """The intent kind the action economy charges: ``attack`` for a feature
    activity that replaces one attack of the Attack action
    (``_ATTACK_REPLACING_ACTIVITIES``) and for the two options of an Unarmed Strike
    besides damage, the intent's own kind otherwise."""
    if (
        intent.intent_type in _UNARMED_OPTIONS
        or (intent.feature_id, intent.activity_id) in _ATTACK_REPLACING_ACTIVITIES
    ):
        return "attack"
    return intent.intent_type


def _extra_action_funds(c: Combatant, intent_type: IntentType) -> bool:
    """True when an Action Surge extra action can pay for ``intent_type`` —
    SRD 5.2: "you can take one additional action, except the Magic action".
    ``pass`` needs no action."""
    return (
        c.extra_actions_remaining > 0
        and intent_type != "pass"
        and intent_type not in _MAGIC_ACTION_INTENTS
    )


def _action_payment(c: Combatant, intent_type: IntentType) -> dict[str, Any]:
    """The initiative-slot update that pays one Action for ``intent_type``: the
    base Action while unspent, then an Action Surge extra action; empty when
    neither can pay (``pass`` once its Action is gone)."""
    if c.action_available:
        return {"action_available": False}
    if _extra_action_funds(c, intent_type):
        return {"extra_actions_remaining": c.extra_actions_remaining - 1}
    return {}


def _consume_action_budget(
    live: _LiveCombat, actor_id: str, cost: _ActionCost, intent_type: IntentType
) -> Combatant:
    """Consume the classified action-economy budget on ``actor_id``'s
    initiative slot and return the refreshed current actor. ``current`` is a
    stale snapshot; mutate via slot model_copy so subsequent reads see the
    updated state. An Action is paid by ``_action_payment`` (the base Action,
    else an Action Surge extra action); a free ``special`` activation pays nothing."""
    if cost.is_free_action:
        return _current_actor(live)
    for idx, c in enumerate(live.initiative):
        if c.entity_id == actor_id:
            if cost.is_bonus_action:
                update: dict[str, Any] = {"bonus_action_available": False}
            elif cost.is_reaction_cast:
                update = {"reaction_available": False}
            else:
                update = _action_payment(c, intent_type)
            live.initiative[idx] = c.model_copy(update=update)
            break
    return _current_actor(live)


def _action_economy_gate_failure(
    current: Combatant,
    intent: PlayerIntent,
    *,
    is_bonus_action: bool,
    is_reaction_cast: bool,
) -> CombatEvent | None:
    """The action-economy budget gate for ``submit_player_intent``: returns
    the rejection event to emit (turn-keeping), or ``None`` when the intent
    may proceed to budget consumption. Raises ``IntentRejectedError`` for
    the cases with no typed event surface today: a non-cast, non-attack
    Action-costed intent with no Action left, and the FIRST swing of an
    Attack action with no Action left (this restores the pre-C14
    hard Action gate so a turn-keeping Action intent, e.g. Dash or
    Disengage, cannot be chained into a free attack sequence).

    ``attack`` gets its own branch (SRD §Extra Attack): an exhausted
    ``attacks_remaining`` is always a turn-KEEPING ``AttackFailed`` —
    unlike every other Action-costed intent, a later same-Action swing
    owes no further Action spend, so its rejection must not look like a
    fresh "no Action" failure. But the FIRST swing (``attack_action_engaged``
    False) still owes the Action itself, exactly like every other
    Action-costed intent.

    ``"pass"`` is exempt from every branch below —
    it was never an Action ("I'm done" needs no budget) and it must ALWAYS
    be accepted and end the turn. Without this exemption, every turn-
    keeping intent (attack/move/cast_spell/drop_concentration/dash/...)
    that leaves ``action_available`` False with nothing left to spend it on
    (e.g. after a multi-attack actor's swings, or after a plain Dash) has
    no way to end the turn: the generic ``not current.action_available``
    branch below would hard-reject ``pass`` itself, deadlocking the turn.

    SRD 5.2 Action Surge (C20): with the base Action spent, an unspent extra
    action admits any Action-costed intent but a Magic action, and an attack
    whose Attack action's swings are spent takes another Attack action on it
    (``_consume_attack_budget``).
    """
    if intent.intent_type == "pass":
        return None
    if is_bonus_action:
        if not current.bonus_action_available:
            return CastFailed(
                actor_id=current.entity_id,
                spell_id=intent.spell_id or "",
                reason="no_action_economy",
            )
        return None
    if is_reaction_cast:
        if not current.reaction_available:
            return CastFailed(
                actor_id=current.entity_id,
                spell_id=intent.spell_id or "",
                reason="no_action_economy",
            )
        return None
    intent_type = _economy_intent_type(intent)
    extra_action = _extra_action_funds(current, intent_type)
    if intent_type == "attack":
        if current.attacks_remaining <= 0 and not extra_action:
            if intent.intent_type == "use_feature":
                return CastFailed(
                    actor_id=current.entity_id, spell_id="", reason="no_action_economy"
                )
            if intent.intent_type in _UNARMED_OPTIONS:
                raise IntentRejectedError(
                    "no_action_economy",
                    f"actor_id={current.entity_id!r} has no attack remaining this turn",
                )
            return AttackFailed(
                actor_id=current.entity_id,
                target_id=intent.target_id,
                reason="no_action_economy",
            )
        # SRD §Action Economy — the FIRST swing of the Attack action still
        # owes the hard Action requirement (a turn-keeping
        # Action intent — Dash, Disengage — must not let a same-turn attack
        # sequence resolve for free). Subsequent swings this Action
        # (``attack_action_engaged`` True) skip this: the Action was
        # already paid for, or soft-consumed, by the first swing.
        if not current.attack_action_engaged and not current.action_available and not extra_action:
            if intent.intent_type == "use_feature":
                return CastFailed(
                    actor_id=current.entity_id, spell_id="", reason="no_action_economy"
                )
            raise IntentRejectedError(
                "no_action_economy",
                f"actor_id={current.entity_id!r} has no Action remaining this turn",
            )
        return None
    if not current.action_available and not extra_action:
        if intent.intent_type == "cast_spell":
            return CastFailed(
                actor_id=current.entity_id,
                spell_id=intent.spell_id or "",
                reason="no_action_economy",
            )
        raise IntentRejectedError(
            "no_action_economy",
            f"actor_id={current.entity_id!r} has no Action remaining this turn",
        )
    return None


def _second_exhalation_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="no_action_economy")`` for a Breath Weapon
    exhalation in an Attack action that already holds one: SRD 5.2, "you can
    replace one of your attacks with an exhalation". An exhalation that starts
    a new Attack action (none under way, or its attacks spent and an Action
    Surge extra action left) passes. ``None`` otherwise."""
    if (intent.feature_id, intent.activity_id) not in _ATTACK_REPLACING_ACTIVITIES:
        return None
    same_action = current.attack_action_engaged and current.attacks_remaining > 0
    if same_action and current.entity_id in live.exhalations:
        return CastFailed(actor_id=current.entity_id, spell_id="", reason="no_action_economy")
    return None


def _consume_attack_budget(live: _LiveCombat, actor_id: str, current: Combatant) -> Combatant:
    """SRD §Extra Attack — soft-consume the Action for a main-hand attack:
    the Action is spent only on the FIRST swing of a multi-attack
    sequence (``attack_action_engaged`` False); a later swing this Action
    never re-pays it, and never rejects even if the Action was somehow
    already gone. Every resolved swing decrements ``attacks_remaining`` by
    one and sets ``attack_action_engaged`` True. SRD 5.2 Action Surge: once
    this Attack action's swings are spent, the next attack takes another
    Attack action on an extra action, with fresh swings. The first swing
    takes the Action's count as it stands (C21: a form adopted earlier this
    turn)."""
    for idx, c in enumerate(live.initiative):
        if c.entity_id == actor_id:
            if not c.attack_action_engaged or c.attacks_remaining <= 0:
                # A new Attack action: it holds no exhalation yet.
                live.exhalations.discard(actor_id)
            if not c.attack_action_engaged:
                update: dict[str, Any] = {
                    **_action_payment(c, "attack"),
                    "attack_action_engaged": True,
                    # The count is read as the Action is taken: a form adopted
                    # earlier this turn (Wild Shape is a Bonus Action) swings
                    # with the form's count.
                    "attacks_remaining": _attacks_per_action(live, c) - 1,
                }
            elif c.attacks_remaining > 0:
                update = {"attacks_remaining": c.attacks_remaining - 1}
            else:
                update = {
                    **_action_payment(c, "attack"),
                    "attacks_remaining": _attacks_per_action(live, c) - 1,
                }
            live.initiative[idx] = c.model_copy(update=update)
            break
    return _current_actor(live)


def _is_nick_weapon(weapon: Weapon | None) -> bool:
    """SRD 5.2 Nick: the Light property's extra attack made with ``weapon`` is
    part of the Attack action, not a Bonus Action."""
    return weapon is not None and weapon.mastery == "nick"


def _is_different_light_weapon(current: Combatant, weapon: Weapon) -> bool:
    """SRD 5.2 Light property: "That extra attack must be made with a
    different Light weapon" — True when ``weapon`` can be another weapon than
    the one ``current`` made its Light main-hand swing with. An intent names a
    kind of weapon (its slug), not a copy of it: another slug is always another
    weapon, and the same slug is one only when ``current.equipment`` holds a
    second copy. A creature with no equipment listed has no second copy."""
    if weapon.slug != current.light_weapon_swing_slug:
        return True
    return current.equipment.count(weapon.slug) >= 2


def _is_offhand_attack_swing(
    current: Combatant, intent: PlayerIntent, weapon: Weapon | None
) -> bool:
    """SRD 5.2 §Two-Weapon Fighting — True when THIS attack intent is the
    off-hand Bonus Action swing that follows a Light main-hand weapon
    attack this same turn: the actor has already engaged its Attack action,
    swung a Light weapon (``light_weapon_swing_slug``), the off-hand swing
    hasn't already fired, the Bonus Action is still available, the weapon
    now being swung is Light, and it is a different weapon than the
    main-hand swing's (``_is_different_light_weapon``: another kind of
    weapon, or a second copy of the same kind). ``weapon``
    is the intent's resolved ``Weapon`` (``None`` for a missing/non-weapon
    slug -> never Light -> never off-hand).

    MAIN-ACTION SWINGS TAKE PRIORITY: an
    Extra-Attack actor with budget left (``attacks_remaining > 0``) swinging
    a second, different Light weapon is still an ordinary Attack-action
    swing, not an automatic off-hand Bonus Action — the SRD off-hand option
    is something the wielder chooses to spend a Bonus Action on, it does
    not preempt remaining Attack-action swings. So the off-hand
    classification additionally requires EITHER the Attack-action budget is
    already exhausted (``attacks_remaining <= 0``, the common case: a
    1-attack actor, or an Extra-Attack actor who has used up its swings) OR
    the host explicitly asked for the Bonus Action swing now
    (``intent.use_bonus_action``, e.g. interleaving the off-hand attack
    before a multiattack sequence is finished).

    SRD 5.2 §Weapon Mastery — Nick: *"When
    you make the extra attack of the Light property, you can make it as
    part of the Attack action instead of as a Bonus Action."* A Nick
    off-hand weapon therefore does NOT require ``bonus_action_available``;
    the different-Light-weapon gate and the ``offhand_attack_spent``
    once-per-turn cap still apply unchanged."""
    if weapon is None or WeaponProperty.LIGHT not in weapon.properties:
        return False
    window_open = _twf_window_open(current) or (
        _is_nick_weapon(weapon) and _offhand_window_open(current)
    )
    return (
        intent.intent_type == "attack"
        and current.attack_action_engaged
        and window_open
        and _is_different_light_weapon(current, weapon)
        and (current.attacks_remaining <= 0 or intent.use_bonus_action)
    )


def _consume_offhand_attack_budget(
    live: _LiveCombat, actor_id: str, current: Combatant, weapon: Weapon | None
) -> Combatant:
    """SRD 5.2 §Two-Weapon Fighting — the off-hand swing spends the Bonus
    Action, NOT the per-Action attack budget: ``attacks_remaining`` is left
    untouched (the main-hand swing already decremented it) and
    ``attack_action_engaged`` stays as-is. Marks ``offhand_attack_spent``
    so ``_twf_window_open`` closes and a second off-hand swing this turn
    is rejected.

    SRD 5.2 §Weapon Mastery — Nick: *"When you make the extra
    attack of the Light property, you can make it as part of the Attack
    action instead of as a Bonus Action. You can make this extra attack only
    once per turn."* When the OFF-HAND ``weapon`` (the one making the extra
    attack) carries ``nick``, the Bonus Action is left UNSPENT — the swing is
    part of the Attack action. Everything else is unchanged: the
    different-Light-weapon gate and ``bonus_action_available`` pre-condition
    in ``_is_offhand_attack_swing``, the ``offhand_attack_spent``
    once-per-turn cap (the SRD's own "only once per turn"), and the
    positive-ability-mod suppression on the swing's damage."""
    update: dict[str, bool] = {"offhand_attack_spent": True}
    if not _is_nick_weapon(weapon):
        update["bonus_action_available"] = False
    for idx, c in enumerate(live.initiative):
        if c.entity_id == actor_id:
            live.initiative[idx] = c.model_copy(update=update)
            break
    return _current_actor(live)


# What pays for an ``attack`` intent's swing: the Attack action, or one of SRD
# 5.2's swings outside it — the Light property's extra attack, a Flurry of
# Blows strike, Martial Arts' Bonus Unarmed Strike, a construct's repeat
# (Spiritual Weapon: "As a Bonus Action on your later turns").
AttackFunding = Literal[
    "action", "light_offhand", "flurry", "martial_arts_bonus", "construct_bonus"
]

_UNARMED_STRIKE: Final = "unarmed-strike"
# Monk's Focus: the Flurry of Blows activity (Foundry id), and the Monk 10
# feature that adds a third strike to it.
_FLURRY_OF_BLOWS: Final = ("monks-focus", "2ghJTBhilLrFn9xT")
_HEIGHTENED_FOCUS: Final = "heightened-focus"

# SRD 5.2 Font of Magic, as (feature, activity id): "Creating Spell Slots. As a
# Bonus Action, you can transform unexpended Sorcery Points into one spell
# slot" and "Converting Spell Slots to Sorcery Points. You can expend a spell
# slot to gain a number of Sorcery Points equal to the slot's level (no action
# required)."
_FONT_OF_MAGIC: Final = "font-of-magic"
_FONT_OF_MAGIC_CREATE: Final = (_FONT_OF_MAGIC, "rYDgagyWjp6f3jtO")
_FONT_OF_MAGIC_CONVERT: Final = (_FONT_OF_MAGIC, "qAphJay1yKd7VWxH")
# The Creating Spell Slots table: slot level -> (Sorcery Point cost, minimum
# Sorcerer level). "You can create a spell slot no higher than level 5."
_FONT_OF_MAGIC_SLOTS: Final[Mapping[int, tuple[int, int]]] = {
    1: (2, 2),
    2: (3, 3),
    3: (5, 5),
    4: (6, 7),
    5: (7, 9),
}
# SRD 5.2 Lay on Hands: "You can also expend 5 Hit Points from the pool of
# healing power to remove the Poisoned condition from the creature".
_LAY_ON_HANDS_REMOVE_POISON: Final = ("lay-on-hands", "K6UeXQwTyDHWvis8")


def _font_of_magic_slot_cost(caster: Combatant, slot_level: int | None) -> int | None:
    """Sorcery Points a slot of ``slot_level`` costs ``caster``, or ``None``
    when the Creating Spell Slots table lacks the level or ``caster``'s
    Sorcerer level is below its minimum."""
    cost, min_level = _FONT_OF_MAGIC_SLOTS.get(slot_level or 0, (0, 0))
    if not cost or _class_levels(caster).get("sorcerer", 0) < min_level:
        return None
    return cost


def _feature_activity_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """A feature activity's own refusal, before anything is spent: a Font of
    Magic slot level the Creating Spell Slots table or the Sorcerer level does
    not allow, a slot to convert that the sorcerer lacks or a conversion with no
    Sorcery Point to regain, and a Lay on Hands Remove Poison on a creature that
    is not Poisoned. ``None`` otherwise."""
    selected = (intent.feature_id, intent.activity_id)
    reason: CastFailedReason | None = None
    if selected == _FONT_OF_MAGIC_CREATE:
        if _font_of_magic_slot_cost(current, intent.slot_level) is None:
            reason = "invalid_slot_level"
    elif selected == _FONT_OF_MAGIC_CONVERT:
        if intent.slot_level is None or not _slot_available(
            live, current.entity_id, intent.slot_level
        ):
            reason = "no_slot"
        elif _feature_use_spent(live, current.entity_id, _FONT_OF_MAGIC) == 0:
            reason = "nothing_to_regain"
    elif selected == _LAY_ON_HANDS_REMOVE_POISON:
        # ``_feature_target_failure`` already refused a missing or dead target.
        target = _find_combatant(live, intent.target_id) if intent.target_id else None
        if target is not None and "poisoned" not in _condition_names(target):
            reason = "target_invalid"
    if reason is None:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id="", reason=reason)


# SRD 5.2 Lay on Hands: "you can touch a creature". Its corpus activities give
# a Self range with a creature target, so the touch is read from the feature.
_TOUCH_FEATURES: Final[frozenset[str]] = frozenset({"lay-on-hands"})

# The resolved feature activities that act on one creature the intent names,
# mapped to whether that creature may be the user. SRD 5.2 Divine Spark: "you
# point your Holy Symbol at another creature"; Bardic Inspiration: "you can
# inspire another creature"; Lay on Hands: "you can touch a creature (which
# could be yourself)". Flurry of Blows names its creatures with each strike.
_CREATURE_TARGET_ACTIVITIES: Final[Mapping[tuple[str, str], bool]] = {
    ("bardic-inspiration", "dnd5eactivity000"): False,
    ("channel-divinity-cleric", "UdbUwbvrWwgDuNy9"): False,
    ("channel-divinity-cleric", "OY9UrTXvlRL0JUoI"): False,
    ("lay-on-hands", "gXZh9aGHcywV9huC"): True,
    _LAY_ON_HANDS_REMOVE_POISON: True,
}
# SRD 5.2 Bardic Inspiration: "another creature within 60 feet of yourself who
# can see or hear you": a creature that hears the bard needs no line of sight.
_HEARD_FEATURES: Final[frozenset[str]] = frozenset({_BARDIC_INSPIRATION})


def _offered_damage_types(activity: Any) -> tuple[str, ...]:
    """The types a feature activity's damage offers a choice between (Divine
    Spark's Necrotic or Radiant, Breath Weapon's five); empty when it deals one
    type or none."""
    damage = getattr(activity, "damage", None)
    for part in getattr(damage, "parts", None) or ():
        if len(part.types) > 1:
            return tuple(part.types)
    return ()


def _feature_damage_type(
    current: Combatant, intent: PlayerIntent, feature_invocation: _FeatureInvocation | None
) -> str | None | Literal[False]:
    """The damage type a feature activity deals when its damage offers a choice:
    the Draconic Ancestry in ``current.chosen_traits`` for Breath Weapon ("the
    type determined by your Draconic Ancestry trait"), else
    ``intent.damage_type``; ``None`` for the data's first type. ``False`` when
    the intent names a type the activity does not offer or one other than the
    ancestry."""
    if feature_invocation is None:
        return None
    offered = _offered_damage_types(feature_invocation.activities[0])
    if not offered:
        return None if intent.damage_type is None else False
    ancestry = None
    if (intent.feature_id, intent.activity_id) in _ATTACK_REPLACING_ACTIVITIES:
        ancestry = next(
            (t for t in offered if f"{_DAMAGE_RESISTANCE_TRAIT}{t}" in current.chosen_traits),
            None,
        )
    if intent.damage_type is not None and (
        intent.damage_type not in offered or ancestry not in (None, intent.damage_type)
    ):
        return False
    return ancestry or intent.damage_type


def _feature_damage_type_choices(
    current: Combatant, intent: PlayerIntent, feature_invocation: _FeatureInvocation | None
) -> dict[str, str]:
    """``ActivityResolutionContext.damage_type_choices`` for a feature activity:
    its id to ``_feature_damage_type``'s type; empty otherwise."""
    chosen = _feature_damage_type(current, intent, feature_invocation)
    if feature_invocation is None or not isinstance(chosen, str):
        return {}
    return {feature_invocation.activities[0].id: chosen}


# Feature heals with a floor in their SRD 5.2 text, as (feature, activity id)
# -> the fewest Hit Points regained. Wholeness of Body: "(minimum of 1 Hit
# Point regained)".
_FEATURE_HEALING_MINIMUMS: Final[Mapping[tuple[str, str], int]] = {
    ("wholeness-of-body", "CoatPmjognJHbfZ6"): 1,
}


def _feature_healing_minimums(
    intent: PlayerIntent, feature_invocation: _FeatureInvocation | None
) -> dict[str, int]:
    """``ActivityResolutionContext.healing_minimums`` for a feature activity
    with a floor in ``_FEATURE_HEALING_MINIMUMS``; empty otherwise."""
    if feature_invocation is None or intent.feature_id is None:
        return {}
    activity_id = feature_invocation.activities[0].id
    minimum = _FEATURE_HEALING_MINIMUMS.get((intent.feature_id, activity_id))
    return {} if minimum is None else {activity_id: minimum}


def _feature_damage_type_failure(
    current: Combatant, intent: PlayerIntent, feature_invocation: _FeatureInvocation | None
) -> CombatEvent | None:
    """``CastFailed(reason="invalid_damage_type")`` when ``intent.damage_type``
    is not a type the feature activity offers, or not the user's Draconic
    Ancestry for Breath Weapon. ``None`` otherwise."""
    if _feature_damage_type(current, intent, feature_invocation) is not False:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id="", reason="invalid_damage_type")


def _feature_target_failure(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` when a resolved feature activity
    that acts on one named creature (``_CREATURE_TARGET_ACTIVITIES``) names
    none, one not in this combat, a dead one, or its user where the SRD says
    "another creature". ``None`` otherwise."""
    if feature_invocation is None or intent.feature_id is None:
        return None
    allows_self = _CREATURE_TARGET_ACTIVITIES.get(
        (intent.feature_id, feature_invocation.activities[0].id)
    )
    if allows_self is None:
        return None
    target_id = intent.target_id
    if (
        target_id is None
        or _find_combatant(live, target_id) is None
        or target_id in live.dead_ids
        or (target_id == actor_id and not allows_self)
    ):
        return CastFailed(actor_id=actor_id, spell_id="", reason="target_invalid")
    return None


def _feature_out_of_range_failure(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
) -> CombatEvent | None:
    """``CastFailed(reason="out_of_range")`` when a feature activity's named
    target, another creature, lies beyond the activity's range: its feet, or 5
    feet for Touch (SRD 5.2 Lay on Hands: "you can touch a creature"; Divine
    Spark: "another creature you can see within 30 feet of yourself"), in line
    of sight, except for a creature that need only hear the user
    (``_HEARD_FEATURES``). Self and area activities carry no such range.
    ``None`` otherwise."""
    if feature_invocation is None or intent.target_id is None or intent.target_id == actor_id:
        return None
    activity_range = feature_invocation.activities[0].range
    if activity_range.units == "touch" or intent.feature_id in _TOUCH_FEATURES:
        range_ft = 5
    elif activity_range.units == "ft" and _literal_int(activity_range.value or "") is not None:
        range_ft = int(activity_range.value or 0)
    else:
        return None
    origin = live.actor_zone.get(actor_id)
    target = live.actor_zone.get(intent.target_id)
    if origin is None or target is None:
        return None
    if intent.feature_id in _HEARD_FEATURES:
        if live.topology.within_range(origin, target, range_ft):
            return None
    elif _in_range_with_los(live.topology, origin, target, range_ft):
        return None
    return CastFailed(actor_id=actor_id, spell_id="", reason="out_of_range")


def _apply_feature_resources(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> None:
    """Commit what a feature activity does to slots, pools and conditions,
    which no activity kind resolves; a no-op for every other intent.

    * Font of Magic: a created slot joins the Spellcasting pool (its points were
      the invocation's ``use_cost``); a converted slot is expended, and its
      level in Sorcery Points is regained, no more than were expended.
    * Lay on Hands, Remove Poison: the target's Poisoned condition ends.
    """
    actor_id = current.entity_id
    selected = (intent.feature_id, intent.activity_id)
    if selected == _FONT_OF_MAGIC_CREATE and intent.slot_level is not None:
        pool = live.spell_slots_by_entity.setdefault(actor_id, {})
        pool[intent.slot_level] = int(pool.get(intent.slot_level, 0)) + 1
    elif selected == _FONT_OF_MAGIC_CONVERT and intent.slot_level is not None:
        _take_spell_slot(live, actor_id, intent.slot_level)
        spent = _feature_use_spent(live, actor_id, _FONT_OF_MAGIC)
        _increment_feature_use(live, actor_id, _FONT_OF_MAGIC, -min(spent, intent.slot_level))
    elif selected == _LAY_ON_HANDS_REMOVE_POISON and intent.target_id:
        _remove_condition(live, intent.target_id, "poisoned")


def _remove_condition(live: _LiveCombat, target_id: str, condition: ConditionType) -> None:
    """End ``condition`` on ``target_id``, and unlink it from any effect that
    imposed it, so that effect's later end does not remove it again."""
    _emit(live, ConditionRemoved(target_id=target_id, condition=condition))
    for identity, conditions in live.conditions_by_effect.items():
        if identity[0] == target_id and condition in conditions:
            live.conditions_by_effect[identity] = [c for c in conditions if c != condition]


def _update_combatant(live: _LiveCombat, entity_id: str, **fields: Any) -> None:
    """Write ``fields`` onto ``entity_id``'s initiative slot (``model_copy``), so
    later reads of ``live.initiative`` see them."""
    for idx, c in enumerate(live.initiative):
        if c.entity_id == entity_id:
            live.initiative[idx] = c.model_copy(update=fields)
            return


def _classify_attack_funding(
    current: Combatant,
    intent: PlayerIntent,
    weapon: Weapon | None,
    *,
    repeats_construct: bool = False,
) -> AttackFunding:
    """What pays for this ``attack`` intent's swing (``"action"`` for any other
    intent), in priority order:

    * ``"construct_bonus"`` — an attack repeating a live construct its actor
      owns (``repeats_construct``, from ``_repeated_construct``; the Bonus
      Action; ``_construct_attack_failure`` validates the repeat);
    * ``"light_offhand"`` — the Light property's extra attack with a different
      Light weapon (``_is_offhand_attack_swing``: the Bonus Action, or nothing
      with Nick);
    * ``"flurry"`` — an Unarmed Strike while a committed Flurry of Blows still
      owes strikes ("You can expend 1 Focus Point to make two Unarmed Strikes as
      a Bonus Action": the Focus Point and the Bonus Action already paid);
    * ``"martial_arts_bonus"`` — an Unarmed Strike with ``use_bonus_action`` by
      an attacker whose Martial Arts is active ("Bonus Unarmed Strike. You can
      make an Unarmed Strike as a Bonus Action.");
    * ``"action"`` — the Attack action.
    """
    if repeats_construct:
        return "construct_bonus"
    if _is_offhand_attack_swing(current, intent, weapon):
        return "light_offhand"
    if intent.intent_type != "attack" or intent.weapon_id != _UNARMED_STRIKE:
        return "action"
    if current.flurry_strikes_remaining > 0:
        return "flurry"
    if intent.use_bonus_action and _martial_arts_active(current):
        return "martial_arts_bonus"
    return "action"


def _intent_economy_failure(
    current: Combatant, intent: PlayerIntent, cost: _ActionCost, funding: AttackFunding
) -> CombatEvent | None:
    """The action-economy gate for ``intent`` paid as ``funding``: the
    turn-keeping rejection to emit, or ``None``. The Light extra attack and a
    Flurry strike were admitted by ``_classify_attack_funding``; the Bonus
    Unarmed Strike and a construct's repeat need the Bonus Action; every
    other intent goes through ``_action_economy_gate_failure`` (which may
    raise)."""
    if funding in ("martial_arts_bonus", "construct_bonus") and not current.bonus_action_available:
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="no_action_economy"
        )
    if cost.is_free_action or funding != "action":
        return None
    return _action_economy_gate_failure(
        current,
        intent,
        is_bonus_action=cost.is_bonus_action,
        is_reaction_cast=cost.is_reaction_cast,
    )


def _consume_intent_budget(
    live: _LiveCombat,
    actor_id: str,
    current: Combatant,
    intent: PlayerIntent,
    cost: _ActionCost,
    funding: AttackFunding,
    weapon: Weapon | None,
) -> Combatant:
    """Spend what pays for ``intent`` and return the refreshed current actor
    (``current`` is a stale snapshot). A non-attack intent spends its classified
    Action / Bonus Action / Reaction; an attack, or a feature activity that
    replaces one (``_economy_intent_type``), spends what ``funding`` names:
    the Attack action's soft-consume, the Light extra attack's Bonus Action
    (none with Nick), one owed Flurry strike, or the Bonus Action."""
    if _economy_intent_type(intent) != "attack":
        return _consume_action_budget(live, actor_id, cost, intent.intent_type)
    if funding == "action":
        refreshed = _consume_attack_budget(live, actor_id, current)
        if (intent.feature_id, intent.activity_id) in _ATTACK_REPLACING_ACTIVITIES:
            live.exhalations.add(actor_id)
        return refreshed
    if funding == "light_offhand":
        return _consume_offhand_attack_budget(live, actor_id, current, weapon)
    if funding == "flurry":
        _update_combatant(
            live, actor_id, flurry_strikes_remaining=current.flurry_strikes_remaining - 1
        )
    else:
        _update_combatant(live, actor_id, bonus_action_available=False)
    return _current_actor(live)


def _grant_flurry_strikes(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """SRD 5.2 Monk's Focus: "Flurry of Blows. You can expend 1 Focus Point to
    make two Unarmed Strikes as a Bonus Action." Heightened Focus: "make three
    Unarmed Strikes with it instead of two." Called once the invocation is
    committed; the owed strikes are this turn's next Unarmed Strike attacks
    (``_classify_attack_funding``) and lapse at the monk's next turn start."""
    if (intent.feature_id, intent.activity_id) != _FLURRY_OF_BLOWS:
        return
    strikes = 3 if _HEIGHTENED_FOCUS in _granted_feature_slugs(_current_actor(live)) else 2
    _update_combatant(live, actor_id, flurry_strikes_remaining=strikes)


_ACTION_SURGE: Final = "action-surge"


def _action_surge_failure(current: Combatant, intent: PlayerIntent) -> CombatEvent | None:
    """``CastFailed(reason="no_action_economy")`` for a second Action Surge on
    one turn — SRD 5.2: "Starting at level 17, you can use it twice before a
    rest but only once on a turn." — ``None`` otherwise. One of the
    ``pre_resolution_gates``, so nothing is spent."""
    if intent.feature_id != _ACTION_SURGE or not current.action_surge_used_this_turn:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id="", reason="no_action_economy")


def _grant_action_surge(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """SRD 5.2 Action Surge: "On your turn, you can take one additional action,
    except the Magic action." Called once the invocation is committed; the
    extra action lapses at the fighter's next turn start."""
    if intent.feature_id != _ACTION_SURGE:
        return
    fighter = _current_actor(live)
    _update_combatant(
        live,
        actor_id,
        extra_actions_remaining=fighter.extra_actions_remaining + 1,
        action_surge_used_this_turn=True,
    )


def _record_light_weapon_swing(
    live: _LiveCombat, actor_id: str, current: Combatant, weapon_slug: str
) -> Combatant:
    """Record ``weapon_slug`` as this turn's main-hand Light-weapon swing so
    ``_twf_window_open`` opens for a same-turn off-hand Bonus Action swing
    (SRD 5.2 §Two-Weapon Fighting)."""
    for idx, c in enumerate(live.initiative):
        if c.entity_id == actor_id:
            live.initiative[idx] = c.model_copy(update={"light_weapon_swing_slug": weapon_slug})
            break
    return _current_actor(live)


def _record_loading_weapon_fired(live: _LiveCombat, actor_id: str, current: Combatant) -> Combatant:
    """Record that this turn's one permitted Loading-weapon shot has been
    fired (SRD 5.2 Loading), closing the window for any further same-turn
    attack attempt with a Loading weapon (checked pre-budget in
    ``submit_player_intent``). Reset to False at the actor's own
    TurnStarted."""
    for idx, c in enumerate(live.initiative):
        if c.entity_id == actor_id:
            live.initiative[idx] = c.model_copy(update={"loading_weapon_fired_this_turn": True})
            break
    return _current_actor(live)


def _slot_available(live: _LiveCombat, entity_id: str, slot_level: int) -> bool:
    """SRD §Spell Slots — does ``entity_id`` hold an unexpended slot at ``slot_level``
    in EITHER pool (Spellcasting feature or Pact Magic)? SRD §Multiclassing lets
    either pool cast either prepared spell; the engine has no spell-list gate."""
    spell = live.spell_slots_by_entity.get(entity_id, {})
    pact = live.pact_slots_by_entity.get(entity_id, {})
    return int(spell.get(slot_level, 0)) > 0 or int(pact.get(slot_level, 0)) > 0


def _slotless_cast_available(
    live: _LiveCombat, caster: Combatant, spell: Spell, slot_level: int
) -> bool:
    """SRD 5.2 Magic Initiate: "You can cast it once without a spell slot, and
    you regain the ability to cast it in that way when you finish a Long
    Rest." True when ``spell``, cast at its own level, is one ``caster`` casts
    at will, or one of its slotless casts with a use left in the
    ``custom_counters`` tally: as many uses as it is named."""
    if slot_level != spell.level:
        return False
    if spell.slug in caster.at_will_casts:
        return True
    counters = live.custom_counters_by_entity.get(caster.entity_id, {})
    spent = counters.get(f"{SLOTLESS_CAST_COUNTER_PREFIX}{spell.slug}", {}).get("spent", 0)
    return spent < caster.slotless_casts.count(spell.slug)


def _cast_payable(live: _LiveCombat, caster: Combatant, spell: Spell, slot_level: int) -> bool:
    """Can ``caster`` pay for a leveled ``spell`` at ``slot_level``: its
    slotless cast, else a slot (``_slot_available``)? Never below the spell's
    own level (SRD 5.2 Spell Slots: "you expend a slot of that spell's level or
    higher")."""
    return slot_level >= spell.level and (
        _slotless_cast_available(live, caster, spell, slot_level)
        or _slot_available(live, caster.entity_id, slot_level)
    )


def _pay_for_cast(live: _LiveCombat, caster: Combatant, spell: Spell, slot_level: int) -> bool:
    """Pay for a leveled cast: the slotless cast when one is available, else a
    slot (``_take_spell_slot``). Magic Initiate: "You can also cast the spell
    using any spell slots you have." The slotless cast goes first because a
    slot can pay for any spell and the slotless cast only for this one.
    Returns ``False`` and spends nothing when neither is available."""
    if _slotless_cast_available(live, caster, spell, slot_level):
        if spell.slug in caster.at_will_casts:
            return True
        counters = live.custom_counters_by_entity.setdefault(caster.entity_id, {})
        counter = counters.setdefault(f"{SLOTLESS_CAST_COUNTER_PREFIX}{spell.slug}", {"spent": 0})
        counter["spent"] = counter.get("spent", 0) + 1
        return True
    return _take_spell_slot(live, caster.entity_id, slot_level)


def _spend_countered_slotless_cast(
    live: _LiveCombat, caster: Combatant, intent: PlayerIntent
) -> None:
    """SRD 5.2 Counterspell: "If that spell was cast with a spell slot, the slot
    isn't expended." Only a slot is spared: a countered spell its slotless cast
    pays for (``_pay_for_cast`` spends that before a slot) still spends it."""
    spell = get_lib_loader().get_spell(intent.spell_id or "")
    if spell is not None and spell.level > 0:
        slot_level = intent.slot_level if intent.slot_level is not None else spell.level
        if _slotless_cast_available(live, caster, spell, slot_level):
            _pay_for_cast(live, caster, spell, slot_level)


def _take_spell_slot(live: _LiveCombat, entity_id: str, slot_level: int) -> bool:
    """Expend one slot at ``slot_level`` — Spellcasting pool first, then Pact.
    Returns ``False`` and mutates nothing when neither pool has one."""
    for pool in (
        live.spell_slots_by_entity.get(entity_id),
        live.pact_slots_by_entity.get(entity_id),
    ):
        if pool is not None and int(pool.get(slot_level, 0)) > 0:
            pool[slot_level] = int(pool[slot_level]) - 1
            return True
    return False


def _over_count_targets_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` for a cast whose resolving
    activity carries ``target.affects.count`` (Magic Missile darts, Hold
    Person's extra Humanoids) and that names more creatures than it affects or
    one not in the combat, or one of them twice where each is affected once, else
    ``None``. An item that casts a count-bearing
    spell (a Wand of Magic Missiles) is checked the same way, against the spell
    its one activity casts at the level its charges buy. One of
    ``submit_player_intent``'s ``pre_resolution_gates``: nothing is spent, and
    ``_count_scaled_targets`` later assumes the names are good."""
    if intent.intent_type == "cast_spell" and intent.spell_id:
        spell = get_lib_loader().get_spell(intent.spell_id)
        activities = list(spell.activities) if spell is not None else []
    elif intent.intent_type == "use_item":
        spell = None
        activities = _resolve_intent_activities(intent, None, current).activities
    else:
        return None
    n = _attacks_of_cast(current, intent, activities, spell)
    counted = _counted_cast(intent, activities, spell)
    ids = _named_ids(intent)
    if n is None and counted is not None:
        n = counted[1]
        if counted[0].kind != "damage" and len(set(ids)) < len(ids):
            n = 0  # A dart may strike again who was struck; a blessing comes once.
    if n is None:
        return None
    live_ids = {c.entity_id for c in live.initiative}
    if len(ids) <= n and all(i in live_ids for i in ids):
        return None
    return CastFailed(
        actor_id=current.entity_id, spell_id=intent.spell_id or "", reason="target_invalid"
    )


def _uncastable_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """The refusal for a cast its caster can't make, or ``None``:
    ``ritual_in_combat`` for a Ritual, which takes 10 minutes longer, and
    ``no_slot`` for a leveled spell nothing can pay for (``_cast_payable``) or a
    cantrip asked for at a slot level (a caller bug, never silently demoted). One of
    ``submit_player_intent``'s ``pre_resolution_gates``, so it comes before a
    readied Counterspell can be drawn by a cast that was never going to
    resolve, and nothing is spent."""
    if intent.intent_type != "cast_spell" or not intent.spell_id:
        return None
    spell = get_lib_loader().get_spell(intent.spell_id)
    if spell is None:
        return None
    slot_level = intent.slot_level if intent.slot_level is not None else spell.level
    if intent.as_ritual:
        reason: CastFailedReason = "ritual_in_combat"
    elif (
        slot_level != 0 if spell.level == 0 else not _cast_payable(live, current, spell, slot_level)
    ):
        reason = "no_slot"
    else:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id=intent.spell_id, reason=reason)


def _spend_spell_slot(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> int:
    """Pay for an on-turn cast (``_pay_for_cast``) and return the level of the slot
    that took, 0 when it took none. SRD 5.2 Spell Slots: "Whenever
    a character casts a spell, they expend a slot of that spell's level or
    higher." The typed resolver walks the spell's own activities and never
    touches a slot, so this is the only place an on-turn cast is paid for.
    ``_uncastable_failure`` has refused one nothing can pay for."""
    if intent.intent_type != "cast_spell" or not intent.spell_id:
        return 0
    spell = get_lib_loader().get_spell(intent.spell_id)
    if spell is None or spell.level == 0:
        return 0
    slot_level = intent.slot_level if intent.slot_level is not None else spell.level
    slotless = _slotless_cast_available(live, current, spell, slot_level)
    _pay_for_cast(live, current, spell, slot_level)
    return 0 if slotless else slot_level


# SRD 5.2 Mass Heal: "You restore up to 700 Hit Points, divided as you choose among
# any number of creatures": to each in the order named what it lacks, while they last.
_SHARED_HEALING: Final = frozenset({"mass-heal"})
# "plus the spell slot's level", in both Disciple of Life and Blessed Healer.
_LIFE_HEALING: Final = 2


def _bless_healer(live: _LiveCombat, current: Combatant, slot: int, since: int) -> None:
    """SRD 5.2 Blessed Healer: "Immediately after you cast a spell with a spell slot
    that restores Hit Points to one or more creatures other than yourself, you
    regain Hit Points equal to 2 plus the spell slot's level." """
    if (
        slot
        and _BLESSED_HEALER in _granted_feature_slugs(current)
        and any(
            isinstance(event, HealingApplied)
            and event.target_id != current.entity_id
            and event.regained
            for event in live.event_log[since:]
        )
    ):
        _emit(live, HealingApplied(target_id=current.entity_id, amount=_LIFE_HEALING + slot))


def _drain_life(live: _LiveCombat, current: Combatant, intent: PlayerIntent, since: int) -> None:
    """SRD 5.2 Vampiric Touch: "you regain Hit Points equal to half the amount of
    Necrotic damage dealt." """
    if intent.spell_id != "vampiric-touch":
        return
    dealt = sum(e.amount for e in live.event_log[since:] if isinstance(e, DamageApplied))
    if dealt >= 2:
        _emit(live, HealingApplied(target_id=current.entity_id, amount=dealt // 2))


def _emit_spell_cast(
    live: _LiveCombat, caster_id: str, spell: Spell, slot_level: int | None
) -> None:
    """C17 — ``SpellCast`` with component metadata (SRD §Components; never enforced).

    Normalises ``slot_level`` to ``None`` for a cantrip (``spell.level == 0``)
    regardless of what the caller computed — ``events.py`` declares
    ``SpellCast.slot_level: int | None  # None for a cantrip`` and every call
    site (on-turn cast, readied-reaction resolve, Counterspell's own cast)
    shares this single normalisation point rather than each re-deriving it.
    """
    normalized_slot_level = None if spell.level == 0 else slot_level
    comps, material, consumed, cost = spell_component_metadata(spell)
    _emit(
        live,
        SpellCast(
            actor_id=caster_id,
            spell_id=spell.slug,
            slot_level=normalized_slot_level,
            ritual=bool(spell.ritual),
            components=list(comps),
            material=material,
            material_consumed=consumed,
            material_cost_gp=cost,
        ),
    )


def _emit_spell_cast_for_on_turn_intent(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent
) -> None:
    """C17 — the on-turn ``SpellCast`` call site: fetch the spell the intent just
    successfully cast (the slot gate has already passed by the time the caller
    reaches this) and emit its component metadata. No-op for non-cast intents
    or an unknown ``spell_id`` (mirrors every other lib-loader miss in this
    module — silently skip rather than raise)."""
    if not (intent.intent_type == "cast_spell" and intent.spell_id):
        return
    spell = get_lib_loader().get_spell(intent.spell_id)
    if spell is None:
        return
    slot_level = intent.slot_level if intent.slot_level is not None else spell.level
    _emit_spell_cast(live, actor_id, spell, slot_level)


@dataclass
class _ResolvedActivities:
    """The typed-entity fetch result for an intent: the activities the resolver
    will walk, plus the ancillary carriers (cast spell, weapon, spellcasting
    ability, the owner's passive effects) the context builder needs."""

    activities: list[Any]
    cast_spell: Spell | None
    fetched_weapon: Weapon | None
    spellcasting_ability: str | None
    source_passive_effects: list[Any]
    # The entity ``source_passive_effects`` belong to.
    effect_source: EffectSource | None = None
    # A Character's item use: every spellcasting ability the user has
    # (``build_activity_context``'s ``item_user_abilities``). None otherwise.
    item_user_abilities: tuple[str, ...] | None = None
    # Any creature's item use: ``_item_spell_modifier``. None otherwise.
    item_spell_modifier: int | None = None


def _resolve_caster_spellcasting_ability(caster: Combatant) -> str | None:
    """SRD 5.2 §Spellcasting — the ability that governs a caster's spell
    attacks and save DCs is a per-CLASS mapping (cleric -> wis, wizard -> int,
    druid -> wis, ...), read from the class doc's ``spellcasting.ability``:
    ``class_slug``'s, else the first of its other classes that has one (a
    Rogue 3 / Cleric 2 casts with Wisdom). Returns ``None`` when no class of
    the caster's is known to the lib and has a spellcasting ability — callers
    fall back to the legacy flat approximation in that case, and a spell that
    reads the modifier itself is refused (``_unresolvable_formula_failure``)."""
    loader = get_lib_loader()
    for class_slug in (caster.class_slug, *_class_levels(caster)):
        cls = loader.get_class(class_slug) if class_slug else None
        if cls is not None and cls.spellcasting.ability:
            return cls.spellcasting.ability
    return None


def _spellcasting_ability_for(caster: Combatant, spell_slug: str) -> str | None:
    """The ability ``caster`` casts ``spell_slug`` with: its own entry in
    ``Combatant.spell_abilities`` (SRD 5.2 Magic Initiate: "Intelligence,
    Wisdom, or Charisma is your spellcasting ability for this feat's spells";
    a species' lineage or legacy spells say the same), else its class's
    (``_resolve_caster_spellcasting_ability``)."""
    return caster.spell_abilities.get(spell_slug) or _resolve_caster_spellcasting_ability(caster)


def _spellcasting_abilities_of(user: Combatant) -> tuple[str, ...]:
    """Every spellcasting ability ``user`` has, each once: each class's, in the
    order the classes were taken, then each feat spell's (``spell_abilities``).
    SRD 5.2 Spells Cast from Items reads the user's spellcasting ability for a
    spell an item casts."""
    loader = get_lib_loader()
    found: list[str] = []
    for class_slug in _class_levels(user):
        cls = loader.get_class(class_slug)
        if cls is not None and cls.spellcasting.ability:
            found.append(cls.spellcasting.ability)
    found.extend(user.spell_abilities.values())
    return tuple(dict.fromkeys(found))


def _item_spell_modifier(user: Combatant) -> int:
    """The spellcasting ability modifier ``user`` adds to a spell an item
    casts. SRD 5.2 Spells Cast from Items: "If the user doesn't have a
    spellcasting ability, their spellcasting ability modifier is +0 for the
    item". The best of a character's (``_spellcasting_abilities_of``), or a
    monster's own."""
    abilities = (
        _spellcasting_abilities_of(user)
        if user.entity_type == "Character"
        else (user.spellcasting_ability,)
    )
    return max((ability_modifier_of(user, cast("Ability", a)) for a in abilities if a), default=0)


# The follow-ups of an action of their own that the data ships with no
# activation, as (weapon, Foundry activity id): a swing never fires them. SRD 5.2
# Staff of Power and Staff of the Magi, Retributive Strike: "You can take a Magic
# action to break the staff over your knee or against a solid surface."
_NOT_SWING_RIDERS: Final[frozenset[tuple[str, str]]] = frozenset(
    {("staff-of-power", "3CrTUVjWDAG17HYK"), ("staff-of-the-magi", "214FXhkTH9yenAGw")}
)


def _rides_the_swing(weapon: Weapon, activity: Any) -> bool:
    """Whether an ``attack`` with this activity's weapon fires it. SRD 5.2
    §Making an Attack: the swing fires the weapon's attacks and the riders the
    hit triggers, which carry no activation of their own (a Mace of
    Disruption's save). Any other activity the wielder activates (a Trident of
    Fish Command's Dominate Beast, a Mace of Terror's Wave of Terror) is a use
    of the item, priced and charged through ``use_item``; so are the
    ``_NOT_SWING_RIDERS``, which should state one and don't."""
    if (weapon.slug, activity.id) in _NOT_SWING_RIDERS:
        return False
    return activity.kind == "attack" or not activity.activation.type


def _item_activities(item: Any, activity_id: str | None) -> list[Any]:
    """The activities a ``use_item`` of ``item`` resolves: the one
    ``activity_id`` selects, else the one ``_item_charge_activity`` charges,
    so no activity fires that was never paid for (a Wand of Binding's Hold
    Person beside the Hold Monster its charges bought). An item with no
    charge-consuming activity resolves all of them."""
    if activity_id:
        return [a for a in item.activities if a.id == activity_id]
    charged = _item_charge_activity(item, None)
    return [charged] if charged is not None else list(item.activities)


def _resolve_intent_activities(
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
    caster: Combatant,
    *,
    stat_block_slug: str | None = None,
    target_type: str | None = None,
) -> _ResolvedActivities:
    """Fetch the typed entity for the intent's kind from the lib loader and
    collect the activities the resolver will walk. This is the sole PC
    resolution path.
    ``stat_block_slug`` is the stat block an ``attack`` naming
    ``stat_block_action_id`` swings from (``_current_stat_block_slug``);
    ``target_type`` the creature type of a cast's target, once it is known."""
    cast_spell: Spell | None = None
    fetched_weapon: Weapon | None = None
    activities: list[Any] = []
    spellcasting_ability: str | None = None
    # The owner entity's PassiveEffect definitions, threaded into the context so
    # an activity's effect riders (``activity.effects[].id``) resolve to a runtime
    # ActiveEffect: Foundry's ``AppliedEffectField`` id points into the parent
    # document's ``effects``, so a spell, an item and a feature (Rage) each supply
    # their own. Empty for kinds with no rider source.
    source_passive_effects: list[Any] = []
    effect_source: EffectSource | None = None
    item_user_abilities: tuple[str, ...] | None = None
    item_spell_modifier: int | None = None
    if intent.intent_type == "attack" and intent.weapon_id:
        fetched_weapon = get_lib_loader().get_weapon(intent.weapon_id)
        if fetched_weapon is not None:
            fetched_weapon = _wielded(fetched_weapon, caster)
            activities = [
                a for a in fetched_weapon.activities if _rides_the_swing(fetched_weapon, a)
            ]
            # SRD §Weapon Attacks — most mundane weapons ship the AttackActivity
            # on ``Weapon.activities``; a handful of magic weapons whose attack
            # rides their base weapon ship empty activities. Synthesize one from
            # the weapon's ``damage_parts`` so a swing still resolves (parity
            # with the OLD ``_synthesize_weapon_attack``).
            if not fetched_weapon.activities:
                activities = [_synthesize_attack_from_weapon(fetched_weapon)]
    elif intent.intent_type == "attack" and intent.stat_block_action_id:
        # A stat-block command (C21): one swing of an action on the actor's current
        # stat block, riders included, as a monster's own turn resolves it
        # (``_stat_block_attack_failure`` has already vetted the action).
        found = _stat_block_action(stat_block_slug, intent.stat_block_action_id)
        activities = resolved_activities(found[1]) if found is not None else []
    elif intent.intent_type == "cast_spell" and intent.spell_id:
        cast_spell = get_lib_loader().get_spell(intent.spell_id)
        if cast_spell is not None:
            activities = cast_activities(cast_spell, intent.activity_id, target_type=target_type)
            source_passive_effects = list(cast_spell.passive_effects)
            effect_source = EffectSource(kind="spell", id=cast_spell.slug, name=cast_spell.name)
            # SRD 5.2 §Spellcasting — the real class->ability mapping
            # (cleric -> wis, wizard -> int, ...), read off the caster's own
            # class doc, unless the spell has its own (Magic Initiate). ``None``
            # (unknown class / non-caster class) falls back to the legacy flat
            # approximation in ``build_context.py``.
            spellcasting_ability = _spellcasting_ability_for(caster, intent.spell_id)
    elif intent.intent_type == "use_item" and intent.item_id:
        # Parity with the OLD resolver's ``use_item`` branch: an item (potion,
        # scroll, wand) may carry its own activities — most often a
        # ``CastActivity`` that delegates to a referenced spell. Fetch the
        # typed item and resolve its activities directly. ``get_item`` spans
        # Item/Weapon/Armor/MagicItem, all of which inherit ``activities``.
        fetched_item = get_lib_loader().get_item(intent.item_id)
        if fetched_item is not None:
            source_passive_effects = list(fetched_item.passive_effects)
            effect_source = EffectSource(kind="item", id=fetched_item.slug, name=fetched_item.name)
            activities = _item_activities(fetched_item, intent.activity_id)
            item_spell_modifier = _item_spell_modifier(caster)
            # SRD 5.2 Spells Cast from Items: a spell the item casts uses the
            # user's spellcasting ability. A monster's or an NPC's item use
            # keeps its stat-block-derived numbers.
            if caster.entity_type == "Character":
                item_user_abilities = _spellcasting_abilities_of(caster)
    elif intent.feature_id:
        # USE_FEATURE — the feature was already resolved to its single concrete
        # activity (repertoire gate + single-activity validation) above, BEFORE
        # any action-economy budget was consumed. A rejected / no-op feature
        # returned early there; reaching here means ``feature_invocation`` holds
        # the resolved activity + its PassiveEffect riders.
        assert feature_invocation is not None
        # A Rage extension or a Wild Shape leave resolves nothing: the Rage it
        # extends is already on the caster, and the form's end is committed.
        activities = (
            []
            if feature_invocation.extends_rage or feature_invocation.leaves_form
            else feature_invocation.activities
        )
        source_passive_effects = feature_invocation.passive_effects
        effect_source = feature_invocation.effect_source
        spellcasting_ability = feature_invocation.spellcasting_ability
    return _ResolvedActivities(
        activities=activities,
        cast_spell=cast_spell,
        fetched_weapon=fetched_weapon,
        spellcasting_ability=spellcasting_ability,
        source_passive_effects=source_passive_effects,
        effect_source=effect_source,
        item_user_abilities=item_user_abilities,
        item_spell_modifier=item_spell_modifier,
    )


def _cast_or_item_request(intent: PlayerIntent) -> PlayerIntent | None:
    """``intent`` when it casts a spell or uses an item, a readied spell as the
    cast it holds (SRD 5.2 Ready: "you cast it as normal"); ``None`` for every
    other intent."""
    if intent.intent_type == "ready" and intent.spell_id:
        return intent.model_copy(update={"intent_type": "cast_spell"})
    return intent if intent.intent_type in ("cast_spell", "use_item") else None


def _no_attack_failure(current: Combatant, intent: PlayerIntent) -> CombatEvent | None:
    """``AttackFailed(reason="no_attack")`` for an ``attack`` that would roll
    nothing: it names no weapon, a weapon the dataset does not hold, or one with
    no damage of its own (Flame Tongue is an enchantment on "any Melee weapon"
    the dataset names no base for). ``None`` otherwise, and for an attack with a
    stat-block action or a construct, which have gates of their own. One of
    ``submit_player_intent``'s ``pre_resolution_gates``: nothing is spent."""
    if intent.intent_type != "attack" or intent.stat_block_action_id or intent.spell_id:
        return None
    resolved = _resolve_intent_activities(intent, None, current)
    weapon = resolved.fetched_weapon
    if weapon is not None and any(
        isinstance(a, AttackActivity)
        and (a.damage.parts or (a.damage.include_base and weapon.damage_parts))
        for a in resolved.activities
    ):
        return None
    _LOGGER.warning("intent_attack_unresolvable slug=%s", intent.weapon_id)
    return AttackFailed(actor_id=current.entity_id, target_id=intent.target_id, reason="no_attack")


def _unknown_content_failure(current: Combatant, intent: PlayerIntent) -> CombatEvent | None:
    """``CastFailed(reason="unknown_content")`` for a cast, a readied spell or
    an item use that names content the loaded dataset does not hold: the
    ``spell_id``, the ``item_id``, the ``activity_id`` a cast or an item use
    selects, or
    the spell a ``cast`` activity it resolves points at (the Rod of Alertness'
    Detect Evil and Good). ``None`` otherwise. One of
    ``submit_player_intent``'s ``pre_resolution_gates``: nothing is spent."""
    request = _cast_or_item_request(intent)
    if request is None:
        return None
    loader = get_lib_loader()
    casts_spell = request.intent_type == "cast_spell"
    named = (
        loader.get_spell(request.spell_id or "")
        if casts_spell
        else loader.get_item(request.item_id or "")
    )
    if named is not None:
        activities = _resolve_intent_activities(request, None, current).activities
        book = _build_cast_spell_book(activities)
        selected = not request.activity_id or bool(activities)
        if selected and all(
            a.spell.uuid in book for a in activities if isinstance(a, CastActivity)
        ):
            return None
    _LOGGER.warning(
        "intent_content_unknown slug=%s", request.spell_id if casts_spell else request.item_id
    )
    return CastFailed(
        actor_id=current.entity_id,
        spell_id=(request.spell_id or "") if casts_spell else "",
        reason="unknown_content",
    )


def _unresolvable_formula_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """The refusal for a cast, a readied spell or an item use whose formulas
    the engine cannot evaluate (``activities/preflight.py``), or ``None``.

    ``no_spellcasting`` for a spell that adds the caster's spellcasting ability
    modifier (Cure Wounds) when nothing gives the caster one: no entry in
    ``spell_abilities`` (a feat's or a species' spell) and no class of its own
    with Spellcasting. ``unsupported_activity`` for a formula the engine
    evaluates for nobody, and for a spell whose attack is a weapon's
    (``_swings_a_weapon``). One of ``submit_player_intent``'s
    ``pre_resolution_gates``: nothing is spent. A readied spell is refused when
    it is readied (SRD 5.2 Ready: "you cast it as normal")."""
    request = _cast_or_item_request(intent)
    if request is None:
        return None
    casts_spell = request.intent_type == "cast_spell"
    resolved = _resolve_intent_activities(request, None, current)
    spell = resolved.cast_spell
    ctx = build_activity_context(
        current,
        [],
        rng=random.Random(0),  # nosec B311 - a scratch stream, never the combat's
        event_emitter=lambda _event: None,
        slot_level=intent.slot_level,
        base_spell_level=spell.level if spell is not None else None,
        spellcasting_ability=resolved.spellcasting_ability,
        concentration=False,
        source_passive_effects=resolved.source_passive_effects,
        spell_book=_build_cast_spell_book(resolved.activities),
        passive_damage_modifiers={},
        save_modifiers={},
        scale_values=_scale_values_of(current),
        class_levels=_class_levels(current),
        cast_level_override=_item_cast_level_override(intent),
        activities_state_own_dc=not casts_spell,
        item_user_abilities=resolved.item_user_abilities,
        item_spell_modifier=resolved.item_spell_modifier,
        item_uses_remaining=_item_uses_remaining(live, current.entity_id, intent),
    )
    error = unresolvable_formula(resolved.activities, ctx)
    if error is None and casts_spell and any(map(_swings_a_weapon, resolved.activities)):
        error = ValueError("the spell's attack is made with a weapon, which a cast does not name")
    if error is None:
        return None
    _LOGGER.warning(
        "activity_formula_unresolvable slug=%s error=%s",
        intent.spell_id if casts_spell else intent.item_id,
        error,
    )
    no_ability = casts_spell and isinstance(error, MissingSpellcastingAbilityError)
    return CastFailed(
        actor_id=current.entity_id,
        spell_id=(intent.spell_id or "") if casts_spell else "",
        reason="no_spellcasting" if no_ability else "unsupported_activity",
    )


def _swings_a_weapon(activity: Any) -> bool:
    """Whether a spell's activity is an attack whose damage is the weapon's own.
    SRD 5.2 True Strike: "you make one attack with the weapon used in the
    spell's casting"; resolved without one it would hit for nothing."""
    return (
        isinstance(activity, AttackActivity)
        and activity.damage.include_base
        and not activity.damage.parts
    )


def _build_cast_spell_book(activities: Sequence[Any]) -> dict[str, Spell]:
    """uuid -> Spell map for the ``cast`` activities among the resolved
    intent's activities — the delegation seam a scroll/wand's ``CastActivity``
    (``activities/cast.py``) looks its referenced spell up in. A miss (an
    absent uuid, or one the lib can't resolve) stays out of the book; it is
    never silent — ``resolve_cast`` logs ``cast_spell_unresolved`` on a
    lookup failure."""
    book: dict[str, Spell] = {}
    loader = get_lib_loader()
    for activity in activities:
        uuid = getattr(getattr(activity, "spell", None), "uuid", "")
        if not uuid or uuid in book:
            continue
        spell = loader.get_spell_by_uuid(uuid)
        if spell is not None:
            book[uuid] = spell
    return book


def _item_cast_level_override(intent: PlayerIntent) -> int | None:
    """The forced cast level a ``use_item`` charges_to_spend request implies
    for the ``cast`` activity being charged, or ``None`` when no override
    applies (no charges_to_spend, or the charged activity doesn't delegate a
    cast).

    SRD §Casting a Spell at a Higher Level — the extra charges spent above
    the wrapper's own base cost fund a level bump: ``base_level + (requested
    - base_cost)``. ``base_level`` is the wrapper's own ``spell.level``
    override (never the referenced spell's base level — a scroll/wand casts
    AT its own printed level by default); ``base_cost`` is the SAME
    itemUses cost ``_item_charge_gate`` priced this invocation against.

    C2/M2: reuses ``_item_charge_activity`` directly (via a fresh
    ``get_lib_loader().get_item`` lookup) instead of a private
    re-implementation of its selection rule, so the level override and the
    charge gate can never disagree on which activity is being charged.
    """
    if intent.intent_type != "use_item" or intent.charges_to_spend is None or not intent.item_id:
        return None
    item = get_lib_loader().get_item(intent.item_id)
    if item is None:
        return None
    activity = _item_charge_activity(item, intent.activity_id)
    if activity is None or getattr(activity, "kind", "") != "cast":
        return None
    base_level = activity.spell.level
    if base_level is None:
        return None
    # M2: no ``or 1`` fallback — after I1/I3 this path only ever reaches a
    # "cast" kind activity with a positive itemUses cost, so
    # ``_activity_item_use_cost``'s value is used as-is and can never
    # disagree with what ``_resolve_charge_request`` priced.
    base_cost = _activity_item_use_cost(item.slug, activity)
    return int(base_level) + (intent.charges_to_spend - base_cost)


def _delegated_cast(
    intent: PlayerIntent, activities: Sequence[Any]
) -> tuple[Spell, int | None] | None:
    """The spell a ``use_item`` casts, and the item's own printed cast level
    (``None``: the spell's own), when its resolved activities are exactly one
    ``cast`` whose spell the lib resolves; ``None`` otherwise.

    SRD 5.2 Wand of Fireballs: "you can expend ... charges to cast Fireball";
    the item's one cast targets as the spell it casts (its area, its darts).
    The lookup is the one the ``cast`` handler's spell book uses
    (``_build_cast_spell_book``)."""
    if intent.intent_type != "use_item" or len(activities) != 1:
        return None
    [activity] = activities
    if activity.kind != "cast":
        return None
    spell = get_lib_loader().get_spell_by_uuid(activity.spell.uuid)
    if spell is None:
        return None
    return spell, activity.spell.level


def _counted_cast(
    intent: PlayerIntent, activities: list[Any], cast_spell: Spell | None
) -> tuple[Any, int] | None:
    """The count-bearing activity (``spellcasting.counted_activity``) a cast
    resolves and how many creatures it affects, or ``None`` when there is none.

    A ``cast_spell`` reads ``activities`` at its slot level, else the spell's
    own. An item's one ``cast`` (``_delegated_cast``) reads the delegated
    spell's activities at the level ``resolve_cast`` casts it: the level its
    extra charges buy (``_item_cast_level_override``), else the item's printed
    level, else the spell's own."""
    cast = _spell_and_level(intent, activities, cast_spell)
    if cast is None:
        return None
    spell, cast_level = cast
    direct = intent.intent_type == "cast_spell"
    activity = counted_activity(spell, activities if direct else spell.activities)
    if activity is None:
        return None
    return activity, creatures_affected(spell, activity, cast_level=cast_level)


def _spell_and_level(
    intent: PlayerIntent, activities: list[Any], cast_spell: Spell | None
) -> tuple[Spell, int] | None:
    """The spell an intent casts and the level it is cast at
    (``_counted_cast``), or ``None``."""
    if intent.intent_type == "cast_spell" and cast_spell is not None:
        return cast_spell, (
            intent.slot_level if intent.slot_level is not None else cast_spell.level
        )
    delegated = _delegated_cast(intent, activities)
    if delegated is None:
        return None
    spell, printed_level = delegated
    override = _item_cast_level_override(intent)
    if override is not None:
        return spell, override
    return spell, printed_level if printed_level is not None else spell.level


def _attacks_of_cast(
    caster: Combatant, intent: PlayerIntent, activities: list[Any], cast_spell: Spell | None
) -> int | None:
    """How many attack rolls the cast makes, for a spell of several beams or
    rays (``spellcasting.attack_count``)."""
    cast = _spell_and_level(intent, activities, cast_spell)
    if cast is None:
        return None
    spell, cast_level = cast
    return attack_count(spell, cast_level=cast_level, caster_level=caster.character_level)


def _strikes_simultaneously(
    intent: PlayerIntent, activities: list[Any], cast_spell: Spell | None
) -> bool:
    """Whether a cast is a volley whose darts all land at once. SRD 5.2 Magic
    Missile: "The darts all strike simultaneously, and you can direct them to
    hit one creature or several."

    The dataset holds that sentence as text only. What it does hold is the
    shape: a count that grows with the cast level on a ``damage`` activity,
    which rolls no attack and lands on every target with one shared roll. Of the
    bundled spells only Magic Missile has it, cast from a slot or an item."""
    counted = _counted_cast(intent, activities, cast_spell)
    return counted is not None and counted[0].kind == "damage"


def _count_scaled_targets(
    live: _LiveCombat,
    caster: Combatant,
    intent: PlayerIntent,
    activities: list[Any],
    cast_spell: Spell | None,
) -> list[Combatant] | None:
    """Expand the target list for a cast whose resolving activity carries a
    ``target.affects.count`` (Foundry roll-data, ``@item.level`` = cast level;
    SRD 5.2 Magic Missile: "The spell creates one more dart for each spell slot
    level above 1.").

    The validation half (named ids exist, count doesn't exceed the resolved N)
    already ran in ``_over_count_targets_failure`` BEFORE the slot gate — this is a
    pure expander with NO rejection branch. Returns ``None`` when not applicable
    (not a cast / no count-bearing activity / not a creature count) so the caller
    falls through to the plain ``target_id`` lookup. An item that casts a
    count-bearing spell expands the same way (``_counted_cast``).

    A spell of several beams or rays aims them in the order the targets are
    named, starting over when there are more of them. SRD 5.2 Scorching Ray:
    "You can hurl them at one target within range or at several."
    """
    attacks = _attacks_of_cast(caster, intent, activities, cast_spell)
    if attacks is not None:
        aimed = _named_targets(live, intent)
        return [aimed[i % len(aimed)] for i in range(attacks)] if aimed else []
    counted = _counted_cast(intent, activities, cast_spell)
    if counted is None:
        return None
    activity, n = counted
    targets = _named_targets(live, intent)
    # A single implicit target on a damage-kind count activity (Magic Missile
    # with a bare ``target_id``, no explicit ``target_ids``) fans every dart at
    # that one creature: one shared damage roll applied N times.
    if (
        intent.target_ids is None
        and len(targets) == 1
        and getattr(activity, "kind", None) == "damage"
    ):
        targets = targets * n
    return targets


def _named_ids(intent: PlayerIntent) -> list[str]:
    if intent.target_ids:
        return list(intent.target_ids)
    return [intent.target_id] if intent.target_id else []


def _named_targets(live: _LiveCombat, intent: PlayerIntent) -> list[Combatant]:
    by_id = {c.entity_id: c for c in live.initiative}
    return [by_id[i] for i in _named_ids(intent) if i in by_id]


def _resolve_targets(
    live: _LiveCombat,
    current: Combatant,
    intent: PlayerIntent,
    activities: list[Any],
    cast_spell: Spell | None,
) -> list[Combatant]:
    """SRD §Areas of Effect / §Range: Self — resolve the target list. An
    intent whose activities carry an area resolves through ``_area_targets``
    (the creatures in the template's cells with line of effect from its point
    of origin that the area affects; the named target for a template it
    cannot place). Otherwise the named target is used, defaulting to the
    caster for an effect-bearing self/targetless buff or a self-targeting
    feature. A count-bearing activity (Magic Missile darts) expands via
    ``_count_scaled_targets`` in place of the plain ``target_id`` lookup."""
    targets: list[Combatant]
    plan = _area_plan(intent, activities)
    if plan is not None:
        targets = _area_targets(live, current, intent, plan)
    else:
        expanded = _count_scaled_targets(live, current, intent, activities, cast_spell)
        targets = (
            expanded
            if expanded is not None
            else [c for c in live.initiative if c.entity_id == intent.target_id]
        )
        # A feature activity whose own text names no other creature (Second
        # Wind: "you ... regain Hit Points") affects its user, whatever
        # ``target_id`` names.
        if intent.feature_id and activities and _activities_target_self(activities):
            targets = [current]
        # So does an item's damage to its own user (Staff of Power's Retributive
        # Strike: "you take Force damage").
        if _item_damages_its_user(intent, activities):
            targets = [current]
        # SRD §Range: Self — an effect-bearing self/targetless buff (Shield,
        # Mirror Image, Disguise Self) names no foe, so the named-target filter
        # above yields []. Its riders would then apply to nobody and the buff
        # would silently do nothing. Default the target to the caster. AoE
        # (handled above) and single-target casts (target_id present) are
        # untouched.
        if (
            not targets
            and intent.intent_type == "cast_spell"
            and _activities_bear_effects(activities)
            and _spell_is_self_or_targetless(cast_spell, intent.target_id)
        ):
            targets = [current]
    return targets


# ── pre-armed reaction queue ─────────────────────────────────────
#
# See docs/dev/reaction-queue.md for the full design. This section holds the
# shared drain/fire machinery; the per-reaction call sites live inline in
# submit_player_intent / advance_monster_turn / _handle_move below.


def _register_pending_reaction(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """SRD §Ready — register a ``"ready"`` intent's pre-armed reaction.

    Replaces any prior pending entry for the same owner (a combatant has one
    Action per turn, so at most one freshly-armed reaction at a time — see
    docs/dev/reaction-queue.md, "Queue data structure"). No-op for any other
    intent type or a ``"ready"`` without a ``reaction_trigger``.
    """
    if intent.intent_type != "ready" or intent.reaction_trigger is None:
        return
    live.pending_reactions = [pr for pr in live.pending_reactions if pr.owner_id != actor_id]
    live.pending_reactions.append(
        _PendingReaction(
            owner_id=actor_id,
            trigger=intent.reaction_trigger,
            spell_id=intent.spell_id,
            slot_level=intent.slot_level,
        )
    )


def _reject_ready_that_never_fires(intent: PlayerIntent) -> None:
    """Refuse to arm for ``"cast_spell"`` what no cast would ever fire. SRD 5.2
    Counterspell alone is "a Reaction, which you take when you see a creature within 60
    feet of yourself casting a spell"."""
    if (
        intent.intent_type == "ready"
        and intent.reaction_trigger == "cast_spell"
        and intent.spell_id != "counterspell"
    ):
        raise IntentRejectedError(
            "trigger_invalid",
            f"spell_id={intent.spell_id!r}: only counterspell can be readied for 'cast_spell'",
        )


def _drain_pre_resolution_reactions(
    live: _LiveCombat,
    current: Combatant,
    intent: PlayerIntent,
    targets: Sequence[Combatant],
) -> set[str]:
    """Drain target-owned pending reactions for a resolving PC intent and a
    construct cast (Spiritual Weapon's immediate attack).

    ``"attack"`` intents fire ``hit_by_attack`` reactions (Shield's +5 AC
    lands before the hit/miss comparison); a ``magic-missile`` cast fires
    ``targeted_by_magic_missile`` reactions, returning the target ids whose
    reaction fired so the caller can inject the force carve-out. Every
    other intent drains nothing (the overwhelmingly common case).
    """
    if intent.intent_type == "attack" or (
        intent.intent_type == "cast_spell"
        and CONJURATION_ALLOWLIST.get(intent.spell_id or "") == "construct"
    ):
        _drain_targeted_reactions(
            live,
            trigger="hit_by_attack",
            triggering_actor_id=current.entity_id,
            targets=targets,
        )
        return set()
    if intent.intent_type == "cast_spell" and intent.spell_id == "magic-missile":
        return _drain_targeted_reactions(
            live,
            trigger="targeted_by_magic_missile",
            triggering_actor_id=current.entity_id,
            targets=targets,
        )
    return set()


def _apply_magic_missile_shield_carveout(
    payload: dict[str, Any], shielded_target_ids: set[str]
) -> None:
    """SRD Shield — *"...and you take no damage from Magic Missile."*

    Inject a transient ``"force"`` immunity entry into the (per-resolution,
    never persisted) hydration payload for each target whose Shield reaction
    just fired against a Magic Missile trigger.
    ``activities/apply.py::apply_damage`` already merges the sidecar's
    ``immunities`` list unconditionally, flooring the rolled force damage to
    ``0`` (still emitting ``DamageApplied(amount=0)`` per that module's
    "never a suppressed event" contract). Deliberately spell-slug-scoped —
    NOT a general force-immunity mechanic (docs/dev/reaction-queue.md,
    "Magic Missile carve-out").
    """
    for target_id in shielded_target_ids:
        entry = payload["passive_damage_modifiers"].setdefault(target_id, {})
        immunities = list(entry.get("immunities", ()))
        if "force" not in immunities:
            immunities.append("force")
        entry["immunities"] = immunities


def _can_cast_as_reaction(live: _LiveCombat, reactor: Combatant) -> bool:
    """Whether ``reactor`` can release or cast a spell with its Reaction now: up,
    not Incapacitated (SRD 5.2: no Reaction), its Reaction unspent, and neither
    shape-shifted nor raging ("can't cast spells", SRD 5.2 Wild Shape, Polymorph,
    Rage)."""
    return (
        reactor.is_alive
        and reactor.hp_current > 0
        and reactor.reaction_available
        and reactor.entity_id not in live.transforms
        and _rage_effect(live, reactor.entity_id) is None
        and not conditions_block_actions(_condition_names(reactor))
    )


def _chosen_reaction(
    live: _LiveCombat, reactor_id: str, spell_id: str, **offer: Any
) -> _PendingReaction | None:
    """``reactor_id``'s cast of ``spell_id`` as a Reaction, if it can cast it now and
    the host's ``choose_reaction`` says so; ``offer`` is the rest of the
    ``ReactionOffer``."""
    if live.choose_reaction is None:
        return None
    reactor = _find_combatant(live, reactor_id)
    spell = get_lib_loader().get_spell(spell_id)
    if reactor is None or spell is None or not _can_cast_as_reaction(live, reactor):
        return None
    prepared = (
        *live.spells_known_by_entity.get(reactor_id, ()),
        *reactor.slotless_casts,
        *reactor.at_will_casts,
    )
    slot_level = next(
        (
            level
            for level in range(spell.level, _MAX_SPELL_LEVEL + 1)
            if _cast_payable(live, reactor, spell, level)
        ),
        None,
    )
    if spell.slug not in prepared or slot_level is None:
        return None
    slotless = _slotless_cast_available(live, reactor, spell, slot_level)
    taken = live.choose_reaction(
        ReactionOffer(
            reactor_id=reactor_id,
            spell_id=spell.slug,
            slot_level=None if slotless else slot_level,
            **offer,
        )
    )
    if not taken:
        return None
    return _PendingReaction(
        owner_id=reactor_id, trigger=offer["trigger"], spell_id=spell.slug, slot_level=slot_level
    )


def _shield_reaction(
    live: _LiveCombat, attacker: Combatant
) -> Callable[[Combatant, int, int, Callable[[int], bool]], int] | None:
    """``ActivityResolutionContext.hit_reaction`` for ``attacker``'s rolls: Shield,
    offered when its bonus to AC turns the hit into a miss."""
    shield = get_lib_loader().get_spell("shield")
    if live.choose_reaction is None or shield is None:
        return None
    bonus = sum(
        int(change.value)
        for effect in shield.passive_effects
        for change in effect.changes
        if change.key == "system.attributes.ac.bonus"
    )

    def react(target: Combatant, total: int, ac: int, hits: Callable[[int], bool]) -> int:
        if hits(ac + bonus):
            return 0
        chosen = _chosen_reaction(
            live,
            target.entity_id,
            "shield",
            trigger="hit_by_attack",
            triggering_actor_id=attacker.entity_id,
            attack_total=total,
            armor_class=ac,
        )
        reactor = _find_combatant(live, target.entity_id)
        if chosen is None or reactor is None:
            return 0
        _resolve_readied_spell_cast(live, reactor, chosen)
        return bonus

    return react


def _pop_pending_reaction(
    live: _LiveCombat,
    trigger: ReactionTrigger,
    *,
    triggering_actor_id: str,
    only_owner_id: str | None = None,
    eligible: Callable[[Combatant, _PendingReaction], bool] | None = None,
) -> _PendingReaction | None:
    """SRD §Reactions — pop the first pending reaction matching ``trigger``,
    scanning ``live.initiative`` in INITIATIVE ORDER (the documented firing
    order when multiple reactions could match one trigger). A candidate
    reactor must not be the triggering actor themselves, must match
    ``only_owner_id`` when given (the ``hit_by_attack`` /
    ``targeted_by_magic_missile`` triggers are owned by the creature actually
    under attack/targeted, not any bystander), must be alive, must be neither
    Incapacitated nor shape-shifted, and must have ``reaction_available``.
    Removes + returns the match (a reaction fires — and is spent — at most
    once); ``None`` when nothing qualifies.

    An armed reaction whose owner fails ``eligible`` is SKIPPED (left queued,
    no Reaction spent). The scan continues in initiative order to the
    next candidate rather than stopping.
    """
    for reactor in live.initiative:
        if reactor.entity_id == triggering_actor_id:
            continue
        if only_owner_id is not None and reactor.entity_id != only_owner_id:
            continue
        # The spell stays armed: shapeshifting "doesn't break your Concentration",
        # which holds a readied spell (SRD 5.2 Ready).
        if not _can_cast_as_reaction(live, reactor):
            continue
        match = next(
            (
                pr
                for pr in live.pending_reactions
                if pr.owner_id == reactor.entity_id and pr.trigger == trigger
            ),
            None,
        )
        if match is not None:
            if eligible is not None and not eligible(reactor, match):
                continue
            live.pending_reactions.remove(match)
            return match
    return None


def _resolve_readied_spell_cast(
    live: _LiveCombat, reactor: Combatant, popped: _PendingReaction
) -> None:
    """Auto-fire a pre-armed reaction spell (Shield) as a full self-cast.

    Consumes the reactor's Reaction and pays for the spell (``_pay_for_cast``:
    its slotless cast, else a slot), emits ``ReactionTriggered``,
    then resolves the spell's own activities against the reactor as sole
    target through the SAME typed resolver every on-turn cast uses — no
    bespoke Shield-only mechanics. Any ``EffectApplied`` this produces on the
    reactor with a round-scoped duration is registered for the off-turn
    expiry fix (``reaction_effects_pending_expiry`` — see
    ``docs/dev/reaction-queue.md``), since the reactor is by construction NOT
    the active turn-actor when a reaction fires.
    """
    spell = get_lib_loader().get_spell(popped.spell_id or "")
    if spell is None:
        return

    for idx, c in enumerate(live.initiative):
        if c.entity_id == reactor.entity_id:
            live.initiative[idx] = c.model_copy(update={"reaction_available": False})
            break

    slot_level = popped.slot_level if popped.slot_level is not None else spell.level
    if spell.level > 0:
        _pay_for_cast(live, reactor, spell, slot_level)
    # ``_emit_spell_cast`` normalises ``slot_level`` to ``None`` for a
    # cantrip; ``slot_level`` here stays the raw popped/derived value the
    # payment above used.

    _emit(
        live,
        ReactionTriggered(
            actor_id=reactor.entity_id,
            reaction_name=popped.spell_id or "",
            trigger_event_uuid="",
        ),
    )
    _emit_spell_cast(live, reactor.entity_id, spell, slot_level)

    spellcasting_ability = _spellcasting_ability_for(reactor, spell.slug)
    payload = _build_hydration_payload(live, caster=reactor)
    actx = build_activity_context(
        reactor,
        [reactor],
        rng=live.rng,
        event_emitter=_resolution_emitter(live, reactor),
        slot_level=slot_level,
        base_spell_level=spell.level,
        spellcasting_ability=spellcasting_ability,
        concentration=spell.concentration,
        source_passive_effects=list(spell.passive_effects),
        effect_source=EffectSource(kind="spell", id=spell.slug, name=spell.name),
        # Monster/reaction paths don't delegate casts yet — PC-path
        # delegation lives in _build_cast_spell_book; extending it here is a
        # recorded follow-up.
        spell_book={},
        passive_damage_modifiers=payload["passive_damage_modifiers"],
        save_modifiers=payload["save_modifiers"],
        check_modifiers=payload["check_modifiers"],
        d20_test_penalty=payload["d20_test_penalty"],
        # C15: is_proficient_attack left on default (True) — this reaction
        # path only resolves cast SaveActivity/DamageActivity from a Spell
        # (Shield's own reaction cast), never an AttackActivity with a
        # fetched Weapon, so the proficiency gate never applies here.
        target_distance_ft=_target_distance_map(live, reactor.entity_id, [reactor]),
        attacker_grappler_id=_condition_source_entity(live, reactor, "grappled"),
        legendary_resistance_armed=payload["legendary_resistance_armed"],
        legendary_resistances_remaining_by_entity=payload[
            "legendary_resistances_remaining_by_entity"
        ],
        undead_fortitude_holds=live.undead_fortitude_holds,
    )
    pre_event_count = len(live.event_log)
    for activity in cast_activities(spell):
        resolve_activity(activity, actx, weapon=None)

    # A readied concentration spell concentrates like an on-turn cast.
    _fold_resolution_outcome(
        live,
        reactor,
        spell=spell,
        actx=actx,
        pre_event_count=pre_event_count,
        concentration_max_rounds=_concentration_max_rounds(spell),
    )
    _sync_legendary_resistance(live, pre_event_count)

    for ev in live.event_log[pre_event_count:]:
        if (
            isinstance(ev, EffectApplied)
            and ev.effect.target_id == reactor.entity_id
            and ev.effect.duration.rounds is not None
        ):
            live.reaction_effects_pending_expiry.setdefault(reactor.entity_id, []).append(
                (ev.effect.target_id, ev.effect.id, ev.effect.origin)
            )


def _readied_cast_eligible(
    live: _LiveCombat, reactor: Combatant, pending: _PendingReaction
) -> bool:
    """A readied leveled spell (Shield) needs an unexpended slot at its
    readied level, or — readied at its own level — its unspent slotless
    cast (``_cast_payable``). SRD §Spell Slots: "When you cast a spell,
    you expend a slot of that spell's level or higher"; a cantrip (level
    0) has no slot to expend and is always eligible."""
    spell = get_lib_loader().get_spell(pending.spell_id or "")
    if spell is None or spell.level == 0:
        return True
    level = pending.slot_level if pending.slot_level is not None else spell.level
    return _cast_payable(live, reactor, spell, level)


def _drain_targeted_reactions(
    live: _LiveCombat,
    *,
    trigger: ReactionTrigger,
    triggering_actor_id: str,
    targets: Sequence[Combatant],
) -> set[str]:
    """Pop + fully resolve one matching reaction per creature in ``targets``
    (each can own at most one match); against Magic Missile, one that armed none
    may choose Shield now (``_chosen_reaction``). Returns the set of target
    entity_ids whose reaction fired — Shield vs. Magic Missile's force
    carve-out needs to know which targets just got shielded."""
    fired: set[str] = set()
    for target_id in dict.fromkeys(target.entity_id for target in targets):
        popped = _pop_pending_reaction(
            live,
            trigger,
            triggering_actor_id=triggering_actor_id,
            only_owner_id=target_id,
            eligible=lambda reactor, pending: _readied_cast_eligible(live, reactor, pending),
        )
        if popped is None and trigger == "targeted_by_magic_missile":
            popped = _chosen_reaction(
                live,
                target_id,
                "shield",
                trigger=trigger,
                triggering_actor_id=triggering_actor_id,
                triggering_spell_id="magic-missile",
            )
        if popped is None:
            continue
        reactor = _find_combatant(live, popped.owner_id)
        if reactor is None:
            continue
        _resolve_readied_spell_cast(live, reactor, popped)
        fired.add(target_id)
    return fired


def _drain_counterspell_reaction(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent, cost: _ActionCost
) -> bool:
    """SRD 5.2 Counterspell against an on-turn cast (``_counterspelled``).

    Returns ``True`` iff the triggering cast was countered (``CastFailed``
    emitted + the turn ended or kept) — the caller must return
    immediately, BEFORE ``_spend_spell_slot`` ever runs for the triggering
    spell (this is what preserves the interrupted caster's slot — see
    ``docs/dev/reaction-queue.md``, "Slot-consumption redesign").

    "The action, Bonus Action, or Reaction used to cast it is wasted", and
    nothing else: a cast with a Bonus Action or a Reaction keeps the turn, and
    one with the Action ends it as any Action does (``_end_action``)."""
    if intent.intent_type != "cast_spell" or not intent.spell_id:
        return False
    if not _counterspelled(live, current, intent.spell_id):
        return False
    _spend_countered_slotless_cast(live, current, intent)
    if cost.is_bonus_action or cost.is_reaction_cast:
        _keep_turn(live)
    else:
        _end_action(live, current.entity_id, intent)
    return True


def _counterspelled(live: _LiveCombat, current: Combatant, spell_id: str) -> bool:
    """SRD 5.2 Counterspell — pop a Counterspell readied for ``"cast_spell"``,
    or ask ``current``'s enemies in initiative order whether they cast it now
    (``_chosen_reaction``), and resolve it against ``current``, who is casting
    ``spell_id``, via its OWN canonical ``save``-kind activity,
    through the existing, unmodified ``activities/save.py`` resolver.

    ``True`` iff the cast was countered, reported by a ``CastFailed``. ``False``
    means no reaction fired OR the save succeeded; either way the triggering
    cast proceeds exactly as if this function had never been called.

    Gates: the reactor must be able to pay for Counterspell at the readied
    level (``_cast_payable``) and be within its own ``range.value`` with
    line of sight. Another reactor's armed reaction is skipped, not
    consumed. One that is asked must also see the caster ("when you see a
    creature").
    """
    counterspell = get_lib_loader().get_spell("counterspell")
    if counterspell is None:
        return False
    actor_id = current.entity_id
    caster_zone = live.actor_zone.get(actor_id)

    def _reaches(reactor: Combatant) -> bool:
        range_ft = counterspell.range.value
        reactor_zone = live.actor_zone.get(reactor.entity_id)
        if range_ft is None or reactor_zone is None or caster_zone is None:
            return True  # no geometry ⇒ no penalty (engine-wide convention)
        return _in_range_with_los(live.topology, reactor_zone, caster_zone, int(range_ft))

    def _eligible(reactor: Combatant, pending: _PendingReaction) -> bool:
        return _readied_cast_eligible(live, reactor, pending) and _reaches(reactor)

    popped = _pop_pending_reaction(
        live, "cast_spell", triggering_actor_id=actor_id, eligible=_eligible
    )
    if popped is None:
        popped = next(
            (
                chosen
                for c in list(live.initiative)
                if _is_enemy(live, c.entity_id, actor_id)
                and _reaches(c)
                and _combatant_can_see(live, c, current)
                and (
                    chosen := _chosen_reaction(
                        live,
                        c.entity_id,
                        counterspell.slug,
                        trigger="cast_spell",
                        triggering_actor_id=actor_id,
                        triggering_spell_id=spell_id,
                    )
                )
            ),
            None,
        )
    if popped is None:
        return False
    reactor = _find_combatant(live, popped.owner_id)
    if reactor is None:
        return False
    save_activity = next((a for a in counterspell.activities if isinstance(a, SaveActivity)), None)
    if save_activity is None:
        return False

    # Counterspell is paid for (a slot, or its slotless cast) whether or not
    # it succeeds — only the INTERRUPTED spell's slot is preserved, below.
    for idx, c in enumerate(live.initiative):
        if c.entity_id == reactor.entity_id:
            live.initiative[idx] = c.model_copy(update={"reaction_available": False})
            break
    cs_level = popped.slot_level if popped.slot_level is not None else counterspell.level
    if counterspell.level > 0:
        _pay_for_cast(live, reactor, counterspell, cs_level)

    _emit(
        live,
        ReactionTriggered(
            actor_id=reactor.entity_id,
            reaction_name=counterspell.slug,
            trigger_event_uuid="",
        ),
    )
    _emit_spell_cast(live, reactor.entity_id, counterspell, cs_level)

    reactor_spellcasting_ability = _spellcasting_ability_for(reactor, counterspell.slug)
    payload = _build_hydration_payload(live, caster=reactor)
    actx = build_activity_context(
        reactor,
        [current],
        rng=live.rng,
        event_emitter=_resolution_emitter(live, reactor),
        slot_level=cs_level,
        base_spell_level=counterspell.level,
        spellcasting_ability=reactor_spellcasting_ability,
        concentration=False,
        source_passive_effects=list(counterspell.passive_effects),
        effect_source=EffectSource(kind="spell", id=counterspell.slug, name=counterspell.name),
        # Monster/reaction paths don't delegate casts yet — PC-path
        # delegation lives in _build_cast_spell_book; extending it here is a
        # recorded follow-up.
        spell_book={},
        passive_damage_modifiers=payload["passive_damage_modifiers"],
        save_modifiers=payload["save_modifiers"],
        check_modifiers=payload["check_modifiers"],
        d20_test_penalty=payload["d20_test_penalty"],
        target_distance_ft=_target_distance_map(live, reactor.entity_id, [current]),
        # C15: is_proficient_attack left on default (True) — Counterspell
        # resolves a SaveActivity, never an AttackActivity with a fetched
        # Weapon, so the proficiency gate never applies here.
        attacker_grappler_id=_condition_source_entity(live, reactor, "grappled"),
        legendary_resistance_armed=payload["legendary_resistance_armed"],
        legendary_resistances_remaining_by_entity=payload[
            "legendary_resistances_remaining_by_entity"
        ],
        undead_fortitude_holds=live.undead_fortitude_holds,
    )
    pre_event_count = len(live.event_log)
    resolve_activity(save_activity, actx, weapon=None)
    _sync_legendary_resistance(live, pre_event_count)
    save_events = [
        ev
        for ev in live.event_log[pre_event_count:]
        if isinstance(ev, SaveRolled) and ev.target_id == current.entity_id
    ]
    succeeded = save_events[-1].succeeded if save_events else True
    if succeeded:
        return False

    _emit(live, CastFailed(actor_id=actor_id, spell_id=spell_id, reason="countered"))
    return True


async def _dispatch_turn_nonending_intent(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> bool:
    """Dispatch the turn-non-ending intents; return ``True`` when handled.

    SRD §Action Economy — these intents keep the actor on turn (no
    ``_end_turn_and_advance``); the actor may follow with another intent:

    * ``move_mark`` — SRD §Hunter's Mark: *"If the target drops to 0 Hit
      Points before this spell ends, you can take a Bonus Action to move
      the mark to a new creature you can see within range."* A narrow seam:
      no IR evaluation, no slot consumption, no concentration re-check.
    * ``move`` — SRD §Movement: walk the cheapest legal route to
      ``target_zone_id``, paying each step from the per-turn movement budget
      (movement is interleaved with Actions / Bonus Actions). Rejections emit
      ``MoveFailed`` without mutating budget or position.
    * ``dash`` — SRD §Dash: spend the Action (or, with Cunning Action, the
      Bonus Action) to add ``base_speed`` to the movement
      budget. Rejections raise ``IntentRejectedError("no_action_economy")``.
    * ``disengage`` — SRD §Disengage: spend the Action (or, with Cunning
      Action, the Bonus Action); movement provokes
      no Opportunity Attacks for the rest of the turn. Like Dash, keeps
      the actor on turn so a same-turn Disengage→Move sequence works
      (this closes the turn-ending fall-through where
      "disengage" fell through to the generic Action tail that
      unconditionally calls ``_end_turn_and_advance``).
    * ``drop_concentration`` — SRD §Concentration: end Concentration
      voluntarily at any time, no action required. Touches no budget and
      keeps the actor on turn.
    * ``hide`` — SRD §Actions in Combat, Hide: gate on cover/obscurement,
      roll a DC 15 Dexterity (Stealth) check, grant Invisible on success.
      Touches NO Action-economy budget (see
      ``_handle_hide``'s docstring for the divergence from strict SRD
      cost) and keeps the actor on turn.
    * ``stand_up`` — SRD 5.2 Prone, Restricted Movement: spend half Speed
      (rounded down) of movement to end Prone. Touches NO Action/Bonus
      Action budget — movement only — and keeps the actor on turn.
    """
    routed = _cunning_action_intent(current, intent)
    if routed is not None:
        return await _dispatch_turn_nonending_intent(live, current, routed)
    if intent.intent_type == "move_mark":
        await _handle_move_mark(live, current, intent)
        return True
    if intent.intent_type == "move":
        _handle_move(live, current, intent)
        return True
    if intent.intent_type == "dash":
        _handle_dash(live, current, intent)
        return True
    if intent.intent_type == "disengage":
        _handle_disengage(live, current, intent)
        return True
    if intent.intent_type == "drop_concentration":
        _handle_drop_concentration(live, current, intent)
        return True
    if intent.intent_type == "hide":
        _handle_hide(live, current, intent)
        return True
    if intent.intent_type == "stand_up":
        _handle_stand_up(live, current, intent)
        return True
    return False


def _pc_attack_context_kwargs(
    live: _LiveCombat,
    current: Combatant,
    geometry_targets: list[Combatant],
    *,
    base_weapon: Weapon | None,
    weapon: Weapon | None,
    payload: dict[str, Any],
    cover_origin: str | None = None,
) -> dict[str, Any]:
    """The ``build_activity_context`` keyword block a character's resolution
    shares between its on-turn intent (``submit_player_intent``) and its
    opportunity attack (``_resolve_opportunity_attack``): every argument that
    depends on the attacker, its targets (``geometry_targets``), the weapon it
    swings (``base_weapon`` as fetched, ``weapon`` with its enchantments) and
    the hydration ``payload`` — never on the intent. ``cover_origin`` is an
    area's point of origin, ``None`` for the attacker's own cell."""
    target_unseen, attacker_unseen_by = _target_visibility_maps(live, current, geometry_targets)
    attacker_invisibility_pierced_by, target_invisibility_pierced = _invisibility_pierced_maps(
        live, current, geometry_targets
    )
    return {
        "on_hit_extra_damage": _on_hit_extra_damage(live, current.entity_id),
        "passive_damage_modifiers": payload["passive_damage_modifiers"],
        "save_modifiers": payload["save_modifiers"],
        "check_modifiers": payload["check_modifiers"],
        "d20_test_penalty": payload["d20_test_penalty"],
        # The degenerate case where an area's point of origin coincides with
        # the target's own cell (a small sphere centred on the lone creature
        # it affects) is handled inside ``_target_cover_map`` itself.
        "target_cover": _target_cover_map(
            live, current.entity_id, geometry_targets, origin_cell=cover_origin
        ),
        "target_distance_ft": _target_distance_map(live, current.entity_id, geometry_targets),
        # SRD 5.2 §Actions in Combat — Dodge: per-target dodge-benefit flag
        # folded into attack disadvantage (attack.py). C16b: *"any attack roll
        # made against you has Disadvantage if you can see the attacker"* —
        # the dodging target must also see THIS attacker (``current``).
        "target_dodging": {
            t.entity_id: _dodge_benefit_active(live, t) and _combatant_can_see(live, t, current)
            for t in geometry_targets
        },
        # SRD 5.2 §Actions in Combat — Help, Assist an Attack Roll:
        # per-target ally-of-attacker Help grant folded into attack
        # advantage (attack.py); the one-use pop fires after resolution.
        "target_help_advantage": _target_help_advantage_map(
            live, current.entity_id, geometry_targets
        ),
        "attacker_grappler_id": _condition_source_entity(live, current, "grappled"),
        "target_unseen": target_unseen,
        "attacker_unseen_by": attacker_unseen_by,
        "attacker_invisibility_pierced_by": attacker_invisibility_pierced_by,
        "target_invisibility_pierced": target_invisibility_pierced,
        # SRD 5.2 Frightened line-of-sight gate (C16b): PRE-RESOLVED
        # attacker-own-perception flag.
        "attacker_fear_source_in_sight": _fear_source_in_sight(live, current),
        # The caster's ScaleValue magnitudes + class levels, pre-resolved at
        # the seam (loader access here): ``@scale.*`` /
        # ``@classes.<class>.levels`` formula tokens read these carriers.
        "scale_values": _scale_values_of(current),
        "class_levels": _class_levels(current),
        # SRD 5.2 Martial Arts: PRE-RESOLVED (armor/Shield + the granted
        # feature) — ``attack.py`` still gates per swing on the weapon being
        # unarmed or a Monk weapon.
        "martial_arts": _martial_arts_active(current),
        # SRD §Advantage / §Sneak Attack — the caster's own active effects
        # (attacker-side advantage flags) plus the two Sneak Attack sidecars:
        # the per-turn "spent" gate rebuilt from the live Combatant flag, and
        # the per-target ally-adjacent predicate (a spatial read owned here,
        # not in the pure resolver).
        "active_effects": tuple(live.active_effects.get(current.entity_id, [])),
        "sneak_attack_spent": {current.entity_id: current.sneak_attack_spent_this_turn},
        "sneak_attack_ally_adjacent": _sneak_ally_adjacent_map(live, current, geometry_targets),
        # SRD 5.2 Savage Attacker: the per-turn use, rebuilt from the live
        # Combatant flag (``_record_savage_attacker_spent`` writes it back).
        "savage_attacker_spent": {current.entity_id: current.savage_attacker_spent_this_turn},
        # SRD 5.2 Grappler: which targets this attacker grapples.
        "target_grappled_by_attacker": _grappled_by_map(live, current, geometry_targets),
        # SRD 5.2 §Weapon Proficiency (C15) — real gate: proficient iff
        # ``current.weapon_proficiencies`` is the unset sentinel (host never
        # opted in) or the weapon's category/slug is listed; ``True`` for a
        # ``None`` weapon.
        "is_proficient_attack": _is_proficient_with_weapon(current, weapon),
        # SRD 5.2 §Range — per-target "beyond normal range" flag
        # folded into attack disadvantage (attack.py, "range:long").
        "target_beyond_normal_range": _target_beyond_normal_range_map(
            live, current.entity_id, weapon, geometry_targets
        ),
        # SRD 5.2 "Ranged Attacks in Close Combat": per-ATTACKER
        # flag folded into attack disadvantage (attack.py, "ranged_in_melee")
        # for an effectively-ranged attack.
        "attacker_ranged_in_melee": _hostile_adjacent_to_attacker(live, current),
        # SRD 5.2 §Weapon Mastery — Vex / Sap: PRE-RESOLVED
        # per-target vex-grant / per-attacker sap-mark flags, mirroring the
        # Help geometry above. The one-use pops fire after resolution.
        "attacker_vex_advantage": _attacker_vex_advantage_map(
            live, current.entity_id, geometry_targets
        ),
        "attacker_sapped": current.entity_id in live.sap_marks,
        # C18 §Monster action economy — Legendary Resistance sidecars:
        # a PC attack/cast/item/feature can force a save on a monster
        # target holding a pre-armed conversion.
        "legendary_resistance_armed": payload["legendary_resistance_armed"],
        "legendary_resistances_remaining_by_entity": payload[
            "legendary_resistances_remaining_by_entity"
        ],
        # C18 §Monster action economy — Undead Fortitude
        # write-back handshake (see ``_LiveCombat.undead_fortitude_holds``):
        # the live object itself, never a copy.
        "undead_fortitude_holds": live.undead_fortitude_holds,
        "weapon_enchantment_to_hit": _weapon_enchantment_to_hit(current, base_weapon, weapon),
        # SRD 5.2 stat-block trait "Pack Tactics" holds whichever entry point
        # drives its bearer: a form's (C21) or a host-driven monster's.
        # ``attack.py`` applies it only to an attacker carrying the trait.
        "pack_tactics_ally_adjacent": _pack_tactics_map(live, current, geometry_targets),
    }


async def submit_player_intent(
    handle: CombatHandle,
    actor_id: str,
    intent: PlayerIntent,
) -> None:
    """Accept a PC intent for the current turn, validate it, resolve it.

    Validation:
      - ``actor_id`` must be in the live combat's initiative order
      - it must currently be ``actor_id``'s turn
      - combat must not have ended

    On success: emit ``IntentSubmitted``, fetch the typed entity for the
    intent from the lib loader, and walk its activities through the per-kind
    resolvers under ``activities``, emitting the resulting
    ``CombatEvent`` stream.

    Every accepted intent, of every type, emits exactly one
    ``IntentSubmitted`` for ``actor_id``, before any other event of the call.
    A refused one emits none: it raises ``IntentRejectedError``, or emits one
    ``CastFailed`` / ``AttackFailed`` / ``MoveFailed`` as its only event, with
    nothing spent. Accepted is not successful: a cast that is countered, finds
    no spell slot, names too many or unknown targets or asks for a Ritual emits
    ``CastFailed`` after its ``IntentSubmitted``, its casting time spent.
    """
    live = _get_live(handle)
    current = _validate_intent_preconditions(live, handle, actor_id, intent=intent)
    live.submitted_intent = intent
    try:
        await _resolve_player_intent(live, current, actor_id, intent)
    finally:
        live.submitted_intent = None


async def _resolve_player_intent(
    live: _LiveCombat, current: Combatant, actor_id: str, intent: PlayerIntent
) -> None:
    """Refuse or resolve an ``intent`` whose actor may act now: the body of
    ``submit_player_intent``."""
    _reject_knock_out_not_melee(live, current, intent)
    _reject_ready_that_never_fires(intent)

    # Turn-non-ending intents (move_mark / move / dash) dispatch through
    # their dedicated handlers and keep the actor on turn — see
    # ``_dispatch_turn_nonending_intent``'s docstring for the SRD framing
    # of each.
    if await _dispatch_turn_nonending_intent(live, current, intent):
        # The actor keeps its turn — unless an opportunity attack on its move
        # made it leave the initiative order.
        _hand_off_departed_turn(live)
        return

    # USE_FEATURE — resolve the feature to its single concrete activity BEFORE
    # any action-economy budget is consumed. A refused feature (out of
    # repertoire, no activity, none selected, not resolvable in combat) emits
    # ``CastFailed`` with its reason and the turn stays untouched: no Bonus
    # Action / Action spent, no IntentSubmitted emitted, turn preserved.
    feature_invocation: _FeatureInvocation | None = None
    if intent.feature_id:
        resolved_feature = _intent_feature_invocation(live, current, intent)
        if isinstance(resolved_feature, str):
            _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason=resolved_feature))
            return
        feature_invocation = resolved_feature

    # SRD §Limited-Use Features / §Item Charges — a capped feature
    # (Second Wind) rejects when its per-rest uses are exhausted with no
    # intervening rest; a capped item (Pipes of Haunting) rejects when its
    # charge pool cannot cover this invocation's cost. Checked BEFORE any
    # budget consumption (mirroring the bonus-action gate): a rejected
    # invocation spends no Action/Bonus Action. The matching spend is
    # recorded only once the invocation is committed to resolving (below).
    if _gate_feature_and_item_uses(live, actor_id, intent, feature_invocation):
        return

    # SRD §Action Economy — classify the action cost BEFORE emitting
    # IntentSubmitted so a budget-exhausted intent doesn't pollute the
    # event log with a half-completed cast. Cast spells consult their
    # asset's typed ``casting_time.unit`` (ACTION / BONUS / REACTION);
    # non-cast intents (attack, dash, etc.) are always Actions on this
    # path. Reactions never come through here — they arrive via a future
    # off-turn intent path; treat REACTION as a routing error and surface
    # it as CastFailed.
    #
    # Reactions don't have a dedicated off-turn intent path yet (deferred
    # to the reaction-flow piece). Until then submit_player_intent is the
    # only ingress; consume ``reaction_available`` and otherwise advance
    # the turn like an Action so existing reaction-spell scenarios keep
    # working. The proper off-turn path will reject reactions through
    # this entrypoint.
    action_cost = _classify_action_cost(intent, feature_invocation)
    cast_spell_for_timing = action_cost.cast_spell_for_timing
    is_bonus_action = action_cost.is_bonus_action
    is_reaction_cast = action_cost.is_reaction_cast

    # What pays for an attack's swing — the Attack action, the Light property's
    # extra attack, a Flurry of Blows strike or Martial Arts' Bonus Unarmed
    # Strike — is classified BEFORE the economy gate, which routes each funding
    # (``_intent_economy_failure``). An attack that looks like a Light extra
    # attack but fails one of its gates is an Attack-action swing; with
    # ``attacks_remaining`` spent, that gate's turn-keeping
    # ``AttackFailed(reason="no_action_economy")`` rejects it. The weapon is
    # fetched once, here, and the Loading gate below reuses it.
    attack_weapon = (
        get_lib_loader().get_weapon(intent.weapon_id)
        if intent.intent_type == "attack" and intent.weapon_id
        else None
    )
    if attack_weapon is not None:
        attack_weapon = _wielded(attack_weapon, current)
    funding = _classify_attack_funding(
        current,
        intent,
        attack_weapon,
        repeats_construct=_repeated_construct(live, current, intent) is not None,
    )

    # Pre-resolution reject gates — each checked BEFORE any action budget is
    # consumed, so a rejection spends no Action/Bonus Action/slot and leaves
    # the turn untouched. Order matters: spell range (SRD §Spell Range) -> weapon reach
    # (SRD §Weapon Reach / Range) -> Loading one-shot-per-turn cap (SRD 5.2
    # Loading) -> Charmed target (SRD 5.2 "You can't attack the charmer or
    # target the charmer with damaging abilities or magical effects") ->
    # pre-slot ``target_invalid`` (Hellish Rebuke's fixed target, SRD
    # §Hellish Rebuke) -> an area's own refusals (``_area_target_failure``: an
    # unaimed Cone/Line/Cube, an exclusion where there is no choice, a counted
    # area's bad names) -> a second Action Surge this turn (SRD 5.2 "only once
    # on a turn") -> a feature activity's named creature missing, absent, dead
    # or its user where the SRD says "another" (``_feature_target_failure``) ->
    # a Bardic Inspiration on a creature holding a die -> an attack redeeming a
    # die it cannot roll -> an allowlisted conjuration's own refusals
    # (``_conjuration_gate_failure``) -> a teleport's destination
    # (``_teleport_failure``) -> a feature activity's own refusals
    # (``_feature_activity_failure``: Font of Magic's slot level and slot, Lay
    # on Hands' Remove Poison target) -> a cast or an item use naming a spell or
    # item the dataset does not hold (``_unknown_content_failure``) -> an attack
    # with nothing to roll (``_no_attack_failure``) -> a cast or item use whose
    # formulas cannot be evaluated (``_unresolvable_formula_failure``) -> a cast
    # nothing can pay for, or a Ritual (``_uncastable_failure``) -> more named
    # creatures than a counted spell affects (``_over_count_targets_failure``).
    # The first gate whose failure-builder returns a non-``None`` event wins; that
    # event is emitted and the intent is rejected.
    pre_resolution_gates: tuple[Callable[[], CombatEvent | None], ...] = (
        lambda: _spell_out_of_range_failure(live, actor_id, intent, cast_spell_for_timing),
        lambda: _attack_out_of_range_failure(live, actor_id, intent),
        lambda: _loading_weapon_already_fired_failure(current, actor_id, intent, attack_weapon),
        lambda: _charmed_target_failure(live, actor_id, current, intent),
        lambda: _cast_target_invalid_failure(live, current, actor_id, intent),
        lambda: _stabilizing_failure(live, actor_id, intent),
        lambda: _area_target_failure(live, current, actor_id, intent, feature_invocation),
        lambda: _action_surge_failure(current, intent),
        lambda: _feature_target_failure(live, actor_id, intent, feature_invocation),
        lambda: _bardic_inspiration_target_failure(live, actor_id, intent),
        lambda: _granted_die_failure(live, current, intent),
        lambda: _conjuration_gate_failure(live, current, intent),
        lambda: _teleport_failure(live, current, intent, feature_invocation),
        lambda: _feature_activity_failure(live, current, intent),
        lambda: _feature_out_of_range_failure(live, actor_id, intent, feature_invocation),
        lambda: _feature_damage_type_failure(current, intent, feature_invocation),
        lambda: _second_exhalation_failure(live, current, intent),
        lambda: _unknown_content_failure(current, intent),
        lambda: _no_attack_failure(current, intent),
        lambda: _unresolvable_formula_failure(live, current, intent),
        lambda: _uncastable_failure(live, current, intent),
        lambda: _over_count_targets_failure(live, current, intent),
    )
    for build_pre_resolution_failure in pre_resolution_gates:
        failure = build_pre_resolution_failure()
        if failure is not None:
            _emit(live, failure)
            return

    action_economy_failure = _intent_economy_failure(current, intent, action_cost, funding)
    if action_economy_failure is not None:
        _emit(live, action_economy_failure)
        return

    # SRD 5.2 §Actions in Combat — Help, Assist an Attack Roll: "an enemy
    # within 5 feet of you". Gate BEFORE any budget is consumed — same
    # placement discipline as the ``pre_resolution_gates`` tuple above (spell
    # range / weapon reach / Charmed / cast target_invalid), so a rejected
    # Help spends no Action and leaves the turn untouched. Split out (like
    # ``_set_dodging``) purely to keep this dispatcher's cyclomatic
    # complexity under the lint ceiling.
    _reject_invalid_help_target(live, actor_id, intent)

    # SRD 5.2 Unarmed Strike — Grapple: same reach-gate placement discipline
    # as Help above. Split out purely to keep this dispatcher's cyclomatic
    # complexity under the lint ceiling.
    _reject_invalid_grapple_target(live, actor_id, intent)

    # SRD 5.2 Unarmed Strike — Shove: same reach-gate placement discipline
    # as Grapple above.
    _reject_invalid_shove_target(live, actor_id, intent)

    # SRD 5.2 "Ending a Grapple" — an ``escape_grapple`` intent from an actor
    # that nothing holds has nothing to escape from. Gated BEFORE any budget is
    # consumed, same placement discipline as every other pre-budget target gate
    # above.
    intent = _named_escape(live, current, intent)

    # Consume the budget now: what ``funding`` names for an attack, the
    # classified Action / Bonus Action / Reaction otherwise. ``current`` is
    # refreshed so the turn-advance branch below sees the spend.
    current = _consume_intent_budget(
        live, actor_id, current, intent, action_cost, funding, attack_weapon
    )

    _emit(
        live,
        IntentSubmitted(
            actor_id=actor_id,
            intent_type=intent.intent_type,
            spell_id=intent.spell_id,
            target_id=intent.target_id,
            item_id=intent.item_id,
            feature_id=intent.feature_id,
        ),
    )

    # SRD §Actions in Combat — Dodge / Help / Unarmed Strike Grapple/Shove /
    # "Ending a Grapple". Every one is Action-cost (already spent above),
    # resolves no activities of its own, and ends the turn immediately; each
    # target/actor-state gate already ran before any budget was touched
    # (``_reject_invalid_help_target`` / ``_reject_invalid_grapple_target`` /
    # ``_reject_invalid_shove_target`` / ``_named_escape``). Collapsed into
    # one dispatch call — see ``_dispatch_simple_turn_ending_intent``'s
    # docstring.
    if _dispatch_simple_turn_ending_intent(live, current, actor_id, intent):
        return

    # SRD §Ready — a "ready" intent pre-arms the pending-reaction queue
    # (docs/dev/reaction-queue.md): the Action is spent NOW (the budget
    # consumption above), the Reaction later, when the trigger fires.
    # Registration draws no dice and resolves no activities; the generic
    # tail below advances the turn exactly as for any other Action. No-op
    # for every other intent type (guard inside the helper).
    _register_pending_reaction(live, actor_id, intent)

    # SRD §Reactions — a 1-reaction-class cast consumes the actor's
    # reaction. Emit ReactionTriggered so downstream consumers (UI,
    # reaction-pool accounting, future off-turn polling) can observe the
    # spend. ``trigger_event_uuid`` is empty until a proper trigger model
    # threads the originating event UUID through.
    if is_reaction_cast:
        _emit(
            live,
            ReactionTriggered(
                actor_id=actor_id,
                reaction_name=intent.spell_id or "",
                trigger_event_uuid="",
            ),
        )

    # SRD 5.2 Counterspell — drain a pending "cast_spell" reaction BEFORE the
    # slot is spent, so an interrupted caster keeps it (docs/dev/reaction-queue.md,
    # "Slot-consumption redesign"). True when the cast was countered: what it was
    # cast with is wasted, and the turn has ended or goes on already.
    if _drain_counterspell_reaction(live, current, intent, action_cost):
        return

    slot_spent = _spend_spell_slot(live, current, intent)

    # C17 — ``SpellCast`` metadata event (component/material/ritual bookkeeping,
    # never enforced). Emitted right after the slot gate passes so it is
    # ordered before any resolution events (damage, saves, ...) the cast produces.
    _emit_spell_cast_for_on_turn_intent(live, actor_id, intent)

    # SRD §Limited-Use Features — every action-economy / slot gate has
    # passed and the invocation is now committed to resolving; record the spend on
    # the caster's per-rest use counter so a later same-rest invocation rejects
    # above. The early gate rejects an over-cap invocation before reaching here, so
    # this only increments a within-cap use (no-op for uncapped / non-feature intents).
    _record_capped_feature_use(live, actor_id, intent.feature_id, feature_invocation)

    # SRD 5.2 Rage — a committed Bonus-Action extension, read by this turn's
    # ``engine:rage-extension`` hook.
    _record_rage_extension(live, actor_id, feature_invocation)
    _end_concentration_on_rage(live, actor_id, intent, feature_invocation)

    # SRD 5.2 Wild Shape — a committed Bonus-Action leave ends the form (no-op
    # for every other intent).
    _leave_wild_shape(live, actor_id, feature_invocation)

    # SRD 5.2 Flurry of Blows — the committed invocation owes the monk its
    # Unarmed Strikes (no-op for every other intent).
    _grant_flurry_strikes(live, actor_id, intent)

    # SRD 5.2 Action Surge — the committed surge adds the extra action (no-op
    # for every other intent).
    _grant_action_surge(live, actor_id, intent)

    # Font of Magic's slots and points, Lay on Hands' Remove Poison (no-op for
    # every other intent).
    _apply_feature_resources(live, current, intent)

    # SRD §Item Charges — the item-charge gate above has passed; commit the
    # spend on the actor's per-rest charge counter (no-op for uncapped /
    # non-use_item intents). ``@item.uses.value`` reads the pool before it.
    item_uses_remaining = _item_uses_remaining(live, actor_id, intent)
    _record_item_charge_spend(live, actor_id, intent)

    # ── Typed-Activity resolution ─────────────────────────────────
    #
    # Fetch the typed entity for the intent's kind from the lib loader and
    # collect the activities the resolver will walk. This is the sole PC
    # resolution path.
    aimed_at = _find_combatant(live, intent.target_id) if intent.target_id else None
    resolved = _resolve_intent_activities(
        intent,
        feature_invocation,
        current,
        stat_block_slug=_current_stat_block_slug(live, current.entity_id),
        target_type=aimed_at.creature_type if aimed_at is not None else None,
    )
    activities = resolved.activities
    cast_spell = resolved.cast_spell
    fetched_weapon = _enchanted_weapon(live, current, resolved.fetched_weapon)
    spellcasting_ability = resolved.spellcasting_ability

    # SRD 5.2 §Areas of Effect — an intent whose save, damage or heal activity
    # carries a template resolves against the creatures that area affects
    # (``_area_targets``); any other intent resolves against its named target.
    targets = _resolve_targets(live, current, intent, activities, cast_spell)

    # SRD §Reactions — drain any pending target-owned reactions (Shield)
    # BEFORE the sidecar projection below, so a just-applied reaction effect
    # (Shield's +5 AC) folds into this very resolution's hydration payload.
    # Returns the target ids whose reaction fired against a
    # Magic Missile trigger — needed for the carve-out injection below.
    shielded_vs_magic_missile = _drain_pre_resolution_reactions(live, current, intent, targets)

    # The orchestrator already owns the per-entity passive sidecars; project
    # them once and hand the two dicts ``build_activity_context`` needs in
    # (it stays pure — no orchestrator import, no double-compute).
    payload = _build_hydration_payload(live, caster=current)

    # SRD Shield — *"...and you take no damage from Magic Missile."* Inject
    # the transient, spell-slug-scoped force carve-out into THIS payload only
    # (rebuilt fresh per resolution; nothing persists). No-op for an empty
    # set (guard inside the helper).
    _apply_magic_missile_shield_carveout(payload, shielded_vs_magic_missile)

    pre_event_count = len(live.event_log)

    # SRD 5.2 Spiritual Weapon — a construct's Bonus-Action repeat resolves
    # here, after the target's readied reactions drained (no-op otherwise).
    _resolve_construct_attack_intent(live, current, intent)

    actx: ActivityResolutionContext | None = None

    if not activities:
        # A spell or item with no activities, or a non-resolving intent kind.
        # Emit nothing, but log the loss — never a silent no-op. (Unknown
        # content was refused before anything was spent:
        # ``_unknown_content_failure``, ``_no_attack_failure``.)
        if intent.intent_type == "cast_spell" and intent.spell_id:
            _LOGGER.warning("activity_resolution_empty slug=%s", intent.spell_id)
        elif intent.intent_type == "use_item" and intent.item_id:
            _LOGGER.warning("activity_resolution_empty slug=%s", intent.item_id)
    else:
        # SRD 5.2 §Weapon Mastery — Cleave: the once-per-turn
        # gate + the deterministic second target, both pre-resolved here
        # (spatial + per-turn state are orchestrator-owned); ``attack.py``
        # chains the extra roll only when BOTH are set. ``None``/False for
        # every non-cleave weapon and non-attack intent. Single-target
        # distance read (weapon attacks resolve against one primary target).
        _primary_distance_ft = (
            _target_distance_map(live, current.entity_id, targets).get(targets[0].entity_id)
            if targets
            else None
        )
        cleave_available = _cleave_available(current, fetched_weapon, _primary_distance_ft)
        cleave_candidate = (
            _cleave_candidate(live, current, fetched_weapon, targets) if cleave_available else None
        )
        # Every PER-TARGET sidecar is built
        # over the primary targets PLUS the cleave candidate, so the chained
        # roll sees the candidate's own full SRD geometry (visibility, cover,
        # distance, range tier, Dodge, Help, Vex) through the same
        # ``_attack_roll_sources`` path as a main swing. ``ctx.targets``
        # itself stays the PRIMARY list — damage / effects / turn-state
        # writebacks never treat the candidate as a primary target. The
        # Help/Vex one-use pops also walk this list: a chained
        # ``AttackRolled`` against the candidate consuming a Help or Vex
        # grant held against IT is SRD-correct ("the next attack roll
        # against that creature").
        geometry_targets: list[Combatant] = (
            [*targets, cleave_candidate] if cleave_candidate is not None else targets
        )
        # SRD 5.2 Versatile property — the attacker's declared
        # two-handed grip (``intent.two_handed``) applies only when the
        # weapon carries VERSATILE AND this swing is an actual melee attack
        # (not a Thrown weapon being thrown at range, per
        # ``_versatile_grip_applies``). Single-target-distance read: weapon
        # attacks resolve against one primary target, so the first entry's
        # distance stands in for "this swing's" distance.
        use_versatile_damage = intent.two_handed and _versatile_grip_applies(
            fetched_weapon, _primary_distance_ft
        )
        actx = build_activity_context(
            current,
            targets,
            rng=live.rng,
            event_emitter=_resolution_emitter(live, current),
            slot_level=intent.slot_level,
            base_spell_level=cast_spell.level if cast_spell is not None else None,
            spellcasting_ability=spellcasting_ability,
            concentration=cast_spell.concentration if cast_spell is not None else False,
            source_passive_effects=resolved.source_passive_effects,
            effect_source=resolved.effect_source,
            activity_source_id=intent.weapon_id or intent.stat_block_action_id,
            # ``spell_book`` is the Foundry-uuid → Spell map a ``CastActivity``
            # delegates through (scroll/wand casting a referenced spell) — the
            # real uuid→Spell resolution over THIS invocation's own resolved
            # activities. A miss is not silent: ``resolve_cast``
            # (activities/cast.py) logs ``cast_spell_unresolved uuid=...`` at
            # WARNING and returns.
            spell_book=_build_cast_spell_book(activities),
            # SRD §Casting a Spell at a Higher Level — a charges_to_spend
            # ``use_item`` upcast forces the delegated cast to the level the
            # extra charges paid for; ``None`` (the common case) lets
            # ``resolve_cast`` fall through to the wrapper's own/base level.
            cast_level_override=_item_cast_level_override(intent),
            # SRD 5.2 Bardic Inspiration: the die THIS attack asks to redeem
            # (``PlayerIntent.redeem_granted_die``), sized from the granting
            # bard now — ``None`` for every non-attack intent and an attack
            # that asks for none.
            granted_die=_redeemed_die(live, current, intent),
            potent_cantrip=(
                cast_spell is not None
                and cast_spell.level == 0
                and _POTENT_CANTRIP in _granted_feature_slugs(current)
            ),
            # A feature's or an item's save activity states its own DC; the
            # caster's spell DC is a spell's (and an item cast's) alone.
            activities_state_own_dc=bool(intent.feature_id) or intent.intent_type == "use_item",
            item_user_abilities=resolved.item_user_abilities,
            item_spell_modifier=resolved.item_spell_modifier,
            item_uses_remaining=item_uses_remaining,
            # SRD 5.2 Light: the extra attack adds no positive ability modifier —
            # unless Two-Weapon Fighting: "you can add your ability modifier to
            # the damage of that attack if you aren't already adding it".
            suppress_positive_ability_damage_mod=(
                funding == "light_offhand" and "two-weapon-fighting" not in current.fighting_styles
            ),
            # SRD 5.2 Versatile property — see
            # ``use_versatile_damage`` computation above.
            use_versatile_damage=use_versatile_damage,
            # SRD 5.2 §Weapon Mastery — Cleave: see the
            # ``cleave_available`` / ``cleave_candidate`` computation above.
            # The monster site does not thread these: a monster attack
            # carries no ``Weapon``, so it can never cleave today.
            cleave_available=cleave_available,
            cleave_candidate=cleave_candidate,
            # SRD 5.2 Lay on Hands — the ``@scaling`` token this resolution's
            # formulas see: the pool points drawn, set only when the resolved
            # feature activity scales its own-pool cost by amount.
            scaling_value=(
                feature_invocation.scaling_value if feature_invocation is not None else None
            ),
            conjuration=_conjuration_carrier(live, current, intent),
            # A stat-block command (C21) rolls at the stat block's
            # own scores and Proficiency Bonus.
            stat_block_magnitudes=(
                _own_attack_magnitudes_of(live, current) if intent.stat_block_action_id else None
            ),
            # SRD 5.2 Knocking Out a Creature — the attacker's choice, for its
            # own ``attack`` only (``_reject_knock_out_not_melee`` vetted it).
            knock_out=intent.knock_out and intent.intent_type == "attack",
            knock_out_exempt_ids=frozenset(live.summons),
            damage_type_choices=_feature_damage_type_choices(current, intent, feature_invocation),
            healing_minimums=_feature_healing_minimums(intent, feature_invocation),
            **_pc_attack_context_kwargs(
                live,
                current,
                geometry_targets,
                base_weapon=resolved.fetched_weapon,
                weapon=fetched_weapon,
                payload=payload,
                # SRD 5.2 §Cover — an area of effect measures cover from its
                # point of origin, which for a target-origin template is NOT the
                # caster's cell. ``None`` for every non-AoE cast/attack ⇒ the
                # caster's cell.
                cover_origin=_area_cover_origin(live, current.entity_id, intent, activities),
            ),
        )
        actx = replace(
            actx,
            hit_reaction=_shield_reaction(live, current),
            willing_ids=frozenset(intent.willing_target_ids),
            healing_bonus=(
                _LIFE_HEALING + slot_spent
                if slot_spent and _DISCIPLE_OF_LIFE in _granted_feature_slugs(current)
                else 0
            ),
            healing_is_shared=intent.spell_id in _SHARED_HEALING,
            variables=(
                actx.variables | {"in_crit": 1}
                if cast_spell is not None
                and follows_a_hit(cast_spell)
                and any(
                    hit.is_crit and hit.target_id == intent.target_id
                    for hit in _last_hits(live, actor_id)
                )
                else actx.variables
            ),
        )
        with _simultaneous_volley(
            live, simultaneous=_strikes_simultaneously(intent, activities, cast_spell)
        ):
            for activity in activities:
                resolve_activity(activity, actx, weapon=fetched_weapon)
        _bless_healer(live, current, slot_spent, pre_event_count)
        _drain_life(live, current, intent, pre_event_count)
        command = _stat_block_action(
            _current_stat_block_slug(live, actor_id), intent.stat_block_action_id
        )
        if command is not None:
            _apply_action_outcome(live, current, command[1], actx, pre_event_count)

        # SRD 5.2 Bardic Inspiration — a die rolled this resolution is spent.
        _expend_granted_die(live, current, actx)

        # SRD 5.2 §Actions in Combat — Help: one-use pop. If this attack
        # landed against a target the caster's Help grant was folded onto
        # (``target_help_advantage`` above), spend exactly ONE matching
        # helper's grant now that the roll has happened.
        _pop_help_grant(live, current.entity_id, geometry_targets, pre_event_count)

        # SRD 5.2 §Weapon Mastery — Vex / Sap: spend the
        # one-use grants/marks that PRE-EXISTED this resolution and were
        # CONSUMED by an attack roll this resolution (mirrors the Help pop
        # immediately above) BEFORE folding any NEW procs THIS resolution
        # produced — a fresh vex/sap proc from THIS hit must survive to gate
        # the attacker's/target's NEXT attack, not this one.
        _pop_vex_grants(live, current.entity_id, geometry_targets, pre_event_count)
        _pop_sap_mark(live, current.entity_id, pre_event_count)
        _fold_mastery_procs(live, current.entity_id, actx)

        # SRD 5.2 §Actions in Combat — Hide, break clause: "the condition
        # ends on you immediately after ... you make an attack roll" or
        # "cast a spell with a Verbal component." The swing/cast just
        # resolved above still benefited from Invisible (the attack
        # context was built before this removal, so the C12 advantage
        # fold already applied) — this only affects the NEXT action.
        _break_hide_on_attack_or_verbal_cast(live, current, intent, cast_spell)

        # "Once per turn": the resolver marks the use, the orchestrator owns the
        # actor-state write.
        _record_sneak_attack_spent(live, current, actx)
        _record_savage_attacker_spent(live, current, actx)

        # SRD 5.2 §Spell Descriptions — typed forced-movement riders (e.g.
        # Thunderwave's "pushed 10 feet away from you") fire after the
        # save/damage resolution so the push never perturbs the seeded roll
        # order and a target that died is left where it fell.
        _apply_forced_movement_riders(live, current, intent, pre_event_count)

        # SRD 5.2 §Two-Weapon Fighting — after a resolved MAIN-HAND swing
        # (never the off-hand swing itself) with a Light weapon, record its
        # slug so a same-turn different-Light-weapon attack opens the
        # off-hand Bonus Action window (``_twf_window_open``). Recorded
        # unconditionally on hit-or-miss (SRD: the option is "when you take
        # the Attack action... you can use a Bonus Action", not gated on
        # the main-hand swing landing).
        if (
            intent.intent_type == "attack"
            and funding != "light_offhand"
            and fetched_weapon is not None
            and WeaponProperty.LIGHT in fetched_weapon.properties
        ):
            current = _record_light_weapon_swing(live, actor_id, current, fetched_weapon.slug)

        # SRD 5.2 Loading — after ANY resolved swing (main-hand or off-hand)
        # with a Loading weapon, mark the actor's one-fire-per-turn cap so a
        # subsequent same-turn attack attempt with a Loading weapon is
        # rejected pre-budget above. Recorded unconditionally
        # on hit-or-miss, mirroring the Light-weapon record above — the
        # SRD caps firing the weapon, not landing the shot.
        if (
            intent.intent_type == "attack"
            and fetched_weapon is not None
            and WeaponProperty.LOADING in fetched_weapon.properties
        ):
            current = _record_loading_weapon_fired(live, actor_id, current)

    _apply_teleport(live, current, intent, activities)
    if _stabilizes(intent) and intent.target_id is not None:
        _emit(live, Stabilized(target_id=intent.target_id))

    # SRD §Concentration — the concentration anchor, then C13's writeback of
    # ``Combatant.concentration_effect_id`` and its persistent lifecycle links
    # (concentration ownership, effect→condition bijection, ways out).
    _fold_resolution_outcome(
        live,
        current,
        spell=cast_spell,
        actx=actx,
        pre_event_count=pre_event_count,
        concentration_max_rounds=_concentration_max_rounds(cast_spell),
    )
    _sync_legendary_resistance(live, pre_event_count)

    # SRD §Hold Person / §Hold Monster — *"At the end of each of its turns,
    # the target repeats the save."* This runs as the ``engine:repeat-save``
    # ``turn_end`` hook inside ``_end_turn_and_advance``, NOT here: a bonus
    # action does not end the turn, so it must not trigger a repeat save.
    #
    # Advance the turn. End-of-round wraps to next round + emits a
    # RoundStarted. Keeping the additive surface minimal: TurnEnded →
    # TurnStarted (and RoundStarted on wrap) is what a narrator-side consumer
    # needs to see.
    #
    # SRD §Action Economy — a bonus action does NOT end the turn; the
    # actor keeps initiative and may follow with a regular Action.
    #
    # Every swing outside the Attack action (``funding`` other than
    # ``"action"``: the Light extra attack, a Flurry strike, the Bonus Unarmed
    # Strike) is bonus-funded too, and ``is_bonus_action`` only covers a
    # Bonus-Action cast or feature. Without this a one-attack actor's extra
    # swing would reach ``_attack_action_is_spent`` below and end the turn,
    # discarding the movement it still owes. A free ``special`` activation
    # (Action Surge) is part of the turn rather than an action, so it keeps
    # the turn too, and so does a spell cast with the Reaction.
    #
    # The one exception: a Bonus Unarmed Strike made AFTER a one-attack Monk's
    # Attack action is what the turn was held open for
    # (``_bonus_unarmed_strike_open``), so it ends the turn. Made first, the
    # Attack action is still to come and the turn is kept.
    if funding == "martial_arts_bonus" and _attack_action_is_spent(live, current):
        _end_action(live, actor_id, intent)
        return
    if (
        is_bonus_action
        or action_cost.is_reaction_cast
        or action_cost.is_free_action
        or funding != "action"
    ):
        _keep_turn(live)
        return
    # SRD §Extra Attack — a main-hand attack keeps the turn while
    # swings remain this Action, OR a two-weapon-fighting off-hand window
    # is still open (``_attack_action_is_spent``), OR a Monk can still make
    # its Bonus Unarmed Strike (``_bonus_unarmed_strike_open``), OR the hit can be
    # followed by a smite (``_spells_after_the_hit``).
    if _economy_intent_type(intent) == "attack" and (
        not _attack_action_is_spent(live, current)
        or _bonus_unarmed_strike_open(live, actor_id, intent, attack_weapon)
        or _spells_after_the_hit(live, actor_id)
    ):
        _keep_turn(live)
        return
    # An Action intent ends the turn unless an Action Surge extra action is left.
    _end_action(live, actor_id, intent)


def _opportunity_attackers(
    live: _LiveCombat, *, mover_id: str, from_cell: str, to_cell: str
) -> list[str]:
    """SRD 5.2 Opportunity Attacks: "You can make an Opportunity Attack when a
    creature that you can see leaves your reach using its action, its Bonus
    Action, its Reaction, or one of its speeds." The ids of every creature the
    step ``from_cell`` -> ``to_cell`` lets make one, in initiative order.

    A reactor is a member of either side (a summon takes no reactions) that is
    the mover's enemy, alive above 0 HP, not Incapacitated, has its Reaction
    and a melee attack to make (``_opportunity_attack_of``), can see the mover
    (``_combatant_can_see``) and is not Charmed by it (SRD 5.2 Charmed: "You
    can't attack the charmer"). The step provokes when ``from_cell`` is within
    that attack's reach, with line of sight and short of total cover, and
    ``to_cell`` is not: reach is Chebyshev, so stepping around inside it never
    provokes. A mover that took the Disengage action
    this turn provokes nothing, from either side ("Your movement doesn't
    provoke Opportunity Attacks for the rest of the turn").
    """
    mover = _find_combatant(live, mover_id)
    if mover is None or mover.disengaging_this_turn:
        return []
    reactors: list[str] = []
    for reactor in live.initiative:
        reactor_id = reactor.entity_id
        if (
            reactor_id not in live.party_ids and reactor_id not in live.encounter_ids
        ) or not _is_enemy(live, reactor_id, mover_id):
            continue
        if not reactor.is_alive or reactor.hp_current <= 0 or not reactor.reaction_available:
            continue
        if conditions_block_actions(_condition_names(reactor)):
            continue
        reactor_cell = live.actor_zone.get(reactor_id)
        if reactor_cell is None or not _steps_away(live.topology, reactor_cell, from_cell, to_cell):
            continue  # working out the attack is the dear part
        attack = _opportunity_attack_of(live, reactor, mover)
        if (
            attack is None
            or not _in_range_with_los(live.topology, reactor_cell, from_cell, attack.reach_ft)
            or live.topology.within_range(reactor_cell, to_cell, attack.reach_ft)
        ):
            continue
        if not _combatant_can_see(live, reactor, mover):
            continue
        if _condition_source_entity(live, reactor, "charmed") == mover_id:
            continue
        reactors.append(reactor_id)
    return reactors


def _steps_away(topology: GridTopology, here: str, from_cell: str, to_cell: str) -> bool:
    """Whether a step leads farther from ``here``, as one out of anybody's reach does."""
    before, after = (topology.distance_ft(here, cell) for cell in (from_cell, to_cell))
    return before is not None and after is not None and before < after


def _walk_must_stop(live: _LiveCombat, mover_id: str) -> bool:
    """Whether a walk ends where its mover now stands: the mover left the
    initiative order (a summon at 0 HP), died, dropped to 0 HP, or its
    effective Speed fell to 0 (SRD 5.2 Unconscious, Grappled: "Speed 0")."""
    mover = _find_combatant(live, mover_id)
    return (
        mover is None
        or mover_id in live.dead_ids
        or mover.hp_current <= 0
        or _effective_speed(mover, live) == 0
    )


def _fire_opportunity_attacks_on_step(
    live: _LiveCombat, *, mover_id: str, from_cell: str, to_cell: str
) -> bool:
    """Make every opportunity attack the step ``from_cell`` -> ``to_cell``
    provokes (``_opportunity_attackers``) while the mover still stands in
    ``from_cell``: SRD 5.2 "The attack occurs right before the creature leaves
    your reach." Each reactor spends its Reaction, hit or miss, unless the engine
    can't evaluate its attack: that one is refused, reported, and costs nothing
    (``_opportunity_attack_refused``). Every walk
    calls this before each step (``_handle_move``, the closing walk, the flee
    walk); forced movement never does (``push_combatant``).

    Returns ``True`` when the walk must stop here (``_walk_must_stop``) or an
    attack pushed the mover off ``from_cell``. The reactors after that one
    attack nothing: the mover never leaves their reach.
    """
    for reactor_id in _opportunity_attackers(
        live, mover_id=mover_id, from_cell=from_cell, to_cell=to_cell
    ):
        # Re-read both: an earlier attack this step can end a concentration
        # and dismiss a summon, so the initiative order may have shifted.
        reactor = _find_combatant(live, reactor_id)
        mover = _find_combatant(live, mover_id)
        if reactor is None or mover is None:
            continue
        if _opportunity_attack_refused(live, reactor, mover):
            continue
        _emit(
            live,
            IntentSubmitted(actor_id=reactor_id, intent_type="reaction", target_id=mover_id),
        )
        _update_combatant(live, reactor_id, reaction_available=False)
        _resolve_opportunity_attack(live, reactor, mover)
        # An attack's forced movement (the Push mastery) carried the mover
        # off from_cell: the walk ends where it landed, and later reactors
        # no longer see it leave their reach.
        if _walk_must_stop(live, mover_id) or live.actor_zone.get(mover_id) != from_cell:
            return True
    return False


@dataclass(frozen=True)
class _OpportunityAttack:
    """The one melee attack a creature makes as its opportunity attack (SRD
    5.2: "one melee attack with a weapon or an Unarmed Strike"): the
    activities it resolves, the character's weapon (``None`` for a stat-block
    or legacy attack), the reach it threatens with it, the slug of the weapon
    or stat-block action (``None`` for a legacy attack) and that action."""

    activities: tuple[Any, ...]
    weapon: Weapon | None
    reach_ft: int
    source_id: str | None = None
    action: MonsterAction | None = None


def _named_opportunity_attack_weapon(pc: PartyMemberSpec) -> str | None:
    """``pc``'s ``opportunity_attack_weapon_id``.

    Raises ``ValueError`` when it names no melee weapon in the corpus: the attack
    must be a melee attack."""
    if pc.opportunity_attack_weapon_id is None:
        return None
    weapon = get_lib_loader().get_weapon(pc.opportunity_attack_weapon_id)
    if weapon is None or weapon.range.kind != "melee":
        raise ValueError(
            f"start_combat: {pc.entity_id} opportunity_attack_weapon_id "
            f"{pc.opportunity_attack_weapon_id!r} is not a melee weapon"
        )
    return weapon.slug


def _opportunity_attack_weapon(
    live: _LiveCombat, reactor: Combatant, mover: Combatant
) -> _OpportunityAttack | None:
    """The opportunity attack a character makes on ``mover``: with the weapon the
    host named for it, else with the melee weapon it carries, or the Unarmed Strike,
    that deals the most to ``mover`` on average (``expected_weapon_damage``), the
    first listed on a tie. ``None`` when the asset loader has none of them.

    SRD 5.2: "A Two-Handed weapon requires two hands when you attack with it", so the
    engine never picks one for a creature with a Shield."""
    loader = get_lib_loader()
    named = live.opportunity_attack_weapons.get(reactor.entity_id)
    slugs = (named,) if named else dict.fromkeys((*reactor.equipment, _UNARMED_STRIKE))
    held = [loader.get_weapon(slug) for slug in slugs]
    attacks = [
        _weapon_opportunity_attack(_wielded(weapon, reactor), reactor)
        for weapon in held
        if weapon is not None
        and weapon.range.kind == "melee"
        and (
            named
            or not reactor.shield_equipped
            or WeaponProperty.TWO_HANDED not in weapon.properties
        )
    ]
    if len(attacks) < 2:
        return attacks[0] if attacks else None
    payload = _build_hydration_payload(live, caster=reactor)

    def expected(attack: _OpportunityAttack) -> float:
        weapon = cast(Weapon, _enchanted_weapon(live, reactor, attack.weapon))
        ctx = _weapon_opportunity_attack_context(
            live, reactor, mover, attack, weapon, payload, **_scratch_context_args()
        )
        return expected_weapon_damage(attack.activities[0], ctx, weapon, mover.ac)

    try:
        return max(attacks, key=expected)
    except ValueError:
        # A bonus the engine can't evaluate: the attack itself is refused for it.
        return attacks[0]


def _weapon_opportunity_attack(weapon: Weapon, reactor: Combatant) -> _OpportunityAttack:
    attack = next((a for a in weapon.activities if isinstance(a, AttackActivity)), None)
    return _OpportunityAttack(
        activities=(attack or _synthesize_attack_from_weapon(weapon),),
        weapon=weapon,
        reach_ft=(
            reactor.melee_reach_ft
            if weapon.slug == _UNARMED_STRIKE
            else _weapon_melee_reach_ft(weapon)
        ),
        source_id=weapon.slug,
    )


def _stat_block_opportunity_attack(
    monster: Monster, melee_reach_ft: int
) -> _OpportunityAttack | None:
    """The first action on ``monster``'s stat block whose attack is not ranged,
    riders included (``resolved_activities``), or ``None``. SRD 5.2
    Reach: "Certain creatures have melee attacks with a reach greater than 5
    feet" — a melee attack's explicit ft range is its reach (a Pike's 10 ft),
    while a melee-or-thrown attack's ft range is its throw (a Spear's "reach
    5 ft. or range 20/60 ft."), so that one reaches ``melee_reach_ft``."""
    for action in monster.actions:
        attack = next((a for a in action.activities if isinstance(a, AttackActivity)), None)
        if attack is None or attack.attack.type.value == "ranged":
            continue
        reach = melee_reach_ft
        value = attack.range.value or ""
        if attack.attack.type.value == "melee" and attack.range.units == "ft" and value.isdigit():
            reach = int(value) or melee_reach_ft
        return _OpportunityAttack(
            activities=tuple(resolved_activities(action)),
            weapon=None,
            reach_ft=reach,
            source_id=action.slug,
            action=action,
        )
    return None


def _opportunity_attack_of(
    live: _LiveCombat, creature: Combatant, mover: Combatant
) -> _OpportunityAttack | None:
    """The opportunity attack ``creature`` makes on ``mover``, or ``None`` when it
    has no melee attack to make one with.

    * A creature acting from a stat block — a monster's template, or the form a
      transformed creature took — makes its first non-ranged stat-block attack
      (``_stat_block_opportunity_attack``).
    * A character swings its weapon at the weapon's reach, or makes an Unarmed
      Strike at its ``melee_reach_ft`` (``_opportunity_attack_weapon``).
    * Anyone else — a template-less foe, or a character when the asset
      loader carries neither its weapon nor ``unarmed-strike`` — swings its
      legacy ``attack_bonus`` / ``damage_dice``
      (``_synthesize_attack_from_legacy_fields``) at its ``melee_reach_ft``.
    """
    slug = _current_stat_block_slug(live, creature.entity_id)
    if slug is not None:
        monster = get_lib_loader().get_monster(slug)
        if monster is None:
            return None
        return _stat_block_opportunity_attack(monster, creature.melee_reach_ft)
    if creature.entity_type == "Character":
        attack = _opportunity_attack_weapon(live, creature, mover)
        if attack is not None:
            return attack
    synthesized = _synthesize_attack_from_legacy_fields(creature)
    if synthesized is None:
        return None
    return _OpportunityAttack(
        activities=(synthesized,), weapon=None, reach_ft=creature.melee_reach_ft
    )


def _weapon_opportunity_attack_context(
    live: _LiveCombat,
    reactor: Combatant,
    mover: Combatant,
    attack: _OpportunityAttack,
    weapon: Weapon | None,
    payload: dict[str, Any],
    *,
    rng: random.Random,
    event_emitter: Callable[[CombatEvent], None],
) -> ActivityResolutionContext:
    """The context a character's opportunity attack with ``weapon``
    (``attack.weapon``, enchanted) resolves in."""
    targets = [mover]
    kwargs = _pc_attack_context_kwargs(
        live, reactor, targets, base_weapon=attack.weapon, weapon=weapon, payload=payload
    )
    # A melee attack on a creature still inside its reach (``_opportunity_attackers``
    # checked it) is never beyond a normal range, even an Unarmed Strike reaching
    # ``reach_ft``.
    kwargs["target_beyond_normal_range"] = {}
    return build_activity_context(
        reactor,
        targets,
        rng=rng,
        event_emitter=event_emitter,
        slot_level=None,
        base_spell_level=None,
        spellcasting_ability=None,
        concentration=False,
        source_passive_effects=[],
        spell_book={},
        is_opportunity_attack=True,
        activity_source_id=attack.source_id,
        **kwargs,
    )


def _opportunity_attack_refused(live: _LiveCombat, reactor: Combatant, mover: Combatant) -> bool:
    """Whether the engine can't evaluate ``reactor``'s opportunity attack on
    ``mover``, reported if so (``_refuse_act``). Asked before the Reaction is
    spent."""
    attack = _opportunity_attack_of(live, reactor, mover)
    if attack is None:  # pragma: no cover - _opportunity_attackers skips it
        return True
    slug = attack.source_id or attack.activities[0].id
    if attack.weapon is None:
        return _monster_act_refused(
            live, reactor, mover, slug, attack.activities, is_opportunity_attack=True
        )
    weapon = _enchanted_weapon(live, reactor, attack.weapon)
    error = _formula_error(
        lambda: _weapon_opportunity_attack_context(
            live,
            reactor,
            mover,
            attack,
            weapon,
            _build_hydration_payload(live, caster=reactor),
            **_scratch_context_args(),
        ),
        attack.activities,
        weapon,
    )
    if error is not None:
        _refuse_act(live, reactor, slug, error)
    return error is not None


def _resolve_opportunity_attack(live: _LiveCombat, reactor: Combatant, mover: Combatant) -> None:
    """Resolve ``reactor``'s opportunity attack (``_opportunity_attack_of``)
    on ``mover`` through the activity context its own turn's attack uses —
    cover, Fighting Styles, Martial Arts, proficiency, enchantments, weapon
    mastery, Sneak Attack and the target's readied Shield — flagged
    ``is_opportunity_attack``. It is a Reaction, not the Attack action, so
    none of that action's own bookkeeping applies: no Cleave, no Light
    property extra attack, no Loading mark, no Bardic Inspiration die."""
    attack = _opportunity_attack_of(live, reactor, mover)
    if attack is None:  # pragma: no cover - _opportunity_attackers skips it
        return
    if attack.weapon is None:
        _resolve_monster_attack_activities(
            live,
            reactor,
            [mover],
            [(attack.action, activity) for activity in attack.activities],
            is_opportunity_attack=True,
        )
        return
    targets = [mover]
    weapon = _enchanted_weapon(live, reactor, attack.weapon)
    # SRD Shield: "+5 bonus to AC, including against the triggering attack".
    _drain_targeted_reactions(
        live, trigger="hit_by_attack", triggering_actor_id=reactor.entity_id, targets=targets
    )
    payload = _build_hydration_payload(live, caster=reactor)
    pre_event_count = len(live.event_log)
    actx = _weapon_opportunity_attack_context(
        live,
        reactor,
        mover,
        attack,
        weapon,
        payload,
        rng=live.rng,
        event_emitter=_resolution_emitter(live, reactor),
    )
    for activity in attack.activities:
        resolve_activity(activity, actx, weapon=weapon)
    _consume_attack_roll_grants(live, reactor, targets, pre_event_count)
    _fold_mastery_procs(live, reactor.entity_id, actx)
    _break_hide(live, reactor.entity_id)
    _record_sneak_attack_spent(live, reactor, actx)
    _record_savage_attacker_spent(live, reactor, actx)
    _fold_resolution_outcome(live, reactor, spell=None, actx=actx, pre_event_count=pre_event_count)
    _sync_legendary_resistance(live, pre_event_count)


def _still_acting(live: _LiveCombat, monster_id: str) -> Combatant | None:
    """The monster, if it can still do something on its turn."""
    monster = _find_combatant(live, monster_id)
    if monster is None or not monster.is_alive or monster.hp_current <= 0:
        return None
    return None if conditions_block_actions(_condition_names(monster)) else monster


def _walk_closer(live: _LiveCombat, monster_id: str, target_id: str, range_ft: int) -> None:
    """The movement left over from an act made at a distance: toward the target, for
    the better one that needs to be within ``range_ft`` of it."""
    monster, target_zone = _still_acting(live, monster_id), live.actor_zone.get(target_id)
    target = _find_combatant(live, target_id)
    if monster is None or target_zone is None or target is None or target.hp_current <= 0:
        return
    if live.actor_zone.get(monster_id) is None or _reaches(live, monster, target, range_ft):
        return
    # Its action is spent: no Dash.
    walker = monster.model_copy(update={"action_available": False})
    _walk_path(live, monster_id, _plan_closing_route(live, walker, target_zone, range_ft).route)


def _take_monster_bonus_action(
    live: _LiveCombat, monster_id: str, target: Combatant | None, *, named: bool
) -> None:
    """The Bonus Action of ``monster_id``'s stat block worth most to it now, from
    where it ended up: one that attacks, forces a save or casts a harmful spell, at
    its turn's target, or at another when it does nothing there. A target the host
    ``named`` keeps it, unless that one is down."""
    monster = _still_acting(live, monster_id)
    slug = live.monster_slug_by_entity.get(monster_id)
    template = get_lib_loader().get_monster(slug) if slug else None
    if monster is None or template is None or not monster.bonus_action_available:
        return
    own = [a for a in template.actions if a.kind == MonsterActionKind.BONUS_ACTION]
    foes = _select_monster_targets(live, monster) if own else []
    first = [foe for foe in foes if target is not None and foe.entity_id == target.entity_id]
    others = sorted((foe for foe in foes if foe not in first), key=lambda c: c.hp_current)
    from_here = _FromHere()
    for foe in first if first and named else [*first, *others]:
        uses = _measure_uses(live, monster, foe, own, MonsterActionKind.BONUS_ACTION, from_here)
        act = best_act(uses, None, turn_damage(uses, None), _in_reach)
        if act is not None and act.worth > 0:
            _resolve_monster_parts(live, monster, foe, _parts_of(act))
            return


async def advance_monster_turn(
    handle: CombatHandle,
    *,
    legendary: bool = False,
    actor_id: str | None = None,
    target_id: str | None = None,
) -> None:
    """Drive one monster turn through typed selection + the Activity resolver.

    Validation mirrors ``submit_player_intent``:

      - combat must not have ended
      - the current actor must be a non-Character entity (Monster /
        NPC); calling on a PC turn raises ``IntentRejectedError`` so
        a host can branch on it

    Selection: ``_plan_monster_act`` takes the act of the typed ``Monster``
    (fetched from the lib loader by ``monster_template_slug``) that is worth most
    to it, for the reasons in ``activities.monster_choice``; one of its Bonus
    Actions follows (``_take_monster_bonus_action``). Targeting
    (``_choose_monster_act``): of the enemies it can harm this turn the one with the
    fewest Hit Points, first in initiative order on a tie; when it can harm none, the
    one with the fewest that it can walk to. The pool is the party's members and the
    summons they own, a charmer excepted (``_select_monster_targets``). A creature
    held in a Grapple that can harm nobody from there tries to escape.
    ``target_id`` names the target instead: the monster walks toward it
    (Dashing when it must) and attacks it, or targets it with a stat-block
    cast. It must be in the same pool; any other id, and any id on a
    summon's turn, raises ``IntentRejectedError("target_invalid", ...)``
    before the turn starts, so nothing is rolled, spent or emitted. A dead,
    fleeing or Incapacitated monster still validates it, then passes. An
    area resolves against the creatures its best aim affects either way
    (``_resolve_monster_parts``).
    Resolution: each returned ``Activity`` runs through
    ``resolve_activity`` against a context
    built by ``build_activity_context`` — the same typed path as the PC
    turn.

    An act whose formulas the engine can't evaluate is refused before anything
    is spent on it, as a submitted cast is: ``CastFailed`` with
    ``action_slug`` names it, and the monster takes its next choice.

    On dead monsters, an unresolvable slug, or no usable action (flee
    threshold, no attack, no PC targets), the orchestrator records
    ``IntentSubmitted(pass)`` and advances the turn without resolving any
    activity — the safe no-op the legacy dispatch also produced.

    ``legendary=True`` (C18 §Monster action economy) takes a SEPARATE path:
    a host calls this ANY time another creature's turn has just ended
    (including a PC's) to let one eligible encounter member spend a
    legendary action. It spends no action economy and ends no turn — see
    ``_eligible_legendary_actor`` and ``_take_legendary_action``. It changes
    the turn order only through a departure (C21): a summon it drops leaves
    the initiative order, shifting ``current_turn_index`` when it sat before
    the pointer, and when that summon was the current actor (its turn begun,
    nothing done yet) the next creature's turn opens once the legendary
    action has resolved — ``TurnStarted``, ``TurnPhase``, its turn-start
    hooks and death save, but no ``TurnEnded`` and no new window
    (``_hand_off_departed_turn``). ``actor_id`` picks a specific encounter
    member (else the first eligible one in initiative order); both raise
    ``IntentRejectedError("no_legendary_action", ...)`` when nothing
    qualifies right now. ``target_id`` is validated against the chosen
    member's pool the same way, before ``LegendaryActionUsed``.
    """
    live = _get_live(handle)
    if live.ended:
        raise IntentRejectedError("combat_ended", f"handle={handle.handle_id}")

    if legendary:
        monster = _eligible_legendary_actor(live, actor_id)
        chosen = _validated_monster_target(live, monster, target_id)
        _take_legendary_action(live, monster, chosen)
        _hand_off_departed_turn(live, turn_began=False)
        return

    current = _current_actor(live)
    if current.entity_type == "Character":
        raise IntentRejectedError(
            "not_actor_turn",
            f"current_turn={current.entity_id!r} is a Character, not a monster",
        )
    host_target = _validated_monster_target(live, current, target_id)

    # C18 §Monster action economy — legendary-action reset, recharge rolls,
    # regeneration. Runs once per driven turn regardless of the flee/
    # incapacitated gate below (SRD ties these to turn start, not to
    # whether the monster acts); a dead monster has no turn start at all.
    _run_monster_turn_start(live, current)
    # ``current`` is a snapshot from before the turn start. Regeneration heals
    # there, and SRD 5.2 Knocking Out a Creature wakes a creature that "regains
    # any Hit Points", so everything below decides on the creature as it is now.
    current = _stand_monster_up(live, _current_actor(live))

    # SRD 5.2 Summon Dragon: "It obeys your verbal commands (no action
    # required by you). If you don't issue any, it takes the Dodge action
    # and uses its movement to avoid danger." A summon never reaches the
    # monster AI below: its own turn is either a command already resolved
    # through ``submit_player_intent`` or this uncommanded Dodge/pass.
    if current.entity_id in live.summons:
        _run_uncommanded_summon_turn(live, current)
        return

    # Dead / unconscious monsters skip with a no-op record. A fleeing one joins
    # them below, once it has run.
    skip_to_record_pass = (
        not current.is_alive
        or current.hp_current <= 0
        # SRD 5.2 Incapacitated — the monster takes no action this turn.
        or conditions_block_actions(_condition_names(current))
    )

    # Every living enemy, a summon included. Empty degrades to pass. SRD 5.2
    # Charmed — "You can't attack the charmer or target the charmer with
    # damaging abilities or magical effects" — is folded into
    # ``_select_monster_targets``. Knock-on, accepted deliberately:
    # ``enemies`` is also the threat list ``_execute_flee_retreat``
    # measures distance against, so a charmed FLEEING monster no longer
    # counts its charmer as someone to run from. Flavour-defensible (you do
    # not flee the creature that has charmed you) and SRD-silent, but it is
    # a second consequence of this one filter.
    enemies = _select_monster_targets(live, current)
    if not enemies:
        skip_to_record_pass = True

    # ── Fleeing retreat ──────────────────────────────────────────
    # A live monster over the flee threshold spends its movement putting
    # distance between itself and the nearest threat BEFORE the pass is
    # recorded. It does nothing else, so the turn still collapses to
    # ``IntentSubmitted(intent_type="pass")`` — but now with real
    # ``ActorMoved`` events preceding it (reusing ``"pass"``;
    # no new IntentType is minted). Dead/unconscious monsters never retreat.
    # One that an enemy beside it has at bay fights from where it stands.
    current = _apply_monster_flee_stance(live, current, enemies)
    skip_to_record_pass = skip_to_record_pass or current.has_fled
    # Its escape from what held it, before it ran, was its action.
    escaping = current.has_fled and not current.action_available
    foes = [host_target] if host_target is not None else enemies

    chosen_target: Combatant | None = _lowest_hp_target(foes)
    plan = None
    # SRD 5.2 Maze: "You banish a creature ... into a labyrinthine demiplane", where
    # there is nobody to harm.
    lost = any(hold.way.spell_id == "maze" for hold in _ways_out(live, current))
    if not skip_to_record_pass and not lost:
        if _monster_is_fleeing(current):
            chosen_target, plan = _choose_monster_act(live, current, foes, ("here",))
            plan = plan and replace(plan, rather_ft=None)
        else:
            chosen_target, plan = _choose_monster_act(live, current, foes)
    wanted_ft = plan.reach_ft if plan is not None else None

    # When the plan's act is out of range, the monster walks toward the target
    # along the route ``_plan_closing_route`` picks (a free cell in range; enemy
    # spaces avoided), paying each step's cost out of its per-turn movement
    # budget. Movement is planned and executed BEFORE ``IntentSubmitted`` is
    # emitted so the recorded intent_type reflects what the monster actually does
    # this turn — ``"attack"`` when it can act from where it ends, ``"pass"`` when
    # it spent the turn closing the gap.
    # SRD §Actions in Combat, Dash — set when the gambit below spends the
    # monster's Action on a Dash to close a gap it couldn't otherwise
    # cross. Dash IS the Action this turn (SRD action economy: one Action
    # per turn), so no Attack fires in the same turn a Dash was taken —
    # mirrors ``_handle_dash``'s Action-consuming default (the PC path also
    # supports a Rogue Cunning-Action Dash; monsters have no such
    # bonus-action gambit today, so this is always the base Action).
    dashed_this_turn = False
    if plan is not None and chosen_target is not None:
        monster_range_ft = plan.reach_ft
        attacker_zone = live.actor_zone.get(current.entity_id)
        target_zone = live.actor_zone.get(chosen_target.entity_id)
        if (
            monster_range_ft is not None
            and attacker_zone is not None
            and target_zone is not None
            and not _in_range_with_los(live.topology, attacker_zone, target_zone, monster_range_ft)
        ):
            walk = _plan_closing_route(live, current, target_zone, monster_range_ft)
            dashed_budget = walk.dashed_budget
            if dashed_budget is not None:
                dashed_this_turn = True
                live.dashes_this_turn += 1
                for idx, c in enumerate(live.initiative):
                    if c.entity_id == current.entity_id:
                        live.initiative[idx] = c.model_copy(
                            update={
                                "action_available": False,
                                "movement_remaining": dashed_budget,
                            }
                        )
                        break
                _emit(
                    live,
                    DashTaken(
                        actor_id=current.entity_id,
                        doubled_movement_remaining=dashed_budget,
                        budget_consumed="action",
                    ),
                )
            # Walk the planned route; a step that can't be taken (the budget,
            # or an opportunity attack that stopped the monster) ends the walk.
            # An attack may stop it on an ally's cell it was passing through:
            # it did not choose to end there.
            _walk_path(live, current.entity_id, walk.route)
            # What it can do from there: an area it can aim now, a throw when the
            # walk fell short of its reach, an attack on whoever stopped it.
            walker = _still_acting(live, current.entity_id)
            plan = None
            if walker is not None and not dashed_this_turn:
                foe, plan = _choose_monster_act(live, walker, foes, ("here",))
                chosen_target = foe if plan is not None else chosen_target

    # What holds it keeps it from everybody it could harm, or it can harm nobody at all.
    if plan is None and not dashed_this_turn and not escaping:
        held = _still_acting(live, current.entity_id)
        escaping = held is not None and _escape_hold(live, held)
        if escaping and chosen_target is not None and wanted_ft is not None:
            _walk_closer(live, current.entity_id, chosen_target.entity_id, wanted_ft)

    # A monster an opportunity attack dropped does nothing more; its turn still
    # goes through IntentSubmitted(pass) and TurnEnded.
    intent_type: IntentType = "dash" if dashed_this_turn else "pass"
    if plan is not None:
        casts = all(isinstance(activity, CastActivity) for _, activity in plan.parts)
        intent_type = "cast_spell" if casts else "attack"
    if not escaping:
        _emit(
            live,
            IntentSubmitted(
                actor_id=current.entity_id,
                intent_type=intent_type,
                target_id=chosen_target.entity_id if chosen_target is not None else None,
            ),
        )

    if plan is not None and chosen_target is not None:
        # Re-read the actor snapshot — the walk above may have
        # rebuilt the initiative slot with decremented movement_remaining;
        # the resolver runs against the post-move Combatant.
        current = next(c for c in live.initiative if c.entity_id == current.entity_id)
        _resolve_monster_parts(live, current, chosen_target, plan.parts)
        # Who stands beside it holds it there: walking off would only give them an attack.
        if plan.rather_ft is not None and not _hostile_adjacent_to_attacker(live, current):
            _walk_closer(live, current.entity_id, chosen_target.entity_id, plan.rather_ft)
    if not skip_to_record_pass:
        _take_monster_bonus_action(
            live, current.entity_id, chosen_target, named=host_target is not None
        )

    # Advance the turn — the single shared path (F3a); this site used to carry
    # its own copy of the wrap-and-emit block.
    _end_turn_and_advance(live, current.entity_id)


def adjudicate(handle: CombatHandle, adjudication: Adjudication) -> None:
    """Change a creature by the host's word instead of the rules: a last resort,
    for a rule this engine doesn't resolve or something no rule covers.

    Emits ``Adjudicated`` with the reason first, so a log shows what the engine
    didn't decide, then the usual events. What the change causes follows the
    rules: Resistance, Immunity and Temporary Hit Points, a Concentration save,
    death. Nobody is credited with a death. It takes no turn and no action, and
    may come at any point between two calls.

    ``IntentRejectedError``: ``combat_ended``, or ``target_invalid`` for a
    creature that isn't there or is dead, one immune to the condition, and a
    condition to end that it doesn't have or that an effect still imposes. What a
    stat-block action imposed the host may end: how it ends early is often in the
    action's text alone ("a creature within 5 feet of it takes an action to wake
    it")."""
    live = _get_live(handle)
    if live.ended:
        raise IntentRejectedError("combat_ended", f"handle={handle.handle_id}")
    target = _find_combatant(live, adjudication.target_id)
    if target is None or not target.is_alive:
        raise IntentRejectedError(
            "target_invalid", f"target_id={adjudication.target_id!r} is not a living creature here"
        )
    if adjudication.condition is not None:
        _check_adjudicated_condition(live, target, adjudication.kind, adjudication.condition)
    _emit(live, Adjudicated(target_id=target.entity_id, reason=adjudication.reason))
    if adjudication.kind == "damage" and adjudication.damage_type is not None:
        _deal_adjudicated_damage(live, target, adjudication.amount, adjudication.damage_type)
    elif adjudication.kind == "healing":
        _emit(live, HealingApplied(target_id=target.entity_id, amount=adjudication.amount))
    elif adjudication.kind == "condition" and adjudication.condition is not None:
        _emit(live, ConditionApplied(target_id=target.entity_id, condition=adjudication.condition))
    elif adjudication.condition is not None:
        for effect in _action_effects_imposing(live, target, adjudication.condition):
            if effect.origin.startswith("grapple:"):
                _end_grapple(live, target.entity_id, effect.id)
            else:
                _expire_effect(live, effect, "dispelled")
        _emit(live, ConditionRemoved(target_id=target.entity_id, condition=adjudication.condition))
    _hand_off_departed_turn(live)


def _action_effects_imposing(
    live: _LiveCombat, target: Combatant, condition: str
) -> list[ActiveEffect]:
    """The effects that keep ``condition`` on ``target`` and come from a
    stat-block action (``_impose_action_condition``)."""
    return [
        effect
        for effect in live.active_effects.get(target.entity_id, [])
        if condition in effect.statuses
        and effect.origin.startswith(("action:", "grapple:"))
        and not effect.origin.startswith("grapple:unarmed-strike:")
    ]


def _check_adjudicated_condition(
    live: _LiveCombat, target: Combatant, kind: str, condition: ConditionType
) -> None:
    held = [ac for ac in target.conditions if ac.condition == condition]
    effects = {effect.id for effect in live.active_effects.get(target.entity_id, [])} - {
        effect.id for effect in _action_effects_imposing(live, target, condition)
    }
    why = ""
    if kind == "condition":
        if is_condition_immune(target, condition):
            why = f"is immune to {condition}"
        elif held:
            why = f"is already {condition}"
    elif kind == "end_condition":
        if not held:
            why = f"is not {condition}"
        elif any(
            ac.source_effect_id in effects or _is_own_unconscious_entry(live, target.entity_id, ac)
            for ac in held
        ):
            why = f"stays {condition}: what causes it is still there"
    if why:
        raise IntentRejectedError("target_invalid", f"{target.name} {why}")


def _deal_adjudicated_damage(
    live: _LiveCombat, target: Combatant, amount: int, damage_type: DamageType
) -> None:
    payload = _build_hydration_payload(live)
    apply_damage(
        target,
        {damage_type: amount},
        build_activity_context(
            target,
            [target],
            rng=live.rng,
            event_emitter=lambda event: _emit(live, event),
            slot_level=None,
            base_spell_level=None,
            spellcasting_ability=None,
            concentration=False,
            source_passive_effects=[],
            spell_book={},
            passive_damage_modifiers=payload["passive_damage_modifiers"],
            save_modifiers=payload["save_modifiers"],
            undead_fortitude_holds=live.undead_fortitude_holds,
        ),
        source_id="adjudication",
    )


def drain_pending_events(handle: CombatHandle) -> list[CombatEvent]:
    """Non-blocking drain of currently queued events for ``handle``.

    A host uses it to pump events emitted during a single
    ``submit_player_intent`` / ``advance_monster_turn`` call out to the
    broadcast layer without blocking on ``narration_events`` (which only
    terminates when ``end_combat`` enqueues its sentinel).

    The sentinel ``None`` (enqueued by ``end_combat``) is preserved on the
    queue so an in-flight ``narration_events`` consumer still terminates;
    it is not returned to the caller.
    """
    live = _get_live(handle)
    out: list[CombatEvent] = []
    while True:
        try:
            ev = live.event_queue.get_nowait()
        except asyncio.QueueEmpty:
            break
        if ev is None:
            # Sentinel — put it back so any active ``narration_events``
            # consumer still sees the terminator and exits cleanly.
            live.event_queue.put_nowait(None)
            break
        out.append(ev)
    return out


async def narration_events(
    handle: CombatHandle,
) -> AsyncIterator[CombatEvent]:
    """Stream the combat's events to the narrator.

    The iterator terminates when ``end_combat`` or ``release_combat`` is called:
    either puts a sentinel ``None`` on the queue, and we stop on receiving it.
    """
    live = _get_live(handle)
    while True:
        event = await live.event_queue.get()
        if event is None:
            return
        yield event


def _derive_ended_reason(live: _LiveCombat) -> Literal["victory", "defeat_tpk", "flee", "forced"]:
    """SRD §Combat resolution — derive ``ended_reason`` from final tracked state.

    A creature is out of the fight when it is dead or knocked out (SRD 5.2
    Knocking Out a Creature), on either side.

    - every encounter member out → victory
    - every party member out → defeat_tpk
    - every foe still in the fight has fled (``Combatant.has_fled``) → flee
    - otherwise → forced (caller closed mid-combat)
    """
    out = live.dead_ids | live.knocked_out_ids
    if live.encounter_ids and live.encounter_ids <= out:
        return "victory"
    if live.party_ids and live.party_ids <= out:
        return "defeat_tpk"
    living_foes = [
        c for c in live.initiative if c.entity_id in live.encounter_ids and c.entity_id not in out
    ]
    if living_foes and all(c.has_fled for c in living_foes):
        return "flee"
    return "forced"


def _project_outcome(live: _LiveCombat) -> CombatOutcome:
    """Fold ``_LiveCombat`` event-derived running state into a ``CombatOutcome``.

    Residual HP / temp HP — from the tracked dicts updated by ``_emit``, less
    a still-running Polymorph's own grant.
    Carried conditions — every still-active ``ConditionApplied`` for a
    surviving combatant. Carried-effect duration is taken from the most
    recent ``EffectApplied`` (the duration the effect was registered with).
    Deaths — the ordered ``DeathRecord`` list synthesized in ``_emit``.
    XP — SRD §Encounter XP, summed across dead or knocked-out encounter
    members and divided equally among surviving PCs (a solo PC takes the full
    total).
    Loot drops — dropped from this seam's projection (loot tables aren't
    plumbed into ``EncounterMemberSpec`` yet); a host looks up a monster's
    ``loot_table`` itself.
    Expended resources — accumulated from ``EffectApplied`` with
    ``is_concentration=True`` during the combat.
    """
    residual_hp = {eid: hp for eid, hp in live.tracked_hp.items() if eid in live.party_ids}
    # Effects end with the combat, and a live Polymorph's own Temporary Hit
    # Points "vanish if any remain when the spell ends" (SRD 5.2), as
    # ``_revert_transform_on_expiry`` empties them when it ends in combat.
    vanishing = {eid for eid, t in live.transforms.items() if t.clears_temp_hp_on_end}
    residual_temp_hp = {
        eid: thp
        for eid, thp in live.tracked_temp_hp.items()
        if eid in live.party_ids and thp > 0 and eid not in vanishing
    }

    # SRD 5.2 Experience Points: "XP is awarded for defeating the monster in
    # combat or otherwise neutralizing it." A foe dead or still knocked out is
    # worth its XP; the total is divided among surviving characters, and a
    # party-side ally takes no share.
    neutralized = live.dead_ids | live.knocked_out_ids
    total_xp = sum(
        live.xp_value_by_entity.get(eid, 0) for eid in neutralized if eid in live.encounter_ids
    )
    surviving_pcs = [
        eid
        for eid in live.party_ids
        if eid not in live.dead_ids and _target_kind_for(live, eid) == "character"
    ]
    xp_awarded: dict[str, int] = {}
    if total_xp > 0 and surviving_pcs:
        per_pc = total_xp // len(surviving_pcs)
        if per_pc > 0:
            xp_awarded = {pc: per_pc for pc in surviving_pcs}

    loot_drops: list[LootDrop] = []

    return CombatOutcome(
        handle_id=live.handle_id,
        ended_reason=_derive_ended_reason(live),
        deaths=[record.model_copy() for record in live.deaths_recorded],
        residual_hp=residual_hp,
        residual_temp_hp=residual_temp_hp,
        loot_drops=loot_drops,
        xp_awarded=xp_awarded,
        expended_resources={k: dict(v) for k, v in live.expended_resources.items()},
        knock_outs=[record.model_copy() for record in live.knock_outs],
    )


async def end_combat(handle: CombatHandle) -> EndCombatResult:
    """Close the combat and return the projected outcome.

    Idempotent: calling twice returns the same outcome (with an empty
    ``events`` list on subsequent calls — the close events were only
    emitted once on the first invocation), no re-emission of events. The
    ended combat stays readable — a repeat ``end_combat``, ``get_live``,
    ``drain_pending_events``, ``narration_events`` — until
    ``_ENDED_COMBATS_KEPT`` later combats have ended; its handle then raises
    ``UnknownHandleError`` (``_keep_ended``).
    """
    live = _get_live(handle)
    surviving = tuple(eff for target_list in live.active_effects.values() for eff in target_list)
    # An ended combat stays readable, so every caller gets its own copy of
    # the kept outcome.
    if live.ended and live.final_outcome is not None:
        return EndCombatResult(
            outcome=live.final_outcome.model_copy(deep=True),
            events=[],
            final_active_effects=surviving,
        )

    outcome = _project_outcome(live)
    end_events: list[CombatEvent] = []
    live.event_listeners.append(end_events.append)
    try:
        _emit(live, CombatEnded(reason=outcome.ended_reason))
    finally:
        live.event_listeners.remove(end_events.append)
    # Sentinel to terminate any active ``narration_events`` consumers.
    live.event_queue.put_nowait(None)

    live.ended = True
    live.final_outcome = outcome
    _keep_ended(live)
    # Re-snapshot after CombatEnded emission in case any listener mutated
    # the active_effects registry (e.g. expire handler).
    surviving = tuple(eff for target_list in live.active_effects.values() for eff in target_list)
    return EndCombatResult(
        outcome=outcome.model_copy(deep=True),
        events=end_events,
        final_active_effects=surviving,
    )


def _keep_ended(live: _LiveCombat) -> None:
    """Record ``live`` as ended and release the oldest ended combat beyond
    ``_ENDED_COMBATS_KEPT``. A live combat is never released, and neither is a
    new combat a later ``start_combat`` registered under a reused handle id
    (``combat:<session>:<seed>``): only the very combat that ended leaves."""
    live.topology.forget()  # megabytes, on a big map
    _ENDED.append((live.handle_id, live))
    while len(_ENDED) > _ENDED_COMBATS_KEPT:
        handle_id, ended = _ENDED.popleft()
        if _REGISTRY.get(handle_id) is ended:
            del _REGISTRY[handle_id]


def release_combat(handle: CombatHandle) -> None:
    """Let go of a combat at once, live or ended: its handle is unknown from now on.

    For a host that needs no outcome, or has read it. No event is emitted, and no
    memory stays taken, as an ended combat's does (``_ENDED_COMBATS_KEPT``). A
    running ``narration_events`` stream ends. An unknown handle is no error.
    """
    live = _REGISTRY.pop(handle.handle_id, None)
    if live is None:
        return
    if live.ended:
        kept = [entry for entry in _ENDED if entry[1] is not live]
        _ENDED.clear()
        _ENDED.extend(kept)
    else:
        live.event_queue.put_nowait(None)


# What a frozen combat leaves out: the host's own callbacks, and the queue, which is empty.
_NOT_FROZEN: Final = frozenset({"choose_reaction", "event_listeners", "event_queue"})


def freeze_combat(handle: CombatHandle) -> bytes:
    """The whole combat as bytes, its dice included. ``thaw_combat`` makes a combat of
    them that goes on exactly as this one would. This one stays as it is.

    For a host that keeps no combat open between two calls. Keep the bytes in the
    memory of the process that made them: they are a pickle of private state, so
    reading them from a file, a database or a caller would let whoever wrote them run
    code, and any release of the engine may change what is in them. To save a combat,
    store its specs, its seed and its intents, and play them again.

    Freeze between two acts, with every event drained (``ValueError`` otherwise). An
    ended combat raises ``IntentRejectedError("combat_ended", …)``. One that an
    exception of ``choose_reaction`` left in the middle of an act freezes in the
    middle of it, and is no more use thawed than before.
    """
    live = _get_live(handle)
    if live.ended:
        raise IntentRejectedError("combat_ended", f"handle={handle.handle_id}")
    if not live.event_queue.empty():
        raise ValueError("freeze_combat: drain the events first")
    ground = copy(live.topology)
    ground.forget()  # megabytes, on a big map
    state = {name: value for name, value in vars(live).items() if name not in _NOT_FROZEN}
    return pickle.dumps(state | {"topology": ground}, pickle.HIGHEST_PROTOCOL)


def thaw_combat(frozen: bytes, *, choose_reaction: ReactionChoice | None = None) -> CombatHandle:
    """A new combat from the bytes of ``freeze_combat``, with a handle of its own. The
    same bytes thaw any number of times. No event is emitted, and ``choose_reaction``
    is asked from now on, as in ``start_combat``. Only for bytes that this process
    froze itself."""
    live = _LiveCombat(
        **pickle.loads(frozen),  # nosec B301
        event_queue=asyncio.Queue(),
        choose_reaction=choose_reaction,
    )
    live.handle_id = f"combat:{live.session_id}:{uuid.uuid4().hex}"
    _REGISTRY[live.handle_id] = live
    return CombatHandle(handle_id=live.handle_id)


def _reset_registry_for_tests() -> None:
    """Wipe the in-memory registry. Test-only — no production caller.

    Pytest's per-function isolation runs each test against fresh module
    state by convention, but the registry is module-global by design
    here. This helper lets boundary
    tests start from a clean slate.
    """
    _REGISTRY.clear()
    _ENDED.clear()


__all__ = [
    "AreaPreview",
    "BonusAttack",
    "CombatHandle",
    "CombatSeamError",
    "EncounterMemberSpec",
    "EndCombatResult",
    "GridScene",
    "IntentRejectedError",
    "LiveCombatView",
    "PartyMemberSpec",
    "PlayerIntent",
    "StartCombatResult",
    "UnknownHandleError",
    "adjudicate",
    "advance_monster_turn",
    "can_use_mastery",
    "drain_pending_events",
    "end_combat",
    "freeze_combat",
    "get_actor_active_effects",
    "get_live",
    "narration_events",
    "open_bonus_attacks",
    "preview_area",
    "release_combat",
    "resolved_feature_activities",
    "start_combat",
    "submit_player_intent",
    "thaw_combat",
    "unread_changes",
]


from dnd5e_engine.results import EndCombatResult, StartCombatResult  # noqa: E402

StartCombatResult.model_rebuild()
EndCombatResult.model_rebuild()
