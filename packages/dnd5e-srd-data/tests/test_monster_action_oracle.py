"""Every SRD 5.2 monster action resolves to the numbers its stat block prints.

``tests/oracle/srd_monster_action_oracle.json`` holds each action's printed
distances, to-hit, first damage roll and save DCs ("Melee Attack Roll: +4 ... 5 (1d6 + 2)",
"Constitution Saving Throw: DC 14"). Canonical carries no printed totals: a
reader derives them from the ability the action names, the ability scores and the
Proficiency Bonus. This derives them the same way and compares, so an action that
names the wrong ability fails here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dnd5e_srd_data import BundledAssetLoader
from dnd5e_srd_data.schema.common import AttackActivity, SaveActivity
from dnd5e_srd_data.schema.monster import Monster, MonsterAction

_ORACLES = Path(__file__).parent / "oracle"
_ORACLE: dict[str, dict[str, dict[str, Any]]] = json.loads(
    (_ORACLES / "srd_monster_action_oracle.json").read_text("utf-8")
)

#: The Giant Frog's Bite prints "+3 ... 5 (1d6 + 2)" with Strength 12 (+1) and
#: Proficiency Bonus 2: no ability gives both numbers, and canonical keeps the
#: Strength the to-hit agrees with.
_PRINTED_DAMAGE_DISAGREES = {("giant-frog", "bite")}

_LOADER = BundledAssetLoader()


def _rows(key: str) -> list[tuple[str, str]]:
    return [
        (slug, action)
        for slug, actions in _ORACLE.items()
        if _LOADER.get_monster(slug) is not None
        for action, printed in actions.items()
        if key in printed
    ]


def _action(slug: str, action_slug: str) -> tuple[Monster, MonsterAction]:
    monster = _LOADER.get_monster(slug)
    assert monster is not None
    everything = (*monster.actions, *monster.legendary_actions, *monster.special_abilities)
    return monster, next(a for a in everything if a.slug == action_slug)


def _modifier(monster: Monster, ability: str) -> int:
    return 0 if ability == "none" else (getattr(monster.ability_scores, ability) - 10) // 2


def test_a_monster_adds_what_its_stat_block_prints_to_initiative() -> None:
    """ "Initiative +12 (22)" of a Lich with Dexterity 16."""
    printed = json.loads((_ORACLES / "srd_monster_initiative_oracle.json").read_text("utf-8"))
    ours = {slug: _LOADER.get_monster(slug) for slug in _LOADER.list_slugs("monsters")}
    assert {
        slug: (monster.initiative_bonus, printed[slug])
        for slug, monster in ours.items()
        if monster is not None and slug in printed and monster.initiative_bonus != printed[slug]
    } == {}
    assert len(printed.keys() & ours.keys()) == 330
    # A stat block without the line, such as the ones that spells make.
    for slug, monster in ours.items():
        assert monster is not None
        if slug not in printed:
            assert monster.initiative_bonus == _modifier(monster, "dex"), slug


def test_the_oracle_covers_the_roster() -> None:
    assert len(_rows("to_hit")) >= 418
    assert len(_rows("save_dcs")) >= 180


@pytest.mark.parametrize(("slug", "action_slug"), _rows("to_hit"))
def test_an_attack_matches_its_printed_numbers(slug: str, action_slug: str) -> None:
    printed = _ORACLE[slug][action_slug]
    monster, action = _action(slug, action_slug)
    attack = next(a for a in action.activities if isinstance(a, AttackActivity))
    default = "dex" if attack.attack.type.value == "ranged" else "str"
    modifier = _modifier(monster, attack.attack.ability or default)
    assert modifier + monster.proficiency_bonus == printed["to_hit"]

    if printed.get("dice") is None or (slug, action_slug) in _PRINTED_DAMAGE_DISAGREES:
        return
    # A few attacks ship a blank base part ahead of their dice, and a reader
    # adds the ability modifier only to a base that rolls dice.
    part = next(p for p in attack.damage.parts if p.number)
    assert f"{part.number}d{part.denomination}" == printed["dice"]
    flat = part.bonus.replace("@abilities.dex.mod", str(_modifier(monster, "dex")))
    base = modifier if attack.damage.include_base and attack.damage.parts[0].number else 0
    assert base + int(flat or 0) == printed["damage_bonus"]


@pytest.mark.parametrize(("slug", "action_slug"), _rows("save_dcs"))
def test_a_save_matches_its_printed_dc(slug: str, action_slug: str) -> None:
    monster, action = _action(slug, action_slug)
    for activity in action.activities:
        if not isinstance(activity, SaveActivity):
            continue
        dc = activity.save.dc
        if dc.calculation:
            ability = (
                monster.spellcasting_ability if dc.calculation == "spellcasting" else dc.calculation
            )
            assert ability is not None
            stated = 8 + monster.proficiency_bonus + _modifier(monster, ability)
        else:
            stated = sum(
                monster.proficiency_bonus if term == "@prof" else int(term)
                for term in dc.formula.split(" + ")
            )
        assert stated in _ORACLE[slug][action_slug]["save_dcs"]


@pytest.mark.parametrize(("slug", "action_slug"), _rows("feet"))
def test_an_attack_goes_as_far_as_it_prints(slug: str, action_slug: str) -> None:
    """ "reach 10 ft. or range 30/120 ft." The reach beside a range is 5 feet where
    upstream doesn't say."""
    _, action = _action(slug, action_slug)
    attack = next(a for a in action.activities if isinstance(a, AttackActivity))
    reach, far, long = _ORACLE[slug][action_slug]["feet"]
    ours = attack.range
    if attack.attack.type.value == "melee":
        assert [int(ours.value or 5), None, None] == [reach, far, long]
        return
    thrown = int(ours.reach or 5) if attack.attack.type.value == "" else None
    assert [thrown, int(ours.value or 0), ours.long and int(ours.long)] == [reach, far, long]
