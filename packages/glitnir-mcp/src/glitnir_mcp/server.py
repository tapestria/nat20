"""The MCP server: twenty-one tools over the campaign store and the rules, and two more
for a server with accounts."""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import logging
import time
import traceback
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal

from dnd5e_engine.events import ConditionType
from dnd5e_srd_data import CreatureType
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from nat20_bridge.encounter import sanitize_name
from nat20_bridge.models import AbilityScoresModel
from pydantic import BeforeValidator, Field

from glitnir_mcp import (
    __version__,
    browsing,
    creation,
    fights,
    inventory,
    items,
    levels,
    monsters,
    picks,
    roster,
    rulings,
    search,
    srd,
)
from glitnir_mcp.actions import Action, Request
from glitnir_mcp.campaign import Campaign, ScoreMethod
from glitnir_mcp.dice import new_rng, roll
from glitnir_mcp.errors import GameError
from glitnir_mcp.limits import Limits
from glitnir_mcp.maps import MapName
from glitnir_mcp.sheets import belongings, full_sheet
from glitnir_mcp.store import Listed, Row, Store, code_key

if TYPE_CHECKING:
    from glitnir_mcp.meaning import Meaning

_LOGGER = logging.getLogger("glitnir_mcp")

_INSTRUCTIONS = """\
You are the storyteller. This server is the rules referee for fifth edition
(SRD 5.2): it rolls every die, does the arithmetic and remembers the characters.

- Never invent a roll, a hit, damage or a character's Hit Points. Call a tool, then tell the
  story around its result.
{start}
- add_character for each hero. The sheet lists what is still to choose: the player chooses.
  Look names up with search_srd when you are unsure of one.
- level_up when a character gains a level. It lists the choices the level brings, and the
  player makes each one.
- make_check for skill checks, ability checks and saving throws. You choose the DC.
- find_monsters finds a foe by its name or by what it is. create_monster makes one of your own
  from an SRD stat block: do it before the fight, so that the rules play it.
- For a fight: start_fight with the map that fits the place, then one fight_action for each
  thing a character does. Monsters, death saves and turn order are played for you, and each
  reply says whose turn it is. Let the player choose for their own character.
- Outside a fight: change_hp for traps, falls and healing, take_rest for rests, roll_dice for
  anything else. When a character casts a spell or uses an item such as a potion, call
  cast_or_use first: only that takes the slot or the item off the sheet.
- Treasure, shopping and gifts: change_inventory, for every item and coin that changes hands.
  A thing is on the sheet only if a tool put it there. find_items finds what exists by its name
  or by what it does, with prices: look there first. create_item makes a new item that works in
  the rules: when you invent a treasure, make it there first, then give it.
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
_START_WITH_A_CODE = """\
- Start with start_campaign, or get_campaign when the player has a code. Every campaign tool
  takes that code. Give the code to the player: it is the only way back to the campaign."""
_START_WITH_AN_ACCOUNT = """\
- Rules questions and dice need no account. A campaign is saved to the player's account, and
  the first tool that needs one asks them to sign in.
- Start with list_campaigns when the player wants to continue, or start_campaign for a new
  story. Every campaign tool takes the campaign's code, which list_campaigns shows."""

_CODE = Annotated[str, Field(description="The campaign code.", max_length=64)]
# Every argument has a size limit. The arguments are read before a call is counted, so
# without one a single call can keep the server busy for seconds.
_NAME = Annotated[str, Field(max_length=80)]
_DICE = Annotated[str, Field(max_length=200)]
_COUNTS = dict[_NAME, Annotated[int, Field(ge=1, le=100)]]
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
        # What the last call on this connection left.
        srd.use_items(())
        srd.use_monsters(())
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


def _use_homebrew(campaign: Campaign) -> None:
    items.use(campaign.items)
    monsters.use(campaign.monsters)


def _named(name: str, lost: str | None, tool: str) -> str:
    if lost is None:
        return name
    return f"{name} (out of use: the SRD no longer has {lost}. Make it anew with {tool})"


class _Tools:
    """The tools. A method's docstring is the description the assistant reads."""

    def __init__(self, store: Store, limits: Limits, meaning: Meaning | None) -> None:
        self._store = store
        self._limits = limits
        self._meaning = meaning
        # Searches wait for each other. In the shared threads, a crowd of them would hold up
        # what else runs there, such as the sign-in.
        self._searching = ThreadPoolExecutor(max_workers=1, thread_name_prefix="search")
        # Reading homebrew for them takes far longer, so it has a thread to itself.
        self._reading = ThreadPoolExecutor(max_workers=1, thread_name_prefix="read")

    def _open(self, code: str) -> Row:
        row = self._load(code)
        _use_homebrew(row.campaign)
        return row

    def _load(self, code: str) -> Row:
        self._limits.call("campaign", code_key(code))
        return self._store.load(code)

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
        parts += [full_sheet(c) for c in state.characters] or [
            "No characters yet. Add one with add_character."
        ]
        if state.items:
            names = ", ".join(_named(i.name, items.lost(i), "create_item") for i in state.items)
            parts.append(f"Homebrew items (read one with find_items): {names}.")
        if state.monsters:
            names = ", ".join(
                _named(m.name, monsters.lost(m), "create_monster") for m in state.monsters
            )
            parts.append(f"Homebrew monsters (read one with find_monsters): {names}.")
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
            dict[_NAME, Annotated[int, Field(ge=1, le=20)]],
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
                description="All six, as str, dex, con, int, wis, cha, before every increase, also "
                "before Primal Champion and Body and Mind, which are added for you."
            ),
        ],
        score_method: Annotated[
            ScoreMethod,
            BeforeValidator(lambda said: srd.key(said) if isinstance(said, str) else said),
            Field(description="How the scores were made. It is checked."),
        ],
        subclass: Annotated[
            _NAME | None,
            Field(description="From level 3: the SRD has one subclass for each class."),
        ] = None,
        background: Annotated[
            _NAME | None, Field(description="acolyte, criminal, sage or soldier.")
        ] = None,
        equipment: Annotated[
            list[_NAME] | None,
            Field(
                description="Everything carried, one entry per copy. Armor and a Shield listed "
                "here are worn. With `replaces`, leave it out to keep what they carry.",
                max_length=60,
            ),
        ] = None,
        gold: Annotated[
            float | None,
            Field(
                description="Gold Pieces at the start. The reply lists what the class and the "
                "background give.",
                ge=0,
                le=1_000_000,
                allow_inf_nan=False,
            ),
        ] = None,
        spells: Annotated[
            list[_NAME] | None,
            Field(
                description="Every cantrip and prepared spell the player chose. Those that come "
                "by themselves are added. Those of Mystic Arcanum and other features go in "
                "`choices`.",
                max_length=80,
            ),
        ] = None,
        spellbook: Annotated[
            list[_NAME] | None,
            Field(
                description="A Wizard's whole book: 6 level 1 spells, then 2 for each level.",
                max_length=100,
            ),
        ] = None,
        choices: Annotated[
            list[Annotated[str, Field(max_length=200)]] | None,
            Field(
                description="Picks, one entry each: `skill:athletics`, `expertise:stealth`, "
                "`mastery:longsword` for each kind of weapon mastered, "
                "`background:strength+2,constitution+1`, `asi:fighter:4:strength+2`, "
                "`feat:fighter:6:grappler:strength+1`, "
                "`magic-initiate:cleric:wis:guidance,sacred-flame:guiding-bolt`, "
                "`dr:fire` for a Dragonborn's ancestry, `form:wolf` for a Wild Shape form, "
                "`affinity:fire` for Elemental Affinity, `land:arid` for Circle of the Land, "
                "`lineage-ability:wisdom` for the spells of an elf, gnome or tiefling, "
                "`lineage:light` for a High Elf's other cantrip, or the name of an option a class "
                "offers, such as `defense` for a Fighting Style. Spells that a feature gives: "
                "`arcanum:eyebite` (Mystic Arcanum), "
                "`tome:guidance` (Pact of the Tome), `discovery:fireball` (Magical Discoveries), "
                "`spell-mastery:magic-missile` and `signature-spell:fireball`.",
                max_length=80,
            ),
        ] = None,
        attuned_items: Annotated[
            list[_NAME] | None,
            Field(description="Magic items the character is attuned to.", max_length=4),
        ] = None,
        hit_points: Annotated[
            Literal["fixed", "rolled"],
            Field(description="After level 1. Rolled only if the player asks: the server rolls."),
        ] = "fixed",
        house_rule: Annotated[
            str | None,
            Field(
                description="Only if the table wants what the rules refused: its rule, in a "
                "sentence. The campaign shows it.",
                max_length=200,
            ),
        ] = None,
        replaces: Annotated[
            _NAME | None,
            Field(
                description="The character this one takes the place of, to correct a mistake. Give "
                "every choice again: the new version starts at full Hit Points and keeps only the "
                "belongings. For a new level call level_up."
            ),
        ] = None,
    ) -> str:
        """Add a player's character. The rules work out Hit Points, Armor Class, proficiencies,
        spell slots and features from the choices given. The sheet that comes back lists what is
        still to choose: ask the player, then call again with every choice and `replaces`. They
        can also play unfinished."""
        row = self._open(campaign)
        engine_choices, own_picks = picks.split(choices or [])
        build = creation.resolve_build(
            species=species,
            class_levels=class_levels,
            ability_scores=ability_scores,
            subclass=subclass,
            background=background,
            equipment=equipment or [],
            attuned_items=attuned_items or [],
            choices=engine_choices,
        )
        text = creation.add(
            row.campaign,
            name=name,
            build=build,
            score_method=score_method,
            spells=spells or [],
            book=spellbook or [],
            own_picks=own_picks,
            gold=gold,
            hit_points=hit_points,
            house_rule=house_rule,
            replaces=replaces,
            rng=new_rng(),
        )
        self._store.save(row)
        return text

    async def level_up(
        self,
        campaign: _CODE,
        character: _NAME,
        class_name: Annotated[
            str | None,
            Field(
                description="The class that gains the level. Needed with several classes, or to "
                "take up a new one (multiclassing).",
                max_length=80,
            ),
        ] = None,
        subclass: Annotated[_NAME | None, Field(description="At class level 3.")] = None,
        choices: Annotated[
            list[Annotated[str, Field(max_length=200)]] | None,
            Field(description="The new picks, written as the refusal shows them.", max_length=40),
        ] = None,
        spells: Annotated[
            list[_NAME] | None,
            Field(description="Only the new cantrips and prepared spells.", max_length=40),
        ] = None,
        spellbook: Annotated[
            list[_NAME] | None,
            Field(description="Spells a Wizard adds to the book.", max_length=60),
        ] = None,
        swaps: Annotated[
            dict[_NAME, _NAME] | None,
            Field(
                description='What the player trades, old to new: {"light": "mending"}. At each '
                "new level, one of each: a cantrip (Bard, Cleric, Druid, Sorcerer, Warlock), a "
                "prepared spell (Bard, Sorcerer, Warlock), a Metamagic option, an Eldritch "
                "Invocation, an arcanum, a Magical Discovery, a Magic Initiate spell, or a "
                "Fighter's Fighting Style.",
                max_length=6,
            ),
        ] = None,
        hit_points: Annotated[
            Literal["fixed", "rolled"],
            Field(description="Rolled only if the player asks for it: the server rolls the die."),
        ] = "fixed",
        house_rule: Annotated[
            str | None,
            Field(
                description="Only if the table wants a pick beyond what the level brings: its "
                "rule, in a sentence.",
                max_length=200,
            ),
        ] = None,
    ) -> str:
        """Raise a character by one level. Everything they have stays: belongings, money, wounds,
        spent slots and uses. When the level brings choices, the first call is refused and lists
        each one with its options. Ask the player, then call again with all of them. Offer the
        swaps too. Not during a fight."""
        row = self._open(campaign)
        text = levels.level_up(
            row.campaign,
            character,
            class_name=class_name,
            subclass=subclass,
            choices=choices or [],
            spells=spells or [],
            book=spellbook or [],
            swaps=swaps or {},
            hit_points=hit_points,
            house_rule=house_rule,
            rng=new_rng(),
        )
        self._store.save(row)
        return text

    # ── rules ────────────────────────────────────────────────────────────────

    async def search_srd(
        self,
        query: Annotated[
            str | None,
            Field(
                description="A name, or words that say what it is, such as `undead life drain`. "
                "A Challenge Rating goes in min_cr and max_cr. Optional with a monster filter.",
                max_length=80,
            ),
        ] = None,
        category: Annotated[srd.Category | None, Field(description="Search only here.")] = None,
        creature_type: Annotated[
            CreatureType | None, Field(description="Only monsters of this type.")
        ] = None,
        min_cr: Annotated[
            float | None,
            Field(description="Only monsters of at least this CR. 0.25 is CR 1/4.", ge=0, le=30),
        ] = None,
        max_cr: Annotated[
            float | None, Field(description="Only monsters of at most this CR.", ge=0, le=30)
        ] = None,
    ) -> str:
        """Search the SRD 5.2 rules: spells, monsters, items, conditions, classes, species,
        backgrounds, feats and features. It reads each entry in full, a monster's senses, speeds
        and actions too, and puts the best match first. Use the words the rules use, such as
        unconscious for asleep. Returns names to pass to the other tools. A campaign's homebrew
        is in find_items and find_monsters."""
        # In a thread, so that the other players' calls go on meanwhile.
        looked = functools.partial(
            search.search,
            query or "",
            category,
            creature_type=creature_type,
            min_cr=min_cr,
            max_cr=max_cr,
            meaning=self._meaning,
        )
        return await asyncio.get_running_loop().run_in_executor(self._searching, looked)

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
            _DICE, Field(description="Such as 2d6+3, d20 or 4d6kh3 (keep the 3 highest).")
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
            _NAME,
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
        amount: Annotated[_DICE, Field(description="Dice or a number: 2d6, 1d8+3, 7.")],
        damage_type: Annotated[
            _NAME | None,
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
        """Cast a spell or use an item outside a fight: a heal, a potion, Detect Magic, a scroll.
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
        return f"{text}\n{belongings(who)}"

    async def find_items(
        self,
        campaign: _CODE,
        query: Annotated[
            str | None,
            Field(
                description="A name, or words that say what it is, such as `a blade that burns`.",
                max_length=80,
            ),
        ] = None,
        kind: items.Kind | None = None,
        rarity: items.Rarity | None = None,
        max_price_gp: Annotated[
            float | None, Field(ge=0, le=1_000_000, allow_inf_nan=False)
        ] = None,
    ) -> str:
        """Browse the items of this world: about 540 from the SRD and this campaign's homebrew,
        with rarity and price. Use it to stock a shop, to find a treasure by what it is or does, or
        with an item's name to read it in full. Look here before you make an item."""
        state = self._open(campaign).campaign
        return await self._look_through(
            functools.partial(
                browsing.item_shelf,
                state.items,
                kind=kind,
                rarity=rarity,
                max_price=max_price_gp,
            ),
            query,
        )

    async def _look_through(self, shelf_of: Callable[[], browsing.Shelf], query: str | None) -> str:
        # In threads, so that the other players' calls go on meanwhile. They need this call's
        # context, which holds the campaign's homebrew.
        run, context = asyncio.get_running_loop().run_in_executor, contextvars.copy_context()
        shelf = await run(self._searching, context.run, shelf_of)
        named = await run(self._searching, context.run, browsing.by_name, shelf, query)
        if named is not None:
            return named
        if self._meaning is not None:
            # One at a time, so that a campaign with much homebrew lets others go between.
            for entry in self._meaning.unread(shelf.homebrew):
                await run(self._reading, self._meaning.read, entry)
        return await run(
            self._searching,
            functools.partial(
                context.run, browsing.by_description, shelf, query or "", self._meaning
            ),
        )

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
            dict[_NAME, Annotated[int, Field(ge=1, le=30)]] | None,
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
            _NAME | None, Field(description="An SRD spell it casts, at its lowest level.")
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

    # ── monsters ─────────────────────────────────────────────────────────────

    async def find_monsters(
        self,
        campaign: _CODE,
        query: Annotated[
            str | None,
            Field(
                description="A name, or words that say what it is, such as `drains life`.",
                max_length=80,
            ),
        ] = None,
        creature_type: CreatureType | None = None,
        max_cr: Annotated[
            float | None,
            Field(
                description="Challenge Rating at most this: 0.25, 3. Leaves out homebrew "
                "without a rating.",
                ge=0,
                le=30,
            ),
        ] = None,
    ) -> str:
        """Browse the monsters of this world: about 340 from the SRD and this campaign's
        homebrew, the strongest first. Use it to find a foe by what it is or does, or with a
        monster's name to read its stat block in full."""
        state = self._open(campaign).campaign
        return await self._look_through(
            functools.partial(
                browsing.monster_shelf, state.monsters, creature_type=creature_type, max_cr=max_cr
            ),
            query,
        )

    async def create_monster(
        self,
        campaign: _CODE,
        name: Annotated[str, Field(max_length=monsters.MAX_NAME)],
        description: Annotated[
            str,
            Field(
                description="How it looks and acts, and any power the other fields can't give. "
                "You tell and apply that yourself.",
                max_length=1000,
            ),
        ],
        based_on: Annotated[
            _NAME,
            Field(
                description="The SRD monster it starts from: wolf, ogre. It keeps all you don't "
                "change, its Proficiency Bonus and size included."
            ),
        ],
        creature_type: CreatureType | None = None,
        hit_points: Annotated[int | None, Field(ge=1, le=monsters.MAX_HIT_POINTS)] = None,
        armor_class: Annotated[int | None, Field(ge=5, le=25)] = None,
        speeds: Annotated[
            dict[Literal["walk", "fly"], Annotated[int, Field(ge=0, le=150, multiple_of=5)]] | None,
            Field(description='In feet: {"walk": 40, "fly": 60}. 0 takes one away.', max_length=2),
        ] = None,
        ability_scores: Annotated[
            dict[_NAME, Annotated[int, Field(ge=1, le=30)]] | None,
            Field(
                description='The scores that differ: {"strength": 19}. Its attacks, saving throws '
                "and most DCs follow. Hit Points and Armor Class stay.",
                max_length=6,
            ),
        ] = None,
        saving_throws: Annotated[
            list[monsters.Ability] | None,
            Field(description="Every ability it is proficient in saving with.", max_length=6),
        ] = None,
        damage_resistances: Annotated[
            list[_NAME] | None, Field(max_length=monsters.MAX_RESISTANCES)
        ] = None,
        damage_immunities: Annotated[
            list[_NAME] | None, Field(max_length=monsters.MAX_IMMUNITIES)
        ] = None,
        damage_vulnerabilities: Annotated[list[_NAME] | None, Field(max_length=13)] = None,
        condition_immunities: Annotated[list[ConditionType] | None, Field(max_length=15)] = None,
        traits: Annotated[
            list[monsters.Trait] | None, Field(description="Traits to add.", max_length=4)
        ] = None,
        regeneration: Annotated[
            int | None,
            Field(description="Hit Points it regains at the start of each turn.", ge=1, le=30),
        ] = None,
        attacks: Annotated[
            list[monsters.Attack] | None,
            Field(
                description="Every attack it makes, in place of the base's attacks and "
                "Multiattack. It makes them all each turn. If some are melee and some ranged, "
                "it makes as many as they add up to, each with any that reaches.",
                min_length=1,
                max_length=4,
            ),
        ] = None,
        save_effects: Annotated[
            list[monsters.SaveEffect] | None,
            Field(
                description="Breath weapons and the like, in place of the base's, Legendary "
                "Actions with a saving throw included. [] for none.",
                max_length=3,
            ),
        ] = None,
        without: Annotated[
            list[_NAME] | None,
            Field(
                description="Traits and other actions of the base it doesn't have: Spellcasting.",
                max_length=20,
            ),
        ] = None,
    ) -> str:
        """Make a homebrew monster for this campaign from an SRD stat block and your changes: a
        frost wolf, an ogre king. Read the base first with find_monsters. A list you give
        replaces the base's. What you set here works in fights. A power that is only in the
        description, such as a condition its bite causes, is yours to apply. The same name again
        makes it anew, with every change you want. Then start_fight takes it by name."""
        row = self._open(campaign)
        monster = monsters.design(
            name=name,
            description=description,
            based_on=based_on,
            creature_type=creature_type,
            hit_points=hit_points,
            armor_class=armor_class,
            speeds=speeds or {},
            ability_scores=ability_scores or {},
            saving_throws=saving_throws,
            damage_resistances=damage_resistances,
            damage_immunities=damage_immunities,
            damage_vulnerabilities=damage_vulnerabilities,
            condition_immunities=condition_immunities,
            traits=traits or [],
            regeneration=regeneration,
            attacks=attacks,
            save_effects=save_effects,
            without=without or [],
        )
        verb = monsters.add(row.campaign, monster)
        self._store.save(row)
        return f"{verb}: {monsters.sheet(monster)}"

    async def remove_monster(
        self, campaign: _CODE, name: Annotated[str, Field(max_length=80)]
    ) -> str:
        """Remove a homebrew monster from this campaign for good. Not while it is in a fight."""
        row = self._open(campaign)
        removed = monsters.remove(row.campaign, name)
        self._store.save(row)
        return f"Removed {removed} from this campaign."

    # ── rests ────────────────────────────────────────────────────────────────

    async def take_rest(
        self,
        campaign: _CODE,
        kind: Literal["short", "long"],
        hit_dice: Annotated[
            dict[_NAME, Annotated[int, Field(ge=0, le=20)]] | None,
            Field(
                description="Short Rest only: how many Hit Point Dice each character spends to "
                'heal, such as {"Brom": 2}. Ask the players.',
                max_length=6,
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
                description='One entry per monster: ["goblin warrior", "goblin warrior", "ogre"]. '
                "SRD monsters, or ones from create_monster.",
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
        """Start a fight against monsters. Rolls Initiative and plays any monster that acts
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
                "is aimed at, the first; beams and rays go round the names in turn. For move: "
                "the creature to go to.",
                max_length=20,
            ),
        ] = None,
        weapon: Annotated[
            _NAME | None,
            Field(
                description="For attack: a carried weapon, or unarmed-strike. For Magic Weapon: "
                "the weapon it goes on."
            ),
        ] = None,
        spell: Annotated[
            _NAME | None,
            Field(
                description="For cast_spell. For attack: the Spiritual Weapon that strikes again."
            ),
        ] = None,
        slot_level: Annotated[
            int | None,
            Field(
                description="To cast at a higher level. Left out: the lowest slot that will do.",
                ge=1,
                le=9,
            ),
        ] = None,
        item: Annotated[_NAME | None, Field(description="For use_item.")] = None,
        feature: Annotated[
            _NAME | None, Field(description="For use_feature, such as second-wind or rage.")
        ] = None,
        option: Annotated[
            _NAME | None,
            Field(
                description="Which way to use a feature, item or spell that has several: Enlarge "
                "or Reduce, the ability of Hex."
            ),
        ] = None,
        amount: Annotated[
            int | None,
            Field(
                description="Points from a pool (Lay on Hands), or charges of an item.",
                ge=1,
                le=1000,
            ),
        ] = None,
        damage_type: Annotated[
            _NAME | None, Field(description="When a feature lets the user choose it.")
        ] = None,
        form: Annotated[
            _NAME | None, Field(description="The Beast, for Wild Shape or Polymorph.")
        ] = None,
        cell: Annotated[
            _NAME | None, Field(description="For move: a map cell, column,row, such as 7,5.")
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
            _DICE | None,
            Field(description="For damage and healing: the dice to roll, such as 2d6."),
        ] = None,
        damage_type: Annotated[_NAME | None, Field(description="For damage, such as fire.")] = None,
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


class _AccountTools(_Tools):
    """The tools of a server where each campaign belongs to an account."""

    def _account(self) -> str:
        """The account that calls. The gate in front of the server has asked for it already:
        this is the second lock, for a call the gate let through by mistake."""
        token = get_access_token()
        if token is None or not token.subject:
            raise GameError("This tool needs an account. Ask the player to sign in, then retry.")
        self._limits.call("account", token.subject)
        return token.subject

    def _load(self, code: str) -> Row:
        return self._store.load(code, self._account())

    async def start_campaign(
        self, name: Annotated[str, Field(description="A name for the story.", max_length=80)]
    ) -> str:
        """Begin a new campaign, saved to the player's account. Returns its code, which the
        other campaign tools take. Each campaign of an account has a name of its own."""
        title = sanitize_name(name) or "Untitled campaign"
        code = self._store.create(Campaign(name=title), self._account())
        return (
            f"Campaign {title!r} is ready and saved to the player's account. Its code is {code}\n"
            "In a later chat, list_campaigns finds it again. Next: add_character for each hero."
        )

    async def list_campaigns(self) -> str:
        """List the campaigns on the player's account, the last played first: name, code,
        heroes and whether a fight is running. Call it when the player wants to continue."""
        saved = self._store.listed(self._account())
        if not saved:
            return (
                "This account has no campaigns. Begin one with start_campaign. If the player "
                "expected to find one, it may be on another account: they disconnect this "
                "server in their app's settings, connect it again and sign in with that one."
            )
        return "\n".join(_campaign_line(campaign) for campaign in saved)

    async def delete_campaign(
        self,
        campaign: _CODE,
        name: Annotated[
            str, Field(description="The campaign's exact name, as a check.", max_length=80)
        ],
    ) -> str:
        """Delete a campaign for good, with its characters. Ask the player first, naming the
        campaign, and call this only after they say yes."""
        gone = self._store.delete(campaign, self._account(), name=name)
        return f"Campaign {gone!r} is deleted."


def _campaign_line(campaign: Listed) -> str:
    heroes = ", ".join(campaign.heroes) or "no heroes yet"
    fight = " A fight is running." if campaign.fighting else ""
    return (
        f"{campaign.name!r}, code {campaign.code}: {heroes}.{fight} "
        f"Last played {campaign.played} UTC."
    )


_TOOLS: tuple[tuple[str, str, ToolAnnotations], ...] = (
    ("start_campaign", "Start a campaign", _ADD),
    ("get_campaign", "Show a campaign", _LOOK),
    ("add_character", "Add a character", _CHANGE),
    ("level_up", "Gain a level", _CHANGE),
    ("search_srd", "Search the rules", _LOOK),
    ("get_srd_entry", "Read a rules entry", _LOOK),
    ("roll_dice", "Roll dice", _LOOK),
    ("make_check", "Make a check or save", _LOOK),
    ("change_hp", "Damage or heal a character", _CHANGE),
    ("cast_or_use", "Cast a spell or use an item", _CHANGE),
    ("change_inventory", "Change what a character owns", _CHANGE),
    ("find_items", "Find items", _LOOK),
    ("create_item", "Make a new item", _CHANGE),
    ("find_monsters", "Find monsters", _LOOK),
    ("create_monster", "Make a new monster", _CHANGE),
    ("remove_monster", "Remove a homebrew monster", _CHANGE),
    ("take_rest", "Take a rest", _CHANGE),
    ("start_fight", "Start a fight", _CHANGE),
    ("fight_action", "Act in a fight", _CHANGE),
    ("end_fight", "End a fight", _CHANGE),
    ("make_ruling", "Overrule the rules", _CHANGE),
)
_ACCOUNT_TOOLS = (
    ("list_campaigns", "List the campaigns", _LOOK),
    ("delete_campaign", "Delete a campaign", _CHANGE),
)


def create_server(
    store: Store,
    limits: Limits | None = None,
    *,
    accounts: bool = False,
    meaning: Meaning | None = None,
) -> MCPServer:
    """The server over ``store``. Without ``limits`` calls are not counted, as
    suits one player's own machine. With ``accounts`` a campaign opens only for the
    account that began it, and ``signin.add_sign_in`` must say whose call it is. Without
    ``meaning`` the searches go by words alone."""
    server = MCPServer(
        "glitnir",
        title="Glitnir",
        description="A fifth edition (SRD 5.2) rules referee: dice, checks, characters, fights.",
        instructions=_INSTRUCTIONS.format(
            start=_START_WITH_AN_ACCOUNT if accounts else _START_WITH_A_CODE
        ),
        website_url="https://tapestria.github.io/nat20/mcp/",
        version=__version__,
        log_level=None,
    )
    tools = (_AccountTools if accounts else _Tools)(store, limits or Limits.none(), meaning)
    for name, title, hints in (*_TOOLS, *(_ACCOUNT_TOOLS if accounts else ())):
        method = getattr(tools, name)
        server.tool(
            name=name,
            title=title,
            description=" ".join((inspect.getdoc(method) or "").split()),
            annotations=hints,
            structured_output=False,
        )(_logged(method))
    return server


__all__ = ["create_server"]
