"""Class-feature activity conformance: every class at levels 1 to 3, built with
``build_party_member``, invokes each activity of each feature it has through
``use_feature`` once, in a fresh combat.

Each invocation either does what the SRD says (``Resolves``) or is refused
before anything is spent, with a ``CastFailed`` reason (``Refuses``). A known
gap (``Gap``) names its ``BACKLOG.md`` entry instead. An activity in none of
the three tables fails, so a new feature cannot spend a cost for nothing
unnoticed.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine import (
    CharacterBuildSpec,
    CombatHandle,
    CombatInstance,
    PlayerIntent,
    build_party_member,
)
from dnd5e_engine.events import (
    CastFailed,
    CheckRolled,
    ConditionApplied,
    ConditionRemoved,
    DashTaken,
    EffectApplied,
    HealingApplied,
    IntentSubmitted,
    SaveRolled,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import (
    FEATURE_USE_COUNTER_PREFIX,
    _emit,
    _get_live,
    _granted_feature_slugs,
    _LiveCombat,
    start_combat,
    submit_player_intent,
)
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec, GridScene, PartyMemberSpec

LOADER = BundledAssetLoader()
HERO = "char:hero"
FOE = "mon:foe"
LEVELS = (1, 2, 3)
BACKLOG = (Path(__file__).resolve().parents[3] / "BACKLOG.md").read_text()

Setup = Callable[[_LiveCombat], None]
Check = Callable[[_LiveCombat], None]


@dataclass(frozen=True)
class Resolves:
    """The SRD outcome: each of ``events`` follows the invocation, no
    ``CastFailed`` does, and ``check`` (if any) holds afterwards."""

    events: tuple[type, ...] = ()
    intent: dict[str, Any] = field(default_factory=dict)
    setup: Setup | None = None
    check: Check | None = None
    scene: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Refuses:
    """Refused before anything is spent: a ``CastFailed`` with ``reason``, no
    ``IntentSubmitted``, and the actor, its pools and the turn exactly as
    before."""

    reason: str
    intent: dict[str, Any] = field(default_factory=dict)
    setup: Setup | None = None
    scene: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Gap:
    """A known gap outside this table's contract; ``backlog`` is text of its
    ``BACKLOG.md`` entry."""

    backlog: str


def _counter(live: _LiveCombat, feature: str) -> int:
    counters = live.custom_counters_by_entity.get(HERO, {})
    return int(counters.get(f"{FEATURE_USE_COUNTER_PREFIX}{feature}", {}).get("spent", 0))


def _spend(feature: str, amount: int) -> Setup:
    def setup(live: _LiveCombat) -> None:
        counters = live.custom_counters_by_entity.setdefault(HERO, {})
        counters[f"{FEATURE_USE_COUNTER_PREFIX}{feature}"] = {"spent": amount}

    return setup


def _poison_hero(live: _LiveCombat) -> None:
    _emit(live, ConditionApplied(target_id=HERO, condition="poisoned"))


def _hero(live: _LiveCombat) -> Any:
    return next(c for c in live.initiative if c.entity_id == HERO)


def _check_all(*checks: Check) -> Check:
    def check(live: _LiveCombat) -> None:
        for each in checks:
            each(live)

    return check


def _slots(level: int, count: int) -> Check:
    def check(live: _LiveCombat) -> None:
        assert live.spell_slots_by_entity[HERO].get(level, 0) == count

    return check


def _spent(feature: str, amount: int) -> Check:
    def check(live: _LiveCombat) -> None:
        assert _counter(live, feature) == amount

    return check


def _took_bonus_action(live: _LiveCombat, action: str) -> None:
    """Cunning Action: "you can take one of the following actions as a Bonus
    Action: Dash, Disengage, or Hide" — the action's own intent ran."""
    assert any(isinstance(e, IntentSubmitted) and e.intent_type == action for e in live.event_log)
    if action == "disengage":
        assert _hero(live).disengaging_this_turn
        assert not _hero(live).bonus_action_available


SELF = {"target_id": HERO}
RIDES = Gap("Features that ride a hit or another activity")
REACTION = Gap("Reaction features are not an off-turn decision")
RAISES = Gap("feature activities raise `ValueError`")
ENCHANT = Gap("Enchantments other than Magic Weapon")
FOCUS = Gap("Monk's Focus features other than Flurry of Blows")
MARKER = Gap("Marker-only feature effects")

# (feature slug, activity id) -> the expected outcome. The comment is the
# activity's name in the dataset.
EXPECTED: dict[tuple[str, str], Resolves | Refuses | Gap] = {
    # Barbarian
    ("rage", "dnd5eactivity000"): Resolves((EffectApplied,)),  # Expend Rage
    ("frenzy", "myPBq8xozti108Mc"): RIDES,
    # Bard
    ("bardic-inspiration", "dnd5eactivity000"): Resolves((EffectApplied,)),  # Inspire
    ("cutting-words", "dnd5eactivity000"): REACTION,
    # Cleric
    ("channel-divinity-cleric", "UdbUwbvrWwgDuNy9"): Resolves(  # Divine Spark: Heal
        (HealingApplied,), intent=SELF, check=_spent("channel-divinity-cleric", 1)
    ),
    ("channel-divinity-cleric", "OY9UrTXvlRL0JUoI"): Resolves(  # Divine Spark: Save
        (SaveRolled,), check=_spent("channel-divinity-cleric", 1)
    ),
    ("channel-divinity-cleric", "aOptL5pMaj3WtR8S"): Resolves(  # Turn Undead
        (SaveRolled,), check=_spent("channel-divinity-cleric", 1)
    ),
    ("disciple-of-life", "Dm91WPfNiRty1bXv"): RAISES,
    ("preserve-life", "dnd5eactivity000"): RAISES,
    # Druid
    ("wild-shape", "FsDnynyqno8XNHgf"): Refuses("invalid_form"),  # no form named
    ("wild-companion", "dnd5eactivity000"): Refuses("unsupported_activity"),
    ("wild-companion", "jKEcwnfOpZdxX2JV"): Refuses("unsupported_activity"),
    ("lands-aid", "dnd5eactivity000"): Resolves((SaveRolled,)),
    ("lands-aid", "LI4RB1gsoHK0bS5n"): RIDES,
    # Fighter
    ("second-wind", "zumaUC11cpntqme1"): Resolves(
        (HealingApplied,), check=_spent("second-wind", 1)
    ),
    ("action-surge", "jtpVG47zPBUI0CZ5"): Resolves(
        check=lambda live: _hero(live).action_surge_used_this_turn
    ),
    ("tactical-mind", "VVEGPoQePVprCF9A"): Refuses("unsupported_activity"),
    # Monk
    ("martial-arts", "x7fKZy0kgRTMACTa"): ENCHANT,
    ("martial-arts", "uCIVkZurvxHYJ0h0"): ENCHANT,
    ("monks-focus", "2ghJTBhilLrFn9xT"): Resolves(  # Flurry of Blows
        check=lambda live: _hero(live).flurry_strikes_remaining == 2
    ),
    ("monks-focus", "EFzidO6yAapw8d60"): FOCUS,  # Patient Defense
    ("monks-focus", "7xj7b6e8tDznDSrE"): FOCUS,
    ("monks-focus", "0MuRZ0Ur95xQTKFq"): FOCUS,  # Step of the Wind
    ("uncanny-metabolism", "RfyAj9VDmzAJkTL3"): Resolves(
        (HealingApplied,),
        setup=_spend("monks-focus", 2),
        check=_check_all(_spent("monks-focus", 0), _spent("uncanny-metabolism", 1)),
    ),
    ("deflect-attacks", "rQwRKkuZ7WhnB7v7"): REACTION,
    ("deflect-attacks", "dJv36KHyIVsbD00p"): REACTION,
    ("open-hand-technique", "1jdSaWanuRrdkVs3"): RIDES,
    ("open-hand-technique", "XoaS0RtDCGAqrQsf"): RIDES,
    ("open-hand-technique", "5Qgc0K3TfuonkPIG"): RIDES,
    # Paladin
    ("lay-on-hands", "gXZh9aGHcywV9huC"): Resolves(
        (HealingApplied,), intent=SELF, check=_spent("lay-on-hands", 1)
    ),
    ("lay-on-hands", "K6UeXQwTyDHWvis8"): Resolves(  # Remove Poison
        (ConditionRemoved,),
        intent=SELF,
        setup=_poison_hero,
        check=_check_all(
            _spent("lay-on-hands", 5),
            lambda live: all(c.condition != "poisoned" for c in _hero(live).conditions),
        ),
    ),
    ("channel-divinity-paladin", "kjHydAAcspH9wVPI"): MARKER,
    ("sacred-weapon", "Ew70lNTD8dR3vREt"): ENCHANT,
    # Ranger
    ("favored-enemy", "18OW4UKZ5cSPPLhC"): Gap("Favored Enemy casts Hunter's Mark"),
    ("hunters-prey", "Ek6m8ZY5Df7Mp6DO"): RIDES,
    # Rogue
    ("sneak-attack", "a1T6nHaqmvbLpyJr"): RIDES,
    ("cunning-action", "NtS3iThuWWwm8O62"): Resolves(  # Dash
        (DashTaken,), check=lambda live: not _hero(live).bonus_action_available
    ),
    ("cunning-action", "AeCciDTvw3kS583a"): Resolves(  # Disengage
        check=lambda live: _took_bonus_action(live, "disengage")
    ),
    ("cunning-action", "NiI5qEhg9TepZxMh"): Resolves(  # Hide
        (CheckRolled,),
        scene={"cover_cells": {cell_id(0, 0): "three_quarters"}},
        check=lambda live: _took_bonus_action(live, "hide"),
    ),
    ("fast-hands", "G2QVu7o56FSQvuhy"): Gap("`search`/`study`/`influence`/`utilize`"),
    ("fast-hands", "g6OUYMMm32iPjgCB"): Gap("`search`/`study`/`influence`/`utilize`"),
    ("fast-hands", "5pHgM0ZQStN6rIGE"): Gap("`search`/`study`/`influence`/`utilize`"),
    ("steady-aim", "VGVYnecMRcu0f5Sq"): Refuses("unsupported_activity"),
    # Sorcerer
    ("innate-sorcery", "mh49lCJGuCDeiyB8"): MARKER,
    ("font-of-magic", "rYDgagyWjp6f3jtO"): Resolves(  # Regain Spell Slot
        intent={"slot_level": 1},
        check=_check_all(_spent("font-of-magic", 2), _slots(1, 4)),
    ),
    ("font-of-magic", "qAphJay1yKd7VWxH"): Resolves(  # Regain Sorcery Points
        intent={"slot_level": 1},
        setup=_spend("font-of-magic", 2),
        check=_check_all(_spent("font-of-magic", 1), _slots(1, 2)),
    ),
    # Warlock
    ("magical-cunning", "EK3yOTVml5LbmpmQ"): Refuses("not_in_combat"),
    ("dark-ones-blessing", "p3YSnjGDlLIbiLpC"): RAISES,
    # Wizard
    ("arcane-recovery", "eSo3M84A3t6rwozM"): Refuses("not_in_combat"),
}


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(LOADER)
    yield
    set_lib_loader_for_tests(None)


def _subclass_of(class_slug: str) -> str:
    root = Path(__file__).resolve().parents[2] / "dnd5e-srd-data/src/dnd5e_srd_data/canonical"
    for slug in sorted(p.stem for p in (root / "subclasses").glob("*.json")):
        subclass = LOADER.get_subclass(slug)
        if subclass is not None and subclass.class_identifier == class_slug:
            return slug
    raise AssertionError(f"no subclass for {class_slug}")


def _member(class_slug: str, level: int) -> PartyMemberSpec:
    spec = CharacterBuildSpec(
        species_slug="human",
        class_slug=class_slug,
        level=level,
        subclass_slug=_subclass_of(class_slug) if level >= 3 else None,
    )
    instance = CombatInstance(
        entity_id=HERO, name="Hero", zone_id=cell_id(0, 0), initiative=20, hp_current=5
    )
    return build_party_member(spec, instance, loader=LOADER)


def _foe() -> EncounterMemberSpec:
    return EncounterMemberSpec(
        entity_id=FOE,
        entity_type="Monster",
        name="Foe",
        initiative=1,
        hp_current=500,
        hp_max=500,
        ac=1,
        zone_id=cell_id(1, 0),
    )


def _start(member: PartyMemberSpec, scene: dict[str, Any]) -> tuple[CombatHandle, _LiveCombat]:
    result = asyncio.run(
        start_combat(
            session_id="conformance",
            party=[member],
            encounter=[_foe()],
            grid_scene=GridScene(width=10, height=10, **scene),
            rng_seed=1,
        )
    )
    return result.handle, _get_live(result.handle)


def _cases() -> Iterator[Any]:
    """Each (class, level, feature, activity), at the lowest level the class
    has the feature."""
    seen: set[str] = set()
    for class_path in sorted(
        (Path(__file__).resolve().parents[2] / "dnd5e-srd-data/src/dnd5e_srd_data/canonical")
        .joinpath("classes")
        .glob("*.json")
    ):
        class_slug = class_path.stem
        for level in LEVELS:
            _, live = _start(_member(class_slug, level), {})
            for feature_slug in sorted(_granted_feature_slugs(_hero(live)) - seen):
                seen.add(feature_slug)
                feature = LOADER.get_feature(feature_slug)
                for activity in feature.activities if feature is not None else []:
                    yield pytest.param(
                        class_slug,
                        level,
                        feature_slug,
                        activity.id,
                        id=f"{class_slug}{level}-{feature_slug}-{activity.name or activity.id}",
                    )


def _state(live: _LiveCombat) -> Any:
    """Everything a refused invocation must leave untouched."""
    return (
        _hero(live).model_dump(),
        copy.deepcopy(live.custom_counters_by_entity.get(HERO, {})),
        dict(live.spell_slots_by_entity.get(HERO, {})),
        dict(live.pact_slots_by_entity.get(HERO, {})),
        live.current_turn_index,
        live.round_number,
    )


@pytest.mark.parametrize(("class_slug", "level", "feature_slug", "activity_id"), list(_cases()))
def test_feature_activity_resolves_or_refuses_before_spending(
    class_slug: str, level: int, feature_slug: str, activity_id: str
) -> None:
    expected = EXPECTED.get((feature_slug, activity_id))
    assert expected is not None, (
        f"unclassified feature activity {feature_slug}/{activity_id}: add it to EXPECTED"
    )
    if isinstance(expected, Gap):
        assert expected.backlog in BACKLOG
        return
    handle, live = _start(_member(class_slug, level), expected.scene)
    if expected.setup is not None:
        expected.setup(live)
    before = _state(live)
    mark = len(live.event_log)
    intent = PlayerIntent(
        intent_type="use_feature",
        feature_id=feature_slug,
        activity_id=activity_id,
        **({"target_id": FOE} | expected.intent),
    )
    asyncio.run(submit_player_intent(handle, actor_id=HERO, intent=intent))
    new = live.event_log[mark:]
    failures = [e for e in new if isinstance(e, CastFailed)]
    if isinstance(expected, Refuses):
        assert [f.reason for f in failures] == [expected.reason]
        assert not any(isinstance(e, IntentSubmitted) for e in new)
        assert _state(live) == before
        return
    assert failures == []
    for kind in expected.events:
        assert any(isinstance(e, kind) for e in new), f"no {kind.__name__} in {new}"
    if expected.check is not None:
        expected.check(live)


def _refusal(feature_id: str, class_slug: str = "fighter", **intent: Any) -> list[str]:
    handle, live = _start(_member(class_slug, 2), {})
    before = _state(live)
    mark = len(live.event_log)
    asyncio.run(
        submit_player_intent(
            handle,
            actor_id=HERO,
            intent=PlayerIntent(intent_type="use_feature", feature_id=feature_id, **intent),
        )
    )
    assert _state(live) == before
    return [e.reason for e in live.event_log[mark:] if isinstance(e, CastFailed)]


def test_a_feature_out_of_the_repertoire_is_refused_with_a_reason() -> None:
    assert _refusal("rage") == ["feature_not_granted"]


def test_a_feature_absent_from_the_data_is_refused_with_a_reason() -> None:
    assert _refusal("no-such-feature") == ["feature_not_granted"]


def test_a_feature_with_no_activity_is_refused_with_a_reason() -> None:
    assert _refusal("fighting-style") == ["no_feature_activity"]


def test_a_multi_activity_feature_with_none_named_is_refused_with_a_reason() -> None:
    assert _refusal("lay-on-hands", "paladin") == ["activity_not_selected"]
    assert _refusal("lay-on-hands", "paladin", activity_id="nope") == ["activity_not_selected"]


@pytest.mark.parametrize(
    ("class_slug", "level", "feature_slug", "activity_id", "ability"),
    [
        ("cleric", 2, "channel-divinity-cleric", "OY9UrTXvlRL0JUoI", "wisdom"),
        ("cleric", 2, "channel-divinity-cleric", "aOptL5pMaj3WtR8S", "wisdom"),
        ("cleric", 5, "sear-undead", "fW3U8L8Ca9a6O9Wx", "wisdom"),
        ("druid", 3, "lands-aid", "dnd5eactivity000", "wisdom"),
        ("paladin", 9, "abjure-foes", "coLSoQzZ6lGbXtIw", "charisma"),
    ],
)
def test_a_feature_save_uses_its_class_spell_save_dc(
    class_slug: str, level: int, feature_slug: str, activity_id: str, ability: str
) -> None:
    """SRD 5.2 Channel Divinity: "If a Channel Divinity effect requires a saving
    throw, the DC equals the spell save DC from this class's Spellcasting
    feature"; Land's Aid saves "against your spell save DC". Spell save DC = 8 +
    the spellcasting ability modifier + Proficiency Bonus."""
    member = _member(class_slug, level)
    handle, live = _start(member, {})
    mark = len(live.event_log)
    asyncio.run(
        submit_player_intent(
            handle,
            actor_id=HERO,
            intent=PlayerIntent(
                intent_type="use_feature",
                feature_id=feature_slug,
                activity_id=activity_id,
                target_id=FOE,
            ),
        )
    )
    expected = 8 + (getattr(member, ability) - 10) // 2 + 2 + (level - 1) // 4
    assert [e.dc for e in live.event_log[mark:] if isinstance(e, SaveRolled)] == [expected]


def _sorcerer(level: int, *, points_spent: int = 0) -> tuple[CombatHandle, _LiveCombat]:
    handle, live = _start(_member("sorcerer", level), {})
    _spend("font-of-magic", points_spent)(live)
    return handle, live


def _font(handle: CombatHandle, activity_id: str, slot_level: int | None) -> None:
    asyncio.run(
        submit_player_intent(
            handle,
            actor_id=HERO,
            intent=PlayerIntent(
                intent_type="use_feature",
                feature_id="font-of-magic",
                activity_id=activity_id,
                slot_level=slot_level,
            ),
        )
    )


CREATE_SLOT = "rYDgagyWjp6f3jtO"
CONVERT_SLOT = "qAphJay1yKd7VWxH"


@pytest.mark.parametrize(
    ("level", "slot_level", "spent", "reason"),
    [
        (2, None, 0, "invalid_slot_level"),
        (2, 2, 0, "invalid_slot_level"),  # "Min. Sorcerer Level" 3
        (6, 4, 0, "invalid_slot_level"),  # 6 points, but level 4 needs Sorcerer 7
        (2, 6, 0, "invalid_slot_level"),  # "no higher than level 5"
        (2, 1, 1, "no_uses_remaining"),  # a level 1 slot costs 2 of the 1 left
    ],
)
def test_font_of_magic_refuses_a_slot_the_table_does_not_allow(
    level: int, slot_level: int | None, spent: int, reason: str
) -> None:
    """SRD 5.2 Font of Magic, Creating Spell Slots: "The Creating Spell Slots
    table shows the cost of creating a spell slot of a given level, and it lists
    the minimum Sorcerer level you must be to create a slot. You can create a
    spell slot no higher than level 5." """
    handle, live = _sorcerer(level, points_spent=spent)
    before = _state(live)
    _font(handle, CREATE_SLOT, slot_level)
    assert [e.reason for e in live.event_log if isinstance(e, CastFailed)] == [reason]
    assert _state(live) == before


def test_font_of_magic_creates_a_slot_with_a_bonus_action() -> None:
    """Sorcerer 3 (3 points): a level 2 slot costs 3. "As a Bonus Action, you
    can transform unexpended Sorcery Points into one spell slot." """
    handle, live = _sorcerer(3)
    slots = dict(live.spell_slots_by_entity[HERO])
    _font(handle, CREATE_SLOT, 2)
    assert live.spell_slots_by_entity[HERO][2] == slots.get(2, 0) + 1
    assert _counter(live, "font-of-magic") == 3
    assert not _hero(live).bonus_action_available
    assert _hero(live).action_available


def test_font_of_magic_converts_a_slot_without_an_action() -> None:
    """ "You can expend a spell slot to gain a number of Sorcery Points equal to
    the slot's level (no action required)" — and "You can't have more Sorcery
    Points than the number shown in the table": a level 2 slot regains 2 of the
    3 expended; a level 1 slot then regains the last one."""
    handle, live = _sorcerer(3, points_spent=3)
    _font(handle, CONVERT_SLOT, 2)
    assert _counter(live, "font-of-magic") == 1
    _font(handle, CONVERT_SLOT, 1)
    assert _counter(live, "font-of-magic") == 0
    hero = _hero(live)
    assert (hero.action_available, hero.bonus_action_available) == (True, True)
    assert live.spell_slots_by_entity[HERO] == {1: 3, 2: 1}


@pytest.mark.parametrize(
    ("slot_level", "spent", "reason"),
    [(None, 1, "no_slot"), (3, 1, "no_slot"), (1, 0, "nothing_to_regain")],
)
def test_font_of_magic_refuses_a_conversion_that_buys_nothing(
    slot_level: int | None, spent: int, reason: str
) -> None:
    handle, live = _sorcerer(3, points_spent=spent)
    before = _state(live)
    _font(handle, CONVERT_SLOT, slot_level)
    assert [e.reason for e in live.event_log if isinstance(e, CastFailed)] == [reason]
    assert _state(live) == before
