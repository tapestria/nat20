"""C16b — vision & light CONSUMERS: the composite ``_combatant_can_see``
predicate and every SRD 5.2 "can see" conjunct it feeds (Dodge, Ranged
Attacks in Close Combat, Opportunity Attacks, Hide, Frightened, Invisible).
Every rule quotes the SRD 5.2 sentence it pins."""

from __future__ import annotations

import pytest

from dnd5e_engine import PlayerIntent
from dnd5e_engine.activities.passive_stats import CombatantSenses
from dnd5e_engine.events import ActorMoved, AttackRolled, CheckRolled, MoveFailed
from dnd5e_engine.orchestrator import (
    IntentRejectedError,
    _combatant_can_see,
    _fire_opportunity_attacks_on_step,
    _get_live,
    _pierces_invisibility,
    start_combat,
    submit_player_intent,
)
from dnd5e_engine.specs import (
    EncounterMemberSpec,
    GridScene,
    PartyMemberSpec,
)
from dnd5e_engine.types.conditions import ActiveCondition
from tests.e2e.harness import cell, events_of, run_async


def _hero(**overrides):
    base = dict(
        entity_id="char:hero",
        name="Hero",
        initiative=20,
        hp_current=30,
        hp_max=30,
        ac=14,
        dexterity=16,
        attack_bonus=5,
        zone_id=cell(0, 0),
    )
    base.update(overrides)
    return PartyMemberSpec(**base)


def _foe(**overrides):
    base = dict(
        entity_id="mon:foe",
        entity_type="Monster",
        name="Foe",
        initiative=1,
        hp_current=50,
        hp_max=50,
        ac=10,
        zone_id=cell(1, 0),
    )
    base.update(overrides)
    return EncounterMemberSpec(**base)


def _start(party, encounter, grid, seed=1, session="c16b"):
    async def _inner():
        start = await start_combat(
            session_id=session,
            party=party,
            encounter=encounter,
            grid_scene=grid,
            rng_seed=seed,
        )
        return start.handle, _get_live(start.handle)

    return run_async(_inner())


def _combatant(live, entity_id):
    return next(c for c in live.initiative if c.entity_id == entity_id)


def _give_condition(live, entity_id, condition, source="implied:test"):
    c = _combatant(live, entity_id)
    c.conditions.append(
        ActiveCondition(condition=condition, source_entity_id=source, scope="combat")
    )
    live.active_conditions.setdefault(entity_id, set()).add(condition)


def _give_senses(live, entity_id, **senses):
    _combatant(live, entity_id).senses = CombatantSenses(**senses)


def _attacks(live, attacker_id):
    return [e for e in events_of(live, AttackRolled) if e.attacker_id == attacker_id]


def _run(coro):
    return run_async(coro)


# ── Task 1: composite predicate ──────────────────────────────────────────


def test_combatant_can_see_lit_scene_defaults_true():
    _handle, live = _start([_hero()], [_foe()], GridScene(width=10, height=10))
    assert (
        _combatant_can_see(live, _combatant(live, "char:hero"), _combatant(live, "mon:foe")) is True
    )


def test_blinded_viewer_cannot_see_without_special_sense():
    """SRD 5.2 Blinded: "You can't see"."""
    _handle, live = _start([_hero()], [_foe()], GridScene(width=10, height=10))
    _give_condition(live, "char:hero", "blinded")
    hero, foe = _combatant(live, "char:hero"), _combatant(live, "mon:foe")
    assert _combatant_can_see(live, hero, foe) is False
    _give_senses(live, "char:hero", blindsight=10)
    assert _combatant_can_see(live, hero, foe) is True  # "even if you have the Blinded condition"
    _give_senses(live, "char:hero", blindsight=0)
    assert _combatant_can_see(live, hero, foe) is False  # out of range


def test_invisible_target_unseen_unless_blindsight_or_truesight():
    """SRD 5.2 Invisible / Blindsight / Truesight: darkvision never pierces."""
    _handle, live = _start([_hero()], [_foe()], GridScene(width=10, height=10))
    _give_condition(live, "mon:foe", "invisible")
    hero, foe = _combatant(live, "char:hero"), _combatant(live, "mon:foe")
    assert _combatant_can_see(live, hero, foe) is False
    _give_senses(live, "char:hero", darkvision=60)
    assert _combatant_can_see(live, hero, foe) is False
    _give_senses(live, "char:hero", truesight=30)
    assert _combatant_can_see(live, hero, foe) is True
    _give_senses(live, "char:hero", blindsight=30)
    assert _combatant_can_see(live, hero, foe) is True


def test_composite_defers_to_scene_vision_for_darkness():
    grid = GridScene(width=10, height=10, lighting={cell(1, 0): "dark"})
    _handle, live = _start([_hero()], [_foe()], grid)
    hero, foe = _combatant(live, "char:hero"), _combatant(live, "mon:foe")
    assert _combatant_can_see(live, hero, foe) is False
    assert _combatant_can_see(live, foe, hero) is True  # directional


def test_untracked_position_is_always_seen():
    _handle, live = _start([_hero()], [_foe()], GridScene(width=10, height=10))
    hero, foe = _combatant(live, "char:hero"), _combatant(live, "mon:foe")
    del live.actor_zone["mon:foe"]
    _give_condition(live, "char:hero", "blinded")
    assert _combatant_can_see(live, hero, foe) is True


# ── Task 1: Ranged Attacks in Close Combat "who can see you" ─────────────


def test_ranged_in_melee_disadvantage_dropped_when_adjacent_hostile_is_blinded():
    """SRD 5.2: "within 5 feet of an enemy who can see you" — a Blinded
    adjacent enemy does not impose the disadvantage. Same-seed A/B."""

    def _party():
        return [_hero()]

    def _near_foe():
        return _foe(entity_id="mon:near", initiative=2, hp_current=10, zone_id=cell(1, 0))

    def _far_foe():
        return _foe(entity_id="mon:far", initiative=1, hp_current=100, zone_id=cell(6, 0))

    async def _run(blind_near: bool):
        start = await start_combat(
            session_id=f"c16b-ranged-in-melee-{blind_near}",
            party=_party(),
            encounter=[_far_foe(), _near_foe()],
            grid_scene=GridScene(width=10, height=10),
            rng_seed=1,
        )
        live = _get_live(start.handle)
        if blind_near:
            _give_condition(live, "mon:near", "blinded")
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(intent_type="attack", weapon_id="longbow", target_id="mon:far"),
        )
        return live

    live_a = run_async(_run(False))
    live_b = run_async(_run(True))

    rolled_a = next(e for e in events_of(live_a, AttackRolled) if e.target_id == "mon:far")
    rolled_b = next(e for e in events_of(live_b, AttackRolled) if e.target_id == "mon:far")

    assert "ranged_in_melee" in rolled_a.sources
    assert "ranged_in_melee" not in rolled_b.sources


# ── Task 2: Dodge "if you can see the attacker" ──────────────────────────


def test_dodge_disadvantage_dropped_when_dodger_cannot_see_attacker():
    """SRD 5.2 Dodge: "any attack roll made against you has Disadvantage if
    you can see the attacker". Same-seed A/B: foe dodges; hero attacks from a
    dark cell (foe has no darkvision) → no "dodge" source."""

    async def run(dark: bool):
        grid = GridScene(width=10, height=10, lighting={cell(0, 0): "dark"} if dark else {})
        start = await start_combat(
            session_id=f"c16b-dodge-{dark}",
            party=[_hero(initiative=1)],
            encounter=[_foe(initiative=20)],
            grid_scene=grid,
            rng_seed=1,
        )
        live = _get_live(start.handle)
        # foe (initiative 20) acts first: flag it as dodging directly
        # (mirrors tests/test_dodge_help_hide.py's ``c.dodging = True``
        # seam — no engine-sanctioned monster-dodge AI path exists) and
        # advance the turn pointer past it (test-only seam, same class as
        # the direct condition/dodging writes above) to hero's turn.
        _combatant(live, "mon:foe").dodging = True
        live.current_turn_index = 1
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(intent_type="attack", weapon_id="dagger", target_id="mon:foe"),
        )
        return _attacks(live, "char:hero")[0]

    lit = run_async(run(False))
    dark = run_async(run(True))
    assert "dodge" in lit.sources
    assert "dodge" not in dark.sources
    assert (
        "unseen" in dark.sources
    )  # foe can't see the hero → hero has advantage (pre-existing producer)


# ── Task 2: Opportunity Attacks "a creature that you can see" ────────────


def test_opportunity_attack_not_triggered_when_reactor_cannot_see_mover():
    """SRD 5.2: "when a creature that you can see leaves your reach". A
    Blinded reactor makes no opportunity attack and keeps its Reaction."""

    grid = GridScene(width=10, height=10)
    _handle, live = _start([_hero()], [_foe()], grid)
    _give_condition(live, "char:hero", "blinded")
    _fire_opportunity_attacks_on_step(
        live, mover_id="mon:foe", from_cell=cell(1, 0), to_cell=cell(2, 0)
    )
    assert _attacks(live, "char:hero") == []
    assert _combatant(live, "char:hero").reaction_available is True


def test_opportunity_attack_has_advantage_when_mover_cannot_see_reactor():
    """Unseen Attackers and Targets on the AoO roll: the
    "unseen" row on the AoO advantage list uses raw scene vision only (same
    as ``_target_visibility_maps``), NOT the ``_combatant_can_see`` composite,
    so it must fire from the reactor standing in a dark cell that the mover
    (no darkvision) genuinely cannot see into, not merely from the mover
    being Blinded. The reactor stands in the dark 0,0 and the mover in the
    lit 1,0, so the TRIGGER (reactor sees mover) still passes while the
    directional "unseen" row fires. The mover is ALSO given Blinded here
    (unrelated to scene vision) to keep the "condition:target" advantage row
    covered in the same scenario."""

    grid = GridScene(width=10, height=10, lighting={cell(0, 0): "dark"})
    _handle, live = _start([_hero()], [_foe()], grid)
    _give_condition(live, "mon:foe", "blinded")
    _fire_opportunity_attacks_on_step(
        live, mover_id="mon:foe", from_cell=cell(1, 0), to_cell=cell(2, 0)
    )
    rolled = _attacks(live, "char:hero")[0]
    assert "unseen" in rolled.sources
    assert "condition:target" in rolled.sources


def test_opportunity_attack_not_triggered_when_monster_reactor_cannot_see_mover():
    """SRD 5.2: "when a creature that you can see leaves your reach" — the
    monster-reactor / PC-mover mirror of the PC-reactor test above. A
    Blinded monster reactor makes no opportunity attack and keeps its
    Reaction."""

    grid = GridScene(width=10, height=10)
    _handle, live = _start([_hero(zone_id=cell(1, 0))], [_foe(zone_id=cell(2, 0))], grid)
    _give_condition(live, "mon:foe", "blinded")
    _fire_opportunity_attacks_on_step(
        live, mover_id="char:hero", from_cell=cell(1, 0), to_cell=cell(0, 0)
    )
    assert _attacks(live, "mon:foe") == []
    assert _combatant(live, "mon:foe").reaction_available is True


def test_opportunity_attack_has_advantage_when_pc_mover_cannot_see_monster_reactor():
    """Unseen Attackers and Targets on the monster-reactor AoO roll:
    mirrors the PC-reactor test above, so the "unseen" row must
    come from the reactor standing in a dark cell the mover (no darkvision)
    genuinely cannot see into, not merely from the mover being Blinded. The
    reactor stands in the dark 0,0 and the mover in the lit 1,0, so the
    TRIGGER (reactor sees mover) still passes while the directional "unseen"
    row fires. The mover is ALSO given Blinded here (unrelated to scene
    vision) to keep the "condition:target" advantage row covered in the same
    scenario."""

    grid = GridScene(width=10, height=10, lighting={cell(0, 0): "dark"})
    _handle, live = _start([_hero(zone_id=cell(1, 0))], [_foe(zone_id=cell(0, 0))], grid)
    _give_condition(live, "char:hero", "blinded")
    _fire_opportunity_attacks_on_step(
        live, mover_id="char:hero", from_cell=cell(1, 0), to_cell=cell(2, 0)
    )
    rolled = _attacks(live, "mon:foe")[0]
    assert "unseen" in rolled.sources
    assert "condition:target" in rolled.sources


# ── Task 3: Invisible carve-out end-to-end ───────────────────────────────


def test_attack_on_invisible_target_normal_when_attacker_has_blindsight():
    """Same-seed A/B: foe Invisible. Run A hero has no special sense →
    "condition:target" disadvantage. Run B hero has blindsight 30 → no
    condition:target source, advantage mode "normal"."""

    async def run(has_blindsight: bool):
        grid = GridScene(width=10, height=10)
        start = await start_combat(
            session_id=f"c16b-t3-target-invis-{has_blindsight}",
            party=[_hero()],
            encounter=[_foe()],
            grid_scene=grid,
            rng_seed=1,
        )
        live = _get_live(start.handle)
        _give_condition(live, "mon:foe", "invisible")
        if has_blindsight:
            _give_senses(live, "char:hero", blindsight=30)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(intent_type="attack", weapon_id="dagger", target_id="mon:foe"),
        )
        return _attacks(live, "char:hero")[0]

    no_sense = run_async(run(False))
    blindsight = run_async(run(True))

    assert "condition:target" in no_sense.sources
    assert no_sense.advantage == "disadvantage"
    assert "condition:target" not in blindsight.sources
    assert blindsight.advantage == "normal"


def test_invisible_attacker_loses_advantage_against_truesight_target():
    """Hero Invisible (e.g. after a successful Hide, or a bare condition);
    foe with truesight 30 → the hero's attack has NO "condition:attacker"
    advantage source."""

    async def run(foe_truesight: bool):
        grid = GridScene(width=10, height=10)
        start = await start_combat(
            session_id=f"c16b-t3-attacker-invis-{foe_truesight}",
            party=[_hero()],
            encounter=[_foe()],
            grid_scene=grid,
            rng_seed=1,
        )
        live = _get_live(start.handle)
        _give_condition(live, "char:hero", "invisible")
        if foe_truesight:
            _give_senses(live, "mon:foe", truesight=30)
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(intent_type="attack", weapon_id="dagger", target_id="mon:foe"),
        )
        return _attacks(live, "char:hero")[0]

    no_pierce = run_async(run(False))
    pierced = run_async(run(True))

    assert "condition:attacker" in no_pierce.sources
    assert no_pierce.advantage == "advantage"
    assert "condition:attacker" not in pierced.sources
    assert pierced.advantage == "normal"


def test_opportunity_attack_against_invisible_mover_seen_by_blindsight_is_normal():
    """AoO path threads the same booleans: reactor with blindsight vs an
    Invisible mover → no condition:target disadvantage on the AoO. Same-seed
    A/B: run A (no special sense) never triggers the AoO at all — the
    trigger gate (``_combatant_can_see``) itself requires a special sense to
    see an Invisible mover, SRD 5.2 "a creature that you can see". Run B
    (blindsight 30) triggers the AoO and pierces the SAME Invisible
    condition for the condition-derived disadvantage row, so
    "condition:target" is absent."""

    def run(has_blindsight: bool):
        grid = GridScene(width=10, height=10)
        _handle, live = _start([_hero()], [_foe()], grid, session=f"c16b-t3-aoo-{has_blindsight}")
        _give_condition(live, "mon:foe", "invisible")
        if has_blindsight:
            _give_senses(live, "char:hero", blindsight=30)
        _fire_opportunity_attacks_on_step(
            live, mover_id="mon:foe", from_cell=cell(1, 0), to_cell=cell(2, 0)
        )
        return _attacks(live, "char:hero")

    no_sense = run(False)
    blindsight = run(True)

    assert no_sense == []
    assert len(blindsight) == 1
    assert "condition:target" not in blindsight[0].sources


# ── Task 4: Hide line-of-sight gate ──────────────────────────────────────


def test_hide_behind_three_quarters_cover_still_allowed_with_adjacent_enemy():
    """Per-cell cover already breaks line of sight for every viewer —
    the approved C14-S02 shape stays legal."""
    grid = GridScene(width=10, height=10, cover_cells={cell(0, 0): "three_quarters"})
    handle, live = _start([_hero()], [_foe()], grid)
    _run(
        submit_player_intent(handle, actor_id="char:hero", intent=PlayerIntent(intent_type="hide"))
    )
    assert [e for e in events_of(live, CheckRolled) if e.skill == "stealth"]


def test_hide_in_darkness_is_allowed_and_rejected_when_enemy_has_darkvision():
    """SRD 5.2: "An area of darkness is Heavily Obscured." An enemy whose
    darkvision reaches the dark cell can see the hider → target_invalid, no
    d20 draw."""
    grid = GridScene(width=10, height=10, lighting={cell(0, 0): "dark"})
    handle, live = _start([_hero()], [_foe()], grid)
    _run(
        submit_player_intent(handle, actor_id="char:hero", intent=PlayerIntent(intent_type="hide"))
    )
    assert [e for e in events_of(live, CheckRolled) if e.skill == "stealth"]

    handle2, live2 = _start([_hero()], [_foe()], grid, session="c16b-dv")
    _give_senses(live2, "mon:foe", darkvision=60)
    before = live2.rng.getstate() if hasattr(live2.rng, "getstate") else None
    with pytest.raises(IntentRejectedError) as exc:
        _run(
            submit_player_intent(
                handle2, actor_id="char:hero", intent=PlayerIntent(intent_type="hide")
            )
        )
    assert exc.value.reason == "target_invalid"
    if before is not None:
        assert live2.rng.getstate() == before


def test_hide_in_heavy_obscurement_rejected_when_enemy_has_blindsight():
    grid = GridScene(width=10, height=10, obscurement_cells={cell(0, 0): "heavy"})
    handle, live = _start([_hero()], [_foe()], grid)
    _give_senses(live, "mon:foe", blindsight=30)
    with pytest.raises(IntentRejectedError) as exc:
        _run(
            submit_player_intent(
                handle, actor_id="char:hero", intent=PlayerIntent(intent_type="hide")
            )
        )
    assert exc.value.reason == "target_invalid"


def test_hide_ignores_incapacitated_and_dead_enemies_for_line_of_sight():
    grid = GridScene(width=10, height=10, obscurement_cells={cell(0, 0): "heavy"})
    handle, live = _start([_hero()], [_foe()], grid)
    _give_senses(live, "mon:foe", blindsight=30)
    _give_condition(live, "mon:foe", "incapacitated")
    _run(
        submit_player_intent(handle, actor_id="char:hero", intent=PlayerIntent(intent_type="hide"))
    )
    assert [e for e in events_of(live, CheckRolled) if e.skill == "stealth"]


def test_hide_behind_a_wall_needs_every_enemy_on_its_other_side():
    """SRD 5.2 Hide: "behind Three-Quarters Cover or Total Cover". A wall between
    the hider and every enemy is Total Cover; one enemy with a clear line ends it."""
    grid = GridScene(width=10, height=10, blocked_cells=[cell(1, row) for row in range(9)])
    far, near = _foe(zone_id=cell(5, 0)), _foe(entity_id="mon:near", zone_id=cell(0, 5))
    hide = PlayerIntent(intent_type="hide")

    handle, live = _start([_hero()], [far], grid)
    _run(submit_player_intent(handle, actor_id="char:hero", intent=hide))
    assert [e for e in events_of(live, CheckRolled) if e.skill == "stealth"]

    seen, _ = _start([_hero()], [far, near], grid, session="c16b-wall-seen")
    with pytest.raises(IntentRejectedError) as exc:
        _run(submit_player_intent(seen, actor_id="char:hero", intent=hide))
    assert exc.value.reason == "target_invalid"


# ── Task 5: Frightened line-of-sight gate + no-approach ──────────────────


def test_frightened_attack_disadvantage_dropped_when_source_out_of_sight():
    """Hero Frightened of a known, tracked mon:foe (source_entity_id
    matching its own entity id); foe stands in darkness, hero has no
    darkvision → no "condition:attacker" source. With a lit foe the source
    is present."""

    async def run(dark: bool):
        grid = GridScene(width=10, height=10, lighting={cell(1, 0): "dark"} if dark else {})
        start = await start_combat(
            session_id=f"c16b-frightened-attack-{dark}",
            party=[_hero()],
            encounter=[_foe(entity_id="mon:0123456789ab")],
            grid_scene=grid,
            rng_seed=1,
        )
        live = _get_live(start.handle)
        _give_condition(live, "char:hero", "frightened", source="mon:0123456789ab")
        await submit_player_intent(
            start.handle,
            actor_id="char:hero",
            intent=PlayerIntent(
                intent_type="attack", weapon_id="dagger", target_id="mon:0123456789ab"
            ),
        )
        return _attacks(live, "char:hero")[0]

    lit = run_async(run(False))
    dark = run_async(run(True))
    assert "condition:attacker" in lit.sources
    assert "condition:attacker" not in dark.sources


def test_frightened_attack_disadvantage_stays_when_source_unknown():
    """Unknown fear source (default ``implied:test``) ⇒ the penalty
    stays even though the hero can't see the (untracked-as-source) foe."""
    grid = GridScene(width=10, height=10, lighting={cell(1, 0): "dark"})
    start = _start([_hero()], [_foe()], grid)
    handle, live = start
    _give_condition(live, "char:hero", "frightened")  # default implied:test source
    _run(
        submit_player_intent(
            handle,
            actor_id="char:hero",
            intent=PlayerIntent(intent_type="attack", weapon_id="dagger", target_id="mon:foe"),
        )
    )
    rolled = _attacks(live, "char:hero")[0]
    assert "condition:attacker" in rolled.sources


def test_frightened_mover_cannot_approach_visible_source():
    """SRD 5.2 Frightened: "You can't willingly move closer to the source of
    fear." Hero at cell(0,0) frightened of a known, tracked foe at cell(5,0):
    move to cell(1,0) → MoveFailed(reason="frightened"), hero still at
    cell(0,0), movement budget untouched; move to cell(0,1) (same Chebyshev
    distance) → ActorMoved."""
    grid = GridScene(width=10, height=10)
    handle, live = _start(
        [_hero()],
        [_foe(entity_id="mon:0123456789ab", zone_id=cell(5, 0))],
        grid,
        session="c16b-frightened-move-closer",
    )
    _give_condition(live, "char:hero", "frightened", source="mon:0123456789ab")
    hero = _combatant(live, "char:hero")
    remaining_before = hero.movement_remaining
    _run(
        submit_player_intent(
            handle,
            actor_id="char:hero",
            intent=PlayerIntent(intent_type="move", target_zone_id=cell(1, 0)),
        )
    )
    failed = events_of(live, MoveFailed)
    assert failed
    assert failed[-1].reason == "frightened"
    assert live.actor_zone["char:hero"] == cell(0, 0)
    assert hero.movement_remaining == remaining_before
    assert not events_of(live, ActorMoved)

    _run(
        submit_player_intent(
            handle,
            actor_id="char:hero",
            intent=PlayerIntent(intent_type="move", target_zone_id=cell(0, 1)),
        )
    )
    moved = events_of(live, ActorMoved)
    assert moved
    assert live.actor_zone["char:hero"] == cell(0, 1)


def test_frightened_mover_cannot_approach_source_it_cannot_see():
    """Same as above but the foe stands in a dark cell: SRD 5.2's "You can't
    willingly move closer to the source of fear" has no line-of-sight clause,
    so the approach still fails."""
    grid = GridScene(width=10, height=10, lighting={cell(5, 0): "dark"})
    handle, live = _start(
        [_hero()],
        [_foe(entity_id="mon:0123456789ab", zone_id=cell(5, 0))],
        grid,
        session="c16b-frightened-move-closer-dark",
    )
    _give_condition(live, "char:hero", "frightened", source="mon:0123456789ab")
    _run(
        submit_player_intent(
            handle,
            actor_id="char:hero",
            intent=PlayerIntent(intent_type="move", target_zone_id=cell(1, 0)),
        )
    )
    assert [e.reason for e in events_of(live, MoveFailed)] == ["frightened"]
    assert not events_of(live, ActorMoved)
    assert live.actor_zone["char:hero"] == cell(0, 0)


# ── Task 6: direction-split source lists ─────────────────────────────────


def test_mutual_unseen_reports_one_token_per_direction():
    """Both in darkness, no darkvision: sources == ["unseen", "unseen"]
    (unchanged union), advantage_sources == ["unseen"], disadvantage_sources
    == ["unseen"], advantage == "normal"."""
    grid = GridScene(width=10, height=10, default_lighting="dark")
    handle, live = _start([_hero()], [_foe()], grid)
    _run(
        submit_player_intent(
            handle,
            actor_id="char:hero",
            intent=PlayerIntent(intent_type="attack", weapon_id="dagger", target_id="mon:foe"),
        )
    )
    rolled = _attacks(live, "char:hero")[0]
    assert rolled.advantage == "normal"
    assert rolled.sources.count("unseen") == 2
    assert rolled.advantage_sources == ["unseen"]
    assert rolled.disadvantage_sources == ["unseen"]


def test_opportunity_attack_populates_split_source_lists():
    """Mirror of ``test_opportunity_attack_has_advantage_when_mover_cannot_see_reactor``
    (Task 2 fixture): the reactor stands in a dark cell the mover (mon:foe,
    no darkvision) can't see into, so the reactor's AoO carries "unseen"
    (raw scene vision, not the Blinded condition); the
    mover stands in the lit 1,0, so the AoO TRIGGER still passes. The mover
    is ALSO Blinded (unrelated to scene vision) so "condition:target"
    (Blinded target) is covered too — both as ADVANTAGE sources only, no
    disadvantage applies."""
    grid = GridScene(width=10, height=10, lighting={cell(0, 0): "dark"})
    _handle, live = _start([_hero()], [_foe()], grid)
    _give_condition(live, "mon:foe", "blinded")
    _fire_opportunity_attacks_on_step(
        live, mover_id="mon:foe", from_cell=cell(1, 0), to_cell=cell(2, 0)
    )
    rolled = _attacks(live, "char:hero")[0]
    assert rolled.disadvantage_sources == []
    assert "unseen" in rolled.advantage_sources
    assert "condition:target" in rolled.advantage_sources


def test_truesight_does_not_pierce_the_blinded_condition():
    """SRD 5.2 Blinded: "You can't see". Truesight enhances vision ("your
    vision pierces through" Darkness and Invisibility); only Blindsight works
    "even if you have the Blinded condition"."""
    _handle, live = _start([_hero()], [_foe()], GridScene(width=10, height=10))
    _give_condition(live, "char:hero", "blinded")
    hero, foe = _combatant(live, "char:hero"), _combatant(live, "mon:foe")
    _give_senses(live, "char:hero", truesight=30)
    assert _combatant_can_see(live, hero, foe) is False
    _give_senses(live, "char:hero", truesight=30, blindsight=10)
    assert _combatant_can_see(live, hero, foe) is True


def test_pierces_invisibility_requires_blindsight_when_viewer_is_blinded():
    """M1 fix: ``_pierces_invisibility`` must gate Truesight on Blinded the
    same way ``_combatant_can_see`` does. SRD 5.2 Blinded: "You can't see".
    Truesight is enhanced vision ("your vision pierces through" Darkness and
    Invisibility), not an exemption from Blinded; only Blindsight works
    "even if you have the Blinded condition"."""
    _handle, live = _start([_hero()], [_foe()], GridScene(width=10, height=10))
    _give_condition(live, "char:hero", "blinded")
    hero, foe = _combatant(live, "char:hero"), _combatant(live, "mon:foe")
    _give_senses(live, "char:hero", truesight=30)
    assert _pierces_invisibility(live, hero, foe) is False
    _give_senses(live, "char:hero", truesight=30, blindsight=10)
    assert _pierces_invisibility(live, hero, foe) is True


def test_a_host_driven_foe_draws_no_opportunity_attack_from_its_own_side():
    """SRD 5.2 Opportunity Attacks: "when a creature that you can see leaves
    your reach". A foe moved through ``submit_player_intent`` can't leave its
    own reach, and its ally doesn't strike it on the way out. The foe walks
    from 0,0 toward the hero at 4,0 and leaves its ally's (0,1) reach on the
    way; it never stood in the hero's reach, so no one may strike it."""
    party = [_hero(zone_id=cell(4, 0), initiative=1)]
    foes = [
        _foe(zone_id=cell(0, 0), initiative=20, attack_bonus=5),
        _foe(entity_id="mon:ally", name="Ally", zone_id=cell(0, 1), initiative=10, attack_bonus=5),
    ]

    async def _inner():
        start = await start_combat(
            session_id="c16b-own-side",
            party=party,
            encounter=foes,
            grid_scene=GridScene(width=10, height=10),
            rng_seed=1,
        )
        await submit_player_intent(
            start.handle,
            actor_id="mon:foe",
            intent=PlayerIntent(intent_type="move", target_zone_id=cell(2, 0)),
        )
        return _get_live(start.handle)

    live = _run(_inner())
    assert [e for e in events_of(live, AttackRolled) if e.is_opportunity_attack] == []
    assert live.actor_zone["mon:foe"] == cell(2, 0)
