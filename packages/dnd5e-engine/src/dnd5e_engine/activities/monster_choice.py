"""Which act a creature the engine plays takes, and why. All of its reasons are here.

The SRD leaves the choice to the Game Master, but for one sentence (SRD 5.2,
Multiattack): "have it use Multiattack on any of its turns in which it's not using
one of its more powerful abilities". So this is judgment, kept to one scale: what an
act is worth, in turns of the creature's own unlimited damage.

* Damage counts by the chance it lands (``HIT``, ``SAVE_FAILS``).
* A condition counts by what it takes from a target that lacks it and can have it
  (``CONDITION_TURNS``), once a turn.
* An effect the engine hands to the host counts a little (``OTHER_EFFECT_TURNS``), until
  the target has had it once.
* An area counts for every standing enemy it catches, less the allies it catches.
* A limited ability counts double (``LIMITED``): the sentence above. It still loses to
  the Multiattack when it would do next to nothing.

``best_act`` takes the act worth most among those the creature can use this turn,
from where it stands or after a walk without a Dash; on equal worth the one that
needs no walk, then the Multiattack, then the stat block's own order. A Multiattack
is put together the same way: the best option for each attack and use its text lists,
then a replacement wherever that is worth more than what it replaces.

Pure: the orchestrator measures the acts (``Use``) and resolves the one chosen.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from dnd5e_srd_data.schema.common import AttackActivity, SaveActivity

if TYPE_CHECKING:
    from dnd5e_srd_data.schema.monster import MonsterAction
    from dnd5e_srd_data.schema.spell import Spell

    from .monster_actions import Multiattack, Option, Step, Swap

#: What an attack hits, and how often a save fails, against a target of the
#: creature's own level. Fixed: a creature doesn't know its target's numbers.
HIT = 0.65
SAVE_FAILS = 0.55
#: SRD 5.2 Ranged Attacks in Close Combat: Disadvantage beside an enemy.
HIT_IN_CLOSE_COMBAT = HIT * HIT

LIMITED = 2.0

#: Turns of its own damage a condition on one enemy is worth to the creature. What
#: takes the enemy's turn away is worth that turn and the easier blows it brings: with
#: Advantage, and Critical Hits from close by on a Paralyzed or Unconscious one.
CONDITION_TURNS: Mapping[str, float] = {
    **dict.fromkeys(("incapacitated", "paralyzed", "petrified", "stunned", "unconscious"), 2.5),
    **dict.fromkeys(("blinded", "charmed", "frightened", "poisoned", "restrained"), 0.5),
    **dict.fromkeys(("deafened", "grappled", "prone"), 0.25),
}
#: The same for an effect the host applies, or one that isn't a condition.
OTHER_EFFECT_TURNS = 0.25


def condition_turns(statuses: Iterable[str]) -> float:
    return max((CONDITION_TURNS.get(status, 0.0) for status in statuses), default=0.0)


def chance(activity: Any, *, close_combat: bool = False) -> float:
    """The share of ``activity``'s damage its target takes."""
    if isinstance(activity, AttackActivity):
        ranged = close_combat and activity.attack.type.value == "ranged"
        return HIT_IN_CLOSE_COMBAT if ranged else HIT
    if isinstance(activity, SaveActivity):
        halved = activity.damage.on_save == "half"
        return SAVE_FAILS + (1 - SAVE_FAILS) / 2 if halved else SAVE_FAILS
    return 1.0


@dataclass(frozen=True)
class Use:
    """One thing the creature could do now: an action of its stat block, or one spell
    of a spellcasting action."""

    action: MonsterAction
    #: What resolves: the action's activities, or the one that casts ``spell``.
    activities: Sequence[Any]
    spell: Spell | None = None
    #: Hit Points it takes from the enemies it reaches, on average.
    damage: float = 0.0
    #: What else it does, in turns, by what it is: "paralyzed", an action's own text.
    effects: Mapping[str, float] = field(default_factory=dict)
    limited: bool = False
    #: Whether it can be the whole action. False for what only a Multiattack uses,
    #: and while its target isn't in the state it asks for.
    alone: bool = True
    #: How near its target must be; ``None`` for one that is placed from here.
    reach_ft: int | None = None
    in_reach: bool = True
    #: Whether it affects the target. An area may catch only others.
    on_target: bool = True

    def worth(self, turn_damage: float, given: Collection[str] = ()) -> float:
        """In turns; ``given`` are the effects the same turn has given already."""
        effects = sum(turns for name, turns in self.effects.items() if name not in given)
        return (self.damage / turn_damage + effects) * (LIMITED if self.limited else 1.0)


@dataclass(frozen=True)
class Act:
    """What the creature does with its action: its uses, in order."""

    uses: tuple[Use, ...]
    worth: float

    @property
    def reach_ft(self) -> int | None:
        """How near all of it needs the target."""
        return min((u.reach_ft for u in self.uses if u.reach_ft is not None), default=None)

    @property
    def gains(self) -> bool:
        """Whether it does the target something it hasn't suffered already."""
        return self.worth > 0 and any(use.on_target for use in self.uses)


def best_act(
    uses: Sequence[Use],
    multiattack: Multiattack | None,
    turn_damage: float,
    usable: Callable[[Use], bool],
) -> Act | None:
    """The act worth most among those made of ``usable`` uses, or ``None``.
    ``turn_damage`` is the creature's (``turn_damage``)."""
    acts: list[Act] = []
    if multiattack is not None:
        for way in multiattack.ways:
            act = _multiattack_act(way, multiattack.swaps, uses, usable, turn_damage)
            if act is not None:
                acts.append(act)
    acts += [Act((use,), use.worth(turn_damage)) for use in uses if use.alone and usable(use)]
    return max(
        acts,
        key=lambda act: (round(act.worth, 6), all(use.in_reach for use in act.uses)),
        default=None,
    )


def turn_damage(uses: Sequence[Use], multiattack: Multiattack | None) -> float:
    """The most damage a turn deals without anything limited, wherever the target
    is."""
    unlimited = [use for use in uses if not use.limited]
    turns = [use.damage for use in unlimited if use.alone]
    for way in multiattack.ways if multiattack is not None else ():
        most = [
            max((u.damage for u in unlimited if _is_one_of(u, step.options)), default=0.0)
            for step in way
        ]
        turns.append(sum(step.times * each for step, each in zip(way, most, strict=True)))
    return max(turns, default=0.0) or 1.0


def _is_one_of(use: Use, options: Sequence[Option]) -> bool:
    return any(_names(option, use) for option in options)


def _names(option: Option, use: Use) -> bool:
    if option.slug != use.action.slug:
        return False
    if option.spell is None or use.spell is None:
        # "A use of Spellcasting", with no spell named: any it casts.
        return True
    # Upstream names "Melf's Acid Arrow" what the SRD calls Acid Arrow.
    return option.spell == use.activities[0].id or option.spell.casefold().endswith(
        use.spell.name.casefold()
    )


def _multiattack_act(
    way: Sequence[Step],
    swaps: Sequence[Swap],
    uses: Sequence[Use],
    usable: Callable[[Use], bool],
    turn_damage: float,
) -> Act | None:
    given: set[str] = set()
    spent: set[str] = set()

    def best(options: Sequence[Option]) -> tuple[Use | None, float]:
        ranked = [
            (use.worth(turn_damage, given), use)
            for use in uses
            if _is_one_of(use, options) and usable(use) and use.action.slug not in spent
        ]
        if not ranked:
            return None, 0.0
        worth, use = max(ranked, key=lambda each: (round(each[0], 6), each[1].in_reach))
        # What it uses besides its attacks costs nothing, so it is used even when it
        # does nothing new, unless that spends something.
        return (None, 0.0) if worth <= 0 and (use.limited or use.spell) else (use, worth)

    def take(use: Use | None) -> None:
        if use is not None:
            given.update(use.effects)
            if use.limited:
                spent.add(use.action.slug)

    slots: list[tuple[Step, Use | None, float]] = []
    for step in way:
        for _ in range(step.times):
            use, worth = best(step.options)
            take(use)
            slots.append((step, use, worth))
    replacing: list[tuple[Use, float]] = []
    for swap in swaps:
        for _ in range(1 if swap.gives_up else len(slots)):
            use, worth = best(swap.options)
            attacks = sorted(
                (
                    slot
                    for slot in slots
                    if slot[0].attack
                    and (swap.only is None or any(o.slug == swap.only for o in slot[0].options))
                ),
                key=lambda slot: slot[2],
            )[: swap.gives_up or 1]
            if use is None or not attacks or worth <= sum(slot[2] for slot in attacks):
                break
            take(use)
            replacing.append((use, worth))
            for slot in attacks:
                slots.remove(slot)
    chosen = [*replacing, *((use, worth) for _, use, worth in slots if use is not None)]
    if not chosen:
        return None
    return Act(tuple(use for use, _ in chosen), sum(worth for _, worth in chosen))
