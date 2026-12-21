"""``cast`` kind handler for the Activity resolver.

A Foundry ``CastActivity`` (``cast-data.mjs``) wraps another spell by
``spell.uuid`` — a scroll or wand "casts" a referenced spell. The handler looks
the spell up in ``ctx.spell_book``, builds a CHILD context (propagating the cast
level, the referenced spell's base level / concentration flag / own
``passive_effects``, and a recursion-guard chain), then RE-ENTERS
``resolve_activity`` for each activity on the referenced spell. ``cast`` emits
NOTHING itself — the delegated child activities emit their own events.

Semantics, over the typed lib shapes:

* Spell-within-itself cycle guard FIRST (cheap, before the lookup): a ``uuid``
  already in ``ctx.parent_chain`` logs ``cast_spell_cycle`` and no-ops, never
  recursing infinitely.
* Spell lookup is a LOUD no-op on a miss — an unresolved ``uuid`` logs
  ``cast_spell_unresolved`` and returns rather than silently skipping.
* Cast-level resolution: ``spell.level`` override when set, else the referenced
  spell's own ``level`` (SRD §Spellcasting — Casting a Spell at a Higher Level:
  "the spell assumes the higher level for that casting").

Scroll DC / attack overrides (``spell.challenge`` with ``override=True``) ARE
honored: 42 canonical cast activities (Dragon Orb DC 18, Circlet of Blasting +5,
…) carry a FIXED save DC or attack bonus. The handler threads the fixed value
into the child context (``save_dc_override`` / ``attack_bonus_override``); the
delegated save/attack handler uses it verbatim instead of the wielder's stats.
A non-override cast still CLEARS the field for a NESTED cast (a grandchild
never inherits a parent scroll's DC) — but a TOP-LEVEL item wrapper (nothing
above it in ``ctx.parent_chain``) has no ``spellcasting_ability`` of its own,
so clearing unconditionally would strip the user's spell DC / attack bonus
``build_activity_context`` computed for the item path, and the delegated
save/attack handler would either raise (``save.py``, ``calculation ==
"spellcasting"`` with no ability) or silently drop the ability-mod term
(``attack.py``). A top-level wrapper without its own override therefore
hands the delegated spell the user's spell save DC and spell attack bonus
instead of clearing (``_unfixed_challenge``).
"""

from __future__ import annotations

import dataclasses
import logging
from typing import TYPE_CHECKING

from dnd5e_engine.spellcasting import cast_activities
from dnd5e_engine.types.effects import EffectSource

if TYPE_CHECKING:
    from dnd5e_srd_data.schema.common import CastActivity
    from dnd5e_srd_data.schema.spell import Spell

    from .context import ActivityResolutionContext

_LOGGER = logging.getLogger(__name__)


def resolve_cast(activity: CastActivity, ctx: ActivityResolutionContext) -> None:
    """Delegate a ``cast`` activity to its referenced spell's activities."""
    from .resolver import resolve_activity  # function-local: breaks the resolver↔cast import cycle

    delegated = delegate_cast(activity, ctx)
    if delegated is None:
        return
    spell, child_ctx = delegated
    for child_activity in cast_activities(spell):
        resolve_activity(child_activity, child_ctx)


def delegate_cast(
    activity: CastActivity, ctx: ActivityResolutionContext
) -> tuple[Spell, ActivityResolutionContext] | None:
    """The spell a ``cast`` activity casts and the context its activities
    resolve in, or ``None`` (logged) when the wrapper casts nothing: a cycle, a
    spell the book doesn't hold, a cast level out of bounds."""
    uuid = activity.spell.uuid
    # 1. Cycle guard FIRST (cheap, before lookup).
    if uuid in ctx.parent_chain:
        _LOGGER.warning("cast_spell_cycle uuid=%s chain=%s", uuid, ctx.parent_chain)
        return None
    # 2. Lookup (loud no-op on miss — never silently skip).
    spell = ctx.spell_book.get(uuid)
    if spell is None:
        _LOGGER.warning("cast_spell_unresolved uuid=%s", uuid)
        return None
    # 3. Cast-level resolution + bounds (SRD §Casting a Spell at a Higher Level:
    #    the ``base_level <= cast_level <= 9`` invariant).
    #    A cantrip's base level is 0 (``0 <= 0 <= 9`` passes). An out-of-range
    #    cast (e.g. a scroll forged at level 10, or below the spell's base) is a
    #    LOUD no-op — never an absurd upcast (cure-wounds at level 10 → 20d8).
    if ctx.cast_level_override is not None:
        cast_level = ctx.cast_level_override
    elif activity.spell.level is not None:
        cast_level = activity.spell.level
    else:
        cast_level = spell.level
    if not (spell.level <= cast_level <= 9):
        _LOGGER.warning(
            "cast_invalid_level uuid=%s cast_level=%s base_level=%s",
            uuid,
            cast_level,
            spell.level,
        )
        return None
    # 4. Build the child context and delegate. ``spell.ability`` is the ability
    #    the wrapper casts the referenced spell with (a scroll/wand may force
    #    e.g. "wis"); Foundry stores "" to mean "use the caster's default", so a
    #    non-empty value overrides and an empty value inherits the parent's.
    #
    #    A fixed item challenge (``spell.challenge.override``) threads a verbatim
    #    save DC / attack bonus into the child so the delegated save/attack handler
    #    uses the item's number, not the wielder's stats (Dragon Orb DC 18, Circlet
    #    of Blasting +5). An override is honored for THIS wrapper. Absent an
    #    override: a NESTED cast (``ctx.parent_chain`` non-empty — this wrapper is
    #    itself inside another cast's delegation) CLEARS the field so a grandchild
    #    never inherits a parent scroll's DC; a TOP-LEVEL wrapper (nothing above us
    #    in the chain) has no ``spellcasting_ability`` to fall through to, so it
    #    takes the user's spell DC and spell attack bonus (``_unfixed_challenge``).
    challenge = activity.spell.challenge
    save_dc, attack_bonus = _unfixed_challenge(activity, ctx)
    child_ctx = dataclasses.replace(
        ctx,
        spellcasting_ability=activity.spell.ability or ctx.spellcasting_ability,
        slot_level=cast_level,
        base_spell_level=spell.level,
        concentration=spell.concentration,
        source_passive_effects=spell.passive_effects,
        effect_source=EffectSource(kind="spell", id=spell.slug, name=spell.name),
        save_dc_override=challenge.save if challenge.override else save_dc,
        attack_bonus_override=challenge.attack if challenge.override else attack_bonus,
        # M1: a nested cast must never inherit the item wrapper's forced cast
        # level (``use_item`` charges_to_spend upcast) — only the wrapper's own
        # ``CastActivity`` consumes it; the referenced spell's own activities
        # cast at ``cast_level`` computed above, not the raw override again.
        cast_level_override=None,
        parent_chain=(*ctx.parent_chain, uuid),
    )
    return spell, child_ctx


def _unfixed_challenge(
    activity: CastActivity, ctx: ActivityResolutionContext
) -> tuple[int | None, int | None]:
    """``(save DC, to-hit)`` a wrapper with no fixed challenge hands its spell.

    A nested wrapper hands neither. A character's item use hands the user's
    spell save DC and ``spell_attack_bonus``, so a host's weapon to-hit pin
    never reaches the spell; when the wrapper forces a casting ability
    (``spell.ability``, Foundry's "Ability to override the creature's normal
    spellcasting ability"), both come from that ability instead. Any other
    top-level wrapper hands ``ctx.spell_save_dc`` and ``ctx.attack_bonus_override``.
    """
    if ctx.parent_chain:
        return None, None
    if ctx.spell_attack_bonus is None:
        return ctx.spell_save_dc, ctx.attack_bonus_override
    if activity.spell.ability:
        to_hit = ctx.caster_proficiency_bonus + ctx.ability_mod(activity.spell.ability)
        return 8 + to_hit + ctx.spell_save_dc_bonus, to_hit
    return ctx.spell_save_dc, ctx.spell_attack_bonus
