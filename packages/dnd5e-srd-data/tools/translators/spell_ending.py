"""How a creature gets free of a spell before its duration is over, read from the
spell's text: the save it repeats, the check it can take an action to make, damage,
or somebody who shakes it awake.

Upstream has no field for any of it. Every pattern below is about the creature the
spell is on, so a check to see through somebody's disguise or to notice a glyph is not
read. ``tests/test_spell_endings.py`` lists what is read for every spell, and the
spells whose text has such a sentence that no field states.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Final

from dnd5e_srd_data.schema.common import Activity, PassiveEffect, SaveActivity
from dnd5e_srd_data.schema.spell import EscapeCheck, RepeatedSave, SpellEnding

_ABILITIES = {
    "str": "Strength",
    "dex": "Dexterity",
    "con": "Constitution",
    "int": "Intelligence",
    "wis": "Wisdom",
    "cha": "Charisma",
}
_SKILLS = {"ath": "Athletics", "inv": "Investigation", "arc": "Arcana"}
_TOKEN = re.compile(r"\[\[/(?P<roll>save|check|damage) (?P<how>[^\]]*)\]\]")
_REFERENCE = re.compile(r"&(?:amp;)?Reference\[(?P<name>\w+)[^\]]*\](?:\{\w+\})?")

_TURN_END = re.compile(
    r"\b(?:repeats? the sav|makes (?:another|a) \w+ sav).*at the end of each of its turns"
    r"|[Aa]t the end of each of its turns.*(?:repeats the sav|makes another \w+ sav)"
)
_NEXT_TURN_END = re.compile(r"until the end of its next turn, at which point it must repeat")
_OUT_OF_SIGHT = re.compile(
    r"ends its turn in a space where it doesn't have line of sight to you, .* makes a \w+ sav"
)
_ON_DAMAGE = re.compile(
    r"Whenever the target takes damage, it repeats the save"
    r"|and each time it takes damage, it makes another \w+ sav"
)
_BY_ACTION = re.compile(r"the target can take an action to collect itself and repeat the save")
_BETTER_ON_DAMAGE = re.compile(r"Advantage on the save if the save is triggered by damage")
_OF_THREE = re.compile(r"successfully saves against this spell three times|gets three successes")
_HURT_AGAIN = re.compile(r"On a failed save, it takes (?:the \w+ damage again|(?P<dice>\d+d\d+) )")
_WORSE = re.compile(
    r"(?:fails the second save|fails its saves three times), .*has the (?P<condition>\w+) condition"
)

_CHECK = re.compile(
    r"(?:(?:A (?:Restrained|trapped) creature|A creature Restrained by the webs"
    r"|The target(?: or a creature within reach of it)?)"
    r" can take an? (?:Study )?action to |requiring a DC 20 .* as an action to escape)"
)
_ROLLED = re.compile(r"(?:DC (?P<dc>\d+) )?(?P<ability>\w+) \((?P<skill>\w+)\) check")

_ENDS_ON_DAMAGE = re.compile(
    r"(?:wakes up|awakens|[Ss]pell (?:also )?ends.*|indifference ends) if (?:it|the target)"
    r" takes (?:any )?damage"
    r"|If it takes any damage .*, this spell ends"
)
_ENDS_ON_THEIR_DAMAGE = re.compile(
    r"until you or your allies (?:deal damage to (?:the target|it)|damage it)"
    r"|If you or one of your allies deals damage to the target, the spells? ends"
)
_SHAKEN = re.compile(
    r"\b(?:another creature|someone(?: else| within 5 feet of it)?) (?:takes|uses) an action to"
    r" shake"
)
_SPELL_ENDS = re.compile(
    r"(?<!until )(?<![Ww]hen )[Tt]h(?:e|is) spell (?:also )?ends|ending the spell"
)

#: Effects upstream lists beside the failure's, which the text gives on a success.
_ON_A_SUCCESS: Final = {"yril8uhQgO1dR507"}  # Ray of Enfeeblement: Brief Enfeeblement


def _plain(raw: str) -> str:
    def said(match: re.Match[str]) -> str:
        if match["roll"] == "damage":
            return match["how"].split()[0]
        how = dict(part.split("=", 1) for part in match["how"].split() if "=" in part)
        ability = _ABILITIES[how["ability"]]
        if match["roll"] == "save":
            return f"{ability} saving throw" if "format" in how else ability
        dc = f"DC {how['dc']} " if how.get("dc", "").isdigit() else ""
        return f"{dc}{ability} ({_SKILLS.get(how.get('skill', ''), 'other')})"

    return _REFERENCE.sub(r"\g<name>", _TOKEN.sub(said, raw)).replace("’", "'")


def _code(of: dict[str, str], name: str) -> str:
    return next(code for code, word in of.items() if word == name)


def _failure_effects(
    activities: Sequence[Activity], effects: Sequence[PassiveEffect]
) -> list[PassiveEffect]:
    given = {
        ref.id
        for activity in activities
        for ref in getattr(activity, "effects", ())
        if not ref.on_save
    }
    return [e for e in effects if e.id in given and e.id not in _ON_A_SUCCESS]


def _held(said: str, before: str, effects: list[PassiveEffect]) -> list[str]:
    """The ids of the effects the sentence ``said`` is about: those it names, by the
    effect's name or its condition; for "It wakes up", those the sentence ``before``
    names; else all."""
    for sentence in (said, before if said.startswith(("It ", "A creature awakens")) else ""):
        words = {word.lower() for word in re.findall(r"\w+", sentence)}
        named = [e.id for e in effects if words & {e.name.lower(), *e.statuses}]
        if named:
            return named
    return [e.id for e in effects]


def _repeated_save(paragraph: str, sentence: str, activities: Sequence[Activity]) -> Any:
    moments = {
        "turn_end": _TURN_END,
        "next_turn_end": _NEXT_TURN_END,
        "turn_end_out_of_sight": _OUT_OF_SIGHT,
        "damage": _ON_DAMAGE,
        "action": _BY_ACTION,
    }
    when = [moment for moment, said in moments.items() if said.search(sentence)]
    if not when:
        return None
    saves = [a for a in activities if isinstance(a, SaveActivity)]
    named = re.search(rf"\b({'|'.join(_ABILITIES.values())}) sav", sentence)
    ability = _code(_ABILITIES, named[1]) if named else saves[0].save.ability[0]
    hurt = _HURT_AGAIN.search(paragraph)
    worse = _WORSE.search(paragraph)
    again = [a for a in saves if hurt and _dice(a) == (hurt["dice"] or _dice(a))]
    return RepeatedSave(
        ability=ability,
        when=when,
        advantage_on_damage=_BETTER_ON_DAMAGE.search(paragraph) is not None,
        of_three=_OF_THREE.search(paragraph) is not None,
        failure_damage_activity=again[0].id if again else None,
        failure_condition=worse["condition"].lower() if worse else None,
    )


def _dice(activity: SaveActivity) -> str:
    return "+".join(f"{part.number}d{part.denomination}" for part in activity.damage.parts)


def _escape_check(sentence: str, after: str) -> EscapeCheck | None:
    if not _CHECK.search(sentence):
        return None
    # Maze has the roll in the sentence after: "When it does so, it makes a DC 20 ...".
    rolled = _ROLLED.search(sentence) or _ROLLED.search(after)
    if rolled is None:
        return None
    return EscapeCheck(
        ability=_code(_ABILITIES, rolled["ability"]),
        skill=_code(_SKILLS, rolled["skill"]),
        dc=int(rolled["dc"]) if rolled["dc"] else None,
    )


def _ending_damage(sentence: str) -> str | None:
    if _ENDS_ON_DAMAGE.search(sentence):
        return "any"
    return "casters_side" if _ENDS_ON_THEIR_DAMAGE.search(sentence) else None


def spell_ending(
    description: str,
    activities: Sequence[Activity],
    passive_effects: Sequence[PassiveEffect],
    *,
    concentration: bool,
) -> SpellEnding | None:
    effects = _failure_effects(activities, passive_effects)
    if not effects:
        return None
    found: dict[str, Any] = {}
    for paragraph in _plain(description).split("\n\n"):
        sentences = ["", *re.split(r"(?<=\.)\s+", paragraph.strip()), ""]
        for before, said, after in zip(sentences, sentences[1:], sentences[2:], strict=False):
            read = {
                "save": _repeated_save(paragraph, said, activities),
                "check": _escape_check(said, after),
                "ends_on_damage": _ending_damage(said),
                "by_others": _SHAKEN.search(said) is not None
                or " or a creature within reach of it can take an action to make" in said,
            }
            if any(read.values()):
                found |= {name: value for name, value in read.items() if value}
                found["effects"] = _held(said, before, effects)
                found["spell_goes_on"] = concentration and not _SPELL_ENDS.search(paragraph)
    return SpellEnding(**found) if found else None
