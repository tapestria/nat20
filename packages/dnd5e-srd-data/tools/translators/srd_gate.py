"""SRD license gate — three-source agreement on SRD-ness.

Three sources:
- Foundry pack metadata (pack file's CC-BY-4.0 tag)
- open5e v2 doc partition (SRD slugs are in specific document IDs)
- 5e-bits/5e-database ``srd`` boolean

Unanimous TRUE → SRD passes. Anything else → quarantine to
non_srd_excluded.json with the reason recorded.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

#: What upstream tags as SRD content, though no transcription of the SRD 5.2 has it.
NOT_IN_THE_SRD = {"spells24/2nd-level/arcane-vigor"}
#: What the SRD 5.2 has, though upstream's document lacks the tag. ``tests/test_srd_text.py``
#: holds each against the SRD's text.
UNTAGGED = {
    "actors24/beast/giant-centipede",
    "actors24/beast/giant-wasp",
    "spells24/1st-level/ice-knife",
}
#: What the SRD 5.2.1 added to the SRD 5.2.
ONLY_IN_5_2_1 = {
    "equipment24/armor/magical/sentinel-shield",
    "equipment24/armor/magical/shield-of-the-cavalier",
    "equipment24/consumables/potions/elixir-of-health",
    "equipment24/consumables/potions/potion-of-invulnerability",
    "equipment24/consumables/potions/potion-of-longevity",
    "equipment24/consumables/potions/potion-of-vitality",
    "equipment24/equipment/bead-of-nourishment",
    "equipment24/equipment/cloak-of-invisibility",
    "equipment24/equipment/gloves-of-thievery",
    "equipment24/equipment/hat-of-many-spells",
    "equipment24/equipment/rods/rod-of-resurrection",
    "equipment24/equipment/sending-stones",
    "equipment24/weapons/magical/energy-bow",
    "equipment24/weapons/magical/quarterstaff-of-the-acrobat",
    "equipment24/weapons/magical/thunderous-greatclub",
}


def document_name(yaml_path: Path) -> str:
    """Its path under Foundry's ``packs/_source``, without the suffix."""
    return yaml_path.as_posix().rpartition("/packs/_source/")[2].removesuffix(".yml")


@dataclass(frozen=True)
class SrdSourceVerdict:
    foundry_srd: bool | None
    open5e_srd: bool | None
    five_e_bits_srd: bool | None


@dataclass(frozen=True)
class GateDecision:
    is_srd: bool
    quarantine_reason: str | None


def gate_decision(v: SrdSourceVerdict) -> GateDecision:
    verdicts = [v.foundry_srd, v.open5e_srd, v.five_e_bits_srd]
    if any(x is None for x in verdicts):
        missing = [
            name
            for name, val in zip(["foundry", "open5e", "five_e_bits"], verdicts, strict=True)
            if val is None
        ]
        return GateDecision(is_srd=False, quarantine_reason=f"missing_source:{','.join(missing)}")
    if all(x is True for x in verdicts):
        return GateDecision(is_srd=True, quarantine_reason=None)
    if all(x is False for x in verdicts):
        return GateDecision(is_srd=False, quarantine_reason="unanimous_non_srd")
    return GateDecision(is_srd=False, quarantine_reason="disagreement")
