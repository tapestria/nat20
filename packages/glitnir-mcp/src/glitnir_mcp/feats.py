"""Feats: which ones a character may take, and the ability score that some raise.

The rules engine decides both. It is asked with the choice in place, so that what
is offered here is what it accepts.
"""

from __future__ import annotations

from dnd5e_engine import BuildRefusedError, derive_sheet
from dnd5e_engine.rules.character import (
    ABILITY_NAME_BY_CODE,
    AbilityName,
    ability_score_improvement,
)
from nat20_bridge.models import BuildRequest

from glitnir_mcp import srd


def _accepted(build: BuildRequest, choices: tuple[str, ...]) -> bool:
    spec = build.model_copy(update={"selected_choices": choices}).to_build_spec()
    try:
        derive_sheet(spec, loader=srd.library())
    except BuildRefusedError:
        return False
    return True


def offered(raised: BuildRequest, held: tuple[str, ...], slot: str) -> list[str]:
    """The feats that fit ``slot``, such as ``fighter:4``, of the build ``raised``
    to that level, which had the choices ``held`` before it."""
    return [
        feat
        for feat in srd.library().list_slugs("feats")
        if _accepted(raised, (*held, f"feat:{slot}:{feat}"))
    ]


def origin() -> list[str]:
    """The Origin feats."""
    found = ((slug, srd.lookup("feats", slug)) for slug in srd.library().list_slugs("feats"))
    return [slug for slug, feat in found if feat.category == "origin"]


def raises(feat: str) -> list[AbilityName]:
    """The ability scores the feat can raise by 1. The player chooses one."""
    entry = ability_score_improvement(srd.lookup("feats", feat))
    if entry is None:
        return []
    locked = entry.configuration.get("locked") or ()
    return [name for code, name in ABILITY_NAME_BY_CODE.items() if code not in locked]


def open_increases(build: BuildRequest) -> dict[str, list[AbilityName]]:
    """The ``feat:`` choices that raise a score and don't say which, each with the
    scores that can still go up. The engine then raises none."""
    choices = build.selected_choices
    found = {}
    for place, choice in enumerate(choices):
        kind, _, rest = choice.partition(":")
        if kind != "feat" or rest.count(":") != 2:
            continue
        possible = [
            ability
            for ability in raises(rest.rpartition(":")[2])
            if _accepted(build, (*choices[:place], f"{choice}:{ability}+1", *choices[place + 1 :]))
        ]
        if possible:
            found[choice] = possible
    return found


def left_open(build: BuildRequest) -> list[str]:
    """The same for the player, each with an entry for ``choices`` that settles it."""
    return [
        f"the score that {choice} raises, as `{choice}:{names[0]}+1`"
        for choice, names in open_increases(build).items()
    ]


__all__ = ["left_open", "offered", "open_increases", "origin", "raises"]
