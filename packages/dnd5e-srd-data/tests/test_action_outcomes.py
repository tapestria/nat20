"""What a stat-block action does beyond its damage, as the bundled monsters carry
it: read from the action's own text, whole sentences or none."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import dnd5e_srd_data
from dnd5e_srd_data import ActionOutcome, ActionTarget, BundledAssetLoader, Monster, MonsterAction
from tools.translators.action_outcome import action_outcome, action_target

LOADER = BundledAssetLoader()
MONSTERS = [
    Monster.model_validate_json(path.read_text(encoding="utf-8"))
    for path in sorted((Path(dnd5e_srd_data.__file__).parent / "canonical/monsters").glob("*.json"))
]
CONDITIONS = [
    "blinded",
    "charmed",
    "deafened",
    "frightened",
    "grappled",
    "incapacitated",
    "paralyzed",
    "petrified",
    "poisoned",
    "prone",
    "restrained",
    "stunned",
    "unconscious",
]


def _action(slug: str, name: str) -> MonsterAction:
    monster = LOADER.get_monster(slug)
    assert monster is not None
    return next(a for a in [*monster.actions, *monster.legendary_actions] if a.slug == name)


def _outcome(slug: str, name: str) -> ActionOutcome:
    outcome = _action(slug, name).outcome
    assert outcome is not None
    return outcome


@pytest.mark.parametrize(
    ("slug", "name", "conditions"),
    [
        # "If the target is a Medium or smaller creature, it has the Prone condition."
        ("wolf", "bite", [{"condition": "prone", "max_size": "medium"}]),
        # "it has the Grappled condition (escape DC 12). While Grappled, the target
        # has the Restrained condition."
        (
            "crocodile",
            "bite",
            [{"condition": "grappled", "with_it": ["restrained"], "max_size": "medium"}],
        ),
        # "(escape DC 11) from one of two claws"
        ("giant-crab", "claw", [{"condition": "grappled", "max_size": "medium", "at_most": 2}]),
        # "(escape DC 14) from one of four tentacles", which its Strength wouldn't give.
        (
            "aboleth",
            "tentacle",
            [{"condition": "grappled", "max_size": "large", "at_most": 4, "escape_dc": 14}],
        ),
        # Aimed at "one Large or smaller creature the behir can see within 5 feet".
        (
            "behir",
            "constrict",
            [{"condition": "grappled", "with_it": ["restrained"], "max_size": "large"}],
        ),
        # "until the start of the wyvern's next turn"
        ("wyvern", "sting", [{"condition": "poisoned", "lasts": "source_turn_start"}]),
        # "until the end of the mummy's next turn"
        ("mummy", "dreadful-glare", [{"condition": "frightened", "lasts": "source_turn_end"}]),
        # "At the end of each of its turns, the target repeats the save ... After 1
        # minute, it succeeds automatically."
        (
            "quasit",
            "scare",
            [{"condition": "frightened", "minutes": 1, "repeats_save": "each_turn"}],
        ),
        # "First Failure ... Second Failure: the Petrified condition instead"
        (
            "basilisk",
            "petrifying-gaze",
            [
                {
                    "condition": "restrained",
                    "repeats_save": "once",
                    "then": {"condition": "petrified"},
                }
            ],
        ),
        # "While Grappled, the target has the Restrained condition and can't be
        # targeted by the giant crocodile's Tail."
        (
            "giant-crocodile",
            "bite",
            [
                {
                    "condition": "grappled",
                    "with_it": ["restrained"],
                    "max_size": "large",
                    "spared_from": "tail",
                }
            ],
        ),
    ],
)
def test_a_condition_carries_its_limits(slug: str, name: str, conditions: list[object]) -> None:
    outcome = _outcome(slug, name)
    assert [
        c.model_dump(mode="json", exclude_defaults=True, exclude_none=True)
        for c in outcome.conditions
    ] == conditions
    assert outcome.save is None
    assert outcome.text == []


def test_a_hit_can_force_a_save_on_some_creatures() -> None:
    """SRD 5.2 Ghoul, Claw: "If the target is a creature that isn't an Undead or
    elf, it is subjected to the following effect." """
    outcome = _outcome("ghoul", "claw")
    assert outcome.save is not None
    assert (outcome.save.except_types, outcome.save.except_species) == (["undead"], ["elf"])
    forced = next(
        a for a in _action("ghoul", "claw").activities if a.id == outcome.save.activity_id
    )
    assert forced.kind == "save"
    assert [(c.condition, c.lasts) for c in outcome.conditions] == [
        ("paralyzed", "target_turn_end")
    ]


def test_a_cockatrices_second_failure_petrifies_for_a_day() -> None:
    """SRD 5.2 Cockatrice, Petrifying Bite: "the Petrified condition, instead of the
    Restrained condition, for 24 hours"."""
    [restrained] = _outcome("cockatrice", "petrifying-bite").conditions
    assert restrained.condition == "restrained"
    assert restrained.then is not None
    assert (restrained.then.condition, restrained.then.minutes) == ("petrified", 24 * 60)


def test_what_no_field_states_stays_text() -> None:
    """A charge the engine doesn't judge gives no condition; its rule is kept."""
    outcome = _outcome("boar", "gore")
    assert outcome.conditions == []
    [rule] = outcome.text
    assert "straight toward it" in rule


@pytest.mark.parametrize(
    ("slug", "name", "most"),
    [("incubus", "nightmare", 20), ("sea-hag", "death-glare", 20), ("solar", "slaying-bow", 100)],
)
def test_text_that_stands_in_for_the_damage_says_for_whom(slug: str, name: str, most: int) -> None:
    """ "If the target has 20 Hit Points or fewer, it drops to 0 Hit Points.
    Otherwise, the target takes 13 (3d8) Psychic damage." """
    outcome = _outcome(slug, name)
    assert outcome.hp_at_most == most
    [instead] = outcome.text
    assert f"{most} Hit Points or fewer" in instead


def test_text_of_the_second_failure_is_kept_apart() -> None:
    outcome = _outcome("young-brass-dragon", "sleep-breath")
    assert [c.then.condition for c in outcome.conditions if c.then] == ["unconscious"]
    assert outcome.text == []
    [ends] = outcome.then_text
    assert ends.startswith("This effect ends for the target if it takes damage")


def test_no_kept_text_tells_of_the_damage_dealt() -> None:
    dealt = [
        (monster.slug, action.slug)
        for monster in MONSTERS
        for action in [*monster.actions, *monster.legendary_actions]
        if action.outcome
        and re.search(r"\b[Oo]therwise\b[^.]*damage\.", " ".join(action.outcome.text))
    ]
    assert dealt == []


@pytest.mark.parametrize(
    ("slug", "name", "target"),
    [
        ("behir", "swallow", ActionTarget(has_any=["grappled"], from_it=True)),
        ("succubus", "draining-kiss", ActionTarget(has_any=["charmed"], from_it=True)),
        ("sea-hag", "death-glare", ActionTarget(has_any=["frightened"])),
        ("elephant", "trample", ActionTarget(has_any=["prone"])),
        # "The toad swallows a Medium or smaller target it is grappling."
        ("giant-toad", "swallow", ActionTarget(has_any=["grappled"], from_it=True)),
        ("will-o-wisp", "consume-life", ActionTarget(at_zero_hp=True)),
        ("wolf", "bite", None),
    ],
)
def test_some_actions_need_a_creature_in_a_certain_state(
    slug: str, name: str, target: ActionTarget | None
) -> None:
    assert _action(slug, name).only_against == target


def test_no_condition_an_action_names_is_lost() -> None:
    """Each condition the text of an attack or a save gives is in a field, or in
    the text that is kept."""
    lost = []
    typed = 0
    for monster in MONSTERS:
        for action in [*monster.actions, *monster.legendary_actions]:
            if not any(a.kind in ("attack", "save") for a in action.activities):
                continue
            outcome = action.outcome or ActionOutcome()
            typed += bool(outcome.conditions)
            kept = " ".join([*outcome.text, *outcome.then_text]).lower()
            for condition in outcome.conditions:
                kept += " ".join(["", condition.condition, *condition.with_it])
                kept += f" {condition.then.condition}" if condition.then else ""
            if action.only_against:
                kept += " ".join(action.only_against.has_any)
            for given in re.findall(
                r"Reference\[(\w+)[^\]]*\][^.]{0,40}condition", action.description
            ):
                if given.lower() in CONDITIONS and given.lower() not in kept:
                    lost.append((monster.slug, action.slug, given))
    assert lost == []
    assert typed == 129


def test_the_bundled_monsters_carry_what_the_translator_reads() -> None:
    for monster in MONSTERS:
        for action in [*monster.actions, *monster.legendary_actions]:
            assert action.outcome == action_outcome(action.description, action.activities)
            assert action.only_against == action_target(action.description, action.activities)


def test_an_action_without_any_of_it_leaves_the_fields_out() -> None:
    assert {"outcome", "only_against"}.isdisjoint(_action("commoner", "club").model_dump())
