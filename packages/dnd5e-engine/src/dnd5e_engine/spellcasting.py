"""Pure SRD 5.2 spellcasting tables and derivations (C17).

Zero I/O, zero host imports. Loader access (class slug -> ``spellcasting.progression``)
stays with ``build_spec.derive_multiclass_slots``; this module reads only the
value-typed inputs it is handed.

SRD 5.2 ground truth (``content24/``):

* §Spell Slots — *"For example, a level 3 Wizard has four level 1 spell slots and
  two level 2 slots."* The per-level table is the Multiclass Spellcaster table
  (``chapter-2/character-creation.yml:784``), numerically identical to Foundry's
  ``SPELL_SLOT_TABLE`` (``module/config.mjs:3027``).
* §Multiclassing — *"All your levels in the Bard, Cleric, Druid, Sorcerer, and
  Wizard classes; Half your levels (round up) in the Paladin and Ranger classes."*
  Foundry parity: ``half`` = divisor 2 round UP, ``third`` = divisor 3 round DOWN,
  rounding applied PER CLASS before summing (``computeProgression``). A single
  half-caster therefore has slots at level 1 (``ceil(1/2) == 1``) — the 2014
  table's empty level-1 row is NOT what this repo pins. Foundry's own
  ``computeProgression`` also treats ``artificer`` as a half-caster (divisor
  2, round up) rather than contributing nothing; that Foundry-parity
  behaviour is kept here even though it is corpus-inert — no SRD class in
  this repo's dataset carries the ``artificer`` progression.
* Pact Magic — *"You regain all expended Pact Magic spell slots when you finish a
  Short or Long Rest. … when you're a level 5 Warlock, you have two level 3 spell
  slots."* Foundry ``pactCastingProgression`` (``config.mjs:3053``); Pact levels
  never enter the multiclass total.
"""

from __future__ import annotations

import ast
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal, NamedTuple

from dnd5e_srd_data.schema.common import UtilityActivity

if TYPE_CHECKING:
    from dnd5e_srd_data.schema.common import Activity, DamagePartBlock
    from dnd5e_srd_data.schema.spell import Spell

SpellcastingProgression = Literal["full", "half", "third", "pact", "none", "artificer"]

#: Foundry ``SPELL_SLOT_TABLE`` — row i = caster level i+1, entries = slot
#: counts for spell levels 1..len.
SPELL_SLOT_TABLE: Final[tuple[tuple[int, ...], ...]] = (
    (2,),
    (3,),
    (4, 2),
    (4, 3),
    (4, 3, 2),
    (4, 3, 3),
    (4, 3, 3, 1),
    (4, 3, 3, 2),
    (4, 3, 3, 3, 1),
    (4, 3, 3, 3, 2),
    (4, 3, 3, 3, 2, 1),
    (4, 3, 3, 3, 2, 1),
    (4, 3, 3, 3, 2, 1, 1),
    (4, 3, 3, 3, 2, 1, 1),
    (4, 3, 3, 3, 2, 1, 1, 1),
    (4, 3, 3, 3, 2, 1, 1, 1),
    (4, 3, 3, 3, 2, 1, 1, 1, 1),
    (4, 3, 3, 3, 3, 1, 1, 1, 1),
    (4, 3, 3, 3, 3, 2, 1, 1, 1),
    (4, 3, 3, 3, 3, 2, 2, 1, 1),
)

#: Foundry ``pactCastingProgression`` densified — row i = warlock level i+1 -> (slot_level, count).
PACT_SLOT_TABLE: Final[tuple[tuple[int, int], ...]] = (
    (1, 1),
    (1, 2),
    (2, 2),
    (2, 2),
    (3, 2),
    (3, 2),
    (4, 2),
    (4, 2),
    (5, 2),
    (5, 2),
    (5, 3),
    (5, 3),
    (5, 3),
    (5, 3),
    (5, 3),
    (5, 3),
    (5, 4),
    (5, 4),
    (5, 4),
    (5, 4),
)

_DIVISOR: Final[dict[str, tuple[int, bool]]] = {
    # progression -> (divisor, round_up)
    "full": (1, False),
    "half": (2, True),
    "third": (3, False),
    "artificer": (2, True),
}


def _check_level(level: int) -> None:
    if not 1 <= level <= 20:
        raise ValueError(f"level must be within 1..20, got {level}")


def effective_caster_level(progression: SpellcastingProgression, level: int) -> int:
    """Levels a single class contributes to the Spellcasting-feature total.

    ``full`` 1:1; ``half`` ``ceil(level / 2)``; ``third`` ``floor(level / 3)``;
    ``artificer`` is also a half-caster (``ceil(level / 2)``, Foundry parity —
    corpus-inert, no SRD class here carries it); ``pact`` / ``none`` contribute
    0 (Pact Magic is its own pool).
    """
    _check_level(level)
    rule = _DIVISOR.get(progression)
    if rule is None:
        return 0
    divisor, round_up = rule
    return math.ceil(level / divisor) if round_up else level // divisor


def slots_for_caster_level(caster_level: int) -> dict[int, int]:
    """Multiclass Spellcaster table row for a (possibly multiclass) caster level; ``{}`` at 0."""
    if caster_level <= 0:
        return {}
    if caster_level > 20:
        raise ValueError(f"caster level must be within 0..20, got {caster_level}")
    row = SPELL_SLOT_TABLE[caster_level - 1]
    return {slot_level: count for slot_level, count in enumerate(row, start=1)}


def derive_spell_slots(
    class_slug: str, progression: SpellcastingProgression, level: int
) -> dict[int, int]:
    """Single-class Spellcasting-feature slots ``{slot_level: count}``.

    ``class_slug`` is carried for error messages / provenance only — the table
    is keyed by ``progression``, which the caller reads off
    ``Class.spellcasting.progression``. ``pact``/``none`` yield ``{}``.
    """
    _check_level(level)
    if progression in ("pact", "none"):
        return {}
    return slots_for_caster_level(effective_caster_level(progression, level))


def derive_pact_slots(level: int) -> dict[int, int]:
    """Pact Magic pool for a Warlock ``level`` — all slots share ONE level."""
    _check_level(level)
    slot_level, count = PACT_SLOT_TABLE[level - 1]
    return {slot_level: count}


def multiclass_caster_level(
    classes: Mapping[str, tuple[SpellcastingProgression, int]],
) -> int:
    """SRD §Multiclassing Spell Slots — per-class rounded contributions, summed."""
    return sum(effective_caster_level(prog, lvl) for prog, lvl in classes.values())


_ITEM_LEVEL_TOKEN: Final = "@item.level"


def count_scales_with_cast_level(count_formula: str) -> bool:
    """True when a Foundry ``target.affects.count`` formula genuinely encodes the
    upcast mechanic — i.e. it references ``@item.level`` (the cast's slot
    level). A blank formula, or a FIXED marker like ``"1"`` (the schema default
    that a plain single-target damage/save/utility activity carries — Hex,
    Hunter's Mark, Revivify, Wall of Fire's per-creature save, ...), is NOT an
    upcast mechanic: it must not engage the count-expansion machinery (target
    fan-out, damage dice-scaling suppression) at all. The single source of truth
    both ``counted_activity`` and ``activities/damage.py``'s dice-scaling guard
    consult.
    """
    return bool(count_formula.strip()) and _ITEM_LEVEL_TOKEN in count_formula


#: The spells that affect as many creatures in range as the caster names, by the
#: kind of the activity that does. SRD 5.2 Beacon of Hope: "Choose any number of
#: creatures within range"; Divine Word: "Each creature of your choice in range". The
#: data leaves their count blank, as it does where a spell affects one.
_ANY_NUMBER: Final = {
    "animal-shapes": "utility",
    "beacon-of-hope": "utility",
    "compulsion": "save",
    "divine-word": "save",
    "enthrall": "save",
    "mass-heal": "heal",
    "pass-without-trace": "utility",
    "seeming": "save",
}
#: Counts the data has as the cast's lowest level gives them. SRD 5.2 Jump: "You can
#: target one additional creature for each spell slot level above 1."
_COUNT_BY_LEVEL: Final = {"jump": _ITEM_LEVEL_TOKEN}
#: How far from its first target a spell reaches the others it is on. SRD 5.2 Chain
#: Lightning: "as many as three other targets of your choice, each of which must be
#: within 30 feet of the first target".
LEAPS_FT: Final[Mapping[str, int]] = {"chain-lightning": 30}
_CREATURES = frozenset({"creature", "creatureOrObject", "willing"})
#: Of a fixed count above 1, only what the cast itself does to each creature counts:
#: Dimension Door's damage, "2 willing", is for arriving where somebody stands.
_FIXED_COUNT_KINDS = frozenset({"heal", "save", "utility"})


def counted_activity(spell: Spell, activities: Sequence[Activity]) -> Activity | None:
    """The one of ``activities`` whose count says how many creatures a cast of
    ``spell`` affects (``creatures_affected``); ``None`` for a spell on one
    creature, or whose area says whom it affects."""
    return next((a for a in activities if _counts_creatures(spell, a)), None)


def _counts_creatures(spell: Spell, activity: Activity) -> bool:
    if activity.kind == _ANY_NUMBER.get(spell.slug):
        return True
    affects = activity.target.affects
    if affects.type not in _CREATURES or activity.target.template.type:
        return False
    count = _count_formula(spell, activity)
    if count_scales_with_cast_level(count):
        return True
    return activity.kind in _FIXED_COUNT_KINDS and count.isdigit() and int(count) > 1


def _count_formula(spell: Spell, activity: Activity) -> str:
    return _COUNT_BY_LEVEL.get(spell.slug, activity.target.affects.count.strip())


def creatures_affected(spell: Spell, activity: Activity, *, cast_level: int) -> int:
    """How many creatures a cast of ``spell`` at ``cast_level`` affects by its
    ``counted_activity``: SRD 5.2 Aid's three, Bless's three and "one additional
    creature for each spell slot level above 1". ``sys.maxsize`` for any number."""
    if spell.slug in _ANY_NUMBER:
        return sys.maxsize
    count = resolve_target_count(_count_formula(spell, activity), cast_level=cast_level)
    return 1 if count is None else count


#: The spells whose damage activity is dealt by the caster's later hits, not by
#: the cast. SRD 5.2 Hunter's Mark: "you deal an extra 1d6 Force damage to the
#: target whenever you hit it with an attack roll"; Hex reads the same with
#: Necrotic damage.
_ON_HIT_DAMAGE_SPELLS = frozenset({"hunters-mark", "hex"})


def on_hit_extra_damage(spell: Spell) -> tuple[DamagePartBlock, ...]:
    """The damage ``spell``'s caster adds to each attack roll that hits the
    creature the spell is on; empty for a spell that adds none."""
    return tuple(
        part
        for activity in spell.activities
        if spell.slug in _ON_HIT_DAMAGE_SPELLS and activity.kind == "damage"
        for part in activity.damage.parts
    )


#: The spells whose cast carries no harm of its own in the data, only a free
#: activity for what the spell then does: that first use resolves with the cast.
#: SRD 5.2 Spirit Guardians: "whenever the Emanation enters a creature's space
#: ..., the creature must make a Wisdom saving throw". Delayed Blast Fireball is
#: here so that its cast stays refused: its damage counts turns no one tracks.
_FIRST_USE_AT_CAST = frozenset(
    {
        "conjure-celestial",
        "delayed-blast-fireball",
        "dragons-breath",
        "flame-blade",
        "heat-metal",
        "spirit-guardians",
        "stinking-cloud",
    }
)
_HARMFUL_KINDS = frozenset({"attack", "damage", "save"})

#: Activities only a later turn or event calls for that nothing in the data
#: marks as such, by id. SRD 5.2 Haste: "When the spell ends, the target is
#: Incapacitated"; Heat Metal's Bonus Action "on each of your later turns";
#: Call Lightning's fourth die "if you're outdoors in a storm"; Detect
#: Thoughts' probe "on your next turn"; Meld into Stone's damage on expulsion;
#: Shillelagh's and Freezing Sphere's other uses; Spike Growth's damage "when a
#: creature moves into or within the area"; Aura of Life's Hit Point "when an
#: ally with 0 Hit Points starts its turn in the aura"; Dimension Door's damage "if
#: you, the other creature, or both would arrive in a space occupied by a creature".
_LATER_ACTIVITIES: Final = {
    "aura-of-life": ("heal",),
    "call-lightning": ("damage",),
    "detect-thoughts": ("Probe Deeper",),
    "dimension-door": ("damage",),
    "freezing-sphere": ("Freeze Water",),
    "haste": ("Apply Lethargy",),
    "heat-metal": ("Reheat",),
    "meld-into-stone": ("damage",),
    "shillelagh": ("Spellcasting Attack",),
    "spike-growth": ("damage",),
}

_SPARE_THE_DYING: Final = "spare-the-dying"

#: The activities of which one cast does exactly one, by name, the first being
#: what a cast that names none does. SRD 5.2 Wall of Fire: "a wall up to 60 feet
#: long ... or a ringed wall"; Bestow Curse: "Choose one of the following".
_ALTERNATIVES: Final = {
    "alter-self": ("Aquatic Adaptation", "Change Appearance", "Natural Weapons"),
    "bestow-curse": ("Curse Ability", "Curse Attacks", "Curse Actions", "Curse Resilience"),
    "blade-barrier": ("Blade Wall", "Blade Ring"),
    "conjure-celestial": ("Searing Light", "Healing Light"),
    "control-water": ("Create Whirlpool", "Flood, Part, or Redirect"),
    "divine-smite": ("Cast", "Unholy Creature Damage"),
    "freezing-sphere": ("Cast and Fire", "Cast and Hold"),
    "prismatic-wall": ("Create Wall", "Create Globe"),
    "wall-of-fire": ("Create Wall", "Create Ring"),
    "wall-of-ice": ("Create Globe", "Create Panels"),
    "wall-of-thorns": ("Create Wall", "Create Circle"),
    "wind-wall": ("Create Single Wall", "Create Segmented Wall"),
}
#: SRD 5.2 Divine Smite: "The damage increases by 1d8 if the target is a Fiend
#: or an Undead."
_UNHOLY = frozenset({"fiend", "undead"})


#: The spells whose activity offers one of its effects, not all of them. SRD 5.2
#: Hex: "choose one ability"; Enlarge/Reduce: "one of the options"; Protection
#: from Energy: "choose one of the following damage types".
_EFFECT_CHOICES = frozenset(
    {
        "bestow-curse",
        "blindness-deafness",
        "calm-emotions",
        "contagion",
        "enhance-ability",
        "enlarge-reduce",
        "eyebite",
        "fire-shield",
        "guidance",
        "hex",
        "protection-from-energy",
        "resistance",
    }
)


class CastOption(NamedTuple):
    """One of the things a cast chooses between: ``id`` is what
    ``PlayerIntent.activity_id`` takes, the id of an activity or of an effect."""

    id: str
    name: str


def cast_options(spell: Spell) -> tuple[CastOption, ...]:
    """What the caster of ``spell`` chooses between when casting it, the first
    being what a cast that names none does; empty for a spell with nothing to
    choose. Divine Smite's two amounts are the target's kind, not a choice."""
    if spell.slug == "divine-smite":
        return ()
    options: list[CastOption] = []
    for activity in _alternatives(spell) or _with_effect_choice(spell):
        offered = _offered_effects(spell, activity)
        options.extend(offered or [CastOption(activity.id, activity.name)])
    return tuple(options)


def _alternatives(spell: Spell) -> tuple[Activity, ...]:
    by_name: dict[str, Activity] = {}
    for activity in spell.activities:
        by_name.setdefault(activity.name, activity)
    return tuple(by_name[name] for name in _ALTERNATIVES.get(spell.slug, ()) if name in by_name)


def _with_effect_choice(spell: Spell) -> tuple[Activity, ...]:
    """The cast's activity, when the caster picks one of its effects."""
    return tuple(
        a for a in spell.activities if a.consumption.spell_slot and _offered_effects(spell, a)
    )


def _offered_effects(spell: Spell, activity: Activity) -> list[CastOption]:
    landed = _landed_effect_ids(activity)
    if spell.slug not in _EFFECT_CHOICES or len(landed) < 2:
        return []
    return [CastOption(e.id, e.name) for e in spell.passive_effects if e.id in landed]


def later_activities(spell: Spell) -> tuple[Activity, ...]:
    """The activities of ``spell`` that belong to a later turn or event (a wall's
    damage at the end of a turn, Haste's lethargy) and that nothing in a combat
    resolves: a host applies them. The damage later hits deal
    (``on_hit_extra_damage``), Hunter's Mark's move (``move_mark``) and what a
    repeated save deals (``Spell.ending``: Weird) are not among them, being
    resolved."""
    if spell.slug in _ON_HIT_DAMAGE_SPELLS:
        return ()
    save = spell.ending.save if spell.ending is not None else None
    return tuple(
        a
        for a in spell.activities
        if (_is_later(spell, a) or _is_repeat(spell, a))
        and (save is None or a.id != save.failure_damage_activity)
    )


def cast_activities(
    spell: Spell, option_id: str | None = None, *, target_type: str | None = None
) -> list[Activity]:
    """The activities of ``spell`` a cast of it resolves.

    Left out are the damage later hits deal (``on_hit_extra_damage``), what
    belongs to a later turn (``later_activities``), and all but one of the
    things a cast chooses between: the one ``option_id`` names
    (``cast_options``), else the first. A cast naming something that is not
    such a choice resolves nothing. ``target_type`` is the target's creature
    type, which Divine Smite's extra die against a Fiend or an Undead reads.
    """
    options = cast_options(spell)
    if option_id is not None and option_id not in {o.id for o in options}:
        return []
    chosen = option_id or (options[0].id if options else None)
    alternatives = _alternatives(spell)
    if spell.slug == "divine-smite":
        unholy = (target_type or "").lower() in _UNHOLY
        chosen = alternatives[1 if unholy else 0].id
    names = {a.name for a in alternatives}
    return [
        _as_chosen(spell, activity, chosen)
        for activity in spell.activities
        if not (spell.slug in _ON_HIT_DAMAGE_SPELLS and activity.kind == "damage")
        and not _is_later(spell, activity)
        and not _is_repeat(spell, activity)
        and (activity.name not in names or _holds(spell, activity, chosen))
    ]


def _holds(spell: Spell, activity: Activity, chosen: str | None) -> bool:
    return chosen == activity.id or any(o.id == chosen for o in _offered_effects(spell, activity))


def _as_chosen(spell: Spell, activity: Activity, chosen: str | None) -> Activity:
    """``activity`` with the one effect chosen, and as its text has it at the
    cast. SRD 5.2 Ensnaring Strike: "While Restrained, the target takes 1d6
    Piercing damage at the start of each of its turns", so none yet; Call
    Lightning strikes "each creature within 5 feet of that point", where the
    data gives the cloud's 60."""
    if _offered_effects(spell, activity):
        kept = [e for e in getattr(activity, "effects", ()) if e.id == chosen]
        return activity.model_copy(update={"effects": kept})
    if spell.slug == "ensnaring-strike" and activity.kind == "save":
        return activity.model_copy(
            update={"damage": activity.damage.model_copy(update={"parts": []})}
        )
    if spell.slug == _SPARE_THE_DYING:
        # The engine makes the creature Stable; an effect named so would do nothing.
        return activity.model_copy(update={"effects": []})
    if spell.ending is not None and spell.ending.check is not None and activity.kind == "check":
        # SRD 5.2 Maze: "The target can take a Study action to attempt to escape", an
        # action of its own that nobody rolls at the cast.
        return UtilityActivity.model_validate(activity.model_dump(exclude={"kind", "check"}))
    if follows_a_hit(spell) and activity.kind == "damage":
        # "an extra ... damage from the attack": a Critical Hit doubles it.
        critical = activity.damage.critical.model_copy(update={"allow": True})
        damage = activity.damage.model_copy(update={"critical": critical})
        return activity.model_copy(update={"damage": damage})
    if spell.slug == "call-lightning" and activity.kind == "save":
        bolt = activity.target.template.model_copy(update={"size": "5"})
        return activity.model_copy(
            update={"target": activity.target.model_copy(update={"template": bolt})}
        )
    return activity


def _is_later(spell: Spell, activity: Activity) -> bool:
    named = _LATER_ACTIVITIES.get(spell.slug, ())
    if activity.name in named or (not activity.name and activity.kind in named):
        return True
    return (
        activity.kind in _HARMFUL_KINDS
        and not activity.consumption.spell_slot
        and spell.slug not in _FIRST_USE_AT_CAST
        and spell.slug not in _ON_HIT_DAMAGE_SPELLS
    )


def _is_repeat(spell: Spell, activity: Activity) -> bool:
    """Whether ``activity`` repeats the cast on a later turn.

    A spell the caster can aim again while it lasts carries the cast and the
    repeat as two activities landing the same effects, and only the cast
    expends a spell slot (``consumption.spell_slot``): Hunter's Mark's "Mark
    Creature" and "Move Mark" ("If the target drops to 0 Hit Points before this
    spell ends, you can take a Bonus Action to move the mark"), Hex's "Curse New
    Creature", Eyebite's "While Concentrating", Sunbeam's "Create New Sunbeam".
    """
    repeated = _landed_effect_ids(activity)
    if activity.consumption.spell_slot or not repeated:
        return False
    landed: set[str] = set()
    for other in spell.activities:
        if other.consumption.spell_slot:
            landed |= _landed_effect_ids(other)
    return repeated <= landed


def _landed_effect_ids(activity: Activity) -> set[str]:
    """The ids of the effects ``activity`` lands (a ``cast`` activity has none
    of its own: the spell it casts lands them)."""
    return {effect.id for effect in getattr(activity, "effects", ())}


def follows_a_hit(spell: Spell) -> Literal["melee", "any"] | None:
    """With what kind of weapon a creature must just have been hit for ``spell`` to be
    cast on it, an Unarmed Strike counting as Melee; ``None`` for a spell that needs no
    hit. SRD 5.2 Divine Smite: "Immediately after hitting a target with a Melee weapon
    or an Unarmed Strike"; Ensnaring Strike: "with a weapon"."""
    condition = (spell.casting_time.condition or "").casefold()
    if "after hitting" not in condition:
        return None
    return "melee" if "melee" in condition else "any"


def only_on_its_caster(spell: Spell) -> bool:
    """Whether a cast of ``spell`` can be on nobody but its caster: a Range of Self, no
    harm, and no other creature in its text or its area (Mirror Image, False Life)."""
    return (
        spell.range.units == "self"
        and all(
            activity.kind not in _HARMFUL_KINDS and activity.target.affects.type in ("", "self")
            for activity in cast_activities(spell)
        )
        and not any(a.kind == "heal" and a.target.template.type for a in spell.activities)
    )


def attack_count(spell: Spell, *, cast_level: int, caster_level: int) -> int | None:
    """The attack rolls one cast of ``spell`` makes when it makes several, each
    at a target of the caster's choice; ``None`` for every other spell. The
    dataset holds the number as text only.

    SRD 5.2 Eldritch Blast: "The spell creates two beams at level 5, three beams
    at level 11, and four beams at level 17." Scorching Ray: "You hurl three
    fiery rays", and "one additional ray for each spell slot level above 2".
    """
    if spell.slug == "eldritch-blast":
        return 1 + sum(caster_level >= level for level in (5, 11, 17))
    if spell.slug == "scorching-ray":
        return 1 + max(2, cast_level)
    return None


def resolve_target_count(count_formula: str, *, cast_level: int) -> int | None:
    """Foundry ``target.affects.count`` roll-data → int, with ``@item.level`` = the
    cast's slot level — SRD 5.2 Magic Missile: "You create three glowing darts
    of magical force. … The spell creates one more dart for each spell slot level
    above 1." (``target.affects.count == "2 + @item.level"``). Supports integer
    literals, ``+ - *`` and parentheses; any other ``@`` token or AST node raises
    ``ValueError`` (loud — never a silent ``eval``/``exec``, which bandit forbids
    here anyway). Blank/whitespace-only ⇒ ``None`` (no count semantics). Floors
    at 1 (a spell never targets fewer than one creature via this path).
    """
    if not count_formula.strip():
        return None
    expr = count_formula.replace(_ITEM_LEVEL_TOKEN, str(cast_level))
    if "@" in expr:
        raise ValueError(f"unsupported roll-data token in target count: {count_formula!r}")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"unparseable target count: {count_formula!r}") from exc
    return max(1, _eval_int(tree.body))


def _eval_int(node: ast.AST) -> int:
    """Restricted AST evaluator for ``resolve_target_count`` — literal ints, unary
    +/-, and binary +/-/* only. No name lookups, no calls, no attribute access:
    this is deliberately not ``eval``/``exec`` (bandit-forbidden in this repo)."""
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int)
        and not isinstance(node.value, bool)
    ):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        v = _eval_int(node.operand)
        return v if isinstance(node.op, ast.UAdd) else -v
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult)):
        a, b = _eval_int(node.left), _eval_int(node.right)
        if isinstance(node.op, ast.Add):
            return a + b
        if isinstance(node.op, ast.Sub):
            return a - b
        return a * b
    raise ValueError(f"unsupported expression node in target count: {type(node).__name__}")


_COMPONENT_ORDER: Final[tuple[Literal["V", "S", "M"], ...]] = ("V", "S", "M")


def spell_component_metadata(
    spell: Spell,
) -> tuple[tuple[Literal["V", "S", "M"], ...], str | None, bool, int]:
    """Project a ``Spell`` doc's component/material fields into the
    ``(components, material, material_consumed, material_cost_gp)`` tuple
    shared by ``SpellCast`` (orchestrator emission) and ``resolve_ritual_cast``
    below. SRD 5.2 §Components: "A spell's components are physical
    requirements the spellcaster must meet to cast the spell." Metadata
    only — never enforced (a host's decision)."""
    comps = tuple(c for c in _COMPONENT_ORDER if c in {str(x) for x in spell.components})
    return (
        comps,
        (spell.materials.value or None),
        bool(spell.materials.consumed),
        int(spell.materials.cost),
    )


@dataclass(frozen=True)
class RitualCast:
    """Out-of-combat resolution of a Ritual-tagged spell. SRD 5.2
    §Rituals: "The Ritual version of a spell takes 10 minutes longer to cast
    than normal, but it doesn't expend a spell slot. To cast a spell as a
    Ritual, a spellcaster must have it prepared."
    """

    spell_id: str
    casting_time_minutes: int
    slot_consumed: bool  # always False
    components: tuple[Literal["V", "S", "M"], ...]
    material: str | None
    material_consumed: bool
    material_cost_gp: int


def resolve_ritual_cast(spell: Spell, *, prepared: bool, ritual_adept: bool = False) -> RitualCast:
    """Resolve a Ritual-tagged spell cast outside the turn economy.

    SRD 5.2 §Rituals: "To cast a spell as a Ritual, a spellcaster must have
    it prepared." §Ritual Adept (feat): "You needn't have the spell
    prepared." Raises ``ValueError`` when ``spell`` carries no Ritual tag, or
    when neither ``prepared`` nor ``ritual_adept`` is set. The 10-minute
    Ritual tax is additive on top of the spell's own casting time (``minute``
    unit adds its ``value`` in minutes; ``hour`` adds ``value * 60``; any
    other unit — e.g. ``action`` — contributes 0 base minutes).
    """
    if not spell.ritual:
        raise ValueError(f"{spell.slug!r} has no Ritual tag")
    if not prepared and not ritual_adept:
        raise ValueError(
            "a ritual cast requires the spell to be prepared (Ritual Adept waives this)"
        )
    unit = spell.casting_time.unit
    value = spell.casting_time.value or 0
    if str(unit) == "minute":
        base_minutes = value
    elif str(unit) == "hour":
        base_minutes = value * 60
    else:
        base_minutes = 0
    comps, material, consumed, cost = spell_component_metadata(spell)
    return RitualCast(
        spell_id=spell.slug,
        casting_time_minutes=base_minutes + 10,
        slot_consumed=False,
        components=comps,
        material=material,
        material_consumed=consumed,
        material_cost_gp=cost,
    )


__all__ = [
    "LEAPS_FT",
    "PACT_SLOT_TABLE",
    "SPELL_SLOT_TABLE",
    "CastOption",
    "RitualCast",
    "SpellcastingProgression",
    "attack_count",
    "cast_activities",
    "cast_options",
    "count_scales_with_cast_level",
    "counted_activity",
    "creatures_affected",
    "derive_pact_slots",
    "derive_spell_slots",
    "effective_caster_level",
    "follows_a_hit",
    "later_activities",
    "multiclass_caster_level",
    "on_hit_extra_damage",
    "only_on_its_caster",
    "resolve_ritual_cast",
    "resolve_target_count",
    "slots_for_caster_level",
    "spell_component_metadata",
]
