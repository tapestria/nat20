# Comparison: what Doomring is and isn't

Doomring, the 5e rules engine for Python, fills a specific niche: a **deterministic, embeddable
rules engine** compatible with fifth edition (SRD 5.2). Knowing what it deliberately does
*not* do is the fastest way to decide whether it fits.

## What Doomring is

- A **pure-Python, zero-I/O rules engine** for 5e, SRD 5.2 (CC-BY-4.0).
- **Deterministic and seedable** — same seed and inputs, same result. A
  rules oracle for tests, replays, bots, and AI hosts.
- A **typed content dataset** (`dnd5e-srd-data`) with a Foundry-aligned
  schema, loaded explicitly through `BundledAssetLoader`.
- **Host-agnostic** — it returns typed events and outcomes; how you render,
  narrate, store, or transport them is up to you.

## What Doomring isn't

- **Not a VTT.** There's no map renderer, tokens, or UI. The grid is a
  movement/range model (`GridScene`), not a battle-map app.
- **Not a character-sheet app or builder UI.** `build_party_member` resolves
  a `CharacterBuildSpec` into combat stats; there's no interactive sheet.
- **Not a narration engine.** Doomring decides *what happens* mechanically and
  deterministically; it does not write prose. Pair it with your own LLM or
  templating layer for narrative.
- **Not a persistence layer.** Effects are combat-scoped; the engine holds no
  database. Cross-combat and long-term state are the host's job.

## Versus alternatives

| Need | Reach for |
|------|-----------|
| Tactical map + tokens + player UI | A VTT (Foundry, Roll20) |
| Discord dice + character commands | A bot framework (e.g. Avrae-style) |
| Deterministic 5e combat/check resolution as a library | **Doomring** |
| Hand-rolled `if`-ladders per spell/weapon | **Doomring** (typed activities) |

If you want a rules engine you can call from Python and trust to be
reproducible — without inheriting a VTT, a UI, or a narration model —
that's the gap Doomring fills.

## Known gaps

Doomring does not implement all of SRD 5.2. Lair actions, and every summon,
shape-shift or weapon enchantment beyond the few it resolves (Summon Dragon
and Spiritual Weapon as summons, Magic Weapon as a weapon enchantment, Wild
Shape and Polymorph as shape-shifts), are among the rules it does not resolve
today, and about a third of the spell corpus loads without producing any
mechanical effect. The
[capability matrix](capabilities.md) lists all of it per mechanic, and
[`BACKLOG.md`](https://github.com/tapestria/doomring/blob/main/BACKLOG.md) is the
tracked gap ledger.
