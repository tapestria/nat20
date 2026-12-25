"""Damage application for the Activity resolver — partition by type, apply
target-side resistance / vulnerability / immunity, emit ``DamageApplied``.

* Apply order is resistance //2 (integer floor) → vulnerability ×2 → immunity ⇒ 0
  (``_apply_modifiers``), on an amount that every bonus, penalty and multiplier
  of the roll is already in. An ``"all"`` wildcard is honored in each list
  (SRD §Conditions/Petrified emits "all").
* ``is_overkill`` is ``final_amount > target.hp_current`` (strictly greater).
* The ``DamageApplied`` event is emitted UNCONDITIONALLY after applying
  modifiers: an immune type yields ``DamageApplied(amount=0)``, never a
  suppressed event.

Modifier sources: the resolver MERGES the static ``Combatant`` lists
(``damage_resistances`` / ``damage_immunities``) with the sidecar lists at
``ctx.passive_damage_modifiers[entity_id]``. Vulnerabilities have no static
field on ``Combatant`` and come ONLY from the sidecar.

Unknown damage types (outside the SRD 13-type set) are logged with the
``damage_type_invalid`` marker and skipped — the rolled dict is keyed by free
strings supplied upstream, so an unrecognized key must be loud-but-non-fatal,
not silently dropped (and not raised: a single bad key must not abort the whole
multi-type application).
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Final, cast, get_args

from dnd5e_srd_data.schema.monster import MonsterTraitMechanic

from dnd5e_engine.activities.actor_stats import save_modifier
from dnd5e_engine.activities.d20 import AdvantageSources, roll_d20_test
from dnd5e_engine.events import DamageAdjustment, DamageApplied, DamageType, SaveRolled

if TYPE_CHECKING:
    from dnd5e_engine.activities.context import ActivityResolutionContext
    from dnd5e_engine.activities.dice import RolledDice
    from dnd5e_engine.types.combat import Combatant

_LOGGER = logging.getLogger(__name__)

# SRD 5.1 §Damage Types — the closed 13-type set, sourced from the DamageType
# Literal so the two never drift.
_SRD_DAMAGE_TYPES: Final[frozenset[str]] = frozenset(get_args(DamageType))

# C22 — the SRD Bludgeoning / Piercing / Slashing triple. A magical source
# (``Weapon.magical`` or a spell) overcomes a target's B/P/S resistance when
# that resistance is the "nonmagical attacks" flavor (see
# ``Combatant.physical_resistances_nonmagical_only``).
_PHYSICAL_TYPES: Final[frozenset[str]] = frozenset({"bludgeoning", "piercing", "slashing"})


def _effective_resistances(
    target: Combatant, sidecar: dict[str, list[str]], *, magical: bool
) -> set[str]:
    """Static ``Combatant.damage_resistances`` + sidecar (effect-granted)
    resistances, minus the B/P/S entries a magical source overcomes.

    The nonmagical-only qualifier (``Combatant.physical_resistances_nonmagical_only``)
    applies ONLY to the static stat-block list. Effect-granted resistances
    (e.g. Rage's unconditional resistance to Bludgeoning / Piercing /
    Slashing) are always unconditional and are never bypassed by ``magical``.

    The orchestrator's ``_project_target_modifiers`` ALSO copies
    ``Combatant.damage_resistances`` into the sidecar's ``"resistances"``
    entry as a convenience (so a single sidecar dict carries every passive
    damage modifier). That copy is not itself effect-granted — it is the
    same static entry appearing twice — so it must not defeat the bypass.
    The genuinely effect-granted sidecar entries are therefore isolated by
    subtracting the target's own static list from the sidecar list BEFORE
    unioning back in; only what remains (added by an active effect, not by
    the stat block) is treated as unconditional.
    """
    static_resistances = set(target.damage_resistances)
    sidecar_resistances = set(sidecar.get("resistances", ()))
    effect_granted = sidecar_resistances - static_resistances
    if magical and target.physical_resistances_nonmagical_only:
        static_resistances -= _PHYSICAL_TYPES
    return static_resistances | effect_granted


def apply_damage(
    target: Combatant,
    rolled_by_type: dict[str, int],
    ctx: ActivityResolutionContext,
    *,
    magical: bool = False,
    source_id: str | None = None,
    is_crit: bool = False,
    knock_out: bool = False,
    rolls: Mapping[str, RolledDice] | None = None,
    sneak_attack_type: str | None = None,
) -> int:
    """Apply a per-damage-type rolled amount to ``target`` and emit one
    ``DamageApplied`` per valid type.

    For each ``(damage_type, amount)``: validate the type against the SRD set
    (skip + log ``damage_type_invalid`` on miss), merge the static ``Combatant``
    resist/immune lists with the sidecar resist/immune/vuln lists, apply
    resist→vuln→immune, compute ``is_overkill``, and emit ``DamageApplied``. The
    events of one call are one hit: all but the last carry ``hit_continues``.

    ``magical`` — the damage comes from a magic weapon (``Weapon.magical``) or
    a spell. SRD "resistance to Bludgeoning, Piercing, and Slashing from
    nonmagical attacks" does not apply to it (see
    ``Combatant.physical_resistances_nonmagical_only``); the ``"all"``
    wildcard (Petrified) and non-physical types are unaffected. This qualifier
    applies ONLY to the static stat-block resistance list — effect-granted
    (sidecar) resistances, such as Rage's, are always unconditional and are
    never bypassed by ``magical`` (see ``_effective_resistances``).

    ``source_id`` / ``is_crit`` — C15 damage-attribution metadata threaded
    straight into the emitted ``DamageApplied`` event(s); see
    ``DamageApplied.source_id`` / ``.is_crit`` for the source-id policy.

    ``knock_out`` — SRD 5.2 Knocking Out a Creature: the attacker of a melee
    attack chose to pull the blow. Stamped on every emitted ``DamageApplied``;
    the orchestrator's fold leaves a creature it would have dropped at 1 Hit
    Point, Unconscious.

    ``rolls`` — the roll behind each type's amount, reported as
    ``DamageApplied.roll``. ``rolled_by_type`` is what is applied: a successful
    save's halving is in it and not in ``rolls``.

    ``sneak_attack_type`` — the damage type Sneak Attack's dice were added to,
    ``None`` when none were (``DamageApplied.sneak_attack``).

    Returns the TOTAL final (post-modifier) amount actually dealt across every
    valid type — Vex: "hit a creature ... and deal damage to the
    creature" needs the AFTER-immunity total (a damage-immune target dealt 0
    final damage must not proc the rider), not the pre-modifier rolled sum.
    Existing callers that ignore the return are unaffected.
    """
    sidecar = ctx.passive_damage_modifiers.get(target.entity_id, {})
    resistances = _effective_resistances(target, sidecar, magical=magical)
    immunities = set(target.damage_immunities) | set(sidecar.get("immunities", ()))
    vulnerabilities = set(sidecar.get("vulnerabilities", ()))

    dealt: list[tuple[DamageType, int]] = []
    for damage_type_str, amount in rolled_by_type.items():
        if damage_type_str not in _SRD_DAMAGE_TYPES:
            _LOGGER.warning(
                "damage_type_invalid damage_type=%s target_id=%s",
                damage_type_str,
                target.entity_id,
            )
            continue
        srd_type = cast(DamageType, damage_type_str)
        # SRD 5.2 Damage Rolls: "If there's a penalty to the damage, it's possible to deal
        # 0 damage but not negative damage."
        rolled = max(0, amount)
        dealt.append(
            (
                srd_type,
                _apply_modifiers(rolled, srd_type, resistances, immunities, vulnerabilities),
            )
        )
    total_dealt = sum(amount for _, amount in dealt)
    held_on = _undead_fortitude_holds(target, dealt, ctx, is_crit=is_crit, knock_out=knock_out)
    for part, (srd_type, amount) in enumerate(dealt, start=1):
        roll = rolls.get(srd_type) if rolls is not None else None
        ctx.event_emitter(
            DamageApplied(
                target_id=target.entity_id,
                amount=amount,
                damage_type=srd_type,
                is_overkill=amount > target.hp_current and not held_on,
                source_id=source_id,
                is_crit=is_crit,
                knock_out=knock_out,
                hit_continues=part < len(dealt),
                roll=roll.as_damage_roll() if roll is not None else None,
                sneak_attack=srd_type == sneak_attack_type,
                adjustments=_adjustments(srd_type, resistances, immunities, vulnerabilities),
            )
        )
    if held_on:
        target.hp_current = 1
    return total_dealt


def _undead_fortitude_holds(
    target: Combatant,
    dealt: list[tuple[DamageType, int]],
    ctx: ActivityResolutionContext,
    *,
    is_crit: bool,
    knock_out: bool,
) -> bool:
    """SRD 5.2 stat-block trait "Undead Fortitude": "If damage reduces the
    [monster] to 0 Hit Points, it makes a Constitution saving throw (DC 5 plus
    the damage taken) unless the damage is Radiant or from a Critical Hit. On a
    successful save, the [monster] drops to 1 Hit Point instead." Rolls that save
    for one hit, on all its damage, and returns whether it held; a hit with any
    Radiant damage gets none. Gated so a hit that does not trigger the trait
    draws no die.

    The hit's ``DamageApplied`` events still report the full amounts ("took 12
    damage but held on"), so the orchestrator's own HP fold is told through
    ``ctx.undead_fortitude_holds``, set before they are emitted: the emitter
    re-enters that fold at once."""
    total = sum(amount for _, amount in dealt)
    if (
        MonsterTraitMechanic.UNDEAD_FORTITUDE not in target.trait_mechanics
        or not dealt
        or total < target.hp_current
        or is_crit
        or any(damage_type == "radiant" and amount > 0 for damage_type, amount in dealt)
        # A pulled blow reduces the creature to 1 Hit Point "instead" of 0, so
        # the trait's trigger never happens; a creature the blow cannot knock
        # out still drops to 0.
        or (knock_out and target.entity_id not in ctx.knock_out_exempt_ids)
    ):
        return False
    dc = 5 + total
    roll = roll_d20_test(ctx.rng, save_modifier(target, "con").total, AdvantageSources())
    succeeded = roll.total >= dc
    ctx.event_emitter(
        SaveRolled(
            target_id=target.entity_id,
            ability="con",
            dc=dc,
            roll_total=roll.total,
            succeeded=succeeded,
            advantage=roll.mode,
            natural=roll.kept,
            modifier=roll.modifier,
            sources=list(roll.sources),
            dice=list(roll.dice),
            source_entity_id=target.entity_id,
            source_id="trait:undead-fortitude",
            cause="trait",
        )
    )
    if succeeded:
        ctx.undead_fortitude_holds[target.entity_id] = True
    return succeeded


def _adjustments(
    damage_type: DamageType,
    resistances: Collection[str],
    immunities: Collection[str],
    vulnerabilities: Collection[str],
) -> list[DamageAdjustment]:
    """What of the target's applies to ``damage_type``, in the order it does.

    The ``"all"`` wildcard is
    honored in each list (SRD §Conditions/Petrified resistance-to-all).
    """
    lists: tuple[tuple[DamageAdjustment, Collection[str]], ...] = (
        ("resistance", resistances),
        ("vulnerability", vulnerabilities),
        ("immunity", immunities),
    )
    return [kind for kind, types in lists if damage_type in types or "all" in types]


def _apply_modifiers(
    amount: int,
    damage_type: DamageType,
    resistances: Collection[str],
    immunities: Collection[str],
    vulnerabilities: Collection[str],
) -> int:
    """SRD 5.2 Order of Application: "adjustments such as bonuses, penalties, or
    multipliers are applied first; Resistance is applied second; and
    Vulnerability is applied third." Resistance halves "(round down)", and
    Immunity leaves nothing. ``amount`` already holds the adjustments."""
    applied = _adjustments(damage_type, resistances, immunities, vulnerabilities)
    if "resistance" in applied:
        amount //= 2
    if "vulnerability" in applied:
        amount *= 2
    if "immunity" in applied:
        amount = 0
    return amount
