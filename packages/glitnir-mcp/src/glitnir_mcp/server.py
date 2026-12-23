"""The MCP server: seventeen tools over the campaign store and the rules."""

from __future__ import annotations

import functools
import inspect
import logging
import time
import traceback
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from nat20_bridge.encounter import sanitize_name
from nat20_bridge.models import AbilityScoresModel
from pydantic import Field

from glitnir_mcp import __version__, fights, inventory, items, roster, rulings, srd
from glitnir_mcp.actions import Action, Request
from glitnir_mcp.campaign import Campaign
from glitnir_mcp.dice import new_rng, roll
from glitnir_mcp.errors import GameError
from glitnir_mcp.limits import Limits
from glitnir_mcp.maps import MapName
from glitnir_mcp.store import Row, Store, code_key

_LOGGER = logging.getLogger("glitnir_mcp")

INSTRUCTIONS = """\
You are the storyteller. This server is the rules referee for fifth edition
(SRD 5.2): it rolls every die, does the arithmetic and remembers the characters.

- Never invent a roll, a hit, damage or a character's Hit Points. Call a tool, then tell the
  story around its result.
- Start with start_campaign, or get_campaign when the player has a code. Every campaign tool
  takes that code. Give the code to the player: it is the only way back to the campaign.
- add_character for each hero. Look names up with search_srd when you are unsure of one.
- make_check for skill checks, ability checks and saving throws. You choose the DC.
- For a fight: start_fight with the map that fits the place, then one fight_action for each
  thing a character does. Monsters, death saves and turn order are played for you, and each
  reply says whose turn it is. Let the player choose for their own character.
- Outside a fight: change_hp for traps, falls and healing, take_rest for rests, roll_dice for
  anything else. When a character casts a spell or uses an item such as a potion, call
  cast_or_use first: only that takes the slot or the item off the sheet.
- Treasure, shopping and gifts: change_inventory, for every item and coin that changes hands.
  A thing is on the sheet only if a tool put it there. find_items browses what exists, with
  prices. create_item makes a new item that works in the rules: when you invent a treasure, make
  it there first, then give it.
- make_ruling is a last resort: for a rule this server says it doesn't apply, or an event no rule
  covers, such as a falling chandelier. Never use it for what another tool does or has refused,
  to undo a roll or to spare anyone. Say to the players that it was your ruling, and why.
- Tell every result as it came out: a miss is a miss, and nobody is hurt, healed or out of a
  spell unless a result says so. If monsters acted before the player's turn, tell that first.

This work includes material from the System Reference Document 5.2 ("SRD 5.2") by Wizards of the
Coast LLC, available at https://www.dndbeyond.com/srd. The SRD 5.2 is licensed under the Creative
Commons Attribution 4.0 International License, available at
https://creativecommons.org/licenses/by/4.0/legalcode. This server is not affiliated with or
endorsed by Wizards of the Coast.
"""

_CODE = Annotated[str, Field(description="The campaign code.", max_length=64)]
_NAME = Annotated[str, Field(max_length=80)]
_COUNTS = dict[str, Annotated[int, Field(ge=1, le=100)]]
_LOOK = ToolAnnotations(read_only_hint=True, open_world_hint=False)
_ADD = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
_CHANGE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)


def _logged[**P](tool: Callable[P, Awaitable[str]]) -> Callable[P, Awaitable[str]]:
    """Log each call by name, time and outcome, and turn a refusal into a tool
    error the assistant reads. The campaign shows up as a piece of its hash.

    A crash is logged by its kind and place alone: the message of an exception
    can quote the campaign, and the SDK would log it whole."""

    @functools.wraps(tool)
    async def call(*args: P.args, **kwargs: P.kwargs) -> str:
        srd.use_items(())  # what the last call on this connection left
        began = time.perf_counter()
        outcome = "failed"
        try:
            text = await tool(*args, **kwargs)
        except GameError as exc:
            outcome = "refused"
            raise ToolError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001  # the SDK would log its message
            _LOGGER.error("tool=%s crashed: %s", tool.__name__, _where(exc))  # noqa: TRY400  # the message stays out
            raise ToolError(
                "Something went wrong in the server, not in your request. Call get_campaign to "
                "see where things stand, then try again."
            ) from None
        else:
            outcome = "ok"
            return text
        finally:
            code = kwargs.get("campaign")
            _LOGGER.info(
                "tool=%s outcome=%s ms=%d campaign=%s",
                tool.__name__,
                outcome,
                (time.perf_counter() - began) * 1000,
                code_key(code)[:8] if isinstance(code, str) else "-",
            )

    return call


def _where(exc: Exception) -> str:
    steps = traceback.extract_tb(exc.__traceback__)[-5:]
    places = " > ".join(f"{Path(s.filename).name}:{s.lineno} {s.name}" for s in steps)
    return f"{type(exc).__name__} at {places}"


def _use_items(campaign: Campaign) -> None:
    srd.use_items(items.build(item) for item in campaign.items)


class _Tools:
    """The tools. A method's docstring is the description the assistant reads."""

    def __init__(self, store: Store, limits: Limits) -> None:
        self._store = store
        self._limits = limits

    def _open(self, code: str) -> Row:
        self._limits.campaign_call(code_key(code))
        row = self._store.load(code)
        _use_items(row.campaign)
        return row

    # ── campaigns ────────────────────────────────────────────────────────────

    async def start_campaign(
        self, name: Annotated[str, Field(description="A name for the story.", max_length=80)]
    ) -> str:
        """Begin a new campaign. Returns its code: the key to the saved characters and any
        fight in progress. Show the code to the player and ask them to keep it."""
        self._limits.new_campaign()
        title = sanitize_name(name) or "Untitled campaign"
        code = self._store.create(Campaign(name=title))
        return (
            f"Campaign {title!r} is ready. Its code is {code}\n"
            "Give this code to the player to keep: with it, the campaign continues in any later "
            "chat, and anyone who has it can play. Next: add_character for each hero."
        )

    async def get_campaign(self, campaign: _CODE) -> str:
        """Show a campaign: each character's full sheet with current Hit Points, spell slots and
        uses, and where a running fight stands. Call it to continue in a new chat, or whenever
        you are unsure of the state."""
        state = self._open(campaign).campaign
        parts = [f"Campaign {state.name!r}."]
        parts += [roster.full_sheet(c) for c in state.characters] or [
            "No characters yet. Add one with add_character."
        ]
        if state.items:
            names = ", ".join(item.name for item in state.items)
            parts.append(f"Items made for this campaign (read one with find_items): {names}.")
        if state.rulings:
            parts.append(f"Rulings, not from the rules engine:\n{rulings.listed(state.rulings)}")
        if state.fight is not None:
            parts.append(f"A fight is running.\n{await fights.show(state)}")
        return "\n\n".join(parts)

    async def add_character(
        self,
        campaign: _CODE,
        name: _NAME,
        species: Annotated[
            _NAME,
            Field(
                description="One of: dragonborn, dwarf, elf-drow, elf-high, elf-wood, "
                "gnome-forest, gnome-rock, goliath, halfling, human, orc, tiefling-abyssal, "
                "tiefling-chthonic, tiefling-infernal."
            ),
        ],
        class_levels: Annotated[
            dict[str, Annotated[int, Field(ge=1, le=20)]],
            Field(
                description='Class and level, such as {"fighter": 3}. For a multiclass '
                "character, list the classes in the order they were taken.",
                min_length=1,
                max_length=12,
            ),
        ],
        ability_scores: Annotated[
            AbilityScoresModel,
            Field(
                description="The six scores as str, dex, con, int, wis, cha, before the "
                "increases listed in `choices`."
            ),
        ],
        subclass: Annotated[
            str | None,
            Field(description="From level 3: the SRD has one subclass for each class."),
        ] = None,
        background: Annotated[
            str | None, Field(description="acolyte, criminal, sage or soldier.")
        ] = None,
        equipment: Annotated[
            list[_NAME] | None,
            Field(
                description="Everything carried, one entry per copy. Armor and a Shield listed "
                "here are worn. With `replaces`, leave it out to keep what they carry.",
                max_length=60,
            ),
        ] = None,
        spells: Annotated[
            list[_NAME] | None,
            Field(description="Every cantrip and prepared spell.", max_length=80),
        ] = None,
        choices: Annotated[
            list[Annotated[str, Field(max_length=200)]] | None,
            Field(
                description="Picks, one entry each: `skill:athletics`, `expertise:stealth`, "
                "`background:strength+2,constitution+1`, `asi:fighter:4:strength+2`, "
                "`feat:fighter:6:grappler`, "
                "`magic-initiate:cleric:wis:guidance,sacred-flame:guiding-bolt`, "
                "`dr:fire` for a Dragonborn's ancestry, or the name of an option a class "
                "offers, such as `defense` for a Fighting Style.",
                max_length=60,
            ),
        ] = None,
        attuned_items: Annotated[
            list[_NAME] | None,
            Field(description="Magic items the character is attuned to.", max_length=4),
        ] = None,
        replaces: Annotated[
            str | None,
            Field(
                description="The character this one takes the place of: to correct a mistake or "
                "to level up. The new version starts at full Hit Points and keeps the money."
            ),
        ] = None,
    ) -> str:
        """Add a player's character. The rules work out Hit Points, Armor Class, proficiencies,
        spell slots and features from the choices given, and the sheet comes back in full.
        get_srd_entry on a class or background lists what it offers."""
        row = self._open(campaign)
        build = roster.resolve_build(
            species=species,
            class_levels=class_levels,
            ability_scores=ability_scores,
            subclass=subclass,
            background=background,
            equipment=equipment or [],
            attuned_items=attuned_items or [],
            choices=choices or [],
        )
        character = roster.add(
            row.campaign, name=name, build=build, spells=spells or [], replaces=replaces
        )
        self._store.save(row)
        return roster.full_sheet(character)

    # ── rules ────────────────────────────────────────────────────────────────

    async def search_srd(
        self,
        query: Annotated[str, Field(description="A name or words from the text.", max_length=80)],
        category: Annotated[srd.Category | None, Field(description="Search only here.")] = None,
    ) -> str:
        """Search the SRD 5.2 rules: spells, monsters, items, conditions, classes, species,
        backgrounds, feats and features. Returns names to pass to the other tools."""
        return srd.search(query, category)

    async def get_srd_entry(
        self,
        name: Annotated[str, Field(description="The entry's name.", max_length=80)],
        category: Annotated[
            srd.Category | None,
            Field(description="Needed when two entries share a name, such as Shield."),
        ] = None,
    ) -> str:
        """Read one SRD 5.2 entry in full: a spell's text, a monster's stat block, an item, a
        condition, a class. Use it to answer rules questions instead of memory."""
        return srd.entry_text(name, category)

    async def roll_dice(
        self,
        dice: Annotated[
            str, Field(description="Such as 2d6+3, d20 or 4d6kh3 (keep the 3 highest).")
        ],
        reason: Annotated[str | None, Field(max_length=120)] = None,
    ) -> str:
        """Roll dice for anything the other tools don't cover: a random table, a monster's
        check outside a fight, rolled ability scores. Real random rolls, not made up."""
        rolled = roll(dice, new_rng())
        label = f"{sanitize_name(reason, 120)}: " if reason else ""
        return f"{label}{rolled.total} = {rolled.working}"

    # ── between fights ───────────────────────────────────────────────────────

    async def make_check(
        self,
        campaign: _CODE,
        character: _NAME,
        kind: Literal["skill", "ability", "saving_throw"],
        name: Annotated[
            str,
            Field(description="The skill, such as stealth, or the ability, such as dexterity."),
        ],
        dc: Annotated[
            int | None,
            Field(
                description="5 very easy, 10 easy, 15 medium, 20 hard, 25 very hard.", ge=1, le=40
            ),
        ] = None,
        advantage: bool = False,
        disadvantage: bool = False,
    ) -> str:
        """Roll a character's skill check, ability check or saving throw outside a fight, with
        the modifiers from their sheet, against the DC you set."""
        who = self._open(campaign).campaign.character(character)
        return roster.check(
            who,
            kind=kind,
            name=name,
            dc=dc,
            advantage=advantage,
            disadvantage=disadvantage,
            rng=new_rng(),
        )

    async def change_hp(
        self,
        campaign: _CODE,
        character: _NAME,
        kind: Literal["damage", "healing"],
        amount: Annotated[str, Field(description="Dice or a number: 2d6, 1d8+3, 7.")],
        damage_type: Annotated[
            str | None,
            Field(description="Such as fire. Resistance and Immunity on the sheet apply."),
        ] = None,
    ) -> str:
        """Damage or heal a character outside a fight: a trap, a fall, a healing spell. Rolls
        the amount and saves the new Hit Points. In a fight use fight_action."""
        row = self._open(campaign)
        if row.campaign.fight is not None:
            raise GameError("A fight is running: Hit Points change there, through fight_action.")
        text = roster.change_hp(
            row.campaign.character(character),
            kind=kind,
            amount=amount,
            damage_type=damage_type.strip().lower() if damage_type else None,
            rng=new_rng(),
        )
        self._store.save(row)
        return text

    async def cast_or_use(
        self,
        campaign: _CODE,
        character: _NAME,
        spell: Annotated[str | None, Field(description="The spell to cast.", max_length=80)] = None,
        slot_level: Annotated[
            int | None, Field(description="Cast with a higher slot than needed.", ge=1, le=9)
        ] = None,
        item: Annotated[
            str | None, Field(description="Or the carried item to use.", max_length=80)
        ] = None,
    ) -> str:
        """Cast a spell or use an item outside a fight: a heal, a potion, Mage Armor, a scroll.
        Takes the spell slot, the charge or the used-up item off the sheet and returns the
        rules text. Then apply that text: change_hp for the healing or damage it gives. A
        spell cast as a Ritual spends nothing and needs no call."""
        row = self._open(campaign)
        if row.campaign.fight is not None:
            raise GameError("A fight is running: use fight_action for spells and items there.")
        if (spell is None) == (item is None):
            raise GameError("Give either a spell or an item.")
        who = row.campaign.character(character)
        if who.hp == 0:
            raise GameError(f"{who.name} has 0 HP and can't act.")
        if spell is not None:
            text = roster.cast(who, spell, slot_level)
        else:
            text = roster.use_item(who, item or "")
        self._store.save(row)
        return text

    # ── belongings ───────────────────────────────────────────────────────────

    async def change_inventory(
        self,
        campaign: _CODE,
        character: _NAME,
        gain: Annotated[
            _COUNTS | None,
            Field(
                description="Items received and how many: "
                '{"rope": 1, "potion of healing": 2}. SRD items, or ones from create_item.',
                max_length=30,
            ),
        ] = None,
        lose: Annotated[
            _COUNTS | None,
            Field(description="Items sold, dropped, given away or stolen.", max_length=30),
        ] = None,
        gold: Annotated[
            float,
            Field(
                description="Gold Pieces gained, or paid if negative: 25, -1.5.",
                ge=-1_000_000,
                le=1_000_000,
                allow_inf_nan=False,
            ),
        ] = 0,
        wear: Annotated[
            list[_NAME] | None,
            Field(description="Armor or a Shield to put on, in place of the old.", max_length=2),
        ] = None,
        take_off: Annotated[
            list[_NAME] | None,
            Field(description="Armor or a Shield to take off and keep.", max_length=2),
        ] = None,
        attuned_items: Annotated[
            list[_NAME] | None,
            Field(
                description="Every item they are attuned to from now on, at most 3. Attuning "
                "takes a Short Rest.",
                max_length=4,
            ),
        ] = None,
    ) -> str:
        """Change what a character owns: loot, buying and selling, gifts, armor put on, money,
        attunement. Hit Points and spell slots stay as they are. To hand a thing over, take it
        from one character and give it to the other. Not during a fight."""
        row = self._open(campaign)
        if row.campaign.fight is not None:
            raise GameError("A fight is running. Hand things out when it is over.")
        who = row.campaign.character(character)
        text = inventory.change(
            who,
            gain=gain or {},
            lose=lose or {},
            gold=gold,
            wear=wear or [],
            take_off=take_off or [],
            attuned_items=attuned_items,
        )
        self._store.save(row)
        return f"{text}\n{roster.belongings(who)}"

    async def find_items(
        self,
        campaign: _CODE,
        query: Annotated[str | None, Field(description="Words of the name.", max_length=80)] = None,
        kind: items.Kind | None = None,
        rarity: items.Rarity | None = None,
        max_price_gp: Annotated[float | None, Field(ge=0, allow_inf_nan=False)] = None,
    ) -> str:
        """Browse the items of this world: about 540 from the SRD and the ones made for this
        campaign, with rarity and price. Use it to stock a shop, to choose a treasure, or with
        an item's name to read it in full."""
        self._open(campaign)
        return items.browse(query=query, kind=kind, rarity=rarity, max_price=max_price_gp)

    async def create_item(
        self,
        campaign: _CODE,
        name: _NAME,
        description: Annotated[
            str, Field(description="How it looks, and its story.", max_length=1000)
        ],
        kind: items.Kind,
        rarity: items.Rarity,
        base: Annotated[
            str | None,
            Field(
                description="For a weapon or armor, the ordinary one it is: longsword, chain "
                "mail, shield. It keeps its dice, weight and properties.",
                max_length=80,
            ),
        ] = None,
        bonus: Annotated[
            int,
            Field(
                description="A +1 to +3 weapon (attack and damage) or armor (Armor Class).",
                ge=0,
                le=3,
            ),
        ] = 0,
        extra_damage: Annotated[
            str | None,
            Field(description="A weapon's extra dice on a hit: 1d6 fire.", max_length=40),
        ] = None,
        ac_bonus: Annotated[
            int, Field(description="To Armor Class, as a ring or cloak gives.", ge=0, le=3)
        ] = 0,
        save_bonus: Annotated[int, Field(description="To all saving throws.", ge=0, le=3)] = 0,
        spell_bonus: Annotated[
            int, Field(description="To spell attacks and spell save DC.", ge=0, le=3)
        ] = 0,
        ability_scores: Annotated[
            dict[str, Annotated[int, Field(ge=1, le=30)]] | None,
            Field(description='A score it raises to a number: {"strength": 19}.', max_length=6),
        ] = None,
        resistances: Annotated[
            list[_NAME] | None,
            Field(description="Damage types it gives Resistance to: fire.", max_length=13),
        ] = None,
        heals: Annotated[
            str | None, Field(description="Hit Points it gives back: 4d4+4.", max_length=20)
        ] = None,
        casts: Annotated[
            str | None, Field(description="An SRD spell it casts, at its lowest level.")
        ] = None,
        charges: Annotated[
            int | None, Field(description="Uses each day, back at dawn.", ge=1, le=20)
        ] = None,
        single_use: Annotated[
            bool, Field(description="Gone after one use: a potion, a scroll.")
        ] = False,
        requires_attunement: bool = False,
        price_gp: Annotated[
            float | None,
            Field(
                description="Set by the rarity if left out.",
                ge=0,
                le=10_000_000,
                allow_inf_nan=False,
            ),
        ] = None,
    ) -> str:
        """Make a new item for this campaign: a magic weapon, a potion, a ring, a keepsake.
        What you set here works in fights and checks. A power that is only in the description
        is a story, which you must apply yourself. Fit it to the party: uncommon from level 1,
        rare from 5, very rare from 11, legendary from 17. The same name again corrects the
        item. Then change_inventory gives it to someone."""
        row = self._open(campaign)
        item = items.design(
            name=name,
            description=description,
            kind=kind,
            rarity=rarity,
            base=base,
            bonus=bonus,
            extra_damage=extra_damage,
            ac_bonus=ac_bonus,
            save_bonus=save_bonus,
            spell_bonus=spell_bonus,
            ability_scores=ability_scores or {},
            resistances=resistances or [],
            heals=heals,
            casts=casts,
            charges=charges,
            single_use=single_use,
            requires_attunement=requires_attunement,
            price_gp=price_gp,
        )
        verb = inventory.add_item(row.campaign, item)
        self._store.save(row)
        return f"{verb}: {srd.item_text(item.slug)}"

    # ── rests ────────────────────────────────────────────────────────────────

    async def take_rest(
        self,
        campaign: _CODE,
        kind: Literal["short", "long"],
        hit_dice: Annotated[
            dict[str, Annotated[int, Field(ge=0, le=20)]] | None,
            Field(
                description="Short Rest only: how many Hit Point Dice each character spends to "
                'heal, such as {"Brom": 2}. Ask the players.'
            ),
        ] = None,
        characters: Annotated[
            list[_NAME] | None,
            Field(description="Who rests. Everyone who can, if left out.", max_length=6),
        ] = None,
    ) -> str:
        """Give characters a Short Rest (1 hour) or a Long Rest (8 hours): Hit Points, Hit Point
        Dice, spell slots and feature uses come back as the rules say."""
        row = self._open(campaign)
        state = row.campaign
        if state.fight is not None:
            raise GameError("Nobody rests during a fight. Finish it first.")
        if characters is None:
            resting = [c for c in state.living() if c.hp > 0]
        else:
            named = {state.character(name).id for name in characters}
            resting = [c for c in state.characters if c.id in named]
        if not resting:
            raise GameError("Nobody can rest: a rest needs a living character with 1 HP or more.")
        spend = {state.character(name).id: count for name, count in (hit_dice or {}).items()}
        if kind == "long" and any(spend.values()):
            raise GameError("A Long Rest gives everything back. Leave hit_dice out.")
        if not spend.keys() <= {c.id for c in resting}:
            raise GameError("hit_dice names a character who isn't resting.")
        rng = new_rng()
        lines = [roster.rest(c, kind=kind, dice=spend.get(c.id, 0), rng=rng) for c in resting]
        self._store.save(row)
        return "\n".join([f"{kind.title()} Rest.", *lines])

    # ── fights ───────────────────────────────────────────────────────────────

    async def start_fight(
        self,
        campaign: _CODE,
        monsters: Annotated[
            list[_NAME],
            Field(
                description='One entry per monster: ["goblin warrior", "goblin warrior", "ogre"].',
                min_length=1,
                max_length=fights.MAX_FOES,
            ),
        ],
        characters: Annotated[
            list[_NAME] | None,
            Field(description="Who fights. Everyone standing, if left out.", max_length=6),
        ] = None,
        map: Annotated[
            MapName,
            Field(
                description="The battlefield: the one closest to your scene. All but open-field "
                "have walls, cover or rough ground, and their own places to start."
            ),
        ] = "open-field",
        distance_ft: Annotated[
            int,
            Field(description="Open field only: how far apart the sides start.", ge=5, le=60),
        ] = 30,
        surprised: Annotated[
            Literal["party", "foes"] | None, Field(description="The side caught off guard.")
        ] = None,
    ) -> str:
        """Start a fight against SRD monsters. Rolls Initiative and plays any monster that acts
        first. The reply says whose turn it is and where everyone stands."""
        row = self._open(campaign)
        text = await fights.start(
            row.campaign,
            monsters=monsters,
            characters=characters,
            distance=distance_ft,
            map_name=map,
            surprised=surprised,
        )
        self._store.save(row)
        return text

    async def fight_action(
        self,
        campaign: _CODE,
        action: Action,
        character: Annotated[
            str | None,
            Field(description="Who acts. Must be the one whose turn it is.", max_length=80),
        ] = None,
        targets: Annotated[
            list[_NAME] | None,
            Field(
                description="Who it is aimed at, by the name shown. An area spell lands on, or "
                "is aimed at, the first. For move: the creature to go to.",
                max_length=20,
            ),
        ] = None,
        weapon: Annotated[
            str | None, Field(description="For attack: a carried weapon, or unarmed-strike.")
        ] = None,
        spell: Annotated[str | None, Field(description="For cast_spell.")] = None,
        slot_level: Annotated[
            int | None,
            Field(description="To cast at a higher level than the spell's own.", ge=1, le=9),
        ] = None,
        item: Annotated[str | None, Field(description="For use_item.")] = None,
        feature: Annotated[
            str | None, Field(description="For use_feature, such as second-wind or rage.")
        ] = None,
        option: Annotated[
            str | None,
            Field(description="Which way to use a feature or item that has several."),
        ] = None,
        amount: Annotated[
            int | None,
            Field(description="Points from a pool (Lay on Hands), or charges of an item.", ge=1),
        ] = None,
        damage_type: Annotated[
            str | None, Field(description="When a feature lets the user choose it.")
        ] = None,
        form: Annotated[
            str | None, Field(description="The Beast, for Wild Shape or Polymorph.")
        ] = None,
        cell: Annotated[
            str | None, Field(description="For move: a map cell, column,row, such as 7,5.")
        ] = None,
        bonus_action: Annotated[
            bool,
            Field(
                description="Pay with the Bonus Action: a second light weapon's attack, a "
                "potion, Cunning Action."
            ),
        ] = False,
        two_handed: Annotated[bool, Field(description="Swing a versatile weapon so.")] = False,
        knock_out: Annotated[
            bool, Field(description="A melee attack that would kill knocks out instead.")
        ] = False,
        push: Annotated[
            bool, Field(description="For shove: push 5 ft away instead of knocking Prone.")
        ] = False,
    ) -> str:
        """Do one thing on the current character's turn, then play every monster until a
        character must choose again. Move, Bonus Action and free actions come first: the main
        action usually ends the turn, after its last attack. end_turn passes. A refused action
        costs nothing. When the foes left only run away, close the fight with end_fight."""
        row = self._open(campaign)
        text = await fights.act(
            row.campaign,
            character,
            Request(
                action=action,
                targets=tuple(targets or ()),
                weapon=weapon,
                spell=spell,
                item=item,
                feature=feature,
                option=option,
                slot_level=slot_level,
                amount=amount,
                damage_type=damage_type,
                form=form,
                cell=cell,
                bonus_action=bonus_action,
                two_handed=two_handed,
                knock_out=knock_out,
                push=push,
            ),
        )
        self._store.save(row)
        return text

    async def end_fight(self, campaign: _CODE) -> str:
        """Close a fight early: the foes flee or surrender, or the party escapes. A fight one
        side wins closes by itself. Characters keep the Hit Points and slots they have left."""
        row = self._open(campaign)
        text = fights.end(row.campaign)
        self._store.save(row)
        return text

    async def make_ruling(
        self,
        campaign: _CODE,
        target: Annotated[str, Field(description="Who it changes, by name.", max_length=80)],
        kind: rulings.Kind,
        reason: Annotated[
            str,
            Field(
                description="One sentence the players will read: what happens, and why the rules "
                "don't decide it.",
                max_length=200,
            ),
        ],
        rule: Annotated[
            str | None,
            Field(
                description="The SRD spell, item, feature or monster whose text the server didn't "
                "apply. Leave it out only when no rule covers this.",
                max_length=80,
            ),
        ] = None,
        dice: Annotated[
            str | None,
            Field(description="For damage and healing: the dice to roll, such as 2d6."),
        ] = None,
        damage_type: Annotated[str | None, Field(description="For damage, such as fire.")] = None,
        condition: Annotated[
            rulings.Condition | None, Field(description="For condition and end_condition.")
        ] = None,
    ) -> str:
        """LAST RESORT. Change a creature in a fight by your own decision, when the rules engine
        can't: a rule it says it doesn't apply, or an event no rule covers. Not for anything
        another tool does or refused, and never to change a result or spare someone. A fight takes
        5. Each is shown to the players as your ruling and kept with the campaign. It spends no
        action: if a hero's own action caused it, end their turn or don't let them use that action
        again. revive, only outside a fight, returns a dead character with 1 HP, for magic that
        raises the dead or a death that was a mistake."""
        row = self._open(campaign)
        text = await rulings.make(
            row.campaign,
            target=target,
            kind=kind,
            reason=reason,
            rule=rule,
            dice=dice,
            damage_type=damage_type.strip().lower() if damage_type else None,
            condition=condition,
            rng=new_rng(),
        )
        self._store.save(row)
        return text


_TOOLS: tuple[tuple[str, str, ToolAnnotations], ...] = (
    ("start_campaign", "Start a campaign", _ADD),
    ("get_campaign", "Show a campaign", _LOOK),
    ("add_character", "Add a character", _CHANGE),
    ("search_srd", "Search the rules", _LOOK),
    ("get_srd_entry", "Read a rules entry", _LOOK),
    ("roll_dice", "Roll dice", _LOOK),
    ("make_check", "Make a check or save", _LOOK),
    ("change_hp", "Damage or heal a character", _CHANGE),
    ("cast_or_use", "Cast a spell or use an item", _CHANGE),
    ("change_inventory", "Change what a character owns", _CHANGE),
    ("find_items", "Browse items", _LOOK),
    ("create_item", "Make a new item", _CHANGE),
    ("take_rest", "Take a rest", _CHANGE),
    ("start_fight", "Start a fight", _CHANGE),
    ("fight_action", "Act in a fight", _CHANGE),
    ("end_fight", "End a fight", _CHANGE),
    ("make_ruling", "Overrule the rules", _CHANGE),
)


def create_server(store: Store, limits: Limits | None = None) -> MCPServer:
    """The server over ``store``. Without ``limits`` calls are not counted, as
    suits one player's own machine."""
    server = MCPServer(
        "glitnir",
        title="Glitnir",
        description="A fifth edition (SRD 5.2) rules referee: dice, checks, characters, fights.",
        instructions=INSTRUCTIONS,
        website_url="https://tapestria.github.io/nat20/mcp/",
        version=__version__,
        log_level=None,
    )
    tools = _Tools(store, limits or Limits.none())
    for name, title, hints in _TOOLS:
        method = getattr(tools, name)
        server.tool(
            name=name,
            title=title,
            description=" ".join((inspect.getdoc(method) or "").split()),
            annotations=hints,
            structured_output=False,
        )(_logged(method))
    return server


__all__ = ["INSTRUCTIONS", "create_server"]
