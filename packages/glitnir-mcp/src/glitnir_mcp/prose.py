"""SRD descriptions as plain text.

The rules data keeps the markup of the virtual tabletop it was translated from:
``[[/attack extended]]`` for "Melee Attack Roll: +6", ``&Reference[Prone]`` for a
rule's name, ``[[lookup @save.dc.value activity=...]]`` for a number held in the
entry's own data. This module writes each of them out in words, reading the
numbers off the entry.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from dnd5e_engine.rules.skills import SKILL_ABILITIES, SKILL_CODE_TO_SLUG
from nat20_bridge.models import ABILITY_ALIASES

_SKILL_CODES = {
    "acr": "Acrobatics",
    "ani": "Animal Handling",
    "arc": "Arcana",
    "ath": "Athletics",
    "dec": "Deception",
    "his": "History",
    "ins": "Insight",
    "itm": "Intimidation",
    "inv": "Investigation",
    "med": "Medicine",
    "nat": "Nature",
    "prc": "Perception",
    "prf": "Performance",
    "per": "Persuasion",
    "rel": "Religion",
    "slt": "Sleight of Hand",
    "ste": "Stealth",
    "sur": "Survival",
}
# Rules whose reference runs their words together: "&Reference[heavilyobscured]".
_RULES = {
    "damageresistance": "Resistance",
    "damagevulnerability": "Vulnerability",
    "difficultterrain": "Difficult Terrain",
    "heavilyobscured": "Heavily Obscured",
    "lightlyobscured": "Lightly Obscured",
    "opportunityattacks": "Opportunity Attacks",
    "schoolsofmagic": "Schools of Magic",
}
_AVERAGE_RE = re.compile(r"(\d+)d(\d+)")
# An innermost command: one may stand inside another's label.
_COMMAND_RE = re.compile(
    r"\[\[((?:(?!\[\[|\]\]).)*)\]\](?!\{[^{}]*\[\[)(?:\{([^{}]*)\})?", re.DOTALL
)
_REFERENCE_RE = re.compile(r"&Reference\[([^\]}]*)[\]}](?:\{([^}]*)\})?", re.IGNORECASE)
_LINK_RE = re.compile(r"@(?:UUID|Embed)\[[^\]]*\](?:\{([^}]*)\})?")
_NOTE_RE = re.compile(r"\n*Foundry Note\n.*", re.DOTALL)
_WORDS_RE = re.compile(r"(?<=[a-z])(?=[A-Z])")


@dataclass(frozen=True)
class Speaker:
    """Whose text is being written: the numbers its markup points at."""

    name: str = ""
    modifiers: Mapping[str, int] = field(default_factory=dict)
    proficiency_bonus: int = 0
    spellcasting_ability: str | None = None
    # The whole modifier of its Strength (Athletics) checks.
    athletics: int = 0
    activities: Sequence[Any] = ()

    def modifier(self, ability: str | None) -> int:
        return self.modifiers.get(ability or "", 0)

    def activity(self, activity_id: str | None, kind: str | None = None) -> Any:
        """The activity with this id, else the first of its ``kind``."""
        for activity in self.activities:
            if activity.id == activity_id or (not activity_id and kind in (None, activity.kind)):
                return activity
        return None


def plain(text: str, speaker: Speaker | None = None) -> str:
    """``text`` with its markup written out."""
    who = speaker or Speaker()
    text = _NOTE_RE.sub("", html.unescape(html.unescape(text)))
    # The Stone Giant's "reduces the damage it takes from the attack by" heals nothing.
    text = text.replace(" by [[/healing", " by [[/healing amount")
    while _COMMAND_RE.search(text):
        text = _COMMAND_RE.sub(lambda m: _command(m[1].strip(), m[2], who), text)
    text = _REFERENCE_RE.sub(lambda m: m[2] or _reference(m[1]), text)
    text = _LINK_RE.sub(lambda m: m[1] or "", text)
    text = re.sub(r"(\d\d|[2-9]) foot(?= of\b|\.)", r"\1 feet", text)
    text = text.replace("\u00ad", "").replace("\u2019", "'")
    text = re.sub(r"[ \t]+", " ", text).replace("ft..", "ft.")
    return re.sub(r"\n\s*\n\s*", "\n", text).strip()


def signed(number: int) -> str:
    return f"{number:+d}"


def coins(copper: int) -> str:
    """Money in Gold Pieces: 1250 is "12.50 GP"."""
    return f"{copper / 100:,.2f}".removesuffix(".00") + " GP"


def _reference(body: str) -> str:
    rule = _RULES.get(body.split()[0].lower())
    if rule:
        return rule
    return _WORDS_RE.sub(" ", re.sub(r"\s+\w+=\S+", "", body)).strip().title()


def _command(body: str, label: str | None, who: Speaker) -> str:
    verb, _, rest = body.partition(" ")
    if verb == "lookup":
        return _lookup(rest, label, who)
    if verb.startswith(("floor(", "ceil(")):
        return ""  # A button for the number of attacks, which the sentence before it has in words.
    if label and verb != "/attack":
        return label
    write = _COMMANDS.get(verb)
    return write(rest, who) if write else rest


def _options(rest: str) -> tuple[list[str], dict[str, str]]:
    """The bare words and the ``key=value`` pairs of a command."""
    words, pairs = [], {}
    for part in rest.split():
        key, equals, value = part.partition("=")
        if equals:
            pairs[key] = value
        else:
            words.append(part)
    return words, pairs


# ── attack and damage ────────────────────────────────────────────────────────


def _attack(rest: str, who: Speaker) -> str:
    words, pairs = _options(rest)
    activity = who.activity(pairs.get("activity"), "attack")
    if activity is None:
        return "Attack Roll"
    if "extended" not in words:
        return signed(to_hit(activity, who))
    style, feet = activity.attack.type.value, activity.range
    kind = (style or "melee or ranged").title().replace(" Or ", " or ")
    # The data names no reach that is the usual one.
    reach = f"reach {(feet.value if style == 'melee' else feet.reach) or 5} ft."
    far = f"range {feet.value}{f'/{feet.long}' if feet.long else ''} ft."
    distance = {"melee": reach, "ranged": far}.get(style, f"{reach} or {far}")
    return f"{kind} Attack Roll: {signed(to_hit(activity, who))}, {distance}"


def attack_ability(activity: Any) -> str:
    """The ability a stat block's attack uses: its own, else Dexterity for a
    ranged attack and Strength for any other."""
    if activity.attack.ability:
        return str(activity.attack.ability)
    return "dex" if activity.attack.type.value == "ranged" else "str"


def to_hit(activity: Any, who: Speaker) -> int:
    bonus = activity.attack.bonus.strip()
    flat = int(bonus) if re.fullmatch(r"[+-]?\d+", bonus) else 0
    if activity.attack.flat:
        return flat
    return flat + who.modifier(attack_ability(activity)) + who.proficiency_bonus


def _damage(rest: str, who: Speaker, *, heals: bool = False) -> str:
    words, pairs = _options(rest)
    average, extended = "average" in words, "extended" in words
    formula = "".join(w for w in words if re.search(r"\d", w))
    if formula:
        kinds = [w for w in words if w.isalpha() and w not in ("average", "extended")]
        kind = pairs.get("type") or (kinds[0] if kinds else "")
        return _amount(formula, average) + (f" {kind.title()}" if kind else "")
    activity = who.activity(pairs["activity"]) if "activity" in pairs else None
    if activity is None:
        does = (a for a in who.activities if (a.kind == "heal" if heals else _damage_parts(a)))
        activity = next(does, None)
    text = damage_text(activity, who, average=average) if activity is not None else ""
    return f"Hit: {text or 'no'} damage" if extended else text


def _healing(rest: str, who: Speaker) -> str:
    words = rest.split()
    amount = _damage(re.sub(r"type=\S+|\btemp\b", "", rest), who, heals=True)
    if "amount" in words:
        return amount
    return f"{amount}{' Temporary' if 'temp' in words else ''} Hit Points"


def _damage_parts(activity: Any) -> list[Any]:
    """The damage parts of ``activity`` that have something in them."""
    damage = getattr(activity, "damage", None)
    return [p for p in damage.parts if p.number or p.bonus or p.custom.enabled] if damage else []


def damage_text(activity: Any, who: Speaker, *, average: bool = True) -> str:
    """Each damage part of ``activity`` as "7 (1d8 + 3) Slashing", or what it heals."""
    parts = [activity.healing] if activity.kind == "heal" else _damage_parts(activity)
    adds = (
        activity.kind == "attack"
        and activity.damage.include_base
        and attack_ability(activity) in who.modifiers
        # A stat block writes the modifier into a first part that rolls dice.
        and activity.damage.parts[:1] == parts[:1]
        and not any("@mod" in p.bonus for p in parts)
    )
    return " damage plus ".join(
        _part(part, activity, who, average=average, adds_modifier=adds and i == 0)
        for i, part in enumerate(parts)
    )


def _part(part: Any, activity: Any, who: Speaker, *, average: bool, adds_modifier: bool) -> str:
    kinds = " or ".join(kind.title() for kind in part.types if kind not in ("healing", "temphp"))
    if part.custom is not None and part.custom.enabled:
        return f"{_numbers(part.custom.formula, activity, who)} {kinds}".strip()
    dice = f"{part.number}d{part.denomination}" if part.number else ""
    bonus = f"{part.bonus}{' + @mod' if adds_modifier and dice else ''}"
    bonus = _numbers(bonus, activity, who)
    flat = _sum(bonus)
    if flat is None:
        formula = " + ".join(filter(None, [dice, bonus]))
    elif dice and flat:
        formula = f"{dice} {'+' if flat > 0 else '-'} {abs(flat)}"
    else:
        formula = dice or str(flat)
    return f"{_amount(formula, average)} {kinds}".strip()


def _ability_behind(activity: Any, who: Speaker) -> str | None:
    """The ability ``@mod`` stands for in this activity."""
    if activity.kind == "attack":
        return attack_ability(activity)
    if activity.kind == "save" and activity.save.dc.calculation in ABILITY_ALIASES:
        return str(activity.save.dc.calculation)
    return who.spellcasting_ability


def _numbers(formula: str, activity: Any, who: Speaker) -> str:
    """``formula`` with the references this speaker has numbers for filled in."""
    ability = _ability_behind(activity, who)
    if ability in who.modifiers:
        formula = formula.replace("@mod", str(who.modifier(ability)))
    if who.proficiency_bonus:
        formula = formula.replace("@prof", str(who.proficiency_bonus))
    formula = re.sub(
        r"@abilities\.(\w{3})\.mod",
        lambda m: str(who.modifier(m[1])) if m[1] in who.modifiers else m[0],
        formula,
    )
    return re.sub(r"@(?:mod|abilities\.\w+\.mod)", "your ability modifier", formula)


def _sum(expression: str) -> int | None:
    """A sum of whole numbers, or ``None`` for anything else."""
    compact = expression.replace(" ", "").lstrip("+").replace("+-", "-")
    if not compact:
        return 0
    if not re.fullmatch(r"-?\d+(?:[+-]\d+)*", compact):
        return None
    return sum(int(number) for number in re.findall(r"[+-]?\d+", compact))


def _amount(formula: str, average: bool) -> str:
    dice = _AVERAGE_RE.search(formula)
    if not average or dice is None:
        return formula
    rest = _sum(_AVERAGE_RE.sub("", formula, count=1).strip())
    if rest is None:
        return formula
    return f"{int(int(dice[1]) * (int(dice[2]) + 1) / 2 + rest)} ({formula})"


# ── checks and saves ─────────────────────────────────────────────────────────


def _check(rest: str, who: Speaker) -> str:
    return _asked(rest, who, "check") + (" check" if "format=long" in rest else "")


def _save(rest: str, who: Speaker) -> str:
    return _asked(rest, who, "save") + (" saving throw" if "format=long" in rest else "")


def _asked(rest: str, who: Speaker, kind: str) -> str:
    """ "DC 13 Strength (Athletics)", from the command's own words or else from
    the activity of this ``kind`` it points at."""
    words, pairs = _options(rest)
    skill = pairs.get("skill") or next((w for w in words if w in _SKILL_CODES), "")
    ability = pairs.get("ability") or next((w for w in words if w in ABILITY_ALIASES), "")
    dc = pairs.get("dc") or next((w for w in words if w.isdigit()), "")
    if dc.startswith("@"):
        dc = _sheet_value(dc.removeprefix("@"), who)
    activity = who.activity(pairs.get("activity"), kind)
    if activity is not None and not skill and not ability:
        asked = getattr(activity, kind)
        ability = asked.ability if kind == "check" else next(iter(asked.ability), "")
        skill = next(iter(asked.associated), "") if kind == "check" else ""
        stated = save_dc(activity, who)
        dc = dc or ("" if stated is None else str(stated))
    if skill in SKILL_CODE_TO_SLUG and not ability:
        ability = SKILL_ABILITIES[SKILL_CODE_TO_SLUG[skill]][:3]
    names = [ABILITY_ALIASES.get(ability, "").title(), _SKILL_CODES.get(skill, "")]
    named = f"{names[0]} ({names[1]})" if all(names) else "".join(names)
    return " ".join(filter(None, [f"DC {dc}" if dc.isdigit() else "", named]))


# ── lookups ──────────────────────────────────────────────────────────────────


def save_dc(activity: Any, who: Speaker) -> int | None:
    """The DC a save or check activity states, when this speaker's numbers give it."""
    dc = (activity.check if activity.kind == "check" else activity.save).dc
    if dc.calculation == "spellcasting":
        return _spell_dc(who) if who.modifiers else None
    if dc.calculation in ABILITY_ALIASES:
        return 8 + who.proficiency_bonus + who.modifier(dc.calculation) if who.modifiers else None
    formula = _numbers(dc.formula, activity, who)
    if "@skills.ath.passive" in formula:
        formula = _sheet_value("skills.ath.passive", who)
    return _sum(formula) if formula else None


def _spell_dc(who: Speaker) -> int:
    return 8 + who.proficiency_bonus + who.modifier(who.spellcasting_ability)


def _sheet_value(path: str, who: Speaker) -> str:
    """A number of the speaker's own: its spell save DC, an ability's."""
    if not who.modifiers:
        return ""
    if path == "attributes.spell.dc":
        return str(_spell_dc(who))
    if path == "skills.ath.passive":
        # The escape DC of an attack that grapples.
        return str(10 + who.athletics)
    match = re.fullmatch(r"abilities\.(\w{3})\.(dc|mod)", path)
    if match is None:
        return ""
    modifier = who.modifier(match[1])
    return str(8 + who.proficiency_bonus + modifier if match[2] == "dc" else modifier)


def _affects(activity: Any) -> str:
    affects = activity.target.affects
    count = {"": "", "1": "one "}.get(affects.count, f"up to {affects.count} ")
    noun = affects.type or "creature"
    return f"{count}{noun}{'' if affects.count in ('', '1') else 's'}"


def _area(activity: Any) -> str:
    """ "20-foot-radius Sphere", "100-foot-long, 5-foot-wide Line"."""
    area = activity.target.template
    size = {
        "sphere": "{0}-foot-radius",
        "radius": "{0}-foot-radius",
        "cylinder": "{0}-foot-radius, {2}-foot-high",
        "line": "{0}-foot-long, {1}-foot-wide",
    }.get(area.type, "{0}-foot")
    shape = "Sphere" if area.type == "radius" else area.type.title()
    return f"{size.format(area.size, area.width, area.height)} {shape}" if area.size else ""


_ACTIVITY_VALUES: dict[str, Callable[[Any, Speaker], object]] = {
    "save.dc.value": save_dc,
    "save.dc.formula": save_dc,
    "check.dc.value": save_dc,
    "target.affects.type": lambda a, _: a.target.affects.type or "creature",
    "target.affects.special": lambda a, _: a.target.affects.special,
    "target.affects.labels.statblock": lambda a, _: _affects(a),
    "target.template.size": lambda a, _: a.target.template.size,
    "target.template.width": lambda a, _: a.target.template.width,
    "target.template.type": lambda a, _: a.target.template.type,
    "target.template.units": lambda a, _: {"ft": "foot"}.get(a.target.template.units, ""),
    "target.template.height": lambda a, _: a.target.template.height,
    "labels.description.template": lambda a, _: _area(a),
    "labels.description.affects": lambda a, _: f"each {a.target.affects.type or 'creature'}",
    "range.value": lambda a, _: a.range.value,
    "range.units": lambda a, _: {"ft": "feet"}.get(a.range.units, a.range.units),
    "range.special": lambda a, _: a.range.special,
    "duration.value": lambda a, _: a.duration.value,
    "duration.units": lambda a, _: f"{a.duration.units}{'s' if a.duration.value != '1' else ''}",
    "duration.special": lambda a, _: a.duration.special,
    "activation.condition": lambda a, _: a.activation.condition,
    "damage.onSave": lambda a, _: a.damage.on_save,
    "roll.formula": lambda a, who: _numbers(a.roll.formula, a, who),
    "healing.formula": lambda a, who: _part(a.healing, a, who, average=False, adds_modifier=False),
}


def _lookup(rest: str, label: str | None, who: Speaker) -> str:
    words, pairs = _options(rest)
    path = words[0].removeprefix("@") if words else ""
    if path == "name":
        return who.name.lower() if "lowercase" in words else who.name
    value = _sheet_value(path, who)
    read = _ACTIVITY_VALUES.get(path)
    activity = who.activity(pairs.get("activity"))
    if read is not None and activity is not None:
        found = read(activity, who)
        value = "" if found is None else str(found)
    value = value or label or "varying"
    return value[:1].upper() + value[1:] if "capitalize" in words else value


_COMMANDS: dict[str, Callable[[str, Speaker], str]] = {
    "/attack": _attack,
    "/damage": _damage,
    "/healing": _healing,
    "/check": _check,
    "/skill": _check,
    "/save": _save,
    "/item": lambda rest, _: rest,
    "/award": lambda rest, _: re.sub(r"(\d)([A-Za-z])", r"\1 \2", rest),
    "/r": lambda rest, _: rest.partition("#")[0].strip(),
}


__all__ = ["Speaker", "coins", "damage_text", "plain", "save_dc", "signed", "to_hit"]
