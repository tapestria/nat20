"""Shipped ``canonical/rules/``: the SRD 5.2's rules glossary and rules of play."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest

import dnd5e_srd_data
from dnd5e_srd_data import BundledAssetLoader, MemoryAssetLoader, OverlayAssetLoader, Rule
from tools.translators.rules import _corrected, rules_text

_LOADER = BundledAssetLoader()
_RULES = [
    rule for slug in _LOADER.list_slugs("rules") if (rule := _LOADER.get_rule(slug)) is not None
]


_ORACLE = (Path(__file__).parent / "oracle" / "srd_rules_text.md").read_text("utf-8")
#: Cross-references, which the source words in its own way.
_POINTER = re.compile(
    r"\((?:see|as defined|described later|(?:each )?explained) [^)]*\)|\*?\bSee also\b.*",
    re.IGNORECASE,
)


def _letters(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _text(slug: str) -> str:
    rule = _LOADER.get_rule(slug)
    assert rule is not None, slug
    return rule.description


def test_the_whole_glossary_and_the_chapters_of_play_ship() -> None:
    chapters = Counter(rule.chapter for rule in _RULES)
    # 155 entries, of which 15 are the conditions.
    assert chapters["Rules Glossary"] + len(_LOADER.list_conditions()) == 155
    assert {
        "Playing the Game",
        "D20 Tests",
        "Actions",
        "Social Interaction",
        "Exploration",
        "Combat",
        "Damage and Healing",
        "Character Creation",
        "Equipment",
        "Spells",
        "Gameplay Toolbox",
        "Magic Items",
    } <= set(chapters)


@pytest.mark.parametrize(
    ("slug", "says"),
    [
        ("grappling", "Ending a Grapple. A Grappled creature can use its action to make"),
        ("falling", "takes 1d6 Bludgeoning damage at the end of the fall for every 10 feet"),
        ("falling", "make a DC 15 Strength (Athletics) or Dexterity (Acrobatics) check"),
        ("falling", "for every 10 feet it fell, to a maximum of 20d6. When the creature lands"),
        ("grappling", "or Dexterity (Acrobatics) check against the grapple’s escape DC"),
        ("magic-items-magic-item-categories", "\n00 | Only one potion works"),
        ("cantrip", "See also Spells."),
        ("saving-throw", "See also Playing the Game (D20 Tests)."),
        ("d20-tests-ability-checks", "An ability check is named for the ability modifier"),
        ("long-rest", "Exhaustion Reduced. If you have the Exhaustion condition"),
        ("combat-cover", "\nHalf | +2 bonus to AC and Dexterity saving throws | Another creature"),
        ("exploration-travel-pace", "\nNormal | 300 feet | 3 miles | 24 miles\n"),
        ("gameplay-toolbox-travel-pace", "\nForest | Normal | 2d8×10 feet | 10 | 15 | 15\n"),
        ("d20-tests", "\n1. Roll 1d20."),
        ("equipment-mastery-properties", "Topple\n\nIf you hit a creature with this weapon"),
        ("spells-casting-time", "On a turn, you can expend only one spell slot to cast a spell."),
        ("character-creation-multiclassing", "you must have a score of at least 13"),
        ("magic-items-attunement", "attuned to no more than three magic items at a time"),
    ],
)
def test_a_rule_reads_as_the_srd_prints_it(slug: str, says: str) -> None:
    assert says in _text(slug)


def test_a_rule_has_no_words_that_the_srd_has_not() -> None:
    """Upstream's journals mix in text that isn't in the SRD, so a second transcription has
    to have each run of five words, and each shorter cell of a table."""
    srd = _letters(_POINTER.sub("", _ORACLE))
    strange = []
    for rule in _RULES:
        for piece in re.split(r"\n| \| ", _POINTER.sub("", rule.description)):
            words = re.sub(r"^\d+\. ", "", piece).split()
            for start in range(max(1, len(words) - 4)):
                if _letters(run := " ".join(words[start : start + 5])) not in srd:
                    strange.append((rule.slug, run))
    assert strange == []


def test_every_rule_is_plain_text_with_its_source() -> None:
    for rule in _RULES:
        assert rule.name
        assert rule.description
        assert not re.search(r"</?[a-z]|\[\[|@\w+\[|&\w+[;\[]|  |\(2014\)", rule.description), rule
        assert rule.provenance.license_tag == "CC-BY-4.0"
        assert "/packs/_source/content24/" in rule.provenance.source_url


def test_a_condition_says_which_rule_ends_it() -> None:
    """The SRD has such a rule for four of the fifteen."""
    rules = {}
    for slug in _LOADER.list_conditions():
        condition = _LOADER.get_condition(slug)
        assert condition is not None
        for ending in condition.endings:
            assert ending.text in _text(ending.rule).split("\n\n")
            rules.setdefault(slug, {})[ending.rule] = ending.text
    assert {slug: list(texts) for slug, texts in rules.items()} == {
        "exhaustion": ["dehydration", "malnutrition", "suffocation"],
        "grappled": ["grappling"],
        "invisible": ["hide"],
        "unconscious": ["damage-and-healing-dropping-to-0-hit-points"],
    }
    assert "escape DC" in rules["grappled"]["grappling"]


def test_no_entry_has_a_name_that_the_srd_left_out() -> None:
    names = re.compile(
        r"Lolth|Carrion Crawler Mucus|City of (?:Brass|Sigil)|Brass or Sigil|Lady of Pain|Dispater"
    )
    canonical = Path(dnd5e_srd_data.__file__).parent / "canonical"
    assert [
        path.name
        for path in sorted(canonical.rglob("*.json"))
        if names.search(path.read_text("utf-8"))
    ] == []


@pytest.mark.parametrize(
    ("page", "text"),
    [
        ("<p>One</p><p>Two <em>three</em></p>", "One\n\nTwo three"),
        ("<p>All:</p><ul><li><p>a</p></li><li>b</li></ul>", "All:\n\n- a\n- b"),
        ("<ol><li>a</li><li>b</li></ol><ol><li>c</li></ol>", "1. a\n2. b\n\n1. c"),
        ("<p>[[/check ability=str skill=ath dc=15]]</p>", "DC 15 Strength (Athletics)"),
        ("<p>[[/save 10 con]]</p>", "DC 10 Constitution"),
        ("<p>[[/damage 1d6 fire average]] damage</p>", "3 (1d6) Fire damage"),
        ("<p>&amp;Reference[Prone] and &amp;Reference[Rest]{rests}</p>", "Prone and rests"),
        ("<p>@UUID[Compendium.a.b.Item.c]{Net}</p>", "Net"),
        (
            "<p>An &amp;Reference[armorclass], with &amp;Reference[advantage]</p>",
            "An Armor Class, with Advantage",
        ),
    ],
)
def test_a_journal_page_becomes_plain_text(page: str, text: str) -> None:
    assert rules_text(page) == text


def test_a_correction_that_no_longer_fits_stops_the_regen() -> None:
    with pytest.raises(RuntimeError, match="upstream changed falling"):
        _corrected("falling", "appendices/rules-glossary.yml", "Something else.")


def test_markup_that_is_not_known_stops_the_regen() -> None:
    with pytest.raises(RuntimeError, match="unknown command"):
        rules_text("<p>[[/summon wolf]]</p>")
    with pytest.raises(RuntimeError, match="markup left"):
        rules_text("<p>@Actor[wolf]</p>")


def test_every_loader_serves_rules() -> None:
    falling = _LOADER.get_rule("falling")
    assert isinstance(falling, Rule)
    house = falling.model_copy(update={"slug": "hb-falling"})
    overlay = OverlayAssetLoader(base=_LOADER, overlay=MemoryAssetLoader(rules=[house]))
    assert overlay.get_rule("falling") == falling
    assert overlay.get_rule("hb-falling") is house
    assert ("rules", "hb-falling") in overlay
    assert ("rules", "falling") in _LOADER
    assert _LOADER.get_rule("nope") is None
    assert overlay.get_rule("nope") is None
