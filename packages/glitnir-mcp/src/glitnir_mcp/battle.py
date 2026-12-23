"""Running a fight on the engine: from its stored start, to where it stands now.

Nothing of a fight stays in memory between two calls. A fight is its starting
specs, its dice seed and the actions and rulings since; the engine is
deterministic, so playing those again gives the same fight, and a server can
stop at any point without losing one. Everything the characters don't decide
(monsters' turns, Legendary Actions, the turns of the fallen) is played here by
fixed rules, and so is never stored.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import Literal

from dnd5e_engine import (
    Adjudication,
    CombatEvent,
    CombatHandle,
    IntentRejectedError,
    LiveCombatView,
    PlayerIntent,
    adjudicate,
    advance_monster_turn,
    drain_pending_events,
    end_combat,
    get_live,
    resolve_legendary_resistance,
    start_combat,
    submit_player_intent,
)
from dnd5e_engine.death_saves import DeathSaveState
from dnd5e_engine.events import CombatantJoined
from dnd5e_engine.types.combat import Combatant
from nat20_bridge.encounter import sanitize_name

from glitnir_mcp.campaign import Command, Fight
from glitnir_mcp.srd import library

# Turns nobody chose that may follow one action, before the fight counts as
# stuck: monsters and fallen characters that can no longer reach an end.
MAX_AUTOMATIC_TURNS = 200

_CANNOT_ACT = frozenset({"incapacitated", "paralyzed", "petrified", "stunned", "unconscious"})

Decision = Literal["victory", "defeat", "stalled"]


class ReplayError(Exception):
    """A stored fight no longer plays back the way it was recorded."""


def rules_version() -> str:
    """The versions a recorded fight depends on. The driver below is one of them."""
    return "/".join(version(name) for name in ("dnd5e-engine", "dnd5e-srd-data", "glitnir-mcp"))


_REFUSALS = frozenset({"cast_failed", "attack_failed", "move_failed"})


@dataclass
class Battle:
    """A fight live in the engine, for the length of one call."""

    handle: CombatHandle
    characters: frozenset[str]
    names: dict[str, str]
    events: list[CombatEvent] = field(default_factory=list)
    stalled: bool = False

    @property
    def view(self) -> LiveCombatView:
        return get_live(self.handle)

    def current(self) -> Combatant:
        view = self.view
        return view.initiative[view.current_turn_index]

    def controlled(self, view: LiveCombatView, entity_id: str) -> bool:
        """Whether the players decide this creature's turn: a character, or a
        creature a character summoned."""
        summon = view.summons.get(entity_id)
        return (summon.owner_id if summon else entity_id) in self.characters

    def decision(self) -> Decision | None:
        """How the fight ended, or ``None`` while it goes on."""
        view = self.view
        out = view.dead_ids | view.knocked_out_ids
        if view.encounter_ids <= out:
            return "victory"
        fallen = {
            c.entity_id
            for c in view.initiative
            if view.tracked_hp.get(c.entity_id, 0) <= 0
            and DeathSaveState.from_dict(c.death_saves).is_stable
        }
        if self.characters <= out | fallen:
            return "defeat"
        return "stalled" if self.stalled else None

    def collect(self) -> list[CombatEvent]:
        """Take what the engine just reported."""
        events = drain_pending_events(self.handle)
        for event in events:
            if isinstance(event, CombatantJoined):
                self.names[event.entity_id] = sanitize_name(event.name)
        self.events += events
        return events

    async def act(self, command: Command) -> None:
        """One action of a character, then every turn nobody has to choose.
        ``events`` holds what this one brought about."""
        self.events.clear()
        await submit_player_intent(self.handle, command.actor, command.intent)
        await self._after(self.collect())
        await self._play_out()

    async def rule(self, ruling: Adjudication) -> None:
        """A change the assistant decided. It takes no turn, but may leave the
        current creature unable to go on with its own."""
        self.events.clear()
        adjudicate(self.handle, ruling)
        await self._after(self.collect())
        await self._play_out()

    def refused(self) -> bool:
        """Whether the engine turned the last action down with an event."""
        return bool(self.events) and all(event.type in _REFUSALS for event in self.events)

    async def _play_out(self) -> None:
        for _ in range(MAX_AUTOMATIC_TURNS):
            if self.decision() is not None:
                return
            view, actor = self.view, self.current()
            if self.controlled(view, actor.entity_id):
                if _can_act(view, actor):
                    return
                await submit_player_intent(
                    self.handle, actor.entity_id, PlayerIntent(intent_type="pass")
                )
            else:
                await advance_monster_turn(self.handle)
            await self._after(self.collect())
        self.stalled = True

    async def _after(self, events: list[CombatEvent]) -> None:
        """SRD 5.2 Legendary Actions: "Immediately after another creature's
        turn, the monster can expend a use of its Legendary Actions"."""
        if not any(event.type == "turn_ended" for event in events):
            return
        for monster_id, uses in self.view.legendary_actions_by_entity.items():
            if not uses or self.decision() is not None:
                continue
            try:
                await advance_monster_turn(self.handle, legendary=True, actor_id=monster_id)
            except IntentRejectedError as exc:
                if exc.reason != "no_legendary_action":
                    raise
            self.collect()


def _can_act(view: LiveCombatView, actor: Combatant) -> bool:
    conditions = view.active_conditions.get(actor.entity_id, set())
    return (
        actor.is_alive
        and view.tracked_hp.get(actor.entity_id, 0) > 0
        and not (conditions & _CANNOT_ACT)
    )


def _ready_legendary_resistance(battle: Battle) -> None:
    """A monster with Legendary Resistance uses it on each save it fails, while
    uses last. The engine takes that decision ahead of the save."""
    for monster_id, uses in battle.view.legendary_resistances_by_entity.items():
        for _ in range(uses):
            resolve_legendary_resistance(battle.handle, monster_id)


@asynccontextmanager
async def replayed(fight: Fight) -> AsyncIterator[Battle]:
    """``fight`` played up to its last stored action, open for one more.

    ``Battle.events`` holds the opening of a fight with no action yet. Raises
    ``ReplayError`` when the engine refuses an action it once accepted."""
    library()  # the engine reads the same cached entries
    started = await start_combat(
        session_id=f"mcp:{uuid.uuid4().hex}",
        party=[member.model_copy(deep=True) for member in fight.party],
        encounter=[member.model_copy(deep=True) for member in fight.foes],
        grid_scene=fight.scene,
        rng_seed=fight.seed,
        active_effects=[effect.model_copy(deep=True) for effect in fight.effects],
    )
    battle = Battle(
        handle=started.handle,
        characters=frozenset(member.entity_id for member in fight.party),
        names={member.entity_id: member.name for member in fight.party}
        | {foe.entity_id: foe.name for foe in fight.foes},
    )
    try:
        # The engine hands the opening events back and queues them as well.
        battle.collect()
        try:
            _ready_legendary_resistance(battle)
            await battle._play_out()
            for command in fight.commands:
                if isinstance(command, Adjudication):
                    await battle.rule(command)
                    continue
                await battle.act(command)
                if battle.refused():
                    raise ReplayError(f"{command.intent.intent_type} is refused now")
        except (IntentRejectedError, ValueError) as exc:
            raise ReplayError(str(exc)) from exc
        yield battle
    finally:
        await end_combat(started.handle)


__all__ = [
    "Battle",
    "Decision",
    "ReplayError",
    "replayed",
    "rules_version",
]
