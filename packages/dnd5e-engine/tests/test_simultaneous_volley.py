"""Magic Missile's darts strike at once, and the event stream says so.

SRD 5.2 Magic Missile: "The darts all strike simultaneously, and you can direct
them to hit one creature or several."

Every dart's damage is reported first; what reaching 0 Hit Points caused follows,
one creature after the other in the order they were first hit. Only that order
differs from darts resolved one by one: ``_both_ways`` plays each fight with the
volley and without it and compares everything else.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine import orchestrator
from dnd5e_engine.events import (
    CombatantLeft,
    CombatEvent,
    ConcentrationCheck,
    ConcentrationDropped,
    ConditionApplied,
    DamageApplied,
    Death,
    EffectExpired,
    TurnPhase,
    Unconscious,
)
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.types.effects import ActiveEffect
from tests.c21_support import act, anchor_effect, combatant, foe, pc, roster, seat_summon, start

_WIZ = "char:wiz"
_CLERIC = "char:cleric"
_A = "mon:a"
_B = "mon:b"


def _wizard(**fields: Any):
    return pc(
        _WIZ,
        class_slug="wizard",
        character_level=5,
        intelligence=18,
        spells_known=["magic-missile"],
        spell_slots={1: 1, 3: 1},
        **fields,
    )


def _cleric(**fields: Any):
    return pc(_CLERIC, initiative=10, zone_id=cell_id(3, 0), **fields)


def _foes(a_hp: int = 1, b_hp: int = 500):
    return [
        foe(entity_id=_A, zone_id=cell_id(5, 0), hp_current=a_hp, hp_max=20, initiative=3),
        foe(entity_id=_B, zone_id=cell_id(5, 2), hp_current=b_hp, hp_max=500, initiative=2),
    ]


def _volley(live: _LiveCombat) -> list[CombatEvent]:
    """The events of the volley: from its first damage to the turn's end."""
    log = live.event_log
    first = next(i for i, e in enumerate(log) if isinstance(e, DamageApplied))
    last = next(i for i, e in enumerate(log) if i > first and isinstance(e, TurnPhase))
    return log[first:last]


def _shape(volley: list[CombatEvent]) -> list[tuple[type, str]]:
    return [(type(e), e.entity_id if isinstance(e, CombatantLeft) else e.target_id) for e in volley]


def _state(live: _LiveCombat) -> dict[str, Any]:
    """Everything a volley may change, but the order of its events."""
    return {
        "events": Counter(e.model_dump_json() for e in live.event_log),
        "queued": live.event_queue.qsize(),
        "rng": live.rng.getstate(),
        "initiative": [c.model_dump() for c in live.initiative],
        "deaths": live.deaths_recorded,
        "dead": live.dead_ids,
        "effects": live.active_effects,
        "concentration": live.concentration_chain,
    }


@pytest.fixture
def both_ways(monkeypatch: pytest.MonkeyPatch) -> Callable[..., _LiveCombat]:
    """Plays a fight as a volley, checks that it differs from darts resolved one
    by one in the order of its events alone, and returns the volley's combat."""

    def play(fight: Callable[[], _LiveCombat]) -> _LiveCombat:
        live = fight()
        assert live.volley is None
        with monkeypatch.context() as one_by_one:
            one_by_one.setattr(orchestrator, "_strikes_simultaneously", lambda *_: False)
            assert _state(fight()) == _state(live)
        return live

    return play


def _cast(live_handle: Any, targets: list[str], **intent: Any) -> None:
    act(
        live_handle,
        _WIZ,
        intent_type="cast_spell",
        spell_id="magic-missile",
        target_ids=targets,
        **({"slot_level": 1} | intent),
    )


def test_the_bundled_text_makes_the_darts_simultaneous() -> None:
    spell = BundledAssetLoader().get_spell("magic-missile")
    assert spell is not None
    assert "The darts all strike simultaneously" in spell.description


@pytest.mark.parametrize("targets", [[_A, _B, _A], [_A, _A, _B]])
def test_a_volley_split_in_two_reports_the_death_after_the_last_dart(
    both_ways: Callable[..., _LiveCombat], targets: list[str]
) -> None:
    """Three darts over two creatures; the first drops its target."""

    def fight() -> _LiveCombat:
        handle, live = start([_wizard()], seed=3, encounter=_foes())
        _cast(handle, targets)
        return live

    live = both_ways(fight)
    assert _shape(_volley(live)) == [*((DamageApplied, t) for t in targets), (Death, _A)]
    assert live.dead_ids == {_A}
    assert not combatant(live, _A).is_alive


def test_deaths_follow_in_the_order_the_creatures_were_first_hit(
    both_ways: Callable[..., _LiveCombat],
) -> None:
    """``mon:b`` is hit first but drops last: its one death still comes first."""

    def fight() -> _LiveCombat:
        handle, live = start([_wizard()], seed=3, encounter=_foes(a_hp=1, b_hp=6))
        _cast(handle, [_B, _A, _B, _B, _B], slot_level=3)
        return live

    live = both_ways(fight)
    first_dart = _volley(live)[0]
    assert isinstance(first_dart, DamageApplied)
    assert first_dart.amount < 6
    assert _shape(_volley(live))[5:] == [(Death, _B), (Death, _A)]


def test_an_items_volley_is_reported_the_same_way(
    both_ways: Callable[..., _LiveCombat],
) -> None:
    def fight() -> _LiveCombat:
        handle, live = start([pc(_WIZ)], seed=3, encounter=_foes())
        act(
            handle,
            _WIZ,
            intent_type="use_item",
            item_id="wand-of-magic-missiles",
            target_ids=[_A, _B, _A],
        )
        return live

    assert _shape(_volley(both_ways(fight))) == [
        (DamageApplied, _A),
        (DamageApplied, _B),
        (DamageApplied, _A),
        (Death, _A),
    ]


def test_a_character_falls_unconscious_once_after_the_last_dart(
    both_ways: Callable[..., _LiveCombat],
) -> None:
    """The two darts that hit it at 0 Hit Points still cost it one death save
    failure each. SRD 5.2: "If you take any damage while you have 0 Hit Points,
    you suffer a Death Saving Throw failure." """

    def fight() -> _LiveCombat:
        handle, live = start([_wizard(), _cleric(hp_current=1)], seed=3, encounter=_foes())
        _cast(handle, [_CLERIC] * 3)
        return live

    live = both_ways(fight)
    assert _shape(_volley(live)) == [
        *[(DamageApplied, _CLERIC)] * 3,
        (Unconscious, _CLERIC),
        (ConditionApplied, _CLERIC),
    ]
    assert combatant(live, _CLERIC).is_alive
    assert (combatant(live, _CLERIC).death_saves or {})["failures"] == 2


def test_a_third_failure_inside_the_volley_kills_after_the_last_dart(
    both_ways: Callable[..., _LiveCombat],
) -> None:
    def fight() -> _LiveCombat:
        handle, live = start([_wizard(), _cleric(hp_current=1)], seed=3, encounter=_foes())
        _cast(handle, [_CLERIC, _CLERIC, _CLERIC, _CLERIC, _B], slot_level=3)
        return live

    live = both_ways(fight)
    assert _shape(_volley(live))[5:] == [
        (Unconscious, _CLERIC),
        (ConditionApplied, _CLERIC),
        (Death, _CLERIC),
    ]
    assert [(d.target_id, d.reason, d.killer_id) for d in live.deaths_recorded] == [
        (_CLERIC, "death_saves", _WIZ)
    ]


@pytest.mark.parametrize("seed", range(1, 9))
def test_a_volley_costs_a_concentrating_creature_the_same_checks(
    both_ways: Callable[..., _LiveCombat], seed: int
) -> None:
    """One check for each dart that lands while it concentrates, none after it
    drops, whichever way the checks go."""

    def fight() -> _LiveCombat:
        bless = ActiveEffect(
            id="effect:bless",
            name="Blessed",
            origin=f"cast:bless:{_CLERIC}",
            target_id=_CLERIC,
            flags={"concentration": True},
        )
        handle, live = start(
            [_wizard(), _cleric(hp_current=6)],
            seed=seed,
            encounter=_foes(),
            active_effects=[bless],
        )
        live.concentration_chain[_CLERIC] = [(_CLERIC, bless.id, bless.origin)]
        _cast(handle, [_CLERIC] * 3)
        return live

    volley = _volley(both_ways(fight))
    checks = [e for e in volley if isinstance(e, ConcentrationCheck)]
    assert checks
    assert len([e for e in volley if isinstance(e, ConcentrationDropped)]) == 1
    last_dart = max(i for i, e in enumerate(volley) if isinstance(e, DamageApplied))
    assert all(i > last_dart for i, e in enumerate(volley) if isinstance(e, Unconscious))
    if all(c.succeeded for c in checks):
        # Dropping to 0 Hit Points ended it, so it ends after the last dart too.
        ends = [
            i for i, e in enumerate(volley) if isinstance(e, ConcentrationDropped | EffectExpired)
        ]
        assert min(ends) > last_dart


def test_a_summon_leaves_after_the_last_dart(both_ways: Callable[..., _LiveCombat]) -> None:
    """SRD 5.2 Summon Dragon: "The creature disappears when it drops to 0 Hit
    Points". The later dart at it is reported, and changes nothing."""
    spirit = f"summon:{_WIZ}:draconic-spirit:1"

    def fight() -> _LiveCombat:
        handle, live = start(
            [_wizard()], seed=3, encounter=_foes(), active_effects=[anchor_effect(_WIZ)]
        )
        assert seat_summon(live, _WIZ, zone_id=cell_id(3, 0), hp=1) == spirit
        live.tracked_hp[spirit] = 1
        _cast(handle, [spirit, _B, spirit])
        return live

    live = both_ways(fight)
    assert _shape(_volley(live)) == [
        (DamageApplied, spirit),
        (DamageApplied, _B),
        (DamageApplied, spirit),
        (CombatantLeft, spirit),
    ]
    assert spirit not in roster(live)


def test_an_area_is_not_a_volley() -> None:
    """Only a volley waits: a creature an area kills is reported where it
    always was, before the next creature's damage."""
    handle, live = start(
        [pc(_WIZ, attuned_items=("wand-of-fireballs",))], seed=3, encounter=_foes(b_hp=500)
    )
    act(handle, _WIZ, intent_type="use_item", item_id="wand-of-fireballs", target_id=_A)
    kinds = [s for s in _shape(_volley(live)) if s[0] in (DamageApplied, Death)]
    assert kinds == [(DamageApplied, _A), (Death, _A), (DamageApplied, _B)]
