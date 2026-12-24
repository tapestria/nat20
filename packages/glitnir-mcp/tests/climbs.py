"""A character of each class at level 1, and what its player picks at every level
up to 20, counted by hand from the class tables of SRD 5.2.1."""

from __future__ import annotations

from typing import Any

# Each level's picks as ``level_up`` takes them. A level left out brings nothing
# to choose.
Climb = dict[int, dict[str, Any]]


def _start(class_name: str, scores: dict[str, int], choices: list[str], **rest: Any) -> Any:
    return {
        "name": "Vala",
        "species": "dwarf",
        "class_levels": {class_name: 1},
        "score_method": "standard array",
        "gold": 0,
        "ability_scores": scores,
        "choices": choices,
        **rest,
    }


def _picks(choices: str = "", spells: str = "", spellbook: str = "", subclass: str = "") -> Any:
    picks = {
        "choices": choices.split(),
        "spells": spells.split(),
        "spellbook": spellbook.split(),
        "subclass": subclass,
    }
    return {name: chosen for name, chosen in picks.items() if chosen}


_STRONG = {"str": 15, "dex": 13, "con": 14, "int": 8, "wis": 12, "cha": 10}
_NIMBLE = {"str": 8, "dex": 15, "con": 14, "int": 10, "wis": 13, "cha": 12}
_WISE = {"str": 8, "dex": 13, "con": 14, "int": 10, "wis": 15, "cha": 12}
_CLEVER = {"str": 8, "dex": 13, "con": 14, "int": 15, "wis": 12, "cha": 10}
_CHARMING = {"str": 8, "dex": 13, "con": 14, "int": 10, "wis": 12, "cha": 15}

CLIMBS: dict[str, tuple[dict[str, Any], Climb]] = {
    "barbarian": (
        _start(
            "barbarian",
            _STRONG,
            ["skill:athletics", "skill:survival", "mastery:greataxe", "mastery:handaxe"],
        ),
        {
            3: _picks("skill:perception", subclass="berserker"),
            4: _picks("asi:barbarian:4:strength+1,dexterity+1 mastery:maul"),
            8: _picks("feat:barbarian:8:grappler:strength+1"),
            10: _picks("mastery:longsword"),
            12: _picks("asi:barbarian:12:strength+2"),
            16: _picks("asi:barbarian:16:constitution+2"),
            19: _picks("feat:barbarian:19:boon-of-irresistible-offense:strength+1"),
        },
    ),
    "bard": (
        _start(
            "bard",
            _CHARMING,
            ["skill:performance", "skill:persuasion", "skill:stealth"],
            spells=["vicious mockery", "mage hand", "bane", "charm person", "sleep", "heroism"],
        ),
        {
            2: _picks("expertise:performance expertise:persuasion", "healing-word"),
            3: _picks("skill:arcana skill:insight skill:history", "invisibility", subclass="lore"),
            4: _picks("asi:bard:4:charisma+2", "message suggestion"),
            5: _picks(spells="hypnotic-pattern dispel-magic"),
            6: _picks("discovery:fireball discovery:guidance", "fear"),
            7: _picks(spells="polymorph"),
            8: _picks("asi:bard:8:charisma+2", "greater-invisibility"),
            9: _picks("expertise:stealth expertise:insight", "hold-monster mass-cure-wounds"),
            10: _picks(spells="light cone-of-cold"),
            11: _picks(spells="mass-suggestion"),
            12: _picks("feat:bard:12:alert"),
            13: _picks(spells="teleport"),
            15: _picks(spells="power-word-stun"),
            16: _picks("asi:bard:16:dexterity+2"),
            17: _picks(spells="foresight"),
            18: _picks(spells="wish"),
            19: _picks("feat:bard:19:boon-of-spell-recall:charisma+1", "true-polymorph"),
            20: _picks(spells="true-seeing"),
        },
    ),
    "cleric": (
        _start(
            "cleric",
            _WISE,
            ["skill:insight", "skill:religion", "divine-order-protector"],
            spells=[
                "guidance",
                "sacred flame",
                "light",
                "command",
                "shield of faith",
                "bane",
                "guiding bolt",
            ],
        ),
        {
            2: _picks(spells="healing-word"),
            3: _picks(spells="spiritual-weapon", subclass="life"),
            4: _picks("asi:cleric:4:wisdom+2", "thaumaturgy silence"),
            5: _picks(spells="spirit-guardians dispel-magic"),
            6: _picks(spells="beacon-of-hope"),
            7: _picks("blessed-strikes-potent-spellcasting", "banishment"),
            8: _picks("asi:cleric:8:wisdom+2", "guardian-of-faith"),
            9: _picks(spells="flame-strike hold-person"),
            10: _picks(spells="mending raise-dead"),
            11: _picks(spells="heal"),
            12: _picks("feat:cleric:12:savage-attacker"),
            13: _picks(spells="fire-storm"),
            15: _picks(spells="holy-aura"),
            16: _picks("asi:cleric:16:constitution+2"),
            17: _picks(spells="gate"),
            18: _picks(spells="mass-heal"),
            19: _picks("feat:cleric:19:boon-of-fate:wisdom+1", "true-resurrection"),
            20: _picks(spells="word-of-recall"),
        },
    ),
    "druid": (
        _start(
            "druid",
            _WISE,
            ["skill:nature", "skill:perception", "primal-order-warden"],
            spells=[
                "druidcraft",
                "starry wisp",
                "entangle",
                "goodberry",
                "thunderwave",
                "cure wounds",
            ],
        ),
        {
            2: _picks("form:rat form:riding-horse form:spider form:wolf", "faerie-fire"),
            3: _picks("land:arid", "moonbeam", subclass="land"),
            4: _picks(
                "asi:druid:4:wisdom+2 form:black-bear form:crocodile", "guidance spike-growth"
            ),
            5: _picks(spells="call-lightning conjure-animals"),
            6: _picks(spells="wind-wall"),
            7: _picks("elemental-fury-primal-strike", "ice-storm"),
            8: _picks("asi:druid:8:wisdom+2 form:brown-bear form:eagle", "polymorph"),
            9: _picks(spells="cone-of-cold insect-plague"),
            10: _picks(spells="produce-flame tree-stride"),
            11: _picks(spells="heal"),
            12: _picks("asi:druid:12:constitution+2"),
            13: _picks(spells="fire-storm"),
            15: _picks(spells="sunburst"),
            16: _picks("asi:druid:16:dexterity+1,constitution+1"),
            17: _picks(spells="shapechange"),
            18: _picks(spells="storm-of-vengeance"),
            19: _picks("feat:druid:19:boon-of-truesight:wisdom+1", "foresight"),
            20: _picks(spells="sunbeam"),
        },
    ),
    "fighter": (
        _start(
            "fighter",
            _STRONG,
            [
                "skill:athletics",
                "skill:perception",
                "defense",
                "mastery:longsword",
                "mastery:longbow",
                "mastery:greatsword",
            ],
        ),
        {
            3: _picks(subclass="champion"),
            4: _picks("asi:fighter:4:strength+2 mastery:javelin"),
            6: _picks("asi:fighter:6:strength+2"),
            7: _picks("archery"),
            8: _picks("asi:fighter:8:constitution+2"),
            10: _picks("mastery:maul"),
            12: _picks("feat:fighter:12:grappler:dexterity+1"),
            14: _picks("feat:fighter:14:two-weapon-fighting"),
            16: _picks("asi:fighter:16:constitution+2 mastery:dagger"),
            19: _picks("feat:fighter:19:boon-of-combat-prowess:strength+1"),
        },
    ),
    "monk": (
        _start("monk", _NIMBLE, ["skill:acrobatics", "skill:stealth"]),
        {
            3: _picks(subclass="hand"),
            4: _picks("asi:monk:4:dexterity+2"),
            8: _picks("asi:monk:8:dexterity+2"),
            12: _picks("asi:monk:12:wisdom+2"),
            16: _picks("asi:monk:16:wisdom+2"),
            19: _picks("feat:monk:19:boon-of-dimensional-travel:dexterity+1"),
        },
    ),
    "paladin": (
        _start(
            "paladin",
            {"str": 15, "dex": 8, "con": 13, "int": 10, "wis": 12, "cha": 14},
            ["skill:athletics", "skill:persuasion", "mastery:longsword", "mastery:javelin"],
            spells=["bless", "heroism"],
        ),
        {
            2: _picks("defense", "command"),
            3: _picks(spells="cure-wounds", subclass="devotion"),
            4: _picks("asi:paladin:4:strength+2", "searing-smite"),
            5: _picks(spells="magic-weapon"),
            7: _picks(spells="shining-smite"),
            8: _picks("asi:paladin:8:charisma+2"),
            9: _picks(spells="daylight revivify"),
            11: _picks(spells="magic-circle"),
            12: _picks("asi:paladin:12:strength+2"),
            13: _picks(spells="banishment"),
            15: _picks(spells="death-ward"),
            16: _picks("asi:paladin:16:charisma+2"),
            17: _picks(spells="raise-dead geas"),
            19: _picks(
                "feat:paladin:19:boon-of-the-night-spirit:charisma+1", "dispel-evil-and-good"
            ),
        },
    ),
    "ranger": (
        _start(
            "ranger",
            _NIMBLE,
            [
                "skill:stealth",
                "skill:survival",
                "skill:perception",
                "mastery:longbow",
                "mastery:shortsword",
            ],
            spells=["ensnaring strike", "goodberry"],
        ),
        {
            2: _picks("archery expertise:stealth", "cure-wounds"),
            3: _picks(spells="fog-cloud", subclass="hunter"),
            4: _picks("asi:ranger:4:dexterity+2", "longstrider"),
            5: _picks(spells="pass-without-trace"),
            7: _picks(spells="spike-growth"),
            8: _picks("asi:ranger:8:dexterity+2"),
            9: _picks("expertise:perception expertise:survival", "conjure-animals water-breathing"),
            11: _picks(spells="wind-wall"),
            12: _picks("asi:ranger:12:wisdom+2"),
            13: _picks(spells="freedom-of-movement"),
            15: _picks(spells="stoneskin"),
            16: _picks("asi:ranger:16:wisdom+2"),
            17: _picks(spells="tree-stride commune-with-nature"),
            19: _picks("feat:ranger:19:boon-of-fate:dexterity+1", "greater-restoration"),
        },
    ),
    "rogue": (
        _start(
            "rogue",
            _NIMBLE,
            [
                "skill:stealth",
                "skill:acrobatics",
                "skill:deception",
                "skill:investigation",
                "expertise:stealth",
                "expertise:acrobatics",
                "mastery:rapier",
                "mastery:shortbow",
            ],
        ),
        {
            3: _picks(subclass="thief"),
            4: _picks("asi:rogue:4:dexterity+2"),
            6: _picks("expertise:deception expertise:investigation"),
            8: _picks("asi:rogue:8:dexterity+2"),
            10: _picks("asi:rogue:10:constitution+2"),
            12: _picks("feat:rogue:12:alert"),
            16: _picks("asi:rogue:16:wisdom+1,charisma+1"),
            19: _picks("asi:rogue:19:constitution+2"),
        },
    ),
    "sorcerer": (
        _start(
            "sorcerer",
            _CHARMING,
            ["skill:arcana", "skill:deception"],
            spells=["fire bolt", "light", "mage hand", "message", "burning hands", "shield"],
        ),
        {
            2: _picks("quickened-spell subtle-spell", "mage-armor magic-missile"),
            3: _picks(spells="scorching-ray misty-step", subclass="draconic"),
            4: _picks("asi:sorcerer:4:charisma+2", "minor-illusion web"),
            5: _picks(spells="fireball counterspell"),
            6: _picks("affinity:fire", "haste"),
            7: _picks(spells="polymorph"),
            8: _picks("asi:sorcerer:8:charisma+2", "wall-of-fire"),
            9: _picks(spells="cone-of-cold telekinesis"),
            10: _picks("twinned-spell heightened-spell", "prestidigitation hold-monster"),
            11: _picks(spells="disintegrate"),
            12: _picks("asi:sorcerer:12:constitution+2"),
            13: _picks(spells="teleport"),
            15: _picks(spells="sunburst"),
            16: _picks("asi:sorcerer:16:constitution+2"),
            17: _picks("careful-spell distant-spell", "wish"),
            18: _picks(spells="time-stop"),
            19: _picks("feat:sorcerer:19:boon-of-spell-recall:charisma+1", "meteor-swarm"),
            20: _picks(spells="sunbeam"),
        },
    ),
    "warlock": (
        _start(
            "warlock",
            _CHARMING,
            ["skill:arcana", "skill:deception", "pact-of-the-blade"],
            spells=["eldritch blast", "chill touch", "hex", "hellish rebuke"],
        ),
        {
            2: _picks("agonizing-blast devils-sight", "charm-person"),
            3: _picks(spells="invisibility", subclass="fiend"),
            4: _picks("asi:warlock:4:charisma+2", "minor-illusion misty-step"),
            5: _picks("thirsting-blade eldritch-smite", "counterspell"),
            6: _picks(spells="fly"),
            7: _picks("one-with-shadows", "banishment"),
            8: _picks("asi:warlock:8:charisma+2", "dimension-door"),
            9: _picks("lifedrinker", "hold-monster"),
            10: _picks(spells="mage-hand"),
            11: _picks("arcanum:circle-of-death", "scrying"),
            12: _picks("feat:warlock:12:alert devouring-blade"),
            13: _picks("arcanum:forcecage", "dream"),
            15: _picks("arcanum:dominate-monster witch-sight", "blight"),
            16: _picks("asi:warlock:16:constitution+2"),
            17: _picks("arcanum:foresight", "hypnotic-pattern"),
            18: _picks("master-of-myriad-forms"),
            19: _picks("feat:warlock:19:boon-of-fate:charisma+1", "dispel-magic"),
        },
    ),
    "wizard": (
        _start(
            "wizard",
            _CLEVER,
            ["skill:arcana", "skill:investigation"],
            spells=[
                "fire bolt",
                "light",
                "mage hand",
                "mage armor",
                "magic missile",
                "shield",
                "sleep",
            ],
            spellbook=["mage armor", "magic missile", "shield", "sleep", "alarm", "grease"],
        ),
        {
            2: _picks("expertise:arcana", "thunderwave", "thunderwave find-familiar"),
            3: _picks(
                spells="web",
                spellbook="web misty-step scorching-ray shatter",
                subclass="evoker",
            ),
            4: _picks("asi:wizard:4:intelligence+2", "message misty-step", "blur knock"),
            5: _picks(
                spells="fireball counterspell", spellbook="fireball counterspell lightning-bolt"
            ),
            6: _picks(spells="haste", spellbook="haste fly"),
            7: _picks(spells="polymorph", spellbook="polymorph banishment ice-storm"),
            8: _picks("asi:wizard:8:intelligence+2", "ice-storm", "stoneskin wall-of-fire"),
            9: _picks(
                spells="cone-of-cold hold-monster",
                spellbook="hold-monster scrying cone-of-cold",
            ),
            10: _picks(spells="ray-of-frost scrying", spellbook="passwall telekinesis"),
            11: _picks(
                spells="disintegrate",
                spellbook="disintegrate globe-of-invulnerability chain-lightning",
            ),
            12: _picks("asi:wizard:12:constitution+2", spellbook="sunbeam true-seeing"),
            13: _picks(spells="teleport", spellbook="teleport etherealness forcecage"),
            14: _picks(spells="forcecage", spellbook="plane-shift finger-of-death"),
            15: _picks(spells="maze", spellbook="maze mind-blank sunburst"),
            16: _picks("asi:wizard:16:constitution+2", "sunburst clone", "clone demiplane"),
            17: _picks(spells="wish", spellbook="wish time-stop meteor-swarm"),
            18: _picks(
                "spell-mastery:magic-missile spell-mastery:scorching-ray",
                "time-stop",
                "foresight gate",
            ),
            19: _picks(
                "feat:wizard:19:boon-of-spell-recall:intelligence+1",
                "meteor-swarm",
                "shapechange true-polymorph",
            ),
            20: _picks(
                "signature-spell:fireball signature-spell:counterspell",
                "gate",
                "weird prismatic-wall",
            ),
        },
    ),
}
