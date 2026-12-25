# dnd5e-engine

[Doomring](https://github.com/tapestria/doomring), the 5e rules engine for Python (formerly
Nat20): deterministic SRD 5.2 combat, checks, saving throws and effects on a 2-D grid,
compatible with fifth edition. Pure Python, host-agnostic, zero I/O.

Use it when the rules must be computed, never guessed: behind an LLM game master that
only narrates, in a Discord bot, a virtual tabletop, or a test harness. The same seed
gives the same dice.

```bash
pip install dnd5e-engine   # brings the SRD 5.2 dataset, dnd5e-srd-data
```

Documentation: <https://doomring.tapestria.quest/>. The
[capability matrix](https://doomring.tapestria.quest/capabilities/) lists what
resolves and what does not.

## Status

Working engine. It resolves combat against the typed 2024-SRD corpus shipped by
[`dnd5e-srd-data`](https://pypi.org/project/dnd5e-srd-data/) (the `BundledAssetLoader` reads the bundled
`canonical/` data — no network, no DB). The engine is edition-agnostic: it consumes
whatever typed content it is handed.

Combat resolves on a 2-D grid: pass `grid_scene=GridScene(width, height)` to
`start_combat`. Positions are `"col,row"` cell ids (`cell_id(col, row)`), and distance is
Chebyshev (8-direction, one cell = `cell_size_ft`).

## Install

Dev (editable, from this directory):

```bash
cd packages/dnd5e-engine
uv venv && uv pip install -e '.[dev]'
uv run --extra dev pytest -q
uv run --extra dev ruff check src/ tests/ scripts/
uv run --extra dev mypy src/
```

Standalone wheel:

```bash
uv build          # builds dist/dnd5e_engine-*.whl (+ sdist)
```

A clean-room install smoke builds both wheels, installs them into a throwaway venv with no
editable path deps, and runs a real grid combat through the public API:

```bash
bash scripts/smoke_clean_install.sh   # ends with "==> SMOKE PASSED"
```

## Quickstart

A minimal grid combat: open it, move a PC one cell, then close it.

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
    start = await start_combat(
        session_id="demo",
        party=[
            PartyMemberSpec(
                entity_id="char:hero",
                name="Hero",
                initiative=20,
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

    # The hero won initiative; move one cell diagonally.
    await submit_player_intent(
        start.handle,
        actor_id="char:hero",
        intent=PlayerIntent(intent_type="move", target_zone_id=cell_id(1, 1)),
    )

    result = await end_combat(start.handle)
    print("ended reason:", result.outcome.ended_reason)


asyncio.run(main())
```

An attack instead of a move: submit
`PlayerIntent(intent_type="attack", target_id="mon:foe", weapon_id="longsword")` — the
engine fetches the typed weapon from the bundled corpus and walks its activities.

## Public API

All exported names live in `__all__` in `src/dnd5e_engine/__init__.py`. The key entry points:

- `start_combat(*, session_id, party, encounter, grid_scene, rng_seed, ...)` —
  open a combat, materialize runtime state, return a `StartCombatResult` (`.handle`, opening
  `.events`).
- `submit_player_intent(handle, actor_id, intent)` — validate and resolve a PC's
  `PlayerIntent` for the current turn.
- `advance_monster_turn(handle)` — resolve the active monster's turn via its typed action
  repertoire + behavior gambits.
- `end_combat(handle)` — close a combat and return an `EndCombatResult` (`.outcome`,
  `.events`, `.final_active_effects`). It stays readable until 64 later combats have ended.
- `release_combat(handle)`: let go of a combat at once, live or ended, without an outcome.
- `freeze_combat(handle)` and `thaw_combat(frozen)`: hold a combat as bytes in memory between two
  acts, and go on from them with the same dice. They are no save format.
- `narration_events(handle)` — async iterator streaming the `CombatEvent` union for the
  narrator.
- `get_actor_active_effects(handle, entity_id)` — read-only snapshot of one combatant's
  active effects.
- `adjudicate(handle, adjudication)` — change a creature by the host's word, for what the engine
  doesn't resolve. The event log says so.
- `preview_area(handle, actor_id, intent)` — where a not-yet-submitted intent would place its
  area of effect and whom it would affect (`AreaPreview`), or `None`. Changes nothing.
- `open_bonus_attacks(handle, actor_id)` — the bonus attacks a creature could make now and what
  pays for each (`BonusAttack`): Light, Bonus Unarmed Strike, owed Flurry strikes. Changes nothing.
- `resolved_feature_activities()` — the `(feature_id, activity_id)` pairs `use_feature`
  resolves; it refuses every other one.
- `resolve_check(spec)` — resolve an out-of-combat ability check / saving throw
  (`CheckSpec` → `CheckResult`).
- `build_party_member(spec, ...)` — project a `CharacterBuildSpec` into a combat-ready
  `PartyMemberSpec`.
- `make_build_spec(...)` — assemble a `CharacterBuildSpec` (ability scores, class, species).

Spatial helpers and spec types:

- `GridScene` / `cell_id(col, row)` / `parse_cell(cell_id)` — 2-D grid scene + cell-id codec.
- `PartyMemberSpec` / `EncounterMemberSpec` — combatant inputs to `start_combat`.
- `PlayerIntent` — a PC's submitted intent (move / attack / cast_spell / use_item / ...).
- `CombatHandle`, `StartCombatResult`, `EndCombatResult`, `CombatOutcome`, `CombatEvent`,
  `ActiveEffect`, `CheckSpec`/`CheckResult`/`CheckKind`, `CharacterBuildSpec`,
  `AbilityScores`, and the `IntentType` / `ActionType` literals.

## Layout

```
packages/dnd5e-engine/
├── pyproject.toml          hatchling build; pydantic + d20 + dnd5e-srd-data deps
├── LICENSE                 MIT (engine code)
├── scripts/
│   ├── _smoke_grid_combat.py     clean-room smoke program (runs in a fresh venv)
│   └── smoke_clean_install.sh    builds wheels + installs them + runs the smoke
├── src/dnd5e_engine/
│   ├── __init__.py         public API (__all__)
│   ├── orchestrator.py     start/submit/advance/end combat seam + live state
│   ├── spatial.py          grid topology, cell_id / parse_cell
│   ├── specs.py            GridScene, party/encounter specs
│   ├── check.py            out-of-combat ability check / saving throw resolver
│   ├── build_party.py / build_spec.py   character build → combat spec projection
│   ├── lib_loader.py       BundledAssetLoader singleton (typed SRD corpus)
│   ├── events.py / outcome.py / results.py   event union, outcome, result envelopes
│   ├── activities/         typed-Activity resolvers (attack / save / monster actions)
│   ├── rules/              dice, conditions, gambits, ...
│   └── types/              combat / effects / conditions / intent value types
└── tests/                  pytest suite
```

## License

- Engine code: MIT — see [`LICENSE`](https://github.com/tapestria/doomring/blob/main/packages/dnd5e-engine/LICENSE). The engine ships no SRD data.
- SRD content (the typed corpus consumed via `dnd5e-srd-data`): CC-BY-4.0 — see the
  [`dnd5e-srd-data`](https://github.com/tapestria/doomring/tree/main/packages/dnd5e-srd-data) package's `LICENSE` and `NOTICE` for the
  dataset license and attribution chain.

---

[Glitnir](https://glitnir.tapestria.quest/), the game master toolkit for AI chat apps, is built on
Doomring. Both are free to use
and come from [Tapestria](https://tapestria.quest), a persistent AI RPG by a solo developer.
