"""Monster + MonsterAction schema."""

from enum import StrEnum
from typing import Literal

from pydantic import (
    BaseModel,
    Field,
    PositiveInt,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from dnd5e_srd_data.schema.background import Ability
from dnd5e_srd_data.schema.common import (
    Activity,
    Movement,
    Provenance,
    ReviewState,
    Senses,
)

# Alias avoids shadowing the builtin inside models that use `int` as a field name
# (ability score keys per Foundry schema collide with class-body name resolution).
_Int = int


class CreatureType(StrEnum):
    ABERRATION = "aberration"
    BEAST = "beast"
    CELESTIAL = "celestial"
    CONSTRUCT = "construct"
    DRAGON = "dragon"
    ELEMENTAL = "elemental"
    FEY = "fey"
    FIEND = "fiend"
    GIANT = "giant"
    HUMANOID = "humanoid"
    MONSTROSITY = "monstrosity"
    OOZE = "ooze"
    PLANT = "plant"
    UNDEAD = "undead"


class CreatureSize(StrEnum):
    TINY = "tiny"
    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"
    HUGE = "huge"
    GARGANTUAN = "gargantuan"


class AbilityScores(BaseModel, frozen=True):
    str: PositiveInt
    dex: PositiveInt
    con: PositiveInt
    int: PositiveInt
    wis: PositiveInt
    cha: PositiveInt


class SavingThrowProficiencies(BaseModel, frozen=True):
    """Saving throw bonuses for proficient saves. ``None`` = not proficient
    (caller uses raw ability mod)."""

    str: _Int | None = None
    dex: _Int | None = None
    con: _Int | None = None
    int: _Int | None = None
    wis: _Int | None = None
    cha: _Int | None = None


class SkillProficiencies(BaseModel):
    """Skill bonuses for proficient skills. Foundry's skill set; open vocab."""

    model_config = {"extra": "allow"}  # Foundry sometimes ships rare skills

    acrobatics: int | None = None
    animal_handling: int | None = None
    arcana: int | None = None
    athletics: int | None = None
    deception: int | None = None
    history: int | None = None
    insight: int | None = None
    intimidation: int | None = None
    investigation: int | None = None
    medicine: int | None = None
    nature: int | None = None
    perception: int | None = None
    performance: int | None = None
    persuasion: int | None = None
    religion: int | None = None
    sleight_of_hand: int | None = None
    stealth: int | None = None
    survival: int | None = None


class MonsterActionKind(StrEnum):
    ACTION = "action"
    BONUS_ACTION = "bonus_action"
    REACTION = "reaction"
    LEGENDARY = "legendary"
    LAIR = "lair"
    REGIONAL = "regional"
    SPECIAL = "special"  # traits, abilities


class MonsterTraitMechanic(StrEnum):
    """Typed vocabulary for the most common SRD 5.2 monster traits.

    Foundry ships traits as prose-only ``type: feat`` items; this enum is the
    translator's name→mechanic table (``tools/translators/foundry.py::
    _TRAIT_MECHANICS``). Every other trait keeps ``mechanic=None`` and only
    its ``description`` (typed vocabulary for the top traits, prose fallback
    for the rest).
    """

    MAGIC_RESISTANCE = "magic_resistance"
    LEGENDARY_RESISTANCE = "legendary_resistance"
    AMPHIBIOUS = "amphibious"
    PACK_TACTICS = "pack_tactics"
    SPIDER_CLIMB = "spider_climb"
    WATER_BREATHING = "water_breathing"
    SWARM = "swarm"
    RESTORATION = "restoration"  # Diabolical / Demonic / … Restoration variants
    FLYBY = "flyby"
    HOLD_BREATH = "hold_breath"
    SUNLIGHT_SENSITIVITY = "sunlight_sensitivity"
    UNDEAD_FORTITUDE = "undead_fortitude"
    REGENERATION = "regeneration"
    INCORPOREAL_MOVEMENT = "incorporeal_movement"


class ActionCondition(BaseModel, frozen=True):
    """One condition an action's hit, or a failed save against it, gives its
    target, as the action's text states it."""

    condition: str
    with_it: list[str] = Field(default_factory=list)
    """What the target also has for as long as it has ``condition``: "it has the
    Restrained condition until the grapple ends"."""
    max_size: CreatureSize | None = None
    """"If the target is a Large or smaller creature"."""
    lasts: Literal["source_turn_start", "source_turn_end", "target_turn_end"] | None = None
    """"Until the start (or end) of the monster's next turn", or "until the end
    of its next turn", the target's."""
    minutes: PositiveInt | None = None
    """How long it lasts at most, or after how long the repeated save "succeeds
    automatically"."""
    repeats_save: Literal["once", "each_turn"] | None = None
    """The target repeats the save at the end of its next turn, or of each of its
    turns, and a success ends the condition."""
    then: "ActionCondition | None" = None
    """What failing the save repeated ``once`` gives instead: "Second Failure"."""
    ends_on_damage: bool = False
    at_most: PositiveInt | None = None
    """How many creatures the action can hold Grappled at once: "from one of two
    claws"."""
    escape_dc: PositiveInt | None = None
    """The printed DC to escape the grapple, where it isn't 10 plus the monster's
    Strength (Athletics) modifier."""
    spared_from: str | None = None
    """The slug of the action the monster can't use on the target meanwhile:
    "can't be targeted by the giant crocodile's Tail"."""


class ActionSave(BaseModel, frozen=True):
    """The save an attack's hit forces: "it is subjected to the following
    effect". Creatures it leaves out make none."""

    activity_id: str
    only_types: list[CreatureType] = Field(default_factory=list)
    except_types: list[CreatureType] = Field(default_factory=list)
    except_species: list[str] = Field(default_factory=list)


class ActionOutcome(BaseModel, frozen=True):
    """What an action's hit, or a failed save against it, does beyond the damage
    its activities roll, read from ``MonsterAction.description``. For an action that
    deals its damage without either, ``text`` is the whole description.

    With a ``save`` all of it follows a failure of that save. ``text`` is what no
    other field states, in the description's own words and markup: a host has to
    apply it. A sentence is kept whole, so it can name a condition again that is
    in ``conditions`` too."""

    conditions: list[ActionCondition] = Field(default_factory=list)
    save: ActionSave | None = None
    text: list[str] = Field(default_factory=list)
    then_text: list[str] = Field(default_factory=list)
    """The same about the second failure, ``ActionCondition.then``."""
    hp_at_most: PositiveInt | None = None
    """``text`` is what happens to a target with this many Hit Points or fewer,
    and "otherwise" the target takes the action's damage."""


class ActionTarget(BaseModel, frozen=True):
    """Whom an action can only be used against: "one creature Grappled by the
    behir", "one Frightened creature", "one living creature ... that has 0 Hit
    Points"."""

    has_any: list[str] = Field(default_factory=list)
    """The target has one of these conditions."""
    from_it: bool = False
    """The creature using the action is what gave it the condition."""
    at_zero_hp: bool = False
    """"That has 0 Hit Points"."""


class MonsterAction(BaseModel):
    slug: str
    name: str
    kind: MonsterActionKind
    description: str
    activities: list[Activity] = Field(default_factory=list)
    recharge: str | None = None  # "5-6" for recharge actions
    legendary_cost: PositiveInt | None = None  # cost in legendary action points
    uses_per_day: PositiveInt | None = None
    mechanic: MonsterTraitMechanic | None = None
    """Typed trait mechanic for ``special_abilities`` entries the translator
    recognises (SRD 5.2 stat-block traits); ``None`` for actions and for
    prose-only traits."""
    outcome: ActionOutcome | None = None
    """``None``, and left out of the JSON, for an action whose attack or save only
    deals damage."""
    only_against: ActionTarget | None = None
    """``None``, and left out of the JSON, for an action any target will do for."""

    # No return annotation: one would replace the model's serialization JSON
    # schema with a bare object.
    @model_serializer(mode="wrap")
    def _omit_absent(self, handler: SerializerFunctionWrapHandler):  # type: ignore[no-untyped-def]
        data = handler(self)
        for name in ("outcome", "only_against"):
            if getattr(self, name) is None:
                data.pop(name, None)
        return data


class MonsterTrait(BaseModel):
    """One de-duplicated SRD 5.2 monster trait (``canonical/traits/``), built
    from the embedded CC-BY feat items of the SRD actor documents."""

    slug: str
    name: str
    description: str
    mechanic: MonsterTraitMechanic | None = None
    provenance: Provenance
    review: ReviewState


class Monster(BaseModel):
    slug: str
    name: str
    description: str

    creature_type: CreatureType
    creature_size: CreatureSize
    alignment: str | None = None

    ac: PositiveInt | None = None
    hp: PositiveInt
    hp_dice: str

    ability_scores: AbilityScores
    movement: Movement
    form_speeds: str | None = None
    """The Speeds a shape-shifter has in one form only, as the stat block prints them:
    "40 ft. (wolf form only)". ``None``, and left out of the JSON, for every other monster."""
    senses: Senses

    cr: float
    proficiency_bonus: PositiveInt
    initiative_bonus: int | None = None
    """What the stat block adds to its Initiative roll: 12 in "Initiative +12 (22)".
    For one that prints no Initiative, its Dexterity modifier. ``None`` in a stat
    block of a host's own that doesn't say."""
    spellcasting_ability: Ability | None = None
    """The monster's innate spellcasting ability code (SRD save DC =
    8 + proficiency bonus + this ability's modifier), from Foundry's
    ``system.attributes.spellcasting``. ``None`` for non-spellcasters."""
    legendary_resistance_uses: PositiveInt | None = None
    """SRD 5.2 "Legendary Resistance (N/Day)" pool size, from Foundry's
    ``system.resources.legres.max``. ``None`` when the monster has none."""
    legendary_action_uses: PositiveInt | None = None
    """SRD 5.2 "Legendary Action Uses: N" pool size, from Foundry's
    ``system.resources.legact.max``. ``None`` when the monster has none."""

    saving_throws: SavingThrowProficiencies
    skills: SkillProficiencies

    damage_resistances: list[str] = Field(default_factory=list)
    damage_immunities: list[str] = Field(default_factory=list)
    damage_vulnerabilities: list[str] = Field(default_factory=list)
    condition_immunities: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)

    actions: list[MonsterAction] = Field(default_factory=list)
    legendary_actions: list[MonsterAction] = Field(default_factory=list)
    lair_actions: list[MonsterAction] = Field(default_factory=list)
    special_abilities: list[MonsterAction] = Field(default_factory=list)

    provenance: Provenance
    review: ReviewState

    # No return annotation: one would replace the model's serialization JSON
    # schema with a bare object.
    @model_serializer(mode="wrap")
    def _omit_absent(self, handler: SerializerFunctionWrapHandler):  # type: ignore[no-untyped-def]
        data = handler(self)
        if self.form_speeds is None:
            data.pop("form_speeds", None)
        return data
