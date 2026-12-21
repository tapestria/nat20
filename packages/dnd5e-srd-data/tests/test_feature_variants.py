"""A feature slug shared by several upstream documents keeps each one's text."""

from datetime import date
from pathlib import Path

from dnd5e_srd_data.schema.feature import Feature
from tools.translators.foundry import translate_feature_yaml

_INGEST = {"ingest_date": date(2026, 6, 4), "ingest_version": "foundry-translator-v1"}


def _write_feature(
    packs: Path, owner: str, identifier: str, text: str, *, srd: bool = True
) -> Path:
    path = packs / "classes24" / owner / "class-features" / f"{identifier}.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"_id: id-{owner}\n"
        f"name: {identifier}\n"
        "type: feat\n"
        f"flags: {{srd: {str(srd).lower()}}}\n"
        "system:\n"
        f"  identifier: {identifier}\n"
        f"  description: {{value: '<p>{text}</p>'}}\n",
        encoding="utf-8",
    )
    return path


def test_every_document_sharing_a_slug_becomes_a_variant(tmp_path: Path) -> None:
    packs = tmp_path / "_source"
    wizard = _write_feature(packs, "wizard", "spellcasting", "Arcane study.")
    bard = _write_feature(packs, "bard", "spellcasting", "Song and verse.")
    _write_feature(packs, "homebrew", "spellcasting", "Not licensed.", srd=False)

    from_wizard = translate_feature_yaml(wizard, **_INGEST)
    from_bard = translate_feature_yaml(bard, **_INGEST)

    assert from_wizard.variants == from_bard.variants
    assert [(v.source_slug, v.foundry_id) for v in from_wizard.variants] == [
        ("bard", "id-bard"),
        ("wizard", "id-wizard"),
    ]
    assert "Song and verse." in from_wizard.variants[0].description
    assert "Arcane study." in from_wizard.description
    assert from_wizard.variants[0].source_url.endswith(
        "/classes24/bard/class-features/spellcasting.yml"
    )


def test_unshared_feature_has_no_variants_and_omits_the_key(tmp_path: Path) -> None:
    path = _write_feature(tmp_path / "_source", "barbarian", "rage", "Primal fury.")

    feature = translate_feature_yaml(path, **_INGEST)

    assert feature.variants == []
    assert "variants" not in feature.model_dump(mode="json")
    assert "variants" not in feature.model_dump_json()
    assert Feature.model_validate(feature.model_dump(mode="json")) == feature


def test_serialization_schema_still_describes_the_fields() -> None:
    schema = Feature.model_json_schema(mode="serialization")
    assert {"slug", "description", "variants"} <= set(schema["properties"])
