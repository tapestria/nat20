"""The battle maps a fight can take place on.

A map is drawn in text, one character for each 5-ft cell, and read into the
engine's grid. A fight keeps the grid it started on, so any other source that
draws the same way can supply one.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Literal

from dnd5e_engine import GridScene, WallSegment, cell_id, parse_cell

FLOOR, WALL, LOW, ROUGH, LOW_IN_ROUGH = ".", "#", "=", "~", "%"
# Where the two sides start, on plain floor.
_PARTY, _FOES = "P", "F"
_LEGEND = {
    WALL: "wall or other solid thing",
    LOW: "low cover, which can be crossed",
    ROUGH: "rough ground, which costs double movement",
    LOW_IN_ROUGH: "low cover on rough ground, which can be crossed at double movement",
}
# A step stands on its lower cell and points to the higher one, 5 ft up.
_STEPS = {"^": (0, -1), "v": (0, 1), "<": (-1, 0), ">": (1, 0)}
# The marks of the second drawing, 5 ft apart. The middle one is the map's ground.
_HEIGHTS = "dcba.123456789"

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
    "crypt",
    "castle-courtyard",
    "ship-deck",
    "gorge-bridge",
    "mine",
    "swamp",
    "rooftops",
    "sewer",
    "arena",
    "throne-room",
    "tower-stairs",
    "hilltop-ruin",
]

# Beside a map with heights stands a second drawing: a digit counts steps of 5 ft up from
# the map's ground, and a letter steps down. The edge between two heights is crossed by
# the steps alone.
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
    # A nave between burial cells. What lies in them comes out on both sides, one at a time.
    "crypt": """
        ######################
        ####F.#.F##.F#.F######
        ####.F#F.##F.#F.######
        #####.##.##.##.#######
        #.PP.........=...#...#
        #.PP..=..=.....F...=F#
        #.PP..=..=.....F...=F#
        #.PP.........=...#...#
        #####.##.##.##.#######
        ####.F#F.##F.#F.######
        ####F.#.F##.F#.F######
        ######################
    """,
    # A gate to force, and archers on a wall 10 ft up that only two stairs lead to.
    "castle-courtyard": """
        ####################  ....................
        #.F...F......F...F.#  .222222222222222222.
        #.................^#  .2................1.
        #.......F..F......^#  .2..................
        #....F..F..F..F....#  .2..................
        #...==.F....F..==..#  .2..................
        #...==...##....==..#  .2..................
        #^.......##........#  .1..................
        #^.................#  ....................
        #.....==......==...#  ....................
        #..................#  ....................
        ########PPPP########  ....................
        ########PPPP########  ....................
    """,
    # A main deck between a quarterdeck 10 ft up, with two ladders to hold, and a lower
    # forecastle. Nobody walks into the sea around it.
    "ship-deck": """
        ~~~~~~~~~~~~~~~~~~~~~~  bbbbbbbbbbbbbbbbbbbbbb
        ~~..............~~~~~~  bb2222..........bbbbbb
        ~...P.<<..F....>.~~~~~  b222221.........1bbbbb
        ~..PP...==..F...F.~~~~  b22222..........11bbbb
        ~.PP.....F....F=...~~~  b22222..........111bbb
        ~..P...#...F.#.=.F..~~  b22222..........1111bb
        ~.PP.....F....F=...~~~  b22222..........111bbb
        ~..PP...==..F...F.~~~~  b22222..........11bbbb
        ~...P.<<..F....>.~~~~~  b222221.........1bbbbb
        ~~..............~~~~~~  bb2222..........bbbbbb
        ~~~~~~~~~~~~~~~~~~~~~~  bbbbbbbbbbbbbbbbbbbbbb
    """,
    # A gorge nobody wades through: two bridges, one of them a single cell wide, and
    # archers who see across all of it.
    "gorge-bridge": """
        ...#....~~~~~~..#...  ........dddddd......
        ........~~~~~~..F...  ........dddddd......
        ...................#  ....................
        ..=....~~~~~~=F..F..  .......dddddd.......
        ....P=.~~~~~~=F.....  .......dddddd.......
        ....PP.~~~~~~..F.F..  .......dddddd.......
        ...PPP........F.....  ....................
        ...PPP........F.....  ....................
        ....PP~~~~~~...F.F..  ......dddddd........
        ....P=~~~~~~.=F.....  ......dddddd........
        .#....~~~~~~.=F..F..  ......dddddd........
        ......~~~~~~....#...  ......dddddd........
    """,
    # A pit 10 ft deep with a ramp at each end, and two tunnels round it. The upper one looks
    # down into the pit.
    "mine": """
        ##################  ..................
        ####...........###  ..................
        #....##.#.###....#  ..................
        #.PP.##.....##.F.#  .......bbbbb......
        #.PP..<<.=F.>>FF.#  ......abbbbbba....
        #.PP.##F.=..##FF.#  .......bbbbb......
        #.PP.##..F.F##.F.#  .......bbbbb......
        #....###...##.F..#  ........bbb.......
        ##.##########FF.##  ..................
        ##...~~...=..F.###  ..................
        ##################  ..................
    """,
    # Mud that slows everyone, dry islands, and a winding firm path in plain view.
    "swamp": """
        ~~#~~~%~~~~#~~~~~%~~
        ~....~~~~%~~....~~~#
        ~.....~~#~~~.FF..~~~
        #~..PP.~~~....F=..~~
        ~~.PPP.....~~~.F..~~
        ~%.PP=.~~...~~~~..~%
        ~~..P.~~#~~....~~~~~
        ~#~~~~%~~~~~~.F.F~~#
        ~~~...~~~~%~..FF.F.~
        ~~.F...~~~~~~.=FF..~
        ~#~.F.~~#~~~~~~..~~~
        ~~~~~~~%~~~~~~%~~~#~
    """,
    # Four roofs joined by planks. Everyone sees across the streets 15 ft below, and one
    # stair leads down to them.
    "rooftops": """
        .......#..............  ........cc111111111111
        ...PP..........F..#...  ........cc111111111111
        ...PPP...>.=.F..=..F..  ..........111111111111
        ...PP.=....=...F...F..  ........cc111111111111
        #...P..#......F.......  ........cc111111111111
        ......................  ccc.cccccccccccc1ccccc
        ...........>>>..^.....  ccc.ccccccccba.c.ccccc
        ......=...#...F..=....  ........cc............
        .......=......F..=.F..  ........cc............
        ..#..........#........  ........cc............
        ....F........F...F....  ......................
        .....F=....=......#...  ........cc............
        ......................  ........cc............
    """,
    # Two ledges, each one cell wide, with a foul channel between them that slows whoever
    # steps down. Foes come out of the side tunnels.
    "sewer": """
        ##################  ..................
        ######F.##.F######  ..................
        ######.F##F.######  ..................
        #.PP..........F.F#  ..................
        #PP.~~~~^~~~~~..F#  ....aaaaaaaaaa....
        #PP.<~~~~~~~~>.F.#  ....aaaaaaaaaa....
        #PP.~~~~~v~~~~..F#  ....aaaaaaaaaa....
        #.PP..........F.F#  ..................
        ######.F##F.######  ..................
        ######F.##.F######  ..................
        ##################  ..................
    """,
    # Open sand with foes on every side and only pillars and low barriers to stand behind.
    "arena": """
        ####################
        #####....FF....#####
        ###..............###
        ##.....=....=.....##
        #.F..#........#..F.#
        #......=.PP.=......#
        #F......PPPP......F#
        #F......PPPP......F#
        #......=.PP.=......#
        #.F..#........#..F.#
        ##.....=....=.....##
        ###..............###
        #####....FF....#####
        ####################
    """,
    # A long hall with pillars for the guards and a throne 10 ft up. The foe named first has
    # the throne.
    "throne-room": """
        ###################  ...................
        #...#...=F=...#...#  .....222222222.....
        #.F.#.F.....F.#.F.#  .....222222222.....
        #.F....#^^^#....F.#  ........111........
        #.F.....^^^.....F.#  ...................
        #...#.F.....F.#...#  ...................
        #.F.............F.#  ...................
        #...#.........#...#  ...................
        #.................#  ...................
        #...#..=...=..#...#  ...................
        #.................#  ...................
        #......PPPPP......#  ...................
        #......PPPPP......#  ...................
        ########...########  ...................
    """,
    # A stair along the walls, two cells wide, from the floor of a tower to a landing 10 ft
    # up and a gallery 20 ft up.
    "tower-stairs": """
        #############  .............
        #.FF>>..F.F.#  .22223444444.
        #F.F>>.F.F..#  .22223444444.
        #.F.=.....F.#  .22.......44.
        #F.....#..F.#  .22.......44.
        #^^.........#  .11.......44.
        #^^..=......#  ..........44.
        #......=.=..#  ..........44.
        #...#.......#  .............
        #..PPP......#  .............
        #..PPP......#  .............
        #..PP.......#  .............
        #############  .............
    """,
    # A broken ring of walls on top of a hill, for the party to hold. Three ways lead up, and
    # the lower steps don't stand below the upper ones.
    "hilltop-ruin": """
        ...F.......#.....F......  ........................
        .#....F............F....  ........................
        ...................#..F.  ........................
        ........................  ......111111111111......
        .....>..##.###.#........  ......112222222211......
        .F......#.P....#.....F..  ......112222222211......
        ........#..PP...<.......  ......112222222211......
        .F.....>..PPP=..........  ......112222222211......
        ........#..PP..#..<...F.  ......112222222211......
        ..F.....##....##........  ......112222222211......
        ...........^^...........  ......111111111111......
        .#.........^^.......F...  ........................
        ....F..........F.....#..  ........................
        ..........F.......F.....  ........................
    """,
}


@dataclass(frozen=True)
class BattleMap:
    """A battlefield and the cells each side starts on, best first."""

    scene: GridScene
    party: tuple[str, ...]
    foes: tuple[str, ...]


def read_map(drawing: str) -> BattleMap:
    """The map a drawing shows, with the heights drawn beside it, if any."""
    rows, *beside = zip(*(line.split() for line in drawing.strip().splitlines()), strict=True)
    marked: dict[str, list[str]] = {
        mark: [] for mark in (WALL, LOW, ROUGH, LOW_IN_ROUGH, *_STEPS, _PARTY, _FOES)
    }
    for x, y, mark in _marks(rows):
        marked[mark].append(cell_id(x, y))
    return BattleMap(
        scene=GridScene(
            width=len(rows[0]),
            height=len(rows),
            blocked_cells=marked[WALL],
            cover_cells=dict.fromkeys(marked[LOW] + marked[LOW_IN_ROUGH], "half"),
            difficult_terrain_cells=marked[ROUGH] + marked[LOW_IN_ROUGH],
            elevation_ft={
                cell_id(x, y): 5 * (_HEIGHTS.index(mark) - _HEIGHTS.index(FLOOR))
                for heights in beside
                for x, y, mark in _marks(heights)
            },
            stairs=[
                (cell_id(x, y), cell_id(x + _STEPS[mark][0], y + _STEPS[mark][1]))
                for x, y, mark in _marks(rows)
                if mark in _STEPS
            ],
        ),
        party=_middle_first(marked[_PARTY]),
        foes=_middle_first(marked[_FOES]),
    )


def _marks(rows: Iterable[str]) -> Iterator[tuple[int, int, str]]:
    """Everything drawn on the plain floor, and where."""
    for y, row in enumerate(rows):
        for x, mark in enumerate(row):
            if mark != FLOOR:
                yield x, y, mark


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


def draw(scene: GridScene, creatures: Mapping[str, str], *, whole: bool = True) -> list[str]:
    """The map as it stands, with a letter for each creature, by cell. Nothing
    for a field with nothing on it. When not ``whole``, a big map shows only the
    ground around the creatures.

    With thin walls each cell has a space after it, where a wall on its right side is
    drawn, and a row with walls below it has a line of its own for them. On ground of
    different heights a bare cell shows its height as a digit."""
    rough = set(scene.difficult_terrain_cells)
    things = {
        **dict.fromkeys(rough, ROUGH),
        **{cell: LOW_IN_ROUGH if cell in rough else LOW for cell in scene.cover_cells},
        **dict.fromkeys(scene.blocked_cells, WALL),
    }
    if not things and not scene.wall_segments and not scene.elevation_ft:
        return []
    steps = {low: _pointing(low, top) for low, top in scene.stairs}
    bare = _by_height(scene, things | steps)
    shown = bare | things | steps | dict(creatures)
    right, above = _thin(scene.wall_segments)
    gap = " " if scene.wall_segments else ""
    columns, rows = _part_shown(scene, () if whole else creatures)
    counted = [gap.join(str(x % 10) for x in columns)]
    if scene.width > _COUNTED_BY_ONES or len(columns) < scene.width:
        counted.insert(0, gap.join(str(x // 10 or " ") for x in columns).rstrip())
    lines = []
    for y in rows:
        if any((x, y) in above for x in columns):
            lines.append("   " + "".join("- " if (x, y) in above else "  " for x in columns))
        cells = (
            shown.get(cell_id(x, y), FLOOR) + ("|" if (x + 1, y) in right else gap) for x in columns
        )
        lines.append(f"{y:>2} {''.join(cells)}")
    marks = [f"{mark} {text}" for mark, text in _LEGEND.items() if mark in things.values()]
    if scene.wall_segments:
        marks.append("| and - thin walls between two cells")
    if steps:
        marks.append("^ v < > steps, pointing up")
    legend = [f"{'; '.join(marks)}."] if marks else []
    if bare:
        heights = {mark: scene.elevation_ft.get(cell, 0) for cell, mark in bare.items()}
        said = [f"{mark} is {level(ft)}" for mark, ft in sorted(heights.items())]
        legend.append(f"Heights: {', '.join([*said, *_unseen_heights(scene, things, bare)])}.")
    if len(columns) * len(rows) < scene.width * scene.height:
        legend.append(
            f"Shown is the part around everyone, of {scene.width} columns and {scene.height} rows. "
            "get_campaign shows the whole map."
        )
    return [*(f"   {line}" for line in counted), *(line.rstrip() for line in lines), *legend]


# Wider maps, and parts of one, number their columns by tens too.
_COUNTED_BY_ONES = 40
# A map of more cells is shown whole only when it is asked for: every reply in a fight has one.
_BIG = 1600
_MARGIN = 10  # cells shown on each side of the creatures of a big map


def _part_shown(scene: GridScene, creatures: Iterable[str]) -> tuple[range, range]:
    """The columns and rows to draw: all, or for a big map those around the creatures."""
    at = [parse_cell(cell) for cell in creatures]
    sides = (scene.width, scene.height)
    if not at or scene.width * scene.height <= _BIG:
        return range(sides[0]), range(sides[1])
    columns, rows = (
        range(max(0, min(axis) - _MARGIN), min(side, max(axis) + _MARGIN + 1))
        for axis, side in zip(zip(*at, strict=True), sides, strict=True)
    )
    return columns, rows


def level(feet: int) -> str:
    """A height above or below the map's ground, in words."""
    return f"{abs(feet)} ft {'up' if feet > 0 else 'down'}" if feet else "0 ft"


def _pointing(low: str, top: str) -> str:
    """The arrow on a step, from its lower cell to the higher one."""
    (x, y), (to_x, to_y) = parse_cell(low), parse_cell(top)
    return next(mark for mark, way in _STEPS.items() if way == (to_x - x, to_y - y))


def _by_height(scene: GridScene, covered: Mapping[str, str]) -> dict[str, str]:
    """A digit for the height of each cell with nothing on it, in steps above the lowest
    of them, which stay plain floor. Nothing on level ground."""
    if not scene.elevation_ft:
        return {}
    feet = {cell: scene.elevation_ft.get(cell, 0) for cell in _cells(scene) if cell not in covered}
    lowest = min(feet.values(), default=0)
    return {
        cell: str((ft - lowest) // scene.cell_size_ft) if ft > lowest else FLOOR
        for cell, ft in feet.items()
    }


def _unseen_heights(
    scene: GridScene, things: Mapping[str, str], bare: Mapping[str, str]
) -> list[str]:
    """Where a patch of rough ground or low things lies whose height no bare cell beside
    it shows, such as the water of a canal."""
    said = []
    left = {cell for cell, mark in things.items() if mark != WALL}
    for start in _cells(scene):
        if start not in left:
            continue
        feet, patch, plain = scene.elevation_ft.get(start, 0), [start], False
        left.remove(start)
        for cell in patch:
            x, y = parse_cell(cell)
            for beside in (
                cell_id(x, y - 1),
                cell_id(x + 1, y),
                cell_id(x, y + 1),
                cell_id(x - 1, y),
            ):
                if scene.elevation_ft.get(beside, 0) != feet:
                    continue
                plain = plain or beside in bare
                if beside in left:
                    left.remove(beside)
                    patch.append(beside)
        if not plain:
            columns, rows = zip(*map(parse_cell, patch), strict=True)
            corners = [cell_id(min(columns), min(rows)), cell_id(max(columns), max(rows))]
            where = " to ".join(dict.fromkeys(corners))
            said.append(f"{things[start]} at {where} is {level(feet)}")
    return said


def _cells(scene: GridScene) -> Iterator[str]:
    return (cell_id(x, y) for y in range(scene.height) for x in range(scene.width))


def _thin(walls: list[WallSegment]) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """The cells with a thin wall on their left side, and those with one above them."""
    left, above = set(), set()
    for wall in walls:
        (x1, y1), (x2, y2) = sorted([(int(wall.x1), int(wall.y1)), (int(wall.x2), int(wall.y2))])
        left |= {(x1, y) for y in range(y1, y2)}
        above |= {(x, y1) for x in range(x1, x2)}
    return left, above


__all__ = ["BattleMap", "MapName", "battle_map", "draw", "level", "places", "read_map"]
