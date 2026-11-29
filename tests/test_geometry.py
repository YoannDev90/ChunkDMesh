"""Tests for chunk/region shape helpers."""

from config import ChunkyShape
from geometry import is_inside_shape, region_intersects_shape


class TestIsInsideShape:
    def test_circle_accepts_string(self):
        assert is_inside_shape(0, 0, "circle", 100)
        assert is_inside_shape(100, 0, "circle", 100)
        assert not is_inside_shape(101, 0, "circle", 100)
        assert not is_inside_shape(1000, 0, "circle", 100)

    def test_circle_accepts_enum(self):
        assert is_inside_shape(0, 0, ChunkyShape.CIRCLE, 100)
        assert not is_inside_shape(1000, 0, ChunkyShape.CIRCLE, 100)

    def test_diamond(self):
        assert is_inside_shape(10, 10, "diamond", 20)
        assert is_inside_shape(20, 0, "diamond", 20)
        assert not is_inside_shape(21, 0, "diamond", 20)

    def test_square_always_inside(self):
        assert is_inside_shape(10_000, 10_000, "square", 1)


class TestRegionIntersectsShape:
    def test_square(self):
        assert region_intersects_shape(100, -100, "square", 1)

    def test_circle_edge_region_is_kept(self):
        # Region 3 covers chunks 96..127; chunks 96..100 are inside radius 100.
        assert region_intersects_shape(3, 0, "circle", 100)
        # Region 4 covers chunks 128..159, entirely outside radius 100.
        assert not region_intersects_shape(4, 0, "circle", 100)

    def test_diamond_edge_region_is_kept(self):
        assert region_intersects_shape(0, 1, "diamond", 32)
        assert not region_intersects_shape(1, 1, "diamond", 32)
