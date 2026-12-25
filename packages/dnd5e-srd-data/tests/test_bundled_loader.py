import shutil
from pathlib import Path

import pytest

from dnd5e_srd_data import BundledAssetLoader, Monster, Weapon

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "canonical"


@pytest.fixture
def loader() -> BundledAssetLoader:
    return BundledAssetLoader(root=FIXTURE_ROOT)


def test_bundled_loader_finds_monster_in_fixture_tree(loader: BundledAssetLoader):
    m = loader.get_monster("test-goblin")
    assert isinstance(m, Monster)
    assert m.name == "Test Goblin"


def test_bundled_loader_returns_none_for_unknown(loader: BundledAssetLoader):
    assert loader.get_monster("nonexistent") is None


def test_bundled_loader_finds_weapon(loader: BundledAssetLoader):
    w = loader.get_weapon("test-longsword")
    assert isinstance(w, Weapon)
    assert w.name == "Test Longsword"


def test_bundled_loader_lists_slugs(loader: BundledAssetLoader):
    assert "test-goblin" in loader.list_slugs("monsters")
    assert "test-longsword" in loader.list_slugs("items")


def test_an_entry_is_read_once(tmp_path: Path):
    root = tmp_path / "canonical"
    shutil.copytree(FIXTURE_ROOT, root)
    loader = BundledAssetLoader(root=root)
    goblin, longsword = loader.get_monster("test-goblin"), loader.get_weapon("test-longsword")
    assert goblin is not None
    assert longsword is not None
    shutil.rmtree(root)
    assert loader.get_monster("test-goblin") is goblin
    assert loader.get_item("test-longsword") is longsword


def test_a_name_that_found_nothing_is_not_remembered(tmp_path: Path):
    root = tmp_path / "canonical"
    (root / "monsters").mkdir(parents=True)
    loader = BundledAssetLoader(root=root)
    assert loader.get_monster("test-goblin") is None
    shutil.copy(FIXTURE_ROOT / "monsters" / "test-goblin.json", root / "monsters")
    assert loader.get_monster("test-goblin") is not None


def test_an_entry_is_kept_under_its_own_slug_alone(tmp_path: Path):
    """A host may look up what a stranger sent it, and one file has any number of paths."""
    root = tmp_path / "canonical"
    shutil.copytree(FIXTURE_ROOT, root)
    loader = BundledAssetLoader(root=root)
    assert loader.get_monster("././test-goblin") is not None
    shutil.rmtree(root)
    assert loader.get_monster("././test-goblin") is None


def test_bundled_get_spell_by_uuid():
    loader = BundledAssetLoader()
    spell = loader.get_spell("lightning-bolt")
    assert spell is not None
    assert spell.foundry_uuid
    assert loader.get_spell_by_uuid(spell.foundry_uuid) is not None
    assert loader.get_spell_by_uuid(spell.foundry_uuid).slug == "lightning-bolt"
    assert loader.get_spell_by_uuid("Compendium.dnd5e.spells24.Item.missing") is None


def test_bundled_mage_and_dragon_carry_their_spellcasting_ability():
    loader = BundledAssetLoader()
    assert loader.get_monster("mage").spellcasting_ability == "int"
    # Verified against raw_sources/foundry/packs/_source/actors24/dragon/
    # adult-red-dragon.yml: the 2024 SRD adult red dragon carries an innate
    # Charisma-based spellcasting ability.
    assert loader.get_monster("adult-red-dragon").spellcasting_ability == "cha"
    # The wolf has no cast activity at all, so it is never tagged.
    assert loader.get_monster("wolf").spellcasting_ability is None
    # Stone Golem's Slow trait casts with Constitution — the rare valid
    # non-mental spellcasting ability (also true of Sea Hag).
    assert loader.get_monster("stone-golem").spellcasting_ability == "con"
    # Ghost's Horrifying Visage carries its real ability (cha) on the cast
    # activity even though the top-level attributes.spellcasting field is
    # left at Foundry's "str" non-caster placeholder.
    assert loader.get_monster("ghost").spellcasting_ability == "cha"
    # Cloaker's top-level field is empty; its cast activity's own ability
    # (wis) is still recovered.
    assert loader.get_monster("cloaker").spellcasting_ability == "wis"
    # A non-caster (no cast activity at all) is never tagged, even though it
    # has ability scores like any other monster.
    assert loader.get_monster("tiny-animated-object").spellcasting_ability is None
    # Upstream has the "str" placeholder for the Mummy Lord, whose trait says Wisdom.
    assert loader.get_monster("mummy-lord").spellcasting_ability == "wis"
    # A hag's own spells go by her own ability, though more of the spells in
    # her stat block are her coven's, by Intelligence.
    assert loader.get_monster("green-hag").spellcasting_ability == "wis"
    assert loader.get_monster("sea-hag").spellcasting_ability == "con"


# Known legacy-pack cast reference: rod-of-alertness delegates to the 2014
# "spells" compendium, which the SRD 5.2 corpus does not carry. Tracked as
# upstream data debt — every other cast uuid must resolve.
_KNOWN_UNRESOLVABLE_CAST_UUIDS = {"Compendium.dnd5e.spells.Item.Mzh95utKDPIrjiH8"}


def test_every_item_cast_uuid_resolves_against_spell_corpus():
    loader = BundledAssetLoader()
    unresolved: dict[str, str] = {}
    for slug in loader.list_slugs("items"):
        item = loader.get_item(slug)
        assert item is not None
        for activity in item.activities:
            uuid = getattr(getattr(activity, "spell", None), "uuid", "")
            if not uuid or uuid in _KNOWN_UNRESOLVABLE_CAST_UUIDS:
                continue
            if loader.get_spell_by_uuid(uuid) is None:
                unresolved[slug] = uuid
    assert unresolved == {}


def test_bundled_loader_reads_conditions_category(loader: BundledAssetLoader):
    from dnd5e_srd_data.schema.condition import Condition, ConditionEffectKind

    prone = loader.get_condition("test-prone")
    assert isinstance(prone, Condition)
    assert prone.effects[0].kind is ConditionEffectKind.ADVANTAGE_ATTACKS_AGAINST
    assert loader.list_conditions() == ["test-prone"]
    assert loader.get_condition("missing") is None
    assert ("conditions", "test-prone") in loader


def test_conditions_is_a_loader_category():
    from dnd5e_srd_data.loader import _CATEGORIES

    assert "conditions" in _CATEGORIES


def test_traits_is_a_loader_category():
    from dnd5e_srd_data.loader import _CATEGORIES

    assert "traits" in _CATEGORIES
