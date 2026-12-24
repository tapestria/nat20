"""How far a monster's attacks go, what its actions deal, their kind and how often they
come, as the stat blocks of the SRD 5.2 print them."""

from __future__ import annotations

import pytest

from dnd5e_srd_data import BundledAssetLoader
from dnd5e_srd_data.schema.common import AttackActivity, SaveActivity
from dnd5e_srd_data.schema.monster import MonsterAction, MonsterActionKind

LOADER = BundledAssetLoader()


def _action(slug: str, name: str) -> MonsterAction:
    monster = LOADER.get_monster(slug)
    assert monster is not None
    return next(a for a in monster.actions if a.slug == name)


@pytest.mark.parametrize(
    ("slug", "name", "kind", "feet"),
    [
        # Melee Attack Roll: "reach N ft."
        ("adult-red-dragon", "rend", "melee", "10"),
        ("tarrasque", "bite", "melee", "15"),
        ("balor", "flame-whip", "melee", "30"),
        ("roper", "tentacle", "melee", "60"),
        # Upstream's item has none, or another one.
        ("adult-green-dragon", "rend", "melee", "10"),
        ("kraken", "tentacle", "melee", "30"),
        ("mimic", "pseudopod", "melee", "5"),
        # Ranged Attack Roll: "range N ft." or "range N/M ft."
        ("medusa", "poison-ray", "ranged", "150"),
        ("frost-giant", "great-bow", "ranged", "150"),
        ("bandit-captain", "pistol", "ranged", "30"),
        ("hill-giant", "trash-lob", "ranged", "60"),
        # Melee or Ranged Attack Roll: "reach 5 ft. or range 120 ft."
        ("mage", "arcane-burst", "", "120"),
        ("ogre", "javelin", "", "30"),
    ],
)
def test_an_attack_goes_as_far_as_its_stat_block_says(
    slug: str, name: str, kind: str, feet: str
) -> None:
    attack = next(a for a in _action(slug, name).activities if isinstance(a, AttackActivity))
    assert (attack.attack.type.value, attack.range.value, attack.range.units) == (kind, feet, "ft")


def test_every_ranged_attack_has_a_range() -> None:
    without = [
        f"{slug}/{action.slug}"
        for slug in LOADER.list_slugs("monsters")
        if (monster := LOADER.get_monster(slug)) is not None
        for action in [*monster.actions, *monster.legendary_actions]
        for activity in action.activities
        if isinstance(activity, AttackActivity)
        and activity.attack.type.value != "melee"
        and not (activity.range.units == "ft" and int(activity.range.value or 0) >= 20)
    ]
    assert without == []


def test_actions_upstream_leaves_incomplete() -> None:
    """ "Possession (Recharge 6)", "Gore (Recharge 5–6)", "Roar (3/Day)", a Multiattack whose
    text names its actions, and "can't take this action again until the start of its next
    turn"."""
    assert _action("ghost", "possession").recharge == "6"
    assert _action("minotaur-of-baphomet", "gore").recharge == "5-6"
    assert _action("succubus", "charm").recharge is None
    assert _action("sphinx-of-valor", "roar").uses_per_day == 3
    text = _action("ancient-gold-dragon", "multiattack").description
    assert "three [[/item Rend]] attacks" in text
    assert "[[/item Weakening Breath]]" in text
    mummy_lord = LOADER.get_monster("mummy-lord")
    assert mummy_lord is not None
    glare = next(a for a in mummy_lord.legendary_actions if a.slug == "glare")
    assert "can't take this action again until the start of its next turn" in glare.description


def test_the_damage_of_every_attack_and_save_has_a_type() -> None:
    """The engine deals nothing of a part without one. What follows an action's first attack
    or save, such as a wound that bleeds later, is left to its text."""
    without = []
    for slug in LOADER.list_slugs("monsters"):
        monster = LOADER.get_monster(slug)
        assert monster is not None
        for action in [*monster.actions, *monster.legendary_actions]:
            first = next(
                (a for a in action.activities if isinstance(a, (AttackActivity, SaveActivity))),
                None,
            )
            parts = first.damage.parts if first is not None else []
            if any((part.number or part.bonus) and not part.types for part in parts):
                without.append(f"{slug}/{action.slug}")
    assert without == []


@pytest.mark.parametrize(
    ("slug", "name", "first"),
    [
        ("barbed-devil", "claws", (2, 6, "", ["piercing"])),  # "10 (2d6 + 3) Piercing"
        ("barbed-devil", "tail", (2, 10, "", ["slashing"])),  # "14 (2d10 + 3) Slashing"
        ("behir", "lightning-breath", (12, 10, "", ["lightning"])),  # "66 (12d10) Lightning"
        ("cultist", "ritual-sickle", (1, 4, "", ["slashing"])),  # "3 (1d4 + 1) Slashing"
        ("frost-giant", "frost-axe", (2, 12, "", ["slashing"])),  # "19 (2d12 + 6) Slashing"
        ("giant-fire-beetle", "bite", (None, 0, "1", ["fire"])),  # "1 Fire"
        ("mummy-lord", "dreadful-glare", (6, 6, "4", ["psychic"])),  # "25 (6d6 + 4) Psychic"
        ("otyugh", "tentacle-slam", (3, 8, "@abilities.str.mod", ["bludgeoning"])),  # "16"
        ("purple-worm", "tail-stinger", (2, 6, "", ["piercing"])),  # "16 (2d6 + 9) Piercing"
        ("vampire-familiar", "umbral-dagger", (1, 4, "", ["piercing"])),  # "5 (1d4 + 3) Piercing"
        ("wight", "life-drain", (1, 8, "2", ["necrotic"])),  # "6 (1d8 + 2) Necrotic"
    ],
)
def test_an_action_deals_what_its_stat_block_says(
    slug: str, name: str, first: tuple[int | None, int, str, list[str]]
) -> None:
    activity = _action(slug, name).activities[0]
    assert isinstance(activity, (AttackActivity, SaveActivity))
    part = activity.damage.parts[0]
    assert (part.number, part.denomination, part.bonus, part.types) == first


def test_an_action_is_the_kind_its_stat_block_lists_it_as() -> None:
    for slug, name in (("kraken", "swallow"), ("roper", "reel"), ("seahorse", "bubble-dash")):
        assert _action(slug, name).kind == MonsterActionKind.ACTION
    for slug, name in (("solar", "divine-aid"), ("unicorn", "unicorns-blessing")):
        assert _action(slug, name).kind == MonsterActionKind.BONUS_ACTION
    # "Swallow", among the Behir's Bonus Actions.
    assert _action("behir", "swallow").kind == MonsterActionKind.BONUS_ACTION


@pytest.mark.parametrize(
    ("slug", "ability"), [("green-hag", "wis"), ("mummy-lord", "wis"), ("sea-hag", "con")]
)
def test_a_caster_uses_the_ability_its_text_names(slug: str, ability: str) -> None:
    """ "using Wisdom as the spellcasting ability (spell save DC 17, …)"; a coven's shared
    spells are by Intelligence."""
    monster = LOADER.get_monster(slug)
    assert monster is not None
    assert monster.spellcasting_ability == ability
