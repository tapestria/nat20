"""Build an ``ActivityResolutionContext`` from live combat state.

This is the bridge between the orchestrator's mutable ``_LiveCombat`` and the
pure activity resolvers. It reads the caster's real six ability scores,
level-derived proficiency bonus, spellcasting ability and ``@scale`` values,
folds in the passive attack/damage/save/check modifiers projected from active
effects and conditions, and hands the resolvers a single immutable context.

The resolvers never touch live combat state directly — everything they need
arrives on the context, which is what keeps them pure and testable.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from dnd5e_engine.activities.actor_stats import (
    ability_modifier_of,
    ability_scores_of,
    proficiency_bonus_of,
)
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.dice import roll_expr
from dnd5e_engine.events import Ability, CombatEvent
from dnd5e_engine.rules.conditions import active_condition_names
from dnd5e_engine.rules.dice import proficiency_bonus
from dnd5e_engine.types.combat import Combatant

if TYPE_CHECKING:
    from dnd5e_srd_data.schema.common import DamagePartBlock, PassiveEffect
    from dnd5e_srd_data.schema.spell import Spell

    from dnd5e_engine.activities.conjuration import (
        ConjurationCarrier,
        StatBlockMagnitudes,
        SummonRollData,
    )
    from dnd5e_engine.spatial import CoverDegree
    from dnd5e_engine.types.effects import ActiveEffect, EffectSource

_ABILITIES = ("str", "dex", "con", "int", "wis", "cha")


def _caster_mod(caster: Combatant) -> int:
    """The OLD uniform caster modifier, branching on entity type.

    Monster: ``attack_bonus`` (``monster_ai``). PC: ``max(0, attack_bonus-2)``
    (``intent_resolver._spellcasting_mod``).
    """
    # ``caster.attack_bonus`` is ``None`` when the host set none; ``or 0``
    # reproduces the old int-default behaviour exactly for that case.
    if caster.entity_type == "Monster":
        return caster.attack_bonus or 0
    return max(0, (caster.attack_bonus or 0) - 2)


def _casts_from_stat_block(caster: Combatant, spellcasting_ability: str | None) -> bool:
    """Whether ``caster`` is a foe or NPC casting with its stat block's own
    spellcasting ability, so its spell attack, save DC and ``@mod`` come from
    that block's scores and Proficiency Bonus. Only a stat block sets
    ``proficiency_bonus_override``."""
    return (
        bool(spellcasting_ability)
        and caster.entity_type != "Character"
        and caster.proficiency_bonus_override is not None
    )


def _save_dc(
    caster: Combatant,
    mod: int,
    *,
    caster_abilities: dict[str, int],
    caster_proficiency_bonus: int,
    spellcasting_ability: str | None,
) -> int:
    """SRD 5.2 §Spellcasting, Spell Save DC: ``8 + proficiency bonus + your
    spellcasting ability modifier`` — verified against
    ``raw_sources/foundry/packs/_source/content24/appendices/appendix-d-rule-
    references.yml`` (journal page 8DajfNll90eeKcmB, "Saving Throws").

    A Character caster with a resolved ``spellcasting_ability`` (the real
    class -> ability mapping, e.g. cleric -> wis) uses the honest formula
    against its real ability scores + proficiency bonus (both already
    computed for real above). A Monster caster with a resolved
    ``spellcasting_ability`` (hydrated from
    ``Monster.spellcasting_ability`` onto ``Combatant.spellcasting_ability``)
    uses the same honest formula against ITS OWN real ability score +
    proficiency bonus (``ability_modifier_of``/``proficiency_bonus_of``,
    not the uniform ``caster_abilities`` fake this builder projects for a
    mundane monster attack) — verified against the mage ("Intelligence as
    the spellcasting ability", int 17 -> mod +3, PB +3 -> DC 14) and the
    adult red dragon ("Charisma as the spellcasting ability", cha 23 ->
    mod +6, PB +6 -> DC 20) canonical stat blocks.

    Every other caster falls back to the OLD flat approximation byte-for-
    byte: Monster with no resolvable spellcasting ability (a template-less
    foe, or one with no cast-bearing actions) ``8 + attack_bonus``
    (``_monster_save_dc``); PC with no resolvable spellcasting ability
    (unknown class / a non-caster class / an NPC's ``use_item``) ``8 + 2 +
    mod`` (``pb`` hardcoded to ``2``). A Character's ``use_item`` takes
    ``_item_cast_magnitudes`` instead.
    """
    if _casts_from_stat_block(caster, spellcasting_ability):
        return (
            8
            + proficiency_bonus_of(caster)
            + ability_modifier_of(caster, cast("Ability", spellcasting_ability))
        )
    if caster.entity_type == "Monster":
        return 8 + (caster.attack_bonus or 0)
    if spellcasting_ability:
        ability_mod = (caster_abilities.get(spellcasting_ability, 10) - 10) // 2
        return 8 + caster_proficiency_bonus + ability_mod
    return 8 + 2 + mod


def _attack_bonus_override(caster: Combatant, spellcasting_ability: str | None) -> int | None:
    """The fixed to-hit a caster's attack rolls use, or ``None`` for "no
    override" (``attack.py::_attack_bonus`` then computes ability mod +
    proficiency itself).

    A Monster casting with a resolved ``spellcasting_ability`` (the stat-
    block spellcast path — every other monster path passes ``None``) rolls
    its spell attacks at ``proficiency bonus + spellcasting ability
    modifier``, mirroring ``_save_dc``'s honest branch: the adult red
    dragon's own Spellcasting entry reads "using Charisma as the
    spellcasting ability (spell save DC …, +12 to hit with spell attacks)"
    — PB +6, CHA 23 (+6) — while its Rend is +14. Every other caster keeps
    ``caster.attack_bonus`` byte-for-byte (a monster's weapon to-hit; C15's
    ``None`` for a PC whose host never set one).
    """
    if _casts_from_stat_block(caster, spellcasting_ability):
        return proficiency_bonus_of(caster) + ability_modifier_of(
            caster, cast("Ability", spellcasting_ability)
        )
    return caster.attack_bonus


def spell_attack_magnitudes(caster: Combatant, spellcasting_ability: str | None) -> tuple[int, int]:
    """``(spell attack bonus, spellcasting ability modifier)`` exactly as
    ``caster``'s own spell attack resolves through ``build_activity_context``,
    for an attack the engine builds itself (a construct's).

    The to-hit is ``_attack_bonus_override`` when it sets one (a Character's
    pinned ``attack_bonus``; a Monster's PB + its spellcasting modifier, or its
    ``attack_bonus`` without a spellcasting ability), else the Character's PB
    + the ability's modifier. Without a spellcasting ability the modifier is
    the legacy ``_caster_mod`` and a Character's to-hit is its PB + 0 — the
    fallbacks a classless caster's spell attack already gets.
    """
    ability = cast("Ability", spellcasting_ability) if spellcasting_ability else None
    modifier = ability_modifier_of(caster, ability) if ability else _caster_mod(caster)
    override = _attack_bonus_override(caster, spellcasting_ability)
    if override is not None:
        return override, modifier
    return proficiency_bonus(caster.character_level) + (modifier if ability else 0), modifier


def _item_cast_magnitudes(
    caster_abilities: Mapping[str, int],
    caster_proficiency_bonus: int,
    abilities: Sequence[str],
) -> tuple[int, int]:
    """``(spell save DC, spell attack bonus)`` for a spell cast from an item:
    the user's best spellcasting ability modifier (+0 with none) plus their
    Proficiency Bonus, before any bonus to the DC."""
    modifier = max(((caster_abilities.get(a, 10) - 10) // 2 for a in abilities), default=0)
    return 8 + caster_proficiency_bonus + modifier, caster_proficiency_bonus + modifier


def _spell_dc_bonus(
    caster: Combatant,
    passive_damage_modifiers: dict[str, dict[str, Any]],
    rng: random.Random,
) -> int:
    """Fold the Foundry ``system.bonuses.spell.dc`` active-effect bucket (a
    flat/dice bonus to the CASTER's own spell save DC — e.g. a Rod of the Pact
    Keeper) into the save-DC override. Folded by the orchestrator's
    ``_fold_active_effect_changes`` into ``passive_damage_modifiers[caster_id]
    ["passive_spell_dc_bonus"]`` as a signed numeric/dice string; rolled here
    (through the seeded rng, consistent with the sibling to-hit/damage sidecar
    rolls) and added on top of the real spellcasting-ability DC. Absent
    caster/bonus -> +0 (empty dict keeps the golden corpus identical).
    """
    entry = passive_damage_modifiers.get(caster.entity_id, {})
    bonus_expr = entry.get("passive_spell_dc_bonus")
    if isinstance(bonus_expr, str) and bonus_expr:
        return roll_expr(bonus_expr, rng)
    return 0


def _check_modifier_sidecar(
    check_modifiers: dict[str, dict[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    """Narrow the WIDE hydration ``check_modifiers[id]`` entry to the typed
    per-actor check sidecar ``activities/check.py`` consumes.

    The orchestrator entry carries the condition-derived adv/dis LISTS
    (``passive_check_adv`` / ``passive_check_dis``) alongside the F1d projection;
    only ``ability_mods`` (all six abilities), ``skills`` (each proficient skill,
    proficiency/Expertise already folded in), the resolved ``disadvantage``
    boolean and what gave it (``disadvantage_causes``) cross into the context.
    Absent (``None``) → empty, leaving the golden
    corpus identical (no actor projection ⇒ every check modifier is +0).
    """
    out: dict[str, dict[str, Any]] = {}
    for entity_id, entry in (check_modifiers or {}).items():
        ability_mods = entry.get("ability_mods")
        skills = entry.get("skills")
        out[entity_id] = {
            "ability_mods": (
                {a: int(v) for a, v in ability_mods.items()}
                if isinstance(ability_mods, dict)
                else {}
            ),
            "skills": ({s: int(v) for s, v in skills.items()} if isinstance(skills, dict) else {}),
            "disadvantage": bool(entry.get("disadvantage", False)),
            "disadvantage_causes": list(entry.get("disadvantage_causes", ())),
        }
    return out


def build_activity_context(
    caster: Combatant,
    targets: list[Combatant],
    *,
    rng: random.Random,
    event_emitter: Callable[[CombatEvent], None],
    slot_level: int | None,
    base_spell_level: int | None,
    spellcasting_ability: str | None,
    concentration: bool,
    source_passive_effects: list[PassiveEffect],
    spell_book: dict[str, Spell],
    passive_damage_modifiers: dict[str, dict[str, list[str]]],
    save_modifiers: dict[str, dict[str, Any]],
    check_modifiers: dict[str, dict[str, Any]] | None = None,
    target_cover: dict[str, CoverDegree] | None = None,
    target_distance_ft: dict[str, int] | None = None,
    attacker_grappler_id: str | None = None,
    d20_test_penalty: dict[str, int] | None = None,
    scale_values: dict[str, int | str] | None = None,
    class_levels: dict[str, int] | None = None,
    cast_level_override: int | None = None,
    activities_state_own_dc: bool = False,
    active_effects: Sequence[ActiveEffect] = (),
    sneak_attack_spent: dict[str, bool] | None = None,
    sneak_attack_ally_adjacent: dict[str, bool] | None = None,
    savage_attacker_spent: dict[str, bool] | None = None,
    target_unseen: dict[str, bool] | None = None,
    attacker_unseen_by: dict[str, bool] | None = None,
    suppress_positive_ability_damage_mod: bool = False,
    use_versatile_damage: bool = False,
    target_dodging: dict[str, bool] | None = None,
    attacker_invisibility_pierced_by: dict[str, bool] | None = None,
    target_invisibility_pierced: dict[str, bool] | None = None,
    attacker_fear_source_in_sight: bool = True,
    target_help_advantage: dict[str, bool] | None = None,
    is_proficient_attack: bool = True,
    target_beyond_normal_range: dict[str, bool] | None = None,
    attacker_ranged_in_melee: bool = False,
    attacker_vex_advantage: dict[str, bool] | None = None,
    attacker_sapped: bool = False,
    cleave_available: bool = False,
    cleave_candidate: Combatant | None = None,
    legendary_resistance_armed: dict[str, int] | None = None,
    legendary_resistances_remaining_by_entity: dict[str, int] | None = None,
    pack_tactics_ally_adjacent: dict[str, bool] | None = None,
    target_grappled_by_attacker: dict[str, bool] | None = None,
    attacker_in_sunlight: bool = False,
    undead_fortitude_holds: dict[str, bool] | None = None,
    scaling_value: int | None = None,
    martial_arts: bool = False,
    potent_cantrip: bool = False,
    granted_die: str | None = None,
    conjuration: ConjurationCarrier | None = None,
    weapon_enchantment_to_hit: int = 0,
    stat_block_magnitudes: StatBlockMagnitudes | None = None,
    is_opportunity_attack: bool = False,
    knock_out: bool = False,
    knock_out_exempt_ids: frozenset[str] = frozenset(),
    damage_type_choices: Mapping[str, str] | None = None,
    healing_minimums: Mapping[str, int] | None = None,
    item_user_abilities: Sequence[str] | None = None,
    effect_source: EffectSource | None = None,
    item_spell_modifier: int | None = None,
    item_uses_remaining: int | None = None,
    activity_source_id: str | None = None,
    summon_roll_data: SummonRollData | None = None,
    on_hit_extra_damage: dict[str, tuple[DamagePartBlock, ...]] | None = None,
) -> ActivityResolutionContext:
    """Adapt the caster + the pre-computed hydration sidecars into the typed
    ``ActivityResolutionContext`` the new resolver consumes.

    Caster magnitudes follow the approximations in the module docstring.
    ``passive_damage_modifiers`` and ``save_modifiers`` are the two dicts the
    orchestrator's ``_build_hydration_payload`` already produces — passed IN so this
    builder stays pure (no orchestrator import, no I/O, no double-compute). The wide
    per-target ``save_modifiers[id]`` entry is reshaped into the four typed save-sidecar
    fields; absent fields default empty, leaving the golden corpus identical.

    ``scale_values`` / ``class_levels`` are the PRE-RESOLVED ``@scale.*`` /
    ``@classes.<class>.levels`` carriers. They are resolved by the orchestrator /
    build-party seam (loader access there — ``activities/scale.build_scale_values``)
    and passed IN as plain data; this pure builder never touches a loader. Absent
    (``None``) → empty, leaving the golden corpus identical.

    ``target_cover`` is the PRE-RESOLVED per-target SRD 5.2 §Cover degree
    (``"none"``/``"half"``/``"three_quarters"``/``"total"``), computed by the
    orchestrator (``_target_cover_map``, spatial-seam access there) from the
    caster's and each target's cell via ``topology.cover_between``. This
    pure builder never touches the spatial seam; absent (``None``) → empty,
    leaving the golden corpus identical (no cover geometry ⇒ no bonus).

    ``activities_state_own_dc`` marks a context whose activities are a
    feature's or an item's own. The caster's spell save DC (``_save_dc``:
    ``8 + PB + spellcasting-ability mod``, class→ability from canonical class
    data, with the documented flat fallback for unknown / non-caster classes
    and item casts) is a spell's DC: on a spell's own resolution it is the
    blanket ``save_dc_override``. A feature or item save activity states its own
    DC instead, as an ability calculation (Stunning Strike; SRD 5.2 Acid: "DC 8
    plus your Dexterity modifier and Proficiency Bonus") or a flat formula (SRD
    5.2 Pipes of Haunting: "DC 15 Wisdom saving throw"), so there the override
    is omitted and the save resolver reads ``save.dc``. The caster's spell DC
    still rides on ``spell_save_dc`` for an item's ``cast`` activity, whose
    delegated spell rolls against it absent a challenge override.

    ``is_proficient_attack`` (C15) passes straight through to
    ``ActivityResolutionContext`` — the orchestrator computes it (real
    weapon-proficiency gate for the PC weapon-attack path via
    ``_is_proficient_with_weapon``; every other call site defaults it to
    ``True``, reproducing the pre-C15 hardcode for casts, features, and
    monster/reaction attacks). This pure builder never touches the loader or
    the caster's proficiency list itself.

    ``item_user_abilities`` marks a Character's item use: every spellcasting
    ability the user has (empty for none). SRD 5.2 Spells Cast from Items: "If
    the user has more than one spellcasting ability, the user chooses which one
    to use with the item. If the user doesn't have a spellcasting ability, their
    spellcasting ability modifier is +0 for the item, and the user's Proficiency
    Bonus applies." The intent carries no choice, so the user takes the ability
    with the highest modifier. A spell the item casts without a fixed challenge
    then rolls against ``8 + PB + that modifier`` and attacks at ``PB + that
    modifier`` (``_item_cast_magnitudes``); the host's ``attack_bonus`` pin,
    a weapon to-hit, reaches neither. ``None`` (the default) keeps every other
    path, a monster's or an NPC's item use included, as it was.

    ``item_spell_modifier`` is any item user's spellcasting ability modifier
    (+0 with none), which a spell the item casts adds where its formulas read
    one (Cure Wounds' healing). ``None`` on every path but an item use.

    ``item_uses_remaining`` is what ``@item.uses.value`` resolves to: the uses
    the item has left before this use's own charge is deducted
    (``activities/formula.py``). ``None`` (the default) keeps the token
    unhandled, as for a spell cast with a slot.

    ``cast_level_override`` passes straight through to
    ``ActivityResolutionContext`` — a ``use_item`` charges_to_spend
    upcast's forced delegated-cast level (orchestrator-computed off the
    charge gate's own cost accounting). ``None`` (the default) leaves
    ``resolve_cast`` (``activities/cast.py``) to fall back to the wrapper
    activity's own/base spell level, unchanged from before this field
    existed.
    """
    mod = _caster_mod(caster)
    if stat_block_magnitudes is not None:
        # A transformed creature rolls with its stat block's own numbers:
        # the entity-type branches below, and the fixed to-hit / save
        # DC overrides they imply, do not apply.
        caster_abilities = dict(stat_block_magnitudes.ability_scores)
        caster_proficiency_bonus = stat_block_magnitudes.proficiency_bonus
    elif caster.entity_type == "Character" or _casts_from_stat_block(caster, spellcasting_ability):
        # PCs carry real six-ability scores + character_level, and a stat
        # block's caster its template's, so the `@mod`/`@prof`/
        # `@abilities.<ab>.mod` tokens resolve to honest values.
        caster_abilities = ability_scores_of(caster)
        caster_proficiency_bonus = proficiency_bonus_of(caster)
    else:
        # A foe or NPC with no stat block has no per-ability sheet here: keep
        # the uniform fake (10 + 2*mod across all six abilities, PB 2) so the
        # dynamic governing-ability resolution in attack.py reproduces the old
        # uniform @mod for any ability it picks.
        caster_abilities = {ability: 10 + 2 * mod for ability in _ABILITIES}
        caster_proficiency_bonus = 2

    # Hydration's ``save_modifiers[id]`` is a WIDE dict: a ``saves`` sub-dict
    # ({ability:int}) plus the per-target sidecar keys (passive_save_bonus dice
    # string, passive_save_adv / _dis / _auto_fail UPPER-case ability lists).
    # Project EACH into its typed context field so the typed save path consumes
    # the full sidecar.
    passive_save_modifiers: dict[str, dict[str, int]] = {}
    passive_save_bonus: dict[str, str] = {}
    # Per-attacker to-hit bonus for any attack (an untagged
    # ``attack.roll.bonus`` change). The orchestrator
    # projection lands it on ``passive_damage_modifiers[id]["passive_to_hit_bonus"]``
    # (a signed dice string); lift it into its own typed sidecar so attack.py can
    # roll it without reaching into the resistance-shaped damage dict.
    passive_attack_bonus: dict[str, str] = {}
    # Per-attacker damage bonus for any attack hit (an untagged ``damage.bonus``
    # change), the damage analogue of ``passive_attack_bonus``. The orchestrator
    # fold lands it on ``passive_damage_modifiers[id]["passive_damage_bonus"]``.
    passive_damage_bonus: dict[str, str] = {}
    # Per-attacker WEAPON-ONLY to-hit bonus (a +N weapon / weapon-tagged
    # ``attack.roll.bonus`` change). The orchestrator fold lands it on
    # ``passive_damage_modifiers[id]["passive_weapon_to_hit_bonus"]`` (a
    # signed dice string, action-type-tagged so it does not leak into spell
    # attacks); lift it into its own typed sidecar so attack.py can add it to
    # any weapon swing, symmetric with ``passive_weapon_damage_bonus``.
    passive_weapon_attack_bonus: dict[str, str] = {}
    # Per-attacker to-hit bonuses for ONE attack category (Foundry
    # ``system.bonuses.{mwak,rwak,msak,rsak}.attack``), the to-hit siblings of
    # the four category damage bonuses below; Bless and Bane fill all four.
    # ``attack.py`` reads the one of the attack it rolls.
    passive_melee_attack_bonus: dict[str, str] = {}
    passive_ranged_attack_bonus: dict[str, str] = {}
    passive_melee_spell_attack_bonus: dict[str, str] = {}
    passive_ranged_spell_attack_bonus: dict[str, str] = {}
    # Per-attacker MELEE-WEAPON damage bonus (Rage +2). The orchestrator fold
    # lands it on ``passive_damage_modifiers[id]["passive_melee_damage_bonus"]``
    # (a signed numeric/dice string); lift it into its own typed sidecar so
    # attack.py adds it to a melee weapon swing only.
    passive_melee_damage_bonus: dict[str, str] = {}
    # Per-attacker WEAPON-ONLY damage bonus (a +N weapon / weapon-tagged
    # ``damage.bonus`` change). The orchestrator fold lands it on
    # ``passive_damage_modifiers[id]["passive_weapon_damage_bonus"]`` (a
    # signed numeric/dice string, action-type-tagged so it does not leak into
    # spell attacks); lift it into its own typed sidecar so attack.py can add
    # it to any weapon swing (melee or ranged), symmetric with
    # ``passive_melee_damage_bonus``.
    passive_weapon_damage_bonus: dict[str, str] = {}
    # Foundry ``system.bonuses.rwak.damage`` (a ranged-weapon-attack damage
    # bonus — the ranged analog of Rage's melee-only ``mwak`` bonus) /
    # ``system.bonuses.{msak,rsak}.damage`` (melee / ranged SPELL-attack
    # damage bonuses). Symmetric with ``passive_melee_damage_bonus`` above;
    # consumed in ``attack.py`` gated on the swing's own melee/ranged +
    # weapon/spell shape.
    passive_ranged_damage_bonus: dict[str, str] = {}
    passive_melee_spell_damage_bonus: dict[str, str] = {}
    passive_ranged_spell_damage_bonus: dict[str, str] = {}
    for entity_id, dmg_entry in passive_damage_modifiers.items():
        # ``passive_damage_modifiers`` is a WIDE dict: resistance/immunity/
        # vulnerability lists PLUS the signed-dice ``passive_to_hit_bonus`` STRING
        # the orchestrator projection wedges in.
        to_hit: object = dmg_entry.get("passive_to_hit_bonus")
        if isinstance(to_hit, str) and to_hit:
            passive_attack_bonus[entity_id] = to_hit
        any_attack_dmg: object = dmg_entry.get("passive_damage_bonus")
        if isinstance(any_attack_dmg, str) and any_attack_dmg:
            passive_damage_bonus[entity_id] = any_attack_dmg
        weapon_to_hit: object = dmg_entry.get("passive_weapon_to_hit_bonus")
        if isinstance(weapon_to_hit, str) and weapon_to_hit:
            passive_weapon_attack_bonus[entity_id] = weapon_to_hit
        for to_hit_key, to_hit_dest in (
            ("passive_melee_to_hit_bonus", passive_melee_attack_bonus),
            ("passive_ranged_to_hit_bonus", passive_ranged_attack_bonus),
            ("passive_melee_spell_to_hit_bonus", passive_melee_spell_attack_bonus),
            ("passive_ranged_spell_to_hit_bonus", passive_ranged_spell_attack_bonus),
        ):
            category_to_hit: object = dmg_entry.get(to_hit_key)
            if isinstance(category_to_hit, str) and category_to_hit:
                to_hit_dest[entity_id] = category_to_hit
        melee_dmg: object = dmg_entry.get("passive_melee_damage_bonus")
        if isinstance(melee_dmg, str) and melee_dmg:
            passive_melee_damage_bonus[entity_id] = melee_dmg
        weapon_dmg: object = dmg_entry.get("passive_weapon_damage_bonus")
        if isinstance(weapon_dmg, str) and weapon_dmg:
            passive_weapon_damage_bonus[entity_id] = weapon_dmg
        ranged_dmg: object = dmg_entry.get("passive_ranged_damage_bonus")
        if isinstance(ranged_dmg, str) and ranged_dmg:
            passive_ranged_damage_bonus[entity_id] = ranged_dmg
        melee_spell_dmg: object = dmg_entry.get("passive_melee_spell_damage_bonus")
        if isinstance(melee_spell_dmg, str) and melee_spell_dmg:
            passive_melee_spell_damage_bonus[entity_id] = melee_spell_dmg
        ranged_spell_dmg: object = dmg_entry.get("passive_ranged_spell_damage_bonus")
        if isinstance(ranged_spell_dmg, str) and ranged_spell_dmg:
            passive_ranged_spell_damage_bonus[entity_id] = ranged_spell_dmg
    passive_save_adv: dict[str, list[str]] = {}
    passive_save_dis: dict[str, list[str]] = {}
    passive_save_auto_fail: dict[str, list[str]] = {}
    save_adv_against: dict[str, list[str]] = {}
    save_mode_causes: dict[str, dict[str, list[str]]] = {}
    # Per-target flat AC bonus (Shield's +5). The orchestrator fold lands it on
    # ``save_modifiers[id]["passive_ac_bonus"]`` as a signed numeric/dice
    # STRING (mirroring the other passive_* sidecar keys on this same wide
    # dict); resolve it to a concrete int here via the same seeded ``roll_expr``
    # every other sidecar bonus uses (a plain literal like Shield's "5" draws
    # no dice, so this never perturbs the seed stream for the one reaction
    # that needs it).
    passive_ac_bonus: dict[str, int] = {}
    for entity_id, entry in save_modifiers.items():
        saves = entry.get("saves")
        if isinstance(saves, dict):
            passive_save_modifiers[entity_id] = {a: int(v) for a, v in saves.items()}
        bonus = entry.get("passive_save_bonus")
        if isinstance(bonus, str) and bonus:
            passive_save_bonus[entity_id] = bonus
        ac_bonus = entry.get("passive_ac_bonus")
        if isinstance(ac_bonus, str) and ac_bonus:
            passive_ac_bonus[entity_id] = roll_expr(ac_bonus, rng)
        for src_key, dest in (
            ("passive_save_adv", passive_save_adv),
            ("passive_save_dis", passive_save_dis),
            ("passive_save_auto_fail", passive_save_auto_fail),
            ("save_adv_against", save_adv_against),
        ):
            codes = entry.get(src_key)
            if isinstance(codes, list) and codes:
                dest[entity_id] = [str(c) for c in codes]
        if causes := entry.get("save_mode_causes"):
            save_mode_causes[entity_id] = causes

    item_cast = (
        _item_cast_magnitudes(caster_abilities, caster_proficiency_bonus, item_user_abilities)
        if item_user_abilities is not None and stat_block_magnitudes is None
        else None
    )
    spell_save_dc: int | None = None
    spell_save_dc_bonus = 0
    if stat_block_magnitudes is None:
        base_dc = (
            item_cast[0]
            if item_cast is not None
            else _save_dc(
                caster,
                mod,
                caster_abilities=caster_abilities,
                caster_proficiency_bonus=caster_proficiency_bonus,
                spellcasting_ability=spellcasting_ability,
            )
        )
        spell_save_dc_bonus = _spell_dc_bonus(caster, passive_damage_modifiers, rng)
        spell_save_dc = base_dc + spell_save_dc_bonus

    return ActivityResolutionContext(
        rng=rng,
        caster=caster,
        targets=targets,
        event_emitter=event_emitter,
        caster_abilities=caster_abilities,
        caster_proficiency_bonus=caster_proficiency_bonus,
        caster_level=caster.character_level,
        spellcasting_ability=spellcasting_ability,
        is_proficient_attack=is_proficient_attack,
        target_beyond_normal_range=target_beyond_normal_range or {},
        attacker_ranged_in_melee=attacker_ranged_in_melee,
        concentration=concentration,
        slot_level=slot_level,
        base_spell_level=base_spell_level,
        save_dc_override=None if activities_state_own_dc else spell_save_dc,
        spell_save_dc=spell_save_dc,
        spell_save_dc_bonus=spell_save_dc_bonus,
        spell_attack_bonus=item_cast[1] if item_cast is not None else None,
        item_spell_modifier=item_spell_modifier,
        item_uses_remaining=item_uses_remaining,
        # C15: ``None`` here (host never set ``PartyMemberSpec.attack_bonus``)
        # correctly falls through in ``attack.py::_attack_bonus`` to the real
        # governing-ability-mod + proficiency-bonus computation instead of a
        # pinned 0 override — no change needed at that call site, it already
        # treated ``None`` as "no override". A Monster's stat-block spell
        # attack uses PB + its spellcasting modifier instead. Under a
        # stat-block carrier, a summon's flat to-hit is its summoner's spell
        # attack (C21); a transform's ``None`` computes the form's own.
        attack_bonus_override=(
            stat_block_magnitudes.attack_bonus
            if stat_block_magnitudes is not None
            else _attack_bonus_override(caster, spellcasting_ability)
        ),
        passive_damage_modifiers=passive_damage_modifiers,
        passive_save_modifiers=passive_save_modifiers,
        passive_save_bonus=passive_save_bonus,
        passive_attack_bonus=passive_attack_bonus,
        passive_damage_bonus=passive_damage_bonus,
        passive_weapon_attack_bonus=passive_weapon_attack_bonus,
        passive_melee_attack_bonus=passive_melee_attack_bonus,
        passive_ranged_attack_bonus=passive_ranged_attack_bonus,
        passive_melee_spell_attack_bonus=passive_melee_spell_attack_bonus,
        passive_ranged_spell_attack_bonus=passive_ranged_spell_attack_bonus,
        passive_melee_damage_bonus=passive_melee_damage_bonus,
        passive_weapon_damage_bonus=passive_weapon_damage_bonus,
        passive_ranged_damage_bonus=passive_ranged_damage_bonus,
        passive_melee_spell_damage_bonus=passive_melee_spell_damage_bonus,
        passive_ranged_spell_damage_bonus=passive_ranged_spell_damage_bonus,
        passive_save_adv=passive_save_adv,
        passive_save_dis=passive_save_dis,
        passive_save_auto_fail=passive_save_auto_fail,
        save_adv_against=save_adv_against,
        save_mode_causes=save_mode_causes,
        passive_ac_bonus=passive_ac_bonus,
        target_cover=target_cover or {},
        # C16b — SRD 5.2 "Unseen Attackers and Targets": the two PRE-RESOLVED
        # per-target visibility maps, computed by the orchestrator
        # (``_target_visibility_maps``, spatial-seam access there). This pure
        # builder never touches the spatial seam; absent (``None``) → empty,
        # leaving the golden corpus identical (no lighting ⇒ everyone seen).
        target_unseen=target_unseen or {},
        attacker_unseen_by=attacker_unseen_by or {},
        target_distance_ft=target_distance_ft or {},
        # SRD 5.2 §Actions in Combat — Dodge: PRE-RESOLVED
        # per-target dodge-benefit flag, computed by the orchestrator
        # (``_dodge_benefit_active``). Absent (``None``) → empty, leaving
        # the golden corpus identical (no dodge geometry).
        target_dodging=target_dodging or {},
        # C16b — SRD 5.2 Invisible "can somehow see you" carve-out: the two
        # PRE-RESOLVED per-target piercing maps, computed by the orchestrator
        # (``_invisibility_pierced_maps``, spatial-seam access there). Absent
        # (``None``) → empty, leaving the golden corpus identical (no vision
        # model ⇒ nobody pierces).
        attacker_invisibility_pierced_by=attacker_invisibility_pierced_by or {},
        target_invisibility_pierced=target_invisibility_pierced or {},
        # C16b — SRD 5.2 Frightened line-of-sight gate: PRE-RESOLVED
        # attacker-own-perception flag, computed by the orchestrator
        # (``_fear_source_in_sight``). Default ``True`` leaves the golden
        # corpus identical (no vision model ⇒ the penalty always stays).
        attacker_fear_source_in_sight=attacker_fear_source_in_sight,
        # SRD 5.2 §Actions in Combat — Help: PRE-RESOLVED
        # per-target ally-of-attacker Help-grant flag, computed by the
        # orchestrator (``_target_help_advantage_map``). Absent (``None``) ->
        # empty, leaving the golden corpus identical (no Help geometry).
        target_help_advantage=target_help_advantage or {},
        attacker_grappler_id=attacker_grappler_id,
        d20_test_penalty=d20_test_penalty or {},
        # SRD §Advantage / §Sneak Attack — the caster's own active effects
        # (attacker-side ``flags.advantage.attack`` / ``flags.disadvantage.attack``
        # read by ``attack.py``) plus the two Sneak Attack sidecars. The
        # orchestrator projects these from live state; empty defaults keep the
        # golden corpus identical (no advantage producer, no rider).
        active_effects=active_effects,
        # F2b — condition-derived advantage sidecars (SRD §Advantage and
        # Disadvantage). Projected straight off the live ``Combatant.conditions``
        # so the pure resolver never touches combat state; no conditions ⇒ empty
        # ⇒ ``normal``, byte-identical to the pre-F2b seeded stream.
        attacker_conditions=active_condition_names(caster.conditions),
        target_conditions={t.entity_id: active_condition_names(t.conditions) for t in targets},
        sneak_attack_spent=sneak_attack_spent or {},
        sneak_attack_ally_adjacent=sneak_attack_ally_adjacent or {},
        # SRD 5.2 Savage Attacker: the per-turn use, projected by
        # ``orchestrator.py`` and written back by ``attack.py``.
        savage_attacker_spent=savage_attacker_spent or {},
        check_modifiers=_check_modifier_sidecar(check_modifiers),
        source_passive_effects=source_passive_effects,
        effect_source=effect_source,
        activity_source_id=activity_source_id,
        summon_roll_data=summon_roll_data,
        on_hit_extra_damage=on_hit_extra_damage or {},
        spell_book=spell_book,
        scale_values=scale_values or {},
        class_levels=class_levels or {},
        cast_level_override=cast_level_override,
        damage_type_choices=dict(damage_type_choices or {}),
        healing_minimums=dict(healing_minimums or {}),
        suppress_positive_ability_damage_mod=suppress_positive_ability_damage_mod,
        use_versatile_damage=use_versatile_damage,
        # SRD 5.2 §Weapon Mastery — Vex / Sap: PRE-RESOLVED
        # per-target vex-grant / per-attacker sap-mark flags, computed by
        # the orchestrator (``live.vex_grants`` / ``live.sap_marks``).
        # Absent (``None``) -> empty / False, leaving the golden corpus
        # identical (no mastery geometry).
        attacker_vex_advantage=attacker_vex_advantage or {},
        attacker_sapped=attacker_sapped,
        # SRD 5.2 §Weapon Mastery — Cleave: PRE-RESOLVED gate +
        # deterministic second target, computed by
        # the orchestrator. Defaults (False / None) -> no chain, keeping the
        # golden corpus identical.
        cleave_available=cleave_available,
        cleave_candidate=cleave_candidate,
        # C18 §Monster action economy — Legendary Resistance:
        # PRE-RESOLVED per-entity armed-declaration + remaining-pool sidecars,
        # projected by the orchestrator (``_build_hydration_payload``) as
        # disposable COPIES ``activities/save_primitive.roll_save`` mutates in
        # place on a conversion. Absent (``None``) -> empty, leaving the
        # golden corpus identical (no armed declaration ⇒ every save resolves
        # exactly as before this feature).
        legendary_resistance_armed=legendary_resistance_armed or {},
        legendary_resistances_remaining_by_entity=legendary_resistances_remaining_by_entity or {},
        # C18 §Monster action economy — Pack Tactics / Sunlight Sensitivity:
        # PRE-RESOLVED per-target ally-adjacency map / scene-wide
        # sunlight flag, projected by the orchestrator (``_pack_tactics_map``
        # / ``live.scene_sunlight``). Defaults ({} / False) leave the golden
        # corpus identical (no adjacency data, no sunlit scene).
        pack_tactics_ally_adjacent=pack_tactics_ally_adjacent or {},
        # SRD 5.2 Grappler: PRE-RESOLVED per-target "Grappled by the
        # attacker" map (``_grappled_by_map``). Absent (``None``) -> empty.
        target_grappled_by_attacker=target_grappled_by_attacker or {},
        attacker_in_sunlight=attacker_in_sunlight,
        # C18 §Monster action economy — Undead Fortitude's
        # live write-back handshake (see ``ActivityResolutionContext.
        # undead_fortitude_holds`` docstring). Unlike every sidecar above,
        # this one is a genuine SHARED reference, not a disposable copy:
        # the orchestrator passes its own ``_LiveCombat.undead_fortitude_
        # holds`` dict object so a mutation the pure resolver makes is
        # visible back on ``live`` without any event round-trip. ``or {}``
        # would silently break that sharing the moment the dict is empty
        # (the common case, since nothing has triggered yet when the
        # context is built) — an EMPTY dict is falsy, so ``or`` would swap
        # in a brand-new, disconnected ``{}``. The explicit ``is not None``
        # check preserves identity instead.
        undead_fortitude_holds=(
            undead_fortitude_holds if undead_fortitude_holds is not None else {}
        ),
        scaling_value=scaling_value,
        martial_arts=martial_arts,
        potent_cantrip=potent_cantrip,
        granted_die=granted_die,
        conjuration=conjuration,
        weapon_enchantment_to_hit=weapon_enchantment_to_hit,
        stat_block_magnitudes=stat_block_magnitudes,
        is_opportunity_attack=is_opportunity_attack,
        knock_out=knock_out,
        knock_out_exempt_ids=knock_out_exempt_ids,
    )
