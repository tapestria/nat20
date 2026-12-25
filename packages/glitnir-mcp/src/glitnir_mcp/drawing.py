"""Draws a battle map and who stands on it as SVG, from the engine's grid alone.

Sizes are in units of the picture, 40 for each cell. Colors stand in attributes: the page's
Content-Security-Policy lets no style through that is written into it."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from html import escape
from itertools import count

from dnd5e_engine import GridScene, parse_cell
from dnd5e_engine.spatial import GridTopology

from glitnir_mcp.themes import Slow, Theme, shade, theme_of
from glitnir_mcp.watching import Creature, Shown

_C = 40
# Room for the numbers of the columns and rows, which the chat names places by.
_EDGE = 32
# And for the ring of whoever acts, on the other two sides.
_RIM = 8
# A phone shows so many columns with letters that can be read. Of a bigger map, and of a field
# with nothing on it, only the part around the creatures and the spells is drawn.
_MOST_SHOWN = 26
_AROUND, _LEAST_SHOWN = 3, (14, 10)
_INK, _PAPER = "#1c1814", "#ffffff"
_OURS, _THEIRS, _DEAD = "#1f5fbf", "#b3261e", "#5b5650"
_OURS_DOWN, _THEIRS_DOWN = "#dfe9f8", "#f8dfdc"
_TURN = "#ffc933"
# What tells spells on the ground apart, also for eyes that don't tell colors apart: more dashes
# than colors, so that twelve in a row differ.
_MAGIC = ("#7b3fb5", "#00798a", "#b5491c")
_DASHES = ("", "9 11", "0.1 8", "13 9 0.1 9")
# What a spell has put on one square.
_FORCE = "#a3195b"

_Cell = tuple[int, int]


@dataclass(frozen=True)
class _Ground:
    """The part of a map that is drawn, by column and row."""

    columns: range
    rows: range
    feet: dict[_Cell, int]
    solid: set[_Cell]
    slow: set[_Cell]
    low: set[_Cell]
    # The lower cell of a step, and the higher one it leads to.
    steps: dict[_Cell, _Cell]

    def height(self, cell: _Cell) -> int:
        return self.feet.get(cell, 0)

    def cells(self) -> Iterator[_Cell]:
        return ((x, y) for y in self.rows for x in self.columns)

    def __contains__(self, cell: _Cell) -> bool:
        return cell[0] in self.columns and cell[1] in self.rows


def picture(shown: Shown) -> str:
    """The map with everyone on it."""
    scene, theme = shown.scene, theme_of(shown.map_name)
    ground = _ground(shown)
    left, top = ground.columns.start * _C, ground.rows.start * _C
    wide, high = len(ground.columns) * _C, len(ground.rows) * _C
    parts = [
        f"<defs>{_slow_pattern(theme)}{_plank_pattern(theme)}"
        f'<clipPath id="part"><path d="M{left} {top}h{wide}v{high}h{-wide}z"/></clipPath></defs>',
        '<g clip-path="url(#part)">',
        *_floor(ground, theme),
        # Below all that blocks the way, which has to stay plain.
        *_magic(shown, ground),
        *_ledges(ground),
        *_low_things(ground, theme),
        *_solids(ground, theme),
        *_thin_walls(scene, ground),
        "</g>",
        *_heights(ground, {parse_cell(c.cell) for c in shown.creatures}),
        *_numbers(ground),
        *_tokens(shown.creatures),
        *_forces(shown),
    ]
    width, height = wide + _EDGE + _RIM, high + _EDGE + _RIM
    box = f"{left - _EDGE} {top - _EDGE} {width} {height}"
    return (
        f'<svg class="map" role="img" aria-label="The map of the fight. The list tells who '
        f'stands where." viewBox="{box}" width="{width}" height="{height}">'
        f"{''.join(parts)}</svg>"
    )


def legend(shown: Shown) -> list[tuple[str, str]]:
    """What the drawn part of the map has: a small picture and the words for each."""
    theme = theme_of(shown.map_name)
    ground = _ground(shown)
    here = set(ground.cells())
    floor = _fill("M0 0h40v40h-40z", theme.floor)
    entries = []
    if ground.solid & here:
        body = _solid(theme, {(0, 0)}, {(0, 0)})
        entries.append((floor + "".join(body), "Trees or rocks" if theme.round else "Wall"))
    if any(_thin_walls(shown.scene, ground)):
        entries.append((floor + _line("M4 20h32", _INK, 7), "Thin wall"))
    if ground.low & here:
        entries.append((floor + _box(theme, (0, 0, 1, 1)), "Low cover, can be crossed"))
    if ground.slow & here:
        slow = f"{_fill('M0 0h40v40h-40z', theme.slow)}{_fill('M0 0h40v40h-40z', 'url(#slow)')}"
        kind = theme.slow_is.capitalize() if theme is not theme_of(None) else "Rough ground"
        way_in = "double movement" if _is_entered(shown, ground.slow) else "nobody can enter"
        entries.append((slow, f"{kind}, {way_in}"))
    if ground.steps.keys() & here:
        entries.append((_step(theme.floor, (0, 0), (0, -1)), "Steps, brighter toward the top"))
    if any(ground.height(cell) for cell in here - ground.solid):
        entries.append((_letter(20, 20, "±5", "currentColor"), "Feet above or below the ground"))
    for magic in shown.magic:
        mark = (
            _force(20, 20)
            if magic.look is None
            else floor + _tint({(0, 0)}, magic.look) + _edge({(0, 0)}, magic.look)
        )
        entries.append((mark, magic.name))
    return [(_small(body), words) for body, words in entries]


def is_a_part(shown: Shown) -> bool:
    """Whether the map goes on beyond what is drawn of it."""
    ground = _ground(shown)
    drawn = len(ground.columns), len(ground.rows)
    return drawn != (shown.scene.width, shown.scene.height)


def badge(creature: Creature) -> str:
    """A creature's mark on the map, for the list."""
    return _small(_token(creature, 20, 20, ring=False))


def _small(body: str) -> str:
    return f'<svg class="mark" viewBox="0 0 40 40" aria-hidden="true">{body}</svg>'


# ── what is drawn ────────────────────────────────────────────────────────────


def _ground(shown: Shown) -> _Ground:
    scene = shown.scene
    taken = [parse_cell(c.cell) for c in shown.creatures]
    taken += [parse_cell(cell) for magic in shown.magic for cell in magic.cells]
    bare = not (
        scene.blocked_cells
        or scene.cover_cells
        or scene.difficult_terrain_cells
        or scene.wall_segments
        or scene.elevation_ft
    )
    columns, rows = (
        _part(side, [cell[axis] for cell in taken], least)
        if bare or side > _MOST_SHOWN
        else range(side)
        for axis, (side, least) in enumerate(
            zip((scene.width, scene.height), _LEAST_SHOWN, strict=True)
        )
    )
    return _Ground(
        columns=columns,
        rows=rows,
        feet={parse_cell(cell): feet for cell, feet in scene.elevation_ft.items()},
        solid=set(map(parse_cell, scene.blocked_cells)),
        slow=set(map(parse_cell, scene.difficult_terrain_cells)),
        low=set(map(parse_cell, scene.cover_cells)),
        steps={parse_cell(low): parse_cell(top) for low, top in scene.stairs},
    )


def _is_entered(shown: Shown, ground: set[_Cell]) -> bool:
    """Whether anybody can walk from where they stand to some of this ground."""
    topology, reached = GridTopology(shown.scene), set[str]()
    for creature in shown.creatures:
        for cell in topology.cells_from(creature.cell, avoid=reached):
            if parse_cell(cell) in ground:
                return True
            reached.add(cell)
    return False


def _part(side: int, taken: Sequence[int], least: int) -> range:
    """The columns or rows around those ``taken``, ``least`` of them if the map has as many."""
    start, stop = min(taken) - _AROUND, max(taken) + _AROUND + 1
    more = max(0, least - (stop - start))
    start, stop = start - more // 2, stop + (more + 1) // 2
    # What sticks out on one side is given to the other.
    start, stop = start - max(0, stop - side), stop + max(0, -start)
    return range(max(0, start), min(side, stop))


def _blocks(cells: Collection[_Cell]) -> list[tuple[int, int, int, int]]:
    """The cells as few rectangles: column, row, columns and rows."""
    left, found = set(cells), []
    for x, y in sorted(cells, key=lambda cell: cell[::-1]):
        if (x, y) not in left:
            continue
        wide, high = 1, 1
        while (x + wide, y) in left:
            wide += 1
        while all((x + i, y + high) in left for i in range(wide)):
            high += 1
        left -= {(x + i, y + j) for i in range(wide) for j in range(high)}
        found.append((x, y, wide, high))
    return found


def _path(cells: Collection[_Cell]) -> str:
    return "".join(
        f"M{x * _C} {y * _C}h{wide * _C}v{high * _C}h{-wide * _C}z"
        for x, y, wide, high in _blocks(cells)
    )


def _fill(path: str, color: str, opacity: float = 1) -> str:
    if not path:
        return ""
    return f'<path d="{path}" fill="{color}"{_opacity(opacity)}/>'


def _line(path: str, color: str, width: float, opacity: float = 1, *, dashes: str = "") -> str:
    if not path:
        return ""
    dashed = f' stroke-dasharray="{dashes}"' if dashes else ""
    return (
        f'<path d="{path}" fill="none" stroke="{color}" stroke-width="{width}" '
        f'stroke-linecap="round"{dashed}{_opacity(opacity)}/>'
    )


def _opacity(share: float) -> str:
    return "" if share == 1 else f' opacity="{share}"'


# ── the ground ───────────────────────────────────────────────────────────────

_SLOW_MARKS: dict[Slow, str] = {
    "water": "M8 16q6-6 12 0t12 0M46 34q6-6 12 0t12 0M10 58q6-6 12 0t12 0M50 72q5-5 10 0t10 0",
    "mud": "M8 14h14M14 20h12M50 30h16M46 36h10M12 58h16M20 64h12M54 68h14",
    "brush": "M12 22l-4-9M12 22v-11M12 22l4-9M56 36l-4-9M56 36v-11M56 36l4-9M24 66l-4-9M24 66v-11"
    "M24 66l4-9M66 72l-3-7M66 72l3-7",
    "rubble": "M10 12l7-3 4 6-6 4zM50 26l5-4 6 3-2 7-7 1zM26 54l6-2 3 6-7 3zM62 62l6-3 4 6-6 4z"
    "M12 68l4-2 3 4-5 2zM68 12l4 1-2 4-4-1z",
    "chasm": "M0 14l22 9 24-13 34 10M0 44l30-7 22 13 28-8M0 70l18-6 30 11 32-9",
}


def _slow_pattern(theme: Theme) -> str:
    dark = theme.slow_is != "water"
    marks = _line(_SLOW_MARKS[theme.slow_is], shade(theme.slow, -0.4 if dark else 0.45), 2.4, 0.6)
    return (
        f'<pattern id="slow" width="80" height="80" patternUnits="userSpaceOnUse">{marks}</pattern>'
    )


def _plank_pattern(theme: Theme) -> str:
    wood = theme.floor if theme.planks else theme.laid
    if wood is None or not (theme.planks or theme.laid_planks):
        return ""
    seams = _line("M0 0h80M0 20h80M0 40h80M0 60h80M24 0v20M64 20v20M10 40v20M50 60v20",
                  shade(wood, -0.45), 1.6, 0.4)  # fmt: skip
    return (
        '<pattern id="planks" width="80" height="80" patternUnits="userSpaceOnUse">'
        f"{seams}</pattern>"
    )


def _floor(ground: _Ground, theme: Theme) -> Iterator[str]:
    open_cells = [cell for cell in ground.cells() if cell not in ground.solid]
    everywhere = _path(list(ground.cells()))
    yield _fill(everywhere, theme.floor)
    laid = {
        (x + i, y + j)
        for x, y, wide, high in theme.laid_at
        for i in range(wide)
        for j in range(high)
    }
    colors: dict[str, list[_Cell]] = {}
    for cell in open_cells:
        colors.setdefault(_color(ground, theme, cell, laid), []).append(cell)
    for color, cells in colors.items():
        yield _fill(_path(cells), color)
    planked = [
        cell
        for cell in open_cells
        if cell not in ground.slow
        and ((cell in laid and theme.laid_planks) or (theme.planks and cell not in laid))
    ]
    yield _fill(_path(planked), "url(#planks)")
    yield _fill(_path([cell for cell in open_cells if cell in ground.slow]), "url(#slow)")
    (left, top), wide, high = (
        (ground.columns.start * _C, ground.rows.start * _C),
        len(ground.columns) * _C,
        len(ground.rows) * _C,
    )
    lines = [f"M{x * _C} {top}v{high}" for x in ground.columns]
    lines += [f"M{left} {y * _C}h{wide}" for y in ground.rows]
    yield _line("".join(lines), "#000000", 1, 0.13)
    for low, up in ground.steps.items():
        if low in ground:
            yield _step(_color(ground, theme, low, laid), low, up)


def _color(ground: _Ground, theme: Theme, cell: _Cell, laid: set[_Cell]) -> str:
    """The color of the ground: the higher, the lighter."""
    feet = ground.height(cell)
    if cell in ground.slow:
        # Water has one color however deep it lies.
        return theme.slow
    if cell in laid and theme.laid is not None:
        return theme.laid
    if feet < 0 and theme.below is not None:
        return shade(theme.below, min(0.0, (feet + 5) / 150))
    return shade(theme.floor, max(-0.4, min(0.5, feet / (45 if feet > 0 else 40))))


def _step(floor: str, low: _Cell, up: _Cell) -> str:
    """Four treads that lead from the lower cell toward the higher one."""
    x, y = low[0] * _C, low[1] * _C
    across, down = up[0] - low[0], up[1] - low[1]
    treads = []
    for n in range(4):
        # From the foot, wherever that is.
        at = n * 10 if across + down > 0 else 30 - n * 10
        color = shade(floor, -0.42 + 0.24 * n)
        tread = f"M{x + at} {y}h10v40h-10z" if across else f"M{x} {y + at}h40v10h-40z"
        edge = f"M{x + at} {y}v40" if across else f"M{x} {y + at}h40"
        treads.append(f"{_fill(tread, color)}{_line(edge, _INK, 1.2, 0.5)}")
    return "".join(treads)


def _ledges(ground: _Ground) -> Iterator[str]:
    """The edges between two heights that nobody steps over, with a shadow at their foot that is
    broader the deeper it goes down."""
    joined = {frozenset(pair) for pair in ground.steps.items()}
    edges, shadows = [], []
    for x, y in ground.cells():
        for beside in ((x + 1, y), (x, y + 1)):
            here = (x, y)
            if beside not in ground or here in ground.solid or beside in ground.solid:
                continue
            drop = ground.height(here) - ground.height(beside)
            if not drop or frozenset((here, beside)) in joined:
                continue
            at_x, at_y = beside[0] * _C, beside[1] * _C
            broad = min(18, 5 + abs(drop) // 2) * (1 if drop > 0 else -1)
            if beside[0] > x:
                edges.append(f"M{at_x} {at_y}v{_C}")
                shadows.append(f"M{at_x} {at_y}h{broad}v{_C}h{-broad}z")
            else:
                edges.append(f"M{at_x} {at_y}h{_C}")
                shadows.append(f"M{at_x} {at_y}v{broad}h{_C}v{-broad}z")
    yield _fill("".join(shadows), "#000000", 0.3)
    yield _line("".join(edges), _INK, 3)


# ── what stands on it ────────────────────────────────────────────────────────


def _low_things(ground: _Ground, theme: Theme) -> Iterator[str]:
    yield from (_box(theme, block) for block in _blocks(ground.low))


def _box(theme: Theme, block: tuple[int, int, int, int]) -> str:
    x, y, wide, high = (each * _C for each in block)
    return (
        f'<rect x="{x + 5}" y="{y + 6}" width="{wide - 10}" height="{high - 12}" rx="5" '
        f'fill="{theme.low}" stroke="{_INK}" stroke-width="2"/>'
        f"{_line(f'M{x + 10} {y + 12}h{wide - 20}', _PAPER, 2, 0.35)}"
    )


def _solids(ground: _Ground, theme: Theme) -> Iterator[str]:
    here = set(ground.cells())
    yield from _solid(theme, ground.solid & here, here)


def _solid(theme: Theme, solid: set[_Cell], here: set[_Cell]) -> Iterator[str]:
    """Walls, seen a little from the front: a lighter face at their foot and a shadow below."""
    if theme.round:
        dark, light = shade(theme.solid, -0.35), shade(theme.solid, 0.22)
        for x, y in sorted(solid):
            at = f'cx="{x * _C + 20}" cy="{y * _C + 20}"'
            yield f'<circle {at} r="19" fill="{theme.solid}" stroke="{dark}" stroke-width="2"/>'
            yield f'<circle cx="{x * _C + 15}" cy="{y * _C + 14}" r="8" fill="{light}"/>'
        return
    feet = [(x, y) for x, y in solid if (x, y + 1) in here and (x, y + 1) not in solid]
    shadow = "".join(f"M{x * _C} {(y + 1) * _C}h{_C}v7h{-_C}z" for x, y in feet)
    face = "".join(f"M{x * _C} {(y + 1) * _C - 9}h{_C}v9h{-_C}z" for x, y in feet)
    yield _fill(shadow, "#000000", 0.25)
    yield _fill(_path(solid), theme.solid)
    yield _fill(face, shade(theme.solid, 0.22))


def _thin_walls(scene: GridScene, ground: _Ground) -> Iterator[str]:
    columns, rows = ground.columns, ground.rows
    walls = "".join(
        f"M{wall.x1 * _C:g} {wall.y1 * _C:g}L{wall.x2 * _C:g} {wall.y2 * _C:g}"
        for wall in scene.wall_segments
        if max(wall.x1, wall.x2) >= columns.start
        and min(wall.x1, wall.x2) <= columns.stop
        and max(wall.y1, wall.y2) >= rows.start
        and min(wall.y1, wall.y2) <= rows.stop
    )
    yield _line(walls, _INK, 7)


def _magic(shown: Shown, ground: _Ground) -> Iterator[str]:
    """The ground under each spell, tinted, and then the lines around them."""
    drawn: list[tuple[set[tuple[_Cell, _Cell]], int]] = []
    edges = []
    for magic in shown.magic:
        if magic.look is None:
            continue
        cells = {parse_cell(cell) for cell in magic.cells} - ground.solid
        cells = {cell for cell in cells if cell in ground}
        sides = set(_sides(cells))
        # A line on that of another spell would hide it, so it goes further in.
        taken = {depth for others, depth in drawn if others & sides}
        depth = next(n for n in count() if n not in taken)
        drawn.append((sides, depth))
        yield _tint(cells, magic.look)
        edges.append(_edge(cells, magic.look, 4 + 8 * depth))
    yield from edges


def _tint(cells: set[_Cell], look: int) -> str:
    return _fill(_path(cells), _MAGIC[look % len(_MAGIC)], 0.26)


def _edge(cells: set[_Cell], look: int, inset: int = 4) -> str:
    """A line inside the edge of a spell's ground, on a light one that keeps it apart from
    every floor."""
    color, dashes = _MAGIC[look % len(_MAGIC)], _DASHES[look % len(_DASHES)]
    line = "".join(_along(cells, side, inset) for side in sorted(_sides(cells)))
    return f"{_line(line, _PAPER, 7, 0.85)}{_line(line, color, 4, dashes=dashes)}"


def _sides(cells: set[_Cell]) -> Iterator[tuple[_Cell, _Cell]]:
    """Where the cells end: a cell, and the way out of it."""
    for x, y in cells:
        for out in ((0, -1), (1, 0), (0, 1), (-1, 0)):
            if (x + out[0], y + out[1]) not in cells:
                yield (x, y), out


def _along(cells: set[_Cell], side: tuple[_Cell, _Cell], inset: int) -> str:
    (x, y), (out_x, out_y) = side
    ends = []
    for way in (-1, 1):
        next_x, next_y = x - way * out_y, y + way * out_x
        far = 20
        if (next_x, next_y) not in cells:
            far -= inset
        elif (next_x + out_x, next_y + out_y) in cells:
            far += inset
        ends.append(
            f"{x * _C + 20 + out_x * (20 - inset) - way * out_y * far} "
            f"{y * _C + 20 + out_y * (20 - inset) + way * out_x * far}"
        )
    return f"M{ends[0]}L{ends[1]}"


def _heights(ground: _Ground, taken: set[_Cell]) -> Iterator[str]:
    """How high each stretch of ground lies, once, where nothing hides it."""
    left = {cell for cell in ground.cells() if cell not in ground.solid}
    for start in sorted(left):
        if start not in left or not ground.height(start):
            continue
        left.remove(start)
        area = [start]
        for x, y in area:
            for beside in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if beside in left and ground.height(beside) == ground.height(start):
                    left.remove(beside)
                    area.append(beside)
        free = [cell for cell in area if cell not in taken | ground.low | ground.steps.keys()]
        if not free or len(area) < 3:
            continue
        middle = [sum(axis) / len(area) for axis in zip(*area, strict=True)]
        room = set(area) - taken
        x, y = min(
            free,
            key=lambda c: (
                # It is broader than its cell.
                len({(c[0] - 1, c[1]), (c[0] + 1, c[1])} - room),
                (c[0] - middle[0]) ** 2 + (c[1] - middle[1]) ** 2,
                c,
            ),
        )
        feet = ground.height(start)
        # A minus sign, as broad as the plus.
        yield _label(x * _C + 20, y * _C + 20, f"+{feet}" if feet > 0 else f"\N{MINUS SIGN}{-feet}")


def _label(x: int, y: int, text: str) -> str:
    return (
        f'<text class="height" x="{x}" y="{y}" dy=".35em" fill="{_PAPER}" stroke="{_INK}" '
        f'stroke-width="5" paint-order="stroke" stroke-linejoin="round">{text}</text>'
    )


def _numbers(ground: _Ground) -> Iterator[str]:
    for x in ground.columns:
        if x % 5 == 0:
            yield _number(x * _C + 20, ground.rows.start * _C - 14, x)
    for y in ground.rows:
        if y % 5 == 0:
            yield _number(ground.columns.start * _C - 16, y * _C + 20, y)


def _number(x: int, y: int, number: int) -> str:
    return f'<text class="number" x="{x}" y="{y}" dy=".35em">{number}</text>'


# ── who stands on it ─────────────────────────────────────────────────────────


def _tokens(creatures: Iterable[Creature]) -> Iterator[str]:
    """The fallen lie below the others, and whoever has the turn is drawn last."""
    over = {"dead": 0, "down": 1, "up": 2}
    for creature in sorted(creatures, key=lambda c: (c.turn, over[c.state])):
        x, y = parse_cell(creature.cell)
        yield _token(creature, x * _C + 20, y * _C + 20, ring=creature.turn)


def _forces(shown: Shown) -> Iterator[str]:
    """In a corner of the square, over whoever else is there."""
    for magic in shown.magic:
        if magic.look is None:
            for x, y in map(parse_cell, magic.cells):
                yield _force(x * _C + 32, y * _C + 8)


def _force(x: int, y: int) -> str:
    return (
        f'<path d="M{x} {y - 11}l11 11l-11 11l-11 -11z" fill="{_FORCE}" stroke="{_PAPER}" '
        f'stroke-width="2.5"/>'
    )


def _token(creature: Creature, x: int, y: int, *, ring: bool) -> str:
    """Round for the players' side and square for the foes, so that nobody has to tell them
    apart by color or by an ``s`` from an ``S``."""
    half = 19.0 if creature.big else 16.5
    letter = escape(creature.letter)
    if creature.state == "dead":
        cross = f"M{x - 11} {y - 11}l22 22M{x + 11} {y - 11}l-22 22"
        return (
            f"<g>{_disc(creature.ours, x, y, 15, '#d8d2c8', _DEAD, 2, 0.75)}"
            f"{_line(cross, _DEAD, 3, 0.55)}{_letter(x, y, letter, _INK)}</g>"
        )
    color = _OURS if creature.ours else _THEIRS
    body, ink, edge = color, _PAPER, _PAPER
    if creature.state == "down":
        body, ink, edge = (_OURS_DOWN if creature.ours else _THEIRS_DOWN), color, color
    turn = _disc(creature.ours, x, y, half + 5, _TURN, _INK, 2.5) if ring else ""
    disc = _disc(creature.ours, x, y, half, body, edge, 2.5)
    return f"<g>{turn}{disc}{_letter(x, y, letter, ink)}</g>"


def _disc(
    round_: bool, x: int, y: int, half: float, fill: str, edge: str, width: float,
    opacity: float = 1,
) -> str:  # fmt: skip
    paint = f'fill="{fill}" stroke="{edge}" stroke-width="{width}"{_opacity(opacity)}'
    if round_:
        return f'<circle cx="{x}" cy="{y}" r="{half:g}" {paint}/>'
    side = 2 * half - 2
    return (
        f'<rect x="{x - side / 2:g}" y="{y - side / 2:g}" width="{side:g}" height="{side:g}" '
        f'rx="7" {paint}/>'
    )


def _letter(x: int, y: int, letter: str, ink: str) -> str:
    return f'<text class="letter" x="{x}" y="{y}" dy=".35em" fill="{ink}">{letter}</text>'


__all__ = ["badge", "is_a_part", "legend", "picture"]
