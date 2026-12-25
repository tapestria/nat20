"""What a campaign holds between two calls."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any, Literal, Self

from dnd5e_engine import Adjudication, EncounterMemberSpec, GridScene, PartyMemberSpec, PlayerIntent
from dnd5e_engine.types.effects import ActiveEffect
from nat20_bridge.models import BuildRequest, slugify
from pydantic import BaseModel, Field, field_serializer, model_validator

from glitnir_mcp import srd
from glitnir_mcp.errors import GameError
from glitnir_mcp.items import CustomItem
from glitnir_mcp.monsters import CustomMonster
from glitnir_mcp.names import matching, several

# How a character's ability scores were made, before increases.
ScoreMethod = Literal["standard array", "point buy", "rolled", "house rule"]
MAX_LIVING = 6
# The dead included, until they are removed.
MAX_NPCS = 30
Attitude = Literal["friendly", "indifferent", "hostile"]
# What dnd5e-srd-data had before 0.10.0 by a slip of its source.
_NOT_IN_THE_SRD = frozenset({"arcane-vigor"})


class Character(BaseModel):
    """One character: the choices that made it, and what it has left now."""

    id: str
    name: str
    build: BuildRequest
    # The cantrips and prepared spells the player chose.
    spells: list[str]
    # What a Wizard's book holds besides the prepared spells.
    spellbook: list[str] = Field(default_factory=list)
    # Choices the engine has no field for, such as ``form:wolf``.
    picks: list[str] = Field(default_factory=list)
    hp: int
    dead: bool = False
    spell_slots: dict[int, int]
    pact_slots: dict[int, int]
    # The engine's per-rest tallies: feature uses, item charges, slotless casts.
    counters: dict[str, dict[str, int]] = Field(default_factory=dict)
    # Hit Point Dice left, by die size.
    hit_dice: dict[int, int]
    # Armor and Shields owned but not worn. The build lists what is worn or at hand.
    stowed: list[str] = Field(default_factory=list)
    # Money, in Copper Pieces.
    copper: int = 0
    # Whether the starting equipment or gold is still to come. The server asks for
    # neither in campaigns from before it did.
    kit_due: bool = False
    # Nothing in campaigns from before the server asked for it.
    score_method: ScoreMethod | None = None
    # Spells the character had until the dataset lost them.
    taken_off: list[str] = Field(default_factory=list)
    # The table's own rule that lets the character break those of the SRD, or "".
    house_rule: str = ""

    @model_validator(mode="after")
    def _hand_over_masteries(self) -> Self:
        """The kinds of weapons a character masters were kept among the picks before
        the engine took them, and a Wooden Staff counted as a kind of its own."""
        named = [pick for pick in self.picks if pick.startswith("mastery:")]
        if named:
            slugs = [pick.partition(":")[2] for pick in named]
            weapons = [srd.library().get_weapon(slug) for slug in slugs]
            kinds = [
                f"mastery:{(weapon and weapon.base_weapon) or slug}"
                for slug, weapon in zip(slugs, weapons, strict=True)
            ]
            choices = dict.fromkeys([*self.build.selected_choices, *kinds])
            self.build = self.build.model_copy(update={"selected_choices": tuple(choices)})
            self.picks = [pick for pick in self.picks if pick not in named]
        return self

    @model_validator(mode="after")
    def _without_what_the_srd_lacks(self) -> Self:
        chosen = (*self.spells, *self.spellbook, *(p.rpartition(":")[2] for p in self.picks))
        if gone := _NOT_IN_THE_SRD.intersection(chosen):
            self.spells = [spell for spell in self.spells if spell not in gone]
            self.spellbook = [spell for spell in self.spellbook if spell not in gone]
            self.picks = [pick for pick in self.picks if pick.rpartition(":")[2] not in gone]
            self.taken_off = sorted({*self.taken_off, *gone})
        return self


class Npc(BaseModel):
    """Somebody the players don't play, whom the campaign keeps: a stat block with a name."""

    id: str
    name: str
    # The slug of an SRD monster or a homebrew one.
    stat_block: str
    # SRD 5.2: "Indifferent is the default attitude of a monster."
    attitude: Attitude = "indifferent"
    # What the party knows.
    description: str = ""
    # For the game master alone.
    secrets: str = ""
    # Hit Points lost, not left: the maximum is the stat block's, which can be made anew.
    wounds: int = 0
    dead: bool = False
    # Slugs, one for each copy.
    belongings: list[str] = Field(default_factory=list)
    copper: int = 0


class Command(BaseModel):
    """One accepted action of a character, as the engine took it."""

    actor: str
    intent: PlayerIntent


class Fight(BaseModel):
    """A fight in progress: how it started, its dice seed and every action
    and ruling since. The engine replays it exactly, on the ``rules`` that recorded it."""

    rules: str
    seed: int
    party: list[PartyMemberSpec]
    # Whoever a stat block plays: the foes, and the allies, whose side is the party.
    foes: list[EncounterMemberSpec]
    # The battlefield, kept whole: a later change to the map library, or a map
    # from elsewhere, replays the same.
    scene: GridScene
    # The built-in map it is, for its colors on the page of the fight.
    map_name: str | None = None
    # The code of a saved map, to look at it again. The fight doesn't need the map any more.
    map_code: str | None = None
    # What the characters' magic items add to their rolls.
    effects: list[ActiveEffect] = Field(default_factory=list)
    commands: list[Command | Adjudication] = Field(default_factory=list)
    # Whether each Reaction the fight asked about was taken, in order. The last
    # question may still be open: the replay stops there.
    reactions: list[bool] = Field(default_factory=list)

    @field_serializer("party")
    def _only_what_was_set(self, party: list[PartyMemberSpec]) -> list[dict[str, Any]]:
        # The engine reads an unset ``attack_bonus`` or ``weapon_proficiencies``
        # differently from one set to its default, so a stored spec keeps the
        # difference.
        return [member.model_dump(mode="json", exclude_unset=True) for member in party]


class RulingNote(BaseModel):
    """A ruling the assistant made instead of the rules, kept for the players
    and for whoever runs the server."""

    # What was decided, as the players were told.
    text: str
    # The SRD entry the server didn't apply, or none for something no rule covers.
    rule: str | None = None
    # The id of the character that a house rule allows, or none for a ruling in play.
    allows: str | None = None


class Campaign(BaseModel):
    """A campaign's whole state. Characters always hold their latest Hit Points
    and resources, also while a fight runs."""

    name: str
    characters: list[Character] = Field(default_factory=list)
    fight: Fight | None = None
    # Items and monsters made up for this campaign.
    items: list[CustomItem] = Field(default_factory=list)
    monsters: list[CustomMonster] = Field(default_factory=list)
    rulings: list[RulingNote] = Field(default_factory=list)
    npcs: list[Npc] = Field(default_factory=list)

    # An exact name or id alone, as anything needs that can't be undone. The rest take a part of
    # a name too, as names.matching does.
    def hero(self, wanted: str) -> Character | None:
        return _called(wanted, self.characters)

    def npc(self, wanted: str) -> Npc | None:
        return _called(wanted, self.npcs)

    def character(self, wanted: str) -> Character:
        """The player's character whom ``wanted`` names."""
        exact = self.hero(wanted) or self.npc(wanted)
        found = exact or meant(wanted, self.characters) or meant(wanted, self.npcs)
        if isinstance(found, Character):
            return found
        if npc := found:
            raise GameError(
                f"{npc.name} is an NPC, and this works for the players' characters only. An NPC's "
                "name goes into save_npc, change_hp, change_inventory, take_rest, make_check and "
                "start_fight (monsters or allies)."
            )
        known = ", ".join(c.name for c in self.characters) or "none yet"
        raise GameError(f"No character {wanted[:80]!r} in this campaign. Characters: {known}.")

    def someone(self, wanted: str) -> Character | Npc:
        """The character or the NPC whom ``wanted`` names."""
        exact = self.hero(wanted) or self.npc(wanted)
        npcs = [] if self.has_monster(wanted) else self.npcs
        everyone: list[Character | Npc] = [*self.characters, *npcs]
        if found := exact or meant(wanted, everyone):
            return found
        known = ", ".join(c.name for c in self.characters) or "none yet"
        who, kept = "character", ""
        if self.npcs:
            who, kept = "character or NPC", f" NPCs: {self.npc_names()}."
        raise GameError(f"No {who} {wanted[:80]!r} in this campaign. Characters: {known}.{kept}")

    def called_npc(self, wanted: str) -> Npc | None:
        """The NPC whom ``wanted`` names. A stat block's name comes before a part of an NPC's:
        "wolf" is no Old Wolf Hanna."""
        exact = self.npc(wanted)
        if exact is not None or self.has_monster(wanted):
            return exact
        return meant(wanted, self.npcs)

    def some_npc(self, wanted: str) -> Npc:
        if found := self.called_npc(wanted):
            return found
        raise GameError(f"No NPC {wanted[:80]!r} in this campaign. NPCs: {self.npc_names()}.")

    def npc_names(self) -> str:
        return ", ".join(n.name for n in self.npcs) or "none yet"

    def has_monster(self, name: str) -> bool:
        """Whether this is the name of a stat block."""
        try:
            return self.knows_monster(srd.find("monsters", name))
        except GameError:
            return False

    def knows_monster(self, slug: str) -> bool:
        """Whether the monster is the SRD's or this campaign's own, and not of another story."""
        own = any(monster.slug == slug for monster in self.monsters)
        return own or not srd.is_own("monsters", slug)

    def living(self) -> list[Character]:
        return [c for c in self.characters if not c.dead]


def free_id(prefix: str, name: str, others: Iterable[str]) -> str:
    base = f"{prefix}:{slugify(name)}"
    taken = set(others)
    numbered = (f"{base}-{n}" for n in range(2, len(taken) + 3))
    return base if base not in taken else next(i for i in numbered if i not in taken)


def _called[One: (Character, Npc)](wanted: str, those: list[One]) -> One | None:
    """By name or id, ignoring case and outer spaces."""
    key = wanted.strip().casefold()
    for part in ("name", "id"):
        for one in those:
            if key == getattr(one, part).casefold():
                return one
    return None


def meant[One: Character | Npc](wanted: str, those: Sequence[One]) -> One | None:
    """The one of ``those`` whom ``wanted`` names. Refused when it fits two."""
    by_id = {one.id: one for one in those}
    found = [by_id[i] for i in matching(wanted, {one.id: one.name for one in those})]
    if len(found) > 1:
        raise several(wanted, [one.name for one in found])
    return found[0] if found else None


__all__ = [
    "MAX_LIVING",
    "MAX_NPCS",
    "Attitude",
    "Campaign",
    "Character",
    "Command",
    "Fight",
    "Npc",
    "RulingNote",
    "ScoreMethod",
    "free_id",
    "meant",
]
