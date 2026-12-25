"""``heal`` kind handler for the Activity resolver.

Foundry ``heal-data.mjs`` stores healing as a single ``DamagePartBlock``
(``healing``), not a list. The ``types`` list carries a
single token: ``"healing"`` for HP restoration, ``"temphp"`` for a temporary
HP buffer — both confirmed against canonical SRD 5.2 data (cure-wounds.json
emits ``"healing"``; false-life.json emits ``"temphp"``). When ``temphp`` is
present we emit ``TempHpApplied``, otherwise ``HealingApplied``.

The resolver emits the rolled temp-HP grant directly, matching how
``apply.py`` emits the rolled magnitude for damage; the keep-higher replacement
policy is applied where the event is folded into live state.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final

from dnd5e_srd_data.schema.monster import MonsterTraitMechanic

from dnd5e_engine.activities.dice import roll_damage_part
from dnd5e_engine.activities.effects import apply_activity_effects
from dnd5e_engine.activities.formula import resolve_damage_block
from dnd5e_engine.events import HealingApplied, TempHpApplied

if TYPE_CHECKING:
    from dnd5e_srd_data.schema.common import DamagePartBlock, HealActivity

    from .context import ActivityResolutionContext

_LOGGER = logging.getLogger(__name__)

# Foundry healing type token for a temporary HP grant (vs "healing" for HP
# restoration). Confirmed as the only temp-hp marker in canonical SRD 5.2 data.
_TEMP_HP_TYPE: Final[str] = "temphp"


def has_healing(healing: DamagePartBlock) -> bool:
    """Whether a healing block carries anything to restore."""
    has_dice = healing.number is not None and healing.denomination is not None
    has_custom = healing.custom.enabled and bool(healing.custom.formula)
    return has_dice or bool(healing.bonus) or has_custom


def resolve_heal(activity: HealActivity, ctx: ActivityResolutionContext) -> None:
    """Roll ``activity.healing`` once per target and emit a healing event.

    No-op only when the healing block carries nothing to restore: no dice
    (``number``/``denomination``), no ``bonus``, AND no active ``custom.formula``.
    A custom-only block (Heroism's ``custom.formula == "@mod"`` temp-HP grant) is
    NOT empty — its magnitude lives entirely in ``custom.formula``.
    """
    healing = activity.healing
    if not has_healing(healing):
        return

    # The healing formulas carry Foundry roll-data tokens (Cure Wounds' ``@mod``
    # bonus, Heroism's ``@mod`` custom formula, the flat upcast ``scaling.formula``);
    # resolve them against the caster's spellcasting ability before the dice helper
    # parses them. ``roll_damage_part`` stays ctx-agnostic.
    healing = resolve_damage_block(healing, ctx, ability=ctx.spellcasting_ability)

    is_temp_hp = _TEMP_HP_TYPE in healing.types
    cast_level = ctx.slot_level or ctx.base_spell_level or 0
    left: int | None = None
    for target in ctx.targets:
        # C18 §Monster action economy — SRD 5.2 stat-block trait "Swarm":
        # "The swarm can't regain Hit Points or gain Temporary Hit Points"
        # (e.g. swarm-of-rats.json). A swarm target never gains HP or temp
        # HP from a heal activity. Skipped BEFORE rolling — a swarm target
        # draws no dice (determinism: only a target actually carrying the
        # trait changes the seeded stream).
        if MonsterTraitMechanic.SWARM in target.trait_mechanics:
            _LOGGER.info("swarm_no_hp_gain target_id=%s", target.entity_id)
            continue
        if left is not None:
            amount = left
        else:
            amount = max(
                roll_damage_part(
                    healing,
                    ctx.rng,
                    slot_level=ctx.slot_level,
                    base_level=ctx.base_spell_level,
                ),
                ctx.healing_minimums.get(activity.id, 0),
            )
        if ctx.healing_is_shared:
            pool, amount = amount, min(amount, max(0, target.hp_max - target.hp_current))
            left = pool - amount
        if is_temp_hp:
            ctx.event_emitter(TempHpApplied(target_id=target.entity_id, amount=amount))
        else:
            amount += ctx.healing_bonus
            ctx.event_emitter(HealingApplied(target_id=target.entity_id, amount=amount))
        # Heal carries effect riders too (Aid's +max-HP, Heroism's frightened-
        # immunity): apply them PER target AFTER that target's heal event, matching
        # save.py's event-then-rider order. Heal has no save, so save_succeeded=None.
        apply_activity_effects(activity, ctx, target, save_succeeded=None, cast_level=cast_level)
