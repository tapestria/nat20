"""Can an intent's activities be evaluated at all? Asked before it is paid for.

The kind handlers evaluate an activity's formulas as they resolve it, after the
orchestrator has spent the slot, the charge and the action. A formula that
cannot be evaluated (a spellcasting modifier for a caster with no spellcasting
ability, a roll-data token the engine doesn't read, a dice expression it can't
roll) would raise there, too late to refuse. ``unresolvable_formula`` evaluates
the same formulas, through the handlers' own helpers, on a scratch RNG: nothing
is emitted, and the combat's seeded stream is not touched.

An attack's damage counts whether or not the attack would hit: a refusal must
not depend on the dice.
"""

from __future__ import annotations

import dataclasses
import random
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

from .attack import _governing_ability as _attack_ability
from .cast import delegate_cast
from .check import _resolve_dc as _check_dc
from .check import _resolve_skill_ability
from .dice import roll_damage_part, roll_expr
from .effects import passive_effect_to_active_effect
from .formula import resolve_damage_block, resolve_roll_data
from .heal import has_healing
from .save import _governing_ability as _save_damage_ability
from .save import _resolve_dc as _save_dc
from .save import _resolve_save_ability

if TYPE_CHECKING:
    from dnd5e_srd_data.schema.common import DamagePartBlock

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
    activities: Sequence[Any], ctx: ActivityResolutionContext
) -> ValueError | None:
    """The error resolving ``activities`` in ``ctx`` would raise, or ``None``.

    A ``MissingSpellcastingAbilityError`` when what is missing is the caster's
    spellcasting ability; any other ``ValueError`` when the engine doesn't
    evaluate the formula, whoever the caster is."""
    scratch = dataclasses.replace(ctx, rng=random.Random(0))  # nosec B311
    try:
        for activity in activities:
            _evaluate(activity, scratch)
    except ValueError as exc:
        return exc
    return None


def _evaluate(activity: Any, ctx: ActivityResolutionContext) -> None:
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
    elif isinstance(activity, AttackActivity):
        ability = _attack_ability(activity, ctx, None)
        if ctx.attack_bonus_override is None and activity.attack.bonus:
            roll_expr(resolve_roll_data(activity.attack.bonus, ctx, ability=ability), ctx.rng)
        _roll_parts(activity.damage.parts, ctx, ability)
    elif isinstance(activity, SaveActivity):
        _save_dc(activity, ctx)
        _resolve_save_ability(activity)
        _roll_parts(activity.damage.parts, ctx, _save_damage_ability(activity, ctx))
    elif isinstance(activity, CheckActivity):
        _check_dc(activity, ctx)
        _resolve_skill_ability(activity)
    _evaluate_effects(activity, ctx)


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
