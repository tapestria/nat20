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
    resolved_feature_activities,
)
from dnd5e_engine.build_spec import AbilityScores
from dnd5e_engine.events import (
    AttackFailed,
    AttackRolled,
    CastFailed,
    CheckRolled,
    ConditionApplied,
    ConditionRemoved,
    DamageApplied,
    DashTaken,
    HealingApplied,
    IntentSubmitted,
    SaveRolled,
    SpellCast,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import (
    _RESOLVED_FEATURE_ACTIVITIES,
    FEATURE_USE_COUNTER_PREFIX,
    IntentRejectedError,
    _emit,
    _get_live,
    _granted_feature_slugs,
    _live_effect,
    _LiveCombat,
    start_combat,
    submit_player_intent,
)
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec, GridScene, PartyMemberSpec, WallSegment
from tests.c20_support import act, pc, start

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


def _healed(low: int, high: int, target: str = HERO) -> Check:
    """One heal, on ``target``, of ``low`` to ``high`` Hit Points rolled."""

    def check(live: _LiveCombat) -> None:
        [heal] = [e for e in live.event_log if isinstance(e, HealingApplied)]
        assert heal.target_id == target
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


def _checked(ability: str, skill: str, modifier: int) -> Check:
    """One ability check by the hero, of ``ability`` with ``skill``, at
    ``modifier``."""

    def check(live: _LiveCombat) -> None:
        [rolled] = [e for e in live.event_log if isinstance(e, CheckRolled)]
        assert (rolled.actor_id, rolled.ability, rolled.skill) == (HERO, ability, skill)
        assert rolled.modifier == modifier

    return check


def _one_swing_left(live: _LiveCombat) -> None:
    """One attack of an Attack action with two (Extra Attack) was spent."""
    hero = _hero(live)
    assert live.current_actor_id == HERO
    assert (hero.attack_action_engaged, hero.attacks_remaining) == (True, 1)
    assert not hero.action_available
    assert hero.bonus_action_available


def _rage_bonus(bonus: int) -> Check:
    """The hero's Rage adds ``bonus`` to melee weapon damage and resists
    Bludgeoning, Piercing and Slashing damage."""

    def check(live: _LiveCombat) -> None:
        [rage] = [e for e in live.active_effects[HERO] if e.name == "Rage"]
        assert ("system.bonuses.mwak.damage", f"+{bonus}") in {
            (c.key, c.value) for c in rage.changes
        }
        resisted = {c.value for c in rage.changes if c.key == "system.traits.dr.value"}
        assert {"bludgeoning", "piercing", "slashing"} <= resisted

    return check


SELF = {"target_id": HERO}

# Cunning Action's activities -> the intent type each one reports.
CUNNING_ACTIONS = {
    "NtS3iThuWWwm8O62": "dash",
    "AeCciDTvw3kS583a": "disengage",
    "NiI5qEhg9TepZxMh": "hide",
}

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
TOOL = Refuses("unsupported_activity", "Group checks and tool proficiencies are absent")

# (feature slug, activity id) -> the expected outcome. The comment is the
# activity's name in the dataset. The hero has the SCORES above and 5 Hit
# Points; the foe is 5 feet away.
EXPECTED: dict[tuple[str, str], Resolves | Refuses] = {
    # SRD 5.2 Rage: "You can imbue yourself with a primal power called Rage"
    # as a Bonus Action; the foe named is not the one raging.
    ("rage", "dnd5eactivity000"): Resolves(
        check=_all(
            _rage_bonus(2),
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
    # class's Spellcasting feature" (8 + WIS 3 + PB 2), as a Magic action, on
    # "another creature": the foe here; the cleric itself is refused below.
    ("channel-divinity-cleric", "UdbUwbvrWwgDuNy9"): Resolves(
        check=_all(_healed(4, 11, FOE), _paid("action"), _spent("channel-divinity-cleric", 1)),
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
            lambda live: HERO in live.transforms,
            lambda live: live.tracked_temp_hp[HERO] == 2,  # "equal to your Druid level"
            _paid("bonus_action"),
            _spent("wild-shape", 1),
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
    # Cunning Action: "you can take one of the following actions as a Bonus
    # Action: Dash, Disengage, or Hide" — each runs that action's own intent.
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
        check=_took_action("hide", "bonus_action"),
    ),
    # Breath Weapon: "When you take the Attack action on your turn, you can
    # replace one of your attacks with an exhalation ... a Dexterity saving
    # throw (DC 8 plus your Constitution modifier and Proficiency Bonus) ...
    # 1d10 damage ... increases by 1d10 when you reach character levels 5
    # (2d10)": a Fighter 5, DC 8 + 2 + 3 = 13, with its Extra Attack left.
    ("breath-weapon", "dxCRYmNSSGp6L2yh"): Resolves(
        check=_all(_saved(13, 20), _one_swing_left, _spent("breath-weapon", 1))
    ),
    ("breath-weapon", "iyK44COq6gbdbkc2"): Resolves(
        check=_all(_saved(13, 20), _one_swing_left, _spent("breath-weapon", 1))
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
    # Wholeness of Body: "As a Bonus Action, you can roll your Martial Arts die.
    # You regain a number of Hit Points equal to the number rolled plus your
    # Wisdom modifier": Monk 6, a d8 plus 3. Scaling and the use cap are below.
    ("wholeness-of-body", "CoatPmjognJHbfZ6"): Resolves(
        check=_all(_healed(4, 11), _paid("bonus_action"), _spent("wholeness-of-body", 1))
    ),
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
    # Fast Hands: "As a Bonus Action, you can do one of the following. Sleight
    # of Hand. Make a Dexterity (Sleight of Hand) check": DEX +1, no skill
    # proficiency in this build (proficiency and Expertise are below).
    ("fast-hands", "G2QVu7o56FSQvuhy"): Resolves(
        check=_all(_checked("dex", "slt", 1), _paid("bonus_action"))
    ),
    ("fast-hands", "g6OUYMMm32iPjgCB"): TOOL,  # Thieves' Tools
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
    # Feature-choice picks, built through ``selected_choices``.
    # Blessed Strikes: "when you hit a creature with an attack roll using a
    # weapon"; "Add your Wisdom modifier to the damage you deal with any Cleric
    # cantrip". Elemental Fury's Primal Strike: "when you hit a creature".
    ("blessed-strikes-divine-strike", "uYVz8MBW0EZ2X0zD"): RIDES,  # Necrotic
    ("blessed-strikes-divine-strike", "MbCGfaQAeW2rzNWb"): RIDES,  # Radiant
    ("blessed-strikes-potent-spellcasting", "2ADklkzUUW3aAeOt"): RIDES,
    ("elemental-fury-primal-strike", "lHdiTksQmeJBFrf7"): RIDES,
    # Metamagic: each option changes a spell "When you cast" it.
    ("careful-spell", "jD3THRjOL2ILRYuM"): RIDES,
    ("distant-spell", "WMoNZCe0IyHlRLM4"): RIDES,
    ("empowered-spell", "NkEwJOEFigqsdbZy"): RIDES,
    ("extended-spell", "WGQHGHweOlSpZDHp"): RIDES,
    ("heightened-spell", "uHwIuPfMDD9sxVa9"): RIDES,
    ("quickened-spell", "leFbHb9SZwDix2TU"): RIDES,
    ("seeking-spell", "vudKvHh2PbAiDXSE"): RIDES,
    ("subtle-spell", "9jWUnfRzs0TqKWC2"): RIDES,
    ("transmuted-spell", "FT1V43gRA47fCA51"): RIDES,
    ("twinned-spell", "WsG9JmGU7gRGiTRq"): RIDES,
    # Eldritch Invocations. Those that read "You can cast <spell> ... without
    # expending a spell slot" are SPELL.
    ("armor-of-shadows", "XKx7cpBQ8AvRs6Kl"): SPELL,  # Mage Armor
    ("ascendant-step", "9TIykaE656Kb0blI"): SPELL,  # Levitate
    ("fiendish-vigor", "fORgQlbeidLbJ4lv"): SPELL,  # False Life
    ("gift-of-the-depths", "cfps5v1q7nFqc2EO"): SPELL,  # Water Breathing
    ("mask-of-many-faces", "RgprqPZmHBQwULjl"): SPELL,  # Disguise Self
    ("master-of-myriad-forms", "dnd5eactivity000"): SPELL,  # Alter Self: Aquatic Adaptation
    ("master-of-myriad-forms", "wQGpfux8qzcvwsDo"): SPELL,  # Change Appearance
    ("master-of-myriad-forms", "dQnMvyjoGqhgl9wP"): SPELL,  # Natural Weapons
    ("master-of-myriad-forms", "SEwXqOHdPCyejSYR"): SPELL,  # Attack: Claws
    ("master-of-myriad-forms", "osceJQzUOQPJ9CLn"): SPELL,  # Attack: Fangs/Horns
    ("master-of-myriad-forms", "eHtpASAnamFUc69H"): SPELL,  # Attack: Hooves
    ("misty-visions", "dnd5eactivity000"): SPELL,  # Silent Image
    ("one-with-shadows", "dnd5eactivity000"): SPELL,  # Invisibility
    ("otherworldly-leap", "dnd5eactivity000"): SPELL,  # Jump
    ("visions-of-distant-realms", "dnd5eactivity000"): SPELL,  # Arcane Eye
    ("whispers-of-the-grave", "dnd5eactivity000"): SPELL,  # Speak with Dead
    # Pact of the Chain: "You learn the Find Familiar spell and can cast it".
    ("pact-of-the-chain", "uehA2kfgOCKRIqAs"): SPELL,  # Find Familiar
    ("pact-of-the-chain", "5W78W2Opzhax0Jcf"): SPELL,  # Find Familiar (Expanded Options)
    # Eldritch Smite and Lifedrinker: "when you hit a creature with your pact
    # weapon".
    ("eldritch-smite", "CXJlzDUkMYU9w9i9"): RIDES,  # Smite
    ("lifedrinker", "LDIKT3JVs25qBVuL"): RIDES,
    ("lifedrinker", "emx17h6kO4xmSqC6"): RIDES,  # Heal (Largest Hit Die)
    ("lifedrinker", "oMHxbcnQh38wZEKU"): RIDES,  # Heal (Smallest Hit Die)
    # Eldritch Spear and Repelling Blast change a chosen cantrip; Pact of the
    # Blade conjures or bonds a weapon, and its attack is that weapon's.
    ("eldritch-spear", "8MSXmrGSgc6xHotB"): ENCHANT,  # Increase Range
    ("repelling-blast", "OXhI1TDQxORrGAgc"): ENCHANT,  # Make Repelling
    ("pact-of-the-blade", "8MSXmrGSgc6xHotB"): ENCHANT,  # Forge Pact Weapon
    ("pact-of-the-blade", "UTEfakL3rBtTIu1K"): ENCHANT,  # Spellcasting Attack
    # Gaze of Two Minds: "perceive through its senses"; Gift of the
    # Protectors' page: a name is written or erased.
    ("gaze-of-two-minds", "TqjZeWzJpT25ZX8s"): EFFECT,
    ("gift-of-the-protectors", "OpTVpSocFQtVBROc"): EFFECT,  # Write Name
    ("gift-of-the-protectors", "cRjGFIPOcDcUcsjl"): EFFECT,  # Erase Name
    # "When any creature whose name is on the page is reduced to 0 Hit Points".
    ("gift-of-the-protectors", "HAifNbM6tCWfgkgk"): TRIGGER,  # Protect
    # Investment of the Chain Master: "When you cast Find Familiar" (an hour's
    # activation in the dataset); its Resistance is a Reaction "When the
    # familiar takes damage".
    ("investment-of-the-chain-master", "wk5D1U5DnMRJ40KK"): OUT,  # with Flight
    ("investment-of-the-chain-master", "uehA2kfgOCKRIqAs"): OUT,  # with Swimming
    ("investment-of-the-chain-master", "fHEY2QcPTBaT4lBF"): TRIGGER,  # Invest with Resistance
    # Goliath Giant Ancestry. Cloud's Jaunt: "As a Bonus Action, you magically
    # teleport up to 30 feet to an unoccupied space you can see"; Fire's Burn,
    # Frost's Chill, Hill's Tumble: "When you hit"; Stone's Endurance, Storm's
    # Thunder: "When you take damage".
    ("clouds-jaunt", "t4npBWLqABsnPZwL"): Resolves(
        intent={"target_zone_id": cell_id(6, 2)},
        check=_all(
            lambda live: live.actor_zone[HERO] == cell_id(6, 2),
            _paid("bonus_action"),
            _spent("clouds-jaunt", 1),
        ),
    ),
    ("fires-burn", "002cv19dj8WGzSl2"): RIDES,  # Burn
    ("frosts-chill", "6goWQaWLexUqgig8"): RIDES,  # Chill
    ("hills-tumble", "I2wKOUDxhIb5hHb7"): RIDES,
    ("stones-endurance", "vrWhAQ6Bj4gznxHq"): TRIGGER,
    ("storms-thunder", "3eWfDnXfYJVJqT1z"): TRIGGER,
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


def _member(
    class_slug: str,
    level: int,
    species_slug: str = "human",
    choices: tuple[str, ...] = (),
    subclass_slug: str | None = None,
    scores: AbilityScores = SCORES,
) -> PartyMemberSpec:
    spec = CharacterBuildSpec(
        species_slug=species_slug,
        class_slug=class_slug,
        level=level,
        subclass_slug=subclass_slug or (_subclass_of(class_slug) if level >= 3 else None),
        ability_scores=scores,
        selected_choices=choices,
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


def _picks() -> Iterator[tuple[str, int, str, str | None, str]]:
    """(class, level, species, subclass, feature): each option of a class,
    subclass or species feature-choice pool that has activities (an Eldritch
    Invocation, a Metamagic option, a Blessed Strikes or Elemental Fury option,
    a Pact, a Goliath's Giant Ancestry), picked through ``selected_choices`` at
    the first level its pool opens."""
    owners: list[tuple[Any, str, int, str, str | None]] = []
    for path in sorted((CANONICAL / "classes").glob("*.json")):
        owners.append((LOADER.get_class(path.stem), path.stem, 1, "human", None))
    for path in sorted((CANONICAL / "subclasses").glob("*.json")):
        subclass = LOADER.get_subclass(path.stem)
        assert subclass is not None
        owners.append((subclass, subclass.class_identifier, 3, "human", path.stem))
    for path in sorted((CANONICAL / "species").glob("*.json")):
        owners.append((LOADER.get_species(path.stem), "fighter", 5, path.stem, None))
    for doc, class_slug, floor, species_slug, subclass_slug in owners:
        for choice in doc.feature_choices:
            opens = min(step.level for step in choice.schedule if step.count > 0)
            for option in choice.pool:
                feature = LOADER.get_feature(option.slug)
                if option.ref_type == "feature" and feature is not None and feature.activities:
                    level = max(opens, floor)
                    yield class_slug, level, species_slug, subclass_slug, option.slug


def _param(
    build: tuple[str, int, str, tuple[str, ...], str | None], feature_slug: str
) -> Iterator[Any]:
    class_slug, level, species_slug, choices, _ = build
    feature = LOADER.get_feature(feature_slug)
    for activity in feature.activities if feature is not None else []:
        yield pytest.param(
            *build,
            feature_slug,
            activity.id,
            id=f"{species_slug}-{class_slug}{level}-{'+'.join(choices) or feature_slug}-"
            f"{activity.name or activity.id}",
        )


def _cases() -> Iterator[Any]:
    """Each (build, feature, activity), at the first build that has the feature,
    then each feature-choice pick, on a build that picked it."""
    seen: set[str] = set()
    for class_slug, level, species_slug in _builds():
        _, live = _start(_member(class_slug, level, species_slug), {})
        for feature_slug in sorted(_granted_feature_slugs(_hero(live)) - seen):
            seen.add(feature_slug)
            yield from _param((class_slug, level, species_slug, (), None), feature_slug)
    for class_slug, level, species_slug, subclass_slug, feature_slug in _picks():
        if feature_slug not in seen:
            seen.add(feature_slug)
            build = (class_slug, level, species_slug, (feature_slug,), subclass_slug)
            yield from _param(build, feature_slug)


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
    (
        "class_slug",
        "level",
        "species_slug",
        "choices",
        "subclass_slug",
        "feature_slug",
        "activity_id",
    ),
    CASES,
)
def test_feature_activity_resolves_or_refuses_before_spending(
    class_slug: str,
    level: int,
    species_slug: str,
    choices: tuple[str, ...],
    subclass_slug: str | None,
    feature_slug: str,
    activity_id: str,
) -> None:
    expected = EXPECTED.get((feature_slug, activity_id))
    assert expected is not None, (
        f"unclassified feature activity {feature_slug}/{activity_id}: add it to EXPECTED"
    )
    scene = expected.scene if isinstance(expected, Resolves) else {}
    member = _member(class_slug, level, species_slug, choices, subclass_slug)
    handle, live = _start(member, scene)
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
        assert [(f.reason, f.feature_id) for f in failures] == [(expected.reason, feature_slug)]
        assert not any(isinstance(e, IntentSubmitted) for e in new)
        assert _state(live) == before
        return
    assert failures == []
    # The accepted-intent contract: one ``IntentSubmitted``, before any other
    # event. Cunning Action reports the action it takes.
    [submitted] = [e for e in new if isinstance(e, IntentSubmitted)]
    assert new[0] is submitted
    assert (submitted.actor_id, submitted.intent_type) == (
        HERO,
        CUNNING_ACTIONS.get(activity_id, "use_feature"),
    )
    for kind in expected.events:
        assert any(isinstance(e, kind) for e in new), f"no {kind.__name__} in {new}"
    if expected.check is not None:
        expected.check(live)


def _corpus_activities() -> set[tuple[str, str]]:
    """Every (feature, activity) in the dataset's feature files, read apart
    from the engine's feature gate."""
    universe = set()
    for path in (CANONICAL / "features").glob("*.json"):
        feature = LOADER.get_feature(path.stem)
        assert feature is not None
        universe |= {(path.stem, activity.id) for activity in feature.activities}
    return universe


def test_every_corpus_activity_is_classified_and_the_engine_agrees() -> None:
    """The table names exactly the activities of the dataset's feature files,
    every one of them reached by a build above (a granted feature or a pick),
    and the activities it says resolve are the engine's own list (Cunning
    Action's three run as their standard actions before that list is read)."""
    universe = _corpus_activities()
    assert set(EXPECTED) == universe
    listed = {(p.values[5], p.values[6]) for p in CASES}
    assert listed == universe
    resolved = {key for key, value in EXPECTED.items() if isinstance(value, Resolves)}
    cunning = {key for key in resolved if key[0] == "cunning-action"}
    assert resolved - cunning == _RESOLVED_FEATURE_ACTIVITIES


def test_the_public_list_and_the_refusal_gate_agree_for_every_feature_activity() -> None:
    """``resolved_feature_activities`` against what submitting each activity of
    the dataset does, on a build that has the feature: listed, the gate lets it
    through; unlisted, it is refused as one the engine does not resolve. The
    gate's answer is read from the refusal alone; ``EXPECTED`` only sets the scene."""
    gate: dict[tuple[str, str], bool] = {}
    for case in CASES:
        class_slug, level, species_slug, choices, subclass_slug, feature_slug, activity_id = (
            case.values
        )
        # Hide needs the scene's cover to be taken at all.
        expected = EXPECTED[feature_slug, activity_id]
        scene = expected.scene if isinstance(expected, Resolves) else {}
        member = _member(class_slug, level, species_slug, choices, subclass_slug)
        handle, live = _start(member, scene)
        _invoke(handle, feature_id=feature_slug, activity_id=activity_id, target_id=FOE)
        reasons = {e.reason for e in live.event_log if isinstance(e, CastFailed)}
        assert not reasons & {"feature_not_granted", "no_feature_activity", "activity_not_selected"}
        gate[feature_slug, activity_id] = not reasons & {"unsupported_activity", "not_in_combat"}
    assert set(gate) == _corpus_activities()
    assert {pair for pair, resolves in gate.items() if resolves} == resolved_feature_activities()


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


def _kill_foe(live: _LiveCombat) -> None:
    _emit(
        live,
        DamageApplied(target_id=FOE, amount=500, damage_type="force", is_overkill=True),
        dealer_id=HERO,
    )
    assert FOE in live.dead_ids


DIVINE_SPARK_HEAL = ("cleric", 2, "channel-divinity-cleric", "UdbUwbvrWwgDuNy9")
DIVINE_SPARK_SAVE = ("cleric", 2, "channel-divinity-cleric", "OY9UrTXvlRL0JUoI")
LAY_ON_HANDS_HEAL = ("paladin", 1, "lay-on-hands", "gXZh9aGHcywV9huC")
REMOVE_POISON = ("paladin", 1, "lay-on-hands", "K6UeXQwTyDHWvis8")
INSPIRE = ("bard", 1, "bardic-inspiration", "dnd5eactivity000")


@pytest.mark.parametrize(
    "case", [DIVINE_SPARK_HEAL, DIVINE_SPARK_SAVE, LAY_ON_HANDS_HEAL, REMOVE_POISON, INSPIRE]
)
@pytest.mark.parametrize("target", ["none", "absent", "dead"])
def test_a_feature_that_acts_on_a_creature_refuses_a_missing_or_dead_one(
    case: tuple[str, int, str, str], target: str
) -> None:
    """An activity on one creature names none, one not in the combat, or one
    that is dead: refused ``target_invalid`` with nothing spent, and no heal
    reaches the dead."""
    class_slug, level, feature_slug, activity_id = case
    handle, live = _start(_member(class_slug, level), {})
    _emit(live, ConditionApplied(target_id=FOE, condition="poisoned"))
    if target == "dead":
        _kill_foe(live)
    before = _state(live)
    mark = len(live.event_log)
    target_id = {"none": None, "absent": "mon:nobody", "dead": FOE}[target]
    _invoke(handle, feature_id=feature_slug, activity_id=activity_id, target_id=target_id)
    new = live.event_log[mark:]
    assert [e.reason for e in new if isinstance(e, CastFailed)] == ["target_invalid"]
    assert not any(isinstance(e, (IntentSubmitted, HealingApplied)) for e in new)
    assert _state(live) == before


@pytest.mark.parametrize("case", [DIVINE_SPARK_HEAL, DIVINE_SPARK_SAVE, INSPIRE])
def test_a_feature_on_another_creature_refuses_its_user(case: tuple[str, int, str, str]) -> None:
    """Divine Spark: "you point your Holy Symbol at another creature"; Bardic
    Inspiration: "you can inspire another creature"."""
    class_slug, level, feature_slug, activity_id = case
    handle, live = _start(_member(class_slug, level), {})
    before = _state(live)
    _invoke(handle, feature_id=feature_slug, activity_id=activity_id, target_id=HERO)
    assert [e.reason for e in live.event_log if isinstance(e, CastFailed)] == ["target_invalid"]
    assert _state(live) == before


def test_lay_on_hands_may_touch_its_user() -> None:
    """Lay on Hands: "you can touch a creature (which could be yourself)"."""
    handle, live = _start(_member("paladin", 1), {})
    _invoke(handle, feature_id="lay-on-hands", activity_id=LAY_ON_HANDS_HEAL[3], target_id=HERO)
    _healed(1, 1)(live)


def test_remove_poison_cures_a_dying_creature() -> None:
    """Remove Poison names no Hit Point limit: a creature at 0 Hit Points that
    is not dead is cured, and those points "don't also restore Hit Points"."""
    handle, live = _start(_member("paladin", 1), {}, _foe(hp_current=0))
    _emit(live, ConditionApplied(target_id=FOE, condition="poisoned"))
    assert FOE not in live.dead_ids
    _invoke(handle, feature_id="lay-on-hands", activity_id=REMOVE_POISON[3], target_id=FOE)
    assert not [e for e in live.event_log if isinstance(e, CastFailed)]
    assert "poisoned" not in {c.condition for c in _combatant(live, FOE).conditions}
    assert _counter(live, "lay-on-hands") == 5


def _combatant(live: _LiveCombat, entity_id: str) -> Any:
    return next(c for c in live.initiative if c.entity_id == entity_id)


def test_a_dying_creature_healed_by_a_spell_regains_hit_points() -> None:
    """A creature at 0 Hit Points that is dying, not dead, is still healed:
    "If a creature with 0 hit points regains any hit points, it becomes
    conscious again". A Cure Wounds on a dying ally reports the heal, restores
    Hit Points and ends the dying state."""
    cleric = pc(class_slug="cleric", wisdom=16, spell_slots={1: 2}, spells_known=["cure-wounds"])
    ally = pc(ALLY, initiative=15, zone_id=cell_id(0, 1))
    handle, live = start([cleric, ally], seed=1)
    _emit(
        live,
        DamageApplied(target_id=ALLY, amount=30, damage_type="force", is_overkill=False),
        dealer_id=FOE,
    )
    assert live.tracked_hp[ALLY] == 0
    assert ALLY not in live.dead_ids
    assert "unconscious" in {c.condition for c in _combatant(live, ALLY).conditions}
    act(handle, "char:hero", intent_type="cast_spell", spell_id="cure-wounds", target_id=ALLY)
    [heal] = [e for e in live.event_log if isinstance(e, HealingApplied)]
    assert heal.target_id == ALLY
    assert heal.amount > 0
    healed = _combatant(live, ALLY)
    assert live.tracked_hp[ALLY] == healed.hp_current == heal.amount
    assert healed.is_alive
    assert healed.death_saves == {}
    assert "unconscious" not in {c.condition for c in healed.conditions}


def test_a_dead_creature_regains_no_hit_points() -> None:
    """A Cure Wounds cast on a dead ally reports no heal and changes nothing:
    the ally stays dead at 0 Hit Points with no condition removed (a dying
    creature at 0 Hit Points still revives; see the death-save tests)."""
    cleric = pc(class_slug="cleric", wisdom=16, spell_slots={1: 2}, spells_known=["cure-wounds"])
    ally = pc(ALLY, initiative=15, zone_id=cell_id(0, 1))
    handle, live = start([cleric, ally], seed=1)
    _emit(
        live,
        DamageApplied(target_id=ALLY, amount=60, damage_type="force", is_overkill=True),
        dealer_id=FOE,
    )
    assert ALLY in live.dead_ids
    before = _combatant(live, ALLY).model_dump()
    mark = len(live.event_log)
    act(handle, "char:hero", intent_type="cast_spell", spell_id="cure-wounds", target_id=ALLY)
    new = live.event_log[mark:]
    assert any(isinstance(e, SpellCast) for e in new)
    assert not any(isinstance(e, (HealingApplied, ConditionRemoved, CastFailed)) for e in new)
    assert _combatant(live, ALLY).model_dump() == before
    assert live.tracked_hp[ALLY] == 0


def test_bardic_inspiration_reaches_a_creature_that_hears_but_cannot_see() -> None:
    """ "another creature within 60 feet of yourself who can see or hear you":
    a wall between them blocks sight, not hearing."""
    wall = {"wall_segments": [WallSegment(x1=1, y1=0, x2=1, y2=5)]}
    handle, live = _start(_member("bard", 1), wall, _foe((2, 0)))
    _invoke(handle, feature_id="bardic-inspiration", target_id=FOE)
    assert not [e for e in live.event_log if isinstance(e, CastFailed)]
    assert _live_effect(live, FOE, "effect:inspired") is not None


def test_divine_spark_needs_sight_of_its_target() -> None:
    """ "another creature you can see within 30 feet of yourself"."""
    wall = {"wall_segments": [WallSegment(x1=1, y1=0, x2=1, y2=5)]}
    handle, live = _start(_member("cleric", 2), wall, _foe((2, 0)))
    before = _state(live)
    _invoke(
        handle, feature_id=DIVINE_SPARK_SAVE[2], activity_id=DIVINE_SPARK_SAVE[3], target_id=FOE
    )
    assert [e.reason for e in live.event_log if isinstance(e, CastFailed)] == ["out_of_range"]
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


def _pass_round(handle: CombatHandle, live: _LiveCombat) -> None:
    """End the hero's turn and the foe's, so the hero acts again."""
    asyncio.run(
        submit_player_intent(handle, actor_id=HERO, intent=PlayerIntent(intent_type="pass"))
    )
    asyncio.run(submit_player_intent(handle, actor_id=FOE, intent=PlayerIntent(intent_type="pass")))
    assert live.current_actor_id == HERO


WHOLENESS = {"feature_id": "wholeness-of-body", "target_id": FOE}


@pytest.mark.parametrize(("level", "die"), [(6, 8), (11, 10), (17, 12)])
def test_wholeness_of_body_heals_the_martial_arts_die_plus_wisdom(level: int, die: int) -> None:
    """SRD 5.2 Wholeness of Body: "As a Bonus Action, you can roll your Martial
    Arts die. You regain a number of Hit Points equal to the number rolled plus
    your Wisdom modifier". The die is a d8 at Monk 5, d10 at 11, d12 at 17;
    WIS 16 adds 3. Over many seeds every face shows."""
    amounts = set()
    for seed in range(80):
        result = asyncio.run(
            start_combat(
                session_id="conformance",
                party=[_member("monk", level)],
                encounter=[_foe()],
                grid_scene=GridScene(width=20, height=5),
                rng_seed=seed,
            )
        )
        live = _get_live(result.handle)
        _invoke(result.handle, **WHOLENESS)
        [heal] = [e for e in live.event_log if isinstance(e, HealingApplied)]
        assert heal.target_id == HERO
        amounts.add(heal.amount)
        _paid("bonus_action")(live)
    assert amounts == set(range(1 + 3, die + 3 + 1))


def test_wholeness_of_body_has_uses_equal_to_the_wisdom_modifier() -> None:
    """ "You can use this feature a number of times equal to your Wisdom
    modifier (minimum of once)": WIS 16, three uses; the fourth is refused."""
    handle, live = _start(_member("monk", 6), {})
    for _ in range(3):
        _invoke(handle, **WHOLENESS)
        _pass_round(handle, live)
    before = _state(live)
    _invoke(handle, **WHOLENESS)
    assert [e.reason for e in live.event_log if isinstance(e, CastFailed)] == ["no_uses_remaining"]
    assert _state(live) == before
    assert _counter(live, "wholeness-of-body") == 3


BREATH_CONE = {"feature_id": "breath-weapon", "activity_id": "dxCRYmNSSGp6L2yh", "target_id": FOE}


def _strike(handle: CombatHandle) -> None:
    asyncio.run(
        submit_player_intent(
            handle,
            actor_id=HERO,
            intent=PlayerIntent(intent_type="attack", weapon_id="unarmed-strike", target_id=FOE),
        )
    )


def _dragonborn(level: int) -> tuple[CombatHandle, _LiveCombat]:
    return _start(_member("fighter", level, "dragonborn"), {})


def test_breath_weapon_then_the_extra_attack() -> None:
    """ "When you take the Attack action on your turn, you can replace one of
    your attacks with an exhalation": a Fighter 5 breathes, then makes its
    second attack; a third is refused."""
    handle, live = _dragonborn(5)
    _invoke(handle, **BREATH_CONE)
    _strike(handle)
    assert any(isinstance(e, AttackRolled) for e in live.event_log)
    assert _hero(live).attacks_remaining == 0
    _strike(handle)
    assert [e.reason for e in live.event_log if isinstance(e, AttackFailed)] == [
        "no_action_economy"
    ]


def test_an_attack_then_breath_weapon() -> None:
    """The exhalation may replace the second attack as well as the first."""
    handle, live = _dragonborn(5)
    _strike(handle)
    _invoke(handle, **BREATH_CONE)
    assert not [e for e in live.event_log if isinstance(e, CastFailed)]
    assert any(isinstance(e, SaveRolled) for e in live.event_log)
    assert _hero(live).attacks_remaining == 0
    before = _state(live)
    _invoke(handle, **BREATH_CONE)
    assert [e.reason for e in live.event_log if isinstance(e, CastFailed)] == ["no_action_economy"]
    assert _state(live) == before


def test_breath_weapon_ends_the_turn_of_a_character_with_one_attack() -> None:
    """A Fighter 4 has one attack: the exhalation is the whole Attack action."""
    handle, live = _dragonborn(4)
    _invoke(handle, **BREATH_CONE)
    assert any(isinstance(e, SaveRolled) for e in live.event_log)
    assert live.current_actor_id != HERO


def test_action_surge_pays_for_another_attack_action_with_breath_weapon() -> None:
    """Action Surge: "you can take one additional action, except the Magic
    action". The exhalation replaces an attack of an Attack action, so the
    extra action can be that Attack action."""
    handle, live = _dragonborn(5)
    _strike(handle)
    _strike(handle)
    _invoke(handle, feature_id="action-surge")
    _invoke(handle, **BREATH_CONE)
    assert not [e for e in live.event_log if isinstance(e, CastFailed)]
    assert _counter(live, "breath-weapon") == 1
    hero = _hero(live)
    assert (hero.extra_actions_remaining, hero.attacks_remaining) == (0, 1)


def _damage_types(live: _LiveCombat) -> list[str]:
    return [e.damage_type for e in live.event_log if isinstance(e, DamageApplied)]


@pytest.mark.parametrize("ancestry", ["acid", "cold", "fire", "lightning", "poison"])
def test_breath_weapon_deals_the_draconic_ancestry_type(ancestry: str) -> None:
    """Breath Weapon: "a creature takes 1d10 damage of the type determined by
    your Draconic Ancestry trait"; Damage Resistance: "You have Resistance to
    the damage type determined by your Draconic Ancestry trait"."""
    member = _member("fighter", 5, "dragonborn", (f"dr:{ancestry}",))
    assert ancestry in member.damage_resistances
    handle, live = _start(member, {})
    _invoke(handle, **BREATH_CONE)
    assert _damage_types(live) == [ancestry]


def test_breath_weapon_refuses_a_type_other_than_the_ancestry() -> None:
    handle, live = _start(_member("fighter", 5, "dragonborn", ("dr:fire",)), {})
    before = _state(live)
    _invoke(handle, **BREATH_CONE, damage_type="cold")
    assert [e.reason for e in live.event_log if isinstance(e, CastFailed)] == [
        "invalid_damage_type"
    ]
    assert _state(live) == before


def test_breath_weapon_without_an_ancestry_takes_the_type_the_intent_names() -> None:
    """A host that builds no ancestry names the type on the intent; naming none
    keeps the data's first type (Acid), as 0.8.4 did."""
    handle, live = _dragonborn(5)
    _invoke(handle, **BREATH_CONE, damage_type="lightning")
    assert _damage_types(live) == ["lightning"]
    handle, live = _dragonborn(5)
    _invoke(handle, **BREATH_CONE)
    assert _damage_types(live) == ["acid"]


@pytest.mark.parametrize(
    ("chosen", "dealt"), [(None, "necrotic"), ("necrotic", "necrotic"), ("radiant", "radiant")]
)
def test_divine_spark_deals_the_damage_type_chosen(chosen: str | None, dealt: str) -> None:
    """Divine Spark: "the creature takes Necrotic or Radiant damage (your
    choice)". With no choice named the first, Necrotic."""
    handle, live = _start(_member("cleric", 2), {})
    _invoke(
        handle,
        feature_id=DIVINE_SPARK_SAVE[2],
        activity_id=DIVINE_SPARK_SAVE[3],
        target_id=FOE,
        **({} if chosen is None else {"damage_type": chosen}),
    )
    assert _damage_types(live) == [dealt]


@pytest.mark.parametrize("case", [DIVINE_SPARK_SAVE, DIVINE_SPARK_HEAL])
def test_a_damage_type_the_activity_does_not_offer_is_refused(
    case: tuple[str, int, str, str],
) -> None:
    handle, live = _start(_member("cleric", 2), {})
    before = _state(live)
    _invoke(handle, feature_id=case[2], activity_id=case[3], target_id=FOE, damage_type="fire")
    assert [e.reason for e in live.event_log if isinstance(e, CastFailed)] == [
        "invalid_damage_type"
    ]
    assert _state(live) == before


def test_a_trait_choice_the_species_lacks_is_refused() -> None:
    with pytest.raises(ValueError, match="not a trait choice"):
        _member("fighter", 1, "human", ("dr:fire",))
    with pytest.raises(ValueError, match="allows 1"):
        _member("fighter", 1, "dragonborn", ("dr:fire", "dr:cold"))


def _uses_refused(handle: CombatHandle, live: _LiveCombat, **intent: Any) -> None:
    before = _state(live)
    _invoke(handle, **intent)
    assert [e.reason for e in live.event_log if isinstance(e, CastFailed)] == ["no_uses_remaining"]
    assert _state(live) == before


@pytest.mark.parametrize(
    ("species_slug", "pick", "feature_slug"),
    [("goliath", "fires-burn", "fires-burn"), ("human", None, "armor-of-shadows")],
)
def test_a_picked_feature_is_granted(
    species_slug: str, pick: str | None, feature_slug: str
) -> None:
    """A feature-choice pick (a Goliath's Giant Ancestry, an Eldritch
    Invocation) reaches the feature gate: refused for what it does, never as
    ``feature_not_granted``; the same build without the pick is refused it."""
    class_slug = "fighter" if species_slug == "goliath" else "warlock"
    for choices, reason in (
        ((pick or feature_slug,), "unsupported_activity"),
        ((), "feature_not_granted"),
    ):
        handle, live = _start(_member(class_slug, 5, species_slug, choices), {})
        _invoke(handle, feature_id=feature_slug)
        assert [e.reason for e in live.event_log if isinstance(e, CastFailed)] == [reason]


@pytest.mark.parametrize("cell", [None, cell_id(7, 0), cell_id(1, 0)])
def test_clouds_jaunt_needs_a_free_space_within_30_feet(cell: str | None) -> None:
    handle, live = _start(_member("fighter", 5, "goliath", ("clouds-jaunt",)), {})
    before = _state(live)
    _invoke(handle, feature_id="clouds-jaunt", target_zone_id=cell)
    [failed] = [e for e in live.event_log if isinstance(e, CastFailed)]
    assert failed.reason == ("out_of_range" if cell == cell_id(7, 0) else "target_invalid")
    assert _state(live) == before


@pytest.mark.parametrize(("level", "bonus"), [(1, 2), (9, 3), (16, 4)])
def test_rage_damage_and_resistance_scale_with_the_barbarian_level(level: int, bonus: int) -> None:
    """Rage: "Damage Resistance. You have Resistance to Bludgeoning, Piercing,
    and Slashing damage. Rage Damage. When you make an attack using Strength
    ... you gain a bonus to the damage that increases as you gain levels as a
    Barbarian, as shown in the Rage Damage column": +2, +3 at 9, +4 at 16."""
    handle, live = _start(_member("barbarian", level), {})
    _invoke(handle, feature_id="rage")
    _rage_bonus(bonus)(live)


@pytest.mark.parametrize(("level", "uses"), [(1, 2), (3, 3), (6, 4)])
def test_rage_has_the_uses_of_the_rages_column(level: int, uses: int) -> None:
    """ "You can enter your Rage the number of times shown for your Barbarian
    level in the Rages column": the dataset's column, 2 at 1, 3 at 3, 4 at 6.
    The last use resolves; with none left the next is refused."""
    handle, live = _start(_member("barbarian", level), {})
    _spend("rage", uses - 1)(live)
    _invoke(handle, feature_id="rage")
    assert _counter(live, "rage") == uses
    handle, live = _start(_member("barbarian", level), {})
    _spend("rage", uses)(live)
    _uses_refused(handle, live, feature_id="rage")


ALLY = "char:ally"


@pytest.mark.parametrize(("level", "die"), [(1, 6), (5, 8), (10, 10), (15, 12)])
def test_bardic_inspiration_die_grows_with_the_bard_level(level: int, die: int) -> None:
    """ "your Bardic Inspiration die, which starts as a d6" and grows with the
    Bard level (d8 at 5, d10 at 10, d12 at 15). The inspired ally fails an
    attack roll against AC 30 and adds the die: over many seeds every face
    shows, and no other."""
    ally_spec = CharacterBuildSpec(
        species_slug="human", class_slug="fighter", level=1, ability_scores=SCORES
    )
    faces = set()
    for seed in range(60):
        ally = build_party_member(
            ally_spec,
            CombatInstance(entity_id=ALLY, name="Ally", zone_id=cell_id(0, 1), initiative=15),
            loader=LOADER,
        )
        result = asyncio.run(
            start_combat(
                session_id="conformance",
                party=[_member("bard", level), ally],
                encounter=[_foe(ac=30)],
                grid_scene=GridScene(width=20, height=5),
                rng_seed=seed,
            )
        )
        handle, live = result.handle, _get_live(result.handle)
        _invoke(handle, feature_id="bardic-inspiration", target_id=ALLY)
        asyncio.run(
            submit_player_intent(handle, actor_id=HERO, intent=PlayerIntent(intent_type="pass"))
        )
        asyncio.run(
            submit_player_intent(
                handle,
                actor_id=ALLY,
                intent=PlayerIntent(
                    intent_type="attack",
                    weapon_id="unarmed-strike",
                    target_id=FOE,
                    redeem_granted_die="feature_grant:bardic-inspiration",
                ),
            )
        )
        [attack] = [e for e in live.event_log if isinstance(e, AttackRolled)]
        assert attack.natural is not None
        assert attack.modifier is not None
        # A natural 1 or 20 is a miss or a hit whatever is added: no die rolled.
        if 1 < attack.natural < 20:
            faces.add(attack.roll_total - attack.natural - attack.modifier)
    assert faces == set(range(1, die + 1))


def test_bardic_inspiration_has_uses_equal_to_the_charisma_modifier() -> None:
    """ "You can use this feature a number of times equal to your Charisma
    modifier (minimum of once)": CHA 13, one use."""
    handle, live = _start(_member("bard", 1), {})
    _spend("bardic-inspiration", 1)(live)
    _uses_refused(handle, live, feature_id="bardic-inspiration", target_id=FOE)


@pytest.mark.parametrize(("level", "uses"), [(2, 2), (6, 3), (17, 4)])
def test_wild_shape_temporary_hit_points_and_uses_scale(level: int, uses: int) -> None:
    """Wild Shape: "When you assume a Wild Shape form, you gain a number of
    Temporary Hit Points equal to your Druid level"; "You can use Wild Shape
    twice", more at the Druid levels of the dataset's Wild Shape column (3 at
    6, 4 at 17). The last use resolves; with none left the next is refused."""
    handle, live = _start(_member("druid", level), {})
    _spend("wild-shape", uses - 1)(live)
    _invoke(handle, feature_id="wild-shape", form_id="wolf")
    assert live.tracked_temp_hp[HERO] == level
    assert _counter(live, "wild-shape") == uses
    handle, live = _start(_member("druid", level), {})
    _spend("wild-shape", uses)(live)
    _uses_refused(handle, live, feature_id="wild-shape", form_id="wolf")


@pytest.mark.parametrize(("level", "uses"), [(2, 1), (17, 2)])
def test_action_surge_has_one_use_then_two_from_level_17(level: int, uses: int) -> None:
    """Action Surge: "Once you use this feature, you can't do so again until
    you finish a Short or Long Rest. Starting at level 17, you can use it twice
    before a rest". (Its "except the Magic action" and "only once on a turn"
    are pinned in ``test_c20_action_surge.py``.)"""
    handle, live = _start(_member("fighter", level), {})
    _spend("action-surge", uses - 1)(live)
    _invoke(handle, feature_id="action-surge")
    assert _hero(live).extra_actions_remaining == 1
    assert _counter(live, "action-surge") == uses
    handle, live = _start(_member("fighter", level), {})
    _spend("action-surge", uses)(live)
    _uses_refused(handle, live, feature_id="action-surge")


@pytest.mark.parametrize(
    ("choices", "modifier"),
    [
        ((), 1),
        (("skill:sleight_of_hand",), 3),
        (("skill:sleight_of_hand", "expertise:sleight_of_hand"), 5),
    ],
)
def test_fast_hands_sleight_of_hand_adds_the_proficiency_bonus(
    choices: tuple[str, ...], modifier: int
) -> None:
    """Fast Hands' "Dexterity (Sleight of Hand) check" at Rogue 3: DEX +1, plus
    the Proficiency Bonus 2 when proficient in the skill, twice that with
    Expertise; the Bonus Action is spent and the turn goes on."""
    handle, live = _start(_member("rogue", 3, choices=choices), {})
    _invoke(handle, feature_id="fast-hands", activity_id="G2QVu7o56FSQvuhy")
    _all(_checked("dex", "slt", modifier), _paid("bonus_action"))(live)


CUNNING_HIDE = {"feature_id": "cunning-action", "activity_id": "NiI5qEhg9TepZxMh"}
CUNNING_DASH = {"feature_id": "cunning-action", "activity_id": "NtS3iThuWWwm8O62"}


def test_cunning_action_hide_takes_the_bonus_action() -> None:
    """Cunning Action: "you can take one of the following actions as a Bonus
    Action: Dash, Disengage, or Hide". After the Hide, a Dash on the same
    Bonus Action is refused; with the Bonus Action already spent, the Hide is
    refused before any check is rolled."""
    cover = {"cover_cells": {cell_id(0, 0): "three_quarters"}}
    handle, live = _start(_member("rogue", 2), cover)
    _invoke(handle, **CUNNING_HIDE)
    assert not _hero(live).bonus_action_available
    with pytest.raises(IntentRejectedError, match="no Bonus Action"):
        _invoke(handle, **CUNNING_DASH)
    handle, live = _start(_member("rogue", 2), cover)
    _invoke(handle, **CUNNING_DASH)
    mark = len(live.event_log)
    with pytest.raises(IntentRejectedError, match="no Bonus Action"):
        _invoke(handle, **CUNNING_HIDE)
    assert not any(isinstance(e, CheckRolled) for e in live.event_log[mark:])
    assert not _hero(live).hide_attempted_this_turn


LOW_WISDOM = {6: -2, 8: -1}


@pytest.mark.parametrize("wisdom", [6, 8])
def test_wholeness_of_body_restores_at_least_one_hit_point(wisdom: int) -> None:
    """Wholeness of Body: "You regain a number of Hit Points equal to the
    number rolled plus your Wisdom modifier (minimum of 1 Hit Point
    regained)." A Monk 6 (a d8) with WIS 6 or 8 rolls d8 - 2 or d8 - 1: every
    total below 1 regains 1, and the monk never loses a Hit Point."""
    scores = SCORES.model_copy(update={"wisdom": wisdom})
    amounts = set()
    for seed in range(60):
        result = asyncio.run(
            start_combat(
                session_id="conformance",
                party=[_member("monk", 6, scores=scores)],
                encounter=[_foe()],
                grid_scene=GridScene(width=20, height=5),
                rng_seed=seed,
            )
        )
        live = _get_live(result.handle)
        _invoke(result.handle, **WHOLENESS)
        [heal] = [e for e in live.event_log if isinstance(e, HealingApplied)]
        amounts.add(heal.amount)
        assert live.tracked_hp[HERO] == 5 + heal.amount
    assert amounts == set(range(1, 8 + LOW_WISDOM[wisdom] + 1))


def test_a_heal_with_a_negative_total_restores_nothing() -> None:
    """Divine Spark's heal, "Roll 1d8 and add your Wisdom modifier", names no
    minimum: a WIS 6 cleric's 1d8 - 2 can total -1 or 0, which restores no
    Hit Points and never takes any away."""
    scores = SCORES.model_copy(update={"wisdom": 6})
    amounts = set()
    for seed in range(60):
        result = asyncio.run(
            start_combat(
                session_id="conformance",
                party=[_member("cleric", 2, scores=scores)],
                encounter=[_foe(hp_current=10)],
                grid_scene=GridScene(width=20, height=5),
                rng_seed=seed,
            )
        )
        live = _get_live(result.handle)
        _invoke(
            result.handle,
            **dict(zip(("feature_id", "activity_id"), DIVINE_SPARK_HEAL[2:], strict=True)),
            target_id=FOE,
        )
        [heal] = [e for e in live.event_log if isinstance(e, HealingApplied)]
        amounts.add(heal.amount)
        assert live.tracked_hp[FOE] == 10 + heal.amount
    assert amounts == set(range(0, 7))


def test_one_exhalation_per_attack_action() -> None:
    """Breath Weapon: "you can replace one of your attacks with an exhalation".
    A Fighter 5's second exhalation in the same Attack action is refused with
    nothing spent; its second attack is still a weapon attack."""
    handle, live = _dragonborn(5)
    _invoke(handle, **BREATH_CONE)
    before = _state(live)
    mark = len(live.event_log)
    _invoke(handle, **BREATH_CONE)
    assert [e.reason for e in live.event_log[mark:] if isinstance(e, CastFailed)] == [
        "no_action_economy"
    ]
    assert _state(live) == before
    _strike(handle)
    assert any(isinstance(e, AttackRolled) for e in live.event_log[mark:])


def test_action_surge_attack_action_may_hold_another_exhalation() -> None:
    """Action Surge: "you can take one additional action". That action can be
    another Attack action, whose own attacks one exhalation may replace: one
    exhalation in each, and a second in the surged one is refused."""
    handle, live = _dragonborn(5)
    _invoke(handle, feature_id="action-surge")
    _invoke(handle, **BREATH_CONE)
    _strike(handle)
    _invoke(handle, **BREATH_CONE)
    assert not [e for e in live.event_log if isinstance(e, CastFailed)]
    assert _counter(live, "breath-weapon") == 2
    before = _state(live)
    _invoke(handle, **BREATH_CONE)
    assert [e.reason for e in live.event_log if isinstance(e, CastFailed)] == ["no_action_economy"]
    assert _state(live) == before


def test_each_attack_action_holds_its_own_exhalation() -> None:
    """ "When you take the Attack action on your turn, you can replace one of
    your attacks with an exhalation": the limit is per Attack action. A
    Fighter 5 breathes on turn 1; on turn 2 it attacks, then breathes in the
    same Attack action; on turn 3 its first exhalation resolves too."""
    handle, live = _dragonborn(5)
    _invoke(handle, **BREATH_CONE)
    _pass_round(handle, live)
    _strike(handle)
    _invoke(handle, **BREATH_CONE)
    _pass_round(handle, live)
    _invoke(handle, **BREATH_CONE)
    assert not [e for e in live.event_log if isinstance(e, CastFailed)]
    assert _counter(live, "breath-weapon") == 3
    assert sum(isinstance(e, SaveRolled) for e in live.event_log) == 3
