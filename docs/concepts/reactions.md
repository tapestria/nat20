# Reactions

Opportunity attacks happen by themselves. For Shield and Counterspell the host has two
ways: answer when the engine asks, or arm the spell in advance.

## Asked at the moment

`start_combat` takes a `choose_reaction` function. The engine calls it with a
`ReactionOffer` in the middle of a resolution, when a creature could cast one of the
two spells and it would matter, and goes by the answer:

```python
def choose(offer: ReactionOffer) -> bool:
    return offer.spell_id == "shield" and offer.slot_level == 1


started = await start_combat(..., choose_reaction=choose)
```

| `offer.trigger` | Asked when |
|---|---|
| `"hit_by_attack"` | An attack roll has hit and Shield's +5 to AC turns it into a miss. Never for a natural 20. `attack_total` and `armor_class` say by how much |
| `"targeted_by_magic_missile"` | Magic Missile is cast at the creature |
| `"cast_spell"` | An enemy within Counterspell's range, in sight, casts `triggering_spell_id`: a character's cast, or a monster's from its stat block unless that says "requiring no spell components" |

The creature must have the spell in `spells_known`, `slotless_casts` or
`at_will_casts`, be able to pay for it (`slot_level` is the lowest slot that does, `None`
for a cast without one), have its Reaction, not be Incapacitated, not rage and not be in another
shape. The call is synchronous and the rest of the resolution waits for it. Without
`choose_reaction` nobody is asked.

### When a player has to answer first

A host that can't block while a person thinks raises its own exception from
`choose_reaction`. It comes out of the `submit_player_intent` or
`advance_monster_turn` that led to the question, and the combat is left in the middle of
that act, good only for reading (`get_live`, `drain_pending_events`) and `end_combat`. The
engine is deterministic, so play the same combat again from its seed and
intents, with the answers so far; the replay reaches the same question and goes on.
The MCP server does this (`packages/glitnir-mcp/src/glitnir_mcp/battle.py`).

## Armed in advance

A `"ready"` intent spends the creature's Action to arm a spell, which fires without asking when
its trigger occurs.

```python
# On the wizard's own turn, arm Shield against being hit.
await submit_player_intent(
    handle,
    actor_id="char:wizard",
    intent=PlayerIntent(
        intent_type="ready",
        spell_id="shield",
        reaction_trigger="hit_by_attack",
    ),
)

# Later, on the goblin's turn, the armed Shield fires by itself if the
# goblin attacks the wizard — no host involvement.
await advance_monster_turn(handle)
```

It fires when an attack is made, before the roll, whether or not it changes the
outcome.

## Recognized triggers

`PlayerIntent.reaction_trigger` accepts a closed set:

| Trigger | Fires when |
|---|---|
| `"hit_by_attack"` | The reactor is attacked (Shield) |
| `"cast_spell"` | Another creature, friend or foe, casts a spell. Only Counterspell answers it: a `"ready"` with another spell, or none, is refused with `IntentRejectedError("trigger_invalid")` and spends nothing |
| `"targeted_by_magic_missile"` | The reactor is targeted by Magic Missile |

Opportunity attacks are separate: they need no arming. Every walk that leaves
an enemy's reach draws one, on either side, unless the mover took the Disengage
action; a summon makes none. A character strikes with
`PartyMemberSpec.opportunity_attack_weapon_id`, else with whichever melee weapon
in its `equipment`, or its Unarmed Strike, deals the most to that creature on
average, though never a Two-Handed weapon beside a Shield; a monster with the first non-ranged
attack on its stat block. An attack the engine can't evaluate is refused with a
`CastFailed` naming it in `action_slug`: the creature keeps its Reaction and the
walk goes on (see
[When a creature's own act is refused](combat.md#when-a-creatures-own-act-is-refused)).

!!! note "This set is not data-driven"

    A new reaction spell cannot be added as data today — the trigger vocabulary
    is a `Literal` in the orchestrator, and Shield / Counterspell / Magic
    Missile carry named special cases. This is a known architectural gap,
    tracked in `BACKLOG.md`.

## Reaction economy

Each creature has one reaction per round, refreshed at the start of its turn —
the same budget an opportunity attack spends. Arming a reaction does not spend
it; firing does.

## Known limits

- A readied Shield doesn't answer a spell attack; one chosen at the moment does.
- Only these two spells can be chosen. Hellish Rebuke is cast on its caster's next
  turn, against a creature that damaged it, and the Reactions in monsters' stat blocks
  (Parry, a Mage's Protective Magic) don't happen.

For the full design, including how the queue drains relative to attack
resolution and why a readied Shield's AC bonus lands before the hit/miss comparison, see
the [reaction queue design note](../dev/reaction-queue.md).
