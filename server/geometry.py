"""Geometry helpers for task generation."""

from __future__ import annotations

import math
from collections.abc import Iterator

from config import ChunkyShape


def generate_spiral_order(radius_regions: int) -> Iterator[tuple[int, int]]:
    """Generate region coordinates in concentric rings from center (0,0).

    Yields (rx, rz) tuples ordered by distance from center.
    """
    yield (0, 0)

    for ring in range(1, radius_regions + 1):
        coords: list[tuple[int, int]] = []

        for x in range(-ring, ring + 1):
            coords.append((x, -ring))
        for z in range(-ring + 1, ring + 1):
            coords.append((ring, z))
        for x in range(ring - 1, -ring - 1, -1):
            coords.append((x, ring))
        for z in range(ring - 1, -ring, -1):
            coords.append((-ring, z))

        coords.sort(key=lambda c: (c[0] ** 2 + c[1] ** 2, math.atan2(c[1], c[0])))
        yield from coords


REGION_SIZE_CHUNKS = 32


def _shape_value(shape: str | ChunkyShape) -> str:
    """Accept either a config string or a ChunkyShape member."""
    return shape.value if isinstance(shape, ChunkyShape) else shape


def is_inside_shape(cx: int, cz: int, shape: str, radius_chunks: int) -> bool:
    """Check if a chunk coordinate (cx, cz) is inside the given shape with radius."""
    shape_value = _shape_value(shape)
    if shape_value == ChunkyShape.SQUARE.value:
        return True
    if shape_value == ChunkyShape.CIRCLE.value:
        return (cx**2 + cz**2) <= radius_chunks**2
    if shape_value in (ChunkyShape.DIAMOND.value, ChunkyShape.TRIANGLE.value):
        return abs(cx) + abs(cz) <= radius_chunks
    if shape_value in (ChunkyShape.HEXAGON.value, ChunkyShape.PENTAGON.value, ChunkyShape.STAR.value):
        return (cx**2 + cz**2) <= radius_chunks**2
    return True


def _min_abs_in_interval(lo: int, hi: int) -> int:
    """Smallest absolute value in the inclusive integer interval [lo, hi]."""
    if lo <= 0 <= hi:
        return 0
    return min(abs(lo), abs(hi))


def region_intersects_shape(rx: int, rz: int, shape: str, radius_chunks: int) -> bool:
    """True when a 32x32-chunk region contains at least one chunk inside the shape.

    Using the nearest point of the region rectangle (instead of one corner or
    the region centre) avoids dropping edge regions that still contain chunks
    inside a circle or diamond.
    """
    shape_value = _shape_value(shape)
    if shape_value == ChunkyShape.SQUARE.value:
        return True

    x0, x1 = rx * REGION_SIZE_CHUNKS, rx * REGION_SIZE_CHUNKS + REGION_SIZE_CHUNKS - 1
    z0, z1 = rz * REGION_SIZE_CHUNKS, rz * REGION_SIZE_CHUNKS + REGION_SIZE_CHUNKS - 1
    dx = _min_abs_in_interval(x0, x1)
    dz = _min_abs_in_interval(z0, z1)

    if shape_value == ChunkyShape.CIRCLE.value:
        return dx * dx + dz * dz <= radius_chunks**2
    if shape_value in (ChunkyShape.DIAMOND.value, ChunkyShape.TRIANGLE.value):
        return dx + dz <= radius_chunks
    if shape_value in (ChunkyShape.HEXAGON.value, ChunkyShape.PENTAGON.value, ChunkyShape.STAR.value):
        return dx * dx + dz * dz <= radius_chunks**2
    return True
