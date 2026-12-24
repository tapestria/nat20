<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/doomring-wordmark-on-dark.svg">
  <img src="docs/assets/doomring-wordmark-on-light.svg" alt="Doomring" width="346" height="64">
</picture>

# Doomring, the 5e rules engine for Python

[![Engine: MIT](https://img.shields.io/badge/engine-MIT-blue.svg)](packages/dnd5e-engine/LICENSE)
[![Data: CC-BY-4.0](https://img.shields.io/badge/data-CC--BY--4.0-lightgrey.svg)](packages/dnd5e-srd-data/LICENSE)
[![Python: 3.12+](https://img.shields.io/badge/python-3.12%2B-green.svg)](https://www.python.org/)
[![Powers: tapestria.quest](https://img.shields.io/badge/powers-tapestria.quest-8a2be2.svg)](https://tapestria.quest)

**Doomring, the 5e rules engine for Python**, is open source and compatible with fifth edition
(SRD 5.2, CC-BY-4.0). Deterministic combat, skill checks, saving throws, effects and grid
movement, driven by a typed, bundled SRD dataset. No network, no database, no game host
required. Formerly called Nat20. The new name comes from Old Norse *domhringr*, the ring of
judgment of a Norse court.

[Glitnir](https://glitnir.tapestria.quest/), the game master toolkit for AI chat apps, is built on
Doomring. Both are free to use
and come from [Tapestria](https://tapestria.quest), a persistent AI RPG by a solo developer.
The game is in open alpha, with free sign-up.

## When to use it

- **An LLM game master that must not invent rules.** The model narrates; Doomring decides
  hits, damage, saves and conditions, and the same seed gives the same dice.
- **SillyTavern roleplay with real 5e mechanics**, through `nat20-bridge` and the
  [SillyTavern-nat20](https://github.com/tapestria/SillyTavern-nat20) extension.
- **Playing 5e in an AI chat app** such as Claude, through
  [Glitnir](https://glitnir.tapestria.quest/), the toolkit built on Doomring: the assistant
  narrates and the server rolls. Its server is [`glitnir-mcp`](docs/mcp.md).
- **A Discord bot, a virtual tabletop or a solo-play tool** that needs 5e combat and
  checks without writing them.
- **A typed SRD 5.2 lookup** for monsters, spells, items, classes and feats.

## What is in this repository

The repository is a `uv` workspace of four packages:

| Package | What it is | License |
|---------|-----------|---------|
| [`dnd5e-engine`](packages/dnd5e-engine) | Pure-Python 5e SRD rules engine — combat, checks, effects, grid movement. Ships no rules data; reads the dataset at runtime. | **MIT** (code) |
| [`dnd5e-srd-data`](packages/dnd5e-srd-data) | The typed, canonical SRD 5.2 dataset the engine consumes via `BundledAssetLoader`. | **CC-BY-4.0** (data) |
| [`nat20-bridge`](packages/nat20-bridge) | Localhost FastAPI sidecar that exposes the engine over HTTP — rolls, checks, rests, party validation, full combat lifecycle, SRD browsing, and homebrew content. | **MIT** (code) |
| [`glitnir-mcp`](packages/glitnir-mcp) | The server of [Glitnir](https://glitnir.tapestria.quest/), an MCP rules referee for AI chat apps: saved characters, dice, checks, rests and full fights. [Connect](https://glitnir.tapestria.quest/play/) to the hosted service. | **MIT** (code) |

The engine is edition-agnostic: it resolves whatever typed content it is handed —
install your own loader with `configure_lib_loader` to drive it from a different corpus.
The shipped dataset is the 2024 SRD (5.2) corpus.

Doomring implements much, but not all, of SRD 5.2. The
**[capability matrix](https://doomring.tapestria.quest/capabilities/)** is the
honest per-mechanic inventory of what resolves and what does not; read it before
depending on a specific rule.

## SillyTavern bridge

`nat20-bridge` is a small localhost HTTP host that puts the engine behind a REST API,
so a non-Python client can drive combat, checks, and rests without embedding Python.
It's the server half of the [SillyTavern-nat20](https://github.com/tapestria/SillyTavern-nat20)
extension, which lets a SillyTavern chat run 5e SRD combat and skill resolution through
the bridge instead of freeform narration.

```bash
uvx nat20-bridge  # or: uv run nat20-bridge (in-repo)
```

See [`docs/bridge.md`](docs/bridge.md) for the full endpoint table, quickstart, and
homebrew-content notes.

## Quickstart

Install the engine (the dataset comes along as a dependency):

```bash
uv add dnd5e-engine
```

Run a tiny grid combat end-to-end. Every name below comes from the engine's public
surface (`dnd5e_engine.__all__`):

```python
import asyncio

from dnd5e_engine import (
    EncounterMemberSpec,
    GridScene,
    PartyMemberSpec,
    PlayerIntent,
    cell_id,
    end_combat,
    start_combat,
    submit_player_intent,
)


async def main() -> None:
    # One Hero at cell (0,0), one Foe at (5,0), on a 10x10 grid. rng_seed makes
    # the dice deterministic; cell_id(col, row) encodes the "col,row" position.
    start = await start_combat(
        session_id="example",
        party=[
            PartyMemberSpec(
                entity_id="char:hero",
                name="Hero",
                initiative=20,  # high initiative => the Hero acts first
                hp_current=12,
                hp_max=12,
                ac=12,
                zone_id=cell_id(0, 0),
            )
        ],
        encounter=[
            EncounterMemberSpec(
                entity_id="mon:foe",
                entity_type="Monster",
                name="Foe",
                initiative=1,
                hp_current=7,
                hp_max=7,
                zone_id=cell_id(5, 0),
            )
        ],
        grid_scene=GridScene(width=10, height=10),
        rng_seed=1,
    )

    # The Hero takes one diagonal step toward the Foe.
    await submit_player_intent(
        start.handle,
        actor_id="char:hero",
        intent=PlayerIntent(intent_type="move", target_zone_id=cell_id(1, 1)),
    )

    # Close the encounter; the result carries the projected outcome.
    result = await end_combat(start.handle)
    print(f"Combat ended ({result.outcome.ended_reason}).")
    print(f"Residual HP: {result.outcome.residual_hp}")


asyncio.run(main())
```

The full, verified-runnable version lives in [`examples/grid_combat.py`](examples/grid_combat.py),
which also resolves an attack and prints the resulting `CombatEvent` stream.

## Live demo

[`apps/demo`](apps/demo) is a small playable HTMX web app built on top of the public
engine API — pick a scenario, take a turn, watch the engine's event tape fill in. The
server is stateless: every fight is replayed from a seed, so any combat is a shareable
permalink that reproduces the same dice.

Run it locally (from the repo root, after `uv sync --all-packages --all-extras`):

```bash
uv run nat20-demo
```

then open <http://127.0.0.1:8000>. The [demo README](apps/demo/README.md) covers the
scenarios, the replay architecture, and development. The repo ships no deployment
logic — the demo is a plain ASGI app any host can run.

## Documentation

📖 **[doomring.tapestria.quest](https://doomring.tapestria.quest/)**: concepts, the
[capability matrix](https://doomring.tapestria.quest/capabilities/), the public API
reference, and a feature comparison.

The site is built with MkDocs from [`docs/`](docs/). Build and browse it locally:

```bash
uv run --group docs mkdocs serve
```

The published site is generated from the same sources (`mkdocs build --strict`).

## Licensing & provenance

- **Engine code** (`dnd5e-engine`): **MIT** — see [`packages/dnd5e-engine/LICENSE`](packages/dnd5e-engine/LICENSE).
  The engine ships no SRD data.
- **Dataset** (`dnd5e-srd-data`): **CC-BY-4.0** — see [`packages/dnd5e-srd-data/LICENSE`](packages/dnd5e-srd-data/LICENSE).
  Portions derived from the [Foundry VTT dnd5e](https://github.com/foundryvtt/dnd5e)
  system (CC-BY-4.0), cross-checked against [open5e](https://open5e.com) (CC-BY-4.0)
  and the [5e-bits/5e-database](https://github.com/5e-bits/5e-database) project (MIT).
- **Original source**: System Reference Document 5.1, 5.2 and 5.2.1 by Wizards of the Coast
  LLC, distributed under CC-BY-4.0.

See [`NOTICE`](NOTICE) for the consolidated attribution.

## Disclaimer

Doomring implements rules from the **System Reference Document 5.2 (SRD 5.2)**, which is
published by Wizards of the Coast LLC under the Creative Commons Attribution 4.0
International License (CC-BY-4.0). Doomring is an independent, unofficial project. It is
**not affiliated with or endorsed by Wizards of the Coast**. "Dungeons & Dragons" and
"D&D" are trademarks of Wizards of the Coast LLC; their use here is nominative, to
identify the SRD ruleset this project implements.
