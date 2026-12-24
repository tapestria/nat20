"""Rules glossary and rules of play: journal pages → ``Rule``.

SRD gate: journal pages carry no ``system.source.license``, and upstream's
``content24/disclaimer.yml`` says that some of their text is not from the SRD and may not
be passed on. ``JOURNALS`` names the ones with the SRD 5.2's rules, and ``_corrected`` puts
the SRD's wording wherever a page strays from it. ``tests/test_canonical_rules.py`` holds
every rule against a second transcription of the SRD. Left out are upstream's notes on its
own app (``class="fvtt advice"``), and the glossary's conditions, which ``conditions.py``
translates. "Appendix D" is upstream's own, so its pages come in only where an SRD page
embeds them.
"""

from __future__ import annotations

import html
import re
from datetime import date
from itertools import count
from pathlib import Path
from typing import Any

import yaml

from dnd5e_srd_data.schema.common import ReviewState
from dnd5e_srd_data.schema.rule import Rule
from tools.translators.foundry import _SKILL_ABILITY, _SKILL_KEY_MAP, _provenance
from tools.translators.prose_cleanup import _ABILITY_FULLNAME

GLOSSARY = "appendices/rules-glossary.yml"
_APPENDIX = "appendices/appendix-d-rule-references.yml"

#: Journal under ``content24/`` → the pages to take, or ``None`` for all. Left out are the
#: steps to a first character sheet, the tables of what ``items`` has, and
#: ``chapter-1/conditions.yml``: what it has beyond the glossary's Condition isn't in the SRD.
JOURNALS: dict[str, tuple[str, ...] | None] = {
    GLOSSARY: None,
    "chapter-1/playing-the-game.yml": None,
    "chapter-1/d20-tests.yml": None,
    "chapter-1/actions.yml": None,
    "chapter-1/social-interaction.yml": None,
    "chapter-1/exploration.yml": None,
    "chapter-1/combat.yml": None,
    "chapter-1/damage-and-healing.yml": None,
    "chapter-2/character-creation.yml": (
        "Level Advancement",
        "Gaining a Level",
        "Starting at Higher Levels",
        "Multiclassing",
    ),
    "chapter-6/equipment.yml": ("Coins", "Weapons", "Properties", "Mastery Properties", "Armor"),
    "chapter-6/mounts-and-vehicles.yml": None,
    "chapter-6/lifestyle-expenses.yml": None,
    "chapter-6/magic-items.yml": None,
    "chapter-6/crafting-nonmagical-items.yml": None,
    "chapter-7/spells.yml": None,
    "dms-toolbox/gameplay-toolbox.yml": None,
    "magic-items/magic-items.yml": None,
}
#: Pages whose name says too little without the page they are under.
_NAMES = {
    ("Equipment", "Properties"): "Weapon Properties",
    ("Equipment", "Mastery Properties"): "Weapon Mastery Properties",
}

_ADVICE = re.compile(r'<(section|div) class="fvtt advice">.*?</\1>', re.DOTALL)
_EMBED = re.compile(r"@Embed\[(\S+?)(?:\s[^\]]*)?\](?:\{[^}]*\})?")
_BARE_LINK = re.compile(r"@UUID\[([^\].]+(?:\.[^\].]+){4})\](?!\{)")
_LINK = re.compile(r"@UUID\[[^\]]+\]\{([^}]+)\}")
_REFERENCE = re.compile(r"&Reference\[([^\]]+)\](?:\{([^}]+)\})?", re.IGNORECASE)
_COMMAND = re.compile(r"\[\[/(\w+) ([^\]]+)\]\](?:\{([^}]+)\})?")
_ROW = re.compile(r"<tr>(.*?)</tr>", re.DOTALL)
_CELL = re.compile(r"<t[hd][^>]*>(.*?)</t[hd]>", re.DOTALL)
_ITEM = re.compile(r"<li\b[^>]*>(?:\s*<p>)?")
_NUMBERED = re.compile(r"<ol\b.*?</ol>", re.DOTALL)
_LINE_END = re.compile(r"</(?:caption|li|tr)>")
_BLOCK = re.compile(
    r"</?(?:article|aside|blockquote|h[1-6]|hr|ol|p|section|table|ul)\b[^>]*>", re.IGNORECASE
)
_MARKUP = re.compile(r"@\w+\[|\[\[|\]\]|&\w+\[")
#: Slips of the keyboard in the source's markup.
_TYPOS = {"makes a[[": "makes a [[", "wielding it&lt;.": "wielding it."}
#: References that upstream names by an id and shows by the words of its rules.
_RUN_TOGETHER = {
    "abilitycheck": "ability check",
    "armorclass": "Armor Class",
    "attackrolls": "Attack Roll",
    "challengerating": "Challenge Rating",
    "d20test": "D20 Test",
    "difficult-terrain": "Difficult Terrain",
    "difficultyclass": "Difficulty Class",
    "savingthrow": "saving throw",
}
#: The SRD has no chapter numbers: the chapter's own name stands in their place.
_CHAPTERS = {
    "1": "Playing the Game",
    "2": "Character Creation",
    "6": "Equipment",
    "7": "Spells",
}
_CHAPTER = re.compile(r"\bchapter (\d)(?: ([A-Z][^.,;()]*))?")
_WORDS = (
    (re.compile(r"\bDM(s?)\b"), r"GM\1"),
    (re.compile(r"\bDungeon Master\b"), "Game Master"),
    (re.compile(r"\b[Tt]he rules glossary\b"), "Rules Glossary"),
)
#: Slug → what upstream's page says, and what the SRD 5.2 has in its place.
_CORRECTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "blindsight": (("can see something has", "can see something that has"),),
    "carrying-capacity": (("| Strength x", "| Str. ×"),),
    "challenge-rating": (
        ("The Game Master’s Guide provides", "Gameplay Toolbox (Combat Encounters) provides"),
    ),
    "character-creation-gaining-a-level": ((" section later in this chapter.", " section."),),
    "character-creation-multiclassing": (
        ("table in this chapter.", "table in Character Creation."),
    ),
    "combat-your-turn": (
        ("listed in Actions.", "listed in Actions earlier in Playing the Game."),
        ("Movement and Position gives", "Movement and Position later in Playing the Game gives"),
    ),
    "condition": ((" See also chapter 1 Conditions.", ""),),
    "cover": (
        (
            "to a target:\n\nA target with half cover has a +2 bonus to AC and Dexterity saving "
            "throws.\n\nA target with three-quarters cover has a +5 bonus to AC and Dexterity "
            "saving throws.\n\nA target with total cover can't be targeted directly.\n\n",
            "to a target: Half Cover (+2 bonus to AC and Dexterity saving throws), Three-Quarters "
            "Cover (+5 bonus to AC and Dexterity saving throws), and Total Cover (can't be "
            "targeted directly). ",
        ),
    ),
    "crafting-nonmagical-items": (
        ("This chapter’s Tools section lists", "The Tools section of Equipment lists"),
    ),
    "d20-tests-proficiency": (("If you have Proficiency", "If you have proficiency"),),
    "damage-and-healing": ((" in D&D,", ","),),
    "damage-and-healing-healing": (("a Short Rest or Long Rest", "a Short or Long Rest"),),
    "equipment-weapons": ((" section later in this chapter.", " section."),),
    "experience-points": ((" The Game Master’s Guide provides guidance on awarding XP.\n\n", " "),),
    "exploration-adventuring-equipment": (
        ("in that chapter’s Tools", "in the Tools"),
        ("weapons in that chapter", "weapons in Equipment"),
    ),
    "exploration-travel-pace": (("The Game Master’s Guide has", "Gameplay Toolbox has"),),
    "exploration-vision-and-light": (("Lightly Obscured or Heavily", "Lightly or Heavily"),),
    "falling": (
        ("20d6 Bludgeoning damage.", "20d6."),
        ("or DC 15 Dexterity", "or Dexterity"),
    ),
    "gameplay-toolbox-fear-and-mental-stress": (
        ("| DC 10 Wisdom", "| 10"),
        ("| DC 15 Wisdom", "| 15"),
        ("| DC 20 Wisdom", "| 20"),
    ),
    "gameplay-toolbox-poison": (
        ("Carrion Crawler Mucus", "Crawler Mucus"),
        ("Lolth's Sting", "Spider's Sting"),
    ),
    "gameplay-toolbox-travel-pace": (("table below.", "table."),),
    "grappling": (("(Acrobatics) against", "(Acrobatics) check against"),),
    "hide": (
        ("conceal yourself", "hide yourself"),
        ("The condition ends on you immediately", "You stop being hidden immediately"),
    ),
    "lightly-obscured": (
        (
            "In a lightly obscured area, such as dim light, patchy fog, or moderate foliage, "
            "creatures have disadvantage on Wisdom (Perception) checks that rely on sight.",
            "You have Disadvantage on Wisdom (Perception) checks to see something in a Lightly "
            "Obscured space.",
        ),
    ),
    "magic-items-introduction": (
        (", since the GM decides when you find such an item.", " later in this document."),
    ),
    "magic-items-magic-item-categories": (
        (
            " However, some scrolls, like the Scroll of Protection, bear an incantation that "
            "isn’t a spell.",
            "",
        ),
    ),
    "magic-items-magic-item-rarity": (
        ("the City of Brass or Sigil", "a city on another plane of existence"),
    ),
    "mounts-and-vehicles-mounts-and-cargo": (("in this chapter", "in Equipment"),),
    "opportunity-attacks": (("See also chapter Combat", "See also Combat"),),
    "social-interaction": (
        ("or Hostile. Friendly", "or Hostile, as defined in Rules Glossary. Friendly"),
    ),
    "social-interaction-roleplaying": (
        (", each of which is described in Social Interaction Example.", "."),
    ),
    "spells-class-spell-lists": (
        (
            "\n\n- Bard Spell List\n- Cleric Spell List\n- Druid Spell List\n- Paladin Spell List"
            "\n- Ranger Spell List\n- Sorcerer Spell List\n- Warlock Spell List"
            "\n- Wizard Spell List",
            "",
        ),
    ),
    "spells-effects": (
        ("unless a spell’s says", "unless a spell’s description says"),
        ("spellcasting ability +", "spellcasting ability modifier +"),
    ),
    "spells-range": (
        (
            "originates on something the spellcaster must touch, as defined in the spell.",
            "originates on something, as defined by the spell, that the spellcaster must touch "
            "within their reach.",
        ),
    ),
    "spells-spell-level": (("cast a spell without a", "cast a spell without expending a"),),
    "stat-block": (("in the Monster Manual", "in Monsters"),),
}


class _Journals:
    """The journals read so far, by path and by upstream's id."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._docs = {path: self._read(path) for path in (*JOURNALS, _APPENDIX)}
        self._pages = {
            (doc["_id"], page["_id"]): page for doc in self._docs.values() for page in doc["pages"]
        }

    def _read(self, path: str) -> dict[str, Any]:
        loaded: dict[str, Any] = yaml.safe_load((self._root / path).read_text(encoding="utf-8"))
        return loaded

    def __getitem__(self, path: str) -> dict[str, Any]:
        return self._docs[path]

    def content(self, journal: str, page: dict[str, Any]) -> str:
        """A page's HTML, without upstream's advice and with what it embeds in place."""
        text = _ADVICE.sub("", (page.get("text") or {}).get("content") or "")
        text = _BARE_LINK.sub(lambda m: self._document(m[1])["name"], text)
        return _EMBED.sub(lambda m: self._embedded(m[1], journal), text)

    def _embedded(self, target: str, journal: str) -> str:
        """The page behind ``.<page>`` or ``….JournalEntry.<journal>.JournalEntryPage.<page>``.
        An item is an entry of its own, and its name is on the page already."""
        if ".Item." in target:
            return ""
        if ".RollTable." in target:
            return self._roll_table(self._document(target))
        parts = target.split(".")
        owner = journal if target.startswith(".") else parts[-3]
        page = self._pages[owner, parts[-1]]
        if "(2014)" in page["name"]:
            raise RuntimeError(f"an SRD 5.2 page embeds a page of the 2014 rules: {page['name']}")
        return self.content(owner, page)

    def _document(self, uuid: str) -> dict[str, Any]:
        """The document behind ``Compendium.dnd5e.<pack>.<type>.<id>``."""
        _, _, pack, _, wanted = uuid.split(".")
        for path in sorted((self._root.parent / pack).rglob("*.yml")):
            text = path.read_text(encoding="utf-8")
            if re.search(rf"^_id: {wanted}$", text, re.MULTILINE):
                loaded: dict[str, Any] = yaml.safe_load(text)
                return loaded
        raise RuntimeError(f"nothing in {pack} has the id {wanted}")

    @staticmethod
    def _roll_table(table: dict[str, Any]) -> str:
        rows = []
        for result in table["results"]:
            low, high = result["range"]
            if table["formula"] == "1d100":
                low, high = f"{low % 100:02}", f"{high % 100:02}"
            rolled = low if low == high else f"{low}–{high}"
            rows.append(f"<tr><td>{rolled}</td><td>{result['description']}</td></tr>")
        head = f"<caption>{table['name']}</caption><tr><th>{table['formula']}</th><th></th></tr>"
        return f"<table>{head}{''.join(rows)}</table>"


def _check(words: list[str], pairs: dict[str, str]) -> str:
    """``dc=15 ath`` → "DC 15 Strength (Athletics)", ``10 dex`` → "DC 10 Dexterity"."""
    dc, named = pairs.get("dc", ""), pairs.get("skill", "")
    for word in words:
        dc, named = (word, named) if word.isdigit() else (dc, word)
    text = _ABILITY_FULLNAME.get(named, "")
    if not text:
        code = next(c for c, skill in _SKILL_KEY_MAP.items() if named in (c, skill))
        skill = _SKILL_KEY_MAP[code].replace("_", " ").title().replace(" Of ", " of ")
        text = f"{_ABILITY_FULLNAME[_SKILL_ABILITY[code]]} ({skill})"
    return f"DC {dc} {text}" if dc else text


def _damage(words: list[str], pairs: dict[str, str]) -> str:
    dice, *rest = words
    if "average" in rest:
        count, sides = map(int, dice.split("d"))
        dice = f"{count * (sides + 1) // 2} ({dice})"
    kind = pairs.get("type") or next((word for word in rest if word != "average"), "")
    return f"{dice} {kind.title()}".strip()


def _command(match: re.Match[str]) -> str:
    """What upstream's dice buttons print."""
    verb, body, label = match.groups()
    if label:
        return str(label)
    words = [word for word in body.split() if "=" not in word]
    pairs = dict(word.split("=") for word in body.split() if "=" in word)
    if verb in ("check", "save"):
        return _check(words, pairs)
    if verb == "damage":
        return _damage(words, pairs)
    if verb in ("r", "roll"):
        return re.sub(r"kh\d+", "", body)
    if verb == "award" and (gold := re.fullmatch(r"(\d+d\d+)\*(\d+)\+(\d+)gp", body)):
        return f"{int(gold[3]):,} GP plus {gold[1]} × {gold[2]} GP"
    raise RuntimeError(f"unknown command: {match[0]}")


def _reference(match: re.Match[str]) -> str:
    name, label = match.groups()
    if label or " " in name:
        return str(label or name)
    return _RUN_TOGETHER.get(name) or name[0].upper() + name[1:]


def _row(match: re.Match[str]) -> str:
    cells = (_BLOCK.sub(" ", re.sub(r"<br\s*/?>", "", cell)) for cell in _CELL.findall(match[1]))
    return "\r" + " | ".join(" ".join(cell.split()) for cell in cells) + "\r"


def _numbered(match: re.Match[str]) -> str:
    number = count(1)
    return _ITEM.sub(lambda _: f"\r{next(number)}. ", match[0])


def rules_text(content: str) -> str:
    """Journal HTML as plain text. Raises on markup it doesn't know."""
    for wrong, right in _TYPOS.items():
        content = content.replace(wrong, right)
    text = _ROW.sub(_row, content.replace("&amp;", "&"))
    text = _LINK.sub(r"\1", text)
    text = _REFERENCE.sub(_reference, text)
    text = _COMMAND.sub(_command, text)
    text = " ".join(text.split("\n"))
    # A carriage return stands for a new line within a paragraph until the end.
    text = _ITEM.sub("\r- ", _NUMBERED.sub(_numbered, re.sub(r"</p>\s*</li>", "</li>", text)))
    text = re.sub(r"\r\s*(?=\r)", "", _LINE_END.sub("\r", re.sub(r"<br\s*/?>", "\r", text)))
    text = re.sub(r"</?t(?:head|body)>", "", text)
    text = re.sub(r"<[^>]+>", "", _BLOCK.sub("\n", text))
    text = html.unescape(text)
    if found := _MARKUP.search(text):
        raise RuntimeError(f"markup left in a rule: {text[found.start() : found.start() + 60]!r}")
    paragraphs = (part.strip(" \r") for part in text.split("\n"))
    lines = ([" ".join(line.split()) for line in part.split("\r")] for part in paragraphs if part)
    return "\n\n".join("\n".join(filter(None, part)) for part in lines)


def _corrected(slug: str, path: str, text: str) -> str:
    """The SRD's wording where upstream's differs. Raises when upstream's has changed."""
    for wrong, right in _CORRECTIONS.get(slug, ()):
        if wrong not in text:
            raise RuntimeError(f"upstream changed {slug}: look at its correction of {wrong!r}")
        text = text.replace(wrong, right)
    for pattern, right in _WORDS:
        text = pattern.sub(right, text)
    if path.startswith("chapter-1/"):
        text = re.sub(r"\b[Tt]his chapter\b", _CHAPTERS["1"], text)
    return _CHAPTER.sub(lambda m: _CHAPTERS[m[1]] + (f" ({m[2]})" if m[2] else ""), text)


def _page_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower().replace("'", "")).strip("-")


def translate_rules(content_root: Path, *, ingest_date: date, ingest_version: str) -> list[Rule]:
    """Every rule under ``content_root``, which is upstream's ``content24/``."""
    journals = _Journals(content_root)
    out: list[Rule] = []
    for path, wanted in JOURNALS.items():
        doc = journals[path]
        chapter, glossary = str(doc["name"]), path == GLOSSARY
        found = {str(page["name"]) for page in doc["pages"]}
        if missing := set(wanted or ()) - found:
            raise RuntimeError(f"{path} has no page {sorted(missing)}")
        for page in sorted(doc["pages"], key=lambda page: int(page["sort"])):
            title = str(page["name"])
            if (page.get("system") or {}).get("type") == "condition" or (
                wanted is not None and title not in wanted
            ):
                continue
            own, whole = _page_slug(title), _page_slug(chapter)
            slug = own if glossary else whole if title == "Overview" else f"{whole}-{own}"
            text = _corrected(slug, path, rules_text(journals.content(doc["_id"], page)))
            # A chapter repeats some of the glossary word for word.
            if not text or (not glossary and any(text in rule.description for rule in out)):
                continue
            name = chapter if title == "Overview" else _NAMES.get((chapter, title), title)
            out.append(
                Rule(
                    slug=slug,
                    name=name,
                    chapter=chapter,
                    description=text,
                    provenance=_provenance(content_root / path, ingest_date, ingest_version),
                    review=ReviewState(),
                )
            )
    slugs = [rule.slug for rule in out]
    if twice := {slug for slug in slugs if slugs.count(slug) > 1}:
        raise RuntimeError(f"two rules share a slug: {sorted(twice)}")
    if gone := _CORRECTIONS.keys() - set(slugs):
        raise RuntimeError(f"no such rule to correct: {sorted(gone)}")
    return out
