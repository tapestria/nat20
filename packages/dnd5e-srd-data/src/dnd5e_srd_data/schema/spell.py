"""Spell schema — surface fields only.

Foundry's ``system.activities`` deep tree is preserved structurally via the
shared ``Activity`` model, which the engine's resolver walks. The schema
captures every surface field a consumer needs (level, school, components,
casting time, range, duration, materials) plus the verbatim activity tree.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import (
    BaseModel,
    Field,
    NonNegativeInt,
    PositiveInt,
    SerializerFunctionWrapHandler,
    field_serializer,
    model_serializer,
)

from dnd5e_srd_data.schema.common import (
    Activity,
    PassiveEffect,
    Provenance,
    ReviewState,
)


class SpellSchool(StrEnum):
    """Foundry's 3-letter codes. The translator preserves the upstream value
    verbatim; ``trs`` (Transmutation) is Foundry's choice over the more common
    ``tra`` and is kept for round-trip fidelity.
    """

    ABJURATION = "abj"
    CONJURATION = "con"
    DIVINATION = "div"
    ENCHANTMENT = "enc"
    EVOCATION = "evo"
    ILLUSION = "ill"
    NECROMANCY = "nec"
    TRANSMUTATION = "trs"


class SpellComponent(StrEnum):
    VOCAL = "V"
    SOMATIC = "S"
    MATERIAL = "M"


class CastingTimeUnit(StrEnum):
    """Foundry ``system.activation.type``. ``minute``/``hour`` cover ritual-style
    long casts; ``special`` covers triggered spells (e.g. counterspell)."""

    ACTION = "action"
    BONUS = "bonus"
    REACTION = "reaction"
    MINUTE = "minute"
    HOUR = "hour"
    SPECIAL = "special"


class CastingTime(BaseModel, frozen=True):
    unit: CastingTimeUnit
    value: NonNegativeInt = 1
    condition: str = ""


class SpellRangeUnits(StrEnum):
    """Foundry ``system.range.units``. Broader than weapon ``Range`` (which
    only covers feet/miles) because spells include ``self``/``touch``/``spec``."""

    SELF = "self"
    TOUCH = "touch"
    FEET = "ft"
    MILES = "mi"
    ANY = "any"
    SPECIAL = "spec"


class SpellRange(BaseModel, frozen=True):
    units: SpellRangeUnits
    value: NonNegativeInt | None = None
    special: str | None = None


class SpellDurationUnits(StrEnum):
    """Foundry ``system.duration.units``. Includes Foundry's specific
    indefinite-duration codes (``disp`` = until dispelled, ``dstr`` =
    until destroyed) that the 2014 SRD pack ships on permanency-style
    spells (continual flame, magic mouth, glyph of warding, symbol)."""

    INSTANT = "inst"
    ROUND = "round"
    MINUTE = "minute"
    HOUR = "hour"
    DAY = "day"
    UNTIL_DISPELLED = "disp"
    UNTIL_DESTROYED = "dstr"
    PERMANENT = "perm"
    SPECIAL = "spec"


class SpellDuration(BaseModel, frozen=True):
    units: SpellDurationUnits
    value: NonNegativeInt | None = None


class SpellMaterials(BaseModel, frozen=True):
    """Material-component description. ``cost`` is in gold pieces (Foundry
    ships an int); ``consumed`` flags ones that vanish on cast (e.g. diamond
    dust for raise dead)."""

    value: str = ""
    consumed: bool = False
    cost: NonNegativeInt = 0
    supply: NonNegativeInt = 0


class SpellPreparation(BaseModel, frozen=True):
    """Class-list metadata. ``mode`` is Foundry's enum (prepared/innate/atwill/
    pact/...); ``prepared`` reflects character-sheet state (false for templates)."""

    mode: str = ""
    prepared: bool = False


RepeatMoment = Literal["turn_end", "next_turn_end", "turn_end_out_of_sight", "damage", "action"]


class RepeatedSave(BaseModel, frozen=True):
    """The save a creature under a spell makes again. A success ends the spell on it."""

    ability: str
    when: list[RepeatMoment]
    """``turn_end``: at the end of each of its turns. ``next_turn_end``: once, at the end
    of its next turn. ``turn_end_out_of_sight``: when it ends its turn without line of
    sight to the caster. ``damage``: each time it takes damage. ``action``: when it takes
    an action to make it."""
    advantage_on_damage: bool = False
    """It has Advantage on the save that damage triggers."""
    of_three: bool = False
    """It takes three successes to end the spell; three failures end the saves."""
    failure_damage_activity: str | None = None
    """The activity whose damage a failure deals."""
    failure_condition: str | None = None
    """The condition a failure, or the third one, gives instead of what it had."""


class EscapeCheck(BaseModel, frozen=True):
    """The ability check a creature can take an action to make to get free."""

    ability: str
    skill: str
    """The skill's three-letter code, as in an activity's ``check.associated``."""
    dc: PositiveInt | None = None
    """``None``: the caster's spell save DC."""


class SpellEnding(BaseModel, frozen=True):
    """How a creature gets free, before the duration is over, of the effects a spell left
    on it. Read from the spell's text."""

    effects: list[str]
    """The ids of the ``passive_effects`` that end together."""
    save: RepeatedSave | None = None
    check: EscapeCheck | None = None
    ends_on_damage: Literal["any", "casters_side"] | None = None
    """``any`` damage to the creature ends it, or only what the caster or one of the
    caster's allies deals."""
    by_others: bool = False
    """Another creature beside it can take an action to end it: to make ``check``, or to
    shake it awake where there is none."""
    spell_goes_on: bool = False
    """The caster still concentrates on the spell once nobody is held any more: only the
    hold ended, not the spell (Entangle's plants stay)."""


class Spell(BaseModel):
    """One canonical spell entry. Slug matches the Foundry filename stem.

    ``classes`` comes from the SRD's class spell lists, which upstream keeps in a
    journal and not on the spell.
    """

    slug: str
    # Full Foundry compendium uuid ("Compendium.dnd5e.spells24.Item.<_id>") —
    # the join key CastActivity.spell.uuid delegates through (wands/scrolls).
    foundry_uuid: str = ""
    name: str
    description: str
    level: NonNegativeInt  # 0 = cantrip
    school: SpellSchool
    classes: list[str] = Field(default_factory=list)
    """Slugs of the classes whose spell list has the spell, in alphabetical order."""
    components: frozenset[SpellComponent] = Field(default_factory=frozenset)
    ritual: bool = False
    concentration: bool = False
    casting_time: CastingTime
    range: SpellRange
    duration: SpellDuration
    materials: SpellMaterials = Field(default_factory=SpellMaterials)
    preparation: SpellPreparation = Field(default_factory=SpellPreparation)
    activities: list[Activity] = Field(default_factory=list)
    """Foundry's ``system.activities`` deep tree, preserved structurally.
    The engine's resolver walks them."""
    passive_effects: list[PassiveEffect] = Field(default_factory=list)
    """Top-level Foundry ``effects[]`` entries — currently empty for SRD
    spells but preserved structurally so future packs round-trip."""
    ending: SpellEnding | None = None
    """``None``, and left out of the JSON, when the text gives no such way."""
    provenance: Provenance
    review: ReviewState

    # Explicit discriminator for symmetry with Item/MagicItem; spells live in
    # their own oracle so this stays singular.
    entry_kind: Literal["spell"] = "spell"

    @field_serializer("components")
    def _serialize_components(self, value: frozenset[SpellComponent]) -> list[str]:
        # frozenset iteration order is non-deterministic across processes
        # (PYTHONHASHSEED). Sort so the regen-clean gate is
        # stable run-over-run. Same pattern as Provenance.srd_version /
        # Class.saving_throws / Weapon.properties.
        return sorted(value)

    # No return annotation: one would replace the model's serialization JSON
    # schema with a bare object.
    @model_serializer(mode="wrap")
    def _omit_absent(self, handler: SerializerFunctionWrapHandler):  # type: ignore[no-untyped-def]
        data = handler(self)
        if self.ending is None:
            data.pop("ending", None)
        return data
