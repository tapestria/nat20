"""How a creature gets free of each spell before its duration is over, as the bundled
spells carry it: read from the spell's own text."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import dnd5e_srd_data
from dnd5e_srd_data import Spell
from tools.translators.foundry import _CONCENTRATION_CORRECTIONS
from tools.translators.spell_ending import _plain, spell_ending

SPELLS = {
    path.stem: Spell.model_validate_json(path.read_text(encoding="utf-8"))
    for path in sorted((Path(dnd5e_srd_data.__file__).parent / "canonical/spells").glob("*.json"))
}

ATHLETICS = {"ability": "str", "skill": "ath"}
INVESTIGATION = {"ability": "int", "skill": "inv"}


def _each_turn(ability: str, **more: Any) -> dict[str, Any]:
    return {"save": {"ability": ability, "when": ["turn_end"], **more}}


#: Every spell with a way out: the effects it is from, and the way.
ENDINGS: dict[str, tuple[set[str], dict[str, Any]]] = {
    # "At the end of each of its turns, the target repeats the save, ending the spell on
    # itself on a success", or the same in other words.
    "blindness-deafness": ({"Blindness", "Deafness"}, _each_turn("con")),
    "confusion": ({"Confused"}, _each_turn("wis")),
    "hold-monster": ({"Paralyzed"}, _each_turn("wis")),
    "hold-person": ({"Paralyzed"}, _each_turn("wis")),
    "power-word-stun": ({"Stunned"}, _each_turn("con")),
    "ray-of-enfeeblement": ({"Enervated"}, _each_turn("con")),
    "slow": ({"Slowed"}, _each_turn("wis")),
    "sunburst": ({"Blinded"}, _each_turn("con")),
    # "On a failed save, it takes 5d10 Psychic damage", "it takes the Psychic damage again".
    "weird": (
        {"Frightening Terrors"},
        _each_turn("wis", failure_damage_activity="nuStSySOEkwOUnXf"),
    ),
    "phantasmal-killer": (
        {"Fears Manifested"},
        _each_turn("wis", failure_damage_activity="dnd5eactivity000"),
    ),
    # "At the end of each of its turns and each time it takes damage, it makes another
    # Wisdom saving throw. The target has Advantage on the save if the save is triggered
    # by damage."
    "hideous-laughter": (
        {"Uncontrollable Laughter"},
        {
            "save": {
                "ability": "wis",
                "when": ["turn_end", "damage"],
                "advantage_on_damage": True,
            }
        },
    ),
    # "If it successfully saves against this spell three times, the spell ends."
    "contagion": (
        {
            f"Infected ({ability})"
            for ability in (
                "Strength",
                "Dexterity",
                "Constitution",
                "Intelligence",
                "Wisdom",
                "Charisma",
            )
        },
        _each_turn("con", of_three=True),
    ),
    "flesh-to-stone": (
        {"Turning to Stone"},
        _each_turn("con", of_three=True, failure_condition="petrified"),
    ),
    # "until the end of its next turn, at which point it must repeat the save. If the
    # target fails the second save, the target has the Unconscious condition for the
    # duration. The spell ends on a target if it takes damage or someone within 5 feet of
    # it takes an action to shake it out of the spell's effect."
    "sleep": (
        {"Sleeping"},
        {
            "save": {
                "ability": "wis",
                "when": ["next_turn_end"],
                "failure_condition": "unconscious",
            },
            "ends_on_damage": "any",
            "by_others": True,
        },
    ),
    # "If the creature ends its turn in a space where it doesn't have line of sight to
    # you, the creature makes a Wisdom saving throw."
    "fear": ({"Fear"}, {"save": {"ability": "wis", "when": ["turn_end_out_of_sight"]}}),
    # "Whenever the target takes damage, it repeats the save".
    "dominate-beast": ({"Dominated"}, {"save": {"ability": "wis", "when": ["damage"]}}),
    "dominate-monster": ({"Dominated"}, {"save": {"ability": "wis", "when": ["damage"]}}),
    "dominate-person": ({"Dominated"}, {"save": {"ability": "wis", "when": ["damage"]}}),
    # "the target can take an action to collect itself and repeat the save".
    "irresistible-dance": (
        {"Irresistible Dance"},
        {"save": {"ability": "wis", "when": ["action"]}},
    ),
    # "can take an action to make a Strength (Athletics) check against your spell save DC",
    # which frees the creature and leaves the plants, the webs, the tentacles.
    "black-tentacles": ({"Restrained"}, {"check": ATHLETICS, "spell_goes_on": True}),
    "entangle": ({"Restrained"}, {"check": ATHLETICS, "spell_goes_on": True}),
    "web": ({"Restrained"}, {"check": ATHLETICS, "spell_goes_on": True}),
    "freezing-sphere": ({"Trapped in Ice"}, {"check": ATHLETICS}),
    # "The target or a creature within reach of it can take an action to make a ... check".
    "ensnaring-strike": ({"Ensnared"}, {"check": ATHLETICS, "by_others": True}),
    # "requiring a DC 20 Strength (Athletics) check as an action to escape".
    "earthquake": (
        {"Buried in Rubble"},
        {"check": ATHLETICS | {"dc": 20}, "spell_goes_on": True},
    ),
    # "The target can take a Study action".
    "maze": ({"Banished"}, {"check": INVESTIGATION | {"dc": 20}}),
    "phantasmal-force": ({"Seeing Illusions"}, {"check": INVESTIGATION}),
    # "if it takes any damage or if another creature takes an action to shake it awake".
    "eyebite": ({"Asleep"}, {"ends_on_damage": "any", "by_others": True, "spell_goes_on": True}),
    "hypnotic-pattern": ({"Hypnotized"}, {"ends_on_damage": "any", "by_others": True}),
    "symbol": ({"Sleeping"}, {"ends_on_damage": "any", "by_others": True}),
    # "ends if the target takes damage".
    "calm-emotions": ({"Indifference"}, {"ends_on_damage": "any", "spell_goes_on": True}),
    "modify-memory": ({"Memory Modification"}, {"ends_on_damage": "any"}),
    "sequester": ({"Sequestered"}, {"ends_on_damage": "any"}),
    # "until you or your allies deal damage to the target".
    "animal-friendship": ({"Charmed"}, {"ends_on_damage": "casters_side"}),
    "charm-monster": ({"Charmed"}, {"ends_on_damage": "casters_side"}),
    "charm-person": ({"Charmed"}, {"ends_on_damage": "casters_side"}),
    "mass-suggestion": ({"Charmed"}, {"ends_on_damage": "casters_side"}),
    "suggestion": ({"Pursuing Suggestion"}, {"ends_on_damage": "casters_side"}),
}


def test_every_spell_with_a_way_out_carries_it() -> None:
    read = {}
    for slug, spell in SPELLS.items():
        if spell.ending is not None:
            names = {e.name for e in spell.passive_effects if e.id in spell.ending.effects}
            assert len(names) == len(spell.ending.effects)
            read[slug] = (
                names,
                spell.ending.model_dump(exclude_defaults=True, exclude={"effects"}),
            )
    assert read == ENDINGS


def test_the_bundled_spells_carry_what_the_translator_reads() -> None:
    for spell in SPELLS.values():
        assert spell.ending == spell_ending(
            spell.description,
            spell.activities,
            spell.passive_effects,
            concentration=spell.concentration,
        )


def test_a_spell_without_a_way_out_leaves_the_field_out() -> None:
    assert "ending" not in SPELLS["banishment"].model_dump()
    assert "ending" in SPELLS["web"].model_dump()


#: Spells that leave an effect and speak of a later save or check no field states, and why.
UNSTATED = {
    "antipathy-sympathy": "the save comes more than 120 feet away from the target",
    "befuddlement": "the save comes every 30 days",
    "bestow-curse": "the save decides about one turn and ends nothing",
    "compulsion": "the save comes after moving in the direction the caster designates",
    "searing-smite": "the save comes at the start of a turn, after the fire's damage",
    "spirit-guardians": "the save is against the spirits' damage and ends nothing",
    "disguise-self": "the check sees through somebody else's disguise",
    "seeming": "the check sees through somebody else's disguise",
}

_LATER = re.compile(
    r"repeats? the sav|makes? another \w+ sav|(?:start|end) of (?:each|every).*sav"
    r"|sav.*(?:start|end) of (?:each|every)|ends its turn.*sav|action.*\) check"
)


def test_every_other_later_save_or_check_is_known() -> None:
    left = {
        slug
        for slug, spell in SPELLS.items()
        if spell.passive_effects
        and slug not in ENDINGS
        and any(
            _LATER.search(sentence)
            for sentence in re.split(r"(?<=\.)\s+", _plain(spell.description))
        )
    }
    assert left == set(UNSTATED)


def test_concentration_is_what_the_srd_prints() -> None:
    """SRD 5.2 Hypnotic Pattern and Resilient Sphere: "Duration: Concentration, up to 1
    minute"."""
    text = (Path(__file__).parent / "oracle/srd_entries_text.md").read_text(encoding="utf-8")
    printed = dict(
        re.findall(r"^#### (.+?)\n(?:(?!^####).*\n)*?\*\*Duration:\*\* (.+)", text, re.M)
    )
    checked = {
        spell.slug: "Concentration" in printed[spell.name]
        for spell in SPELLS.values()
        if spell.name in printed
    }
    assert len(checked) > 320
    assert checked == {slug: SPELLS[slug].concentration for slug in checked}
    assert all(checked[slug] for slug in _CONCENTRATION_CORRECTIONS)
