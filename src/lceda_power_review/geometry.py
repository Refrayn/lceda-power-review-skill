from __future__ import annotations

import math
from typing import Iterable, Sequence

Point = tuple[float, float]


def point_distance(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def polyline_length(points: Sequence[Sequence[float]]) -> float:
    pairs = [(float(point[0]), float(point[1])) for point in points]
    return sum(point_distance(a, b) for a, b in zip(pairs, pairs[1:]))


def point_to_segment_distance(point: Point, start: Point, end: Point) -> float:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    if dx == 0 and dy == 0:
        return point_distance(point, start)
    projection = ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / (
        dx * dx + dy * dy
    )
    projection = max(0.0, min(1.0, projection))
    nearest = (start[0] + projection * dx, start[1] + projection * dy)
    return point_distance(point, nearest)


def _orientation(a: Point, b: Point, c: Point) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(a: Point, b: Point, p: Point) -> bool:
    return (
        min(a[0], b[0]) - 1e-12 <= p[0] <= max(a[0], b[0]) + 1e-12
        and min(a[1], b[1]) - 1e-12 <= p[1] <= max(a[1], b[1]) + 1e-12
    )


def segments_intersect(a: Point, b: Point, c: Point, d: Point) -> bool:
    o1 = _orientation(a, b, c)
    o2 = _orientation(a, b, d)
    o3 = _orientation(c, d, a)
    o4 = _orientation(c, d, b)
    if ((o1 > 0 and o2 < 0) or (o1 < 0 and o2 > 0)) and (
        (o3 > 0 and o4 < 0) or (o3 < 0 and o4 > 0)
    ):
        return True
    if abs(o1) < 1e-12 and _on_segment(a, b, c):
        return True
    if abs(o2) < 1e-12 and _on_segment(a, b, d):
        return True
    if abs(o3) < 1e-12 and _on_segment(c, d, a):
        return True
    if abs(o4) < 1e-12 and _on_segment(c, d, b):
        return True
    return False


def segment_distance(a: Point, b: Point, c: Point, d: Point) -> float:
    if segments_intersect(a, b, c, d):
        return 0.0
    return min(
        point_to_segment_distance(a, c, d),
        point_to_segment_distance(b, c, d),
        point_to_segment_distance(c, a, b),
        point_to_segment_distance(d, a, b),
    )


def segments_from_points(points: Sequence[Sequence[float]]) -> list[tuple[Point, Point]]:
    parsed = [(float(point[0]), float(point[1])) for point in points]
    return list(zip(parsed, parsed[1:]))


def distance_to_board_edge(point: Point, width_mm: float, height_mm: float) -> float:
    x, y = point
    if not (0.0 <= x <= width_mm and 0.0 <= y <= height_mm):
        return min(-x, x - width_mm, -y, y - height_mm)
    return min(x, width_mm - x, y, height_mm - y)


def inside_rectangle(
    point: Point, rectangle: dict[str, float]
) -> bool:
    return (
        float(rectangle["x_min"]) <= point[0] <= float(rectangle["x_max"])
        and float(rectangle["y_min"]) <= point[1] <= float(rectangle["y_max"])
    )


def pair_count(items: Iterable[tuple[int, object]]) -> int:
    count = sum(1 for _ in items)
    return count * (count - 1) // 2

