"""The loader hands every caller the same entry, so nobody may change one."""

from __future__ import annotations

import asyncio

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine import configure_lib_loader
from scripts.fight_check import play

GETTERS = {
    "spells": BundledAssetLoader.get_spell,
    "monsters": BundledAssetLoader.get_monster,
    "items": BundledAssetLoader.get_item,
    "conditions": BundledAssetLoader.get_condition,
    "classes": BundledAssetLoader.get_class,
    "subclasses": BundledAssetLoader.get_subclass,
    "species": BundledAssetLoader.get_species,
    "feats": BundledAssetLoader.get_feat,
    "features": BundledAssetLoader.get_feature,
}


@pytest.fixture(scope="module")
def used() -> BundledAssetLoader:
    """A loader that a good many fights were played with."""
    loader = BundledAssetLoader()
    configure_lib_loader(loader)
    for number in range(30):
        asyncio.run(play(number))
    return loader


@pytest.mark.parametrize("category", GETTERS)
def test_fights_leave_the_entries_as_they_were(used: BundledAssetLoader, category: str) -> None:
    get, fresh = GETTERS[category], BundledAssetLoader()
    slugs = fresh.list_slugs(category)
    assert slugs
    assert [slug for slug in slugs if get(used, slug) != get(fresh, slug)] == []
