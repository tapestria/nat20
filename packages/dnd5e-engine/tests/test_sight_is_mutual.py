"""Two creatures see each other or neither does, whatever stands between them."""

from __future__ import annotations

import random

import pytest

from dnd5e_engine.spatial import GridTopology, cell_id
from dnd5e_engine.specs import GridScene


@pytest.mark.parametrize("seed", range(12))
def test_sight_and_total_cover_are_the_same_from_both_ends(seed: int) -> None:
    rng = random.Random(seed)
    blocked = sorted({cell_id(rng.randrange(12), rng.randrange(12)) for _ in range(20)})
    grid = GridTopology(GridScene(width=12, height=12, blocked_cells=blocked))
    cells = [cell_id(x, y) for x in range(12) for y in range(12)]
    for a in cells:
        if a in blocked:
            continue
        for b in rng.sample(cells, 30):
            if b in blocked:
                continue
            sees = grid.has_line_of_sight(a, b)
            assert sees == grid.has_line_of_sight(b, a), (a, b)
            assert (grid.cover_between(a, b) == "total") == (not sees), (a, b)


def test_a_line_that_only_grazes_a_corner_is_open() -> None:
    """From 0,0 to 2,1 the line runs between 1,0 and 1,1: one of them is no wall
    across it, both are."""
    for blocked, seen in ((["1,0"], True), (["1,1"], True), (["1,0", "1,1"], False)):
        grid = GridTopology(GridScene(width=5, height=5, blocked_cells=blocked))
        assert grid.has_line_of_sight("0,0", "2,1") is seen
        assert grid.has_line_of_sight("2,1", "0,0") is seen
