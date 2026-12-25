"""Combat evaluator event union.

Exhaustively defined here: nothing extends the union at runtime, and a new
event type lands as a change to this module.

Typed-semantics rule: every field over a closed set is a
``Literal[...]`` or dedicated enum, never bare ``str``.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from dnd5e_engine.types.effects import ActiveEffect, EffectSource

# ── canonical closed-set aliases ────────────────────────────────────────────

DamageType = Literal[
    "acid",
    "bludgeoning",
    "cold",
    "fire",
    "force",
    "lightning",
    "necrotic",
    "piercing",
    "poison",
    "psychic",
    "radiant",
    "slashing",
    "thunder",
]

Ability = Literal["str", "dex", "con", "int", "wis", "cha"]

ConditionType = Literal[
    "blinded",
    "charmed",
    "deafened",
    "exhaustion",
    "frightened",
    "grappled",
    "incapacitated",
    "invisible",
    "paralyzed",
    "petrified",
    "poisoned",
    "prone",
    "restrained",
    "stunned",
    "unconscious",
]

AdvantageMode = Literal["advantage", "disadvantage", "normal"]

# F2 — the typed provenance of a single advantage/disadvantage contribution
# feeding ``activities.d20.roll_d20_test``. SRD 5.2 "Advantage and
# Disadvantage" only cares about presence, not count or source, but the
# engine tracks source for narration + future rules interactions (e.g.
# Reliable Talent, Elven Accuracy) that key off *which* source applied.
AdvantageSource = Literal[
    "flag",
    "effect",
    "condition:attacker",
    "condition:target",
    "cover",
    "range:long",
    "ranged_in_melee",
    "unseen",
    "dodge",
    "help",
    "trait",
]

# What kind of thing forced a saving throw: an activity of a spell, item,
# feature, weapon rider or stat-block action; a weapon mastery (Topple); an
# Unarmed Strike's Grapple or Shove; the repeat of a save against what holds the
# creature (at the end of its turn for Hold Person, on damage for Dominate
# Person); or the saving creature's own trait (Undead Fortitude).
SaveCause = Literal["activity", "mastery", "contest", "repeat", "trait"]

EffectExpiryReason = Literal[
    "duration",
    "concentration_drop",
    "remove_ieffect",
    "combat_end",
    "dispelled",
    "source_dead",
    "moved",
    # SRD 5.2 Bardic Inspiration: "A Bardic Inspiration die is expended when
    # it's rolled." (C20)
    "expended",
    # SRD 5.2 Rage: "The Rage lasts until the end of your next turn" — a Rage
    # its barbarian didn't extend on that turn ends there (C20).
    "not_extended",
    # SRD 5.2 Rage: "it ends early if you ... have the Incapacitated
    # condition" (C20).
    "incapacitated",
    # SRD 5.2 Polymorph: "The spell ends early on the target if it has no
    # Temporary Hit Points left." (C21)
    "temp_hp_depleted",
    # SRD 5.2 brass dragons, Sleep Breath: "This effect ends for the target if
    # it takes damage".
    "damage",
    # The creature got free: it made the save it repeats or the check of its action, or
    # somebody shook it awake. SRD 5.2 Hold Person: "ending the spell on itself on a
    # success".
    "freed",
]

CastFailedReason = Literal[
    "out_of_range",
    "no_slot",
    "target_invalid",
    "concentration_blocked",
    "components_missing",
    "no_action_economy",
    # SRD 5.2 Counterspell — "On a failed save, the spell dissipates with no
    # effect, and the action, Bonus Action, or Reaction used to cast it is
    # wasted." Emitted by the pre-armed reaction queue (orchestrator.py,
    # when a queued Counterspell's Constitution save fails.
    "countered",
    # SRD 5.2 §Limited-Use Features — a capped, rest-recharged
    # feature (Second Wind) invoked again with no uses left and no intervening
    # rest. Mirrors the ``no_action_economy`` reject shape, extended from a
    # per-turn budget to a per-encounter / per-rest one.
    "no_uses_remaining",
    # SRD 5.2 §Charges — a charged item invoked with fewer charges remaining
    # than the activity's cost (``consumption.targets[type=itemUses]``).
    "no_charges_remaining",
    # A variable-charge invocation that violates the activity's
    # ``consumption.scaling`` contract (not allowed, below base cost, or
    # above the evaluated max), or that buys a cast above spell level 9.
    # Emitted by the use_item charge gate.
    "invalid_charge_spend",
    # SRD 5.2 Charmed — "You can't attack the charmer or target the
    # charmer with damaging abilities or magical effects." (C12)
    "target_is_charmer",
    # A ritual cast takes 10 extra minutes; the turn economy cannot
    # host it, hosts resolve rituals between combats via
    # ``spellcasting.resolve_ritual_cast``.
    "ritual_in_combat",
    # SRD 5.2 Wild Shape and Polymorph — the named Beast form is missing, not a
    # Beast, or beyond the Druid level's or the target's Challenge Rating
    # limit: "That form can be any Beast you choose that has a Challenge Rating
    # equal to or less than the target's". (C21)
    "invalid_form",
    # SRD 5.2 Wild Shape: "You can't cast spells"; Polymorph: "it can't speak
    # or cast spells" — a shape-shifted caster's cast is refused, and so is a
    # summoned creature's, whose stat block has no Spellcasting (C21), and a
    # raging barbarian's (Rage: "you can't cast spells"). Also a spell that adds
    # the caster's spellcasting ability modifier (Cure Wounds), when neither
    # ``spell_abilities`` nor a class gives the caster one.
    "no_spellcasting",
    # SRD 5.2 Attunement: "Without becoming attuned to an item that requires
    # Attunement, you gain only its nonmagical benefits" — a ``use_item`` of
    # an item that requires attunement, by a creature not attuned to it.
    "not_attuned",
    # ``use_feature`` refusals, each emitted before anything is spent. The
    # feature is not one the creature's classes, subclass or species grant at
    # its level (or is absent from the data):
    "feature_not_granted",
    # the feature has no activity to resolve:
    "no_feature_activity",
    # the feature has several alternative activities and ``activity_id`` names
    # none of them:
    "activity_not_selected",
    # the activity takes a minute or longer, or happens at a rest (Magical
    # Cunning's 1-minute rite, Arcane Recovery "When you finish a Short Rest"):
    "not_in_combat",
    # the engine does not resolve this activity yet; see BACKLOG.md. A cast or a
    # ``use_item`` whose formulas the engine cannot evaluate is refused with it
    # too:
    "unsupported_activity",
    # SRD 5.2 Font of Magic: the slot level is outside the Creating Spell Slots
    # table, or above what the Sorcerer level allows:
    "invalid_slot_level",
    # SRD 5.2 Font of Magic: "You can't have more Sorcery Points than the
    # number shown in the table for your level" — none are expended, so a slot
    # converted now would buy nothing (the SRD does not forbid the conversion;
    # the engine refuses it because it would only waste the slot):
    "nothing_to_regain",
    # ``PlayerIntent.damage_type`` names a type the activity's damage does not
    # offer, or one other than the user's Draconic Ancestry for Breath Weapon:
    "invalid_damage_type",
    # A ``cast_spell``, a readied spell or a ``use_item`` names content the
    # loaded dataset does not hold: the ``spell_id``, the ``item_id``, or the
    # spell an item's own ``cast`` activity points at. Emitted before anything
    # is spent; no retry can succeed until the host supplies the content.
    "unknown_content",
]

IntentType = Literal[
    "attack",
    "cast_spell",
    "use_item",
    "move",
    "dash",
    "dodge",
    "disengage",
    "hide",
    "help",
    "ready",
    "reaction",
    "move_mark",
    "use_feature",
    "pass",
    "drop_concentration",
    # Unarmed Strike options (SRD 5.2 §Actions in Combat) and the SRD 5.2
    # "Ending a Grapple" escape action.
    "grapple",
    "shove",
    "stand_up",
    "escape_grapple",
]


# ── round / turn structure ──────────────────────────────────────────────────


class RoundStarted(BaseModel):
    type: Literal["round_started"] = "round_started"
    round_number: int


class RoundEnded(BaseModel):
    type: Literal["round_ended"] = "round_ended"
    round_number: int


class TurnStarted(BaseModel):
    type: Literal["turn_started"] = "turn_started"
    actor_id: str


class TurnEnded(BaseModel):
    type: Literal["turn_ended"] = "turn_ended"
    actor_id: str


#: The three turn-boundary phases the engine runs hooks at
#: (``dnd5e_engine.turn_lifecycle``). ``round_start`` fires once per round on
#: the initiative wrap; ``turn_start`` / ``turn_end`` bracket each actor's turn.
TurnPhaseName = Literal["round_start", "turn_start", "turn_end"]


class TurnPhase(BaseModel):
    """Marker for a turn-boundary phase — emitted around every turn edge.

    Purely informational: it carries no rules outcome of its own. It marks the
    point in the stream at which the engine ran that phase's lifecycle hooks,
    so a host can render "top of round 3" / "end of Alice's turn" without
    inferring boundaries from ``TurnStarted``/``TurnEnded`` adjacency, and so
    boundary effects (ongoing damage, regeneration, recharge) are attributable
    to a phase rather than to whichever event happened to precede them.

    ``actor_id`` is the actor whose turn is starting or ending, and ``None``
    for ``round_start``. Ordering at a turn boundary is fixed::

        TurnPhase(turn_end, A) -> [turn_end hooks] -> TurnEnded(A)
        -> (on wrap) RoundStarted -> TurnPhase(round_start) -> [round_start hooks]
        -> TurnStarted(B) -> TurnPhase(turn_start, B) -> [turn_start hooks]
    """

    type: Literal["turn_phase"] = "turn_phase"
    actor_id: str | None
    phase: TurnPhaseName
    round_number: int


class IntentSubmitted(BaseModel):
    """An intent the engine accepted: the acting creature's choice this turn.

    Every intent type ``submit_player_intent`` accepts emits exactly one for its
    actor, before any other event of the call; a refused intent emits none.
    ``intent_type`` is the submitted one, except that a ``use_feature`` of
    Cunning Action reports the action it takes (``dash``, ``disengage`` or
    ``hide``), with no ``feature_id``: the event is the same however the action
    is paid for. A failure event after it means the accepted intent did not
    succeed (a countered cast), not that it was refused.

    ``advance_monster_turn`` emits one per turn driven, after the creature's
    own movement (``DashTaken``, ``ActorMoved``) and before its attack or cast;
    a legendary action emits ``LegendaryActionUsed`` instead. An opportunity
    attack emits one for its reactor, with ``intent_type="reaction"``, so match
    ``actor_id`` as well as the type.
    """

    type: Literal["intent_submitted"] = "intent_submitted"
    actor_id: str
    intent_type: IntentType
    # Intent-type-specific fields are implementer-extensible; the
    # discriminator + actor_id + intent_type are the stable contract.
    spell_id: str | None = None
    target_id: str | None = None
    item_id: str | None = None
    feature_id: str | None = None


# ── roll resolution ─────────────────────────────────────────────────────────


class AttackRolled(BaseModel):
    type: Literal["attack_rolled"] = "attack_rolled"
    attacker_id: str
    target_id: str
    roll_total: int
    advantage: AdvantageMode
    is_crit: bool
    is_hit: bool
    # SRD §Opportunity Attacks — *"You can make an opportunity attack when a
    # hostile creature that you can see moves out of your Reach."* The AoO is
    # mechanically identical to a regular Melee Attack roll, so it rides the
    # same event shape. ``True`` marks the attack as triggered by the
    # reactor's Reaction (interrupting the mover's MOVE intent) rather than
    # the attacker's own Action.
    is_opportunity_attack: bool = False
    # The target's cover, whose bonus (``cover_bonus``) the roll had to beat on top
    # of its AC. "none" too on an event stored before the engine reported it.
    target_cover: Literal["none", "half", "three_quarters", "total"] = "none"
    # The slug of the weapon (or ``unarmed-strike``) the attack is made with; ``None``
    # for a spell attack and a stat block's own. The engine picks the weapon of a
    # character's opportunity attack, so the roll says which.
    weapon_id: str | None = None
    # F2 — optional D20 Test provenance (``activities.d20.D20Result``).
    # Additive: unset by pre-F2 callers (e.g. the opportunity-attack path);
    # populated by ``activities/attack.py::resolve_attack`` since F2b.
    # ``natural`` is the KEPT die after advantage — the face actually used
    # for the total once advantage/disadvantage has picked higher/lower, and
    # the die the natural-20 crit / natural-1 fumble test reads. Under
    # advantage/disadvantage it is therefore not always the first draw.
    natural: int | None = None
    # Every d20 drawn for the test, in draw order: ``[17, 4]`` with ``natural``
    # 17 under Advantage, one die on a normal roll. Empty when none was drawn
    # (an automatic failure) and on an event stored by an earlier version.
    # Dice added to the total (Bless, Bardic Inspiration) are not in it.
    dice: list[int] = Field(default_factory=list)
    # ``modifier`` is the FLAT attack bonus (ability mod + proficiency +
    # parsed ``attack.bonus`` + the weapon's magical bonus). It deliberately
    # EXCLUDES the per-attacker ``passive_*attack_bonus`` dice sidecars (SRD
    # §Bless / §Bane, a signed d4 rolled fresh per swing): folding that into
    # the primitive's modifier would change the seeded draw ORDER. So
    # ``roll_total == natural + modifier`` holds only when no Bless/Bane-style
    # sidecar is active on the attacker; with one, the difference is the d4.
    # A separate ``bonus_dice_total`` field is deferred.
    modifier: int | None = None
    sources: list[AdvantageSource] = Field(default_factory=list)
    # C16 BACKLOG — "Mutual unseen is reported twice" (2026-08-27): ``sources``
    # is the UNION of advantage + disadvantage contributions, so a mutual-
    # unseen swing (attacker can't see target AND target can't see attacker)
    # reports ``"unseen"`` twice with no way to tell which direction is which.
    # These two ADDITIVE fields carry the same tokens pre-split by direction
    # (``AdvantageSources.advantage`` / ``.disadvantage`` from
    # ``activities/d20.py``); ``sources`` keeps its existing union semantics
    # unchanged for backward compatibility.
    advantage_sources: list[AdvantageSource] = Field(default_factory=list)
    disadvantage_sources: list[AdvantageSource] = Field(default_factory=list)
    # What gave the Advantage or the Disadvantage, by name: "Dodge", "target Prone",
    # "Pack Tactics". Several tokens of ``sources`` stand for more than one thing.
    # Not empty with ``advantage`` "normal": the two cancelled each other out.
    causes: list[str] = Field(default_factory=list)


class SaveRolled(BaseModel):
    """One saving throw, and what forced it.

    ``cause`` says what kind of thing forced the save, ``source_id`` which one,
    in the form ``DamageApplied.source_id`` uses, and ``source_entity_id`` whose:

    * ``activity``: the slug of the spell, item, feature, weapon or stat-block
      action (a spell cast from an item is the spell), and the creature that
      used it.
    * ``mastery``: ``"mastery:topple"`` and the attacker.
    * ``contest``: ``"contest:grapple"`` or ``"contest:shove"`` and the
      grappler or shover.
    * ``repeat``: the ``source_id`` of the save being repeated, and the
      creature that forced that one.
    * ``trait``: ``"trait:undead-fortitude"`` and the saving creature itself.
      The ``DamageApplied`` it answers follows it.

    The engine sets all three on every save it rolls in a combat. They are
    ``None`` on an event stored by an earlier version, and ``source_id`` is
    ``None`` when an activity is resolved outside a combat without a source.
    """

    type: Literal["save_rolled"] = "save_rolled"
    target_id: str
    ability: Ability
    dc: int
    roll_total: int
    succeeded: bool
    # F2 — the resolved D20 Test mode, matching ``AttackRolled.advantage``.
    # Defaults to ``"normal"`` so pre-F2 constructors stay valid.
    advantage: AdvantageMode = "normal"
    # F2 — optional D20 Test provenance; see ``AttackRolled``.
    natural: int | None = None
    dice: list[int] = Field(default_factory=list)
    modifier: int | None = None
    sources: list[AdvantageSource] = Field(default_factory=list)
    # As ``AttackRolled.causes``: "Dodge", "Magic Resistance".
    causes: list[str] = Field(default_factory=list)
    source_entity_id: str | None = None
    source_id: str | None = None
    cause: SaveCause | None = None


class CheckRolled(BaseModel):
    type: Literal["check_rolled"] = "check_rolled"
    actor_id: str
    ability: Ability
    skill: str | None
    dc: int | None
    roll_total: int
    succeeded: bool | None
    # F2 — the resolved D20 Test mode, matching ``AttackRolled.advantage``.
    # Defaults to ``"normal"`` so pre-F2 constructors stay valid.
    advantage: AdvantageMode = "normal"
    # F2 — optional D20 Test provenance; see ``AttackRolled``.
    natural: int | None = None
    dice: list[int] = Field(default_factory=list)
    modifier: int | None = None
    sources: list[AdvantageSource] = Field(default_factory=list)
    # As ``AttackRolled.causes``: "Poisoned".
    causes: list[str] = Field(default_factory=list)


# ── damage / healing / temp HP ──────────────────────────────────────────────


# What a rolled dice group did: its faces are damage; they say how many times
# the groups after it are rolled (a ``(1d3) * 2d6`` rolls the 2d6 once per dart);
# or they were rolled and not used (Savage Attacker keeps one of two rolls).
DiceRole = Literal["damage", "count", "dropped"]


class DiceGroup(BaseModel):
    """Dice of one size rolled together: ``2d6`` that came up 3 and 4 is
    ``DiceGroup(die_size=6, faces=(3, 4))``.

    ``faces`` are the faces drawn, in draw order; a Critical Hit's extra dice are
    in the same group. A ``"damage"`` group adds ``multiplier`` times the sum of
    its faces, a face below ``minimum`` counting as ``minimum`` (Great Weapon
    Fighting's 3). ``multiplier`` is 1 but for a product with a number
    (``1d4 * 10`` is 10) or a subtracted group (-1). A ``"count"`` or
    ``"dropped"`` group adds nothing."""

    model_config = ConfigDict(frozen=True)

    die_size: int
    faces: tuple[int, ...]
    role: DiceRole = "damage"
    minimum: int = 1
    multiplier: int = 1


class DamageRoll(BaseModel):
    """The roll behind one ``DamageApplied``: everything rolled for that event's
    damage type, whichever part, critical hit or bonus added it.

    ``total`` is the roll before the target's vulnerability, resistance or
    immunity and before a successful save's halving; ``DamageApplied.amount`` is
    what they leave of it. It is ``flat_bonus`` plus what each group of ``dice``
    adds (see ``DiceGroup``). ``dice`` is in draw order, empty for damage with no
    dice."""

    model_config = ConfigDict(frozen=True)

    dice: tuple[DiceGroup, ...] = ()
    flat_bonus: int = 0
    total: int


# What the target has against a damage type, or for it.
DamageAdjustment = Literal["vulnerability", "resistance", "immunity"]


class DamageApplied(BaseModel):
    type: Literal["damage_applied"] = "damage_applied"
    target_id: str
    amount: int
    damage_type: DamageType
    is_overkill: bool
    # C15 — damage-source attribution: weapon slug / synthesized activity id /
    # ``"mastery:<slug>"`` for procs. ``None`` for paths not yet threaded
    # (spell/save/heal damage — a C17+ seam).
    source_id: str | None = None
    # C15 — whether this damage event was a critical hit; feeds the
    # crit-at-0-HP two-death-save-failures clause (SRD §Damage at 0 HP).
    is_crit: bool = False
    # SRD 5.2 Knocking Out a Creature: the attacker chose to pull this blow.
    # Only a melee attack's damage carries it; the fold leaves a creature it
    # would have dropped at 1 Hit Point, Unconscious, instead of dead.
    knock_out: bool = False
    # One hit emits one event per damage type, back to back. ``True`` on all but
    # the last: more damage of this same hit follows. What the hit causes (a
    # Concentration save, a drop to 0 Hit Points, a death-save failure) comes
    # after the last one, once for the whole hit.
    hit_continues: bool = False
    # The dice, flat bonus and total ``amount`` was worked out from. One roll
    # shared by several targets or darts is repeated on each one's event.
    # ``None`` on an event stored before the engine reported it.
    roll: DamageRoll | None = None
    # SRD 5.2 Sneak Attack: whether its dice are among this damage's. The engine
    # adds them by itself, once a turn, to a hit that qualifies.
    sneak_attack: bool = False
    # What of the target's own changed ``amount``, in the order it was applied: halved
    # by Resistance, doubled by Vulnerability, nothing left by Immunity.
    adjustments: list[DamageAdjustment] = Field(default_factory=list)


class Adjudicated(BaseModel):
    """The host decided something the rules engine didn't (``adjudicate``).
    What it changed follows as the usual events."""

    type: Literal["adjudicated"] = "adjudicated"
    target_id: str
    reason: str


class HealingApplied(BaseModel):
    type: Literal["healing_applied"] = "healing_applied"
    target_id: str
    amount: int
    # How much of ``amount`` the creature regained: less at its Hit Point
    # maximum, 0 for a dead one. ``None`` on an event stored before the engine
    # reported it.
    regained: int | None = None


class TempHpApplied(BaseModel):
    type: Literal["temphp_applied"] = "temphp_applied"
    target_id: str
    amount: int


class RechargeRolled(BaseModel):
    """SRD 5.2 "Recharge X–Y": the 1d6 rolled at the start of the monster's
    turn for a spent part. ``threshold`` is the stat block's notation
    (``"5-6"``, ``"6"``); ``succeeded`` means the part is usable again."""

    type: Literal["recharge_rolled"] = "recharge_rolled"
    monster_id: str
    action_slug: str
    roll: int
    threshold: str
    succeeded: bool


# ── effects + conditions ────────────────────────────────────────────────────


class EffectApplied(BaseModel):
    """An effect lands on ``effect.target_id``. ``effect.name`` and
    ``effect.source`` are what the matching ``EffectExpired`` repeats."""

    type: Literal["effect_applied"] = "effect_applied"
    effect: ActiveEffect
    # statuses live on `effect.statuses`; no separate field.


class EffectExpired(BaseModel):
    """An effect ends on ``target_id``, for ``reason``.

    ``name`` is the ended effect's display name (``ActiveEffect.name``) and
    ``source`` the spell, item or feature it came from, so a host can narrate
    the end ("Rage ends") from this event alone. The engine sets ``name`` for
    every effect it held, whatever ended it. ``source`` is ``None`` when the
    effect carried none (a host seeded it without one).
    """

    type: Literal["effect_expired"] = "effect_expired"
    effect_id: str
    target_id: str
    origin: str
    reason: EffectExpiryReason
    name: str | None = None
    source: EffectSource | None = None


class ConditionApplied(BaseModel):
    type: Literal["condition_applied"] = "condition_applied"
    target_id: str
    condition: ConditionType


class ConditionRemoved(BaseModel):
    type: Literal["condition_removed"] = "condition_removed"
    target_id: str
    condition: ConditionType


class ActionOutcomeText(BaseModel):
    """What a stat-block action that hit, or whose save was failed, also does
    and the engine doesn't resolve: the sentences of
    ``MonsterAction.outcome.text``, or ``then_text`` at a second failure, in the
    dataset's own markup. Damage and the conditions in ``outcome.conditions`` are
    resolved already, also where a sentence names them again; the host applies the
    rest (``adjudicate``)."""

    type: Literal["action_outcome_text"] = "action_outcome_text"
    actor_id: str
    action_slug: str
    target_ids: list[str]
    text: list[str]


# ── concentration ───────────────────────────────────────────────────────────


class ConcentrationCheck(BaseModel):
    """SRD 5.2 §Concentration — the Constitution save a concentrating
    creature makes when it takes damage (``DC = 10 or half the damage
    taken, whichever is higher``). Emitted by the orchestrator's
    concentration-on-damage block; it is the roll's only event (no
    ``SaveRolled`` accompanies it), so a host counting saves counts both
    types.
    """

    type: Literal["concentration_check"] = "concentration_check"
    target_id: str
    dc: int
    roll_total: int
    succeeded: bool
    # F2 — the resolved D20 Test mode, matching ``AttackRolled.advantage``.
    advantage: AdvantageMode = "normal"
    # F2 — optional D20 Test provenance; see ``AttackRolled``.
    natural: int | None = None
    dice: list[int] = Field(default_factory=list)
    modifier: int | None = None
    sources: list[AdvantageSource] = Field(default_factory=list)


class ConcentrationDropped(BaseModel):
    """``target_id`` stops concentrating on an effect; one event per effect it
    maintained, each before that effect's ``EffectExpired``.

    ``effect_name`` is the effect's *id* (``effect:bless``), despite its name.
    ``name`` and ``source`` are the display name and origin, as on
    ``EffectExpired``.
    """

    type: Literal["concentration_dropped"] = "concentration_dropped"
    target_id: str
    effect_name: str
    name: str | None = None
    source: EffectSource | None = None


# ── death + stabilization ───────────────────────────────────────────────────


class Unconscious(BaseModel):
    type: Literal["unconscious"] = "unconscious"
    target_id: str


class DeathSaveStarted(BaseModel):
    type: Literal["death_save_started"] = "death_save_started"
    target_id: str


class DeathSaveRolled(BaseModel):
    type: Literal["death_save_rolled"] = "death_save_rolled"
    target_id: str
    roll_total: int
    outcome: Literal["success", "failure", "crit_success", "crit_failure"]
    running_successes: int
    running_failures: int
    # The D20 Test breakdown, as on ``SaveRolled``: ``natural`` is the kept d20
    # face and ``modifier`` the sum of everything added to it (the Exhaustion
    # penalty), so ``roll_total == natural + modifier``. ``dice`` is the one d20
    # drawn.
    natural: int | None = None
    dice: list[int] = Field(default_factory=list)
    modifier: int | None = None


class KnockedOut(BaseModel):
    """SRD 5.2 Knocking Out a Creature: a melee attack that would have reduced
    ``target_id`` to 0 Hit Points left it at 1, Unconscious. Emitted after the
    ``DamageApplied`` that did it and before the ``ConditionApplied``."""

    type: Literal["knocked_out"] = "knocked_out"
    target_id: str
    # the creature that dealt the blow; ``None`` only for damage emitted
    # outside any resolution
    attacker_id: str | None


class Stabilized(BaseModel):
    type: Literal["stabilized"] = "stabilized"
    target_id: str


class Death(BaseModel):
    type: Literal["death"] = "death"
    target_id: str
    reason: Literal["damage", "death_saves", "instant_kill"]


# ── movement / zones ────────────────────────────────────────────────────────


class ZoneTransit(BaseModel):
    """Never emitted. Kept in the ``CombatEvent`` union so a host that still
    imports it keeps working; a later breaking release removes it."""

    type: Literal["zone_transit"] = "zone_transit"
    actor_id: str
    from_zone: str
    to_zone: str
    feet_spent: int


class ActorMoved(BaseModel):
    """Emitted when a walk moves an actor: a MOVE intent, or the monster AI's
    closing walk or flee. A MOVE intent emits one event per uninterrupted run
    of steps (``distance_ft`` = the run's feet): one for the whole move unless
    a step provokes an opportunity attack, which then lands between the run
    before it and the rest (SRD 5.2: "The attack occurs right before the
    creature leaves your reach"). The monster AI's walks emit one per step.

    Movement does NOT end the turn — the actor may still take Action / Bonus
    Action / etc.
    """

    type: Literal["actor_moved"] = "actor_moved"
    actor_id: str
    from_zone: str
    to_zone: str
    distance_ft: int


class CombatantMoved(BaseModel):
    """Emitted when a combatant changes place outside a MOVE intent: forced
    movement (Thunderwave's "pushed 10 feet away from you", the Push weapon
    mastery, Shove) with ``forced=True``, a teleport (Misty Step) with
    ``forced=False``. Intent-driven moves stay ``ActorMoved``.
    Neither consumes movement or provokes an opportunity attack (SRD 5.2
    Teleportation: "teleportation never provokes Opportunity Attacks").
    """

    type: Literal["combatant_moved"] = "combatant_moved"
    actor_id: str
    from_zone: str
    to_zone: str
    distance_ft: int
    forced: bool


class DashTaken(BaseModel):
    """Emitted when a Dash intent succeeds, after its ``IntentSubmitted`` (a
    monster's Dash emits this one first).

    SRD §Combat — Dash: the actor's movement budget is doubled for the
    current turn (``movement_remaining += base_speed``). ``budget_consumed``
    captures whether the Dash was taken as the Action (default) or as a
    Cunning Action Bonus Action — granted at Rogue 2 and found via the
    actor's per-class granted features, not its primary class slug. Dash does
    NOT advance the turn — the actor keeps initiative and may follow with
    MOVE / other intents.
    """

    type: Literal["dash_taken"] = "dash_taken"
    actor_id: str
    doubled_movement_remaining: int
    budget_consumed: Literal["action", "bonus_action"]


class MoveFailed(BaseModel):
    """Emitted when a MOVE intent is rejected post-validation.

    Mirrors ``CastFailed`` for movement: the actor keeps the turn, no
    budget is consumed, and the failure surfaces a typed reason a host
    can branch on.
    """

    type: Literal["move_failed"] = "move_failed"
    actor_id: str
    reason: Literal[
        "not_adjacent",
        "insufficient_movement",
        "combat_ended",
        "not_actor_turn",
        # C16 — multi-cell moves (SRD 5.2 §Movement and Position, "Playing on a Grid").
        "unreachable",  # no legal route (walls / blocked cells / enemies box the mover in)
        "occupied",  # "You can't willingly end a move in a space occupied by another creature."
        "blocked_path",  # an adjacent step crosses a wall or cuts a corner, with no detour
        # SRD 5.2 "Speed 0" conditions (Grappled / Restrained / Paralyzed /
        # Petrified / Unconscious) or Exhaustion reducing Speed to 0 (C12).
        "speed_zero",
        # SRD 5.2 Frightened: "You can't willingly move closer to the
        # source of fear." (C16b)
        "frightened",
    ]


class AttackFailed(BaseModel):
    """Emitted when an ATTACK intent is rejected pre-evaluation.

    Mirrors ``CastFailed`` for weapon attacks: the actor keeps the turn,
    no action budget is consumed, and the failure surfaces a typed
    reason. ``out_of_range`` fires when the target is beyond the weapon's
    reach (melee) or long range (ranged), out of line of sight, or behind
    total cover; ``target_invalid`` covers missing-target / non-combatant
    target cases; ``no_action_economy`` mirrors the spell path's gate
    for parity.
    """

    type: Literal["attack_failed"] = "attack_failed"
    actor_id: str
    target_id: str | None
    reason: Literal[
        "out_of_range",
        "target_invalid",
        "no_action_economy",
        # SRD 5.2 Charmed — "You can't attack the charmer or target the
        # charmer with damaging abilities or magical effects." (C12)
        "target_is_charmer",
        # SRD 5.2 Loading — "You can fire only one piece of ammunition from
        # a Loading weapon when you use an action, a Bonus Action, or a
        # Reaction to fire it, regardless of the number of attacks you can
        # normally make." Engine reading: one fire per turn (no PC
        # reaction-attack path exists, so action/bonus/reaction collapse
        # to the turn boundary). (C15)
        "weapon_already_fired",
        # SRD 5.2 Bardic Inspiration — the attack asked to redeem a die
        # (``PlayerIntent.redeem_granted_die``) its attacker does not hold, or
        # whose bard is not in this combat. (C20)
        "no_granted_die",
        # The attack names something its attacker can't attack with now (C21):
        # an action its current stat block lacks or that makes no attack roll;
        # a weapon while shape-shifted (SRD 5.2 Polymorph: "The target's gear
        # melds into the new form"); for a summoned creature, anything but one
        # of its stat block's attacks (a weapon, an Unarmed Strike, a Grapple
        # or a Shove included); or a Spiritual Weapon force it doesn't own, or
        # on the turn the spell made its attack ("As a Bonus Action on your
        # later turns, you can move the force up to 20 feet and repeat the
        # attack").
        "action_unavailable",
        # The attack has nothing to roll: it names no weapon (an Unarmed Strike
        # is ``unarmed-strike``), one the loaded dataset does not hold, or a
        # magic weapon the dataset states no damage for (a Flame Tongue is
        # "any Melee weapon" enchanted; name the base weapon).
        "no_attack",
    ]


# ── areas of effect ─────────────────────────────────────────────────────────

#: SRD 5.2's six area shapes (§Areas of Effect).
AreaShape = Literal["cone", "cube", "cylinder", "emanation", "line", "sphere"]


class AreaTargeted(BaseModel):
    """An area of effect was placed, before anything in it rolls.

    ``origin`` is the point of origin's cell and ``direction`` the aim of a
    Cone, Cube or Line (``None`` for the other shapes). ``affected_ids`` are
    the creatures the area affects; ``excluded_ids`` are the creatures standing
    in it that it spares — by its creator's choice (SRD 5.2 "each creature of
    your choice"), by the side it names ("each enemy"), or beyond the number it
    affects ("up to six creatures"). Both lists follow initiative order; a
    creature outside the area appears in neither.
    """

    type: Literal["area_targeted"] = "area_targeted"
    actor_id: str
    source_id: str
    shape: AreaShape
    size_ft: int
    origin: str
    direction: tuple[int, int] | None
    affected_ids: list[str]
    excluded_ids: list[str]


# ── spell / reaction outcomes ───────────────────────────────────────────────


class CastFailed(BaseModel):
    """A spell, an item use, a feature use or a creature's own act the engine
    refused, or an accepted cast that failed.

    What was refused is ``spell_id`` for a spell, ``item_id`` for a ``use_item``
    and ``feature_id`` for a ``use_feature``, as the intent named it. The last
    two leave ``spell_id`` empty.

    ``action_slug`` is set when nobody submitted what was refused: an action a
    monster would have taken on its turn or as a Legendary Action, or a
    creature's opportunity attack. It is the slug of the stat-block action or of
    the weapon (``synth:legacy-swing`` for the attack built from ``damage_dice``);
    ``spell_id`` then names the spell when the action casts one. Nothing was
    spent, and what the creature was doing goes on without the act.
    """

    type: Literal["cast_failed"] = "cast_failed"
    actor_id: str
    spell_id: str
    reason: CastFailedReason
    item_id: str | None = None
    feature_id: str | None = None
    action_slug: str | None = None


class SpellCast(BaseModel):
    """SRD 5.2 §Components: "A spell's components are physical requirements
    the spellcaster must meet to cast the spell." Metadata only — never
    enforced (a host's decision). Emitted at every cast site (on-turn,
    readied-reaction resolve, Counterspell drain) so a host can render
    component/material bookkeeping without re-deriving it from the spell doc.
    """

    type: Literal["spell_cast"] = "spell_cast"
    actor_id: str
    spell_id: str
    slot_level: int | None  # None for a cantrip
    # ritual: the spell CARRIES the Ritual tag (never True for an in-combat
    # ritual cast — that path is rejected before this event is ever emitted).
    ritual: bool
    components: list[Literal["V", "S", "M"]]  # sorted V, S, M
    material: str | None  # Spell.materials.value or None when empty
    material_consumed: bool
    material_cost_gp: int


class ReactionTriggered(BaseModel):
    type: Literal["reaction_triggered"] = "reaction_triggered"
    actor_id: str
    reaction_name: str
    trigger_event_uuid: str


# ── roster ──────────────────────────────────────────────────────────────────

#: Why a summoned creature left the initiative order (C21). SRD 5.2 Summon
#: Dragon: "The creature disappears when it drops to 0 Hit Points or when the
#: spell ends."
CombatantLeftReason = Literal["concentration_drop", "spell_ended", "zero_hp"]


class CombatantJoined(BaseModel):
    """A summoned creature joined the initiative order mid-combat (C21).

    SRD 5.2 Summon Dragon: "In combat, the creature shares your Initiative
    count, but it takes its turn immediately after yours." The event carries
    everything a host needs to seat the creature itself; it is emitted once
    the creature is in the order, so a live view read on it already lists it.
    """

    type: Literal["combatant_joined"] = "combatant_joined"
    entity_id: str  # "summon:<owner>:<stat block>:<n>"
    name: str  # the stat block's name ("Draconic Spirit")
    stat_block_slug: str
    origin_caster_id: str
    spell_id: str
    initiative_count: int  # the caster's count: "shares your Initiative count"
    after_entity_id: str  # acts right after it: its caster, or that caster's previous summon
    zone_id: str
    hp_max: int
    ac: int


class CombatantLeft(BaseModel):
    """A summoned creature left the initiative order (C21).

    SRD 5.2 Summon Dragon: "The creature disappears when it drops to 0 Hit
    Points or when the spell ends." ``concentration_drop`` when its caster's
    concentration on the spell ends for any reason but the spell's maximum
    duration, ``spell_ended`` at that duration, ``zero_hp`` at 0 Hit Points.
    Emitted once the creature is out of the order: a live view read on it no
    longer lists it. When it was the current actor, the turn passes on once
    the intent or legendary action that removed it has resolved: after the
    rest of that resolution's events, a creature that left during its own
    intent gets its ``TurnPhase(turn_end)`` and ``TurnEnded`` as any turn
    ends, then the next creature's ``TurnStarted`` follows.
    """

    type: Literal["combatant_left"] = "combatant_left"
    entity_id: str
    reason: CombatantLeftReason


# ── combat lifecycle ────────────────────────────────────────────────────────


class CombatEnded(BaseModel):
    type: Literal["combat_ended"] = "combat_ended"
    reason: Literal["victory", "defeat_tpk", "flee", "forced"]


class LegendaryActionUsed(BaseModel):
    """A monster spent one of its legendary-action uses (SRD 5.2: "it
    regains all expended uses at the start of each of its turns"). Emitted
    before the chosen action's own events (attack/save/cast) so a host can
    narrate "the dragon takes a legendary action" ahead of its resolution.
    """

    type: Literal["legendary_action_used"] = "legendary_action_used"
    actor_id: str
    action_slug: str
    uses_remaining: int


class LegendaryResistanceUsed(BaseModel):
    """A monster spent one of its per-day Legendary Resistance uses to
    convert a saving throw it had just failed into a success. Emitted AFTER
    the roll it converts — a ``SaveRolled``, or a concentration check's
    ``ConcentrationCheck`` — which already carries ``succeeded=True``, so a
    host sees the roll before the narration of the resistance spend. The
    per-day pool is NOT reset at turn start.
    """

    type: Literal["legendary_resistance_used"] = "legendary_resistance_used"
    actor_id: str
    uses_remaining: int


CombatEvent = Annotated[
    RoundStarted
    | RoundEnded
    | TurnStarted
    | TurnEnded
    | TurnPhase
    | IntentSubmitted
    | AttackRolled
    | SaveRolled
    | CheckRolled
    | DamageApplied
    | HealingApplied
    | TempHpApplied
    | EffectApplied
    | EffectExpired
    | ConditionApplied
    | ConditionRemoved
    | ConcentrationCheck
    | ConcentrationDropped
    | Unconscious
    | DeathSaveStarted
    | DeathSaveRolled
    | KnockedOut
    | Stabilized
    | Death
    | ZoneTransit
    | ActorMoved
    | CombatantMoved
    | CombatantJoined
    | CombatantLeft
    | DashTaken
    | MoveFailed
    | AttackFailed
    | AreaTargeted
    | CastFailed
    | SpellCast
    | ReactionTriggered
    | CombatEnded
    | RechargeRolled
    | LegendaryActionUsed
    | ActionOutcomeText
    | Adjudicated
    | LegendaryResistanceUsed,
    Field(discriminator="type"),
]


# Exhaustive registry — used by the smoke test to assert no orphan
# subclasses; per-effect implementers consult it to confirm an event
# they want to emit is reachable from the union.
ALL_COMBAT_EVENT_TYPES: tuple[type[BaseModel], ...] = (
    RoundStarted,
    RoundEnded,
    TurnStarted,
    TurnEnded,
    TurnPhase,
    IntentSubmitted,
    AttackRolled,
    SaveRolled,
    CheckRolled,
    DamageApplied,
    HealingApplied,
    TempHpApplied,
    EffectApplied,
    EffectExpired,
    ConditionApplied,
    ConditionRemoved,
    ConcentrationCheck,
    ConcentrationDropped,
    Unconscious,
    DeathSaveStarted,
    DeathSaveRolled,
    KnockedOut,
    Stabilized,
    Death,
    ZoneTransit,
    ActorMoved,
    CombatantMoved,
    CombatantJoined,
    CombatantLeft,
    DashTaken,
    MoveFailed,
    AttackFailed,
    AreaTargeted,
    CastFailed,
    SpellCast,
    ReactionTriggered,
    CombatEnded,
    RechargeRolled,
    LegendaryActionUsed,
    ActionOutcomeText,
    Adjudicated,
    LegendaryResistanceUsed,
)


__all__ = [
    "ALL_COMBAT_EVENT_TYPES",
    "Ability",
    "ActionOutcomeText",
    "ActorMoved",
    "Adjudicated",
    "AdvantageMode",
    "AdvantageSource",
    "AreaShape",
    "AreaTargeted",
    "AttackFailed",
    "AttackRolled",
    "CastFailed",
    "CastFailedReason",
    "CheckRolled",
    "CombatEnded",
    "CombatEvent",
    "CombatantJoined",
    "CombatantLeft",
    "CombatantLeftReason",
    "CombatantMoved",
    "ConcentrationCheck",
    "ConcentrationDropped",
    "ConditionApplied",
    "ConditionRemoved",
    "ConditionType",
    "DamageApplied",
    "DamageRoll",
    "DamageType",
    "DashTaken",
    "Death",
    "DeathSaveRolled",
    "DeathSaveStarted",
    "DiceGroup",
    "DiceRole",
    "EffectApplied",
    "EffectExpired",
    "EffectExpiryReason",
    "HealingApplied",
    "IntentSubmitted",
    "IntentType",
    "KnockedOut",
    "LegendaryActionUsed",
    "LegendaryResistanceUsed",
    "MoveFailed",
    "ReactionTriggered",
    "RechargeRolled",
    "RoundEnded",
    "RoundStarted",
    "SaveCause",
    "SaveRolled",
    "SpellCast",
    "Stabilized",
    "TempHpApplied",
    "TurnEnded",
    "TurnPhase",
    "TurnPhaseName",
    "TurnStarted",
    "Unconscious",
    "ZoneTransit",
]
