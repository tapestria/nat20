"""Reads a battlefield from a map's file: Universal VTT version 1 with one more key,
``fight_map``:

    {"version": 1, "cell_ft": 5,
     "blocked": [[x, y], ...], "half_cover": [...], "difficult": [...],
     "starts": {"party": [[x, y], ...], "foes": [...]}}

Cells count from 0 at the top left, and starts are best first. Thin walls are the file's
``line_of_sight``. The rest of the file is for other programs.

Version 2 is a map whose ground lies at different heights, and has two more keys:

     "heights": {"10": [[x, y], ...]},
     "stairs": [[[x, y], [x, y]], ...]

``heights`` names the cells at each height in feet but 0, and ``stairs`` the pairs of
neighbors that one steps between, the lower first."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from itertools import pairwise
from typing import Any

from dnd5e_engine import GridScene, WallSegment, cell_id
from dnd5e_engine.spatial import GridTopology

from glitnir_mcp.errors import GameError
from glitnir_mcp.maps import BattleMap

MOST_ON_A_SIDE, MOST_CELLS = 60, 2500
_KEYS = {"version", "cell_ft", "blocked", "half_cover", "difficult", "starts"}
_KEYS_OF = {1: _KEYS, 2: _KEYS | {"heights", "stairs"}}
_LOWEST_FT, _HIGHEST_FT = -20, 45
# From the lowest ground of a map to its highest: a drawing has one digit for a height.
_MOST_RISE_FT = 45
_CODE = re.compile(r"[a-z0-9-]{1,40}")
_Corner = tuple[int, int]


class _UnusableError(ValueError):
    pass


def read_map_file(file: Any, *, party: int, foes: int) -> BattleMap:
    """The battlefield, with places to start for so many. A map no fight can be played
    on is refused."""
    try:
        return _read(file, party, foes)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
        raise GameError(
            "A fight can't be played on this map: its file is damaged or of a kind this server "
            "doesn't know. Take another map."
        ) from exc


def map_code(file: Any) -> str | None:
    """The map's code, if the file has one that can be shown."""
    try:
        code = file["made_by"]["code"]
    except (KeyError, IndexError, TypeError):
        return None
    return code if isinstance(code, str) and _CODE.fullmatch(code) else None


def _read(file: Mapping[str, Any], party: int, foes: int) -> BattleMap:
    notes = file["fight_map"]
    wide, high = _size(file)

    def cells(given: list[Any]) -> list[str]:
        if not all(isinstance(one, list) and len(one) == 2 for one in given):
            raise _UnusableError("cells are pairs of numbers")
        return [cell_id(_whole(x, wide - 1), _whole(y, high - 1)) for x, y in given]

    blocked = set(cells(notes["blocked"]))
    tall = notes["version"] == 2
    scene = GridScene(
        width=wide,
        height=high,
        blocked_cells=sorted(blocked),
        wall_segments=_thin_walls(file["line_of_sight"], wide, high, blocked),
        cover_cells=dict.fromkeys(cells(notes["half_cover"]), "half"),
        difficult_terrain_cells=cells(notes["difficult"]),
        # The engine checks that a pair is side by side and one step apart.
        elevation_ft=_heights(notes["heights"], cells) if tall else {},
        stairs=[(low, top) for low, top in map(cells, notes["stairs"])] if tall else [],
    )
    ground = GridTopology(scene)
    if tall:
        _check_heights(scene, ground)
    ours, theirs = cells(notes["starts"]["party"]), cells(notes["starts"]["foes"])
    every = [*ours, *theirs]
    if len(set(every)) < len(every) or blocked & set(every):
        raise _UnusableError("two creatures on one cell, or one in a wall")
    if len(ours) < party or len(theirs) < foes:
        raise GameError(
            f"This map has places for {len(ours)} heroes and {len(theirs)} foes, and this fight "
            f"has {party} on the party's side and {foes} foes. change_map with `sides` changes "
            "how many start on it."
        )
    standing = [*ours[:party], *theirs[:foes]]
    met = ground.reachable_cells(standing[0], 10 * wide * high)
    if any(cell not in met for cell in standing):
        raise GameError(
            "On this map the two sides can't reach each other. change_map can add a door or steps "
            "(add_link) or move what stands in the way."
        )
    return BattleMap(scene=scene, party=tuple(ours), foes=tuple(theirs))


def _size(file: Mapping[str, Any]) -> tuple[int, int]:
    """The map's columns and rows, once the file is one of this format."""
    grid, notes = file["resolution"], file["fight_map"]
    version = _whole(notes["version"], max(_KEYS_OF))
    if notes.keys() != _KEYS_OF[version] or notes["cell_ft"] != 5:
        raise _UnusableError("another version")
    if notes["starts"].keys() != {"party", "foes"}:
        raise _UnusableError("another side")
    if any(grid["map_origin"][axis] for axis in "xy"):
        raise _UnusableError("a part of a bigger map")
    if any(door["closed"] for door in file["portals"]):
        raise _UnusableError("a closed door")
    wide, high = (_whole(grid["map_size"][axis], MOST_ON_A_SIDE) for axis in "xy")
    if wide * high > MOST_CELLS:
        raise _UnusableError("too big")
    return wide, high


def _check_heights(scene: GridScene, ground: GridTopology) -> None:
    """Refuse ground that rises too far, and steps that nobody could take as they are named."""
    floor = {
        ground.elevation_ft(cell)
        for x in range(scene.width)
        for y in range(scene.height)
        if ground.is_valid_cell(cell := cell_id(x, y))
    }
    if max(floor) - min(floor) > _MOST_RISE_FT:
        raise _UnusableError("too far from the lowest ground to the highest")
    if len(set(scene.stairs)) < len(scene.stairs):
        raise _UnusableError("a step named twice")
    for low, top in scene.stairs:
        if ground.elevation_ft(low) > ground.elevation_ft(top):
            raise _UnusableError("a step named from its top")
        if not ground.is_valid_cell(low) or ground.edge_distance(low, top) is None:
            raise _UnusableError("a step into a wall")


def _heights(
    given: Mapping[str, list[Any]], cells: Callable[[list[Any]], list[str]]
) -> dict[str, int]:
    """How high each cell lies that isn't at 0."""
    feet: dict[str, int] = {}
    for height, named in given.items():
        ft = int(height)
        if str(ft) != height or not ft or ft % 5 or not _LOWEST_FT <= ft <= _HIGHEST_FT:
            raise _UnusableError("no height of this format")
        for cell in cells(named):
            if cell in feet:
                raise _UnusableError("two heights for one cell")
            feet[cell] = ft
    if not feet:
        raise _UnusableError("level ground is version 1")
    return feet


def _whole(number: Any, most: int) -> int:
    """The format writes some whole numbers as 3.0."""
    if isinstance(number, bool) or not isinstance(number, int | float):
        raise _UnusableError("no number")
    if not 0 <= number <= most or number != int(number):
        raise _UnusableError("no whole number on the map")
    return int(number)


def _thin_walls(
    lines: list[list[Mapping[str, Any]]], wide: int, high: int, blocked: set[str]
) -> list[WallSegment]:
    """The walls between two open cells, one for each side of a cell. The others go round
    blocked cells or the map's edge, which nobody crosses anyway."""
    sides: set[tuple[_Corner, _Corner]] = set()
    for line in lines:
        for a, b in pairwise(line):
            ends = [(_whole(p["x"], wide), _whole(p["y"], high)) for p in (a, b)]
            (left, top), (right, bottom) = sorted(ends)
            if left != right and top != bottom:
                raise _UnusableError("a slanted wall")
            sides |= {((left, y), (left, y + 1)) for y in range(top, bottom)}
            sides |= {((x, top), (x + 1, top)) for x in range(left, right)}

    def between_open_cells(side: tuple[_Corner, _Corner]) -> bool:
        (x, y), (right, _) = side
        near = (x, y - 1) if right > x else (x - 1, y)
        inside = min(near) >= 0 and x < wide and y < high
        return inside and not {cell_id(*near), cell_id(x, y)} & blocked

    return [
        WallSegment(x1=a[0], y1=a[1], x2=b[0], y2=b[1])
        for a, b in sorted(sides)
        if between_open_cells((a, b))
    ]


__all__ = ["MOST_CELLS", "MOST_ON_A_SIDE", "map_code", "read_map_file"]
