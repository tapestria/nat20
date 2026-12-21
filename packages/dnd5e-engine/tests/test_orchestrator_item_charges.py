"""Item-charge spend gate — Piece B, Task 3.

A ``use_item`` intent against an item carrying a typed ``Item.uses`` pool
(charges, e.g. Pipes of Haunting: 3 charges, ``itemUses`` consumption on its
single ``save`` activity) must spend a ``item_use:<slug>`` sidecar counter on
the actor and reject once the pool is exhausted — mirroring the Cluster 9
``feature_use:<slug>`` gate. Items with NO ``uses`` pool (~280 of the corpus)
stay entirely ungated, proven here by the existing potion-of-healing path.

Fixture setup is lifted verbatim from
``test_orchestrator_pc_resolution_typed.py`` (``_party``/``_encounter``/
``_topology``/``_events_of``) — production-shape items always come from
``BundledAssetLoader().get_item(<slug>)``, never hand-built.
"""

from __future__ import annotations

import asyncio
import logging
import random

import pytest
from dnd5e_srd_data import MemoryAssetLoader
from dnd5e_srd_data.loader import BundledAssetLoader
from dnd5e_srd_data.schema.item import Item

from dnd5e_engine import PlayerIntent
from dnd5e_engine.activities.dice import roll_expr
from dnd5e_engine.events import CastFailed, DamageApplied, SaveRolled
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import (
    _get_live,
    advance_monster_turn,
    start_combat,
    submit_player_intent,
)
from dnd5e_engine.specs import EncounterMemberSpec, GridScene, PartyMemberSpec
from tests.e2e.harness import adjacent_cells, grid_scene

# Chosen via the scan in the task brief (Step 1): the non-cast charged item
# with the smallest deterministic pool.
#
#   uv run python - <<'EOF'
#   from dnd5e_srd_data.loader import BundledAssetLoader
#   ld = BundledAssetLoader()
#   for slug in ld.list_slugs("items"):
#       it = ld.get_item(slug)
#       if it is None or it.uses is None or not it.uses.max:
#           continue
#       kinds = {a.kind for a in it.activities
#                if any(t.type == "itemUses" for t in a.consumption.targets)}
#       if kinds and "cast" not in kinds:
#           print(slug, it.uses.max, sorted(kinds))
#   EOF
#
# ``pipes-of-haunting``: uses.max="3", a single ``save`` activity whose sole
# ``itemUses`` consumption target has value="1" (charge cost 1/use) — small,
# single-activity, deterministic (Wisdom save, no attack roll noise).
ITEM_SLUG = "pipes-of-haunting"
COUNTER_KEY = f"item_use:{ITEM_SLUG}"


_HERO_CELL, _FOE_CELL = adjacent_cells(2)


def _topology() -> GridScene:
    return grid_scene(width=1, height=2)


def _party(**pc_overrides: object) -> list[PartyMemberSpec]:
    base = dict(
        entity_id="char:hero",
        name="Hero",
        initiative=20,
        hp_current=20,
        hp_max=20,
        attack_bonus=5,
        strength=16,
        dexterity=16,
        zone_id=_HERO_CELL,
    )
    base.update(pc_overrides)
    return [PartyMemberSpec(**base)]  # type: ignore[arg-type]


def _encounter() -> list[EncounterMemberSpec]:
    return [
        EncounterMemberSpec(
            entity_id="mon:foe",
            entity_type="Monster",
            name="Foe",
            initiative=1,
            hp_current=200,
            hp_max=200,
            zone_id=_FOE_CELL,
        )
    ]


@pytest.fixture(autouse=True)
def _reset_lib_loader():
    yield
    set_lib_loader_for_tests(None)


def _events_of(live, kind):
    return [e for e in live.event_log if isinstance(e, kind)]


def _load_with_spells(item: Item) -> None:
    """Load ``item`` and the spells it casts: a use of an item whose spell the
    dataset lacks is refused ``unknown_content`` before it is priced."""
    srd = BundledAssetLoader()
    uuids = {a.spell.uuid for a in item.activities if a.kind == "cast"}
    spells = [spell for uuid in uuids if (spell := srd.get_spell_by_uuid(uuid)) is not None]
    set_lib_loader_for_tests(MemoryAssetLoader(items=[item], spells=spells))


def _use_pipes_intent() -> PlayerIntent:
    return PlayerIntent(
        intent_type="use_item",
        item_id=ITEM_SLUG,
        target_id="mon:foe",
    )


def _load_pipes():
    item = BundledAssetLoader().get_item(ITEM_SLUG)
    assert item is not None
    set_lib_loader_for_tests(MemoryAssetLoader(items=[item]))
    return item


def test_use_item_spends_a_charge():
    """A single use_item intent against a fresh (unseeded) charge pool spends
    exactly one charge (the item's per-activity ``itemUses`` cost)."""
    _load_pipes()

    async def _run():
        start = await start_combat(
            session_id="sess-pipes-spend",
            party=_party(),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=_use_pipes_intent(),
        )
        return live

    live = asyncio.run(_run())
    assert live.custom_counters_by_entity["char:hero"][COUNTER_KEY] == {"spent": 1}
    assert _events_of(live, SaveRolled), "the save activity must still resolve"


def test_use_item_rejected_when_exhausted():
    """A charge pool seeded at its cap rejects the use_item intent with
    CastFailed(reason='no_charges_remaining'), resolves nothing, and does not
    burn the action — a follow-up attack still resolves this turn."""
    _load_pipes()

    async def _run():
        start = await start_combat(
            session_id="sess-pipes-exhausted",
            party=_party(custom_counters={COUNTER_KEY: {"spent": 3}}),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=_use_pipes_intent(),
        )
        # The action budget must not have been consumed by the rejected use:
        # a follow-up attack (no weapon fetched — attack resolves emptily,
        # but must not raise IntentRejectedError("no_action_economy")) still
        # goes through this same turn.
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(
                intent_type="attack",
                weapon_id="unarmed-strike",
                target_id="mon:foe",
            ),
        )
        return live

    live = asyncio.run(_run())
    failed = _events_of(live, CastFailed)
    assert len(failed) == 1
    assert failed[0].reason == "no_charges_remaining"
    assert not _events_of(live, SaveRolled), "a rejected use must not resolve its activity"
    assert live.custom_counters_by_entity["char:hero"][COUNTER_KEY] == {"spent": 3}


def test_use_item_without_pool_is_ungated():
    """``net`` (the existing ``test_use_item_resolves_item_activities`` fixture
    item) carries no ``uses`` pool — the use_item path stays entirely
    ungated: it resolves normally and writes no item_use: counter."""
    net = BundledAssetLoader().get_item("net")
    assert net is not None
    assert net.uses is None
    set_lib_loader_for_tests(MemoryAssetLoader(items=[net]))

    async def _run():
        start = await start_combat(
            session_id="sess-net-ungated",
            party=_party(),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(
                intent_type="use_item",
                item_id="net",
                target_id="mon:foe",
            ),
        )
        return live

    live = asyncio.run(_run())
    assert _events_of(live, SaveRolled), "net must still resolve its save activity"
    counters = live.custom_counters_by_entity.get("char:hero", {})
    assert "item_use:net" not in counters


def test_partial_seed_spend_accumulates():
    """Seeding at cap-1 lets exactly one more use through (reaching the cap),
    and a second use past the cap rejects."""
    _load_pipes()

    async def _run():
        start = await start_combat(
            session_id="sess-pipes-partial",
            party=_party(custom_counters={COUNTER_KEY: {"spent": 2}}),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        # ``pipes-of-haunting``'s save activity is a full Action — it ends the
        # actor's turn, so a second use this same combat needs a monster turn
        # in between (mirrors ``test_c09_s03_second_wind_has_no_per_rest_
        # usage_cap``'s successive-turn pattern).
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=_use_pipes_intent(),
        )
        first_spent = live.custom_counters_by_entity["char:hero"][COUNTER_KEY]["spent"]
        await advance_monster_turn(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=_use_pipes_intent(),
        )
        return live, first_spent

    live, first_spent = asyncio.run(_run())
    assert first_spent == 3
    failed = _events_of(live, CastFailed)
    assert len(failed) == 1
    assert failed[0].reason == "no_charges_remaining"
    assert live.custom_counters_by_entity["char:hero"][COUNTER_KEY] == {"spent": 3}


def _first_consuming_activity_cost(item) -> int:
    """Mirrors ``_activity_item_use_cost``'s positive-literal rule, iterating
    activities in declaration order — the expected "one invocation" cost when
    no ``activity_id`` is supplied."""
    for activity in item.activities:
        cost = 0
        for target in activity.consumption.targets:
            if target.type != "itemUses":
                continue
            try:
                value = int(str(target.value).strip())
            except ValueError:
                continue
            if value > 0:
                cost += value
        if cost > 0:
            return cost
    return 0


def test_multi_activity_item_usable_at_full_pool():
    """``staff-of-frost`` (cap 10) has 4 consuming cast activities whose
    itemUses costs SUM to 14 > 10 — under the old summing cost model this item
    was rejected even at a full, unspent pool (the same defect class as
    ``staff-of-the-magi``, cap 50 cost 56 — swapped in here because
    ``staff-of-the-magi``'s Retributive Strike activity hits an unrelated,
    pre-existing formula-resolution gap (``@item.uses.value`` token) once the
    charge gate stops rejecting it before resolution; out of scope for this
    charge-cost fix). A plain use_item (no activity_id) must resolve exactly
    the FIRST consuming activity's cost, not the sum of all of them."""
    item = BundledAssetLoader().get_item("staff-of-frost")
    assert item is not None
    _load_with_spells(item)
    expected_cost = _first_consuming_activity_cost(item)
    assert 0 < expected_cost < 10

    async def _run():
        start = await start_combat(
            session_id="sess-staff-full-pool",
            party=_party(attuned_items=("staff-of-frost",)),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(
                intent_type="use_item",
                item_id="staff-of-frost",
                target_id="mon:foe",
            ),
        )
        return live

    live = asyncio.run(_run())
    assert not _events_of(live, CastFailed), "a full 10-charge pool must never reject"
    counter_key = "item_use:staff-of-frost"
    assert live.custom_counters_by_entity["char:hero"][counter_key] == {"spent": expected_cost}


def test_symbolic_and_negative_targets_ignored():
    """``ball-bearings`` (cap 1) has a spend activity with target value ``1``
    and a recover activity with target value ``-1``. The old summing model
    summed these to 0 and bypassed the gate entirely — a positive-literal-only
    cost model must charge exactly 1 and gate the second use."""
    item = BundledAssetLoader().get_item("ball-bearings")
    assert item is not None
    set_lib_loader_for_tests(MemoryAssetLoader(items=[item]))

    async def _run():
        start = await start_combat(
            session_id="sess-ball-bearings",
            party=_party(),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        intent = PlayerIntent(
            intent_type="use_item",
            item_id="ball-bearings",
            target_id="mon:foe",
        )
        await submit_player_intent(start.handle, actor_id="char:hero", intent=intent)
        first_spent = live.custom_counters_by_entity["char:hero"]["item_use:ball-bearings"]["spent"]
        await advance_monster_turn(start.handle)
        await submit_player_intent(start.handle, actor_id="char:hero", intent=intent)
        return live, first_spent

    live, first_spent = asyncio.run(_run())
    assert first_spent == 1
    failed = _events_of(live, CastFailed)
    assert len(failed) == 1
    assert failed[0].reason == "no_charges_remaining"
    assert live.custom_counters_by_entity["char:hero"]["item_use:ball-bearings"] == {"spent": 1}


def test_activity_id_selects_invocation_and_cost():
    """``cube-of-force`` (cap 10) has multiple consuming cast activities with
    distinct costs. Selecting one by ``activity_id`` must charge exactly that
    activity's cost, not the first-in-order activity's."""
    item = BundledAssetLoader().get_item("cube-of-force")
    assert item is not None
    _load_with_spells(item)

    consuming = []
    for activity in item.activities:
        cost = 0
        for target in activity.consumption.targets:
            if target.type == "itemUses":
                cost += int(str(target.value).strip())
        if cost > 0:
            consuming.append((activity.id, cost))
    assert len(consuming) >= 2
    # Pick an activity that is NOT the first consuming one, so the assertion
    # actually distinguishes activity-id selection from "first activity"
    # fallback behavior.
    target_activity_id, target_cost = next(
        (aid, cost) for aid, cost in consuming[1:] if cost != consuming[0][1]
    )

    async def _run():
        start = await start_combat(
            session_id="sess-cube-of-force",
            party=_party(attuned_items=("cube-of-force",)),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(
                intent_type="use_item",
                item_id="cube-of-force",
                activity_id=target_activity_id,
                target_id="mon:foe",
            ),
        )
        return live

    live = asyncio.run(_run())
    counter_key = "item_use:cube-of-force"
    assert live.custom_counters_by_entity["char:hero"][counter_key] == {"spent": target_cost}


def test_eval_consumption_max_grammar():
    from dnd5e_engine.orchestrator import _eval_consumption_max

    assert _eval_consumption_max("", remaining=5, cap=7) is None
    assert _eval_consumption_max("3", remaining=5, cap=7) == 3
    assert _eval_consumption_max("@item.uses.value", remaining=5, cap=7) == 5
    assert _eval_consumption_max("@item.uses.max", remaining=5, cap=7) == 7
    assert _eval_consumption_max("min(@item.uses.value,3)", remaining=5, cap=7) == 3
    assert _eval_consumption_max("min(@item.uses.value,3)", remaining=2, cap=7) == 2
    assert _eval_consumption_max("min(5, @item.uses.value)", remaining=3, cap=7) == 3
    assert _eval_consumption_max("@scale.rogue.sneak", remaining=5, cap=7) is None


# wand-of-lightning-bolts: uses.max="7", single ``cast`` activity, itemUses
# base cost "1", ``consumption.scaling`` allowed with max="min(@item.uses.
# value,3)" — a real-corpus item whose scaling ceiling is tighter than its
# raw remaining-charges bound at a fresh pool (min(7,3) == 3).
WAND_SLUG = "wand-of-lightning-bolts"
WAND_COUNTER_KEY = f"item_use:{WAND_SLUG}"


def _load_wand():
    item = BundledAssetLoader().get_item(WAND_SLUG)
    assert item is not None
    _load_with_spells(item)
    return item


def _use_wand_intent(charges_to_spend: int) -> PlayerIntent:
    return PlayerIntent(
        intent_type="use_item",
        item_id=WAND_SLUG,
        target_id="mon:foe",
        charges_to_spend=charges_to_spend,
    )


def test_charges_to_spend_over_scaling_max_rejected():
    """The wand's scaling ceiling at a fresh pool is min(@item.uses.value=7,
    3) == 3 — a request of 4 exceeds it and must reject with
    CastFailed(reason="invalid_charge_spend"), leaving the charge counter
    untouched and the action budget intact."""
    _load_wand()

    async def _run():
        start = await start_combat(
            session_id="sess-wand-over-scaling-max",
            party=_party(attuned_items=(WAND_SLUG,)),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=_use_wand_intent(4),
        )
        # The action budget must not have been consumed by the rejected use:
        # a follow-up attack still goes through this same turn.
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(
                intent_type="attack",
                weapon_id="unarmed-strike",
                target_id="mon:foe",
            ),
        )
        return live

    live = asyncio.run(_run())
    failed = _events_of(live, CastFailed)
    assert len(failed) == 1
    assert failed[0].reason == "invalid_charge_spend"
    counters = live.custom_counters_by_entity.get("char:hero", {})
    assert WAND_COUNTER_KEY not in counters


def test_charges_to_spend_spends_that_many():
    """A within-bounds charges_to_spend=3 (base cost 1 <= 3 <= ceiling 3)
    spends exactly that many charges."""
    _load_wand()

    async def _run():
        start = await start_combat(
            session_id="sess-wand-spends-requested",
            party=_party(attuned_items=(WAND_SLUG,)),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=_use_wand_intent(3),
        )
        return live

    live = asyncio.run(_run())
    assert not _events_of(live, CastFailed)
    assert live.custom_counters_by_entity["char:hero"][WAND_COUNTER_KEY] == {"spent": 3}


def test_charges_to_spend_on_unscalable_item_rejected():
    """``pipes-of-haunting``'s single ``save`` activity has
    ``consumption.scaling.allowed == False`` — any charges_to_spend request
    against it must reject with CastFailed(reason="invalid_charge_spend")."""
    _load_pipes()

    async def _run():
        start = await start_combat(
            session_id="sess-pipes-unscalable",
            party=_party(),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(
                intent_type="use_item",
                item_id=ITEM_SLUG,
                target_id="mon:foe",
                charges_to_spend=2,
            ),
        )
        return live

    live = asyncio.run(_run())
    failed = _events_of(live, CastFailed)
    assert len(failed) == 1
    assert failed[0].reason == "invalid_charge_spend"
    counters = live.custom_counters_by_entity.get("char:hero", {})
    assert COUNTER_KEY not in counters


def test_charges_to_spend_on_pool_less_item_rejected():
    """``net`` carries no ``uses`` pool at all — there is nothing to scale, so
    a charges_to_spend request against it must reject with
    CastFailed(reason="invalid_charge_spend") rather than silently falling
    through the (pool-less) ungated path."""
    net = BundledAssetLoader().get_item("net")
    assert net is not None
    assert net.uses is None
    set_lib_loader_for_tests(MemoryAssetLoader(items=[net]))

    async def _run():
        start = await start_combat(
            session_id="sess-net-pool-less-scaling",
            party=_party(),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(
                intent_type="use_item",
                item_id="net",
                target_id="mon:foe",
                charges_to_spend=2,
            ),
        )
        return live

    live = asyncio.run(_run())
    failed = _events_of(live, CastFailed)
    assert len(failed) == 1
    assert failed[0].reason == "invalid_charge_spend"


# ── Task 3: PC-path cast delegation — the wand actually casts its spell ────

WAND_SPELL_SLUG = "lightning-bolt"


def _load_wand_with_spell():
    """Unlike ``_load_wand`` (item only — the delegation seam this task
    builds is exactly the thing those pre-existing tests exercise as a
    no-op), the lib here also carries the referenced spell so
    ``_build_cast_spell_book`` resolves the wand's ``CastActivity`` uuid."""
    item = BundledAssetLoader().get_item(WAND_SLUG)
    assert item is not None
    spell = BundledAssetLoader().get_spell(WAND_SPELL_SLUG)
    assert spell is not None
    set_lib_loader_for_tests(MemoryAssetLoader(items=[item], spells=[spell]))
    return item, spell


def test_wand_cast_delegates_to_spell(caplog):
    """A plain (no charges_to_spend) wand use resolves the delegated
    Lightning Bolt for real: the wand's fixed challenge DC (15, override),
    the spell's own base level (3, 8d6), and NO ``cast_spell_unresolved``
    miss warning — the uuid resolves through the real spell_book now."""
    _load_wand_with_spell()

    async def _run():
        start = await start_combat(
            session_id="sess-wand-cast-delegates",
            party=_party(attuned_items=(WAND_SLUG,)),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        with caplog.at_level(logging.WARNING):
            await submit_player_intent(
                start.handle,
                actor_id="char:hero",
                intent=PlayerIntent(
                    intent_type="use_item",
                    item_id=WAND_SLUG,
                    target_id="mon:foe",
                ),
            )
        return live

    live = asyncio.run(_run())
    assert not _events_of(live, CastFailed)
    assert "cast_spell_unresolved" not in caplog.text

    saves = _events_of(live, SaveRolled)
    assert len(saves) == 1
    assert saves[0].ability == "dex"
    assert saves[0].dc == 15  # the wand's fixed challenge override, not the caster's own DC

    damage = _events_of(live, DamageApplied)
    assert len(damage) == 1
    assert damage[0].damage_type == "lightning"
    # Lightning Bolt at its own base level (3) is 8d6. The resolver draws the
    # damage dice off ``live.rng`` BEFORE the save d20 (mirrors the delegated
    # save-activity draw order); replaying "8d6" against an identically
    # seeded RNG reproduces the exact total, pinning this to a real 8d6
    # resolution rather than merely "some damage happened".
    assert damage[0].amount == roll_expr("8d6", random.Random(1))

    assert live.custom_counters_by_entity["char:hero"][WAND_COUNTER_KEY] == {"spent": 1}


def test_wand_upcast_spends_and_scales():
    """``charges_to_spend=3`` forces the delegated cast to level 5
    (base level 3 + (3 spent - 1 base cost)) — Lightning Bolt scales to
    10d6 — and spends exactly 3 charges."""
    _load_wand_with_spell()

    async def _run():
        start = await start_combat(
            session_id="sess-wand-upcast-scales",
            party=_party(attuned_items=(WAND_SLUG,)),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=_use_wand_intent(3),
        )
        return live

    live = asyncio.run(_run())
    assert not _events_of(live, CastFailed)

    damage = _events_of(live, DamageApplied)
    assert len(damage) == 1
    assert damage[0].amount == roll_expr("10d6", random.Random(1))

    assert live.custom_counters_by_entity["char:hero"][WAND_COUNTER_KEY] == {"spent": 3}


# ── Charge-spend regressions ─────────────────────────────────────────────────

STAFF_OF_FIRE_SLUG = "staff-of-fire"
STAFF_OF_FIRE_COUNTER_KEY = f"item_use:{STAFF_OF_FIRE_SLUG}"
# The staff's ``cast`` activity delegating Fireball: cost 3 charges,
# ``spell.challenge.override == False`` — no fixed DC, relies entirely on
# the item-path blanket DC ``build_activity_context`` computes.
STAFF_OF_FIRE_FIREBALL_ACTIVITY_ID = "Vb0miyFHetlOTk1l"
FIREBALL_SPELL_SLUG = "fireball"

WAND_OF_BINDING_SLUG = "wand-of-binding"
WAND_OF_BINDING_COUNTER_KEY = f"item_use:{WAND_OF_BINDING_SLUG}"
HOLD_MONSTER_SPELL_SLUG = "hold-monster"
HOLD_PERSON_SPELL_SLUG = "hold-person"

STAFF_OF_STRIKING_SLUG = "staff-of-striking"
# The staff's only charge-consuming activity: kind "damage" (not "cast"),
# cost 1, ``consumption.scaling.allowed == True``.
STAFF_OF_STRIKING_DAMAGE_ACTIVITY_ID = "sviFeLqVM4b4jHvc"

ROPE_OF_CLIMBING_SLUG = "rope-of-climbing"
# Recharge-flavored "spend" activity whose sole ``itemUses`` consumption
# target is a NEGATIVE literal ("-1", regain-on-use) — ``_activity_item_use_
# cost`` only sums POSITIVE targets, so this activity prices at
# ``base_cost == 0``. Scaling is allowed (``max="20"``).
ROPE_OF_CLIMBING_RECHARGE_ACTIVITY_ID = "1zQvPyT12aIg017J"


def _load_staff_of_fire_with_fireball():
    item = BundledAssetLoader().get_item(STAFF_OF_FIRE_SLUG)
    assert item is not None
    spell = BundledAssetLoader().get_spell(FIREBALL_SPELL_SLUG)
    assert spell is not None
    set_lib_loader_for_tests(MemoryAssetLoader(items=[item], spells=[spell]))
    return item, spell


def test_item_cast_without_challenge_override_resolves():
    """C1: an item cast wrapper with ``challenge.override == False``
    (staff-of-fire's Fireball) must inherit the user's spell save DC
    ``build_activity_context`` computed for the top-level ``use_item``
    context, not clear it to ``None`` — clearing it makes ``resolve_save``
    (``activities/save.py:_resolve_dc``) raise ``ValueError`` because the
    item context carries no ``spellcasting_ability`` for the
    ``"spellcasting"`` DC calculation to fall back on.

    Expected DC (SRD 5.2 Spells Cast from Items): ``_party()``'s classless
    level-1 hero has no spellcasting ability, so the modifier is +0 and the
    Proficiency Bonus +2 applies; its ``attack_bonus=5`` is a weapon to-hit and
    does not count. ``dc = 8 + 2 + 0 == 10``.
    """
    _load_staff_of_fire_with_fireball()

    async def _run():
        start = await start_combat(
            session_id="sess-staff-of-fire-no-override",
            party=_party(attuned_items=(STAFF_OF_FIRE_SLUG,)),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(
                intent_type="use_item",
                item_id=STAFF_OF_FIRE_SLUG,
                activity_id=STAFF_OF_FIRE_FIREBALL_ACTIVITY_ID,
                target_id="mon:foe",
            ),
        )
        return live

    live = asyncio.run(_run())
    assert not _events_of(live, CastFailed)

    saves = _events_of(live, SaveRolled)
    assert saves, "the delegated Fireball save must resolve, not raise"
    assert all(s.dc == 10 for s in saves)

    assert live.custom_counters_by_entity["char:hero"][STAFF_OF_FIRE_COUNTER_KEY] == {"spent": 3}


def test_unselected_multi_cast_item_resolves_single_activity():
    """C2: a ``use_item`` intent with NO ``activity_id`` against an item
    carrying MULTIPLE alternative cast activities (wand-of-binding: Hold
    Monster cost 5, Hold Person cost 2) must resolve exactly the ONE
    activity ``_item_charge_activity`` selects and charges for (Hold
    Monster, the first consuming activity) — never every activity on the
    item. Live proof of the pre-fix bug: BOTH Hold Monster and Hold Person
    used to emit ``SaveRolled`` while only Hold Monster's 5 charges were
    spent.
    """
    item = BundledAssetLoader().get_item(WAND_OF_BINDING_SLUG)
    assert item is not None
    hold_monster = BundledAssetLoader().get_spell(HOLD_MONSTER_SPELL_SLUG)
    hold_person = BundledAssetLoader().get_spell(HOLD_PERSON_SPELL_SLUG)
    assert hold_monster is not None
    assert hold_person is not None
    set_lib_loader_for_tests(MemoryAssetLoader(items=[item], spells=[hold_monster, hold_person]))

    async def _run():
        start = await start_combat(
            session_id="sess-wand-of-binding-unselected",
            party=_party(attuned_items=(WAND_OF_BINDING_SLUG,)),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(
                intent_type="use_item",
                item_id=WAND_OF_BINDING_SLUG,
                target_id="mon:foe",
            ),
        )
        return live

    live = asyncio.run(_run())
    assert not _events_of(live, CastFailed)

    saves = _events_of(live, SaveRolled)
    assert len(saves) == 1, "exactly one delegated activity must resolve, not both"
    assert saves[0].dc == 17  # wand-of-binding's fixed challenge override

    assert live.custom_counters_by_entity["char:hero"][WAND_OF_BINDING_COUNTER_KEY] == {"spent": 5}


def test_charges_to_spend_on_non_cast_activity_rejected():
    """I1: ``charges_to_spend`` on a ``scaling.allowed`` activity whose
    ``kind`` is NOT ``"cast"`` (staff-of-striking's ``damage`` activity) is
    rejected loudly — the resolver has no "extra dice per charge" scaling
    semantics for a non-cast activity, so honoring the request would
    silently charge N and deliver only the base effect."""
    item = BundledAssetLoader().get_item(STAFF_OF_STRIKING_SLUG)
    assert item is not None
    set_lib_loader_for_tests(MemoryAssetLoader(items=[item]))

    async def _run():
        start = await start_combat(
            session_id="sess-staff-of-striking-charges",
            party=_party(attuned_items=(STAFF_OF_STRIKING_SLUG,)),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(
                intent_type="use_item",
                item_id=STAFF_OF_STRIKING_SLUG,
                activity_id=STAFF_OF_STRIKING_DAMAGE_ACTIVITY_ID,
                charges_to_spend=3,
                target_id="mon:foe",
            ),
        )
        return live

    live = asyncio.run(_run())
    failed = _events_of(live, CastFailed)
    assert len(failed) == 1
    assert failed[0].reason == "invalid_charge_spend"
    counters = live.custom_counters_by_entity.get("char:hero", {})
    assert counters.get(f"item_use:{STAFF_OF_STRIKING_SLUG}") in (None, {"spent": 0})


def test_charges_to_spend_on_recharge_activity_rejected():
    """I3: an activity whose sole ``itemUses`` consumption target is
    negative/symbolic (rope-of-climbing's regain-on-use utility activity)
    prices at ``base_cost == 0``. ``charges_to_spend=5`` against it must be
    rejected rather than silently deducting 5 charges for no effect
    (``requested < base_cost`` never fires when ``base_cost`` is 0)."""
    item = BundledAssetLoader().get_item(ROPE_OF_CLIMBING_SLUG)
    assert item is not None
    set_lib_loader_for_tests(MemoryAssetLoader(items=[item]))

    async def _run():
        start = await start_combat(
            session_id="sess-rope-of-climbing-charges",
            party=_party(),
            encounter=_encounter(),
            grid_scene=_topology(),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(
                intent_type="use_item",
                item_id=ROPE_OF_CLIMBING_SLUG,
                activity_id=ROPE_OF_CLIMBING_RECHARGE_ACTIVITY_ID,
                charges_to_spend=5,
            ),
        )
        return live

    live = asyncio.run(_run())
    failed = _events_of(live, CastFailed)
    assert len(failed) == 1
    assert failed[0].reason == "invalid_charge_spend"
    counters = live.custom_counters_by_entity.get("char:hero", {})
    assert counters.get(f"item_use:{ROPE_OF_CLIMBING_SLUG}") in (None, {"spent": 0})
