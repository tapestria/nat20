"""What a stat-block action does beyond its damage, read from its text.

Upstream's active effects can't be used for it: they miss a condition the text
gives, name another one (the Wyvern's Sting) or don't tell "until the start of
the monster's next turn" from "until the end of its next turn". The text can.

A sentence becomes typed only when one of the patterns below matches all of it.
Everything else stays text in ``ActionOutcome.text``, so nothing the text says is
lost, and nothing is guessed.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from dnd5e_srd_data.schema.common import (
    Activity,
    AttackActivity,
    DamageActivity,
    SaveActivity,
)
from dnd5e_srd_data.schema.monster import (
    ActionCondition,
    ActionOutcome,
    ActionSave,
    ActionTarget,
    CreatureSize,
    CreatureType,
)

_TOKEN = re.compile(
    r"\[\[(?P<inline>[^\]]*)\]\](?:\{[^}]*\})?|&(?:amp;)?Reference\[(?P<ref>\w+)[^\]]*\]"
)
# The Homunculus's and the Pseudodragon's Poisoned carry no markup.
_BARE_CONDITION = re.compile(r"\bthe (Poisoned|Unconscious) condition\b")
_LABEL = re.compile(
    r"(?P<label>First Failure|Second Failure|Subsequent Failures|Failure by \d+ or More"
    r"|Failure or Success|Failure|Success|Hit or Miss|Hit|\w+ Saving Throw):\s*"
)
_SENTENCE_END = re.compile(r"(?<=\.)\s*(?=[A-Z‹])")
_NUMBERS = {
    word: number
    for number, word in enumerate(
        ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"), 1
    )
}

_SIZE = r"(?:If the target is an? (?P<size>\w+) or smaller creature, )?"
_HAS = r"(?:it|[Tt]he target) has the "
_NAMED = r"‹(?P<first>\w+)›(?: and ‹(?P<second>\w+)›)? conditions?"
_ESCAPE = (
    r" \(escape DC (?:‹escape›|(?P<escape_dc>\d+))\)+"
    r"(?: from (?:one of (?P<limbs>\w+) [\w ]+|[\w ‹›']+?))?"
    r"(?:, and (?:it|the target) has the ‹(?P<held>\w+)› condition until the grapple ends)?"
)
_LASTS = (
    r" until the (?P<edge>start|end) of (?P<whose>its|the target's|(?:the )?‹name›'s|the \w+'s)"
    r" next turn(?:, at which point the chain disappears)?"
)
_FOR = r"(?:, instead of the \w+ condition,)? for (?P<count>\d+) (?P<unit>minute|hour)s?"
_EACH_TURN = (
    r"repeats the save at the end of each of its turns, ending the effect on itself on a success"
)
_ONCE = (
    r"(?: and repeats the save at the end of its next turn if it is still Restrained,"
    r" ending the effect on itself on a success"
    r"| until the end of its next turn, (?:when|at which point) it repeats the save)"
)
_GIVES = re.compile(
    _SIZE
    + _HAS
    + _NAMED
    + rf"(?:{_ESCAPE}|{_FOR}|(?P<once>{_ONCE})|{_LASTS}"
    + rf"|(?P<each>(?:,? and (?:it )?){_EACH_TURN})| instead of the \w+ condition)?\."
)
_ALSO = re.compile(
    r"(?:While (?P<while>\w+)|Until the grapple ends), the target has the "
    r"‹(?P<first>\w+)›(?: and ‹(?P<second>\w+)›)? conditions?(?P<rest>.*)\."
)
_EACH_TURN_ALONE = re.compile(
    r"At the end of each of its turns, the target repeats the save,"
    r" ending the effect on itself on a success\."
)
_ONCE_ALONE = re.compile(
    r"The target repeats the save at the end of its next turn if it is still \w+,"
    r" ending the effect on itself on a success\."
)
_MOST = re.compile(r"After (?P<count>\d+) (?P<unit>minute|hour)s?, it succeeds automatically\.")
_ENDS_ON_DAMAGE = re.compile(r"This effect ends for the target if it takes damage\b.*")
# A sentence that does something else first, or something else to go on with.
_PUSHED_AND = re.compile(
    r"(?P<size>If the target is an? \w+ or smaller creature, )?"
    r"(?:the ‹name› pulls the target|[Tt]he target is pushed)"
    r"[^,.]*?,? and (?:the target )?has the ‹(?P<first>\w+)› condition\."
)
_AND_EACH_TURN = re.compile(rf"(?P<before>While .*), and it {_EACH_TURN}\.")
_SUBJECTED = re.compile(
    r"(?:If the target is an? (?P<who>[^,]+), it|(?:and )?the target)"
    r" (?:is subjected to the following effect|must make the following saving throw)\."
)
_SPARED_FROM = re.compile(r" and can't be targeted by the ‹name›'s (?P<action>[\w ]+)")
# "If the target has 20 Hit Points or fewer, it drops to 0 Hit Points. Otherwise, the
# target takes 13 (3d8) Psychic damage."
_FRAIL = re.compile(r"If the \w+ has (?P<most>\d+) Hit Points or fewer, .*")
_ELSE_DAMAGE = re.compile(r"(?:Otherwise, the target|It otherwise) takes ‹damage› damage\.")
_REPEATED_ACTION = re.compile(r"[Tt]he ‹name› can't take this action again .*")


@dataclass
class _Reading:
    """What has been read so far of one Hit or Failure."""

    conditions: list[dict[str, Any]] = field(default_factory=list)
    text: list[str] = field(default_factory=list)
    then_text: list[str] = field(default_factory=list)
    hp_at_most: int | None = None

    @property
    def last(self) -> dict[str, Any] | None:
        return self.conditions[-1] if self.conditions else None


def _plain(raw: str, activities: Sequence[Activity]) -> str:
    """``raw`` with each enricher put into words, or into a ‹mark›."""
    by_id = {activity.id: activity for activity in activities}

    def said(match: re.Match[str]) -> str:
        if match["ref"]:
            return f"‹{match['ref'].lower()}›"
        words = match["inline"].split()
        if words[0].startswith("/"):
            return "‹damage›" if words[0] == "/damage" else f"‹{words[0][1:]}›"
        path = words[1].removeprefix("@") if len(words) > 1 else ""
        if path in {"name", "skills.ath.passive"}:
            return {"name": "‹name›", "skills.ath.passive": "‹escape›"}[path]
        value: Any = by_id.get(next((w[9:] for w in words if w.startswith("activity=")), ""))
        for step in path.split("."):
            value = getattr(value, {"onSave": "on_save"}.get(step, step), None)
        return str(value) if value else f"‹{path}›"

    said_plainly = _TOKEN.sub(said, raw).replace("’", "'")
    return _BARE_CONDITION.sub(lambda match: f"the ‹{match[1].lower()}› condition", said_plainly)


def _sentences(raw: str) -> list[str]:
    tokens = [match.group() for match in _TOKEN.finditer(raw)]
    masked = raw
    for number, token in enumerate(tokens):
        masked = masked.replace(token, f"‹{number}›", 1)
    return [
        re.sub(r"‹(\d+)›", lambda match: tokens[int(match[1])], sentence.strip())
        for sentence in _SENTENCE_END.split(masked)
        if sentence.strip()
    ]


def _minutes(match: re.Match[str]) -> int:
    return int(match["count"]) * (60 if match["unit"] == "hour" else 1)


def _named(match: re.Match[str]) -> list[str]:
    return [name for name in (match["first"], match["second"]) if name]


def _given(match: re.Match[str]) -> list[dict[str, Any]]:
    """The conditions a ``_GIVES`` sentence states, one entry each."""
    common: dict[str, Any] = {}
    if match["size"]:
        common["max_size"] = CreatureSize(match["size"].lower())
    if match["count"]:
        common["minutes"] = _minutes(match)
    if match["once"]:
        common["repeats_save"] = "once"
    if match["each"]:
        common["repeats_save"] = "each_turn"
    if match["edge"]:
        whose = "target" if match["whose"] in {"its", "the target's"} else "source"
        common["lasts"] = f"{whose}_turn_{match['edge']}"
    if match["escape_dc"]:
        common["escape_dc"] = int(match["escape_dc"])
    if "escape DC" in match.group():
        if match["held"]:
            common["with_it"] = [match["held"]]
        if match["limbs"]:
            common["at_most"] = _NUMBERS[match["limbs"]]
        elif " from " in match.group():
            # "from all four tentacles": there is nothing left to hold another with.
            common["at_most"] = 1
    return [{"condition": name, **common} for name in _named(match)]


def _continues(reading: _Reading, plain: str) -> bool:
    """Whether ``plain`` only says more about the last condition; adds it there."""
    last = reading.last
    if last is None:
        return False
    if _EACH_TURN_ALONE.fullmatch(plain):
        last["repeats_save"] = "each_turn"
        return True
    if _ONCE_ALONE.fullmatch(plain):
        last["repeats_save"] = "once"
        return True
    if (most := _MOST.fullmatch(plain)) and last.get("repeats_save") == "each_turn":
        last["minutes"] = _minutes(most)
        return True
    if _ENDS_ON_DAMAGE.fullmatch(plain):
        last["ends_on_damage"] = True
        return plain.endswith("takes damage.")
    also = _ALSO.fullmatch(plain)
    if also and (also["while"] or "Grappled").lower() == last["condition"]:
        last["with_it"] = [*last.get("with_it", []), *_named(also)]
        if spared := _SPARED_FROM.fullmatch(also["rest"]):
            last["spared_from"] = spared["action"].lower().replace(" ", "-")
        return not also["rest"] or spared is not None
    if (each := _AND_EACH_TURN.fullmatch(plain)) and last["condition"] in each["before"].lower():
        last["repeats_save"] = "each_turn"
    return False


def _read(reading: _Reading, raw: str, activities: Sequence[Activity]) -> None:
    plain = _plain(raw, activities)
    if gives := _GIVES.fullmatch(plain):
        reading.conditions += _given(gives)
    elif (
        _ELSE_DAMAGE.fullmatch(plain)
        and reading.text
        and (frail := _FRAIL.fullmatch(_plain(reading.text[-1], activities)))
    ):
        reading.hp_at_most = int(frail["most"])
    elif not _continues(reading, plain):
        if pushed := _PUSHED_AND.fullmatch(plain):
            size = re.search(r"an? (\w+) or smaller", pushed["size"] or "")
            reading.conditions.append(
                {"condition": pushed["first"]}
                | ({"max_size": CreatureSize(size[1].lower())} if size else {})
            )
        reading.text.append(raw)


_DAMAGE = re.compile(
    r"(?:‹damage›|\d+ \([^)]*\) \w+|\d+d\d+[^,.]*?(?= damage)|\w+ damage equal to [^.]*)"
    r"(?: damage)?(?P<rest>.*)",
    re.DOTALL,
)


def _read_all(raw: str, activities: Sequence[Activity]) -> _Reading:
    """Read a Hit or a Failure. The damage it opens with, and another amount for
    another case ("or ‹damage› if the target is Bloodied"), is the activities'."""
    reading = _Reading()
    sentences = _sentences(raw)
    for number, sentence in enumerate(sentences):
        if damage := _DAMAGE.fullmatch(_plain(sentence, activities)):
            also = sentence.partition(", and ")[2] if damage["rest"].startswith(", and ") else ""
            # What comes before it is the attack roll's own line.
            sentences[: number + 1] = [also] if also else []
            break
    for sentence in sentences:
        if not _REPEATED_ACTION.fullmatch(_plain(sentence, activities)):
            _read(reading, sentence, activities)
    return reading


def _forced_save(who: str | None, save: SaveActivity) -> ActionSave | None:
    """The save made by ``who`` was hit: "creature", "non-Undead creature",
    "creature that isn't an Undead or elf", "Humanoid"."""
    limits: dict[str, list[str]] = {}
    if who and who != "creature":
        only = re.fullmatch(r"([A-Z]\w+)", who)
        spared = re.fullmatch(
            r"non-(\w+) creature|creature that isn't an? (\w+)(?: or (\w+))?", who
        )
        if only:
            limits["only_types"] = [only[1].lower()]
        elif spared:
            for name in filter(None, spared.groups()):
                known = name.lower() in set(CreatureType)
                limits.setdefault("except_types" if known else "except_species", []).append(
                    name.lower()
                )
        else:
            return None
    return ActionSave(activity_id=save.id, **limits)  # type: ignore[arg-type]


def action_outcome(description: str, activities: Sequence[Activity]) -> ActionOutcome | None:
    """What ``description`` says a hit, or a failed save, does beyond damage. All of it
    for an action that rolls neither, only damage: "The toad swallows ..."."""
    primary = next((a for a in activities if isinstance(a, (AttackActivity, SaveActivity))), None)
    if primary is None:
        hurts = any(isinstance(a, DamageActivity) for a in activities)
        return ActionOutcome(text=[description]) if hurts else None
    pieces = _LABEL.split(description.partition("Foundry Note")[0])
    parts: dict[str, str] = {}
    for label, text in zip(pieces[1::2], pieces[2::2], strict=True):
        if label in parts:
            return ActionOutcome(text=[description])
        parts[label] = text.strip()
    save: ActionSave | None = None
    failure = parts.get("First Failure", parts.get("Failure", ""))
    if isinstance(primary, AttackActivity):
        head = parts.get("Hit", _TOKEN.sub("", pieces[0], count=1).removeprefix(".").strip())
        reading = _read_all(head, activities)
        forced = next((a for a in activities if isinstance(a, SaveActivity)), None)
        asked = _SUBJECTED.fullmatch(_plain(reading.text[-1], activities)) if reading.text else None
        if forced is not None and asked and not reading.conditions:
            save = _forced_save(asked["who"], forced)
        if save is not None:
            reading = _read_all(failure, activities)
        elif failure:
            reading.text.append(description[description.index(reading.text[-1]) :])
            reading.text.pop(-2)
            return _outcome(reading, None, _aimed_at(primary))
    else:
        reading = _read_all(failure, activities)
    _read_later_failures(reading, parts, activities)
    return _outcome(reading, save, _aimed_at(primary))


def _read_later_failures(
    reading: _Reading, parts: dict[str, str], activities: Sequence[Activity]
) -> None:
    for label, raw in parts.items():
        if label == "Second Failure" and reading.last:
            second = _read_all(raw, activities)
            if len(second.conditions) == 1:
                reading.last["then"] = second.conditions[0]
                reading.then_text = second.text
            else:
                reading.text.append(f"{label}: {raw}")
        elif label == "Subsequent Failures" or label.startswith("Failure by"):
            reading.text.append(f"{label}: {raw}")


_DOWN = re.compile(r"that has 0 Hit Points")
#: "The toad swallows a Medium or smaller target it is grappling."
_HELD = re.compile(r"\btarget it is grappling\b")
_ALREADY = re.compile(
    r"(?P<by>(?:Charmed or )?(?:Grappled|Charmed) by (?:the ‹name›|it\b))"
    r"|one (?P<one>Frightened) creature|that has the (?P<any>[\w, ]+) condition"
)


def action_target(description: str, activities: Sequence[Activity]) -> ActionTarget | None:
    """Whom ``description`` lets a save be forced on, or swallows without one, if
    that is only a creature with a certain condition or with 0 Hit Points."""
    primary = next((a for a in activities if isinstance(a, (AttackActivity, SaveActivity))), None)
    if primary is None and _HELD.search(description):
        return ActionTarget(has_any=["grappled"], from_it=True)
    if not isinstance(primary, SaveActivity):
        return None
    aim = re.split(r"(?:First )?Failure\b", _plain(description, activities))[0]
    if _DOWN.search(aim):
        return ActionTarget(at_zero_hp=True)
    if (match := _ALREADY.search(aim)) is None:
        return None
    named = match["by"] or match["one"] or match["any"]
    return ActionTarget(
        has_any=[word.lower() for word in re.findall(r"[A-Z]\w+", named)],
        from_it=match["by"] is not None,
    )


def _aimed_at(primary: AttackActivity | SaveActivity) -> CreatureSize | None:
    """The largest creature the action can target: "one Large or smaller creature
    the behir can see within 5 feet"."""
    match = re.search(r"(\w+) or smaller", primary.target.affects.special)
    return CreatureSize(match[1].lower()) if match else None


def _outcome(
    reading: _Reading, save: ActionSave | None, largest: CreatureSize | None
) -> ActionOutcome | None:
    if not reading.conditions and not reading.text and save is None:
        return None
    return ActionOutcome(
        conditions=[
            ActionCondition(**({"max_size": largest} | each)) for each in reading.conditions
        ],
        save=save,
        text=reading.text,
        then_text=reading.then_text,
        hp_at_most=reading.hp_at_most,
    )
