"""Every always-on class feature a class grants is that class's own document.

Foundry gives the Barbarian's and the Monk's Unarmored Defense the same
identifier; unscoped, the Monk's document overwrote the Barbarian's and a
Barbarian's granted ``unarmored-defense`` resolved to the Monk's formula.
"""

from dnd5e_srd_data.loader import BundledAssetLoader

LOADER = BundledAssetLoader()


def test_granted_class_features_with_passive_effects_belong_to_the_granting_class() -> None:
    foreign = []
    for class_slug in LOADER.list_slugs("classes"):
        cls = LOADER.get_class(class_slug)
        assert cls is not None
        for grant in cls.granted_features:
            if grant.ref_type != "feature":
                continue
            feature = LOADER.get_feature(grant.slug)
            if feature is None or feature.feature_type != "class_feature":
                continue
            if feature.passive_effects and feature.source_slug != class_slug:
                foreign.append((class_slug, grant.slug, feature.source_slug))
    assert foreign == []


def test_barbarian_and_monk_unarmored_defense_carry_their_own_formula() -> None:
    barbarian = LOADER.get_feature("unarmored-defense")
    monk = LOADER.get_feature("unarmored-defense-monk")
    assert barbarian is not None and monk is not None
    assert barbarian.source_slug == "barbarian"
    assert [c.value for p in barbarian.passive_effects for c in p.changes] == ["unarmoredBarb"]
    assert monk.source_slug == "monk"
    assert [c.value for p in monk.passive_effects for c in p.changes] == ["unarmoredMonk"]
    monk_class = LOADER.get_class("monk")
    assert monk_class is not None
    assert "unarmored-defense-monk" in {g.slug for g in monk_class.granted_features}


# Features more than one class grants under one bare slug.
_SHARED_CLASS_FEATURES = (
    "evasion",
    "expertise",
    "extra-attack",
    "fighting-style",
    "spellcasting",
    "weapon-mastery",
)


def _granting_classes(feature_slug: str) -> set[str]:
    granting = set()
    for class_slug in LOADER.list_slugs("classes"):
        cls = LOADER.get_class(class_slug)
        assert cls is not None
        if feature_slug in {g.slug for g in cls.granted_features if g.ref_type == "feature"}:
            granting.add(class_slug)
    return granting


def test_shared_class_features_carry_a_variant_for_every_granting_class() -> None:
    for slug in _SHARED_CLASS_FEATURES:
        feature = LOADER.get_feature(slug)
        assert feature is not None
        granting = _granting_classes(slug)
        assert len(granting) > 1, slug
        by_class = {v.source_slug: v for v in feature.variants}
        assert set(by_class) == granting, slug
        assert len(by_class) == len(feature.variants), slug
        for class_slug, variant in by_class.items():
            assert variant.description, (slug, class_slug)
            assert variant.foundry_id, (slug, class_slug)
            assert f"/classes24/{class_slug}/" in variant.source_url, (slug, class_slug)


def test_every_feature_granted_by_several_classes_has_variants() -> None:
    granted = {
        g.slug
        for class_slug in LOADER.list_slugs("classes")
        for g in LOADER.get_class(class_slug).granted_features  # type: ignore[union-attr]
        if g.ref_type == "feature"
    }
    shared = {slug for slug in granted if len(_granting_classes(slug)) > 1}
    assert shared == set(_SHARED_CLASS_FEATURES)


def test_description_is_the_variant_of_the_source_class() -> None:
    for slug in LOADER.list_slugs("features"):
        feature = LOADER.get_feature(slug)
        assert feature is not None
        if not feature.variants:
            continue
        own = {v.source_slug: v for v in feature.variants}[feature.source_slug]
        assert own.description == feature.description, slug
        assert own.foundry_id == feature.foundry_id, slug
        assert own.source_url == feature.provenance.source_url, slug


def test_each_class_variant_reads_in_that_class_voice() -> None:
    spellcasting = LOADER.get_feature("spellcasting")
    expertise = LOADER.get_feature("expertise")
    assert spellcasting is not None and expertise is not None
    paladin = {v.source_slug: v for v in spellcasting.variants}["paladin"]
    assert "Paladin" in paladin.description
    assert "student of arcane magic" not in paladin.description
    bard = {v.source_slug: v for v in expertise.variants}["bard"]
    assert "Rogue level" not in bard.description
