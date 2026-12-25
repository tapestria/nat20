"""Public read-model for live combat state.

``get_live`` returns a ``LiveCombatView`` — a point-in-time snapshot
projection of the engine's private ``_LiveCombat``. Host-side resolvers
that run alongside the engine's dispatch consume this stable surface,
never the private dataclass. Container fields are copied (outer + inner)
so the view does not observe later engine mutations; the ``Combatant`` and
``CombatOutcome`` items are shared references (the host reads, never
mutates them).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from dnd5e_engine.activities.conjuration import TransformSource
from dnd5e_engine.events import Ability, AreaShape
from dnd5e_engine.outcome import CombatOutcome, DeathRecord
from dnd5e_engine.types.combat import Combatant

if TYPE_CHECKING:
    from dnd5e_engine.orchestrator import _LiveCombat


@dataclass(frozen=True)
class ConstructView:
    """Read-only projection of one caster-owned spell construct (C21): SRD 5.2
    Spiritual Weapon's force. Not a combatant: it has no initiative slot, no
    HP and never appears in ``initiative`` or ``actor_zone``."""

    construct_id: str
    owner_id: str
    spell_id: str
    zone_id: str
    slot_level: int


@dataclass(frozen=True)
class TransformView:
    """Read-only projection of one live transformation (C21): SRD 5.2 Wild
    Shape or Polymorph. The creature's ``initiative`` entry already shows the
    form's statistics; this names the form and the effect that ends it."""

    entity_id: str
    form_slug: str
    source: TransformSource
    effect_id: str
    origin: str


@dataclass(frozen=True)
class SummonView:
    """Read-only projection of one summoned creature (C21): SRD 5.2 Summon
    Dragon's Draconic Spirit. The creature itself is a combatant — it is in
    ``initiative`` and ``actor_zone`` like any other, never in ``party_ids``
    or ``encounter_ids`` — and this names who summoned it, with which spell
    and at which slot level."""

    entity_id: str
    owner_id: str
    spell_id: str
    stat_block_slug: str
    slot_level: int


@dataclass(frozen=True)
class WayOut:
    """An action that frees a creature from what holds it, by the rules of a grapple
    or in the words of a spell: SRD 5.2 Entangle, "A Restrained target can take an action
    to make a Strength (Athletics) check against your spell save DC. On a success, it
    frees itself".

    ``spell_id`` is ``None`` for a grapple. With a ``skill``, the action is an ability
    check against ``dc``; with an ``ability`` alone, the creature repeats its saving throw
    against ``dc`` (Irresistible Dance); with neither, the action ends the hold without a
    roll (somebody shakes a creature awake from Sleep). ``by_itself``: the held creature
    takes it with ``escape_grapple``. ``by_others``: somebody on its side within 5 feet
    takes it with ``help``."""

    spell_id: str | None
    ability: Ability | None
    skill: str | None
    dc: int | None
    by_itself: bool
    by_others: bool


@dataclass(frozen=True)
class AreaPreview:
    """What an intent's area of effect would cover and whom it would affect,
    before anyone submits it (``preview_area``).

    ``shape``, ``size_ft``, ``origin`` (a cell id) and ``direction`` (the aim of
    a Cone, Cube or Line, else ``None``) are the ``AreaTargeted`` event's.
    ``cells`` are the cells the area covers, by column then row: a cell its
    point of origin has no line of effect to is left out, and so is the origin
    where the shape excludes it. ``affected_ids`` are the creatures it affects
    and ``spared_ids`` those standing in it that it spares (the event's
    ``excluded_ids``), both in initiative order."""

    shape: AreaShape
    size_ft: int
    origin: str
    direction: tuple[int, int] | None
    cells: tuple[str, ...]
    affected_ids: tuple[str, ...]
    spared_ids: tuple[str, ...]


# Which attack outside the Attack action's own swings a ``BonusAttack`` is.
BonusAttackKind = Literal["light_offhand", "flurry", "martial_arts_bonus"]
# What pays for one: the Bonus Action, the Attack action already taken (Nick),
# or nothing more (a Flurry of Blows strike, bought when the Flurry was used).
BonusAttackPayment = Literal["bonus_action", "attack_action", "already_paid"]


@dataclass(frozen=True)
class BonusAttack:
    """One bonus attack a creature can make now (``open_bonus_attacks``).

    ``kind`` is ``"light_offhand"`` (the Light property's extra attack),
    ``"martial_arts_bonus"`` (a Monk's Bonus Unarmed Strike) or ``"flurry"``
    (an Unarmed Strike a Flurry of Blows still owes).

    ``paid_by`` is what the attack spends: ``"bonus_action"``;
    ``"attack_action"``, for a Light extra attack with a Nick weapon, which is
    part of the Attack action and leaves the Bonus Action alone; or
    ``"already_paid"``, for a Flurry strike.

    ``weapon_ids`` are the ``PlayerIntent.weapon_id`` values that make it, in
    the loader's order: ``("unarmed-strike",)`` for the two Monk kinds, and for
    the Light attack every weapon the engine would accept. The engine does not
    know which weapons a creature holds, so a host keeps the ones it does.

    ``count`` is how many are left: the strikes a Flurry owes, else 1."""

    kind: BonusAttackKind
    paid_by: BonusAttackPayment
    weapon_ids: tuple[str, ...]
    count: int = 1


@dataclass(frozen=True)
class TurnCombatView:
    """Per-current-actor turn-state projection."""

    attacks_remaining: int
    # SRD 5.2 Action Surge — the current actor's unspent additional actions
    # this turn (C20); 0 when none, when combat has ended or with no actor.
    extra_actions_remaining: int = 0


@dataclass(frozen=True)
class MonsterActionUsesView:
    """Read-only projection of one ``MonsterActionUses`` (C18)."""

    recharge_spent: bool
    uses_remaining: dict[str, int]


@dataclass(frozen=True)
class LiveCombatView:
    """Snapshot projection of live combat state for host consumers."""

    initiative: list[Combatant]
    # The party's side: the characters and any encounter member seated with
    # ``side="party"`` (``Combatant.entity_type`` tells them apart).
    party_ids: set[str]
    encounter_ids: set[str]
    # The dead: exactly the ``initiative`` entries whose ``is_alive`` is False.
    dead_ids: set[str]
    tracked_hp: dict[str, int]
    tracked_temp_hp: dict[str, int]
    active_conditions: dict[str, set[str]]
    actor_zone: dict[str, str]
    spell_slots_by_entity: dict[str, dict[int, int]]
    pact_slots_by_entity: dict[str, dict[int, int]]
    spells_known_by_entity: dict[str, list[str]]
    custom_counters_by_entity: dict[str, dict[str, dict[str, int]]]
    current_turn_index: int
    round_number: int
    ended: bool
    final_outcome: CombatOutcome | None
    # SRD §Concentration — caster_id -> [(target_id, effect_id, origin), …];
    # the host-readable projection of the engine's concentration ownership
    # (C13). Empty dict when nobody concentrates.
    concentration_chain: dict[str, list[tuple[str, str, str]]]
    # C14 — the current actor's per-Action attack budget.
    # ``TurnCombatView(attacks_remaining=0)`` when combat has ended or the
    # initiative order is empty (no current actor to project).
    turn: TurnCombatView
    # C18 — per-monster limited-use state (recharge actions, N/Day trait
    # uses), keyed entity_id -> action slug -> its use state. Absent entries
    # mean "no limited-use actions tracked for this entity".
    monster_action_uses_by_entity: dict[str, dict[str, MonsterActionUsesView]]
    # C18 — Legendary Actions / Legendary Resistance REMAINING pools, keyed
    # entity_id. Only monsters with a non-empty pool (``…_max > 0``) appear;
    # PCs and template-less foes are absent.
    legendary_actions_by_entity: dict[str, int]
    legendary_resistances_by_entity: dict[str, int]
    # C21 — caster-owned spell constructs keyed by ``construct_id``; empty when
    # none is live.
    constructs: dict[str, ConstructView] = field(default_factory=dict)
    # C21 — transformed creatures keyed by entity id; empty when none is.
    transformations: dict[str, TransformView] = field(default_factory=dict)
    # C21 — summoned creatures keyed by entity id; empty when none is seated.
    summons: dict[str, SummonView] = field(default_factory=dict)
    # SRD 5.2 Knocking Out a Creature: the creatures a pulled melee blow left
    # at 1 Hit Point, Unconscious, and that have not woken or died since. They
    # are out of the fight: no monster targets them, and the combat's end
    # reason counts them with the dead.
    knocked_out_ids: set[str] = field(default_factory=set)
    # The deaths so far, in order: the records ``CombatOutcome.deaths`` will
    # hold. ``killer_id`` is the creature that dealt the killing damage,
    # whoever's turn it was (an opportunity attack's reactor, a legendary
    # action's monster). A death by death saves names the creature whose
    # damage at 0 Hit Points added the final failure, and nobody when the
    # failing save was rolled on the dying creature's own turn; a creature
    # that killed itself names nobody.
    deaths: list[DeathRecord] = field(default_factory=list)
    # The creature that imposed each condition, entity_id -> condition ->
    # source entity_id: the source the engine's own rules read (Frightened's
    # "can't willingly move closer", Charmed's charmer, a grapple's grappler).
    # A condition with no known creature behind it is absent, and an entity
    # with no known source has no entry. The id outlives its creature: a source
    # that died is in ``dead_ids``, and one that left is not in ``initiative``.
    # When several creatures imposed one condition, this names the one the
    # engine's rules read.
    condition_sources_by_entity: dict[str, dict[str, str]] = field(default_factory=dict)
    # The actions that free a creature from what holds it, entity_id -> each of
    # them in the order ``escape_grapple`` tries them. A creature nothing holds,
    # or that no action frees, is absent.
    ways_out_by_entity: dict[str, list[WayOut]] = field(default_factory=dict)

    @classmethod
    def from_live(cls, live: _LiveCombat) -> LiveCombatView:
        # Imported here: the orchestrator imports this module at load time.
        from dnd5e_engine.orchestrator import _condition_sources, _ways_out

        turn = TurnCombatView(attacks_remaining=0)
        if not live.ended and 0 <= live.current_turn_index < len(live.initiative):
            actor = live.initiative[live.current_turn_index]
            turn = TurnCombatView(
                attacks_remaining=actor.attacks_remaining,
                extra_actions_remaining=actor.extra_actions_remaining,
            )
        return cls(
            initiative=list(live.initiative),
            party_ids=set(live.party_ids),
            encounter_ids=set(live.encounter_ids),
            dead_ids=set(live.dead_ids),
            tracked_hp=dict(live.tracked_hp),
            tracked_temp_hp=dict(live.tracked_temp_hp),
            active_conditions={k: set(v) for k, v in live.active_conditions.items()},
            actor_zone=dict(live.actor_zone),
            spell_slots_by_entity={k: dict(v) for k, v in live.spell_slots_by_entity.items()},
            pact_slots_by_entity={k: dict(v) for k, v in live.pact_slots_by_entity.items()},
            spells_known_by_entity={k: list(v) for k, v in live.spells_known_by_entity.items()},
            custom_counters_by_entity={
                entity_id: {key: dict(counter) for key, counter in counters.items()}
                for entity_id, counters in live.custom_counters_by_entity.items()
            },
            current_turn_index=live.current_turn_index,
            round_number=live.round_number,
            ended=live.ended,
            final_outcome=(
                live.final_outcome.model_copy(deep=True) if live.final_outcome is not None else None
            ),
            concentration_chain={k: list(v) for k, v in live.concentration_chain.items()},
            turn=turn,
            monster_action_uses_by_entity={
                entity_id: {
                    slug: MonsterActionUsesView(
                        recharge_spent=uses.recharge_spent,
                        uses_remaining=dict(uses.uses_remaining),
                    )
                    for slug, uses in by_slug.items()
                }
                for entity_id, by_slug in live.monster_action_uses_by_entity.items()
            },
            legendary_actions_by_entity={
                c.entity_id: c.legendary_actions_remaining
                for c in live.initiative
                if c.legendary_actions_max
            },
            legendary_resistances_by_entity={
                c.entity_id: c.legendary_resistances_remaining
                for c in live.initiative
                if c.legendary_resistances_max
            },
            constructs={
                cid: ConstructView(
                    construct_id=cid,
                    owner_id=c.owner_id,
                    spell_id=c.spell_id,
                    zone_id=c.cell,
                    slot_level=c.slot_level,
                )
                for cid, c in live.constructs.items()
            },
            transformations={
                entity_id: TransformView(
                    entity_id=entity_id,
                    form_slug=t.form_slug,
                    source=t.source,
                    effect_id=t.effect_id,
                    origin=t.origin,
                )
                for entity_id, t in live.transforms.items()
            },
            summons={
                entity_id: SummonView(
                    entity_id=entity_id,
                    owner_id=s.owner_id,
                    spell_id=s.spell_id,
                    stat_block_slug=s.stat_block_slug,
                    slot_level=s.slot_level,
                )
                for entity_id, s in live.summons.items()
            },
            knocked_out_ids=set(live.knocked_out_ids),
            deaths=[record.model_copy() for record in live.deaths_recorded],
            condition_sources_by_entity={
                c.entity_id: sources
                for c in live.initiative
                if (sources := _condition_sources(live, c))
            },
            ways_out_by_entity={
                c.entity_id: ways
                for c in live.initiative
                if (ways := [hold.way for hold in _ways_out(live, c)])
            },
        )


__all__ = [
    "AreaPreview",
    "BonusAttack",
    "BonusAttackKind",
    "BonusAttackPayment",
    "ConstructView",
    "LiveCombatView",
    "MonsterActionUsesView",
    "SummonView",
    "TransformView",
    "TurnCombatView",
    "WayOut",
]
