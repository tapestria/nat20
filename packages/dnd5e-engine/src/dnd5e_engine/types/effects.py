"""D&D 5e Active Effects — Foundry VTT dnd5e-aligned schema.

of the dnd5e-engine extraction: the prior `effect_id` /
`source_entity_id` / `rounds_remaining` / `modifiers: list[EffectModifier]`
shape is replaced by the Foundry-aligned model. `EffectModifier` and
`EffectRef` retire.

Reference: module/documents/active-effect.mjs and module/data/active-effect/ in
Foundry VTT's dnd5e repository. Foundry's structural
choices (statuses-set replaces bridge-conditions, structured duration,
changes[] with mode/value/priority, origin UUID) carry over verbatim
where applicable. The `changes[].key` vocabulary uses a host's flat
namespace ("attack.roll.bonus", "save.wisdom.bonus",
"flags.advantage.<bucket>"), not Foundry's Actor-data dotted paths.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer

ChangeMode = Literal["custom", "multiply", "add", "downgrade", "upgrade", "override"]

EffectSourceKind = Literal["spell", "item", "feature"]


class EffectSource(BaseModel):
    """The spell, item or feature an effect comes from.

    ``ActiveEffect.name`` is the effect's own label, which often differs from
    its source's: a Potion of Climbing's effect is named "Climber", a Bardic
    Inspiration die "Inspired". ``id`` is the content slug (the one
    ``PlayerIntent.spell_id`` / ``item_id`` / ``feature_id`` takes) and
    ``name`` the source's display name. A spell cast from an item is the
    source of its effects, not the item.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: EffectSourceKind
    id: str
    name: str


class ActiveEffectDuration(BaseModel):
    """Structured duration. All three counters tick in combat (F3b).

    SRD 5.2 §Duration puts a round at about 6 seconds, so the engine reads the
    three fields as follows (``orchestrator._tick_durations_at_turn_end`` for
    ``rounds``, ``orchestrator._expire_timed_effects_at_turn_end`` for the
    rest; both are ``turn_end`` hooks on ``turn_lifecycle``):

    ``rounds``
        Decremented once per round at the **caster's** turn end (parsed from
        the effect ``origin``; item/environment origins fall back to the
        target's turn end). Reaching zero emits
        ``EffectExpired(reason="duration")``.
    ``turns``
        Decremented at the **target's own** turn end — durations counted in
        the subject's turns rather than the caster's. Independent of
        ``rounds``: whichever counter hits zero first expires the effect.
    ``seconds``
        Narrative-time duration, read in combat as ``ceil(seconds / 6)``
        rounds and ticked exactly like ``rounds`` (caster-keyed). The derived
        count is materialised once into ``rounds`` (and decremented in the
        same pass, so ``seconds=12`` is indistinguishable from ``rounds=2``);
        ``seconds`` itself is never mutated. **If an effect carries both
        ``rounds`` and ``seconds``, ``rounds`` wins** — the seconds branch only
        fires when ``rounds is None``. Foundry packs routinely ship both
        (Bless: ``rounds=10, seconds=60``); the effect builder keeps the longer
        of the two in ``rounds``.

    ``start_round`` / ``start_turn`` are carried for host bookkeeping and are
    not read by the engine. Concentration-flagged effects are exempt from
    every branch above: the concentration cascade and the spell's own ways out
    (``Spell.ending``) own their lifetime, and the packs' counters on them are display-only
    (Hunter's Mark ships ``seconds=600``).
    """

    model_config = ConfigDict(extra="forbid")

    rounds: int | None = None
    turns: int | None = None
    seconds: int | None = None
    start_round: int | None = None
    start_turn: int | None = None


class ActiveEffectChange(BaseModel):
    """One mechanical delta. Foundry CONST.ACTIVE_EFFECT_MODES for mode.

    Key vocabulary (the host namespace):
      attack.roll.bonus       — +N or formula on attack rolls
      damage.bonus            — +N or formula on damage rolls
      ac.bonus, ac.override   — AC modifications
      save.<ability>.bonus    — saving-throw bonus (ability lowercase)
      check.<bucket>.bonus    — skill_check / ability_check bonus
      flags.advantage.<bucket>, flags.disadvantage.<bucket>
                              — override-mode boolean adv/disadv

    Value polymorphism: int for scalar `add`/`multiply`; str for dice
    formulas ("1d4", "1d4+2"); bool for advantage flags via `override`.
    """

    model_config = ConfigDict(extra="forbid")

    key: str
    mode: ChangeMode
    value: bool | int | str  # bool first (subclass of int)
    priority: int = 20


class ActiveEffect(BaseModel):
    """Foundry-aligned ActiveEffect document model.

    `id` is the Foundry _id analog (template id, e.g. "effect:bless").
    `origin` collapses prior source_effect_id + source_id into a single
    UUID-style string ("cast:bless:1", "item:sword+1:abc12"). `target_id`
    is the parent Actor analog — combatant id. `statuses` is the set of
    condition slugs the effect imposes (REPLACES the prior
    `bridge_conditions` derivation). `flags` is a free-form dict for
    extensibility; uses {"concentration": bool,
    "applicable_action_types": list[str]} until those fields warrant
    promotion. Two flags are durations, not modifiers:
    ``{"until_end_of_next_turn_of": "<entity_id>"}`` expresses SRD's "until
    the end of your next turn" — the engine expires the effect at that
    actor's next turn end, granting a one-turn grace when the effect was
    applied during that actor's own turn.
    ``{"until_start_of_next_turn_of": "<entity_id>"}`` expresses "until the
    start of your next turn" and expires it as that actor's next turn starts.

    `source` names the spell, item or feature the effect comes from. The
    engine sets it on every effect a spell, item or feature applies during
    combat. An effect a host seeds through `start_combat` keeps the `source`
    the host gave it, `None` included.

    Pure Pydantic model. Zero I/O. Engine-owned during combat;
    the host does not persist instances of this class between combats
    (combat-only scope per spec).
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    origin: str
    target_id: str
    disabled: bool = False
    transfer: bool = False
    duration: ActiveEffectDuration = Field(default_factory=ActiveEffectDuration)
    changes: list[ActiveEffectChange] = Field(default_factory=list)
    statuses: set[str] = Field(default_factory=set)
    flags: dict[str, Any] = Field(default_factory=dict)
    source: EffectSource | None = None

    @field_serializer("statuses")
    def _statuses_sorted(self, statuses: set[str]) -> list[str]:
        # A set iterates in the order of the process's string hash seed, so an
        # unsorted dump gives a multi-status effect a different order in every
        # process; sorted, a replayed stream stays byte-stable in any dump mode.
        return sorted(statuses)


__all__ = [
    "ActiveEffect",
    "ActiveEffectChange",
    "ActiveEffectDuration",
    "ChangeMode",
    "EffectSource",
    "EffectSourceKind",
]
