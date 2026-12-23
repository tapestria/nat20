"""Foundry roll-data substitution for Activity dice / DC formula strings.

Canonical activities carry Foundry roll-data tokens (``@mod``, ``@prof``, ...) in
their dice/DC formula fields — e.g. Cure Wounds' healing bonus is verbatim
``@mod``, and a monster save DC is ``"8 + @mod + @prof"``. ``d20.parse`` cannot
read these tokens, so each one is replaced with its caster-derived integer (as a
string) before the dice helper parses the formula.

MIRRORS, does not import from, the legacy path's
``intent_resolver._walk_and_patch`` / ``_parse_with_injection``: that path
injected the same caster magnitudes (ability mods, proficiency, spell DC) into
formula strings before rolling. The caster's numbers live on
``ActivityResolutionContext``; the typed Activity only declares WHICH
ability/DC-calc applies.

Scope — the roll-data tokens that appear in canonical DICE/DC FORMULA fields
(``damage.parts[].bonus``/``custom.formula``, ``healing.*``, ``attack`` bonus,
``save.dc.formula``), surveyed across the 1285-file canonical corpus:

* ``@mod`` — the governing ability modifier; the caller passes ``ability`` (the
  spell's/weapon's ability, or the caster's spellcasting ability).
* ``@prof`` — the caster proficiency bonus.
* ``@abilities.<abil>.mod`` — a specific ability modifier.
* ``@attributes.spell.mod`` — the spellcasting-ability modifier.
* ``@attributes.spell.dc`` — the caster spell save DC (``8 + prof + spell mod``).
* ``@skills.<code>.passive`` — the caster's passive score for a Foundry
  3-letter skill code (a stat-block on-hit trait DC, e.g. the Crocodile's
  Bite: "the target ... has the Grappled condition (escape DC 12)", Foundry's
  ``[[lookup @skills.ath.passive]]``): ``10 + ability mod + Proficiency Bonus
  (doubled with Expertise) when the caster is proficient``.

``@attributes.movement.walk`` appears only in effect-rider change values (Potion
of Flying, Spider Climb: a speed "equal to your Speed"). Foundry evaluates a
change value against the roll data of the actor the effect is applied to, so
it resolves to ``effect_target``'s walking Speed (``Combatant.base_speed``)
and is unhandled when no effect target is supplied.

``@scaling`` resolves only when the context carries ``scaling_value`` — a
feature activity whose own-pool cost scales by amount (Lay on Hands' Heal).
Spell upcasting stays with ``dice.py``'s ``DamageScalingBlock`` path; a spell
formula that names ``@scaling`` still reaches the unknown-token guard below.

``@item.uses.value`` resolves only when the context carries
``item_uses_remaining``: the uses the item being used has left, read BEFORE this
use's own charge is deducted. Three bundled items read it:

* Staff of Power and Staff of the Magi, Retributive Strike: "you take Force
  damage equal to 16 times the number of charges in the staff", and each other
  creature that fails its save "takes Force damage equal to 4 times [the Magi's:
  6 times] the number of charges in the staff". Breaking the staff expends no
  charge, so before and after are the same number.
* Ring of Elemental Command (water), "Tsunami (5 charges)" of the ring's 5: the
  spell's later damage is "5d10 Bludgeoning damage", which the ring's charges
  give before the 5 are deducted and never after (0d10).

Tsunami's own token counts the rounds the wall has left ("The limited uses value
of this spell tracks the number of rounds remaining from its initial 6"), which
the engine does not track; the ring's 5 charges equal it on the wall's first
move. A spell cast with a slot has no item, so the token stays unhandled there.

``@flags.dnd5e.summon.level`` and ``@flags.dnd5e.summon.mod`` resolve only when
the context carries ``summon_roll_data``: the level and the caster's modifier of
the spell a summon stat block belongs to (an Animated Object's Slam).

Any other ``@``-token reaching this resolver is out of scope: rather
than leave it (``d20.parse`` would fail to parse and the failure site would be
opaque), we log ``roll_data_token_unhandled`` at WARNING and raise ``ValueError``
so the gap is loud and discoverable.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Final

from dnd5e_engine.activities.actor_stats import skill_ability
from dnd5e_engine.rules.skills import SKILL_CODE_TO_SLUG

if TYPE_CHECKING:
    from dnd5e_srd_data.schema.common import DamagePartBlock

    from dnd5e_engine.types.combat import Combatant

    from .context import ActivityResolutionContext

_LOGGER = logging.getLogger(__name__)

# A Foundry roll-data token: ``@`` followed by dot-separated identifier segments.
# Segments allow hyphens so ScaleValue keys (``@scale.barbarian.rage-damage``,
# ``@scale.rogue.sneak-attack.number``) tokenize as a single match.
_TOKEN_RE: Final = re.compile(r"@[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*")

# Literal tokens with no embedded ability segment.
_TOKEN_PROF: Final = "@prof"
_TOKEN_MOD: Final = "@mod"
_TOKEN_SPELL_MOD: Final = "@attributes.spell.mod"
_TOKEN_SPELL_DC: Final = "@attributes.spell.dc"
_TOKEN_SCALING: Final = "@scaling"
_TOKEN_ITEM_USES: Final = "@item.uses.value"
_TOKEN_WALK_SPEED: Final = "@attributes.movement.walk"
_TOKEN_SUMMON_LEVEL: Final = "@flags.dnd5e.summon.level"
_TOKEN_SUMMON_MOD: Final = "@flags.dnd5e.summon.mod"

# ``@abilities.<abil>.mod`` — capture the three-letter ability key.
_ABILITY_MOD_RE: Final = re.compile(r"^@abilities\.([a-z]{3})\.mod$")

# ``@scale.<owner>.<key>[.<suffix>]`` — capture the full dotted suffix after
# ``@scale.`` (the carrier key, e.g. ``barbarian.rage-damage`` or
# ``rogue.sneak-attack.number``).
_SCALE_PREFIX: Final = "@scale."
# ``@classes.<class>.levels`` — capture the class slug (Second Wind's heal).
_CLASS_LEVELS_RE: Final = re.compile(r"^@classes\.([a-z0-9-]+)\.levels$")

# ``@skills.<code>.passive`` — capture the Foundry 3-letter skill code.
_SKILL_PASSIVE_RE: Final = re.compile(r"^@skills\.([a-z]{3})\.passive$")


class MissingSpellcastingAbilityError(ValueError):
    """A formula or DC reads the caster's spellcasting ability and it has none.

    A ``ValueError`` like every other formula failure, told apart so that the
    pre-spend gate (``activities/preflight.py``) can name the reason."""


def resolve_roll_data(
    expr: str,
    ctx: ActivityResolutionContext,
    *,
    ability: str | None = None,
    effect_target: Combatant | None = None,
) -> str:
    """Replace Foundry roll-data tokens in ``expr`` with caster-derived integers.

    ``ability`` is the governing ability for a bare ``@mod`` (the spell's/weapon's
    ability, or the caster's spellcasting ability) — required only when ``@mod``
    is present. ``effect_target`` is the creature an effect rider's change value
    is evaluated for (``@attributes.movement.walk``). The returned string is
    ``d20``-parseable; negative modifiers render as e.g. ``"2d8 + -1"``, which
    ``d20.parse`` accepts.
    """
    resolved = _TOKEN_RE.sub(
        lambda m: str(_resolve_token(m.group(0), ctx, ability, effect_target)), expr
    )
    return _normalize_paren_dice_count(resolved)


# Foundry wraps a computed dice COUNT in parens — ``(@scale.x)d8`` (Divine
# Spark's ``(@scale.channel-divinity-cleric.spark)d8``), ``(@flags.dnd5e.summon.level
# - 3)d6`` (a Large Animated Object's Slam). After token substitution that leaves
# ``(1)d8`` or ``(5 - 3)d6``, which ``d20.parse`` rejects (a parenthesized group
# may not be a dice count). Collapse a group of whole numbers added and
# subtracted, immediately preceding ``d<size>``, to a plain ``NdM``.
_PAREN_DICE_COUNT_RE: Final = re.compile(r"\(\s*(\d+(?:\s*[+-]\s*\d+)*)\s*\)(?=d\d)")
_SIGNED_INTEGER_RE: Final = re.compile(r"([+-]?)\s*(\d+)")


def _normalize_paren_dice_count(expr: str) -> str:
    return _PAREN_DICE_COUNT_RE.sub(_dice_count, expr)


def _dice_count(group: re.Match[str]) -> str:
    count = sum(int(sign + digits) for sign, digits in _SIGNED_INTEGER_RE.findall(group.group(1)))
    # A negative count stays as written, for ``d20.parse`` to reject.
    return str(count) if count >= 0 else group.group(0)


def resolve_damage_block(
    block: DamagePartBlock,
    ctx: ActivityResolutionContext,
    *,
    ability: str | None = None,
) -> DamagePartBlock:
    """Return a copy of ``block`` with roll-data tokens resolved in its formulas.

    Substitutes ``@``-tokens in the block's ``bonus``, (when its custom branch is
    active) ``custom.formula``, and its ``scaling.formula`` so
    ``dice.roll_damage_part`` sees ``d20``-parseable formulas. The block's dice
    ``number``/``denomination`` and the scaling step *count* stay owned by
    ``dice.py``; only the scaling *formula* string is token-resolved here.
    """
    updates: dict[str, object] = {}

    new_bonus = resolve_roll_data(block.bonus, ctx, ability=ability) if block.bonus else block.bonus
    if new_bonus != block.bonus:
        updates["bonus"] = new_bonus

    if block.custom.enabled and block.custom.formula:
        resolved_formula = resolve_roll_data(block.custom.formula, ctx, ability=ability)
        if resolved_formula != block.custom.formula:
            updates["custom"] = block.custom.model_copy(update={"formula": resolved_formula})

    if block.scaling.formula:
        resolved_scaling = resolve_roll_data(block.scaling.formula, ctx, ability=ability)
        if resolved_scaling != block.scaling.formula:
            updates["scaling"] = block.scaling.model_copy(update={"formula": resolved_scaling})

    return block.model_copy(update=updates) if updates else block


def _resolve_token(
    token: str,
    ctx: ActivityResolutionContext,
    ability: str | None,
    effect_target: Combatant | None,
) -> int | str:
    if token == _TOKEN_PROF:
        return ctx.caster_proficiency_bonus
    if token == _TOKEN_MOD:
        if ability is not None:
            return ctx.ability_mod(ability)
        if ctx.ungoverned_spell_modifier is not None:
            return ctx.ungoverned_spell_modifier
        raise MissingSpellcastingAbilityError(
            f"@mod requires a governing ability but none was supplied for {token!r}"
        )
    if token == _TOKEN_SPELL_MOD:
        return _spellcasting_modifier(ctx, token)
    if token == _TOKEN_SPELL_DC:
        return 8 + ctx.caster_proficiency_bonus + _spellcasting_modifier(ctx, token)

    ability_match = _ABILITY_MOD_RE.match(token)
    if ability_match is not None:
        return ctx.ability_mod(ability_match.group(1))

    if token.startswith(_SCALE_PREFIX):
        # Pre-resolved carrier lookup (no loader I/O here — purity). The key is
        # the full dotted suffix. Int (number/distance/count) substitutes into
        # the arithmetic; a dice-expr STRING substitutes verbatim into the
        # formula string before ``d20.parse`` (it cannot be an int token).
        key = token[len(_SCALE_PREFIX) :]
        value = ctx.scale_values.get(key)
        if value is None:
            _LOGGER.warning("roll_data_scale_unresolved token=%s", token)
            raise ValueError(f"Unresolved @scale token (absent from carrier): {token!r}")
        return value

    if token == _TOKEN_WALK_SPEED and effect_target is not None:
        return effect_target.base_speed

    if token == _TOKEN_SCALING and ctx.scaling_value is not None:
        return ctx.scaling_value

    if token == _TOKEN_ITEM_USES and ctx.item_uses_remaining is not None:
        return ctx.item_uses_remaining

    if ctx.summon_roll_data is not None:
        if token == _TOKEN_SUMMON_LEVEL:
            return ctx.summon_roll_data.level
        if token == _TOKEN_SUMMON_MOD:
            return ctx.summon_roll_data.mod

    class_levels_match = _CLASS_LEVELS_RE.match(token)
    if class_levels_match is not None:
        class_slug = class_levels_match.group(1)
        level = ctx.class_levels.get(class_slug)
        if level is None:
            _LOGGER.warning("roll_data_scale_unresolved token=%s", token)
            raise ValueError(f"Unresolved @classes levels token (absent from carrier): {token!r}")
        return level

    skill_match = _SKILL_PASSIVE_RE.match(token)
    if skill_match is not None:
        return _resolve_skill_passive(skill_match.group(1), ctx, token)

    _LOGGER.warning("roll_data_token_unhandled token=%s", token)
    raise ValueError(f"Unhandled roll-data token: {token!r}")


def _resolve_skill_passive(code: str, ctx: ActivityResolutionContext, token: str) -> int:
    """SRD 5.2 passive skill score for the caster: ``10 + ability modifier +
    Proficiency Bonus (doubled with Expertise) when proficient`` — a
    stat-block on-hit trait's own DC (the Crocodile's Bite: "escape DC"
    equal to its passive Athletics). ``ctx.ability_mod``/
    ``ctx.caster_proficiency_bonus`` already read the acting stat block (the
    caster's own, or its form's under a transform, C21), and
    ``ctx.caster.skill_proficiencies``/``.skill_expertise`` are kept in step
    with it the same way (``orchestrator._apply_transform``).
    """
    slug = SKILL_CODE_TO_SLUG.get(code)
    ability = skill_ability(slug) if slug is not None else None
    if slug is None or ability is None:
        _LOGGER.warning("roll_data_skill_unhandled token=%s", token)
        raise ValueError(f"Unresolved @skills passive token (unknown skill code): {token!r}")
    proficient = slug in ctx.caster.skill_proficiencies
    expertise = proficient and slug in ctx.caster.skill_expertise
    prof = ctx.caster_proficiency_bonus * (2 if expertise else 1) if proficient else 0
    return 10 + ctx.ability_mod(ability) + prof


def _spellcasting_modifier(ctx: ActivityResolutionContext, token: str) -> int:
    if ctx.spellcasting_ability is not None:
        return ctx.ability_mod(ctx.spellcasting_ability)
    if ctx.ungoverned_spell_modifier is not None:
        return ctx.ungoverned_spell_modifier
    raise MissingSpellcastingAbilityError(
        f"{token!r} requires a spellcasting ability but the caster has none"
    )
