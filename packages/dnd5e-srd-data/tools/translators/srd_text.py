"""The SRD's own wording, put into upstream's documents before anything is read from them.

Foundry tags a document as SRD content, but its text is not always the SRD's: it has notes on
upstream's own app, words of the full books ("DM", "chapter 7"), slips of the keyboard, and
names and passages that Wizards left out of the SRD. Only the SRD's text is under CC-BY-4.0.
``srd_document`` mends what is the same everywhere and what ``CORRECTIONS`` names;
``check_corrections`` stops a regen when upstream's text no longer fits the table; and
``tests/test_srd_text.py`` holds the shipped data against a second transcription of the SRD.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from tools.translators.srd_gate import document_name

_SECTION = re.compile(r"<section\b[^>]*>.*?</section>", re.DOTALL)
#: What marks a section as a note on upstream's app. Other hidden sections are SRD text, such
#: as the curse of a Berserker Axe.
_APP_NOTE = re.compile(r'Foundry Note|<img src="icons/vtt-')

#: What is wrong in many documents, and what the SRD has in its place.
_EVERYWHERE: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(wrong), right)
    for wrong, right in (
        # Pages of the free rules and of the full books, which are not SRD text.
        (r"(?:<p>)?@Embed\[[^\]]*(?:free-rules-embed|hide-in-embed)[^\]]*\](?:</p>)?", ""),
        # Values that upstream's app fills in from its own character sheet.
        (r"<p><strong>Current [^<]*</strong>\s*\[\[lookup [^\]]*\]\]</p>", ""),
        (r" \(currently,? \[\[lookup [^\]]*\]\]\)", ""),
        (r", currently \[\[lookup [^\]]*\]\]\)", ")"),
        # Headings of its pages.
        (r'<h3 data-anchor="[a-z]+-traits">[^<]*</h3>', ""),
        (r"<summary>[^<]*\b(?:Table|Effects?)\b[^<]*</summary>", ""),
        # A word that it leaves out of a swarm's Bloodied attack.
        (r"(\[\[/damage average activity=\w+\]\]) if\b", r"\1 damage if"),
        (r"(\{monster\}'s)'", r"\1"),
        # The full books' names for things, and their chapters.
        (r"\bDM(s?)\b", r"GM\1"),
        (r"\bDungeon Master\b", "Game Master"),
        (r"\bthe <em>Monster Manual</em>", '"Monsters"'),
        (r"\(see appendix B\)", '(see "Monsters")'),
        (r"\bin the rules glossary\b", 'in "Rules Glossary"'),
        (
            r"\bthe (?:@UUID\[[^\]]*\]\{)?multiclassing rules\b\}?(?: in chapter 2)?",
            'the multiclassing rules in "Character Creation"',
        ),
        (
            r"\bSee (?:the )?@UUID\[[^\]]*\]\{(?:chapter 7\} for the )?rules on spellcasting\b\}?",
            'See "Spells" for the rules on spellcasting',
        ),
    )
)

#: Pointers to what the SRD left out, among the choices that a feature gives.
_LEFT_OUT = re.compile(
    r"\.(?:mmSlaadTadpole00|phbfst(?:BlindFight|Dueling000|Intercepti|Protection|ThrownWeap"
    r"|UnarmedFig))$"
)

_MONSTER = "[[lookup @name lowercase]]{monster}"
_ARCANE_FOCUS = (
    "{Arcane Focus} is bejeweled",
    "{Arcane Focus} takes one of the forms in the Arcane Focuses table and is bejeweled",
)
_ALSO_A_QUARTERSTAFF = ("<p>This item also functions as a … </p>", "")
_LINEAGE = (
    "Whichever lineage you choose, Intelligence",
    "Choose one of the following options; whichever one you choose, Intelligence",
)
_LINEAGE_TABLE = ("<caption> … Features</caption>", "<caption>Elven Lineages</caption>")
_LEGACY_TABLE = ("<caption> … Legacy Traits</caption>", "<caption>Fiendish Legacies</caption>")
_HYBRID_FORM = ("-humanoid hybrid form or", "-humanoid hybrid or")
_TRUE_FORM = ("true humanoid form, or it returns to its true form", "true humanoid form")
_ACID_ARROW = ("Melf's Acid Arrow", "Acid Arrow")
_AT_WILL = "<strong>At Will:</strong> "
_DETECT_MAGIC_AND_FEAR = (
    "<em>@UUID[Compendium.dnd5e.spells24.Item.phbsplDetectMagi]{Detect Magic}</em>, "
    "<em>@UUID[Compendium.dnd5e.spells24.Item.phbsplFear000000]{Fear}</em>"
)


def _regeneration(name: str) -> tuple[str, str]:
    return (
        " if it has at least 1 Hit Point.</p>",
        f". If the {name} takes Acid or Fire damage, this trait doesn't function on the {name}'s "
        f"next turn. The {name} dies only if it starts its turn with 0 Hit Points and doesn't "
        "regenerate.</p>",
    )


_CONCENTRATION = ("&amp;Reference[Concentration}", "Concentration")
_OF_ITS_CHOICE = (f" of the {_MONSTER}'s choice in a", " in a")
_OTHER_THAN = (" (other than a " + _MONSTER + ")", "")
_DASH = (
    "the &amp;Reference[Disengage apply=false], or",
    "&amp;Reference[Disengage apply=false], or",
)
_NOTED_USAGE = ("<p>In addition to the noted usage … are also affected.</p>", "")
_EITHER = "<em>Melee or Ranged Attack Roll:</em> [[/attack]], reach {}"
_BREATHES_A_CONE = ("]]-foot-long, … -foot-wide Line", "]]-foot Cone")
_PICK_THE_LOCK = ("[[/tool thief dex 15]] check", "DC 15 Dexterity (Sleight of Hand) check")
_SACRED_ROLE = (
    "to the following sacred role:",
    "to one of the following sacred roles of your choice.",
)

#: Document under ``packs/_source`` → what it says and what the SRD 5.2 has in its place.
#: " … " stands for whatever is there.
CORRECTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "actors24/aberration/chuul": (("makes 2 [[/item", "makes two [[/item"),),
    "actors24/beast/giant-hyena": (
        ("that is already", "that was already"),
        (f"{_MONSTER} moves up", f"{_MONSTER} can move up"),
    ),
    "actors24/beast/giant-shark": (
        (" It can hold its breath for {duration} outside water.", ""),
        ("all its Hit Point", "all its Hit Points"),
        ("reach [[lookup @item.range.reach item=xWlMeXFjELfSUWX9]] ft.", "reach 5 ft."),
    ),
    "actors24/beast/triceratops": (
        (
            "is a [[lookup @target.affects.special activity=iBenqFiBu40bUxkH]] creature and",
            "is Huge or smaller and",
        ),
    ),
    "actors24/celestial/giant-elk": (
        ("feet straight it", "feet straight toward it"),
        (
            "extra [[/damage average activity=i9cI … ]]",
            "extra [[/damage 2d4 average type=bludgeoning]] damage",
        ),
    ),
    "actors24/construct/animated-rug-of-smothering": (
        (f"{_MONSTER} rug can smother", f"The {_MONSTER} can smother"),
    ),
    "actors24/construct/iron-golem": (("makes two attack,", "makes two attacks,"),),
    "actors24/dragon/adult-black-dragon": (
        _ACID_ARROW,
        _CONCENTRATION,
        (
            f"{_AT_WILL}{_DETECT_MAGIC_AND_FEAR} … </p>",
            f"{_AT_WILL}<em>Acid Arrow</em> (level 3 version), {_DETECT_MAGIC_AND_FEAR}</p>",
        ),
        (
            "casts <em>@UUID[ … ]{Fear}</em>, … (spell save DC [[lookup @abilities.cha.dc]]). The",
            "uses [[/item Spellcasting]] to cast Fear. The",
        ),
    ),
    "actors24/dragon/ancient-black-dragon": (
        _ACID_ARROW,
        _CONCENTRATION,
        (
            f"{_AT_WILL}{_DETECT_MAGIC_AND_FEAR} … </p>",
            f"{_AT_WILL}<em>Acid Arrow</em> (level 4 version), {_DETECT_MAGIC_AND_FEAR}</p>",
        ),
        ("casts <em>@UUID[ … </em>. The", "uses [[/item Spellcasting]] to cast Fear. The"),
    ),
    "actors24/dragon/ancient-bronze-dragon": (
        ("makes three [[/item Rend]].", "makes three [[/item Rend]] attacks."),
    ),
    "actors24/dragon/ancient-gold-dragon": (
        (
            "makes {count} [[/item]] attacks and uses [[/item]].",
            "makes three [[/item Rend]] attacks. It can replace one attack with a use of (A) "
            "[[/item Spellcasting]] to cast <em>Guiding Bolt</em> (level 4 version) or (B) "
            "[[/item Weakening Breath]].",
        ),
        _BREATHES_A_CONE,
        (
            "[[lookup @attributes.spell.dc]]):",
            "[[lookup @attributes.spell.dc]], +16 to hit with spell attacks):",
        ),
        ("(level 2 version)", "(level 4 version)"),
    ),
    "actors24/dragon/ancient-green-dragon": (
        ("[[/item .mmSpellcasting00.Activity.hHQiQYfo3AV5ZW6F]]", "Mind Spike"),
        ("(level 3 version)", "(level 5 version)"),
    ),
    "actors24/dragon/ancient-red-dragon": (
        (
            "[[/item .mmSpellcasting00.Activity.bXJvvKCoI0uVBG4W]]. </em>",
            "Scorching Ray</em> (level 3 version). ",
        ),
        ("[[/item .mmSpellcasting00.Activity.bXJvvKCoI0uVBG4W]]", "Scorching Ray"),
        ("[[/item .mmSpellcasting00.Activity.yT3FKrXFGNmp9LYe]]", "Command"),
    ),
    "actors24/dragon/ancient-silver-dragon": (
        ("[[/item .mmSpellcasting00.Activity.2CC68ooxyWo6GXU4]]", "Hold Monster"),
        ("[[/item .mmSpellcasting00.Activity.DJGcakjcAlCCOOFg]]", "Ice Knife"),
    ),
    "actors24/elemental/air-elemental": (("each Medium or smaller", "one Medium or smaller"),),
    "actors24/elemental/djinni": (("dissolves into dirt", "dissolves into mist"),),
    "actors24/elemental/efreeti": (
        ("dissolves into dirt", "dissolves into ash"),
        ("[[lookup @item.requirements]]", "dies outside the Elemental Plane of Fire"),
    ),
    "actors24/elemental/fire-elemental": (
        _OF_ITS_CHOICE,
        ("damage damage", "damage"),
    ),
    "actors24/fey/sea-hag": (
        ("Horrific Appearance", "Vile Appearance"),
        ("is [[lookup @duration.value activity= … ]]s.</p>", "is 24 hours.</p>"),
    ),
    "actors24/elemental/magma-mephit": (("-foot-long, … -foot-wide Cone", "-foot Cone"),),
    "actors24/elemental/steam-mephit": (
        (
            _MONSTER + ' next turn.. </p><p class="feature"><em>Success:</em> Half damage.</p>',
            _MONSTER + "'s next turn.</p><p><em>Success:</em> Half damage only.</p>",
        ),
    ),
    "actors24/elemental/xorn": (("half its Speed or Burrow Speed", "its Speed or Burrow Speed"),),
    "actors24/fey/dryad": (
        ("[[/item .mmSpellcasting00.Activity.bAmZSyK4cn33HwwI]]", "Charm Monster"),
        (
            "of a second [[lookup @target.affects.special activity= … ]] that",
            "of a second Large or bigger tree that",
        ),
    ),
    "actors24/fiend/balor": (
        _OF_ITS_CHOICE,
        ("&amp;Reference[Reaction]", "&amp;Reference[Reaction]{Reactions}"),
        (
            "<em>Failure or Success:</em> If",
            "<em>Success:</em> Half damage.</p><p><em>Failure or Success:</em> If",
        ),
    ),
    "actors24/fiend/hezrou": (
        _OTHER_THAN,
        ("<p><em>Success:</em> … of all … hour.</p>", ""),
    ),
    "actors24/fiend/rakshasa": (
        (
            "outside Gehenna, its body dissolves into ichor, and it gains a new body instantly "
            "and revives with all its Hit Points in Gehenna.",
            "outside the Nine Hells, its body turns to ichor, and it gains a new body "
            "instantly, reviving with all its Hit Points somewhere in the Nine Hells.",
        ),
    ),
    "actors24/fiend/spirit-naga": (
        ("(level 3)", "(level 3 version)"),
        ("(level 4)", "(level 4 version)"),
    ),
    "actors24/giant/cloud-giant": (
        ("casts <em>@UUID[ … ]{Misty Step}</em>,", "casts the <em>Misty Step</em> spell,"),
        ("[[/item .mmSpellcasting00.Activity.NdueMCpXRc7fLDFa]]", "Fog Cloud"),
    ),
    "actors24/giant/fire-giant": (("mmHammerThrow000]]in", "mmHammerThrow000]] in"),),
    "actors24/giant/storm-giant": (("-feet-high", "-foot-high"),),
    "actors24/giant/troll": (
        (_MONSTER + "l's limbs", _MONSTER + "'s limbs"),
        _regeneration(_MONSTER),
    ),
    "actors24/giant/troll-limb": (
        ("roll [[/r 1d12", "[[/r 1d12"),
        _regeneration("limb"),
        ("<p>The " + _MONSTER + " regains", "<p>The limb regains"),
    ),
    "actors24/humanoid/archmage": (
        ("requiring no spell components and using", "using"),
        ("[[/attack extended]]", _EITHER.format("5 ft. or range 150 ft")),
        (
            "The " + _MONSTER + " casts <em>@UUID[Compendium.dnd5e.spells24.Item.phbsplMistyStep",
            "The mage casts <em>@UUID[Compendium.dnd5e.spells24.Item.phbsplMistyStep",
        ),
    ),
    "actors24/humanoid/assassin": (_DASH,),
    "actors24/humanoid/bandit": (("]].&gt;</p>", "]].</p>"),),
    "actors24/humanoid/spy": (_DASH,),
    "actors24/monstrosity/purple-worm": (
        ("the Grappled conditions end.", "the Grappled condition ends."),
        ("no longer has the Restrained and", "no longer has the Restrained condition and"),
        ("the corpse by using 20", "the corpse using 20"),
    ),
    "actors24/monstrosity/stirge": (
        ("extended]]. If the target is a creature<span", "extended]]<span"),
    ),
    "actors24/monstrosity/tarrasque": (
        ("the corpse by using 20", "the corpse using 20"),
        (f"outside the {_MONSTER}, and takes", f"outside the {_MONSTER}, and it takes"),
    ),
    "actors24/monstrosity/werebear": (_TRUE_FORM,),
    "actors24/monstrosity/wereboar": (
        _HYBRID_FORM,
        ("or a Medium boar", "or a Small boar"),
        _TRUE_FORM,
        ('7 (2d6)<span class="Apple-converted-space"> … </span>damage', "7 (2d6) Piercing damage"),
    ),
    "actors24/monstrosity/wererat": (_HYBRID_FORM, _TRUE_FORM),
    "actors24/monstrosity/weretiger": (
        _HYBRID_FORM,
        _TRUE_FORM,
        (_MONSTER + " two attacks", _MONSTER + " makes two attacks"),
    ),
    "actors24/monstrosity/werewolf": (_HYBRID_FORM, _TRUE_FORM),
    "actors24/ooze/black-pudding": (
        ("<strong>[[lookup @name capitalize]]{monster}</strong>", "Black Puddings"),
    ),
    "actors24/ooze/ochre-jelly": (
        ("<strong>[[lookup @name capitalize]]{monster}</strong>", "Ochre Jellies"),
        (f"the new {_MONSTER}s (", "the new jellies ("),
    ),
    "actors24/ooze/gelatinous-cube": (
        (_MONSTER + "'s. If there is no", _MONSTER + ". If there is no"),
    ),
    "actors24/plant/treant": (("[[/item mmSlam0000000000]]", "[[/item Slam]]"),),
    "actors24/summons/draconic-spirit": (("Melee Attack:", "Melee Attack Roll:"),),
    "actors24/undead/ghast": (
        _OTHER_THAN,
        (
            "the Stench of all " + _MONSTER + " for 1 hour",
            "this " + _MONSTER + "'s Stench for 24 hours",
        ),
    ),
    "actors24/undead/ghost": (
        ("Horrifying Visage", "Horrific Visage"),
        ("Humanioid", "Humanoid"),
    ),
    "actors24/aberration/aboleth": (
        ("(escape DC [[lookup @skills.ath.passive]])", "(escape DC 14)"),
    ),
    "actors24/beast/boar": (("/damage 2d8 average", "/damage 1d6 average"),),
    "actors24/beast/deer": ((" If the target is a Medium … ] condition.", ""),),
    "actors24/beast/frog": (
        (
            "up to 20 feet and its High Jump is up to 10 feet",
            "up to 10 feet and its High Jump is up to 5 feet",
        ),
    ),
    "actors24/beast/giant-ape": (("[[/damage average]].", "[[/damage average]] damage."),),
    "actors24/beast/giant-boar": (
        (
            "<p>While &amp;Reference[Bloodied], the "
            + _MONSTER
            + " has Advantage on attack rolls.</p>",
            "<p>The " + _MONSTER + " has Advantage on melee attack rolls while it is Bloodied.</p>",
        ),
    ),
    "actors24/beast/giant-spider": (
        ("by webs, and the " + _MONSTER + " knows", "by webs, and it knows"),
    ),
    "actors24/beast/octopus": ((" If the target is a Medium … all four tentacles.", ""),),
    "actors24/beast/rhinoceros": (
        ("Medium or smaller", "Large or smaller"),
        ("If the target is a [[", "If target is a [["),
    ),
    "actors24/beast/wolf": (("on an attack roll against", "on attack rolls against"),),
    "actors24/celestial/couatl": (("Large or smaller", "Medium or smaller"),),
    "actors24/celestial/planetar": (("Charisma as the spell", "Charisma as spell"),),
    "actors24/celestial/solar": (
        ("[[/attack extended]]", _EITHER.format("10 ft. or range 120 ft")),
    ),
    "actors24/construct/clay-golem": (("it remains so until", "it continues to be berserk until"),),
    "actors24/construct/flesh-golem": (
        ("[[/check ability=cha skill=per dc=@abilities.str.dc]] DC 15", "DC 15"),
    ),
    "actors24/dragon/adult-bronze-dragon": (
        ("DC [[lookup @attributes.spell.dc]], +10", "DC 17, +10"),
    ),
    "actors24/dragon/adult-gold-dragon": (
        _BREATHES_A_CONE,
        (
            "[[lookup @attributes.spell.dc]]):",
            "[[lookup @attributes.spell.dc]], +13 to hit with spell attacks):",
        ),
    ),
    "actors24/dragon/gold-dragon-wyrmling": (_BREATHES_A_CONE,),
    "actors24/dragon/ancient-brass-dragon": (
        ("]] minute. This effect", "]] minutes. This effect"),
    ),
    "actors24/dragon/dragon-turtle": (
        ("with a [[/item .mmTail0000000000]].", "with a [[/item .mmTail0000000000]] attack."),
        (
            "<p>[[/attack extended]]. [[/damage average extended]].</p>",
            "<p>[[/attack extended]]. [[/damage average extended]]. Being underwater doesn't grant "
            "Resistance to this Fire damage.</p>",
        ),
    ),
    "actors24/dragon/half-dragon": (
        (
            "<p>[[/attack extended]]. [[/damage average extended]].</p>",
            "<p>[[/attack extended]]. <em>Hit:</em> 6 (1d4 + 4) Slashing damage plus 7 (2d6) "
            "damage of the type chosen for the Draconic Origin trait.</p>",
        ),
        ("[[/damage average]] damage of the type", "28 (8d6) damage of the type"),
    ),
    "actors24/elemental/merfolk-skirmisher": (
        ("[[/attack extended]]", _EITHER.format("5 ft. or range 20/60 ft")),
    ),
    "actors24/elemental/salamander": (
        (
            "[[/attack extended]]. [[/damage average extended]]. <em>Hit or",
            _EITHER.format("5 ft. or range 20/60 ft")
            + ". [[/damage average extended]]. <em>Hit or",
        ),
    ),
    "actors24/fey/bugbear-warrior": (
        (
            "reach [[lookup … @item.range.long item=ST0XpSUdRn52jAF0]] ft.",
            "reach 10 ft. or range 20/60 ft.",
        ),
    ),
    "actors24/fiend/ice-devil": (
        (
            '[[/attack extended]].</p><p class="feature"><em>Hit:',
            _EITHER.format("5 ft. or range 30/120 ft") + '.</p><p class="feature"><em>Hit:',
        ),
    ),
    "actors24/fiend/marilith": (("Large or smaller", "Medium or smaller"),),
    "actors24/fiend/nightmare": (
        (
            "[[lookup @target.affects.labels.statblock activity= … . of it",
            "three willing creatures within 5 feet of it",
        ),
    ),
    "actors24/fiend/oni": (
        (
            "no spell components and using Charisma as the spellcasting ability",
            "no spell components and using the same spellcasting ability as Spellcasting",
        ),
    ),
    "actors24/fiend/vrock": (
        ("[[/damage average activity=ukZv … ]] at", "[[/damage average]] damage at"),
    ),
    "actors24/humanoid/mage": (("[[/attack extended]]", _EITHER.format("5 ft. or range 120 ft")),),
    "actors24/humanoid/priest": (("<strong>1/Day:</strong>", "<strong>1/Day Each:</strong>"),),
    "actors24/humanoid/priest-acolyte": (
        (
            "{Bless}</em>, … , or … {Lesser Restoration}</em>",
            "{Bless}</em>, <em>@UUID[Compendium.dnd5e.spells24.Item.phbsplHealingWor]{Healing Word}"
            "</em>, or <em>@UUID[Compendium.dnd5e.spells24.Item.phbSanctuary0000]{Sanctuary}</em>",
        ),
    ),
    "actors24/humanoid/vampire-familiar": (
        (
            "[[/attack extended]]. [[/damage average extended]]. If",
            _EITHER.format("5 ft. or range 20/60 ft") + ". [[/damage average extended]]. If",
        ),
    ),
    "actors24/monstrosity/cockatrice": (
        (
            "[Restrained apply=false] condition and repeats",
            "[Restrained apply=false] condition. The target repeats",
        ),
        (
            "condition instead of the Restrained condition.",
            "condition, instead of the Restrained condition, for 24 hours.",
        ),
    ),
    "actors24/monstrosity/doppelganger": (
        (
            "into a [[lookup @target.affects.special activity= … ]], or",
            "into a Medium or Small Humanoid, or",
        ),
        ("<p>[[/attack]] (", "<p><em>Melee Attack Roll:</em> [[/attack]] ("),
    ),
    "actors24/monstrosity/kraken": (
        (
            '] condition.</p><p class="feature"><em>Success:</em> Half damage.</p>',
            '] condition.</p><p class="feature"><em>Success:</em> Half damage only.</p>',
        ),
    ),
    "actors24/monstrosity/merrow": (
        (
            "[[/attack extended]]. [[/damage average extended]]. If",
            _EITHER.format("5 ft. or range 20/60 ft") + ". [[/damage average extended]]. If",
        ),
    ),
    "actors24/monstrosity/mimic": (
        (
            "[[/damage average activity=xWlM … ]] damage—or … by the mimic.",
            "7 (1d8 + 3) Piercing damage—or 12 (2d8 + 3) Piercing damage if the "
            "target is Grappled by the mimic—plus 4 (1d8) Acid damage.",
        ),
    ),
    "actors24/monstrosity/phase-spider": (
        ("when it is on the Material Plane.", "while on the Material Plane and vice versa."),
    ),
    "actors24/swarm/swarm-of-insects": (
        (
            "<p>The " + _MONSTER + " can climb",
            "<p>If the swarm has a Climb Speed, the swarm can climb",
        ),
    ),
    "actors24/swarm/swarm-of-piranhas": (
        (" It can hold its breath for 1 hour outside water.", ""),
        ("<p>[[/attack]] (", "<p><em>Melee Attack Roll:</em> [[/attack]] ("),
        ("<p>The " + _MONSTER + " can breathe", "<p>The swarm can breathe"),
    ),
    "actors24/swarm/swarm-of-ravens": (("for a Tiny creature", "for a Tiny raven"),),
    "actors24/swarm/swarm-of-venomous-snakes": (
        (
            "[[/damage average extended]], or … </p>",
            "<em>Hit:</em> 8 (1d8 + 4) Piercing damage—or 6 (1d4 + 4) Piercing damage if "
            "the swarm is Bloodied—plus 10 (3d6) Poison damage.</p>",
        ),
    ),
    "actors24/undead/lich": (
        (
            "[[/attack extended]]. [[/damage average extended]].",
            _EITHER.format("5 ft. or range 120 ft") + ". [[/damage average extended]].",
        ),
    ),
    "actors24/undead/mummy-lord": (
        (
            "its Hit Point maximum doesn't return to normal when finishing",
            "it gains no benefit from finishing",
        ),
        (
            f"{_MONSTER} uses [[/item .mmDreadfulGlare0]].",
            f"{_MONSTER} uses [[/item .mmDreadfulGlare0]]. The {_MONSTER} can't take this action "
            "again until the start of its next turn.",
        ),
    ),
    "actors24/undead/vampire": (
        (
            "The " + _MONSTER + " is destroyed if … Incapacitated … condition.",
            "If a weapon that deals Piercing damage is driven into the "
            + _MONSTER
            + "'s heart while the "
            + _MONSTER
            + " has the Incapacitated condition in its resting place, the "
            + _MONSTER
            + " has the Paralyzed condition until the weapon is removed.",
        ),
    ),
    "actors24/undead/wight": (
        ('<p class="feature"><em><strong>Life Drain.</strong></em></p>', ""),
    ),
    "classes24/barbarian/class-features/brutal-strike": (
        ("[[lookup @scale.barbarian.brutal-strike]]", "1d10"),
    ),
    "classes24/bard/class-features/bardic-inspiration": (
        ("which starts as a d6", "which is a d6"),
    ),
    "classes24/cleric/class-features/divine-order-protector": (_SACRED_ROLE,),
    "classes24/cleric/class-features/divine-order-thaumaturge": (_SACRED_ROLE,),
    "classes24/druid/class-features/wild-shape": (
        ("in the <em>Monster Manual</em> or elsewhere for", "in other sources for"),
    ),
    "classes24/druid/subclass-features/circle-of-land/lands-aid": (
        ("[[/healing @scale.land.lands-aid]]{ … Hit Points}", "2d6 Hit Points"),
    ),
    "classes24/monk/class-features/deflect-energy": (('<section class="secret" … </section>', ""),),
    "classes24/ranger/class-features/deft-explorer": (
        ("tables in chapter 2.", 'tables in "Character Creation."'),
    ),
    "classes24/ranger/class-features/foe-slayer": (
        (
            "<p>@UUID[ … ]{Hunter's Mark} is a d10",
            "<p>The damage die of your <em>Hunter's Mark</em> is a d10",
        ),
    ),
    "classes24/sorcerer/class-features/metamagic": (
        (
            'from "Metamagic Options".',
            'from "Metamagic Options" later in this class\'s description.',
        ),
    ),
    "classes24/sorcerer/metamagic-options/careful-spell": (
        ("<p><strong>Creatures You Can Protect: … </p>", ""),
    ),
    "classes24/sorcerer/subclass-features/draconic-sorcery/dragon-wings": (
        ("<p>he wings", "<p>The wings"),
    ),
    "classes24/warlock/class-features/pact-magic": (("Witch Bolt", "Charm Person"),),
    "classes24/warlock/eldritch-invocation-options/pact-of-the-chain": (("Slaad Tadpole, ", ""),),
    "classes24/warlock/fiend-patron": (
        (
            "a demon lord such as … or night hag that is",
            "a demon lord, an archdevil, or another fiend that is",
        ),
    ),
    "classes24/wizard/class-features/arcane-recovery": (
        ("<p><strong>Combined Level Available: … </p>", ""),
    ),
    "classes24/wizard/subclass-features/evoker/evocation-savant": (
        (' (change the Grouping mode to "School" for easier selection)', ""),
    ),
    "content24/appendices/rules-glossary": (
        ("When you have the Stunned condition", "While you have the Stunned condition"),
    ),
    "equipment24/adventuring-gear/burglars-pack/hooded-lantern": (
        (
            "A hooded lantern casts bright light … 5-foot radius.",
            "A Hooded Lantern burns Oil as fuel to cast Bright Light in a 30-foot radius and Dim "
            "Light for an additional 30 feet. As a Bonus Action, you can lower the hood, "
            "reducing the light to Dim Light in a 5-foot radius, or raise it again.",
        ),
    ),
    "equipment24/adventuring-gear/diplomats-pack/fine-clothes": (
        (
            "Set of clothes designed specifically to be expensive and show it.",
            "Fine Clothes are made of expensive fabrics and adorned with expertly crafted "
            "details. Some events and locations admit only people wearing these clothes.",
        ),
    ),
    "equipment24/adventuring-gear/diplomats-pack/map-or-scroll-case/_container": (
        (
            "This cylindrical leather case … sheets of parchment.",
            "A Map or Scroll Case holds up to 10 sheets of paper or 5 sheets of parchment.",
        ),
    ),
    "equipment24/adventuring-gear/entertainers-pack/bullseye-lantern": (
        (
            "A bullseye lantern casts bright light … of oil.",
            "A Bullseye Lantern burns Oil as fuel to cast Bright Light in a 60-foot Cone and Dim "
            "Light for an additional 60 feet.",
        ),
    ),
    "equipment24/adventuring-gear/lock": (_PICK_THE_LOCK,),
    "equipment24/adventuring-gear/manacles": (_PICK_THE_LOCK,),
    "equipment24/adventuring-gear/spellcasting-focuses/arcane-focus/crystal": (_ARCANE_FOCUS,),
    "equipment24/adventuring-gear/spellcasting-focuses/arcane-focus/orb": (_ARCANE_FOCUS,),
    "equipment24/adventuring-gear/spellcasting-focuses/arcane-focus/rod": (_ARCANE_FOCUS,),
    "equipment24/adventuring-gear/spellcasting-focuses/arcane-focus/staff": (
        _ARCANE_FOCUS,
        _ALSO_A_QUARTERSTAFF,
    ),
    "equipment24/adventuring-gear/spellcasting-focuses/arcane-focus/wand": (_ARCANE_FOCUS,),
    "equipment24/adventuring-gear/spellcasting-focuses/druidic-focus/wooden-staff": (
        _ALSO_A_QUARTERSTAFF,
    ),
    "equipment24/armor/magical/adamantine-armor": (
        ("[CriticalHits]", "[CriticalHits]{Critical Hit}"),
    ),
    "equipment24/armor/magical/dwarven-plate": (("{Half Plate}", "{Half Plate Armor}"),),
    "equipment24/consumables/poisons/crawler-mucus": (("Carrion Crawler Mucus", "Crawler Mucus"),),
    "equipment24/consumables/poisons/spiders-sting": (("Lolth's Sting", "Spider's Sting"),),
    "equipment24/equipment/dragon-orb": (("An <em>Dragon Orb", "A <em>Dragon Orb"),),
    "equipment24/equipment/helm-of-brilliance": (
        ("<p><strong>Diamonds:</strong></p> … <p><strong>Opals:</strong></p>", ""),
    ),
    "equipment24/equipment/rods/rod-of-absorption": (
        ("<p><strong>Available:</strong> … </p>", ""),
    ),
    "equipment24/equipment/wind-fan": (("<p><strong>Roll for Chance … </p>", ""),),
    "equipment24/weapons/magical/holy-avenger": (
        ("<p>[[10 + floor( … ]]{Emanation Size (feet)}</p>", ""),
    ),
    "equipment24/weapons/simple-melee/javelin": (
        ("<p>[[/attack extended]]. [[/damage extended]].</p>", ""),
    ),
    "equipment24/weapons/magical/quarterstaff-of-the-acrobat": (
        ("(Quarterstaff or 10-Foot Pole", "(Quarterstaff and 10-Foot Pole"),
    ),
    "equipment24/weapons/magical/thunderous-greatclub": (
        ("[[/save con 20]] saving throw or", "DC 20 Constitution saving throw, or"),
        ("fissure opens must succeed on a", "fissure opens must make a"),
    ),
    "equipment24/weapons/staff/staff-of-the-magi": ((" ([[/r 1d2]], teleported on a 1)", ""),),
    "feats24/general-feats/grappler": (
        ("to move a creature by you", "to move a creature &amp;Reference[Grappled] by you"),
    ),
    "origins24/backgrounds/soldier": (("(see @UUID[ … ]{chapter 6})", '(see "Equipment")'),),
    "origins24/species/elf-drow": (_LINEAGE_TABLE,),
    "origins24/species/elf-high": (
        _LINEAGE_TABLE,
        ('<h3 data-anchor="high-elves">High Elves</h3>', ""),
    ),
    "origins24/species/elf-wood": (
        _LINEAGE_TABLE,
        ('<h3 data-anchor="wood-elves">Wood Elves</h3>', ""),
    ),
    "origins24/species/gnome-forest": (_LINEAGE,),
    "origins24/species/gnome-rock": (_LINEAGE,),
    "origins24/species/human": (("(see chapter 5)", '(see "Feats")'),),
    "origins24/species/tiefling-abyssal": (_LEGACY_TABLE,),
    "origins24/species/traits/elf/elven-lineage-drow": (
        ("Drow Lineage Features", "Elven Lineages"),
    ),
    "origins24/species/traits/elf/elven-lineage-high-elf": (_LINEAGE_TABLE,),
    "origins24/species/traits/elf/elven-lineage-wood-elf": (_LINEAGE_TABLE,),
    "origins24/species/traits/tiefling/fiendish-legacy-abyssal": (
        ("<p>The entropy of … </p>", ""),
        _LEGACY_TABLE,
    ),
    "origins24/species/traits/tiefling/fiendish-legacy-chthonic": (
        ("<p>Tieflings who have … </p>", ""),
        _LEGACY_TABLE,
    ),
    "origins24/species/traits/tiefling/fiendish-legacy-infernal": (
        ("<p>The infernal legacy … </p>", ""),
        _LEGACY_TABLE,
    ),
    "spells24/1st-level/chromatic-orb": ((" [[@item.level]]{Number of leaps}", ""),),
    "spells24/1st-level/hideous-laughter": (("level about 1", "level above 1"),),
    "spells24/1st-level/magic-missile": (("<p>[[2 + @item.level]]{ … darts}</p>", ""),),
    "spells24/2nd-level/find-steed": (_NOTED_USAGE,),
    "spells24/2nd-level/scorching-ray": (("<p>[[@item.level + 1]]{Total Rays}</p>", ""),),
    "spells24/2nd-level/spider-climb": (("level about 2", "level above 2"),),
    "spells24/3rd-level/bestow-curse": ((" (<strong>Curse … activity)", ""),),
    "spells24/3rd-level/counterspell": (
        ("a creature within range casting", "a creature within 60 feet of yourself casting"),
    ),
    "spells24/4th-level/giant-insect": (_NOTED_USAGE,),
    "spells24/4th-level/polymorph": (
        ("See appendix B for", 'See the "Animals" section of "Monsters" for'),
    ),
    "spells24/5th-level/animate-objects": (("<h3>Animated Object Sizes</h3> … </p>", ""),),
    "spells24/5th-level/arcane-hand": (
        (
            "Clenched Fist </strong>@Embed[ … ]",
            "Clenched Fist.</strong> The hand strikes a target within 5 feet of it. Make a melee "
            "spell attack. On a hit, the target takes 5d8 Force damage.",
        ),
        (
            "Forceful Hand</strong> @Embed[ … ]",
            "Forceful Hand.</strong> The hand attempts to push a Huge or smaller creature within "
            "5 feet of it. The target must succeed on a Strength saving throw, or the hand pushes "
            "the target up to 5 feet plus a number of feet equal to five times your spellcasting "
            "ability modifier. The hand moves with the target, remaining within 5 feet of it.",
        ),
        (
            "Grasping Hand</strong> @Embed[ … ]",
            "Grasping Hand.</strong> The hand attempts to grapple a Huge or smaller creature "
            "within 5 feet of it. The target must succeed on a Dexterity saving throw, or the "
            "target has the Grappled condition, with an escape DC equal to your spell save DC. "
            "While the hand grapples the target, you can take a Bonus Action to cause the hand to "
            "crush it, dealing Bludgeoning damage to the target equal to 4d6 plus your "
            "spellcasting ability modifier.",
        ),
        (
            "Interposing Hand </strong>@Embed[ … ]",
            "Interposing Hand.</strong> The hand grants you Half Cover against attacks and other "
            "effects that originate from its space or that pass through it. In addition, its space "
            "counts as Difficult Terrain for your enemies.",
        ),
    ),
    "spells24/6th-level/contingency": (("Contengency", "Contingency"),),
    "spells24/6th-level/globe-of-invulnerability": (
        ("<p><strong>Spell levels blocked: … </p>", ""),
    ),
    "spells24/7th-level/plane-shift": (
        (
            "the City of Brass on the Elemental Plane of Fire or the palace of Dispater on the",
            "a specific city on the Elemental Plane of Fire or palace on the",
        ),
    ),
    "spells24/9th-level/wish": (
        (
            "undo the multiverse itself, … your wish fails.",
            "undo the multiverse itself, your wish fails.",
        ),
    ),
    "spells24/cantrips/sorcerous-burst": (
        ("Make a ranged attack roll", "Make a ranged spell attack"),
    ),
    "spells24/cantrips/eldritch-blast": (("<p>[[(floor( … ]]{Total Beams}</p>", ""),),
}


def _dice(number: int, denomination: int, kind: str) -> dict[str, object]:
    return {"number": number, "denomination": denomination, "bonus": "", "types": [kind]}


#: Document → the numbers and types in which a stat block's data differs from the SRD 5.2: where
#: they stand (in "system", or in the ``system`` of the item with that name; a digit counts the
#: entries of a list or a table), what upstream has there, if anything, and what the SRD has.
VALUES: dict[str, tuple[tuple[str, object, object], ...]] = {
    "actors24/aberration/cloaker": (("system.traits.ci.value", [], ["frightened"]),),
    "actors24/aberration/gibbering-mouther": (("system.traits.ci.value", [], ["prone"]),),
    "actors24/aberration/otyugh": (
        ("Tentacle Slam.activities.0.damage.parts.0.types", [], ["bludgeoning"]),
    ),
    "actors24/beast/badger": (("system.traits.dr.value", [], ["poison"]),),
    "actors24/beast/elk": (("system.attributes.ac.flat", 11, 10),),
    "actors24/beast/frog": (
        ("Bite.damage.base.number", 1, None),
        ("Bite.damage.base.denomination", 4, None),
        ("Bite.damage.base.bonus", "", "1"),
    ),
    # "Initiative +5 (15)": its Dexterity modifier and Proficiency Bonus, as five others'.
    "actors24/beast/giant-ape": (("system.attributes.init.bonus", "", "@prof"),),
    "actors24/beast/giant-badger": (("system.traits.dr.value", [], ["poison"]),),
    "actors24/beast/giant-crab": (("Claw.damage.base.types.0", "slashing", "bludgeoning"),),
    "actors24/beast/giant-fire-beetle": (
        ("system.traits.dr.value", [], ["fire"]),
        ("Bite.activities.0.damage.parts.0.types", [], ["fire"]),
    ),
    "actors24/beast/giant-frog": (
        ("system.skills.ste.value", 0, 1),
        # "Stealth +4", which is neither its proficiency nor twice that.
        ("system.skills.ste.bonus", None, 1),
    ),
    "actors24/beast/giant-octopus": (("Tentacles.damage.base.types.0", "slashing", "bludgeoning"),),
    "actors24/beast/giant-seahorse": (
        ("Ram.activities.1.damage.parts.0.types", [], ["bludgeoning"]),
    ),
    "actors24/beast/giant-shark": (("system.attributes.init.bonus", "", "@prof"),),
    "actors24/beast/lizard": (
        ("Bite.damage.base.number", 1, None),
        ("Bite.damage.base.denomination", 4, None),
        ("Bite.damage.base.bonus", "", "1"),
    ),
    "actors24/beast/mammoth": (("system.attributes.init.bonus", "", "@prof"),),
    "actors24/beast/polar-bear": (("system.traits.dr.value", [], ["cold"]),),
    "actors24/beast/raven": (("Mimicry.activities.0.check.dc.formula", "14", "10"),),
    "actors24/beast/scorpion": (("Sting.damage.base.number", 1, None),),
    "actors24/beast/spider": (
        ("Bite.damage.base.bonus", "", "1"),
        ("Bite.damage.base.types", [], ["piercing"]),
        ("Bite.activities.0.damage.includeBase", False, True),
    ),
    "actors24/beast/tyrannosaurus-rex": (("system.attributes.init.bonus", "", "@prof"),),
    "actors24/celestial/deva": (
        ("system.traits.ci.value", [], ["charmed", "exhaustion", "frightened"]),
    ),
    "actors24/celestial/giant-eagle": (("system.traits.dr.value", [], ["necrotic", "radiant"]),),
    "actors24/celestial/giant-elk": (
        ("system.traits.dr.value", [], ["necrotic", "radiant"]),
        ("system.attributes.init.bonus", "", "@prof"),
    ),
    "actors24/celestial/giant-owl": (("system.traits.dr.value", [], ["necrotic", "radiant"]),),
    "actors24/celestial/planetar": (
        ("system.traits.ci.value", [], ["charmed", "exhaustion", "frightened"]),
    ),
    "actors24/construct/gorgon": (("system.traits.ci.value", [], ["exhaustion", "petrified"]),),
    "actors24/dragon/ancient-brass-dragon": (
        ("Sleep Breath.activities.1.duration.value", "1", "10"),
    ),
    "actors24/dragon/ancient-bronze-dragon": (
        ("Thunderclap.activities.0.range.value", "90", "120"),
    ),
    "actors24/dragon/ancient-gold-dragon": (
        ("system.abilities.dex.proficient", 0, 1),
        ("system.abilities.wis.proficient", 0, 1),
        ("system.attributes.init.bonus", "", "@prof * 2"),
    ),
    "actors24/dragon/young-silver-dragon": (("Rend.damage.base.types.0", "piercing", "slashing"),),
    "actors24/fiend/balor": (
        ("Fire Aura.activities.0.target.template.size", "10", "5"),
        ("Fire Aura.activities.0.target.affects.choice", True, False),
        ("Death Throes.activities.0.damage.onSave", "none", "half"),
    ),
    "actors24/fiend/barbed-devil": (
        ("Claws.damage.base.types.0", "slashing", "piercing"),
        ("Tail.damage.base.types.0", "bludgeoning", "slashing"),
    ),
    "actors24/fiend/horned-devil": (
        ("Infernal Tail.activities.0.damage.parts.0.bonus", "@mod", "6"),
    ),
    "actors24/fiend/rakshasa": (("system.traits.ci.value", [], ["charmed", "frightened"]),),
    "actors24/giant/ettin": (
        (
            "system.traits.ci.value",
            [],
            ["blinded", "charmed", "deafened", "frightened", "stunned", "unconscious"],
        ),
    ),
    "actors24/giant/frost-giant": (("Frost Axe.damage.base.types", [], ["slashing"]),),
    "actors24/giant/hill-giant": (("Trash Lob.activities.0.attack.type.value", "", "ranged"),),
    "actors24/giant/troll": (("Regeneration.activities.0.healing.bonus", "10", "15"),),
    "actors24/giant/troll-limb": (("Regeneration.activities.0.healing.bonus", "10", "5"),),
    "actors24/humanoid/archmage": (("system.traits.ci.value", [], ["charmed"]),),
    "actors24/humanoid/cultist": (("Ritual Sickle.damage.base.types", [], ["slashing"]),),
    "actors24/humanoid/knight": (("system.traits.ci.value", [], ["frightened"]),),
    "actors24/humanoid/priest": (
        (
            "Spellcasting.activities.2.spell.uuid",
            "Compendium.dnd5e.spells24.Item.phbsplSpiritualW",
            "Compendium.dnd5e.spells24.Item.phbsplSpiritGuar",
        ),
        ("Spellcasting.activities.2.spell.level", 2, 3),
    ),
    "actors24/humanoid/vampire-familiar": (("Umbral Dagger.damage.base.types", [], ["piercing"]),),
    "actors24/monstrosity/ankheg": (("Bite.damage.base.types.0", "piercing", "slashing"),),
    "actors24/monstrosity/behir": (
        ("Lightning Breath.activities.0.damage.parts.0.denomination", 6, 10),
    ),
    "actors24/monstrosity/cockatrice": (("system.traits.ci.value", [], ["petrified"]),),
    "actors24/monstrosity/death-dog": (
        (
            "system.traits.ci.value",
            [],
            ["blinded", "charmed", "deafened", "frightened", "stunned", "unconscious"],
        ),
    ),
    "actors24/monstrosity/flying-snake": (
        ("system.attributes.ac.calc", "default", "natural"),
        ("system.attributes.ac.flat", None, 14),
        ("Bite.damage.base.number", 2, None),
        ("Bite.damage.base.denomination", 4, None),
        ("Bite.damage.base.bonus", "", "1"),
        ("Bite.activities.0.damage.includeBase", False, True),
    ),
    "actors24/monstrosity/giant-vulture": (("system.traits.dr.value", [], ["necrotic"]),),
    "actors24/monstrosity/mimic": (
        ("Bite.activities.0.damage.parts.0", None, _dice(1, 8, "acid")),
        ("Bite.activities.1.damage.parts.1.denomination", 4, 8),
        ("Pseudopod.activities.0.damage.parts.0.denomination", 4, 8),
    ),
    "actors24/monstrosity/purple-worm": (("Tail Stinger.damage.base.types", [], ["piercing"]),),
    "actors24/monstrosity/werewolf": (
        ("system.details.type.value", "(lycanthrope)", "monstrosity"),
    ),
    "actors24/ooze/gray-ooze": (
        (
            "system.traits.ci.value",
            [],
            [
                "blinded",
                "charmed",
                "deafened",
                "exhaustion",
                "frightened",
                "grappled",
                "prone",
                "restrained",
            ],
        ),
    ),
    "actors24/plant/shambling-mound": (
        ("system.skills.ste.value", 0, 1),
        ("system.skills.ste.bonus", None, 1),
    ),
    "actors24/plant/shrieker-fungus": (
        ("system.traits.ci.value", [], ["blinded", "charmed", "deafened", "frightened"]),
    ),
    "actors24/plant/violet-fungus": (
        ("system.traits.ci.value", [], ["blinded", "charmed", "deafened", "frightened"]),
    ),
    "actors24/swarm/swarm-of-insects": (
        ("Bites.damage.base.types.0", "piercing", "poison"),
        ("Bites.activities.1.damage.parts.0.types.0", "piercing", "poison"),
    ),
    "actors24/swarm/swarm-of-venomous-snakes": (
        ("system.traits.dr.value", [], ["bludgeoning", "piercing", "slashing"]),
        (
            "system.traits.ci.value",
            [],
            [
                "charmed",
                "frightened",
                "grappled",
                "paralyzed",
                "petrified",
                "prone",
                "restrained",
                "stunned",
            ],
        ),
        ("Bites.activities.0.damage.parts.0", None, _dice(3, 6, "poison")),
        ("Bites.activities.1.damage.parts.1", None, _dice(3, 6, "poison")),
    ),
    "actors24/undead/mummy-lord": (
        ("Dreadful Glare.activities.0.damage.parts.0.denomination", 8, 6),
        ("Dreadful Glare.activities.0.damage.parts.0.bonus", "", "4"),
        ("system.attributes.spellcasting", "str", "wis"),
    ),
    "actors24/undead/ogre-zombie": (("system.abilities.int.proficient", 1, 0),),
    "actors24/undead/wight": (
        ("Life Drain.activities.0.damage.parts.0.bonus", "@mod", "2"),
        ("Life Drain.activities.0.damage.parts.0.types", [], ["necrotic"]),
    ),
}


def _bonus_action(
    name: str, uses: int, text: str, activities: tuple[dict[str, object], ...]
) -> dict[str, object]:
    slug = name.lower().replace(" ", "-")
    return {
        "name": name,
        "type": "feat",
        "system": {
            "identifier": slug,
            "description": {"value": text},
            "uses": {"max": str(uses), "recovery": [{"period": "day", "type": "recoverAll"}]},
            "activities": {
                f"{slug}-{number}": {"activation": {"type": "bonus", "override": True}, **activity}
                for number, activity in enumerate(activities)
            },
        },
    }


def _cast(spell: str, level: int) -> dict[str, object]:
    return {
        "type": "cast",
        "spell": {
            "uuid": f"Compendium.dnd5e.spells24.Item.{spell}",
            "level": level,
            "properties": ["vocal", "somatic", "material"],
            "spellbook": True,
        },
    }


#: Document → the actions of its stat block that upstream leaves out.
MISSING: dict[str, tuple[dict[str, object], ...]] = {
    "actors24/celestial/couatl": (
        _bonus_action(
            "Divine Aid",
            2,
            f"<p>The {_MONSTER} casts <em>Bless</em>, <em>Lesser Restoration</em>, or "
            "<em>Sanctuary</em>, requiring no spell components and using the same spellcasting "
            "ability as Spellcasting.</p>",
            (
                _cast("phbsplBless00000", 1),
                _cast("phbsplLesserRest", 2),
                _cast("phbSanctuary0000", 1),
            ),
        ),
    ),
    "actors24/fiend/gnoll-warrior": (
        _bonus_action(
            "Rampage",
            1,
            "<p>Immediately after dealing damage to a creature that is already "
            f"&amp;Reference[Bloodied], the {_MONSTER} moves up to half its Speed, and it makes "
            "one [[/item Rend]] attack.</p>",
            ({"type": "utility", "name": "Rampage"},),
        ),
    ),
}


def _replaced(wrong: str, right: str) -> Callable[[str], str]:
    pattern = re.compile(".*?".join(re.escape(part) for part in wrong.split(" … ")), re.DOTALL)
    return lambda text: pattern.sub(lambda _: right, text)


def _set_value(document: Any, path: str, wrong: object, right: object) -> bool:
    """Whether ``wrong`` stood at ``path`` in ``document``, which then has ``right`` there."""
    where, *steps, last = path.split(".")
    node: Any = document["system"]
    if where != "system":
        # A spell that a monster casts can have the name of one of its actions.
        node = next(
            item["system"]
            for item in document["items"]
            if item["name"] == where and item["type"] != "spell"
        )
    for step in steps:
        entries = list(node.values()) if step.isdigit() and isinstance(node, dict) else node
        node = entries[int(step) if step.isdigit() else step]
    if isinstance(node, list) and last == str(len(node)):
        node.append(None)
    at = int(last) if last.isdigit() else last
    if (node.get(at) if isinstance(node, dict) else node[at]) != wrong:
        return False
    node[at] = right
    return True


def _everywhere(text: str) -> str:
    text = _SECTION.sub(lambda section: "" if _APP_NOTE.search(section[0]) else section[0], text)
    for pattern, right in _EVERYWHERE:
        text = pattern.sub(right, text)
    return text


def _mapped(node: Any, change: Callable[[str], str]) -> Any:
    if isinstance(node, dict):
        return {key: _mapped(value, change) for key, value in node.items()}
    if isinstance(node, list):
        return [_mapped(value, change) for value in node]
    return change(node) if isinstance(node, str) else node


def _without_what_was_left_out(node: Any) -> Any:
    if isinstance(node, dict):
        return {key: _without_what_was_left_out(value) for key, value in node.items()}
    if isinstance(node, list):
        return [
            _without_what_was_left_out(value)
            for value in node
            if not (isinstance(value, dict) and _LEFT_OUT.search(str(value.get("uuid"))))
        ]
    return node


def srd_document(yaml_path: Path, document: Any) -> Any:
    """``document``, as it was read from ``yaml_path``, in the SRD's words."""
    name = document_name(yaml_path)
    for wrong, right in CORRECTIONS.get(name, ()):
        corrected = _mapped(document, _replaced(wrong, right))
        if corrected == document:
            raise RuntimeError(f"upstream changed {name}: look at its correction {wrong[:60]!r}")
        document = corrected
    if name in VALUES:
        document = copy.deepcopy(document)
    for path, was, should_be in VALUES.get(name, ()):
        if not _set_value(document, path, was, should_be):
            raise RuntimeError(f"upstream changed {name}: look at its value {path}")
    for item in MISSING.get(name, ()):
        if any(have["name"] == item["name"] for have in document["items"]):
            raise RuntimeError(f"upstream has {name}'s {item['name']} now: leave it out here")
        document = {**document, "items": [*document["items"], item]}
    return _without_what_was_left_out(_mapped(document, _everywhere))


def check_corrections(packs: Path) -> None:
    """Raise if a correction has no document, or nothing to correct in it."""
    for name in CORRECTIONS.keys() | VALUES.keys() | MISSING.keys():
        path = packs / f"{name}.yml"
        srd_document(path, yaml.safe_load(path.read_text(encoding="utf-8")))
