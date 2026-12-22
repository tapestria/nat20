"""Seeded dice for the Activity resolver.

* ``roll_expr`` walks a parsed
  ``d20`` AST and draw each die from the *passed-in* ``random.Random`` so every
  roll lands in the same seed stream. ``d20.roll()`` is never used; it draws from
  d20's global RNG and is not seedable.
* ``roll_damage_part`` applies scaling (cantrip / upcast) BEFORE crit doubling,
  then walks via the seeded rng. The crit doubler doubles ``d20.ast.Dice.num`` only,
  never numeric modifiers (SRD §Critical Hits — dice twice, modifier once).

A product (``*``) means one of two things, by whether both sides roll dice:

* dice on both sides — the left side counts separate rolls of the right side.
  ``(1d3) * 2d6`` rolls the 1d3 once, then 2d6 that many times, and sums them.
  SRD 5.2 Poisoned Darts: "struck by 1d3 darts, taking 3 (1d6) Poison damage
  per dart". The range is that of multiplying the two totals; the odds are not.
  The count is no damage die, so neither a Critical Hit nor a die floor
  touches it, and a count below 1 rolls nothing.
* otherwise — plain multiplication of the two totals. ``1d4 * 10`` (the Wand of
  Wonder's Stream of Gems) is 10, 20, 30 or 40.

Either way the left side draws first, so a seed fixes the draws.

``rolled_expr`` and ``rolled_damage_part`` return a ``RolledDice``: every face
drawn and the flat rest, whose ``total`` is the number ``roll_expr`` and
``roll_damage_part`` return.

Damage-part → expression mirrors Foundry's ``shared/damage-field.mjs``
(``_automaticFormula`` / ``scaledFormula``): ``{number}d{denomination}`` with an
optional ``+{bonus}``, ``custom.formula`` overriding when ``custom.enabled``, and
``scaling.mode in {"whole","half"}`` driving how many dice an ``increase`` adds.
"""

from __future__ import annotations

import copy
import logging
import random
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

import d20

from dnd5e_engine.events import DamageRoll, DiceGroup, DiceRole

if TYPE_CHECKING:
    from dnd5e_srd_data.schema.common import DamagePart, DamagePartBlock

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class RolledDice:
    """An evaluated dice expression: the groups drawn, in draw order, and the
    flat rest. ``a + b`` is both rolls, ``a``'s drawn first."""

    dice: tuple[DiceGroup, ...] = ()
    flat_bonus: int = 0

    @property
    def total(self) -> int:
        return self.flat_bonus + sum(
            group.multiplier * sum(max(face, group.minimum) for face in group.faces)
            for group in self.dice
            if group.role == "damage"
        )

    def __add__(self, other: RolledDice) -> RolledDice:
        return RolledDice(self.dice + other.dice, self.flat_bonus + other.flat_bonus)

    def times(self, factor: int) -> RolledDice:
        """This roll multiplied by a number; its count and dropped dice, which
        add nothing, are left as they are."""
        return RolledDice(
            tuple(
                group.model_copy(update={"multiplier": group.multiplier * factor})
                if group.role == "damage"
                else group
                for group in self.dice
            ),
            self.flat_bonus * factor,
        )

    def unused(self, role: DiceRole) -> RolledDice:
        """The same draws as dice that add nothing, for ``role``."""
        return RolledDice(tuple(group.model_copy(update={"role": role}) for group in self.dice))

    def as_damage_roll(self) -> DamageRoll:
        """The breakdown ``DamageApplied.roll`` reports."""
        return DamageRoll(dice=self.dice, flat_bonus=self.flat_bonus, total=self.total)


def damage_part_to_expr(part: DamagePart | DamagePartBlock) -> str:
    """Build a ``d20`` dice expression string from a damage primitive.

    * Weapon ``DamagePart`` (``common.py:125``) carries a verbatim ``.dice``
      string ("1d8", "2d6+3") — passed through unchanged.
    * Activity ``DamagePartBlock`` (``common.py:313``) mirrors Foundry's
      ``DamageData._automaticFormula``: ``{number}d{denomination}`` plus an
      optional ``+{bonus}``; ``custom.formula`` wins when ``custom.enabled``.
    """
    dice = getattr(part, "dice", None)
    if dice is not None:
        return str(dice)
    return _block_to_expr(part)  # type: ignore[arg-type]


def _block_to_expr(part: DamagePartBlock, *, die_increase: int = 0) -> str:
    """Foundry ``DamageData._automaticFormula(increase)`` — number+increase dice
    of the configured denomination, with the bonus appended."""
    if part.custom.enabled:
        formula = part.custom.formula
        if die_increase:
            formula = _bump_first_die_count(formula, die_increase)
        return formula

    number = (part.number or 0) + die_increase
    formula = ""
    if number and part.denomination:
        formula = f"{number}d{part.denomination}"
    if part.bonus:
        formula = f"{formula}+{part.bonus}" if formula else part.bonus
    return formula


def _bump_first_die_count(formula: str, die_increase: int) -> str:
    """Foundry ``scaledFormula`` custom-branch: increase the leading die count.

    Mirrors ``formula.replace(/^(\\d)+d/, n => (n + dieIncrease) + 'd')`` — only
    the first die term's count is bumped; the rest of the formula is untouched.
    """

    def _bump(match: re.Match[str]) -> str:
        return f"{int(match.group(1)) + die_increase}d"

    return re.sub(r"^(\d+)d", _bump, formula, count=1)


def _parse(expr: str) -> d20.Expression:
    """Parse ``expr``, re-raising d20 parse failures as ``ValueError``.

    An empty or malformed expression (e.g. a
    ``DamagePartBlock`` whose ``_block_to_expr`` yields ``""``) raises
    ``d20.RollSyntaxError``, which is not a ``ValueError`` subclass. Callers that
    wire these rolls in catch the stdlib class, so wrap at the single parse site.
    """
    try:
        return d20.parse(expr)
    except d20.RollError as exc:
        raise ValueError(f"Unparseable dice expression: {expr!r}") from exc


def roll_expr(expr: str, rng: random.Random, *, crit: bool = False) -> int:
    """The total of ``rolled_expr``."""
    return rolled_expr(expr, rng, crit=crit).total


def rolled_expr(expr: str, rng: random.Random, *, crit: bool = False) -> RolledDice:
    """Parse ``expr`` and evaluate it against ``rng`` for deterministic dice.

    Each ``Dice`` node draws
    ``num`` faces via ``rng.randint(1, size)``; literals and +/- operators fold
    as written, and ``*`` as the module docstring says. Deterministic for a
    fixed seed.

    ``crit=True`` applies SRD §Critical Hits doubling through the SAME
    ``_double_dice`` idiom ``rolled_damage_part`` uses (each ``Dice.num`` doubles —
    ``3d6`` rolls as six sequential d6 draws; literal modifiers untouched), so a
    crit-doubled sidecar expression (the Sneak Attack rider) lands in the seeded
    stream exactly like a crit-doubled damage part.
    """
    ast = _parse(expr)
    if crit:
        ast = _double_dice(ast)
    return _eval_node(ast.roll, rng)


def _eval_node(node: d20.ast.Node, rng: random.Random, die_floor: int | None = None) -> RolledDice:
    if isinstance(node, d20.ast.Literal):
        return RolledDice(flat_bonus=int(node.value))
    if isinstance(node, d20.ast.Dice):
        size = int(node.size)
        faces = tuple(rng.randint(1, size) for _ in range(int(node.num)))
        if not faces:
            return RolledDice()
        # A floor (SRD 5.2 Great Weapon Fighting) changes what a face counts as,
        # never the number of draws, so the seeded stream is the same with or
        # without it.
        minimum = 1 if die_floor is None else die_floor
        return RolledDice((DiceGroup(die_size=size, faces=faces, minimum=minimum),))
    if isinstance(node, d20.ast.UnOp):
        inner = _eval_node(node.value, rng, die_floor)
        if node.op == "+":
            return inner
        if node.op == "-":
            return inner.times(-1)
        raise ValueError(f"Unsupported unary op in dice expression: {node.op!r}")
    if isinstance(node, d20.ast.BinOp):
        if _is_counted_roll(node):
            count = _eval_node(node.left, rng)
            rolled = count.unused("count")
            for _ in range(count.total):
                rolled += _eval_node(node.right, rng, die_floor)
            return rolled
        left = _eval_node(node.left, rng, die_floor)
        right = _eval_node(node.right, rng, die_floor)
        if node.op == "+":
            return left + right
        if node.op == "-":
            return left + right.times(-1)
        if node.op == "*":
            # At most one side rolls dice (``_is_counted_roll``): the other is a
            # number.
            return left.times(right.total) if _has_dice(node.left) else right.times(left.total)
        raise ValueError(f"Unsupported binary op in dice expression: {node.op!r}")
    if isinstance(node, d20.ast.Parenthetical):
        return _eval_node(node.value, rng, die_floor)
    raise ValueError(f"Unsupported node in dice expression: {type(node).__name__}")


def _is_counted_roll(node: d20.ast.Node) -> bool:
    """Whether ``node`` is a product whose left side counts rolls of its right
    side: dice on both sides (see the module docstring)."""
    return (
        isinstance(node, d20.ast.BinOp)
        and node.op == "*"
        and _has_dice(node.left)
        and _has_dice(node.right)
    )


def _has_dice(node: d20.ast.Node) -> bool:
    return d20.utils.dfs(node, lambda child: isinstance(child, d20.ast.Dice)) is not None


def roll_damage_part(
    part: DamagePart | DamagePartBlock,
    rng: random.Random,
    *,
    crit: bool = False,
    die_floor: int | None = None,
    character_level: int | None = None,
    slot_level: int | None = None,
    base_level: int | None = None,
) -> int:
    """The total of ``rolled_damage_part``."""
    return rolled_damage_part(
        part,
        rng,
        crit=crit,
        die_floor=die_floor,
        character_level=character_level,
        slot_level=slot_level,
        base_level=base_level,
    ).total


def rolled_damage_part(
    part: DamagePart | DamagePartBlock,
    rng: random.Random,
    *,
    crit: bool = False,
    die_floor: int | None = None,
    character_level: int | None = None,
    slot_level: int | None = None,
    base_level: int | None = None,
) -> RolledDice:
    """Roll a damage part against ``rng``, applying scaling then crit doubling.

    Order: cantrip / upcast scaling is
    folded into the dice count FIRST, then crit doubling doubles the (already
    scaled) dice count. Crit doubles dice only, never the modifier.

    * ``die_floor`` raises every rolled face to at least that value — Great
      Weapon Fighting's 3.
    * ``character_level`` drives cantrip scaling (SRD §Cantrips: 1 die ≤4, 2
      dice 5–10, 3 dice 11–16, 4 dice 17+), applied via the part's
      ``scaling.number`` step size — mirrors Foundry treating cantrip growth as
      an ``increase`` of (tier − 1).
    * ``slot_level`` / ``base_level`` drive upcast scaling. ``increase`` =
      slots above base, halved for ``scaling.mode == "half"``. There are two
      Foundry scaling mechanisms; a part uses whichever its ``scaling`` block
      sets. The SRD corpus is XOR (a part sets one or the other), and the guard
      below ENFORCES that XOR — if both are set, ``scaling.formula`` wins and the
      dice-count path is skipped (see ``_scaling_die_increase``):
        - ``scaling.number`` set (and no ``scaling.formula``) → each step adds
          ``scaling.number`` dice of the part's denomination (Foundry
          ``scaledFormula`` die-count branch).
        - ``scaling.formula`` set → each step adds the (already @-token-resolved)
          ``scaling.formula`` once, rolled off the same seeded rng so a dice
          formula stays deterministic (Foundry ``scaledFormula`` formula branch).
    """
    steps = _scaling_steps(
        part,
        character_level=character_level,
        slot_level=slot_level,
        base_level=base_level,
    )
    die_increase = _scaling_die_increase(part, steps)
    expr = (
        _block_to_expr(part, die_increase=die_increase)  # type: ignore[arg-type]
        if getattr(part, "dice", None) is None
        else str(part.dice)  # type: ignore[union-attr]
    )

    ast = _parse(expr)
    if crit:
        ast = _double_dice(ast)
    rolled = _eval_node(ast.roll, rng, die_floor)
    return rolled + _scaling_formula_bonus(part, steps, rng)


def _scaling_steps(
    part: DamagePart | DamagePartBlock,
    *,
    character_level: int | None,
    slot_level: int | None,
    base_level: int | None,
) -> int:
    """Number of scaling steps above base for ``part``.

    Weapon ``DamagePart`` has no scaling block → never scales (0 steps). For a
    ``DamagePartBlock`` the step count is gated by the spell's BASE level so the
    two SRD scaling mechanisms never both fire on one part:

    * cantrip (``base_level == 0`` — the EXPLICIT cantrip marker):
      ``character_level`` → SRD tier dice count → steps = tier−1. A leveled
      spell's ``character_level`` is inert here.
    * leveled spell (``base_level >= 1``): ``slot_level − base_level``, halved
      when ``scaling.mode == "half"``. The cantrip table is never consulted.
    * non-spell (``base_level is None`` — item / monster activity): NO scaling
      at all, even when a ``character_level`` is passed. Items don't cantrip-scale
      (an explicit cantrip carries ``base_level == 0``), and a ``None`` base level
      cannot drive the upcast path either.

    A non-``half``/``whole`` mode with scaling content is unsupported; when such
    a part is upcast it is logged loudly and yields 0 steps rather than silently
    mis-scaling.
    """
    scaling = getattr(part, "scaling", None)
    if scaling is None:
        return 0

    # Cantrip scaling requires the EXPLICIT cantrip marker ``base_level == 0``.
    # ``base_level is None`` is a non-spell (item / monster) activity: a passed
    # ``character_level`` must NOT cantrip-scale it (regression — item activities
    # like Ring of the Ram / basic poison carry no spell level but still pass the
    # caster's level through ``resolve_attack`` / ``resolve_damage``).
    if base_level == 0 and character_level is not None:
        return _cantrip_dice_count(character_level) - 1
    if slot_level is not None and base_level is not None and base_level >= 1:
        steps = max(slot_level - base_level, 0)
        if scaling.mode == "half":
            return steps // 2
        if scaling.mode in ("whole", ""):
            return steps
        if steps and (scaling.number is not None or scaling.formula):
            _LOGGER.warning(
                "scaling_mode_unsupported mode=%s number=%s formula=%s",
                scaling.mode,
                scaling.number,
                scaling.formula,
            )
        return 0
    return 0


def _scaling_die_increase(part: DamagePart | DamagePartBlock, steps: int) -> int:
    """Foundry ``scaledFormula`` die-count delta: ``scaling.number * steps``.

    Defaults the per-step die count to 1 when ``scaling.number`` is unset (cantrip
    growth). A part that scales via ``scaling.formula`` contributes NO extra dice
    here — its growth is the flat bonus, not dice.

    ``scaling.formula`` and the dice-count path are treated as MUTUALLY EXCLUSIVE:
    when a formula is set it WINS and the dice-count path is skipped entirely, even
    if ``scaling.number`` is also set. The canonical SRD corpus is XOR (a part sets
    one or the other), so live cases are unaffected; the guard only stops a
    hypothetical both-set block from over-scaling (extra dice AND an extra formula).
    This diverges from Foundry's ``scaledFormula``, which sums both when both are
    set — a deliberate choice: nothing in the corpus exercises that branch, and
    over-scaling silently is the worse failure mode.
    """
    scaling = getattr(part, "scaling", None)
    if scaling is None or not steps:
        return 0
    # ``formula`` set → flat-formula path wins; add no dice (XOR guard).
    if scaling.formula:
        return 0
    # ``number`` unset (and no formula): cantrip growth defaults to 1 die/step.
    if scaling.number is None:
        return steps
    return int(scaling.number) * steps


def _scaling_formula_bonus(
    part: DamagePart | DamagePartBlock, steps: int, rng: random.Random
) -> RolledDice:
    """Foundry ``scaledFormula`` formula branch: add ``scaling.formula`` per step.

    The formula's @-tokens are resolved upstream (``formula.resolve_damage_block``)
    before this point; a literal ("5") folds to its value and a dice formula draws
    from the seeded ``rng`` so determinism holds. Added ``steps`` times.
    """
    scaling = getattr(part, "scaling", None)
    if scaling is None or not steps or not scaling.formula:
        return RolledDice()
    # Roll the formula once per step (independent draws when it carries dice;
    # identical to multiply for the flat literals in the SRD corpus).
    return sum((rolled_expr(scaling.formula, rng) for _ in range(steps)), RolledDice())


def _cantrip_dice_count(character_level: int) -> int:
    """SRD §Cantrips scaling table."""
    if character_level < 5:
        return 1
    if character_level < 11:
        return 2
    if character_level < 17:
        return 3
    return 4


def _double_dice(ast: d20.ast.Node) -> d20.ast.Node:
    """SRD §Critical Hits — double every ``Dice.num``, leave literals alone.

    Returns a copy with each ``Dice(num, size)`` rebuilt as
    ``Dice(num*2, size)``; numeric modifiers are untouched, and so is the count
    of a counted roll (``(1d3) * 2d6`` doubles the 2d6 alone: a Critical Hit
    rolls "the attack's damage dice twice", and the 1d3 is not one of them).
    """
    if isinstance(ast, d20.ast.Dice):
        return d20.ast.Dice(ast.num * 2, ast.size)
    doubled = copy.copy(ast)
    first = 1 if _is_counted_roll(ast) else 0
    for index, child in enumerate(ast.children[first:], start=first):
        doubled.set_child(index, _double_dice(child))
    return doubled
