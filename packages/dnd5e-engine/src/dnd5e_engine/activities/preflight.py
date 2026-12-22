"""Can an act's activities be evaluated at all? Asked before it is paid for.

The kind handlers evaluate an activity's formulas as they resolve it, after the
orchestrator has spent the slot, the charge and the action. A formula that
cannot be evaluated (a spellcasting modifier for a caster with no spellcasting
ability, a roll-data token the engine doesn't read, a dice expression it can't
roll) would raise there, too late to refuse. ``unresolvable_formula`` evaluates
the same formulas, through the handlers' own helpers, on a scratch RNG: nothing
is emitted, and the combat's seeded stream is not touched.

The same question is asked of what a creature does unprompted: a monster's
action on its turn, a Legendary Action, an opportunity attack.

An attack's damage counts whether or not the attack would hit: a refusal must
not depend on the dice.
"""

from __future__ import annotations

import dataclasses
import random
from collections import defaultdict
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from dnd5e_srd_data.schema.common import (
    AttackActivity,
    CastActivity,
    CheckActivity,
    DamageActivity,
    HealActivity,
    SaveActivity,
    UtilityActivity,
)

from dnd5e_engine.spellcasting import cast_activities

from .attack import (
    _attack_bonus,
    _passive_damage_exprs,
    _passive_to_hit_expr,
    _roll_base_weapon_damage,
    _stat_block_damage_parts,
)
from .attack import _governing_ability as _attack_ability
from .attack import _resolve_critical_bonus as _attack_critical_bonus
from .cast import delegate_cast
from .check import _resolve_dc as _check_dc
from .check import _resolve_skill_ability
from .damage import _resolve_critical_bonus as _damage_critical_bonus
from .dice import RolledDice, roll_damage_part, roll_expr
from .effects import passive_effect_to_active_effect
from .formula import resolve_damage_block
from .heal import has_healing
from .save import _governing_ability as _save_damage_ability
from .save import _resolve_dc as _save_dc
from .save import _resolve_save_ability
from .save_primitive import _passive_save_bonus

if TYPE_CHECKING:
    from dnd5e_srd_data.schema.common import DamagePartBlock
    from dnd5e_srd_data.schema.item import Weapon

    from .context import ActivityResolutionContext

# The kinds that resolve whatever source they come from. The conjuration kinds
# (summon, enchant, transform) have their own gates in the orchestrator, or are
# narrative and evaluate nothing.
_EVALUATED_KINDS = (
    AttackActivity,
    CheckActivity,
    DamageActivity,
    HealActivity,
    SaveActivity,
    UtilityActivity,
)


def unresolvable_formula(
    activities: Sequence[Any], ctx: ActivityResolutionContext, *, weapon: Weapon | None = None
) -> ValueError | None:
    """The error resolving ``activities`` in ``ctx`` would raise, or ``None``.

    ``weapon`` is the weapon they are resolved with, if any; the bonuses that
    ``ctx`` carries for the attacker and for the saving targets count too.

    A ``MissingSpellcastingAbilityError`` when what is missing is the caster's
    spellcasting ability; any other ``ValueError`` when the engine doesn't
    evaluate the formula, whoever the caster is."""
    scratch = dataclasses.replace(
        ctx,
        rng=random.Random(0),  # nosec B311
        # Rolling a weapon's dice marks Savage Attacker used.
        savage_attacker_spent=dict(ctx.savage_attacker_spent),
    )
    try:
        for activity in activities:
            _evaluate(activity, scratch, weapon)
    except ValueError as exc:
        return exc
    return None


def _evaluate(activity: Any, ctx: ActivityResolutionContext, weapon: Weapon | None = None) -> None:
    if isinstance(activity, CastActivity):
        delegated = delegate_cast(activity, ctx)
        if delegated is not None:
            spell, child_ctx = delegated
            for child in cast_activities(spell):
                _evaluate(child, child_ctx)
        return
    if not isinstance(activity, _EVALUATED_KINDS):
        return
    if isinstance(activity, HealActivity):
        if not has_healing(activity.healing):
            return
        _roll_part(activity.healing, ctx, ctx.spellcasting_ability)
    elif isinstance(activity, DamageActivity):
        _roll_parts(activity.damage.parts, ctx, ctx.spellcasting_ability)
        if activity.damage.critical.bonus:
            _damage_critical_bonus(activity.damage.critical.bonus, ctx)
    elif isinstance(activity, AttackActivity):
        _evaluate_attack(activity, ctx, weapon)
    elif isinstance(activity, SaveActivity):
        _save_dc(activity, ctx)
        _resolve_save_ability(activity)
        for target in ctx.targets:
            _passive_save_bonus(ctx, target)
        _roll_parts(activity.damage.parts, ctx, _save_damage_ability(activity, ctx))
    elif isinstance(activity, CheckActivity):
        _check_dc(activity, ctx)
        _resolve_skill_ability(activity)
    _evaluate_effects(activity, ctx)


def _evaluate_attack(
    activity: AttackActivity, ctx: ActivityResolutionContext, weapon: Weapon | None
) -> None:
    ability = _attack_ability(activity, ctx, weapon)
    _attack_bonus(activity, ctx, weapon, ability)
    to_hit = _passive_to_hit_expr(activity, ctx, weapon)
    for expr in [*([to_hit] if to_hit else []), *_passive_damage_exprs(activity, ctx, weapon)]:
        roll_expr(expr, ctx.rng)
    if activity.damage.include_base and weapon is not None:
        _roll_base_weapon_damage(weapon, ctx, defaultdict(RolledDice), ability, is_crit=False)
    _roll_parts(_stat_block_damage_parts(activity, ctx, weapon), ctx, ability)
    if activity.damage.critical.bonus:
        _attack_critical_bonus(activity.damage.critical.bonus, ctx, ability)


def _roll_parts(
    parts: Sequence[DamagePartBlock], ctx: ActivityResolutionContext, ability: str | None
) -> None:
    for part in parts:
        if part.types:  # the handlers skip an untyped part
            _roll_part(part, ctx, ability)


def _roll_part(part: DamagePartBlock, ctx: ActivityResolutionContext, ability: str | None) -> None:
    roll_damage_part(
        resolve_damage_block(part, ctx, ability=ability),
        ctx.rng,
        character_level=ctx.caster_level,
        slot_level=ctx.slot_level,
        base_level=ctx.base_spell_level,
    )


def _evaluate_effects(activity: Any, ctx: ActivityResolutionContext) -> None:
    referenced = {ref.id for ref in activity.effects}
    for effect in ctx.source_passive_effects:
        if effect.id in referenced:
            passive_effect_to_active_effect(
                effect,
                target_id=ctx.caster.entity_id,
                caster_id=ctx.caster.entity_id,
                ctx=ctx,
                effect_target=ctx.caster,
            )
