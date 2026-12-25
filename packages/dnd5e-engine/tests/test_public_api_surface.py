import importlib
import warnings

import dnd5e_engine

TOP_LEVEL = {
    "AbilityScores",
    "ActiveEffect",
    "ActiveEffectChange",
    "ActiveEffectDuration",
    "AdvantageSource",
    "AreaPreview",
    "BonusAttack",
    "BuildRefusedError",
    "CharacterBuildSpec",
    "CheckKind",
    "CheckResult",
    "CheckSpec",
    "CombatEvent",
    "CombatHandle",
    "CombatInstance",
    "CombatOutcome",
    "DeathRecord",
    "DerivedSheet",
    "EffectSource",
    "EncounterMemberSpec",
    "EndCombatResult",
    "GridScene",
    "HitDicePool",
    "IntentRejectedError",
    "IntentType",
    "KnockOutRecord",
    "LiveCombatView",
    "LootDrop",
    "PartyMemberSpec",
    "CastOption",
    "PlayerIntent",
    "ReactionOffer",
    "RecoveryPeriod",
    "RestOutcome",
    "RitualCast",
    "Adjudication",
    "StartCombatResult",
    "WallSegment",
    "advance_monster_turn",
    "adjudicate",
    "build_party_member",
    "can_use_mastery",
    "cast_options",
    "cell_id",
    "configure_lib_loader",
    "derive_multiclass_slots",
    "derive_pact_slots",
    "derive_sheet",
    "derive_spell_slots",
    "drain_pending_events",
    "end_combat",
    "freeze_combat",
    "get_actor_active_effects",
    "get_live",
    "later_activities",
    "make_build_spec",
    "narration_events",
    "open_bonus_attacks",
    "parse_cell",
    "preview_area",
    "recover_feature_uses",
    "recover_item_uses",
    "recover_slotless_casts",
    "release_combat",
    "resolve_check",
    "resolve_legendary_resistance",
    "resolve_long_rest",
    "resolve_ritual_cast",
    "resolve_short_rest",
    "resolved_feature_activities",
    "roll_dice_str",
    "start_combat",
    "submit_player_intent",
    "thaw_combat",
    "unread_changes",
}

PUBLIC_MODULES = [
    "dnd5e_engine.rules.conditions",
    "dnd5e_engine.rules.dice",
    "dnd5e_engine.rules.skills",
    "dnd5e_engine.events",
    "dnd5e_engine.death_saves",
    "dnd5e_engine.outcome",
    "dnd5e_engine.specs",
    "dnd5e_engine.spatial",
    "dnd5e_engine.lib_loader",
    "dnd5e_engine.check",
    "dnd5e_engine.rest",
    "dnd5e_engine.build_spec",
    "dnd5e_engine.build_party",
    "dnd5e_engine.results",
    "dnd5e_engine.types.combat",
    "dnd5e_engine.types.conditions",
    "dnd5e_engine.types.effects",
    "dnd5e_engine.testing",
]


def test_top_level_surface_is_exact():
    assert set(dnd5e_engine.__all__) == TOP_LEVEL


def test_event_classes_stay_out_of_the_top_level():
    """Hosts import event classes from ``dnd5e_engine.events``; the roster
    events and ``KnockedOut`` are not top-level names."""
    for name in ("CombatantJoined", "CombatantLeft", "KnockedOut"):
        assert name not in dnd5e_engine.__all__
        assert not hasattr(dnd5e_engine, name)


def test_every_public_module_declares_all():
    missing = [
        m for m in PUBLIC_MODULES if not getattr(importlib.import_module(m), "__all__", None)
    ]
    assert missing == [], f"modules without __all__: {missing}"


def test_all_names_are_importable():
    # Legacy (Gen 1) names resolve through a warning ``__getattr__`` in 0.4.x;
    # this test checks presence, not the deprecation contract.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        for m in PUBLIC_MODULES:
            mod = importlib.import_module(m)
            for name in mod.__all__:
                assert hasattr(mod, name), f"{m}.{name} missing"


# Removed in 0.7.0 with the zone graph; ``GridScene`` replaces them.
_ZONE_GRAPH_NAMES = {"SceneTopology", "ZoneEdge", "ZoneGraph"}


def test_no_public_module_exports_a_zone_graph_name():
    modules = ["dnd5e_engine", *PUBLIC_MODULES, "dnd5e_engine.orchestrator"]
    leaked = {
        m: sorted(set(importlib.import_module(m).__all__) & _ZONE_GRAPH_NAMES) for m in modules
    }
    assert {m: names for m, names in leaked.items() if names} == {}
    for m in modules:
        mod = importlib.import_module(m)
        for name in _ZONE_GRAPH_NAMES:
            assert not hasattr(mod, name), f"{m}.{name} still resolves"


def test_orchestrator_star_import_carries_what_start_combat_needs():
    """A host that star-imports ``dnd5e_engine.orchestrator`` gets the spec
    types a ``start_combat`` call takes, ``GridScene`` included."""
    import dnd5e_engine.orchestrator as orchestrator

    assert {"EncounterMemberSpec", "GridScene", "PartyMemberSpec", "start_combat"} <= set(
        orchestrator.__all__
    )
    namespace: dict[str, object] = {}
    exec("from dnd5e_engine.orchestrator import *", namespace)
    missing = [name for name in orchestrator.__all__ if name not in namespace]
    assert missing == [], f"star import did not bind: {missing}"


def test_every_combat_event_is_registered_and_exported() -> None:
    """A host imports event classes from ``dnd5e_engine.events``: every member of
    the closed ``CombatEvent`` union is in ``ALL_COMBAT_EVENT_TYPES`` and in the
    module's ``__all__``, so a new event can't ship half-registered."""
    import typing

    from dnd5e_engine import events

    union, _discriminator = typing.get_args(events.CombatEvent)
    members = set(typing.get_args(union))
    assert members == set(events.ALL_COMBAT_EVENT_TYPES)
    assert {cls.__name__ for cls in members} <= set(events.__all__)
