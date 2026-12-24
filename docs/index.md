# Doomring, the 5e rules engine for Python

**Doomring, the 5e rules engine for Python**, is an open source rules engine compatible with
fifth edition (**SRD 5.2**), with a typed content **dataset**. It is host-agnostic and does
zero I/O. It resolves combat, skill checks, saving throws, effects and grid movement
deterministically: give it a seed and the same inputs always produce the same outcome. No
database, no network: a TTRPG combat engine you can drop into a game server, a bot, a VTT
backend or a test harness. Formerly called Nat20.

The new name comes from Old Norse *domhringr*, the ring of judgment of a Norse court.
[Glitnir](https://glitnir.tapestria.quest/), named for the hall of Forseti where disputes are
settled, is the toolkit for AI chat apps built on it.

!!! warning "Legal / trademark notice"

    Doomring implements the **System Reference Document 5.2 (SRD 5.2)**,
    licensed **CC-BY-4.0**. It is **not affiliated with, endorsed by, or
    sponsored by Wizards of the Coast.** "Dungeons & Dragons" and "D&D" are
    trademarks of Wizards of the Coast LLC. Doomring uses only SRD content and
    the generic "5e" descriptor.

## Why Doomring

- **Deterministic, seedable engine.** Every in-combat roll flows through the
  RNG seeded by `start_combat(rng_seed=...)`, so a combat is reproducible from
  its seed and intent sequence alone — ideal for tests, replays, and AI-driven
  hosts that need a rules oracle. Standalone checks take their own seed via
  `CheckSpec.rng`.
- **Pure Python, zero I/O.** The engine performs no I/O of its own. Content
  loads through the companion `dnd5e-srd-data` package via an explicit
  `BundledAssetLoader`. Easy to embed, easy to reason about.
- **SRD 5.2 (2024).** Backgrounds, origin feats, weapon mastery, and the
  2024 ruleset — the edition new tooling is converging on.
- **Typed, Foundry-aligned data model.** Activities, effects, and specs use
  Pydantic models that mirror the Foundry VTT dnd5e schema rather than
  bespoke shapes.
- **Two packages for a Python host.** `dnd5e-engine` (the rules engine) and
  `dnd5e-srd-data` (the CC-BY-4.0 SRD 5.2 corpus). The same workspace has
  [nat20-bridge](bridge.md) and [Glitnir](mcp.md), which are built on them.

## What you get

A small, explicit public API — `start_combat`, `submit_player_intent`,
`advance_monster_turn`, `end_combat` for the combat loop; `resolve_check`
for one-shot ability/skill/saving-throw rolls; `build_party_member` to turn
a `CharacterBuildSpec` into a combat-ready party member; and a `GridScene`
for 2-D battlefield movement.

[Get started in ~20 lines →](quickstart.md){ .md-button .md-button--primary }
[What it actually resolves →](capabilities.md){ .md-button }

Doomring is a working engine with real gaps, and the
[capability matrix](capabilities.md) is the honest inventory of both — read it
before betting a project on a particular rule.

## Live demo

[`apps/demo`](https://github.com/tapestria/doomring/tree/main/apps/demo) is a small
playable HTMX web app built on the public engine API — pick a scenario, take a turn,
watch the engine's event tape fill in. The server is stateless: every fight is replayed
from a seed, so any combat is a shareable permalink. Run it locally with
`uv run nat20-demo` (after `uv sync --all-packages --all-extras` at the repo root) and
open `http://127.0.0.1:8000`; the
[demo README](https://github.com/tapestria/doomring/blob/main/apps/demo/README.md) covers
scenarios, architecture, and development. The repo ships no deployment logic — the
demo is a plain ASGI app any host can run.

---

Glitnir and Doomring are free to use. Both come from [Tapestria](https://tapestria.quest), a
persistent AI RPG by a solo developer.
