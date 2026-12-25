"""Spatial backends for combat resolution.

The engine resolves all positional reasoning through the ``SpatialTopology``
Protocol — a combatant's position is an opaque string handle, and the backend
answers adjacency / distance / range / pathing over it. ``GridTopology`` is
the backend: a ``GridScene`` of ``"col,row"`` cells under Chebyshev distance.
"""

from __future__ import annotations

import heapq
import math
from collections import deque
from collections.abc import Collection, Iterable, Iterator, Sequence
from functools import lru_cache
from typing import Literal, Protocol, runtime_checkable

from dnd5e_engine.activities.passive_stats import CombatantSenses
from dnd5e_engine.specs import GridScene, LightLevel, Obscurement, WallSegment

CoverDegree = Literal["none", "half", "three_quarters", "total"]

# Ranking for "does this cell grant MORE cover than the best seen so far" —
# SRD 5.2 §Cover: none < half < three-quarters < total.
_COVER_RANK: dict[str, int] = {"none": 0, "half": 1, "three_quarters": 2, "total": 3}

# SRD 5.2 §Cover: "A target with half cover has a +2 bonus to AC and
# Dexterity saving throws... three-quarters cover has a +5 bonus...". Single
# source of truth for both consumers (``activities/attack.py``'s AC fold and
# ``activities/save_primitive.py``'s Dexterity-save fold) so the two numbers
# never drift. "total" never reaches either comparison in practice
# (``_in_range_with_los`` rejects targeting before an activity resolves) but
# maps to 0 defensively rather than raising.
_COVER_BONUS: dict[str, int] = {"none": 0, "half": 2, "three_quarters": 5, "total": 0}


def cover_bonus(degree: str) -> int:
    """SRD 5.2 §Cover — the flat AC / Dexterity-save bonus a cover degree grants."""
    return _COVER_BONUS.get(degree, 0)


def cell_id(col: int, row: int) -> str:
    """Encode a grid coordinate as the opaque position handle ``"col,row"``."""
    return f"{col},{row}"


@lru_cache(maxsize=4096)
def parse_cell(cid: str) -> tuple[int, int]:
    """Decode a ``"col,row"`` handle. Raises ValueError on malformed input."""
    col_s, _, row_s = cid.partition(",")
    if not col_s or not row_s or "," in row_s:
        raise ValueError(f"malformed cell id: {cid!r}")
    return int(col_s), int(row_s)


def _orientation(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> int:
    """Sign of the cross product ``(b-a) x (c-b)`` — the turn direction a->b->c.

    Standard building block for a robust segment-segment intersection test
    (CCW / orientation method): 0 collinear, >0 counter-clockwise, <0 clockwise.
    """
    val = (by - ay) * (cx - bx) - (bx - ax) * (cy - by)
    if val > 0:
        return 1
    if val < 0:
        return -1
    return 0


def _on_segment(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> bool:
    """True iff collinear point ``c`` lies within the bounding box of segment a-b."""
    return min(ax, bx) <= cx <= max(ax, bx) and min(ay, by) <= cy <= max(ay, by)


def _segments_intersect(
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    p4: tuple[float, float],
) -> bool:
    """True iff segment ``p1-p2`` properly or collinearly intersects ``p3-p4``.

    The classic orientation-based test: the two segments intersect iff each
    straddles the other's line (general case), OR an endpoint of one lies on
    the other segment (the collinear/touching edge case).
    """
    ax, ay = p1
    bx, by = p2
    cx, cy = p3
    dx, dy = p4
    o1 = _orientation(ax, ay, bx, by, cx, cy)
    o2 = _orientation(ax, ay, bx, by, dx, dy)
    o3 = _orientation(cx, cy, dx, dy, ax, ay)
    o4 = _orientation(cx, cy, dx, dy, bx, by)
    if o1 != o2 and o3 != o4:
        return True
    if o1 == 0 and _on_segment(ax, ay, bx, by, cx, cy):
        return True
    if o2 == 0 and _on_segment(ax, ay, bx, by, dx, dy):
        return True
    if o3 == 0 and _on_segment(cx, cy, dx, dy, ax, ay):
        return True
    return bool(o4 == 0 and _on_segment(cx, cy, dx, dy, bx, by))


# Tolerance, in cells, by which the wall index widens every segment before
# bucketing it, so a wall the floating-point segment test calls touching is
# never missed by a rounding error in the slab interpolation.
_INDEX_EPS = 1e-9


def _cells_touched(
    p1: tuple[float, float], p2: tuple[float, float], width: int, height: int
) -> list[tuple[int, int]] | None:
    """Every in-grid cell ``(col, row)`` whose closed unit square the segment
    ``p1-p2`` (widened by ``_INDEX_EPS``) touches or crosses — a superset.

    Walks the segment column slab by column slab: in slab ``c`` the segment's
    y-range is interpolated at the slab's two edges, and every row whose
    closed square overlaps that range is yielded. A coordinate on an integer
    boundary therefore belongs to the cells on both sides. Cells off the grid
    are dropped: no query ever reads them.

    ``None`` when the segment cannot be bucketed: a coordinate, or a slab
    bound computed from coordinates near the float limit, is not finite. The
    caller then tests that wall against every query.
    """
    x1, y1 = p1
    x2, y2 = p2
    if not all(math.isfinite(v) for v in (x1, y1, x2, y2)):
        return None
    eps = _INDEX_EPS * max(1.0, abs(x1), abs(y1), abs(x2), abs(y2))
    xmin, xmax = min(x1, x2), max(x1, x2)
    first_col = max(0, math.ceil(xmin - eps) - 1)
    last_col = min(width - 1, math.floor(xmax + eps))
    cells: list[tuple[int, int]] = []
    for col in range(first_col, last_col + 1):
        lo = max(col - eps, xmin)
        hi = min(col + 1 + eps, xmax)
        if x1 == x2:
            ylo, yhi = min(y1, y2), max(y1, y2)
        else:
            # The parameter first, so huge coordinates never multiply out
            # past the float range before the division brings them back.
            dy = y2 - y1
            ya = y1 + dy * ((lo - x1) / (x2 - x1))
            yb = y1 + dy * ((hi - x1) / (x2 - x1))
            ylo, yhi = min(ya, yb), max(ya, yb)
        if not (math.isfinite(ylo - eps) and math.isfinite(yhi + eps)):
            return None
        first_row = max(0, math.ceil(ylo - eps) - 1)
        last_row = min(height - 1, math.floor(yhi + eps))
        cells.extend((col, row) for row in range(first_row, last_row + 1))
    return cells


@lru_cache(maxsize=4096)
def _bresenham_cells(x0: int, y0: int, x1: int, y1: int) -> tuple[str, ...]:
    """Cell ids on the Bresenham line from ``(x0,y0)`` to ``(x1,y1)``, inclusive.

    Used for ``cover_between``'s "does an obstruction lie on the straight
    line between these two cells" query — a cell-traversal walk, distinct
    from the continuous-geometry segment test ``has_line_of_sight`` uses for
    wall edges.
    """
    cells = [cell_id(x0, y0)]
    dx = abs(x1 - x0)
    dy = -abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx + dy
    x, y = x0, y0
    while (x, y) != (x1, y1):
        e2 = 2 * err
        if e2 >= dy:
            err += dy
            x += sx
        if e2 <= dx:
            err += dx
            y += sy
        cells.append(cell_id(x, y))
    return tuple(cells)


@runtime_checkable
class SpatialTopology(Protocol):
    """The positional seam every combat resolves over.

    Position handles are opaque strings; ``GridTopology`` uses ``"col,row"``
    cell ids.
    """

    def is_adjacent(self, a: str, b: str) -> bool: ...

    def edge_distance(self, a: str, b: str, *, slow: Collection[str] = ()) -> int | None: ...

    def within_range(self, caster: str, target: str, range_ft: int) -> bool: ...

    def shortest_path(
        self, a: str, b: str, *, avoid: Collection[str] = (), slow: Collection[str] = ()
    ) -> list[str]: ...

    def has_line_of_sight(self, a: str, b: str) -> bool: ...

    def cover_between(
        self, a: str, b: str, occupied_cells: Collection[str] = ()
    ) -> CoverDegree: ...

    def cover_on_cell(self, cell: str) -> CoverDegree: ...

    def obscurement_on_cell(self, cell: str) -> Literal["none", "light", "heavy"]: ...

    def light_on_cell(self, cell: str) -> LightLevel: ...

    def can_see(self, a: str, b: str, senses: CombatantSenses | None = None) -> bool: ...

    def distance_ft(self, a: str, b: str) -> int | None: ...


class GridTopology:
    """Chebyshev (8-direction, one cell = ``cell_size_ft``) grid backend.

    Position handles are ``"col,row"`` cell ids. ``blocked_cells`` are
    impassable squares — movement may not enter them and paths route around
    them. ``wall_segments`` block line of sight, ``cover_cells`` grant
    half/three-quarters/total cover, ``difficult_terrain_cells`` double
    entry cost, and ``elevation_ft`` with ``stairs`` puts ground at different
    heights. See ``docs/dev/spatial-geometry.md`` for the geometry design.
    """

    def __init__(self, scene: GridScene) -> None:
        self._width = scene.width
        self._height = scene.height
        self._cell_size_ft = scene.cell_size_ft
        self._blocked: set[str] = set(scene.blocked_cells)
        self._walls: list[WallSegment] = list(scene.wall_segments)
        self._build_wall_index()
        self._cover_cells: dict[str, str] = dict(scene.cover_cells)
        self._difficult: set[str] = set(scene.difficult_terrain_cells)
        # Empty on level ground, which then costs nothing to check.
        self._elevation: dict[str, int] = {c: ft for c, ft in scene.elevation_ft.items() if ft}
        self._stairs: set[frozenset[str]] = {frozenset(pair) for pair in scene.stairs}
        self._lighting: dict[str, LightLevel] = dict(scene.lighting)
        self._default_lighting: LightLevel = scene.default_lighting
        self._obscurement: dict[str, Obscurement] = dict(scene.obscurement_cells)
        self.forget()

    def forget(self) -> None:
        """Drop what was worked out so far. It is worked out again when it is asked for."""
        # The steps from each cell, worked out once: the ground never changes, and a
        # monster looks for its way over the whole map several times a turn.
        self._steps: dict[str, tuple[tuple[str, int], ...]] = {}
        # Whether one cell sees another, for the same reason: every aim of an area asks it
        # of each cell the area could cover.
        self._sight: dict[tuple[str, str], bool] = {}
        self._places: dict[str, tuple[int, int, int] | None] = {}

    def _build_wall_index(self) -> None:
        """Bucket every wall by the in-grid cells its segment touches, so a
        step or sight test reads only the walls near the segment it tests.

        A wall ``_cells_touched`` cannot bucket (a non-finite coordinate, or
        slab bounds that overflow) is kept in ``_unindexed_walls`` and offered
        to every query.
        """
        buckets: dict[tuple[int, int], list[WallSegment]] = {}
        unindexed: list[WallSegment] = []
        for wall in self._walls:
            touched = _cells_touched(
                (wall.x1, wall.y1), (wall.x2, wall.y2), self._width, self._height
            )
            if touched is None:
                unindexed.append(wall)
                continue
            for cell in touched:
                buckets.setdefault(cell, []).append(wall)
        self._unindexed_walls: tuple[WallSegment, ...] = tuple(unindexed)
        self._wall_index: dict[tuple[int, int], tuple[WallSegment, ...]] = {
            cell: tuple(walls) for cell, walls in buckets.items()
        }

    def _walls_near(
        self, p1: tuple[float, float], p2: tuple[float, float]
    ) -> Iterable[WallSegment]:
        """The candidate walls for the segment ``p1-p2`` between two in-grid
        cell centres: every wall bucketed in a cell whose closed square the
        segment touches.

        Invariant: the result is a superset of the walls that intersect the
        segment. Any intersection point lies on the segment, hence in one of
        those squares, and the build put the wall in that square's bucket.
        The index only narrows the candidates; ``_segments_intersect`` still
        decides.
        """
        (x1, y1), (x2, y2) = p1, p2
        if abs(x1 - x2) <= 1 and abs(y1 - y2) <= 1:
            # One step: the segment stays inside its closed bounding box,
            # at most a 2x2 block of cells.
            cells: Iterable[tuple[int, int]] = [
                (c, r)
                for c in range(math.floor(min(x1, x2)), math.floor(max(x1, x2)) + 1)
                for r in range(math.floor(min(y1, y2)), math.floor(max(y1, y2)) + 1)
            ]
        else:
            # Two in-grid cell centres are always finite: never ``None``.
            cells = _cells_touched(p1, p2, self._width, self._height) or []
        seen: set[int] = set()
        candidates: list[WallSegment] = list(self._unindexed_walls)
        for cell in cells:
            for wall in self._wall_index.get(cell, ()):
                if id(wall) not in seen:
                    seen.add(id(wall))
                    candidates.append(wall)
        return candidates

    @property
    def cell_size_ft(self) -> int:
        """Feet per cell — the scale every ``*_ft`` argument is divided by."""
        return self._cell_size_ft

    def _in_bounds(self, cid: str) -> bool:
        try:
            col, row = parse_cell(cid)
        except ValueError:
            return False
        return 0 <= col < self._width and 0 <= row < self._height

    @property
    def has_heights(self) -> bool:
        """Whether some of the ground lies higher or lower than the rest."""
        return bool(self._elevation)

    def elevation_ft(self, cell: str) -> int:
        """How high the ground of ``cell`` lies, in feet."""
        return self._elevation.get(cell, 0)

    def _rise(self, a: str, b: str) -> int:
        """The difference in height between two cells, counted in cells."""
        return abs(self.elevation_ft(a) - self.elevation_ft(b)) // self._cell_size_ft

    def _chebyshev(self, a: str, b: str) -> int | None:
        """The distance in cells: the most of columns, rows and height."""
        here, there = self._place(a), self._place(b)
        if here is None or there is None:
            return None
        (ac, ar, ah), (bc, br, bh) = here, there
        return max(abs(ac - bc), abs(ar - br), abs(ah - bh))

    def _place(self, cell: str) -> tuple[int, int, int] | None:
        """Column, row and height in cells, or ``None`` off the map."""
        if cell not in self._places:
            on_the_map = self._in_bounds(cell)
            height = self.elevation_ft(cell) // self._cell_size_ft
            self._places[cell] = (*parse_cell(cell), height) if on_the_map else None
        return self._places[cell]

    def is_adjacent(self, a: str, b: str) -> bool:
        if a == b or b in self._blocked:
            return False
        dist = self._chebyshev(a, b)
        return dist == 1

    def _step_is_legal(self, a: str, b: str) -> bool:
        """SRD 5.2 §Playing on a Grid, "Corners" — a single step ``a -> b``
        (already Chebyshev-adjacent, ``b`` not blocked) is legal unless the
        centre-to-centre segment crosses or touches a wall, the step is a
        diagonal whose orthogonal corner cells include a blocked cell, or it
        crosses a ledge (``_crosses_ledge``)."""
        ac, ar = parse_cell(a)
        bc, br = parse_cell(b)
        dc, dr = bc - ac, br - ar
        if (
            dc != 0
            and dr != 0
            and (cell_id(ac + dc, ar) in self._blocked or cell_id(ac, ar + dr) in self._blocked)
        ):
            return False
        if self._elevation and self._crosses_ledge(a, b):
            return False
        if self._walls:
            p1 = (ac + 0.5, ar + 0.5)
            p2 = (bc + 0.5, br + 0.5)
            for wall in self._walls_near(p1, p2):
                if _segments_intersect(p1, p2, (wall.x1, wall.y1), (wall.x2, wall.y2)):
                    return False
        return True

    def _crosses_ledge(self, a: str, b: str) -> bool:
        """Whether the step from ``a`` to its neighbour ``b`` leads over an edge
        between two heights that is no stair. A diagonal step touches the four
        edges around its corner, and none of them may be a ledge: as at the end
        of a wall, nobody steps past the end of one."""
        ac, ar = parse_cell(a)
        bc, br = parse_cell(b)
        corners = (cell_id(bc, ar), cell_id(ac, br))
        return any(
            self.elevation_ft(c) != self.elevation_ft(d) and frozenset((c, d)) not in self._stairs
            for corner in corners
            for c, d in ((a, corner), (corner, b))
        )

    def edge_distance(self, a: str, b: str, *, slow: Collection[str] = ()) -> int | None:
        """One step's movement cost, in feet, entering ``b`` from adjacent ``a``;
        ``None`` when the step is illegal (not adjacent, ``b`` blocked, a wall
        crosses the step, it leads over a ledge, or a diagonal cuts a blocked
        corner: SRD 5.2 §Playing on a Grid "Corners"). A step of a stair
        costs what level ground does. SRD 5.2 §Difficult Terrain: entering a
        difficult-terrain cell costs double (keyed on the cell ENTERED). ``slow``
        cells are difficult for this mover: another creature's space."""
        if not self.is_adjacent(a, b) or not self._step_is_legal(a, b):
            return None
        cost = self._cell_size_ft
        if b in self._difficult or b in slow:
            cost *= 2
        return cost

    def within_range(self, caster: str, target: str, range_ft: int) -> bool:
        dist = self._chebyshev(caster, target)
        if dist is None:
            return False
        return dist * self._cell_size_ft <= range_ft

    def distance_ft(self, a: str, b: str) -> int | None:
        """Straight-line Chebyshev distance in feet (``None`` when either cell is
        out of bounds). SRD 5.2 grid rule: a diagonal step is one square. The
        SRD doesn't say how height counts on a grid; here it counts as a third
        direction, so a creature 10 feet up next to you is 10 feet away."""
        dist = self._chebyshev(a, b)
        return None if dist is None else dist * self._cell_size_ft

    def has_line_of_sight(self, a: str, b: str) -> bool:
        """SRD 5.2 §Point of Origin — "To block a line, an obstruction must
        provide Total Cover." Three obstruction sources:

        * ``wall_segments`` — the straight segment between the two cells'
          CENTER points is tested against every wall edge (grid-corner
          endpoints); any intersection blocks.
        * ``blocked_cells`` — a terrain feature that fills its space is Total
          Cover: any cell strictly between ``a`` and ``b`` on the Bresenham
          line that is blocked blocks sight. Endpoints never count.
        * ``elevation_ft``: ground that rises above the line between the two
          spaces (``_ground_hides``).

        None of the three ⇒ always True (unchanged behaviour).
        """
        seen = self._sight.get((a, b))
        if seen is None:
            seen = self._sight[a, b] = self._sees(a, b)
        return seen

    def _sees(self, a: str, b: str) -> bool:
        """``has_line_of_sight``, worked out."""
        if not self._in_bounds(a) or not self._in_bounds(b):
            return False
        ac, ar = parse_cell(a)
        bc, br = parse_cell(b)
        if self._blocked and not self._open_line(a, b):
            return False
        if self._elevation and self._ground_hides(a, b):
            return False
        if not self._walls:
            return True
        p1 = (ac + 0.5, ar + 0.5)
        p2 = (bc + 0.5, br + 0.5)
        for wall in self._walls_near(p1, p2):
            if _segments_intersect(p1, p2, (wall.x1, wall.y1), (wall.x2, wall.y2)):
                return False
        return True

    def _open_line(self, a: str, b: str) -> tuple[str, ...]:
        """The cells from ``a`` to ``b`` along a line that no blocked cell lies on, or
        ``()`` when there is none.

        Where the line runs along the border of two cells, the walk picks one of them,
        and the other one on the way back. A line that only grazes a wall is open, so
        one free walk of the two is enough, and sight is mutual."""
        for start, end in ((a, b), (b, a)):
            line = _bresenham_cells(*parse_cell(start), *parse_cell(end))
            if self._blocked.isdisjoint(line[1:-1]):
                return line if start == a else line[::-1]
        return ()

    def _ground_hides(self, a: str, b: str) -> bool:
        """Whether ground strictly between ``a`` and ``b`` rises above the straight
        line between the tops of the two spaces, each one cell high. The SRD gives
        no method for looking over an edge; this is the engine's.

        Where the line runs along the border of two cells, either can hide. The
        walk picks one of them, and the other one on the way back: both count, so
        that sight is mutual."""
        a_cell, b_cell = parse_cell(a), parse_cell(b)
        there = _bresenham_cells(*a_cell, *b_cell)
        back = _bresenham_cells(*b_cell, *a_cell)[::-1]
        steps = len(there) - 1
        top_a, top_b = (self.elevation_ft(c) + self._cell_size_ft for c in (a, b))
        return any(
            max(self.elevation_ft(there[n]), self.elevation_ft(back[n])) * steps
            > top_a * (steps - n) + top_b * n
            for n in range(1, steps)
        )

    def cover_between(self, a: str, b: str, occupied_cells: Collection[str] = ()) -> CoverDegree:
        """SRD 5.2 §Cover — the highest cover degree an obstruction on the
        straight line between ``a`` and ``b`` grants (``none < half <
        three_quarters < total``). Three sources, over the cells strictly between
        the endpoints on the line that ``has_line_of_sight`` finds open
        (``_open_line``):

        * ``cover_cells`` — host-authored degree per cell. The TARGET's own
          cell counts (an object in its space covers it); the ORIGIN cell
          never does;
        * ``blocked_cells`` — "an object that covers the whole target" ⇒ ``total``;
        * ``occupied_cells`` — "another creature … that covers at least half
          of the target" ⇒ ``half``. The caller passes the cells of every
          OTHER live combatant (never the attacker's or the target's own cell —
          those are skipped here defensively as well). Ally or enemy makes no
          difference (rule card: creature cover ignores alignment). A creature
          that stands far enough below the line covers nobody (``_rises_to``).

        Empty geometry and no occupants ⇒ ``"none"`` (unchanged behaviour).
        """
        if not self._in_bounds(a) or not self._in_bounds(b):
            return "none"
        occupied = set(occupied_cells)
        if not self._cover_cells and not self._blocked and not occupied:
            return "none"
        best: CoverDegree = "none"
        line = self._open_line(a, b)
        if not line:
            return "total"
        for n, cid in enumerate(line):
            if cid == a:
                continue
            degree: CoverDegree | None = self._cover_cells.get(cid)  # type: ignore[assignment]
            # Creature cover: the target's own cell is occupied by the target
            # itself and never grants it cover.
            if (
                cid != b
                and cid in occupied
                and (not self._elevation or self._rises_to(line, n))
                and (degree is None or _COVER_RANK[degree] < _COVER_RANK["half"])
            ):
                degree = "half"
            if degree is not None and _COVER_RANK[degree] > _COVER_RANK[best]:
                best = degree
        return best

    def _rises_to(self, line: Sequence[str], n: int) -> bool:
        """Whether a creature in the ``n``-th cell of ``line`` is high enough to cover
        half of what stands at its end: the top of its space lies above the line
        between the middles of the two spaces."""
        steps = len(line) - 1
        # Everything twice as high, for the half cell up to a middle.
        middle_a, middle_b = (
            2 * self.elevation_ft(cell) + self._cell_size_ft for cell in (line[0], line[-1])
        )
        top = 2 * (self.elevation_ft(line[n]) + self._cell_size_ft)
        return top * steps > middle_a * (steps - n) + middle_b * n

    def cover_on_cell(self, cell: str) -> CoverDegree:
        """SRD 5.2 §Cover — the ``cover_cells`` degree tagged directly on
        ``cell`` itself, with NO line walk to another point.

        ``cover_between`` always excludes its own ``a`` endpoint (an
        obstacle in the point of origin's own space never shields anyone
        else from that origin), so when an area of effect's point of origin
        happens to coincide with the one creature it affects (a small
        sphere centred on a lone target), the ordinary ``cover_between(a,
        b)`` walk degenerates to a single excluded point and can never see a
        tag on that shared cell. But §Cover ("an object that covers at
        least half of the target") still shields a creature standing in or
        behind an obstruction in its OWN space — this reads that tag
        directly, independent of any origin/endpoint exclusion rule. A
        blocked (impassable) cell counts as ``"total"``, matching
        ``cover_between``'s treatment of ``blocked_cells``.
        """
        if not self._in_bounds(cell):
            return "none"
        if cell in self._blocked:
            return "total"
        return self._cover_cells.get(cell, "none")  # type: ignore[return-value]

    def obscurement_on_cell(self, cell: str) -> Literal["none", "light", "heavy"]:
        """SRD 5.2 §Vision and Light — the ``obscurement_cells`` degree tagged
        directly on ``cell`` itself, with NO line walk to another point.

        Mirrors ``cover_on_cell`` exactly (same "read the tag on this one
        cell" shape); introduced for the Hide action's gate (SRD 5.2 Hide:
        "while you're Heavily Obscured or behind Three-Quarters Cover or
        Total Cover"). Out-of-bounds cells carry no obscurement tag.
        """
        if not self._in_bounds(cell):
            return "none"
        return self._obscurement.get(cell, "none")

    def light_on_cell(self, cell: str) -> LightLevel:
        """SRD 5.2 §Vision and Light — the light level tagged on ``cell``.

        "An area of Darkness is Heavily Obscured." Out-of-bounds cells carry
        no tag and fall back to the scene's ``default_lighting``, same as an
        untagged in-bounds cell.
        """
        if not self._in_bounds(cell):
            return self._default_lighting
        return self._lighting.get(cell, self._default_lighting)

    def can_see(self, a: str, b: str, senses: CombatantSenses | None = None) -> bool:
        """SRD 5.2 §Vision and Light — can a viewer in ``a`` with ``senses`` see
        a creature standing in ``b``?

        1. Line of sight (walls / blocked cells) is required for every sense —
           Blindsight: "you can see anything that isn't behind Total Cover".
        2. Blindsight or Truesight whose range reaches ``b`` sees through
           Darkness and heavy obscurement.
        3. A Heavily Obscured cell (``obscurement_cells == "heavy"``) is
           opaque to sight; Darkvision does not help (it only re-grades light).
        4. Bright or Dim Light in ``b`` is visible ("in a Lightly Obscured area
           ... you have Disadvantage on Wisdom (Perception) checks" — attacks
           are unaffected).
        5. Darkness in ``b`` needs Darkvision reaching ``b`` ("in Darkness
           within that range as if it were Dim Light").

        Tremorsense is deliberately not consulted — "it doesn't count as a
        form of sight" (SRD 5.2 glossary, Tremorsense). Conditions (Blinded)
        are the caller's concern (``rules/conditions.py``).
        """
        if not self.has_line_of_sight(a, b):
            return False
        distance = self._chebyshev(a, b)
        if distance is None:
            return False
        distance_ft = distance * self._cell_size_ft

        def reaches(range_ft: int | None) -> bool:
            return range_ft is not None and range_ft >= distance_ft

        if senses is not None and (reaches(senses.blindsight) or reaches(senses.truesight)):
            return True
        if self._obscurement.get(b) == "heavy":
            return False
        if self._lighting.get(b, self._default_lighting) != "dark":
            return True
        return senses is not None and reaches(senses.darkvision)

    def is_valid_cell(self, cid: str) -> bool:
        """True iff ``cid`` is in bounds and not impassable — a legal occupancy."""
        return self._in_bounds(cid) and cid not in self._blocked

    def cells_in_template(
        self,
        origin: str,
        shape: Literal["sphere", "cone", "line", "cube", "cylinder"],
        size_ft: int,
        *,
        direction: tuple[int, int] | None = None,
    ) -> list[str]:
        """SRD 5.2 §Areas of Effect — the in-bounds cell set for a template.

        Chebyshev metric throughout: ``radius_cells = size_ft // cell_size_ft``.

        * ``"sphere"``: every cell with ``max(|dx|, |dy|) <= radius_cells``
          from ``origin`` (origin included — SRD: "a Sphere's point of origin
          is included in the Sphere's area of effect").
        * ``"cylinder"``: the same cell set as ``"sphere"`` — SRD: "a
          Cylinder's point of origin is included in the area of effect". Its
          own height isn't modelled: it takes in ground at every height.
        * ``"line"``: requires ``direction`` (a nonzero grid-offset vector,
          normalized to one of the 8 unit grid directions); the
          ``radius_cells + 1`` cells stepping from the origin along that
          direction, origin included. NOTE: SRD 5.2 says a Line's (and a
          Cone's) point of origin "isn't included in the area of effect
          unless its creator decides otherwise", so this primitive is
          deliberately INCLUSIVE and the caller drops the origin. The only
          in-engine caller, ``areas.area_cells``, does exactly that via the
          typed ``AreaTemplate.includes_origin``, so no
          shipped behaviour is off-SRD; a host calling this directly must
          discard ``origin`` itself. Behaviour is pinned by tests.
        * ``"cone"``: requires ``direction``; a cell at offset ``(dx, dy)``
          from the origin is included iff its projection onto the direction
          (``forward``) is in ``[0, radius_cells]`` and its perpendicular
          offset (``lateral``) does not exceed ``forward`` — a widening 45°
          triangle from the origin, origin included (same SRD caveat as
          ``"line"`` above: the caller excludes it). See ``docs/dev/spatial-geometry.md`` for
          the full rationale (an engine convention, not literal SRD prose
          geometry — squares have no single canonical cone rasterization).
        * ``"cube"``: a face-anchored ``n x n`` block (``n = radius_cells``)
          whose near face touches the origin cell in ``direction`` —
          SRD: "A Cube's point of origin isn't included in the area of
          effect unless its creator decides otherwise" (origin excluded).
          Without a ``direction`` the block stands on its point of origin, the
          origin cell in its middle (for an even ``n`` the block reaches one
          cell further toward column 0 and row 0).
          See ``docs/dev/spatial-geometry.md`` for the placement convention.

        Every shape but the cylinder leaves out ground that lies more than
        ``size_ft`` above or below the origin. A shape's outline is otherwise the
        same at every height.

        See ``docs/dev/spatial-geometry.md``. Not part of the
        ``SpatialTopology`` Protocol.
        """
        if not self._in_bounds(origin):
            return []
        radius_cells = size_ft // self._cell_size_ft
        cells = self._footprint(origin, shape, radius_cells, direction)
        if not self._elevation or shape == "cylinder":
            return cells
        return [cell for cell in cells if self._rise(origin, cell) <= radius_cells]

    def _footprint(
        self, origin: str, shape: str, radius_cells: int, direction: tuple[int, int] | None
    ) -> list[str]:
        """``cells_in_template`` on level ground."""
        oc, orow = parse_cell(origin)
        # Offsets that stay on the map: a 500-ft emanation covers 40,000 squares.
        near_columns = range(max(-radius_cells, -oc), min(radius_cells, self._width - 1 - oc) + 1)
        near_rows = range(max(-radius_cells, -orow), min(radius_cells, self._height - 1 - orow) + 1)

        if shape in ("sphere", "cylinder"):
            cells: list[str] = []
            for dc in near_columns:
                for dr in near_rows:
                    if max(abs(dc), abs(dr)) <= radius_cells:
                        cid = cell_id(oc + dc, orow + dr)
                        if self._in_bounds(cid):
                            cells.append(cid)
            return cells

        if direction is None:
            if shape != "cube":
                raise ValueError(f"shape={shape!r} requires a direction vector")
            return self._block(oc - radius_cells // 2, orow - radius_cells // 2, radius_cells)
        ddc, ddr = direction
        if ddc == 0 and ddr == 0:
            raise ValueError("direction must be a nonzero vector")
        sdc = (ddc > 0) - (ddc < 0)
        sdr = (ddr > 0) - (ddr < 0)

        if shape == "line":
            line_cells: list[str] = []
            for step in range(radius_cells + 1):
                cid = cell_id(oc + sdc * step, orow + sdr * step)
                if self._in_bounds(cid):
                    line_cells.append(cid)
            return line_cells

        if shape == "cube":
            # ``radius_cells`` is the cube's side length here, not a radius.
            return self._cube_cells(oc, orow, sdc, sdr, radius_cells)

        if shape == "cone":
            cone_cells: list[str] = []
            for dc in near_columns:
                for dr in near_rows:
                    if max(abs(dc), abs(dr)) > radius_cells:
                        continue
                    forward = dc * sdc + dr * sdr
                    lateral = abs(dc * sdr - dr * sdc)
                    if 0 <= forward <= radius_cells and lateral <= forward:
                        cid = cell_id(oc + dc, orow + dr)
                        if self._in_bounds(cid):
                            cone_cells.append(cid)
            return cone_cells

        raise ValueError(f"unknown template shape: {shape!r}")

    def push_path(
        self,
        origin: str,
        target: str,
        distance_ft: int,
        *,
        occupied_cells: Collection[str] = (),
    ) -> list[str]:
        """Forced movement "straight away from" ``origin``: the cells a creature
        at ``target`` crosses when pushed ``distance_ft`` (SRD 5.2 Thunderwave
        "pushed 10 feet away from you", Push mastery "straight away from
        yourself"). Direction is the sign of ``target - origin`` per axis (one
        of the 8 grid directions). The walk stops early at the grid edge, a
        blocked cell, a wall, a corner cut, a ledge (``edge_distance`` is
        ``None``) or an occupied cell — the creature is moved as far as it can go
        and never falls. Grid-only; not part of ``SpatialTopology``."""
        if not self._in_bounds(origin) or not self._in_bounds(target) or origin == target:
            return []
        oc, orow = parse_cell(origin)
        tc, tr = parse_cell(target)
        sdc = (tc > oc) - (tc < oc)
        sdr = (tr > orow) - (tr < orow)
        occupied = set(occupied_cells)
        out: list[str] = []
        current = target
        for _ in range(distance_ft // self._cell_size_ft):
            cc, cr = parse_cell(current)
            nxt = cell_id(cc + sdc, cr + sdr)
            if (
                not self._in_bounds(nxt)
                or nxt in occupied
                or self.edge_distance(current, nxt) is None
            ):
                break
            out.append(nxt)
            current = nxt
        return out

    def _block(self, left: int, top: int, side: int) -> list[str]:
        cells = (cell_id(left + c, top + r) for c in range(side) for r in range(side))
        return [cell for cell in cells if self._in_bounds(cell)]

    def _cube_cells(self, oc: int, orow: int, sdc: int, sdr: int, side: int) -> list[str]:
        """The face-anchored ``side x side`` block for ``"cube"`` — see the
        placement convention in ``cells_in_template``'s docstring and
        ``docs/dev/spatial-geometry.md``."""
        if sdc != 0 and sdr != 0:
            cols = [oc + sdc * k for k in range(1, side + 1)]
            rows = [orow + sdr * k for k in range(1, side + 1)]
        elif sdc != 0:
            cols = [oc + sdc * k for k in range(1, side + 1)]
            rows = [orow - side // 2 + k for k in range(side)]
        else:
            cols = [oc - side // 2 + k for k in range(side)]
            rows = [orow + sdr * k for k in range(1, side + 1)]
        cube_cells: list[str] = []
        for c in cols:
            for r in rows:
                cid = cell_id(c, r)
                if self._in_bounds(cid):
                    cube_cells.append(cid)
        return cube_cells

    def _neighbors(self, cid: str) -> tuple[tuple[str, int], ...]:
        """The cells one legal step away with the cost to enter each, by column, then row."""
        if cid not in self._steps:
            self._steps[cid] = tuple(self._steps_from(cid))
        return self._steps[cid]

    def _steps_from(self, cid: str) -> list[tuple[str, int]]:
        col, row = parse_cell(cid)
        out: list[tuple[str, int]] = []
        for dc in (-1, 0, 1):
            for dr in (-1, 0, 1):
                if dc == 0 and dr == 0:
                    continue
                nid = cell_id(col + dc, row + dr)
                cost = self.edge_distance(cid, nid)
                if cost is not None:
                    out.append((nid, cost))
        return out

    def shortest_path(
        self,
        a: str,
        b: str,
        *,
        avoid: Collection[str] = (),
        slow: Collection[str] = (),
        never_nearer_to: str | None = None,
    ) -> list[str]:
        """The cheapest path from ``a`` to ``b`` over LEGAL steps, by the sum of
        ``edge_distance`` (difficult terrain costs double). Between paths of one
        price, the fewest cells win, then the path whose cells come first by
        ``(column, row)``; the tie-break is part of the seeded contract.
        ``avoid`` cells are never entered (occupied-by-enemy cells, SRD 5.2
        §Moving Around Other Creatures), ``slow`` cells are Difficult Terrain (the
        space of one it may pass); ``b`` in ``avoid`` ⇒ ``[]``. No step
        shortens the distance to ``never_nearer_to`` (a Frightened creature's
        source of fear)."""
        if not self._in_bounds(a) or not self._in_bounds(b):
            return []
        if a == b:
            return [a]
        avoid_set = set(avoid)
        if b in avoid_set:
            return []
        # Dijkstra over (cost, cells, the cells themselves). Where no cell costs more
        # than another, that order finds the path a breadth-first search would.
        start = (0, 1, [parse_cell(a)])
        best = {a: start}
        frontier = [start]
        while frontier:
            found = heapq.heappop(frontier)
            cost, cells, path = found
            here = cell_id(*path[-1])
            if here == b:
                return [cell_id(*cell) for cell in path]
            if found is not best[here]:
                continue
            for nb, step in self._neighbors(here):
                if nb in avoid_set or (
                    never_nearer_to is not None
                    and (self._chebyshev(nb, never_nearer_to) or 0)
                    < (self._chebyshev(here, never_nearer_to) or 0)
                ):
                    continue
                if nb in slow:
                    step = 2 * self._cell_size_ft
                onward = (cost + step, cells + 1, [*path, parse_cell(nb)])
                if nb not in best or onward < best[nb]:
                    best[nb] = onward
                    heapq.heappush(frontier, onward)
        return []

    def reachable_cells(
        self,
        start: str,
        budget_ft: int,
        *,
        avoid: Collection[str] = (),
        slow: Collection[str] = (),
    ) -> dict[str, tuple[int, str | None]]:
        """Every cell a creature standing on ``start`` can walk to for at most
        ``budget_ft`` of movement, mapped to ``(cost_ft, previous_cell)``:
        the cheapest route's price (SRD 5.2 §Difficult Terrain: entering a
        difficult cell costs double) and the cell that route enters it from
        (``None`` for ``start``, cost 0). Follow ``previous_cell`` back to
        ``start`` for the route itself.

        Dijkstra over the same legal steps as ``shortest_path`` (walls, blocked
        cells, cut corners); ``avoid`` cells are never entered (an enemy's
        space, SRD 5.2 §Moving Around Other Creatures), ``slow`` cells are
        Difficult Terrain. Ties keep the route
        found first, popping equal costs in ``(column, row)`` order, so the
        result is deterministic. Bounded by the budget: at most
        ``(2 * budget_ft // cell_size_ft + 1) ** 2`` cells, whatever the grid
        size. ``{}`` for an out-of-bounds ``start``. Grid-only; not part of
        ``SpatialTopology``."""
        if not self._in_bounds(start):
            return {}
        avoid_set = set(avoid)
        reached: dict[str, tuple[int, str | None]] = {start: (0, None)}
        col, row = parse_cell(start)
        frontier: list[tuple[int, int, int, str]] = [(0, col, row, start)]
        while frontier:
            cost, _, _, cid = heapq.heappop(frontier)
            if cost > reached[cid][0]:
                continue
            for nb, step in self._neighbors(cid):
                if nb in slow:
                    step = 2 * self._cell_size_ft
                if nb in avoid_set or cost + step > budget_ft:
                    continue
                known = reached.get(nb)
                if known is None or cost + step < known[0]:
                    reached[nb] = (cost + step, cid)
                    nb_col, nb_row = parse_cell(nb)
                    heapq.heappush(frontier, (cost + step, nb_col, nb_row, nb))
        return reached

    def cells_from(self, start: str, *, avoid: Collection[str] = ()) -> Iterator[str]:
        """Every cell a creature on ``start`` can walk to with movement enough, ``start``
        first, then by the fewest steps: ``reachable_cells`` for a question that ends at
        the first cell that answers it. ``avoid`` cells are never entered."""
        if not self._in_bounds(start):
            return
        seen = {start, *avoid}
        queue = deque([start])
        while queue:
            cell = queue.popleft()
            yield cell
            for onward, _ in self._neighbors(cell):
                if onward not in seen:
                    seen.add(onward)
                    queue.append(onward)


__all__ = [
    "GridTopology",
    "SpatialTopology",
    "cell_id",
    "parse_cell",
]
