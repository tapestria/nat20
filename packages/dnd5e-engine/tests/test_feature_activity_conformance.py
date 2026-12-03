"""Class-feature activity conformance: every class and subclass at levels 1 to
20, and every species, built with ``build_party_member``, invokes each activity
of each feature it has through ``use_feature`` once, in a fresh combat.

Each invocation either does what the SRD 5.2 text says, checked against SRD
values (``Resolves``), or is refused before anything is spent, with a
``CastFailed`` reason (``Refuses``). Every refused activity names the
``BACKLOG.md`` entry that records why. An activity in neither table fails, so a
new feature cannot spend a cost for nothing unnoticed, and the engine's own
list of resolved activities must match this table's.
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
from dnd5e_engine.build_spec import AbilityScores
from dnd5e_engine.events import (
    CastFailed,
    CheckRolled,
    ConditionApplied,
    ConditionRemoved,
    DamageApplied,
    DashTaken,
    HealingApplied,
    IntentSubmitted,
    SaveRolled,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import (
    _RESOLVED_FEATURE_ACTIVITIES,
    FEATURE_USE_COUNTER_PREFIX,
    _emit,
    _get_live,
    _granted_feature_slugs,
    _live_effect,
    _LiveCombat,
    start_combat,
    submit_player_intent,
)
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec, GridScene, PartyMemberSpec

LOADER = BundledAssetLoader()
HERO = "char:hero"
FOE = "mon:foe"
LEVELS = range(1, 21)
CANONICAL = Path(__file__).resolve().parents[2] / "dnd5e-srd-data/src/dnd5e_srd_data/canonical"
BACKLOG = (Path(__file__).resolve().parents[3] / "BACKLOG.md").read_text()
# Every modifier differs, so a value read from the wrong ability shows:
# STR -1, DEX +1, CON +2, INT +0, WIS +3, CHA +1 (CHA 12 gives +1 too, so 13).
SCORES = AbilityScores(
    strength=8, dexterity=12, constitution=14, intelligence=10, wisdom=16, charisma=13
)

Setup = Callable[[_LiveCombat], None]
Check = Callable[[_LiveCombat], None]


@dataclass(frozen=True)
class Resolves:
    """The SRD outcome: each of ``events`` follows the invocation, no
    ``CastFailed`` does, and ``check`` holds afterwards."""

    events: tuple[type, ...] = ()
    intent: dict[str, Any] = field(default_factory=dict)
    setup: Setup | None = None
    check: Check | None = None
    scene: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Refuses:
    """Refused before anything is spent: one ``CastFailed`` with ``reason``, no
    ``IntentSubmitted``, and the actor, its pools, slots and the turn exactly
    as before. ``backlog`` is text of the ``BACKLOG.md`` entry that says why."""

    reason: str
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


def _all(*checks: Callable[[_LiveCombat], Any]) -> Check:
    """Every check holds: an assert-based check returns ``None``, a predicate
    must return a truthy value."""

    def check(live: _LiveCombat) -> None:
        for each in checks:
            result = each(live)
            assert result is None or result, f"check failed: {each}"

    return check


def _slots(level: int, count: int) -> Check:
    def check(live: _LiveCombat) -> None:
        assert live.spell_slots_by_entity[HERO].get(level, 0) == count

    return check


def _spent(feature: str, amount: int) -> Check:
    def check(live: _LiveCombat) -> None:
        assert _counter(live, feature) == amount

    return check


def _paid(budget: str) -> Check:
    """Only ``budget`` (``action``, ``bonus_action`` or ``none``) was spent."""

    def check(live: _LiveCombat) -> None:
        hero = _hero(live)
        if budget == "action":
            # An Action ends the turn: the hero is no longer the one acting.
            assert live.current_actor_id != HERO
            return
        assert live.current_actor_id == HERO
        assert hero.action_available
        assert hero.bonus_action_available is (budget != "bonus_action")

    return check


def _healed(low: int, high: int) -> Check:
    """One heal, on the hero, of ``low`` to ``high`` Hit Points rolled."""

    def check(live: _LiveCombat) -> None:
        [heal] = [e for e in live.event_log if isinstance(e, HealingApplied)]
        assert heal.target_id == HERO
        assert low <= heal.amount <= high

    return check


def _saved(dc: int, damage_high: int) -> Check:
    """The foe saved against ``dc`` and took at most ``damage_high``."""

    def check(live: _LiveCombat) -> None:
        [save] = [e for e in live.event_log if isinstance(e, SaveRolled)]
        assert (save.target_id, save.dc) == (FOE, dc)
        damage = [e for e in live.event_log if isinstance(e, DamageApplied)]
        assert [e.target_id for e in damage] == [FOE]
        assert 0 <= damage[0].amount <= damage_high

    return check


def _took_action(action: str, budget: str) -> Check:
    """Cunning Action: "you can take one of the following actions as a Bonus
    Action: Dash, Disengage, or Hide" — the action's own intent ran."""

    def check(live: _LiveCombat) -> None:
        assert any(
            isinstance(e, IntentSubmitted) and e.intent_type == action for e in live.event_log
        )
        _paid(budget)(live)

    return check


SELF = {"target_id": HERO}

# Refusal groups: the BACKLOG.md entry each one names.
RIDES = Refuses("unsupported_activity", "Features that ride a hit, a spell or another activity")
TRIGGER = Refuses("unsupported_activity", "Reaction and triggered features have no trigger")
REGAIN = Refuses("unsupported_activity", "Activities that regain or convert a resource")
FOCUS = Refuses("unsupported_activity", "Monk's Focus features other than Flurry of Blows")
ENCHANT = Refuses("unsupported_activity", "Enchantments other than Magic Weapon")
SPELL = Refuses("unsupported_activity", "Features that cast a spell")
POOL = Refuses("unsupported_activity", "Feature options that spend another feature's use")
EFFECT = Refuses("unsupported_activity", "Feature effects the engine does not apply")
OUT = Refuses("not_in_combat", "Activities that take a minute or a rest")

# (feature slug, activity id) -> the expected outcome. The comment is the
# activity's name in the dataset. The hero has the SCORES above and 5 Hit
# Points; the foe is 5 feet away.
EXPECTED: dict[tuple[str, str], Resolves | Refuses] = {
    # SRD 5.2 Rage: "You can imbue yourself with a primal power called Rage"
    # as a Bonus Action; the foe named is not the one raging.
    ("rage", "dnd5eactivity000"): Resolves(
        check=_all(
            lambda live: live.active_effects.get(HERO),
            lambda live: not live.active_effects.get(FOE),
            _paid("bonus_action"),
            _spent("rage", 1),
        )
    ),
    # Second Wind: "As a Bonus Action, you can use it to regain Hit Points equal
    # to 1d10 plus your Fighter level" — the hero, whatever target it names.
    ("second-wind", "zumaUC11cpntqme1"): Resolves(
        check=_all(_healed(2, 11), _paid("bonus_action"), _spent("second-wind", 1))
    ),
    # Action Surge: "you can take one additional action".
    ("action-surge", "jtpVG47zPBUI0CZ5"): Resolves(
        check=_all(
            lambda live: _hero(live).extra_actions_remaining == 1,
            _paid("none"),
            _spent("action-surge", 1),
        )
    ),
    # Bardic Inspiration: "As a Bonus Action, you can inspire another creature
    # within 60 feet of yourself".
    ("bardic-inspiration", "dnd5eactivity000"): Resolves(
        check=_all(
            lambda live: _live_effect(live, FOE, "effect:inspired") is not None,
            _paid("bonus_action"),
            _spent("bardic-inspiration", 1),
        )
    ),
    # Divine Spark: "Roll 1d8 and add your Wisdom modifier. You either restore
    # Hit Points to the creature equal to that total or force the creature to
    # make a Constitution saving throw" against "the spell save DC from this
    # class's Spellcasting feature" (8 + WIS 3 + PB 2), as a Magic action.
    ("channel-divinity-cleric", "UdbUwbvrWwgDuNy9"): Resolves(
        intent=SELF,
        check=_all(_healed(4, 11), _paid("action"), _spent("channel-divinity-cleric", 1)),
    ),
    ("channel-divinity-cleric", "OY9UrTXvlRL0JUoI"): Resolves(
        check=_all(_saved(13, 11), _paid("action"), _spent("channel-divinity-cleric", 1))
    ),
    # Lay on Hands: "As a Bonus Action, you can touch a creature ... and draw
    # power from the pool": one point drawn heals 1.
    ("lay-on-hands", "gXZh9aGHcywV9huC"): Resolves(
        intent=SELF, check=_all(_healed(1, 1), _paid("bonus_action"), _spent("lay-on-hands", 1))
    ),
    # "expend 5 Hit Points from the pool of healing power to remove the
    # Poisoned condition from the creature".
    ("lay-on-hands", "K6UeXQwTyDHWvis8"): Resolves(
        (ConditionRemoved,),
        intent=SELF,
        setup=_poison_hero,
        check=_all(
            _spent("lay-on-hands", 5),
            _paid("bonus_action"),
            lambda live: all(c.condition != "poisoned" for c in _hero(live).conditions),
            lambda live: not any(isinstance(e, HealingApplied) for e in live.event_log),
        ),
    ),
    # Flurry of Blows: "You can expend 1 Focus Point to make two Unarmed
    # Strikes as a Bonus Action."
    ("monks-focus", "2ghJTBhilLrFn9xT"): Resolves(
        check=_all(
            lambda live: _hero(live).flurry_strikes_remaining == 2,
            _paid("bonus_action"),
            _spent("monks-focus", 1),
        )
    ),
    # Wild Shape: "As a Bonus Action, you shape-shift into a Beast form".
    ("wild-shape", "FsDnynyqno8XNHgf"): Resolves(
        intent={"form_id": "wolf"},
        check=_all(
            lambda live: HERO in live.transforms, _paid("bonus_action"), _spent("wild-shape", 1)
        ),
    ),
    # Font of Magic, Creating Spell Slots: a level 1 slot costs 2 points, as a
    # Bonus Action; Converting: a level 1 slot gains 1 point, no action.
    ("font-of-magic", "rYDgagyWjp6f3jtO"): Resolves(
        intent={"slot_level": 1},
        check=_all(_spent("font-of-magic", 2), _slots(1, 4), _paid("bonus_action")),
    ),
    ("font-of-magic", "qAphJay1yKd7VWxH"): Resolves(
        intent={"slot_level": 1},
        setup=_spend("font-of-magic", 2),
        check=_all(_spent("font-of-magic", 1), _slots(1, 2), _paid("none")),
    ),
    # Cunning Action: Dash and Disengage as a Bonus Action. Hide runs the
    # engine's Hide, which charges no budget (BACKLOG.md "Hide costs no Action").
    ("cunning-action", "NtS3iThuWWwm8O62"): Resolves((DashTaken,), check=_paid("bonus_action")),
    ("cunning-action", "AeCciDTvw3kS583a"): Resolves(
        check=_all(
            _took_action("disengage", "bonus_action"),
            lambda live: _hero(live).disengaging_this_turn,
        )
    ),
    ("cunning-action", "NiI5qEhg9TepZxMh"): Resolves(
        (CheckRolled,),
        scene={"cover_cells": {cell_id(0, 0): "three_quarters"}},
        check=_took_action("hide", "none"),
    ),
    # Breath Weapon: "a Dexterity saving throw (DC 8 plus your Constitution
    # modifier and Proficiency Bonus) ... 1d10 damage ... increases by 1d10 when
    # you reach character levels 5 (2d10)": a Fighter 5, DC 8 + 2 + 3 = 13.
    ("breath-weapon", "dxCRYmNSSGp6L2yh"): Resolves(
        check=_all(_saved(13, 20), _paid("action"), _spent("breath-weapon", 1))
    ),
    ("breath-weapon", "iyK44COq6gbdbkc2"): Resolves(
        check=_all(_saved(13, 20), _paid("action"), _spent("breath-weapon", 1))
    ),
    ("frenzy", "myPBq8xozti108Mc"): RIDES,
    ("brutal-strike", "nN5gsB6AcSQ4uQPN"): RIDES,  # Brutal Strike
    ("retaliation", "dnd5eactivity000"): TRIGGER,  # Retaliate
    ("relentless-rage", "dnd5eactivity100"): TRIGGER,
    ("relentless-rage", "Y2xWUsWmpklWLtVT"): TRIGGER,
    ("improved-brutal-strike", "UmRlsf4QWW98I4FS"): RIDES,  # Sundering Blow
    ("improved-brutal-strike", "I30qGlPDcyKwz65H"): RIDES,  # Staggering Blow
    ("intimidating-presence", "ZRHT8mOlea6T8XpP"): EFFECT,
    ("intimidating-presence", "Qr0vi4CEDfbdMNMa"): REGAIN,  # Recharge with Rage
    ("persistent-rage", "dnd5eactivity000"): REGAIN,  # Recharge Rage on Initiative
    ("cutting-words", "dnd5eactivity000"): TRIGGER,  # Cut with Words
    ("font-of-inspiration", "MTIru0Pv58RveWan"): REGAIN,  # Recharge with Spell Slot
    ("countercharm", "dnd5eactivity000"): TRIGGER,
    ("peerless-skill", "dnd5eactivity000"): TRIGGER,
    ("channel-divinity-cleric", "aOptL5pMaj3WtR8S"): EFFECT,  # Turn Undead
    ("disciple-of-life", "Dm91WPfNiRty1bXv"): RIDES,
    ("preserve-life", "dnd5eactivity000"): POOL,
    ("sear-undead", "fW3U8L8Ca9a6O9Wx"): POOL,  # Channel Divinity: Turn Undead
    ("blessed-healer", "65RBpJDqkywCR90I"): RIDES,
    ("divine-intervention", "dnd5eactivity000"): SPELL,
    ("improved-blessed-strikes", "Uy2oHO5lqVlXgVaE"): RIDES,  # Potent Spellcasting: Heal
    ("greater-divine-intervention", "QF0ngRPf1dAyycw1"): SPELL,
    ("wild-companion", "dnd5eactivity000"): SPELL,  # Summon with Spell Slot
    ("wild-companion", "jKEcwnfOpZdxX2JV"): SPELL,  # Summon with Wild Shape
    ("lands-aid", "dnd5eactivity000"): POOL,
    ("lands-aid", "LI4RB1gsoHK0bS5n"): RIDES,
    ("wild-resurgence", "dnd5eactivity000"): REGAIN,  # Regain Spell Slot
    ("wild-resurgence", "7nAgPNN2dth7SR0D"): REGAIN,  # Regain Wild Shape
    ("natural-recovery", "dnd5eactivity000"): SPELL,  # Cast Spell
    ("natural-recovery", "u0UF6WePUutyp6e6"): REGAIN,  # Recover Spell Slots
    ("natures-sanctuary", "dnd5eactivity000"): EFFECT,  # Spectral Trees and Vines
    ("natures-sanctuary", "oV51RLBkYFH4MPrS"): EFFECT,  # Move
    ("archdruid", "dnd5eactivity000"): REGAIN,  # Nature Magician
    ("archdruid", "xqLZdQ13RBZkeACB"): REGAIN,  # Recharge on Initiative
    ("tactical-mind", "VVEGPoQePVprCF9A"): TRIGGER,  # Expend Second Wind
    ("indomitable", "84EBzlT1nDmNqhqM"): TRIGGER,
    ("survivor", "5Fo0QwzexIPyLP3W"): TRIGGER,
    ("martial-arts", "x7fKZy0kgRTMACTa"): ENCHANT,  # Master Simple Weapon
    ("martial-arts", "uCIVkZurvxHYJ0h0"): ENCHANT,  # Master Light Martial Weapon
    ("monks-focus", "7xj7b6e8tDznDSrE"): FOCUS,  # Patient Defense (Focus Point)
    ("monks-focus", "EFzidO6yAapw8d60"): FOCUS,  # Patient Defense
    ("monks-focus", "0MuRZ0Ur95xQTKFq"): FOCUS,  # Step of the Wind
    ("uncanny-metabolism", "RfyAj9VDmzAJkTL3"): REGAIN,  # Uncanny Metabolism
    ("deflect-attacks", "rQwRKkuZ7WhnB7v7"): TRIGGER,  # Reduce
    ("deflect-attacks", "dJv36KHyIVsbD00p"): TRIGGER,  # Redirect
    ("open-hand-technique", "1jdSaWanuRrdkVs3"): RIDES,  # Addle
    ("open-hand-technique", "XoaS0RtDCGAqrQsf"): RIDES,  # Push
    ("open-hand-technique", "5Qgc0K3TfuonkPIG"): RIDES,  # Topple
    ("slow-fall", "cWpSb7kUmzdpFoc4"): TRIGGER,  # Reduce
    ("stunning-strike", "Xto99a8Zt46VLwaR"): RIDES,
    ("empowered-strikes", "fBW26ceybofkx8Ua"): RIDES,  # Empowered Strike
    ("wholeness-of-body", "CoatPmjognJHbfZ6"): EFFECT,
    ("heightened-focus", "XLma1NEOJNEBD6mH"): RIDES,  # Flurry of Blows
    ("heightened-focus", "x5fBC7ybAnr79AxK"): RIDES,  # Patient Defense
    ("deflect-energy", "F7NbTRmkUTDDZxj7"): TRIGGER,  # Reduce
    ("deflect-energy", "AnEiO80Ga3etD595"): TRIGGER,  # Redirect
    ("disciplined-survivor", "P38SXEOizo5QaG8h"): TRIGGER,  # Consume Focus Point
    ("quivering-palm", "lBn87Q4yyJXWzLqg"): EFFECT,  # End Vibrations
    ("quivering-palm", "O1mQr2rPpzRpB3yJ"): RIDES,  # Instill Vibrations
    ("superior-defense", "tED3Z5V5ZlCkyzWU"): EFFECT,
    ("channel-divinity-paladin", "kjHydAAcspH9wVPI"): EFFECT,  # Divine Sense
    ("sacred-weapon", "Ew70lNTD8dR3vREt"): ENCHANT,
    ("aura-of-protection", "nwLsJcC3bXA6i7QZ"): EFFECT,  # Aura of Protection
    ("abjure-foes", "coLSoQzZ6lGbXtIw"): POOL,
    ("aura-of-courage", "1z8NAZt2O22XPbGw"): EFFECT,  # Aura of Courage
    ("restoring-touch", "PgTPWedvQHDlQ7LQ"): EFFECT,
    ("holy-nimbus", "k6gGbWQBoLTgqbSG"): EFFECT,  # Holy Nimbus
    ("holy-nimbus", "V0uofujMuoG0bIfp"): REGAIN,  # Regain Use
    ("favored-enemy", "18OW4UKZ5cSPPLhC"): SPELL,
    ("hunters-prey", "Ek6m8ZY5Df7Mp6DO"): RIDES,
    ("defensive-tactics", "ioagLQG0o1axCBtr"): TRIGGER,  # Multiattack Defense
    ("tireless", "T17ZXCxvxeDwPoz5"): EFFECT,  # Temporary Hit Points
    ("tireless", "y2cSZJxteG7Yew0u"): EFFECT,  # Decrease Exhaustion
    ("superior-hunters-prey", "yqOAxbsX16RkOx06"): RIDES,
    ("natures-veil", "E54BKGckr7WLLLqf"): EFFECT,  # Veil
    ("superior-hunters-defense", "KAgnJeRtqjDeYJ2S"): TRIGGER,  # Resistances
    ("foe-slayer", "GG4mc3Bw4ArJEUJY"): RIDES,  # Improved Hunter's Mark Damage
    ("sneak-attack", "a1T6nHaqmvbLpyJr"): RIDES,
    ("fast-hands", "G2QVu7o56FSQvuhy"): EFFECT,  # Sleight of Hand
    ("fast-hands", "g6OUYMMm32iPjgCB"): EFFECT,  # Thieves' Tools
    ("fast-hands", "5pHgM0ZQStN6rIGE"): EFFECT,  # Use an Object
    ("steady-aim", "VGVYnecMRcu0f5Sq"): EFFECT,  # Steady Aim
    ("cunning-strike", "n64fvJMT9fPUy7DH"): RIDES,  # Poison
    ("cunning-strike", "dWcCw1vTWRMx4YzD"): RIDES,  # Trip
    ("cunning-strike", "jR7KqMuPOZYUCDyO"): RIDES,  # Cunning Sneak Attack
    ("cunning-strike", "m2bRZ1YeD3yf9nV7"): RIDES,  # Withdraw
    ("uncanny-dodge", "7krJIcGhZl9RqzYl"): TRIGGER,  # Uncanny Dodge
    ("devious-strikes", "4TnBjQTJzt9UjUos"): RIDES,  # Daze
    ("devious-strikes", "3eq7lcmpkJJBU2KO"): RIDES,  # Knock Out
    ("devious-strikes", "ki4lIPVGNA0HjEzH"): RIDES,  # Obscure
    ("stroke-of-luck", "y4PG8Ow1eNEle580"): TRIGGER,  # Stroke of Luck
    ("innate-sorcery", "mh49lCJGuCDeiyB8"): EFFECT,  # Innate Sorcery
    ("sorcerous-restoration", "H8hZYUmd4BHU3mek"): REGAIN,  # Restore Sorcery Points
    ("elemental-affinity", "RDl054AHObOn4Lf9"): RIDES,  # Acid
    ("elemental-affinity", "8c416jhRGbwBaFtn"): RIDES,  # Cold
    ("elemental-affinity", "QtWZ4Z7tGn9FhBMI"): RIDES,  # Fire
    ("elemental-affinity", "HIZjwCtrr9r9EDet"): RIDES,  # Lightning
    ("elemental-affinity", "SV6ewryKJ1bBxeyD"): RIDES,  # Poison
    ("sorcery-incarnate", "qSLk2DaH21SNZxve"): REGAIN,  # Restore Innate Sorcery
    ("dragon-wings", "W3TaYUpTcgqAtLD7"): EFFECT,  # Dragon Wings
    ("dragon-wings", "j52NY9ULfqEFdnDm"): REGAIN,  # Restore Use
    ("dragon-companion", "8HTVZ32kirDLNqOu"): SPELL,  # Expend Use
    ("magical-cunning", "EK3yOTVml5LbmpmQ"): OUT,  # Regain Pact Spell Slots
    ("dark-ones-blessing", "p3YSnjGDlLIbiLpC"): RIDES,
    ("dark-ones-own-luck", "4A1lkH3i3azHU1YQ"): TRIGGER,  # Luck
    ("hurl-through-hell", "vIY5Deb2vCh5POdP"): RIDES,  # Hurl Through Hell
    ("hurl-through-hell", "0e3VQjiAyCisCoxN"): REGAIN,  # Regain Use
    ("eldritch-master", "ySE8596WjBPyBt2W"): REGAIN,  # Eldritch Master
    ("arcane-recovery", "eSo3M84A3t6rwozM"): OUT,  # Recover
    ("empowered-evocation", "24lZHflqzcwoBev5"): RIDES,
    ("overchannel", "yPyi96Y94w5DannJ"): RIDES,  # Second+ Use
    ("overchannel", "w09009Qtx2IuGeS9"): RIDES,  # First Use
    ("spell-mastery", "bT2LjQRvFei2uzIl"): ENCHANT,  # Master Spell
    ("signature-spells", "XFWgZtgTNIvimlWz"): ENCHANT,  # Make Signature
    ("signature-spells", "wdegZibcbQM4SzRI"): REGAIN,  # Expend First Spell
    ("signature-spells", "LKpjpqgxudgXOIIZ"): REGAIN,  # Expend Second Spell
    ("draconic-flight", "FrsJbUcch66Cr7OZ"): EFFECT,  # Draconic Flight
    ("stonecunning", "NTjnXm1AYqdOUJOB"): EFFECT,  # Stonecunning
    ("large-form", "5jJ0wfYo2b4k26Em"): EFFECT,  # Enlarge
    ("adrenaline-rush", "jN5Zo6mDXll3c4Cz"): EFFECT,  # Adrenaline Rush: Dash
    ("relentless-endurance", "DULUqgjDy0u99UKM"): TRIGGER,  # Relentlessly Endure
}


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(LOADER)
    yield
    set_lib_loader_for_tests(None)


def _subclass_of(class_slug: str) -> str:
    for slug in sorted(p.stem for p in (CANONICAL / "subclasses").glob("*.json")):
        subclass = LOADER.get_subclass(slug)
        if subclass is not None and subclass.class_identifier == class_slug:
            return slug
    raise AssertionError(f"no subclass for {class_slug}")


def _member(class_slug: str, level: int, species_slug: str = "human") -> PartyMemberSpec:
    spec = CharacterBuildSpec(
        species_slug=species_slug,
        class_slug=class_slug,
        level=level,
        subclass_slug=_subclass_of(class_slug) if level >= 3 else None,
        ability_scores=SCORES,
    )
    instance = CombatInstance(
        entity_id=HERO, name="Hero", zone_id=cell_id(0, 0), initiative=20, hp_current=5
    )
    return build_party_member(spec, instance, loader=LOADER)


def _foe(cell: tuple[int, int] = (1, 0), **fields: Any) -> EncounterMemberSpec:
    return EncounterMemberSpec(
        **(
            {
                "entity_id": FOE,
                "entity_type": "Monster",
                "name": "Foe",
                "initiative": 1,
                "hp_current": 500,
                "hp_max": 500,
                "ac": 1,
                "zone_id": cell_id(*cell),
            }
            | fields
        )
    )


def _start(
    member: PartyMemberSpec, scene: dict[str, Any], foe: EncounterMemberSpec | None = None
) -> tuple[CombatHandle, _LiveCombat]:
    result = asyncio.run(
        start_combat(
            session_id="conformance",
            party=[member],
            encounter=[foe or _foe()],
            grid_scene=GridScene(width=20, height=5, **scene),
            rng_seed=1,
        )
    )
    return result.handle, _get_live(result.handle)


def _builds() -> Iterator[tuple[str, int, str]]:
    """(class, level, species): every class at every level, then a Fighter 5 of
    every species (species features such as Large Form arrive at level 5)."""
    for class_path in sorted((CANONICAL / "classes").glob("*.json")):
        for level in LEVELS:
            yield class_path.stem, level, "human"
    for species_path in sorted((CANONICAL / "species").glob("*.json")):
        yield "fighter", 5, species_path.stem


def _cases() -> Iterator[Any]:
    """Each (build, feature, activity), at the first build that has the feature."""
    seen: set[str] = set()
    for class_slug, level, species_slug in _builds():
        _, live = _start(_member(class_slug, level, species_slug), {})
        for feature_slug in sorted(_granted_feature_slugs(_hero(live)) - seen):
            seen.add(feature_slug)
            feature = LOADER.get_feature(feature_slug)
            for activity in feature.activities if feature is not None else []:
                yield pytest.param(
                    class_slug,
                    level,
                    species_slug,
                    feature_slug,
                    activity.id,
                    id=f"{species_slug}-{class_slug}{level}-{feature_slug}-"
                    f"{activity.name or activity.id}",
                )


CASES = list(_cases())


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


def _invoke(handle: CombatHandle, **intent: Any) -> None:
    asyncio.run(
        submit_player_intent(
            handle,
            actor_id=HERO,
            intent=PlayerIntent(intent_type="use_feature", **intent),
        )
    )


@pytest.mark.parametrize(
    ("class_slug", "level", "species_slug", "feature_slug", "activity_id"), CASES
)
def test_feature_activity_resolves_or_refuses_before_spending(
    class_slug: str, level: int, species_slug: str, feature_slug: str, activity_id: str
) -> None:
    expected = EXPECTED.get((feature_slug, activity_id))
    assert expected is not None, (
        f"unclassified feature activity {feature_slug}/{activity_id}: add it to EXPECTED"
    )
    scene = expected.scene if isinstance(expected, Resolves) else {}
    handle, live = _start(_member(class_slug, level, species_slug), scene)
    if isinstance(expected, Resolves) and expected.setup is not None:
        expected.setup(live)
    before = _state(live)
    mark = len(live.event_log)
    extra = expected.intent if isinstance(expected, Resolves) else {}
    _invoke(
        handle,
        feature_id=feature_slug,
        activity_id=activity_id,
        **({"target_id": FOE} | extra),
    )
    new = live.event_log[mark:]
    failures = [e for e in new if isinstance(e, CastFailed)]
    if isinstance(expected, Refuses):
        assert expected.backlog in BACKLOG
        assert [f.reason for f in failures] == [expected.reason]
        assert not any(isinstance(e, IntentSubmitted) for e in new)
        assert _state(live) == before
        return
    assert failures == []
    for kind in expected.events:
        assert any(isinstance(e, kind) for e in new), f"no {kind.__name__} in {new}"
    if expected.check is not None:
        expected.check(live)


def test_every_corpus_activity_is_classified_and_the_engine_agrees() -> None:
    """The table names exactly the corpus's listable activities, and the
    activities it says resolve are the engine's own list (Cunning Action's
    three run as their standard actions before that list is read)."""
    listed = {(p.values[3], p.values[4]) for p in CASES}
    assert set(EXPECTED) == listed
    resolved = {key for key, value in EXPECTED.items() if isinstance(value, Resolves)}
    cunning = {key for key in resolved if key[0] == "cunning-action"}
    assert resolved - cunning == _RESOLVED_FEATURE_ACTIVITIES


def _refusal(feature_id: str, class_slug: str = "fighter", **intent: Any) -> list[str]:
    handle, live = _start(_member(class_slug, 2), {})
    before = _state(live)
    mark = len(live.event_log)
    _invoke(handle, feature_id=feature_id, **intent)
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
    ("class_slug", "level", "feature_slug", "activity_id", "range_ft", "setup"),
    [
        ("cleric", 2, "channel-divinity-cleric", "UdbUwbvrWwgDuNy9", 30, None),
        ("cleric", 2, "channel-divinity-cleric", "OY9UrTXvlRL0JUoI", 30, None),
        ("paladin", 1, "lay-on-hands", "gXZh9aGHcywV9huC", 5, None),
        ("paladin", 1, "lay-on-hands", "K6UeXQwTyDHWvis8", 5, "poison_foe"),
        ("bard", 1, "bardic-inspiration", "dnd5eactivity000", 60, None),
    ],
)
@pytest.mark.parametrize("beyond", [False, True])
def test_a_feature_target_must_be_within_the_activity_range(
    class_slug: str,
    level: int,
    feature_slug: str,
    activity_id: str,
    range_ft: int,
    setup: str | None,
    beyond: bool,
) -> None:
    """Divine Spark: "another creature you can see within 30 feet of yourself";
    Lay on Hands: "you can touch a creature" (5 feet); Bardic Inspiration:
    "another creature within 60 feet of yourself". One 5-foot cell further is
    refused before anything is spent."""
    cells = range_ft // 5 + (1 if beyond else 0)
    handle, live = _start(_member(class_slug, level), {}, _foe((cells, 0)))
    if setup == "poison_foe":
        _emit(live, ConditionApplied(target_id=FOE, condition="poisoned"))
    before = _state(live)
    mark = len(live.event_log)
    _invoke(handle, feature_id=feature_slug, activity_id=activity_id, target_id=FOE)
    failures = [e.reason for e in live.event_log[mark:] if isinstance(e, CastFailed)]
    if beyond:
        assert failures == ["out_of_range"]
        assert _state(live) == before
    else:
        assert failures == []
        assert _state(live) != before


def test_a_self_heal_heals_its_user_whatever_target_it_names() -> None:
    """Second Wind: "you can use it to regain Hit Points" — the fighter, not the
    foe the intent names."""
    handle, live = _start(_member("fighter", 1), {})
    _invoke(handle, feature_id="second-wind", target_id=FOE)
    assert [e.target_id for e in live.event_log if isinstance(e, HealingApplied)] == [HERO]


def test_remove_poison_refuses_a_dead_creature() -> None:
    handle, live = _start(_member("paladin", 1), {}, _foe(hp_current=0))
    _emit(live, ConditionApplied(target_id=FOE, condition="poisoned"))
    before = _state(live)
    _invoke(handle, feature_id="lay-on-hands", activity_id="K6UeXQwTyDHWvis8", target_id=FOE)
    assert [e.reason for e in live.event_log if isinstance(e, CastFailed)] == ["target_invalid"]
    assert _state(live) == before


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
