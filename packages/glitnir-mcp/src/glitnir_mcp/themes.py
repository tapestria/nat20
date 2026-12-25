"""The colors a battle map has on the page of a fight: one set for each built-in map, and a
plain one for a map from elsewhere."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from glitnir_mcp.maps import MapName

# What the ground that costs double movement looks like.
Slow = Literal["brush", "chasm", "mud", "rubble", "water"]
# Column and row of the first cell, then how many columns and rows.
Patch = tuple[int, int, int, int]


@dataclass(frozen=True)
class Theme:
    floor: str
    slow: str
    solid: str
    # Tables, crates and other low cover.
    low: str
    slow_is: Slow = "rubble"
    # Ground below the map's own, where it is of another kind.
    below: str | None = None
    # What is laid over the floor, such as the planks of a bridge.
    laid: str | None = None
    laid_at: tuple[Patch, ...] = ()
    # Whether the floor is of planks, and whether what is laid over it is.
    planks: bool = False
    laid_planks: bool = True
    # Whether what blocks the way are trees or rocks, and no walls.
    round: bool = False


_WOOD = "#a87c4f"
_PLAIN = Theme("#b5ab99", "#93866f", "#403b36", "#8a6a48")
_THEMES: dict[MapName, Theme] = {
    "open-field": Theme("#a3b377", "#7f9258", "#4f5a3a", "#8a7a5c", "brush", round=True),
    "forest-road": Theme(
        "#93a768", "#74894c", "#3f5b36", "#8a6f4d", "brush",
        laid="#bda57c", laid_at=((0, 4, 20, 4),), laid_planks=False, round=True,
    ),
    "river-crossing": Theme(
        "#a0b173", "#5f9db5", "#6b6a5f", "#87765a", "water",
        laid=_WOOD, laid_at=((8, 5, 4, 2),), round=True,
    ),
    "cave": Theme("#a0958a", "#5a8a99", "#3a3430", "#77695c", "water"),
    "dungeon-rooms": Theme("#aca598", "#8b8272", "#3b3a40", "#86694a"),
    "temple-hall": Theme("#c4b99f", "#9e917a", "#4d463c", "#8f8878"),
    "tavern": Theme("#c0935f", "#9b7146", "#4a3222", "#7a4e2c", planks=True),
    "town-street": Theme("#b3aa9a", "#91856f", "#6a4a3a", "#8a6238"),
    "camp": Theme("#aeb07a", "#83904f", "#5a4630", "#8c6b45", "brush"),
    "crypt": Theme("#a29c90", "#7f796c", "#322f33", "#77737c"),
    "castle-courtyard": Theme("#b0a68f", "#8b8168", "#474440", "#8a6a45"),
    "ship-deck": Theme("#b98a58", "#33789a", "#4d3320", "#7d5733", "water", planks=True),
    "gorge-bridge": Theme(
        "#a5b077", "#5a5148", "#6c665c", "#867a66", "chasm",
        laid=_WOOD, laid_at=((7, 2, 7, 1), (6, 6, 7, 2)), round=True,
    ),
    "mine": Theme("#a48c6c", "#86704f", "#3a2f25", "#7b5a38"),
    "swamp": Theme("#a3ac6c", "#6d7648", "#39482b", "#7d6a48", "mud", round=True),
    "rooftops": Theme(
        "#b5705a", "#8f5746", "#46353a", "#7d5140", below="#7b7d84",
        laid="#cfa669", laid_at=((8, 2, 2, 1), (3, 5, 1, 2), (16, 5, 1, 2), (8, 10, 2, 1)),
    ),
    "sewer": Theme("#9da097", "#73834a", "#343836", "#74776f", "water"),
    "arena": Theme("#dbc08a", "#bb9e68", "#725a3a", "#9c7a4e"),
    "throne-room": Theme(
        "#b3a69c", "#8d8177", "#3b3541", "#82705f",
        laid="#97504f", laid_at=((8, 5, 3, 9),), laid_planks=False,
    ),
    "tower-stairs": Theme("#aba59b", "#878074", "#3d3934", "#866845"),
    "hilltop-ruin": Theme("#9dae6d", "#7a8c50", "#5c5852", "#83796a", "brush"),
}  # fmt: skip


def theme_of(map_name: str | None) -> Theme:
    return next((theme for name, theme in _THEMES.items() if name == map_name), _PLAIN)


def shade(color: str, by: float) -> str:
    """Lighter for a ``by`` above 0, up to white at 1, and darker below it."""
    parts = [int(color[i : i + 2], 16) for i in (1, 3, 5)]
    toward = [round(p + (255 - p) * by) if by > 0 else round(p * (1 + by)) for p in parts]
    return "#" + "".join(f"{part:02x}" for part in toward)


__all__ = ["Slow", "Theme", "shade", "theme_of"]
