"""The SRD 5.2 spells and features that teleport within a fight.

The canonical dataset carries where they lead only as prose (Foundry's activity
model has no field for it), so the engine keeps a typed registry keyed by slug, as
it does for forced movement (``forced_movement.py``). A teleport that needs more
than a destination on the map (Teleport's roll, Teleportation Circle's sigils, a
Boon's trigger after another action) is not here. Pure data: no orchestrator import.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Teleport:
    range_ft: int
    #: "an unoccupied space you can see"
    seen: bool = True
    #: "You can also teleport one willing creature ... within 5 feet of you".
    takes_a_companion: bool = False


TELEPORT_SPELLS: dict[str, Teleport] = {
    # "you teleport up to 30 feet to an unoccupied space you can see."
    "misty-step": Teleport(30),
    # "You teleport to a location within range. ... It can be a place you can
    # see, one you can visualize, or one you can describe".
    "dimension-door": Teleport(500, seen=False, takes_a_companion=True),
}

TELEPORT_FEATURES: dict[str, Teleport] = {
    # Goliath: "you magically teleport up to 30 feet to an unoccupied space you
    # can see."
    "clouds-jaunt": Teleport(30),
}

__all__ = ["TELEPORT_FEATURES", "TELEPORT_SPELLS", "Teleport"]
