"""Rule schema — the SRD 5.2 rules text: its glossary and the rules of play.

The text is prose for a reader. What the rules engine enforces of it is the engine's
own code, and the glossary's conditions are their own category (``condition.py``).
"""

from __future__ import annotations

from pydantic import BaseModel

from dnd5e_srd_data.schema.common import Provenance, ReviewState


class Rule(BaseModel):
    slug: str
    """An entry of the rules glossary has its name's slug (``grappling``), and a section
    of a chapter has the chapter in front (``combat-cover``)."""
    name: str
    chapter: str
    """What the rule is part of: ``Rules Glossary``, ``Combat``, ``Spells``."""
    description: str
    """Paragraphs with a blank line between them. A table has a line for each row, with
    `` | `` between its cells."""
    provenance: Provenance
    review: ReviewState
