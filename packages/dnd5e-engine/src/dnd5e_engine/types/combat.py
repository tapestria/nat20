"""Combat participant types — ``Combatant`` and ``BehaviorProfile``.

Host-agnostic value types: stdlib + pydantic + the engine's own
``ActiveCondition``, plus the dataset schema import
``dnd5e_srd_data.schema.monster.MonsterTraitMechanic``. ``Combatant`` is the
engine's per-creature runtime combat state; hosts read it through
``dnd5e_engine.views.LiveCombatView``.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dc_field
from enum import StrEnum
from typing import Any, Literal

from dnd5e_srd_data.schema.monster import MonsterTraitMechanic
from pydantic import BaseModel, Field, model_validator

from dnd5e_engine.activities.passive_stats import CombatantMovementModes, CombatantSenses
from dnd5e_engine.types.conditions import ActiveCondition

# SRD 5.2 Fighting Style feats (``feats24/fighting-style-feats``): the four the
# SRD ships. Dueling and the other 2024 styles are not SRD 5.2 content.
FightingStyle = Literal["archery", "defense", "great-weapon-fighting", "two-weapon-fighting"]

# SRD 5.2 spellcasting abilities: every class's, and Magic Initiate's
# ("Intelligence, Wisdom, or Charisma is your spellcasting ability for this
# feat's spells"), is one of these.
SpellcastingAbility = Literal["int", "wis", "cha"]

# The body armor a creature wears (SRD 5.2 armor categories); a Shield is
# tracked on its own.
WornArmor = Literal["light", "medium", "heavy"]


class BehaviorProfile(StrEnum):
    """Monster AI posture consumed by the orchestrator's flee heuristic."""

    AGGRESSIVE = "AGGRESSIVE"
    RANGED = "RANGED"
    DEFENSIVE = "DEFENSIVE"


@dataclass
class MonsterActionUses:
    """Per-action limited-use state for one monster (combat-scoped).

    ``recharge_spent`` tracks a SRD 5.2 "Recharge X–Y" action that has been
    used and not yet rolled back in (``_roll_recharges`` in orchestrator.py).
    ``uses_remaining`` tracks a "N/Day"-style limited-use activity, keyed
    ``f"{action.slug}:{activity.id}"`` so two activities sharing one action
    entry (rare, but the schema allows it) track independently.
    """

    recharge_spent: bool = False
    uses_remaining: dict[str, int] = dc_field(default_factory=dict)


class Combatant(BaseModel):
    entity_id: str
    entity_type: str  # "Character" | "Monster" | "NPC"
    name: str
    initiative: int
    hp_current: int
    # SRD §Temporary Hit Points; canonical hydration surface for the temphp evaluator
    temp_hp: int = 0
    # False once the creature is dead: a monster dropped to 0 Hit Points, a
    # character killed outright or by a third failed death save. A dying
    # character (0 Hit Points, rolling death saves) is still alive.
    # ``LiveCombatView.dead_ids`` is the set of combatants for which this is
    # False.
    is_alive: bool = True
    conditions: list[ActiveCondition] = Field(default_factory=list)
    # Extended combat stats (populated at combat start)
    hp_max: int = 0
    ac: int = 10
    # C15 (2026-09-02) — widened to ``int | None`` (was ``int = 0``). ``None``
    # means the host never explicitly set ``PartyMemberSpec.attack_bonus``;
    # ``activities/build_context.py``'s ``attack_bonus_override`` threads this
    # verbatim into ``ActivityResolutionContext``, and ``activities/attack.py``
    # already treats ``None`` as "no override" — so an unset PC now correctly
    # falls through to the real governing-ability-mod + proficiency-bonus
    # computation (SRD §Weapon Proficiency gate) instead of being silently
    # pinned to a 0 to-hit bonus. A foe's unset one takes each attack's to-hit
    # from its stat block (``orchestrator._own_attack_magnitudes_of``). A
    # host-supplied value is used verbatim. Every direct arithmetic reader
    # (``build_context._caster_mod`` / ``_save_dc``, the two opportunity-
    # attack fire sites in ``orchestrator.py``) guards with ``or 0``.
    attack_bonus: int | None = None
    damage_dice: str = "1d4"  # "XdY+Z" format
    damage_type: str = "bludgeoning"
    behavior_profile: str = "AGGRESSIVE"  # BehaviorProfile value
    strength: int = 10
    dexterity: int = 10
    constitution: int = 10
    intelligence: int = 10
    wisdom: int = 10
    charisma: int = 10
    # F1 (2026-08-26): proficiency projection. Defaults keep every pre-F1
    # fixture byte-identical: no proficiencies → ability modifier only.
    proficiency_bonus_override: int | None = None  # monsters: template PB by CR
    save_proficiencies: list[str] = Field(default_factory=list)  # Ability codes
    skill_proficiencies: list[str] = Field(default_factory=list)  # skill slugs
    skill_expertise: list[str] = Field(default_factory=list)
    # SRD 5.2 §Weapon Proficiency: "Anyone can
    # wield a weapon, but you must have proficiency with it to add your
    # Proficiency Bonus to an attack roll you make with it" (Proficiency
    # Bonus is OMITTED, never subtracted, when unproficient). ``None`` means
    # the host never set ``PartyMemberSpec.weapon_proficiencies`` — "assume
    # proficient", reproducing every pre-C15 fixture byte-identically. An
    # explicit list (possibly empty — "proficient in nothing") switches on
    # real enforcement: proficient iff the weapon's ``weapon_category`` or
    # ``slug`` appears in the list. Monsters never carry this field
    # explicitly, so it stays ``None`` -> always proficient, matching the SRD
    # "a monster is proficient with any weapon in its stat block" rule.
    weapon_proficiencies: list[str] | None = None  # categories + slugs; None = unset sentinel
    # SRD 5.2 Weapon Mastery: the weapon categories and slugs whose mastery
    # property this creature can use (``PartyMemberSpec.weapon_masteries``, or
    # what its classes allow). ``None``: any weapon, for a character with no
    # known class. Only a character can use one, so it says nothing for others.
    weapon_masteries: list[str] | None = None
    death_saves: dict[str, Any] = Field(default_factory=dict)  # serialized DeathSaveState
    # SRD §Creatures — creature_type (e.g. "humanoid", "undead", "construct",
    # "elf"). Drives type-gated spell semantics (Hold Person targets only
    # humanoids; Sleep autopasses undead/elves; etc.). Populated from
    # the stat block's creature type for monsters; PCs default to
    # ``None`` until the character-sheet projection lands. Read by the
    # condition-predicate evaluator via ``target.creature_type``.
    creature_type: str | None = None
    # SRD §Damage Resistance / §Damage Immunity — per-creature lists of damage
    # type slugs (lower-case SRD 5.1 types: acid, bludgeoning, cold, fire, force,
    # lightning, necrotic, piercing, poison, psychic, radiant, slashing, thunder).
    # Hydrated from the stat block's damage resistances and immunities
    # and projected into the orchestrator's
    # ``passive_damage_modifiers`` sidecar so the damage handler can apply
    # halving / zeroing without relying solely on the SRD-condition projection
    # (Petrified). PCs default to empty until the character-sheet projection
    # lands.
    damage_resistances: list[str] = Field(default_factory=list)
    damage_immunities: list[str] = Field(default_factory=list)
    # SRD §Damage Vulnerability — per-creature type list ("applying twice the
    # normal damage"). Unlike resistances/immunities this has NO
    # condition-derived source; it is hydrated from the monster template
    # (skeleton → ``["bludgeoning"]``) or a PC spec and folded into the
    # orchestrator's ``passive_damage_modifiers[...]["vulnerabilities"]`` sidecar
    # by ``_project_target_modifiers``. Empty by default.
    damage_vulnerabilities: list[str] = Field(default_factory=list)
    # SRD §Condition Immunity — condition slugs this creature can't suffer
    # (Nature's Ward → ``"poisoned"``). Projected from PC always-on feature
    # ``system.traits.ci.value`` changes via ``build_party_member`` →
    # ``PartyMemberSpec.condition_immunities`` and copied here at start_combat;
    # a foe takes its spec's list, else its template's. The condition-
    # application path (``activities/effects.py::apply_activity_effects``)
    # suppresses a ``ConditionApplied`` whose condition is in this list.
    # Empty by default. NOTE: distinct from the dead, host-supplied
    # legacy dispatch surface's ``condition_immunities`` (removed in 0.5.0).
    condition_immunities: list[str] = Field(default_factory=list)
    # SRD §Senses — special senses in feet (darkvision/blindsight/tremorsense/
    # truesight). Projected from PC species + always-on feature passive_effects
    # via ``build_party_member`` → ``PartyMemberSpec.senses`` and copied here at
    # start_combat; a foe takes ``EncounterMemberSpec.senses`` when set, else its
    # template's. Defaults to an empty ``CombatantSenses`` (no special senses).
    senses: CombatantSenses = Field(default_factory=CombatantSenses)
    # SRD §Concentration — the effect_id this combatant is concentrating on,
    # if any. ``None`` when not concentrating. Hydrated by the orchestrator
    # into the hydration payload for the SRD single-concentration
    # rule and the damage-driven CON-save probe.
    concentration_effect_id: str | None = None
    # SRD §Cantrips / §Character Advancement — character level (1..20). Drives
    # cantrip scaling tiers (1/5/11/17) for both dice-count (Sacred Flame,
    # Fire Bolt) and beam-count (Eldritch Blast) modes. Defaults to 1 for
    # NPCs/monsters and any caller that does not project a PC level.
    character_level: int = 1
    # SRD §Action Economy — every turn a creature has one Action, one Bonus
    # Action, and one Reaction. The reaction regenerates at the start of the
    # actor's own turn ("You regain your reaction at the start of your turn").
    # Set False on consumption, reset True on the actor's own TurnStarted.
    action_available: bool = True
    bonus_action_available: bool = True
    reaction_available: bool = True
    # SRD §Movement — a creature's walking speed in feet (used as the per-turn
    # movement budget). ``base_speed`` is the constant max (set at combat
    # start from the species or the stat block's walking speed; defaults to 30
    # — the SRD baseline for human-sized creatures). ``movement_remaining``
    # is the per-turn budget, reset to ``base_speed`` on the actor's own
    # TurnStarted and decremented by each successful MOVE intent.
    base_speed: int = 30
    movement_remaining: int = 30
    # SRD §Movement — non-walk movement modes (climb/swim/fly/burrow speeds in
    # feet; ``None`` = mode unavailable). Projected from a PC's always-on
    # granted-feature ``system.attributes.movement.*`` changes via
    # ``build_party_member`` → ``PartyMemberSpec.movement_modes`` and copied here
    # at start_combat (Roving → climb/swim = walk speed). Kept multi-mode
    # (collapsing to a scalar is lossy). Empty by default for monsters/fixtures.
    movement_modes: CombatantMovementModes = Field(default_factory=CombatantMovementModes)
    # SRD §Opportunity Attacks — the actor's melee reach in feet (the
    # distance at which an opponent leaving "reach" triggers an AoO).
    # Defaults to 5ft (standard unarmed / 1-handed melee weapon). Polearms
    # with the reach property (glaive, halberd, pike, lance) project 10ft
    # here. Distinct from per-attack reach (carried on the weapon IR); this
    # field is the reach of an opportunity attack whose weapon or stat-block
    # attack sets none of its own: an Unarmed Strike, a natural attack
    # (``orchestrator._opportunity_attack_of``).
    melee_reach_ft: int = 5
    # SRD §Classes — character class slug for PCs (e.g. "rogue", "barbarian").
    # With no ``classes`` map it is the one class, at ``character_level``; it
    # also names the class whose spellcasting ability a caster uses. Class
    # features are gated by what each class grants at its own level, never by
    # this slug alone. ``None`` for monsters / NPCs / fixtures that do not
    # project class info.
    class_slug: str | None = None
    # Per-class levels (``PartyMemberSpec.classes``); empty for a single class,
    # a monster or a fixture.
    classes: dict[str, int] = Field(default_factory=dict)
    # SRD 5.2 Fighting Style feats in play (``PartyMemberSpec.feats`` plus
    # ``fighting_style``), read by the attack resolver. Empty for monsters.
    fighting_styles: tuple[FightingStyle, ...] = ()
    # SRD 5.2 feats this creature has (a character's ``PartyMemberSpec.feats``):
    # the attack resolver applies Savage Attacker and Grappler from it. Empty
    # for monsters.
    feats: tuple[str, ...] = ()
    # Options picked from class, subclass and species feature-choice pools
    # (``PartyMemberSpec.chosen_features``): granted as ``use_feature``
    # features. Empty for monsters.
    chosen_features: tuple[str, ...] = ()
    # Trait choices as Foundry trait keys (``PartyMemberSpec.chosen_traits``),
    # such as the Draconic Ancestry ``dr:fire``. Empty for monsters.
    chosen_traits: tuple[str, ...] = ()
    # SRD 5.2 Attunement: the items this creature is attuned to
    # (``PartyMemberSpec.attuned_items``). An item that requires attunement
    # gives only its nonmagical benefits to anyone else. Empty for monsters.
    attuned_items: tuple[str, ...] = ()
    # The items this creature carries (``PartyMemberSpec.equipment``), one entry
    # per copy: two Shortswords are two entries of one slug. The Light
    # property's extra attack reads how many copies there are. Empty for
    # monsters and for a PC whose host lists no equipment.
    equipment: tuple[str, ...] = ()
    # SRD 5.2 armor worn and Shield wielded, from ``PartyMemberSpec.equipment``
    # (armor and Shields listed there are worn). Martial Arts needs neither.
    worn_armor: WornArmor | None = None
    shield_equipped: bool = False
    # SRD §Subclasses — subclass slug for PCs (e.g. "berserker"). Copied from
    # ``PartyMemberSpec.subclass_slug`` at start_combat so subclass-feature
    # activities can gate on it. ``None`` for monsters / NPCs /
    # fixtures / PCs a host records without a subclass.
    subclass_slug: str | None = None
    # SRD §Species — species slug for PCs (e.g. "orc", "dragonborn"). Copied
    # from ``PartyMemberSpec.species_slug`` at start_combat so species-feature
    # activities resolve through the same USE_FEATURE repertoire gate as
    # class/subclass features, and species @scale tables (e.g. Dragonborn
    # breath) resolve. ``None`` for monsters / NPCs / fixtures / PCs a host
    # records without a species.
    species_slug: str | None = None
    # SRD §Hellish Rebuke — *"the creature that damaged you"*. Tracks the
    # most-recent source_id from a DamageApplied targeting this combatant.
    # ``None`` until first damage; cleared at TurnStarted is intentionally
    # NOT done (the trigger rule is about damage taken this round, but the
    # cast must follow the damaging event directly — keeping the field
    # across turns lets HR validate against the last damager regardless of
    # round boundaries until a more complete trigger model lands).
    last_damaged_by: str | None = None
    # SRD §Actions in Combat, Disengage — "Your movement doesn't provoke
    # Opportunity Attacks for the rest of the turn." Set True by
    # ``_handle_disengage`` (orchestrator.py); ``_opportunity_attackers`` then
    # lets no one, on either side, make an opportunity attack against this
    # creature for the remainder of the turn. Reset to False at the actor's own TurnStarted,
    # alongside action_available/bonus_action_available/reaction_available.
    disengaging_this_turn: bool = False
    # SRD §Sneak Attack (Rogue), "Once per turn" — True once this combatant has
    # already dealt Sneak Attack damage during the current turn. Gates the
    # rider fold in ``activities/attack.py`` (projected per intent into
    # ``ActivityResolutionContext.sneak_attack_spent``). Reset to False at
    # every TurnStarted, any creature's (C24): an opportunity attack on another
    # creature's turn can deal Sneak Attack again. Defaults False (rider may
    # fire) for every combatant.
    sneak_attack_spent_this_turn: bool = False
    # SRD 5.2 Savage Attacker, "Once per turn" — True once this creature has
    # rolled a weapon's damage dice twice this turn. Gates the second roll in
    # ``activities/attack.py`` (projected per resolution into
    # ``ActivityResolutionContext.savage_attacker_spent``). Reset at every
    # TurnStarted, any creature's, as Sneak Attack's is: an opportunity attack
    # on another creature's turn can use it again.
    savage_attacker_spent_this_turn: bool = False
    # SRD §Extra Attack — "you can attack twice, instead of once, whenever
    # you take the Attack action on your turn" (and thrice/four-times at
    # higher tiers). The remaining main-hand swings this Action; refreshed
    # to ``_attacks_per_action(live, current)`` at the actor's own TurnStarted
    # (a transformed creature's form count, C21) and re-read as the Action is
    # taken, decremented once per resolved main-hand attack. 1 for every
    # combatant without a qualifying Extra Attack feature (the SRD default).
    attacks_remaining: int = 1
    # SRD §Action Economy — True once this turn's Attack action has
    # consumed its Action (the FIRST main-hand swing of a multi-attack
    # sequence). Gates whether a subsequent same-turn attack intent still
    # owes the Action budget (soft-consume: only the first swing pays).
    # Reset to False at the actor's own TurnStarted.
    attack_action_engaged: bool = False
    # SRD §Two-Weapon Fighting — the main-hand weapon's slug when
    # the just-resolved main-hand attack used a Light melee weapon,
    # opening the "attack again with a different Light weapon" off-hand
    # window. The off-hand weapon may share the slug when ``equipment`` holds
    # a second copy. ``None`` closes the window (no Light main-hand swing yet
    # this turn). Reset to ``None`` at the actor's own TurnStarted.
    light_weapon_swing_slug: str | None = None
    # SRD §Two-Weapon Fighting — True once the Bonus Action
    # off-hand attack has been made this turn, closing the TWF window for
    # any further off-hand swing. Reset to False at the actor's own
    # TurnStarted.
    offhand_attack_spent: bool = False
    # SRD §Actions in Combat — Dodge. True for the remainder of
    # this turn and "until the start of your next turn": while active, any
    # attack roll made against this combatant has Disadvantage if the
    # attacker can see it (C16b: gated via ``orchestrator.py::
    # _combatant_can_see``, see ``activities/attack.py``) and it makes
    # Dexterity saving throws with Advantage. Lost early if Incapacitated or
    # Speed 0 (SRD loss clause;
    # see ``_dodge_benefit_active`` in orchestrator.py). Reset to False at
    # the actor's own TurnStarted — the exact SRD expiry point.
    dodging: bool = False
    # SRD 5.2 §Actions in Combat — Hide. Although Hide
    # touches no Action-economy budget (``_handle_hide``'s docstring), the
    # SRD frames it as taking "the Hide action" — a single attempt, not a
    # retry loop against an unresolved DC 15 Dexterity (Stealth) check.
    # True once a gated-through Hide attempt (success OR failure) has been
    # made this turn; a second attempt is rejected
    # (``IntentRejectedError("no_action_economy")``) with zero d20 draws.
    # Reset to False at the actor's own TurnStarted, alongside dodging.
    hide_attempted_this_turn: bool = False
    # C22: typed SRD 5.2 monster traits hydrated from the template's
    # ``special_abilities[].mechanic`` (Magic Resistance → advantage on saves
    # against spells in ``activities/save_primitive.py``; C18 consumes Pack
    # Tactics / Sunlight Sensitivity / Undead Fortitude / Regeneration …).
    # Empty for PCs and template-less foes.
    trait_mechanics: list[MonsterTraitMechanic] = Field(default_factory=list)
    # C22: how to read B/P/S entries in ``damage_resistances``. True (default
    # for host-authored specs) = SRD 5.1 stat-block convention "… from
    # nonmagical attacks": a magical weapon's or a spell's Bludgeoning /
    # Piercing / Slashing damage bypasses the resistance. False = the
    # resistance is unconditional (SRD 5.2 stat blocks; Foundry
    # ``dr.bypasses == []``). C18's corpus hydration sets it to False for a
    # template-hydrated resistance list — met by construction, not read from
    # data: the dataset schema carries no bypass field, so a future one must
    # be wired in both the translator and that hydration.
    physical_resistances_nonmagical_only: bool = True
    # SRD 5.2 §Legendary Actions — Legendary Action Uses pool ("it regains
    # all expended uses at the start of each of its turns"): reset to
    # ``legendary_actions_max`` at the start of the monster's OWN turn
    # (``_run_monster_turn_start``, orchestrator.py) — a per-turn pool, not a
    # per-day one. Hydrated at ``start_combat`` from the typed
    # ``Monster.legendary_action_uses`` (3 when a template with legendary
    # actions leaves it untyped); 0/0 for PCs and template-less foes.
    legendary_actions_max: int = 0
    legendary_actions_remaining: int = 0
    # SRD 5.2 §Legendary Resistance — "N/Day" pool. Per DAY: it is NOT
    # reset at turn start (nor anywhere within a combat). Hydrated via
    # ``_legendary_resistance_max`` from the typed
    # ``Monster.legendary_resistance_uses`` (3, 4 or 6 in the bundled
    # corpus), else the trait's ``uses_per_day`` / ``"N/Day"`` name suffix,
    # else 3.
    legendary_resistances_max: int = 0
    legendary_resistances_remaining: int = 0
    # True once a fleeing/retreating monster has
    # left the fight (the flee-retreat path does not yet remove combatants
    # from initiative). Defaults False for every combatant.
    has_fled: bool = False
    # SRD §Spellcasting — the ability a monster's innate/prepared spells key
    # off (``Monster.spellcasting_ability``). ``None`` for PCs (who project
    # their own caster ability elsewhere) and monsters without spellcasting;
    # hydrated from the monster's template.
    spellcasting_ability: str | None = None
    # SRD 5.2 Magic Initiate: a spell slug → the ability that casts it, in place
    # of the class's (``PartyMemberSpec.spell_abilities``), and the spells cast
    # so many times at their own level without a slot (``PartyMemberSpec.slotless_casts``;
    # the use is tallied in ``custom_counters``). Empty for monsters.
    spell_abilities: dict[str, SpellcastingAbility] = Field(default_factory=dict)
    slotless_casts: tuple[str, ...] = ()
    # The spells cast at their own level without a slot, any number of times
    # (``PartyMemberSpec.at_will_casts``). Empty for monsters.
    at_will_casts: tuple[str, ...] = ()
    # SRD 5.2 Loading — "You can fire only one piece of ammunition from a
    # Loading weapon when you use an action, a Bonus Action, or a Reaction
    # to fire it, regardless of the number of attacks you can normally
    # make." Engine reading: one fire per TURN, not per action-type — no
    # PC reaction-attack path exists, so action/bonus/reaction collapse to
    # the turn boundary; the cap is per-actor (not per-weapon), matching
    # the SRD's "you" framing. Set True after any resolved main-hand OR
    # off-hand swing with a ``WeaponProperty.LOADING`` weapon. Reset to
    # False at the actor's own TurnStarted, alongside the
    # other per-turn attack-economy fields above.
    loading_weapon_fired_this_turn: bool = False
    # SRD 5.2 §Weapon Mastery — Cleave: "You can make this extra attack only
    # once per turn." Set True by the orchestrator once a cleave chain has
    # FIRED this turn (the extra attack roll was made, hit or miss); gates
    # ``ActivityResolutionContext.cleave_available`` for every later swing
    # this turn. Reset to False at the actor's own TurnStarted, alongside
    # the other per-turn attack-economy fields above.
    cleave_spent_this_turn: bool = False
    # SRD 5.2 Flurry of Blows: "You can expend 1 Focus Point to make two
    # Unarmed Strikes as a Bonus Action" (three with Heightened Focus). The
    # strikes a committed Flurry still owes this turn; the actor's next Unarmed
    # Strike attacks spend them instead of any action. Reset to 0 at the
    # actor's own TurnStarted (unused strikes lapse).
    flurry_strikes_remaining: int = 0
    # SRD 5.2 Action Surge: "On your turn, you can take one additional action,
    # except the Magic action." The additional actions a committed surge left
    # unspent this turn, and whether one was used this turn ("only once on a
    # turn"). Both reset at the actor's own TurnStarted: an unspent one lapses.
    extra_actions_remaining: int = 0
    action_surge_used_this_turn: bool = False

    @model_validator(mode="before")
    @classmethod
    def migrate_string_conditions(cls, values: Any) -> Any:
        """Backward compat: coerce list[str] conditions to list[ActiveCondition].

        Accepts a host's older stored combatants, whose conditions are plain strings.
        """
        conditions = values.get("conditions") if isinstance(values, dict) else None
        if isinstance(conditions, list) and conditions and isinstance(conditions[0], str):
            values = dict(values)
            values["conditions"] = [
                {
                    "condition": c,
                    "source_entity_id": "implied:migration",
                    "scope": "combat",
                    "applied_round": 0,
                }
                for c in conditions
            ]
        return values


__all__ = [
    "BehaviorProfile",
    "Combatant",
    "FightingStyle",
    "MonsterActionUses",
    "SpellcastingAbility",
    "WornArmor",
]
