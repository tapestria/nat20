"""The build-spec contract: the typed input that resolves into a complete PC.

A host's character builder or a test fixture produces these. Resolution
(build_party_member) is pure; selection (who fills the build-spec) is the producer's job.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Any, Final, cast

from dnd5e_srd_data.loader import AssetLoader
from dnd5e_srd_data.schema.advancement import AdvancementEntry
from dnd5e_srd_data.schema.background import Background
from dnd5e_srd_data.schema.class_ import Class, Subclass
from dnd5e_srd_data.schema.common import PassiveEffectChange
from dnd5e_srd_data.schema.feat import FeatCategory
from dnd5e_srd_data.schema.item import Armor
from dnd5e_srd_data.schema.species import Species
from pydantic import BaseModel, ConfigDict, Field, model_validator

from dnd5e_engine.activities.passive_stats import (
    MOVE_WALK_KEY,
    CombatantMovementModes,
    CombatantSenses,
    interpret_passive_stats,
)
from dnd5e_engine.activities.scale import build_scale_values
from dnd5e_engine.events import Ability
from dnd5e_engine.rules.character import (
    ABILITY_NAME_BY_CODE,
    AbilityName,
    AbilityScoreMethod,
    AcCalcMode,
    ArmorTraining,
    BuildRefusedError,
    HpMode,
    ProficiencyGrants,
    ability_score_improvement,
    ac_mode_eligible,
    ac_modes_from_changes,
    apply_ability_increases,
    apply_chosen_increases,
    apply_fixed_increases,
    armor_class,
    armor_speed_penalty,
    armor_training_from_changes,
    attunement_limit,
    defense_ac_bonus,
    extra_attack_count,
    has_flag,
    hit_dice_pool,
    hit_die_size,
    hit_point_bonus,
    hit_points_max,
    leveled_feature_levels,
    mastery_categories,
    names_weapon,
    proficiency_grants,
    score_requirement,
    speed_increase_applies,
    subclass_gate_level,
    validate_ability_score_method,
    validate_increase_budget,
    weapon_mastery_count,
    weapon_proficiencies_from_changes,
)
from dnd5e_engine.rules.choices import (
    AsiPick,
    FeatPick,
    MagicInitiatePick,
    ParsedChoices,
    parse_selected_choices,
)
from dnd5e_engine.rules.dice import ability_modifier, proficiency_bonus
from dnd5e_engine.rules.skills import SKILL_CODE_TO_SLUG, Skill, passive_perception
from dnd5e_engine.spellcasting import (
    SpellcastingProgression,
    derive_pact_slots,
    derive_spell_slots,
    multiclass_caster_level,
    slots_for_caster_level,
)
from dnd5e_engine.types.combat import SpellcastingAbility

# Long-form -> the canonical field; short-form aliases the backend cache / lib may pass.
# A plain ``dict(ABILITY_NAME_BY_CODE)`` keeps the source's Literal key/value types,
# which mypy then rejects at ``_normalize_abilities``'s ``str`` lookups (dict is
# invariant); the comprehension widens both to ``str`` at the assignment.
_ABILITY_ALIASES: dict[str, str] = {code: name for code, name in ABILITY_NAME_BY_CODE.items()}
_LONG = set(_ABILITY_ALIASES.values())


class AbilityScores(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    strength: int = 10
    dexterity: int = 10
    constitution: int = 10
    intelligence: int = 10
    wisdom: int = 10
    charisma: int = 10


class CharacterBuildSpec(BaseModel):
    """The typed input that resolves into a complete PC.

    ``classes`` is the multiclass carrier — a ``{class_slug: level}``
    map. ``class_slug`` (= the FIRST key, the primary class) and ``level`` (= the SUM
    of class levels) are kept as single-class aliases and always populated, so
    existing single-class callers (``CharacterBuildSpec(class_slug=..., level=...)``)
    keep working exactly as before.

    Caveat: ``model_copy(update=...)`` bypasses the ``mode="before"``
    validator below (Pydantic does not re-run before-validators on
    ``model_copy``), so a ``model_copy`` that changes only ``level`` or only
    ``classes`` can desync the two fields. Construct a fresh
    ``CharacterBuildSpec(...)`` instead of ``model_copy`` when changing
    either field.

    C19 derivation inputs — see ``derive_sheet``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    species_slug: str
    class_slug: str = ""
    classes: dict[str, int] = Field(default_factory=dict)
    subclass_slug: str | None = None
    level: int = Field(ge=1, le=20, default=1)
    ability_scores: AbilityScores = Field(default_factory=AbilityScores)
    equipment: tuple[str, ...] = ()
    selected_choices: tuple[str, ...] = ()
    background_slug: str | None = None
    hp_mode: HpMode = "fixed"
    # Host-recorded Hit Die results per class for ``hp_mode="rolled"``: the
    # first class records ``level - 1`` rolls (its level 1 is the maximum),
    # every other class ``level``. Recorded, never re-rolled, so a sheet
    # re-derives identically.
    hp_rolls: dict[str, tuple[int, ...]] = Field(default_factory=dict)
    # ``None`` lets derive_sheet pick the best mode the character's features and
    # worn equipment allow; a value forces that mode (SRD 5.2: "you can benefit
    # from only one at a time").
    ac_calc_mode: AcCalcMode | None = None
    attuned_items: tuple[str, ...] = ()
    ability_score_method: AbilityScoreMethod | None = None

    @model_validator(mode="before")
    @classmethod
    def _reconcile_classes(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        data = dict(data)
        classes = dict(data.get("classes") or {})
        class_slug = data.get("class_slug")
        level = data.get("level")
        if classes:
            for slug, lvl in classes.items():
                if not isinstance(lvl, int) or lvl < 1:
                    raise ValueError(
                        f"class level for {slug!r} must be a positive int, got {lvl!r}"
                    )
            total = sum(classes.values())
            primary = next(iter(classes))
            if class_slug and class_slug not in classes:
                raise ValueError(
                    f"class_slug {class_slug!r} is not one of classes {sorted(classes)}"
                )
            if level is not None and level != total:
                raise ValueError(f"level {level} does not equal the sum of classes ({total})")
            data["class_slug"] = class_slug or primary
            data["level"] = total
            data["classes"] = classes
        elif class_slug:
            data["classes"] = {class_slug: level if level is not None else 1}
        else:
            raise ValueError("CharacterBuildSpec needs class_slug or classes")
        return data


class CombatInstance(BaseModel):
    """Combat-instance values a host may pin, overriding derivation.

    Entity identity (entity_id/name) always comes from here. Character values
    such as HP, AC, attack bonus and speed may be pinned here; leaving any of
    ``hp_current``/``hp_max``/``ac``/``attack_bonus``/``base_speed`` as its
    ``None`` default lets ``build_party_member`` derive it from the build
    spec instead. Deciding by ``is None`` (rather than a
    ``model_fields_set`` sentinel) means a ``CombatInstance`` rebuilt from
    ``CombatInstance(**inst.model_dump())``, or round-tripped through JSON,
    still derives whatever it left unset. ``initiative`` is seated as given
    (``0`` by default); ``None`` lets ``start_combat`` roll it — d20 + the
    derived Dexterity modifier, plus the Proficiency Bonus for a character
    with Alert (SRD 5.2 Initiative: "every participant rolls Initiative; they
    make a Dexterity check").
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    entity_id: str
    name: str
    hp_current: int | None = None
    hp_max: int | None = None
    ac: int | None = None
    attack_bonus: int | None = None
    base_speed: int | None = None
    initiative: int | None = 0
    zone_id: str = ""
    concentration_effect_id: str | None = None
    spell_slots: dict[int, int] = Field(default_factory=dict)
    # SRD Pact Magic — the Warlock's separately-recovering slot pool
    # ``{slot_level: count_remaining}``, spent by the orchestrator.
    pact_slots: dict[int, int] = Field(default_factory=dict)
    spells_known: tuple[str, ...] = ()


def _normalize_abilities(raw: dict[str, int]) -> AbilityScores:
    out: dict[str, int] = {}
    for k, v in raw.items():
        key = _ABILITY_ALIASES.get(k, k)
        if key not in _LONG:
            raise BuildRefusedError(f"unknown ability key: {k!r}")
        out[key] = int(v)
    return AbilityScores(**out)


def make_build_spec(
    *,
    species_slug: str,
    class_slug: str | None = None,
    level: int | None = None,
    classes: Mapping[str, int] | None = None,
    subclass_slug: str | None = None,
    ability_scores: dict[str, int] | None = None,
    equipment: tuple[str, ...] = (),
    selected_choices: tuple[str, ...] = (),
    background_slug: str | None = None,
    hp_mode: HpMode = "fixed",
    hp_rolls: Mapping[str, Sequence[int]] | None = None,
    ac_calc_mode: AcCalcMode | None = None,
    attuned_items: tuple[str, ...] = (),
    ability_score_method: AbilityScoreMethod | None = None,
) -> CharacterBuildSpec:
    payload: dict[str, Any] = {
        "species_slug": species_slug,
        "subclass_slug": subclass_slug,
        "ability_scores": _normalize_abilities(ability_scores or {}),
        "equipment": equipment,
        "selected_choices": selected_choices,
        "background_slug": background_slug,
        "hp_mode": hp_mode,
        "hp_rolls": {k: tuple(v) for k, v in (hp_rolls or {}).items()},
        "ac_calc_mode": ac_calc_mode,
        "attuned_items": attuned_items,
        "ability_score_method": ability_score_method,
    }
    if classes:
        payload["classes"] = dict(classes)
    if class_slug is not None:
        payload["class_slug"] = class_slug
    if level is not None:
        payload["level"] = level
    return CharacterBuildSpec(**payload)


def _progressions(
    classes: Mapping[str, int], loader: AssetLoader
) -> dict[str, tuple[SpellcastingProgression, int]]:
    out: dict[str, tuple[SpellcastingProgression, int]] = {}
    for slug, lvl in classes.items():
        cls = loader.get_class(slug)
        if cls is None:
            raise BuildRefusedError(f"unknown class: {slug!r}")
        out[slug] = (cast(SpellcastingProgression, str(cls.spellcasting.progression)), lvl)
    return out


def derive_multiclass_slots(
    classes: Mapping[str, int], *, loader: AssetLoader | None = None
) -> dict[int, int]:
    """Multiclass Spellcasting-feature slots for a ``{class_slug: level}`` map.

    Reads each class's ``spellcasting.progression`` through ``loader`` (default:
    the configured lib loader), applies the SRD per-class rounding and looks
    the total up in the Multiclass Spellcaster table. A single-class map returns
    exactly ``derive_spell_slots(...)`` for that class.
    """
    if loader is None:
        from dnd5e_engine.lib_loader import get_lib_loader

        loader = get_lib_loader()
    return slots_for_caster_level(multiclass_caster_level(_progressions(classes, loader)))


def derive_multiclass_pact_slots(
    classes: Mapping[str, int], *, loader: AssetLoader | None = None
) -> dict[int, int]:
    """Pact Magic pool for the ``pact``-progression class levels in ``classes`` (``{}`` if none)."""
    if loader is None:
        from dnd5e_engine.lib_loader import get_lib_loader

        loader = get_lib_loader()
    pact_levels = [lvl for prog, lvl in _progressions(classes, loader).values() if prog == "pact"]
    return derive_pact_slots(sum(pact_levels)) if pact_levels else {}


_log = logging.getLogger(__name__)

_LeveledSource = tuple[Class | Subclass | Species | None, int]

# SRD 5.2 Epic Boon feats: "Epic Boon Feat (Prerequisite: Level 19+)". Two boons
# carry no level prerequisite in the dataset, so the floor comes from the
# category.
_EPIC_BOON_LEVEL: Final = 19
_MAGIC_INITIATE: Final = "magic-initiate"


class DerivedSheet(BaseModel):
    """Everything ``derive_sheet`` derives from a ``CharacterBuildSpec``.

    Vocabularies match the engine inputs a host feeds next: ability modifiers
    keyed by the long ability name (the ``AbilityScores`` fields), save
    proficiencies by 3-letter ``Ability`` code and skills by long-form slug —
    as ``PartyMemberSpec`` and ``CheckSpec`` take them.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ability_scores: AbilityScores
    ability_modifiers: dict[AbilityName, int]
    proficiency_bonus: int
    base_speed: int
    movement_modes: CombatantMovementModes
    senses: CombatantSenses
    damage_resistances: tuple[str, ...]
    damage_immunities: tuple[str, ...]
    condition_immunities: tuple[str, ...]
    save_proficiencies: frozenset[Ability]
    skill_proficiencies: frozenset[Skill]
    skill_expertise: frozenset[Skill]
    weapon_proficiencies: frozenset[str]
    # SRD 5.2 Weapon Mastery: the kinds of weapons the ``mastery:`` tokens chose,
    # and how many the build's class levels let it choose. Fewer picks than the
    # count means some are still to choose.
    weapon_masteries: tuple[str, ...] = ()
    weapon_mastery_count: int = 0
    armor_training: frozenset[ArmorTraining]
    passive_perception: int
    jack_of_all_trades: bool
    reliable_talent: bool
    stealth_disadvantage: bool
    extra_attack_count: int
    features: tuple[str, ...]
    feats: tuple[str, ...]
    # The ``features`` picked from feature-choice pools, and the trait choices
    # (``dr:<type>``) as Foundry trait keys.
    chosen_features: tuple[str, ...] = ()
    chosen_traits: tuple[str, ...] = ()
    # SRD 5.2 Magic Initiate: each spell the ``magic-initiate:`` tokens chose →
    # the ability that casts it, and the level 1 spells cast once per Long Rest
    # without a spell slot.
    spell_abilities: dict[str, SpellcastingAbility] = Field(default_factory=dict)
    slotless_casts: tuple[str, ...] = ()
    spell_slots: dict[int, int]
    pact_slots: dict[int, int]
    hp_max: int
    hit_dice: dict[int, int]
    ac: int
    ac_calc_mode: AcCalcMode


def _class_docs(classes: Mapping[str, int], loader: AssetLoader) -> dict[str, Class]:
    docs: dict[str, Class] = {}
    for slug in classes:
        cls = loader.get_class(slug)
        if cls is None:
            raise BuildRefusedError(f"unknown class: {slug!r}")
        docs[slug] = cls
    return docs


def _species(slug: str, loader: AssetLoader) -> Species:
    species = loader.get_species(slug)
    if species is None:
        raise BuildRefusedError(f"unknown species: {slug!r}")
    return species


def _subclass(
    spec: CharacterBuildSpec, class_docs: Mapping[str, Class], loader: AssetLoader
) -> tuple[Subclass | None, int]:
    """The subclass and its owning class's level. SRD 5.2 grants a subclass at
    the class's ``Subclass`` advancement level, so naming one earlier is not a
    legal build; a multiclass subclass may belong to any class taken."""
    if spec.subclass_slug is None:
        return None, 0
    sub = loader.get_subclass(spec.subclass_slug)
    if sub is None:
        raise BuildRefusedError(f"unknown subclass: {spec.subclass_slug!r}")
    owner = sub.class_identifier
    if owner not in spec.classes:
        raise BuildRefusedError(
            f"subclass {spec.subclass_slug!r} is not a subclass of any of {sorted(spec.classes)}"
        )
    gate = subclass_gate_level(class_docs[owner])
    level = spec.classes[owner]
    if gate is not None and level < gate:
        raise BuildRefusedError(
            f"subclass {spec.subclass_slug!r} needs {owner} level {gate}; the build has {level}"
        )
    return sub, level


def _always_on_changes(
    features: Sequence[str], loader: AssetLoader
) -> list[tuple[str, PassiveEffectChange]]:
    """Changes of every always-on passive effect (``transfer`` and not
    ``disabled``) on the character's features, each with its feature. An
    unresolved slug is logged and skipped: a dataset gap must not block a sheet."""
    changes: list[tuple[str, PassiveEffectChange]] = []
    for slug in features:
        feature = loader.get_feature(slug)
        if feature is None:
            _log.warning(
                "derive_sheet: granted feature slug did not resolve to a canonical "
                "feature; skipping",
                extra={"granted_feature_slug": slug},
            )
            continue
        for passive in feature.passive_effects:
            if passive.transfer and not passive.disabled:
                changes.extend((slug, change) for change in passive.changes)
    return changes


def _hit_points(
    spec: CharacterBuildSpec,
    die_sizes: Mapping[str, int],
    con_modifier: int,
    changes: Sequence[PassiveEffectChange],
) -> int:
    if spec.hp_mode == "fixed" and spec.hp_rolls:
        raise BuildRefusedError(
            "hp_rolls given with hp_mode='fixed'; set hp_mode='rolled' to use them"
        )
    rolls = spec.hp_rolls if spec.hp_mode == "rolled" else None
    return hit_points_max(spec.classes, die_sizes, con_modifier, rolls=rolls) + hit_point_bonus(
        changes, total_level=spec.level, classes=spec.classes
    )


def _background(slug: str | None, loader: AssetLoader) -> Background | None:
    if slug is None:
        return None
    background = loader.get_background(slug)
    if background is None:
        raise BuildRefusedError(f"unknown background: {slug!r}")
    return background


def _background_feats(background: Background | None, loader: AssetLoader) -> list[str]:
    """The background's feat — SRD 5.2: "A background gives your character a
    specified Origin feat"."""
    if background is None or not background.starting_feat_slug:
        return []
    if loader.get_feat(background.starting_feat_slug) is None:
        raise ValueError(
            f"background {background.slug!r} grants unknown feat {background.starting_feat_slug!r}"
        )
    return [background.starting_feat_slug]


def _skills(
    grants: ProficiencyGrants, background: Background | None, choices: ParsedChoices
) -> tuple[frozenset[Skill], frozenset[Skill]]:
    skills = set(grants.skills) | set(choices.skills)
    if background is not None:
        skills |= {
            SKILL_CODE_TO_SLUG[c] for c in background.skill_proficiencies if c in SKILL_CODE_TO_SLUG
        }
    for skill in choices.expertise:
        if skill not in skills:
            raise BuildRefusedError(f"Expertise in {skill} needs proficiency in {skill}")
    return frozenset(skills), frozenset(choices.expertise)


def _mastery_count(
    picks: Sequence[str],
    spec: CharacterBuildSpec,
    class_docs: Mapping[str, Class],
    proficiencies: frozenset[str],
    loader: AssetLoader,
) -> int:
    """How many kinds of weapons the build may choose for Weapon Mastery, after
    checking the kinds it chose. SRD 5.2: "Your training with weapons allows you
    to use the mastery properties of two kinds of weapons of your choice with
    which you have proficiency". Each class with the feature adds its own kinds."""
    counts = {
        slug: count
        for slug, level in spec.classes.items()
        if (count := weapon_mastery_count(class_docs[slug], level))
    }
    chosen_for: dict[str, set[str]] = {}
    for slug in picks:
        weapon = loader.get_weapon(slug)
        if weapon is None or weapon.mastery is None:
            raise BuildRefusedError(
                f"mastery:{slug}: {slug!r} is not a weapon with a mastery property"
            )
        if weapon.base_weapon not in (None, slug):
            raise BuildRefusedError(
                f"mastery:{slug}: name the kind of weapon, mastery:{weapon.base_weapon}"
            )
        if counts and not names_weapon(proficiencies, weapon):
            raise BuildRefusedError(f"mastery:{slug}: the build has no proficiency with {slug!r}")
        chosen_for[slug] = {c for c in counts if weapon.weapon_category in mastery_categories(c)}
        if not chosen_for[slug]:
            raise BuildRefusedError(
                f"mastery:{slug}: no Weapon Mastery feature of the build covers {slug!r}"
            )
    # A pick only some of the classes can make counts against those alone.
    for size in range(1, len(counts) + 1):
        for classes in combinations(counts, size):
            theirs = [slug for slug in picks if chosen_for[slug] <= set(classes)]
            allowed = sum(counts[c] for c in classes)
            if len(theirs) > allowed:
                raise BuildRefusedError(
                    f"mastery: picks {theirs}; {' and '.join(classes)} may choose {allowed} "
                    "kinds of weapons at this level"
                )
    return sum(counts.values())


def _choice_options(level_sources: Sequence[_LeveledSource]) -> dict[str, str]:
    """Every option of every feature-choice pool the build has reached (a pool
    opens at its first schedule level with a non-zero count) → its ref type."""
    options: dict[str, str] = {}
    for source, level in level_sources:
        if source is None:
            continue
        for choice in source.feature_choices:
            if any(step.count > 0 and step.level <= level for step in choice.schedule):
                for option in choice.pool:
                    options.setdefault(option.slug, option.ref_type)
    return options


#: SRD 5.2 Lessons of the First Ones: "gain one Origin feat of your choice". The
#: dataset gives the invocation no pool of its own.
_LESSONS: Final = "lessons-of-the-first-ones"


def _lesson_feats(
    picks: Sequence[str], options: Mapping[str, str], loader: AssetLoader
) -> dict[str, str]:
    """The Origin feats Lessons of the First Ones opens to a build that picks
    it, as ``_choice_options`` gives a pool."""
    if _LESSONS not in picks or _LESSONS not in options:
        return {}
    feats = (loader.get_feat(slug) for slug in loader.list_slugs("feats"))
    return {f.slug: "feat" for f in feats if f is not None and f.category == FeatCategory.ORIGIN}


def _trait_choices(tokens: Sequence[str], species: Species) -> tuple[str, ...]:
    """The trait choices ``tokens`` pick, checked against the species' trait
    choice pools (SRD 5.2 Dragonborn, Damage Resistance: "You have Resistance to
    the damage type determined by your Draconic Ancestry trait"): each token in
    a pool, no more than its count."""
    pools = [
        (choice.get("count", 1), set(choice.get("pool", ())))
        for entry in species.advancement
        if entry.type == "Trait"
        for choice in entry.configuration.get("choices", ())
    ]
    for token in tokens:
        if not any(token in pool for _, pool in pools):
            raise BuildRefusedError(
                f"selected_choices token {token!r} is not a trait choice of the species"
            )
    for count, pool in pools:
        picked = [t for t in tokens if t in pool]
        if len(picked) > count:
            raise BuildRefusedError(
                f"selected_choices picks {picked} where the species allows {count}"
            )
    return tuple(tokens)


def _split_picks(picks: Sequence[str], options: Mapping[str, str]) -> tuple[list[str], list[str]]:
    features: list[str] = []
    feats: list[str] = []
    for slug in picks:
        ref_type = options.get(slug)
        if ref_type is None:
            raise BuildRefusedError(
                f"selected_choices pick {slug!r} is not an option of any feature choice "
                "this build has reached"
            )
        (feats if ref_type == "feat" else features).append(slug)
    return features, feats


def _asi_slot(
    kind: str,
    class_slug: str,
    level: int,
    spec: CharacterBuildSpec,
    class_docs: Mapping[str, Class],
    used: set[tuple[str, int]],
) -> AdvancementEntry:
    token = f"{kind}:{class_slug}:{level}"
    if class_slug not in spec.classes:
        raise BuildRefusedError(
            f"{token}: {class_slug!r} is not one of the build's classes {sorted(spec.classes)}"
        )
    if level > spec.classes[class_slug]:
        raise BuildRefusedError(
            f"{token} needs {class_slug} level {level}; the build has {spec.classes[class_slug]}"
        )
    entry = ability_score_improvement(class_docs[class_slug], level)
    if entry is None:
        raise BuildRefusedError(
            f"{token}: there is no Ability Score Improvement at {class_slug} level {level}"
        )
    if (class_slug, level) in used:
        raise BuildRefusedError(
            f"the Ability Score Improvement at {class_slug} level {level} is already used"
        )
    used.add((class_slug, level))
    return entry


def _starting_scores(
    spec: CharacterBuildSpec, choices: ParsedChoices, background: Background | None
) -> dict[AbilityName, int]:
    """Base scores and the background adjustment: the scores at level 1."""
    scores = cast(dict[AbilityName, int], spec.ability_scores.model_dump())
    if spec.ability_score_method is not None:
        validate_ability_score_method(scores, spec.ability_score_method)
    if choices.background is None:
        return scores
    if background is None:
        raise BuildRefusedError("a background: choice needs background_slug")
    options = background.ability_options
    source = f"background {background.slug!r}"
    validate_increase_budget(
        choices.background,
        allowed={ABILITY_NAME_BY_CODE[code] for code in options.options},
        points=options.points,
        cap=options.cap,
        source=source,
    )
    return apply_ability_increases(scores, choices.background, source=source)


def _asi_scores(
    scores: Mapping[AbilityName, int],
    spec: CharacterBuildSpec,
    choices: ParsedChoices,
    class_docs: Mapping[str, Class],
    used: set[tuple[str, int]],
) -> dict[AbilityName, int]:
    """``scores`` after each Ability Score Improvement, in token order."""
    raised = dict(scores)
    for pick in choices.asis:
        entry = _asi_slot("asi", pick.class_slug, pick.level, spec, class_docs, used)
        raised = apply_chosen_increases(
            raised, pick.increases, entry, source=f"asi:{pick.class_slug}:{pick.level}"
        )
    return raised


def _feat_scores(
    scores: Mapping[AbilityName, int], picks: Sequence[FeatPick], loader: AssetLoader
) -> dict[AbilityName, int]:
    """``scores`` (the ASIs applied) after the increase each feat names. The
    lowest maximum comes first: an Epic Boon goes past 20, and an increase that
    stops at 20 can only have come before it. A feat that raises a score but
    names no increase has none chosen yet."""
    chosen: list[tuple[AdvancementEntry, FeatPick]] = []
    for pick in picks:
        if not pick.increases:
            continue
        feat = loader.get_feat(pick.feat_slug)
        entry = None if feat is None else ability_score_improvement(feat)
        if entry is None:
            raise BuildRefusedError(f"feat {pick.feat_slug!r} does not raise an ability score")
        chosen.append((entry, pick))
    raised = dict(scores)
    for entry, pick in sorted(chosen, key=lambda c: c[0].configuration.get("max") or 0):
        raised = apply_chosen_increases(
            raised, pick.increases, entry, source=f"feat {pick.feat_slug!r}"
        )
    return raised


def _check_score_requirement(
    pick: FeatPick, requirement: str, scores: Mapping[AbilityName, int], choices: ParsedChoices
) -> None:
    """A feat's ability score prerequisite, against the highest score the build
    can have had when it took the feat: ``scores`` (at level 1) and every increase
    but those of the same class at this level or later."""
    needed = score_requirement(requirement)
    if needed is None:
        return
    names, minimum = needed
    picks: list[AsiPick | FeatPick] = [*choices.asis, *choices.feats]
    earlier = [
        other.increases
        for other in picks
        if other.class_slug != pick.class_slug or other.level < pick.level
    ]
    had = {name: scores[name] + sum(i.get(name, 0) for i in earlier) for name in names}
    if max(had.values()) < minimum:
        raise BuildRefusedError(
            f"feat {pick.feat_slug!r} needs {requirement}; at {pick.class_slug} level "
            f"{pick.level} the build has {had} at most"
        )


def _asi_level_feats(
    spec: CharacterBuildSpec,
    choices: ParsedChoices,
    class_docs: Mapping[str, Class],
    used: set[tuple[str, int]],
    owned: set[str],
    starting_scores: Mapping[AbilityName, int],
    loader: AssetLoader,
) -> list[str]:
    feats: list[str] = []
    for pick in choices.feats:
        _asi_slot("feat", pick.class_slug, pick.level, spec, class_docs, used)
        if pick.feat_slug == "ability-score-improvement":
            raise BuildRefusedError(
                f"feat:{pick.class_slug}:{pick.level}:ability-score-improvement: use an "
                "asi:<class>:<level>:<ability>+<n> token to take Ability Score Improvement, "
                "not a feat: token"
            )
        feat = loader.get_feat(pick.feat_slug)
        if feat is None:
            raise BuildRefusedError(f"unknown feat: {pick.feat_slug!r}")
        # The highest character level the build can have had when it reached
        # this class level: every level it took afterwards was in another class.
        taken_at = spec.level - (spec.classes[pick.class_slug] - pick.level)
        if feat.category is FeatCategory.EPIC_BOON and taken_at < _EPIC_BOON_LEVEL:
            raise BuildRefusedError(
                f"feat {feat.slug!r} is an Epic Boon and needs character level "
                f"{_EPIC_BOON_LEVEL}; feat:{pick.class_slug}:{pick.level} is taken at "
                f"character level {taken_at} at most"
            )
        for prerequisite in feat.prerequisites:
            if prerequisite.level is not None and taken_at < prerequisite.level:
                raise BuildRefusedError(
                    f"feat {feat.slug!r} needs character level {prerequisite.level}; "
                    f"feat:{pick.class_slug}:{pick.level} is taken at character level "
                    f"{taken_at} at most"
                )
            missing = sorted(set(prerequisite.feats) - owned)
            if missing:
                raise BuildRefusedError(f"feat {feat.slug!r} needs {missing}")
            _check_score_requirement(pick, prerequisite.requirement, starting_scores, choices)
        feats.append(feat.slug)
    return feats


def _check_repeats(feats: Sequence[str], loader: AssetLoader) -> None:
    """SRD 5.2: "A feat can be taken only once unless its description states
    otherwise in a "Repeatable" subsection" (``Feat.repeatable``)."""
    for slug in sorted({slug for slug in feats if feats.count(slug) > 1}):
        feat = loader.get_feat(slug)
        if feat is None or not feat.repeatable:
            raise BuildRefusedError(
                f"feat {slug!r} is not repeatable; the build takes it {feats.count(slug)} times"
            )


def _magic_initiate_spells(
    picks: Sequence[MagicInitiatePick], feats: Sequence[str], loader: AssetLoader
) -> tuple[dict[str, SpellcastingAbility], tuple[str, ...]]:
    """SRD 5.2 Magic Initiate: "You learn two cantrips of your choice ...
    Intelligence, Wisdom, or Charisma is your spellcasting ability for this
    feat's spells"; "Choose a level 1 spell ... You can cast it once without a
    spell slot". One ``magic-initiate:`` token per Magic Initiate the build
    takes; one without a token has no spells chosen yet. Returns each chosen
    spell's ability and the level 1 spells cast without a slot. Which list a
    spell is on is not checked: a caller can, with the dataset's ``Spell.classes``."""
    taken = feats.count(_MAGIC_INITIATE)
    if len(picks) > taken:
        raise BuildRefusedError(
            f"selected_choices has {len(picks)} magic-initiate: tokens but the build "
            f"takes Magic Initiate {taken} times"
        )
    abilities: dict[str, SpellcastingAbility] = {}
    for pick in picks:
        for slug, level in ((pick.cantrips[0], 0), (pick.cantrips[1], 0), (pick.spell, 1)):
            spell = loader.get_spell(slug)
            if spell is None:
                raise BuildRefusedError(f"unknown spell: {slug!r}")
            if spell.level != level:
                want = "a cantrip" if level == 0 else "a level 1 spell"
                got = "a cantrip" if spell.level == 0 else f"a level {spell.level} spell"
                raise BuildRefusedError(f"Magic Initiate: {slug!r} is {got}, not {want}")
            abilities[slug] = pick.ability
    return abilities, tuple(pick.spell for pick in picks)


@dataclass(frozen=True)
class _Worn:
    body: Armor | None
    body_bonus: int
    shield: Armor | None
    shield_bonus: int


def _attuned(
    spec: CharacterBuildSpec, loader: AssetLoader, changes: Sequence[PassiveEffectChange]
) -> frozenset[str]:
    attuned = spec.attuned_items
    if len(set(attuned)) != len(attuned):
        raise BuildRefusedError(f"attuned_items repeats an item: {sorted(attuned)}")
    limit = attunement_limit(changes)
    if len(attuned) > limit:
        raise BuildRefusedError(
            f"attuned_items has {len(attuned)} items; SRD 5.2 allows no more than {limit}"
        )
    for slug in attuned:
        if slug not in spec.equipment:
            raise BuildRefusedError(f"attuned item {slug!r} is not in equipment")
        item = loader.get_item(slug)
        if item is None:
            raise BuildRefusedError(f"unknown item: {slug!r}")
        if not item.requires_attunement:
            raise BuildRefusedError(f"{slug!r} does not require attunement")
    return frozenset(attuned)


def _worn(
    spec: CharacterBuildSpec,
    loader: AssetLoader,
    training: frozenset[ArmorTraining],
    changes: Sequence[PassiveEffectChange],
) -> _Worn:
    """Worn body armor and wielded Shield. SRD 5.2: "A creature can wear only one
    suit of armor at a time and wield only one Shield at a time"; "You gain the
    Armor Class benefit of a Shield only if you have training with it". A magic
    bonus counts once the item is attuned, when it requires attunement."""
    attuned = _attuned(spec, loader, changes)
    body: list[Armor] = []
    shields: list[Armor] = []
    for slug in spec.equipment:
        armor = loader.get_armor(slug)
        if armor is not None:
            (shields if armor.armor_category == "shield" else body).append(armor)
    if len(body) > 1:
        raise BuildRefusedError(
            f"equipment wears more than one suit of armor: {[a.slug for a in body]}"
        )
    if len(shields) > 1:
        raise BuildRefusedError(
            f"equipment wields more than one Shield: {[a.slug for a in shields]}"
        )

    def bonus(armor: Armor) -> int:
        active = not armor.requires_attunement or armor.slug in attuned
        return armor.magical_bonus if active else 0

    worn_body = body[0] if body else None
    shield = shields[0] if shields else None
    shield_bonus = shield.base_ac + bonus(shield) if shield and "shield" in training else 0
    return _Worn(worn_body, bonus(worn_body) if worn_body else 0, shield, shield_bonus)


def _worn_changes(
    feature_changes: Sequence[tuple[str, PassiveEffectChange]], worn: _Worn
) -> list[PassiveEffectChange]:
    """The features' changes without the walking-Speed increases the worn armor
    or Shield rules out. Roving's Climb and Swim Speeds have no such condition."""
    return [
        change
        for slug, change in feature_changes
        if change.key != MOVE_WALK_KEY
        or speed_increase_applies(
            slug, body_armor=worn.body, wielding_shield=worn.shield is not None
        )
    ]


def _senses(senses: CombatantSenses, feats: Collection[str]) -> CombatantSenses:
    """SRD 5.2 Boon of Truesight: "You have Truesight with a range of 60 feet." The
    dataset has it as text alone."""
    if "boon-of-truesight" not in feats:
        return senses
    return senses.model_copy(update={"truesight": max(60, senses.truesight or 0)})


def _ac_mode(
    explicit: AcCalcMode | None,
    changes: Sequence[PassiveEffectChange],
    modifiers: Mapping[AbilityName, int],
    worn: _Worn,
) -> AcCalcMode:
    wearing, shielded = worn.body is not None, worn.shield is not None
    if explicit is not None:
        if not ac_mode_eligible(explicit, wearing_armor=wearing, wielding_shield=shielded):
            raise BuildRefusedError(
                f"ac_calc_mode {explicit!r} does not apply with the worn equipment "
                f"({[a.slug for a in (worn.body, worn.shield) if a]})"
            )
        return explicit
    eligible = sorted(
        mode
        for mode in ac_modes_from_changes(changes)
        if ac_mode_eligible(mode, wearing_armor=wearing, wielding_shield=shielded)
    )
    return max(
        eligible,
        key=lambda mode: armor_class(
            mode,
            modifiers,
            body_armor=worn.body,
            body_armor_bonus=worn.body_bonus,
            shield_bonus=worn.shield_bonus,
        ),
    )


def derive_sheet(spec: CharacterBuildSpec, *, loader: AssetLoader) -> DerivedSheet:
    """Derive the character sheet a ``CharacterBuildSpec`` describes (SRD 5.2
    Character Creation, Level Advancement and Multiclassing).

    Pure apart from ``loader`` reads; draws no dice. Raises ``BuildRefusedError``
    for an unknown slug or a build the SRD forbids.
    """
    choices = parse_selected_choices(spec.selected_choices)
    class_docs = _class_docs(spec.classes, loader)
    species = _species(spec.species_slug, loader)
    subclass, subclass_level = _subclass(spec, class_docs, loader)
    background = _background(spec.background_slug, loader)
    level_sources: list[_LeveledSource] = [
        *((class_docs[slug], level) for slug, level in spec.classes.items()),
        (subclass, subclass_level),
        (species, spec.level),
    ]
    granted = leveled_feature_levels(level_sources)
    options = _choice_options(level_sources)
    options |= _lesson_feats(choices.picks, options, loader)
    picked_features, picked_feats = _split_picks(choices.picks, options)
    traits = _trait_choices(choices.traits, species)
    features = list(dict.fromkeys([*granted, *picked_features]))
    feature_changes = _always_on_changes(features, loader)
    changes = [change for _, change in feature_changes]
    used_asi_slots: set[tuple[str, int]] = set()
    starting_scores = _starting_scores(spec, choices, background)
    scores = _asi_scores(starting_scores, spec, choices, class_docs, used_asi_slots)
    origin_feats = [*_background_feats(background, loader), *picked_feats]
    feats = [
        *origin_feats,
        *_asi_level_feats(
            spec,
            choices,
            class_docs,
            used_asi_slots,
            {*features, *origin_feats},
            starting_scores,
            loader,
        ),
    ]
    _check_repeats(feats, loader)
    scores = _feat_scores(scores, choices.feats, loader)
    # The capstones come at class level 20, after every increase a build chose.
    scores = apply_fixed_increases(
        scores,
        [*level_sources, *((loader.get_feature(slug), level) for slug, level in granted.items())],
    )
    spell_abilities, slotless_casts = _magic_initiate_spells(choices.magic_initiate, feats, loader)
    modifiers = {name: ability_modifier(score) for name, score in scores.items()}
    pb = proficiency_bonus(spec.level)
    grants = proficiency_grants(
        [
            *(
                (class_docs[slug], level, "primary" if index == 0 else "secondary")
                for index, (slug, level) in enumerate(spec.classes.items())
            ),
            (subclass, subclass_level, None),
            (species, spec.level, None),
        ]
    )
    training = grants.armor | armor_training_from_changes(changes)
    worn = _worn(spec, loader, training, changes)
    mode = _ac_mode(spec.ac_calc_mode, changes, modifiers, worn)
    skills, expertise = _skills(grants, background, choices)
    weapon_proficiencies = grants.weapons | weapon_proficiencies_from_changes(changes)
    jack = has_flag(changes, "flags.dnd5e.jackOfAllTrades")
    # Disciplined Survivor (Monk 14): "Your physical and mental discipline
    # grant you proficiency in all saving throws."
    save_proficiencies = (
        frozenset(ABILITY_NAME_BY_CODE)
        if has_flag(changes, "flags.dnd5e.diamondSoul")
        else grants.saves
    )
    die_sizes = {slug: hit_die_size(str(cls.hit_die)) for slug, cls in class_docs.items()}
    walk = species.movement.walk or 30
    passive = interpret_passive_stats(
        changes=_worn_changes(feature_changes, worn),
        trait_grants=species.trait_grants,
        species_senses=species.senses,
        species_base_speed=walk,
        scale_values=build_scale_values(
            class_slug=spec.class_slug,
            subclass_slug=spec.subclass_slug,
            species_slug=spec.species_slug,
            level=spec.level,
            loader=loader,
            classes=spec.classes,
        ),
    )
    if passive.skipped_keys:
        _log.debug(
            "derive_sheet: skipped non-allowlisted passive keys",
            extra={"skipped_keys": passive.skipped_keys},
        )
    return DerivedSheet(
        ability_scores=AbilityScores(**scores),
        ability_modifiers=modifiers,
        proficiency_bonus=pb,
        base_speed=(
            walk + passive.walk_speed_bonus - armor_speed_penalty(worn.body, scores["strength"])
        ),
        movement_modes=passive.movement_modes,
        senses=_senses(passive.senses, feats),
        damage_resistances=tuple(
            dict.fromkeys([*passive.resistances, *(t.partition(":")[2] for t in traits)])
        ),
        damage_immunities=passive.immunities,
        condition_immunities=passive.condition_immunities,
        save_proficiencies=save_proficiencies,
        skill_proficiencies=skills,
        skill_expertise=expertise,
        weapon_proficiencies=weapon_proficiencies,
        weapon_masteries=choices.masteries,
        weapon_mastery_count=_mastery_count(
            choices.masteries, spec, class_docs, weapon_proficiencies, loader
        ),
        armor_training=training,
        passive_perception=passive_perception(
            scores["wisdom"],
            "perception" in skills,
            pb,
            expertise="perception" in expertise,
            jack_of_all_trades=jack,
        ),
        jack_of_all_trades=jack,
        reliable_talent=has_flag(changes, "flags.dnd5e.reliableTalent"),
        stealth_disadvantage=bool(worn.body and worn.body.stealth_disadvantage),
        extra_attack_count=extra_attack_count(features),
        features=tuple(features),
        feats=tuple(feats),
        chosen_features=tuple(dict.fromkeys(picked_features)),
        chosen_traits=traits,
        spell_abilities=spell_abilities,
        slotless_casts=slotless_casts,
        spell_slots=derive_multiclass_slots(spec.classes, loader=loader),
        pact_slots=derive_multiclass_pact_slots(spec.classes, loader=loader),
        hp_max=_hit_points(spec, die_sizes, modifiers["constitution"], changes),
        hit_dice=hit_dice_pool(spec.classes, die_sizes),
        ac=armor_class(
            mode,
            modifiers,
            body_armor=worn.body,
            body_armor_bonus=worn.body_bonus,
            shield_bonus=worn.shield_bonus,
        )
        + defense_ac_bonus(feats, wearing_armor=worn.body is not None),
        ac_calc_mode=mode,
    )


__all__ = [
    "AbilityScores",
    "BuildRefusedError",
    "CharacterBuildSpec",
    "CombatInstance",
    "DerivedSheet",
    "derive_multiclass_pact_slots",
    "derive_multiclass_slots",
    "derive_sheet",
    "derive_spell_slots",
    "make_build_spec",
]
