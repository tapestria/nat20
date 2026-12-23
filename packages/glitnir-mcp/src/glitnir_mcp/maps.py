"""The battle maps a fight can take place on.

A map is drawn in text, one character for each 5-ft cell, and read into the
engine's grid. A fight keeps the grid it started on, so any other source that
draws the same way can supply one.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from dnd5e_engine import GridScene, cell_id, parse_cell

FLOOR, WALL, LOW, ROUGH = ".", "#", "=", "~"
# Where the two sides start, on plain floor.
_PARTY, _FOES = "P", "F"
_LEGEND = {
    WALL: "wall or other solid thing",
    LOW: "low cover, which can be crossed",
    ROUGH: "rough ground, which costs double movement",
}

MapName = Literal[
    "open-field",
    "forest-road",
    "river-crossing",
    "cave",
    "dungeon-rooms",
    "temple-hall",
    "tavern",
    "town-street",
    "camp",
]

_DRAWN: dict[MapName, str] = {
    # A road between trees. The foes wait on both sides of it.
    "forest-road": """
        #.~F.#..F~..#F.~..#~
        .~#.F~..#.F~..F#.~.#
        ~..#..~=...#~...F.#.
        .~....~..#.....~..~.
        ....................
        PPP.................
        PPP.................
        ....................
        .~..#..~.....~#..~..
        #..~.F..#=..F..~.#..
        .#.~..#F.~#..F~..~#.
        ~.#..~.F..~#.~.#...~
    """,
    # A river to wade through, or a bridge two cells wide to hold.
    "river-crossing": """
        ...#....~~~~...#....
        .....P..~~~~.F..F...
        ....P=..~~~~.=F.....
        ...~.P..~~~~...F.#..
        ....P...~~~~..F.....
        .....=.......=F.F...
        .....P.......=F.....
        ....P...~~~~...F....
        ...~....~~~~.F..F...
        ..#.....~~~~.=F.....
        ....=...~~~~........
        .......~~~~...#.....
    """,
    # Two chambers, a narrow way between them and a long way round by the pool.
    "cave": """
        ####################
        ##....####......####
        #....P.##..FF....###
        #...PP.##.#.FF.F..##
        #...PP=....~.F.F...#
        ##...P.##..~.FF.F.##
        ###..######..FF.####
        ##...#######..######
        #..~~..####..#######
        #.~~~~......=..#####
        ##.~~..####...######
        ####################
    """,
    # Two rooms, a corridor and two doorways to hold.
    "dungeon-rooms": """
        ####################
        #......#####.......#
        #...PP.#####F.F.F..#
        #...PP=.....=F.F...#
        #...PP.#####F.F.F..#
        #......#####.F.F.F.#
        ###.####...#..F....#
        ###.####.#.####.####
        ###......#......####
        ####################
    """,
    # Rows of pillars, an altar, and rubble where the roof came down.
    "temple-hall": """
        ####################
        #..................#
        #...#P..#..F#...#..#
        #....P......F.F....#
        #..~~.P.....=.F....#
        #..~.P......=F.F...#
        #....P......=F.F...#
        #.....P..~..=.F....#
        #.......~~..F.F....#
        #...#...#..F#...#..#
        #..................#
        ####################
    """,
    # A common room with tables, a counter and a kitchen with a second door.
    "tavern": """
        ################
        #...PP..#......#
        #...PP..#.F..F.#
        #...PP....F..F.#
        #.......#..F...#
        #.==.==.####.###
        #.......=..F...#
        #.==.==.=..F.F.#
        #.......=..F.F.#
        #.==.==....F.F.#
        #..............#
        ################
    """,
    # Houses, alleys between them, a cart and a market stall.
    "town-street": """
        ######..#####..#####
        ######..#####F.#####
        ######.F#####F.#####
        .......F....F.F.....
        ...PP...==...F......
        ...PP.......~.F.....
        ...PP..~......==....
        ............F.F.....
        ####..######F.######
        ####..######.F######
        ####..######..######
    """,
    # Tents around a fire, a palisade with a gate.
    "camp": """
        ....#######.########
        ....#........##....#
        ....#.##F....##....#
        ...P#.##.F..F..F...#
        ..PP.......F.=..F..#
        ..PP.......F.=..F..#
        ...P#.##.F..F..F...#
        ....#.##F....##....#
        .~..#........##....#
        ..~.################
    """,
}


@dataclass(frozen=True)
class BattleMap:
    """A battlefield and the cells each side starts on, best first."""

    scene: GridScene
    party: tuple[str, ...]
    foes: tuple[str, ...]


def read_map(drawing: str) -> BattleMap:
    """The map a drawing shows."""
    rows = drawing.split()
    marked: dict[str, list[str]] = {mark: [] for mark in (WALL, LOW, ROUGH, _PARTY, _FOES)}
    for y, row in enumerate(rows):
        for x, mark in enumerate(row):
            if mark != FLOOR:
                marked[mark].append(cell_id(x, y))
    return BattleMap(
        scene=GridScene(
            width=len(rows[0]),
            height=len(rows),
            blocked_cells=marked[WALL],
            cover_cells=dict.fromkeys(marked[LOW], "half"),
            difficult_terrain_cells=marked[ROUGH],
        ),
        party=_middle_first(marked[_PARTY]),
        foes=_middle_first(marked[_FOES]),
    )


def _middle_first(cells: list[str]) -> tuple[str, ...]:
    """A few creatures stand together, not strung out along the edge."""
    at = [parse_cell(cell) for cell in cells]
    x, y = (sum(axis) / len(at) for axis in zip(*at, strict=True))
    near = sorted(at, key=lambda c: (max(abs(c[0] - x), abs(c[1] - y)), c))
    return tuple(cell_id(*cell) for cell in near)


def battle_map(name: MapName, *, distance_ft: int) -> BattleMap:
    """A map of the library. Only the open field asks how far apart the sides are."""
    if name != "open-field":
        return read_map(_DRAWN[name])
    middle = (7, 8, 6, 9, 5, 10, 4, 11, 3, 12, 2, 13)
    return BattleMap(
        scene=GridScene(width=24, height=16),
        party=tuple(cell_id(5, row) for row in middle),
        foes=tuple(cell_id(5 + distance_ft // 5, row) for row in middle),
    )


def places(cells: tuple[str, ...], count: int) -> list[str]:
    """The best ``count`` start cells, from the top of the map down."""
    return sorted(cells[:count], key=lambda cell: parse_cell(cell)[::-1])


def draw(scene: GridScene, creatures: Mapping[str, str]) -> list[str]:
    """The map as it stands, with a letter for each creature, by cell. Nothing
    for a field with nothing on it."""
    things = {
        **dict.fromkeys(scene.blocked_cells, WALL),
        **dict.fromkeys(scene.cover_cells, LOW),
        **dict.fromkeys(scene.difficult_terrain_cells, ROUGH),
    }
    if not things:
        return []
    shown = things | dict(creatures)
    columns = "".join(str(x % 10) for x in range(scene.width))
    rows = [
        f"{y:>2} " + "".join(shown.get(cell_id(x, y), FLOOR) for x in range(scene.width))
        for y in range(scene.height)
    ]
    marks = [f"{mark} {text}" for mark, text in _LEGEND.items() if mark in things.values()]
    return [f"   {columns}", *rows, f"{'; '.join(marks)}."]


__all__ = ["BattleMap", "MapName", "battle_map", "draw", "places", "read_map"]
