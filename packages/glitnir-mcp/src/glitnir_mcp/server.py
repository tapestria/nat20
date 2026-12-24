"""The MCP server: twenty-two tools over the campaign store and the rules, and two more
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
    checks,
    creation,
    fights,
    homebrew,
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
from glitnir_mcp.actions import Action, Request, why_not_in_a_fight
from glitnir_mcp.allowance import Allowance
from glitnir_mcp.arguments import CheckedServer, only_known
from glitnir_mcp.campaign import Campaign, ScoreMethod
from glitnir_mcp.dice import new_rng, roll
from glitnir_mcp.errors import GameError
from glitnir_mcp.limits import Limits
from glitnir_mcp.maps import MapName
from glitnir_mcp.sheets import belongings, full_sheet
from glitnir_mcp.store import FullError, Listed, OnAccount, Row, Saved, Store, code_key

if TYPE_CHECKING:
    from glitnir_mcp.meaning import Meaning

_LOGGER = logging.getLogger("glitnir_mcp")

_INSTRUCTIONS = """\
Glitnir keeps the rules side of a fifth edition (SRD 5.2) game that the assistant narrates. The
server rolls the dice, does the arithmetic and saves the characters. Hit Points, spell slots,
money and belongings change only through its tools, and the replies hold the results.

- Rules and dice: search_srd, get_srd_entry and roll_dice need no campaign.
{start}
- Characters: add_character makes one, level_up gives it a level. Both list the choices that are
  left for the player.
- Checks: make_check rolls skill checks, ability checks and saving throws for heroes and monsters,
  against a DC or against another creature.
- Fights: start_fight sets the map and rolls Initiative, and each fight_action is one thing a
  character does. The server plays the monsters, the death saves and the turn order. A reply tells
  what happened in order, whose turn it is, and when a Reaction waits for a player's answer.
- Outside a fight: change_hp for damage and healing, take_rest for rests, and cast_or_use, which
  takes the spell slot or the used-up item off the sheet.
- Belongings: change_inventory moves items and coins. find_items and find_monsters show what
  exists, by name or by what it is. create_item and create_monster make homebrew that the rules
  play.
- Rulings: make_ruling is the game master's own decision in a fight, for a rule the server says it
  doesn't apply or an event no rule covers, such as a falling chandelier.

This work includes material from the System Reference Document 5.2 ("SRD 5.2") by Wizards of the
Coast LLC, available at https://www.dndbeyond.com/srd. The SRD 5.2 is licensed under the Creative
Commons Attribution 4.0 International License, available at
https://creativecommons.org/licenses/by/4.0/legalcode. The text has been adapted. This
server is not affiliated with or endorsed by Wizards of the Coast.
"""
_START_WITH_A_CODE = """\
- Campaigns: start_campaign gives a code, which every campaign tool takes. For the player it is
  the only way back to the campaign, and get_campaign shows what is saved."""
_START_WITH_AN_ACCOUNT = """\
- Campaigns are saved to the player's account: the first tool that needs it asks them to sign in.
  list_campaigns shows the code of each, which every campaign tool takes, and start_campaign
  begins a new one.
- Homebrew items and monsters are kept on the account too. One marked "another campaign" was made
  for another story, and joins this one when a character gets it or a fight starts with it."""

_CODE = Annotated[str, Field(description="The campaign code.", max_length=64)]
# Every argument has a size limit. The arguments are read before a call is counted, so
# without one a single call can keep the server busy for seconds.
_NEW_NAME = Annotated[str, Field(max_length=80)]
# Room for a new name with the mark that lists put after it.
_MARKED = 110
_NAME = Annotated[str, Field(max_length=_MARKED)]
_NAMES = Annotated[list[_NAME], Field(min_length=1, max_length=checks.MAX_CREATURES)]
_DICE = Annotated[str, Field(max_length=200)]
_SOURCE = Annotated[
    browsing.Source | None,
    Field(description="Only the SRD's or only homebrew. Both, if left out."),
]
_COUNTS = dict[_NAME, Annotated[int, Field(ge=1, le=100)]]
_LOOK = ToolAnnotations(read_only_hint=True, open_world_hint=False)
_ADD = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
_CHANGE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)

# The same call again leaves everything as the first one did.
_CHANGE_ONCE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
)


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


def _named(name: str, lost: str | None, tool: str) -> str:
    if lost is None:
        return name
    return f"{name} (out of use: the SRD no longer has {lost}. Make it anew with {tool})"


def _shared(row: Row, name: str, verb: str, on_account: OnAccount) -> str:
    """What becomes of a thing outside the campaign it was made or changed in."""
    if row.owner is None:
        return ""
    if on_account == "other":
        return (
            f"\nThe player's account has a different {name}, from another campaign, and keeps it. "
            "This one is for this campaign alone."
        )
    if on_account == "none":
        return "\nThe player's account is full, so it is changed in this campaign alone."
    if verb == "Made":
        return "\nIt is kept on the player's account too: their other campaigns can use it."
    return (
        "\nIt is changed on the player's account too. Another campaign that has it keeps it as it "
        "was."
    )


def _removed(kind: homebrew.Kind, name: str, on_account: OnAccount) -> str:
    if on_account == "none":
        return f"Removed {name} from this campaign."
    if on_account == "other":
        return (
            f"Removed {name} from this campaign. The player's account keeps a different {name}, "
            f"from another campaign: find_{kind}s shows it, and remove_{kind} removes it too."
        )
    return (
        f"Removed {name} from this campaign and the player's account. Another campaign that has "
        "it keeps it."
    )


def _brought(saved: Saved) -> str:
    """That a name led to homebrew of another story, which the caller may not have meant."""
    if not saved.brought:
        return ""
    several = len(saved.brought) > 1
    return (
        f"\n{', '.join(saved.brought)} {'come' if several else 'comes'} from another of the "
        f"player's campaigns and {'are' if several else 'is'} now in this one too. Ask the player "
        f"whether {'they belong' if several else 'it belongs'} in this story."
    )


class _Tools:
    """The tools. A method's docstring is the description the assistant reads."""

    def __init__(
        self, store: Store, limits: Limits, meaning: Meaning | None, allowance: Allowance
    ) -> None:
        self._store = store
        self._limits = limits
        self._allowance = allowance
        self._meaning = meaning
        # Searches wait for each other. In the shared threads, a crowd of them would hold up
        # what else runs there, such as the sign-in.
        self._searching = ThreadPoolExecutor(max_workers=1, thread_name_prefix="search")
        # Reading homebrew for them takes far longer, so it has a thread to itself.
        self._reading = ThreadPoolExecutor(max_workers=1, thread_name_prefix="read")

    def _open(self, code: str) -> Row:
        row = self._load(code)
        homebrew.use(row.campaign, row.library)
        return row

    def _load(self, code: str) -> Row:
        self._limits.call("campaign", code_key(code))
        return self._store.load(code)

    def _full(self, row: Row) -> str | None:
        """Why the owner of this campaign can't add a living character to it, or None."""
        most, living = self._allowance.living, row.campaign.living()
        if row.owner is None or most is None or len(living) < most:
            return None
        if not self._allowance.limited(row.owner):
            return None
        return self._allowance.no_character(row.owner, [c.name for c in living])

    # ── campaigns ────────────────────────────────────────────────────────────

    async def start_campaign(
        self, name: Annotated[str, Field(description="A name for the story.", max_length=80)]
    ) -> str:
        """Begin a new campaign. Returns its code, which opens the saved characters and any fight
        in progress. The code can't be recovered: the player needs to keep it."""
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
        uses, the homebrew, the rulings, and where a running fight stands."""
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
        name: _NEW_NAME,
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
                description='Class and level: {"fighter": 3}. Several classes go in the order they '
                "were taken.",
                min_length=1,
                max_length=12,
            ),
        ],
        ability_scores: Annotated[
            AbilityScoresModel,
            Field(
                description="All six, before every increase. The server adds Primal Champion and "
                "Body and Mind too."
            ),
        ],
        score_method: Annotated[
            ScoreMethod,
            BeforeValidator(lambda said: srd.key(said) if isinstance(said, str) else said),
            Field(description="How the scores were made. It is checked."),
        ],
        subclass: Annotated[
            _NAME | None,
            Field(description="From level 3. The SRD has one for each class."),
        ] = None,
        background: Annotated[
            _NAME | None, Field(description="acolyte, criminal, sage or soldier.")
        ] = None,
        equipment: Annotated[
            list[_NAME] | None,
            Field(
                description="Everything carried: one entry per copy, or `8 javelins`. Armor and "
                "a Shield listed here are worn. Left out with `replaces`: what they carry stays.",
                max_length=60,
            ),
        ] = None,
        gold: Annotated[
            float | None,
            Field(
                description="Gold Pieces at the start. The reply lists what class and background "
                "give.",
                ge=0,
                le=1_000_000,
                allow_inf_nan=False,
            ),
        ] = None,
        spells: Annotated[
            list[_NAME] | None,
            Field(
                description="Every cantrip and prepared spell the player chose from the class's "
                "list, which get_srd_entry shows with the class. Those that come by "
                "themselves are added. Those of Mystic Arcanum and other features go "
                "in `choices`.",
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
                "offers, such as `defense` for a Fighting Style, or its short name when only one "
                "fits: `protector`. Spells that a feature gives: "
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
            Field(description="After level 1: the fixed number, or a roll by the server."),
        ] = "fixed",
        house_rule: Annotated[
            str | None,
            Field(
                description="The table's own rule that allows what the rules refused, in a "
                "sentence. The campaign shows it.",
                max_length=200,
            ),
        ] = None,
        replaces: Annotated[
            _NAME | None,
            Field(
                description="The character this one takes the place of, to correct or finish it. "
                "Only the belongings stay: every choice is given again, and Hit Points "
                "are full. A new level comes from level_up."
            ),
        ] = None,
    ) -> str:
        """Add a player's character. The server works out Hit Points, Armor Class, proficiencies,
        spell slots and features from the choices given. The reply is the sheet, with what is still
        to choose. A second call with every choice and `replaces` finishes the character, who can
        also play unfinished."""
        row = self._open(campaign)
        # First, so that nobody chooses again for a character that can't be saved.
        place = creation.find_place(
            row.campaign, name, replaces, None if replaces else self._full(row)
        )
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
            place,
            build=build,
            score_method=score_method,
            spells=spells or [],
            book=spellbook or [],
            own_picks=own_picks,
            gold=gold,
            hit_points=hit_points,
            house_rule=house_rule,
            rng=new_rng(),
        )
        return f"{text}{_brought(self._store.save(row))}"

    async def level_up(
        self,
        campaign: _CODE,
        character: _NAME,
        class_name: Annotated[
            str | None,
            Field(
                description="The class that gains the level. Needed with several classes, or for a "
                "new one (multiclassing).",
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
            Field(description="The fixed number, or a roll by the server."),
        ] = "fixed",
        house_rule: Annotated[
            str | None,
            Field(
                description="The table's own rule that allows a pick beyond what the level brings, "
                "in a sentence.",
                max_length=200,
            ),
        ] = None,
    ) -> str:
        """Raise a character by one level. Belongings, money, wounds, spent slots and uses stay as
        they are. When the level brings choices, the first call is refused and lists each one with
        its options for the player, and what they may swap. The next call gives them all. Not
        during a fight."""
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
        """Search the SRD 5.2: spells, monsters, items, conditions, classes, species, backgrounds,
        feats, features, and rules such as grappling, cover, falling, resting or travel. Every
        entry is searched in full, and the best match comes first. Queries match English words,
        best those the rules use, such as unconscious for asleep. Returns names that the other
        tools take. Homebrew is in find_items and find_monsters."""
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
        condition and how it ends, a rule, a class with its list of spells."""
        return srd.entry_text(name, category)

    async def roll_dice(
        self,
        dice: Annotated[
            _DICE, Field(description="Such as 2d6+3, d20 or 4d6kh3 (keep the 3 highest).")
        ],
        reason: Annotated[str | None, Field(max_length=120)] = None,
    ) -> str:
        """Roll dice for what the other tools don't roll: a random table, ability scores, a check
        with a tool."""
        rolled = roll(dice, new_rng())
        label = f"{sanitize_name(reason, 120)}: " if reason else ""
        return f"{label}{rolled.total} = {rolled.working}"

    # ── between fights ───────────────────────────────────────────────────────

    async def make_check(
        self,
        campaign: _CODE,
        character: Annotated[
            _NAME | _NAMES,
            Field(
                description="Who rolls: a hero, an SRD monster or a homebrew one. Several names "
                "in a list roll one each."
            ),
        ],
        kind: checks.Kind,
        name: Annotated[
            _NAME,
            Field(description="The skill or the ability: stealth, dexterity."),
        ],
        dc: Annotated[
            int | None,
            Field(
                description="5 very easy, 10 easy, 15 medium, 20 hard, 25 very hard. To find "
                "someone who hid before: the total of their Stealth check.",
                ge=1,
                le=40,
            ),
        ] = None,
        advantage: bool = False,
        disadvantage: bool = False,
        ability: Annotated[
            _NAME | None,
            Field(description="With a skill: another ability than its own, such as strength."),
        ] = None,
        against: Annotated[
            _NAME | _NAMES | None,
            Field(
                description="Instead of dc: the hero or monster whose numbers set the DC, or "
                "several."
            ),
        ] = None,
        against_with: Annotated[
            _NAME | None,
            Field(
                description="What of theirs counts. Left out: `passive perception` for stealth, "
                "`influence` for the social skills, `stealth` for perception, a new roll. "
                "Otherwise `grapple` (also a shove or an escape), `spell` (their spell save DC), "
                "or the skill or ability they roll, such as athletics."
            ),
        ] = None,
        against_edge: Annotated[
            checks.Edge | None,
            Field(description="Theirs, on their roll or Passive Perception."),
        ] = None,
        bonus: Annotated[
            _DICE | None,
            Field(
                description="What a spell cast outside a fight adds to the roll: 1d4 for Guidance."
            ),
        ] = None,
    ) -> str:
        """Roll a skill check, ability check or saving throw for heroes or monsters, with the
        numbers of the sheet or stat block, against a `dc` or `against` another creature. Magic
        items and features count. Conditions and spells count in a fight; outside one they go in as
        advantage, disadvantage or `bonus`. The reply quotes what it left out. In a fight,
        fight_action hides, grapples, shoves and casts, and rolls for them."""
        return await checks.make(
            self._open(campaign).campaign,
            names=character,
            kind=kind,
            name=name,
            ability=ability,
            dc=dc,
            against=against,
            against_with=against_with,
            against_edge=against_edge,
            advantage=advantage,
            disadvantage=disadvantage,
            bonus=bonus,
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
        """Damage or heal a character: a trap, a fall, a healing spell. Rolls the amount and saves
        the new Hit Points. Not during a fight, where fight_action does it."""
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
        item: Annotated[_NAME | None, Field(description="Or the carried item to use.")] = None,
    ) -> str:
        """Cast a spell or use an item outside a fight: a heal, a potion, Detect Magic, a scroll.
        Takes the spell slot, the charge or the used-up item off the sheet and returns the rules
        text, not yet applied: change_hp records the healing or damage it gives. What lasts, such
        as Bless, doesn't count in a later fight. A spell cast as a Ritual spends nothing and needs
        no call."""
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
                '{"rope": 1, "potion of healing": 2}. SRD items or homebrew.',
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
                description="Every item they are attuned to from now on, at most 3. The Short Rest "
                "that attuning takes isn't checked.",
                max_length=4,
            ),
        ] = None,
    ) -> str:
        """Change what a character owns: loot, buying and selling, gifts, armor put on, money,
        attunement. Handing a thing over takes two calls, `lose` for one character and `gain` for
        the other. Not during a fight."""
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
        saved = self._store.save(row)
        return f"{text}\n{belongings(who)}{_brought(saved)}"

    async def find_items(
        self,
        campaign: _CODE,
        query: Annotated[
            str | None,
            Field(
                description="A name, or words that say what it is, such as `a blade that burns`.",
                max_length=_MARKED,
            ),
        ] = None,
        kind: items.Kind | None = None,
        rarity: items.Rarity | None = None,
        max_price_gp: Annotated[
            float | None, Field(ge=0, le=1_000_000, allow_inf_nan=False)
        ] = None,
        source: _SOURCE = None,
    ) -> str:
        """Browse the items of this world: about 540 from the SRD, magic items included, and the
        homebrew, which is marked, with rarity and price. An item's name shows it in full. Queries
        match English words and a homebrew's own name."""
        row = self._open(campaign)
        return await self._look_through(
            functools.partial(
                browsing.item_shelf,
                row.campaign.items,
                row.library.items,
                source=source,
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
        name: _NEW_NAME,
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
        """Make a homebrew item for this campaign: a magic weapon, a potion, a ring, a keepsake.
        What the fields set works in fights and checks. A power that is only in the description is
        story that the server doesn't apply. The same name again corrects the item.
        change_inventory gives it to someone."""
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
        before = homebrew.add_item(row.campaign, row.library, item)
        saved = self._store.save(row, made=item, before=before)
        verb = "Changed" if before else "Made"
        shared = _shared(row, item.name, verb, saved.on_account)
        spell = srd.lookup("spells", item.casts) if item.casts else None
        unusable = why_not_in_a_fight(spell) if spell else ""
        in_a_fight = f"\nNot for use in a fight: {unusable}" if unusable else ""
        return f"{verb}: {srd.item_text(item.slug)}{in_a_fight}{shared}"

    async def remove_item(self, campaign: _CODE, name: _NAME) -> str:
        """Remove a homebrew item for good, when the player wants it gone. Refused while a
        character has it."""
        row = self._open(campaign)
        item = homebrew.remove_item(row.campaign, row.library, name)
        saved = self._store.save(row, removed=item)
        return _removed("item", item.name, saved.on_account)

    # ── monsters ─────────────────────────────────────────────────────────────

    async def find_monsters(
        self,
        campaign: _CODE,
        query: Annotated[
            str | None,
            Field(
                description="A name, or words that say what it is, such as `drains life`.",
                max_length=_MARKED,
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
        source: _SOURCE = None,
    ) -> str:
        """Browse the monsters of this world: about 340 from the SRD, the strongest first, and the
        homebrew, which is marked. A monster's name shows its stat block in full. Queries match
        English words and a homebrew's own name."""
        row = self._open(campaign)
        return await self._look_through(
            functools.partial(
                browsing.monster_shelf,
                row.campaign.monsters,
                row.library.monsters,
                source=source,
                creature_type=creature_type,
                max_cr=max_cr,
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
                description="How it looks and acts, and any power the other fields can't give.",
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
            list[Annotated[monsters.Attack, only_known(monsters.Attack)]] | None,
            Field(
                description="Every attack it makes, in place of the base's attacks and "
                "Multiattack. It makes them all each turn. If some are melee and some ranged, "
                "it makes as many as they add up to, each with any that reaches.",
                min_length=1,
                max_length=4,
            ),
        ] = None,
        save_effects: Annotated[
            list[Annotated[monsters.SaveEffect, only_known(monsters.SaveEffect)]] | None,
            Field(
                description="Breath weapons and the like, in place of the base's, Legendary "
                "Actions with a saving throw included. [] for none. It uses one when that is "
                "worth more than its attacks.",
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
        """Make a homebrew monster for this campaign from an SRD stat block, which find_monsters
        shows, and changes to it: a frost wolf, an ogre king. A list given replaces the base's.
        What the fields set works in fights. A power that is only in the description, such as a
        condition its bite causes, is story that the server doesn't apply. The same name again
        makes it anew, without the earlier changes. start_fight takes it by name."""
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
        before = homebrew.add_monster(row.campaign, row.library, monster)
        saved = self._store.save(row, made=monster, before=before)
        verb = "Changed" if before else "Made"
        shared = _shared(row, monster.name, verb, saved.on_account)
        return f"{verb}: {monsters.sheet(monster)}{shared}"

    async def remove_monster(self, campaign: _CODE, name: _NAME) -> str:
        """Remove a homebrew monster for good, when the player wants it gone. Refused while it is
        in a fight."""
        row = self._open(campaign)
        monster = homebrew.remove_monster(row.campaign, row.library, name)
        saved = self._store.save(row, removed=monster)
        return _removed("monster", monster.name, saved.on_account)

    # ── rests ────────────────────────────────────────────────────────────────

    async def take_rest(
        self,
        campaign: _CODE,
        kind: Literal["short", "long"],
        hit_dice: Annotated[
            dict[_NAME, Annotated[int, Field(ge=0, le=20)]] | None,
            Field(
                description="Short Rest only: how many Hit Point Dice each character spends to "
                'heal: {"Brom": 2}.',
                max_length=6,
            ),
        ] = None,
        characters: Annotated[
            list[_NAME] | None,
            Field(description="Who rests. Everyone who can, if left out.", max_length=6),
        ] = None,
    ) -> str:
        """Give characters a Short Rest (1 hour) or a Long Rest (8 hours): Hit Points, Hit Point
        Dice, spell slots and feature uses come back as the rules say. Not during a fight."""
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
            stable = f" {roster.WAKES}" if state.living() else ""
            raise GameError(
                f"Nobody can rest: a rest needs a living character with 1 HP or more.{stable}"
            )
        spend = {state.character(name).id: count for name, count in (hit_dice or {}).items()}
        if kind == "long" and any(spend.values()):
            raise GameError("A Long Rest gives everything back. Leave hit_dice out.")
        for idle in (c for c in state.characters if c.id in spend and c not in resting):
            raise GameError(
                roster.too_hurt_to_rest(idle) or f"{idle.name} is in hit_dice and not resting."
            )
        rng = new_rng()
        lines = [roster.rest(c, kind=kind, dice=spend.get(c.id, 0), rng=rng) for c in resting]
        self._store.save(row)
        if characters is None:
            lines += filter(None, map(roster.too_hurt_to_rest, state.living()))
        return "\n".join([f"{kind.title()} Rest.", *lines])

    # ── fights ───────────────────────────────────────────────────────────────

    async def start_fight(
        self,
        campaign: _CODE,
        monsters: Annotated[
            list[_NAME],
            Field(
                description='One entry per monster: ["goblin warrior", "goblin warrior", "ogre"]. '
                "SRD monsters or homebrew.",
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
                description="The battlefield closest to the scene. All but open-field have walls, "
                "cover or rough ground, and their own places to start."
            ),
        ] = "open-field",
        distance_ft: Annotated[
            int,
            Field(
                description="Open field only: how far apart the sides start. On the other maps "
                "foes can stand close enough to attack on their first turn.",
                ge=5,
                le=60,
            ),
        ] = 30,
        surprised: Annotated[
            Literal["party", "foes"] | None, Field(description="The side caught off guard.")
        ] = None,
    ) -> str:
        """Start a fight against monsters. Rolls Initiative and plays any monster that acts first.
        The reply says whose turn it is and where everyone stands."""
        row = self._open(campaign)
        text = await fights.start(
            row.campaign,
            monsters=monsters,
            characters=characters,
            distance=distance_ft,
            map_name=map,
            surprised=surprised,
        )
        return f"{text}{_brought(self._store.save(row))}"

    async def fight_action(
        self,
        campaign: _CODE,
        action: Action,
        character: Annotated[
            str | None,
            Field(
                description="Who acts: the one whose turn it is, or who is asked about a Reaction.",
                max_length=80,
            ),
        ] = None,
        targets: Annotated[
            list[_NAME] | None,
            Field(
                description="Who it is aimed at, by the name shown. An area lands on, or is "
                "aimed at, the first, or the `cell` when you name one, and must catch everyone "
                "named; beams and rays go round the names in turn. For move: the creature to "
                "go to. For Dimension Door: the friend who comes along.",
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
            _NAME | None,
            Field(
                description="A map cell, column,row, such as 7,5. For move and for a teleport "
                "(Misty Step): where to. For an area: the point it lands on (Fireball, Web), or "
                "one that a cone, a line or a cube from the caster should cover."
            ),
        ] = None,
        preview: Annotated[
            bool,
            Field(
                description="For a spell, an item or a feature with an area: say who it would "
                "catch, friends too, and do nothing yet."
            ),
        ] = False,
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
        spare: Annotated[
            list[_NAME] | None,
            Field(
                description="Whom an area leaves out, when the spell lets its caster choose or an "
                "Evoker has Sculpt Spells.",
                max_length=20,
            ),
        ] = None,
        willing: Annotated[
            list[_NAME] | None,
            Field(
                description="Friends whose players choose to fail their saving throw against it, "
                "such as one who wants to be Polymorphed.",
                max_length=20,
            ),
        ] = None,
    ) -> str:
        """Do one thing on the current character's turn, then play every monster until a character
        must choose again. The main action usually ends the turn, after its last attack: a move, a
        Bonus Action and free actions come before it. end_turn passes. A refused action costs
        nothing. When the reply says the fight waits for a player (Shield, Counterspell), react or
        no_reaction gives their answer. When the foes left only run away, end_fight closes the
        fight."""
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
                preview=preview,
                spare=None if spare is None else tuple(spare),
                willing=tuple(willing or ()),
            ),
        )
        self._store.save(row)
        return text

    async def end_fight(self, campaign: _CODE) -> str:
        """Close a fight early: the foes flee or surrender, or the party escapes. A fight one
        side wins closes by itself. Characters keep the Hit Points and slots they have left."""
        row = self._open(campaign)
        text = await fights.end(row.campaign)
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
                "apply. Left out when no rule covers the event.",
                max_length=_MARKED,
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
        """Change a creature in a fight by the game master's own decision: for a rule the server
        says it doesn't apply, or an event no rule covers. Never for damage, healing or a condition
        that a reply has told: that is applied. The server rolls the dice. A fight takes
        5, besides the end of a condition. Each is marked as a ruling in the reply and kept with
        the campaign, with its reason. It spends no action: when a hero's own action caused it,
        end_turn ends their turn. revive, only outside a fight, returns a dead character with 1 HP,
        for magic that raises the dead or a death that was a mistake."""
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
        """Begin a new campaign, saved to the player's account. Returns its code, which the other
        campaign tools take. Each campaign of an account has a name of its own."""
        title = sanitize_name(name) or "Untitled campaign"
        account = self._account()
        allowance = self._allowance
        limited = (allowance.campaigns, allowance.living) != (None, None) and allowance.limited(
            account
        )
        try:
            code = self._store.create(
                Campaign(name=title), account, most=allowance.campaigns if limited else None
            )
        except FullError as full:
            raise GameError(allowance.no_campaign(account, full.names)) from full
        ready = (
            f"Campaign {title!r} is ready and saved to the player's account. Its code is {code}\n"
            "In a later chat, list_campaigns finds it again. Next: add_character for each hero."
        )
        if limited and allowance.living is not None:
            characters = "character" if allowance.living == 1 else "characters"
            ready += (
                f" This campaign can have {allowance.living} living {characters}, companions who "
                "fight included, so plan the party with the player first."
            )
        return ready

    async def list_campaigns(self) -> str:
        """List the campaigns on the player's account, the last played first: name, code, heroes
        and whether a fight is running."""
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
        """Delete a campaign for good, with its characters, when the player has asked for it and
        confirmed it by name. Its homebrew stays on the player's account."""
        gone = self._store.delete(campaign, self._account(), name=name)
        return f"Campaign {gone!r} is deleted. Homebrew stays on the player's account."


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
    ("create_item", "Make a new item", _CHANGE_ONCE),
    ("remove_item", "Remove a homebrew item", _CHANGE),
    ("find_monsters", "Find monsters", _LOOK),
    ("create_monster", "Make a new monster", _CHANGE_ONCE),
    ("remove_monster", "Remove a homebrew monster", _CHANGE),
    ("take_rest", "Take a rest", _CHANGE),
    ("start_fight", "Start a fight", _CHANGE),
    ("fight_action", "Act in a fight", _CHANGE),
    ("end_fight", "End a fight", _CHANGE_ONCE),
    ("make_ruling", "Make a ruling", _CHANGE),
)
_ACCOUNT_TOOLS = (
    ("list_campaigns", "List the campaigns", _LOOK),
    ("delete_campaign", "Delete a campaign", _CHANGE_ONCE),
)


def create_server(
    store: Store,
    limits: Limits | None = None,
    *,
    accounts: bool = False,
    meaning: Meaning | None = None,
    allowance: Allowance | None = None,
) -> MCPServer:
    """The server over ``store``. Without ``limits`` calls are not counted, as
    suits one player's own machine. With ``accounts`` a campaign opens only for the
    account that began it, and ``signin.add_sign_in`` must say whose call it is. Without
    ``meaning`` the searches go by words alone. ``allowance`` limits what an account can
    keep, so it does nothing without ``accounts``."""
    server = CheckedServer(
        "glitnir",
        title="Glitnir: 5e Game Master Tools",
        description="A fifth edition (SRD 5.2) rules referee: dice, checks, characters, fights.",
        instructions=_INSTRUCTIONS.format(
            start=_START_WITH_AN_ACCOUNT if accounts else _START_WITH_A_CODE
        ),
        website_url="https://glitnir.tapestria.quest/",
        version=__version__,
        log_level=None,
    )
    tools = (_AccountTools if accounts else _Tools)(
        store, limits or Limits.none(), meaning, allowance or Allowance()
    )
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
