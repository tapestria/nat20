"""What a campaign holds between two calls."""

from __future__ import annotations

from typing import Any

from dnd5e_engine import Adjudication, EncounterMemberSpec, GridScene, PartyMemberSpec, PlayerIntent
from dnd5e_engine.types.effects import ActiveEffect
from nat20_bridge.models import BuildRequest
from pydantic import BaseModel, Field, field_serializer

from glitnir_mcp.errors import GameError
from glitnir_mcp.items import CustomItem


class Character(BaseModel):
    """One character: the choices that made it, and what it has left now."""

    id: str
    name: str
    build: BuildRequest
    spells: list[str]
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
    foes: list[EncounterMemberSpec]
    # The battlefield, kept whole: a later change to the map library, or a map
    # from elsewhere, replays the same.
    scene: GridScene
    # What the characters' magic items add to their rolls.
    effects: list[ActiveEffect] = Field(default_factory=list)
    commands: list[Command | Adjudication] = Field(default_factory=list)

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


class Campaign(BaseModel):
    """A campaign's whole state. Characters always hold their latest Hit Points
    and resources, also while a fight runs."""

    name: str
    characters: list[Character] = Field(default_factory=list)
    fight: Fight | None = None
    # Items made up for this campaign.
    items: list[CustomItem] = Field(default_factory=list)
    rulings: list[RulingNote] = Field(default_factory=list)

    def character(self, wanted: str) -> Character:
        """The character with this id or name."""
        key = wanted.strip().casefold()
        for character in self.characters:
            if key in (character.id.casefold(), character.name.casefold()):
                return character
        known = ", ".join(c.id for c in self.characters) or "none yet"
        raise GameError(f"No character {wanted[:80]!r} in this campaign. Characters: {known}.")

    def living(self) -> list[Character]:
        return [c for c in self.characters if not c.dead]


__all__ = ["Campaign", "Character", "Command", "Fight", "RulingNote"]
