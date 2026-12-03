from collections.abc import Iterable
from typing import TYPE_CHECKING

from shapely import LineString, Point, Polygon, STRtree

if TYPE_CHECKING:
    from myalignment.render.primitives_3d import Point3D
    from myalignment.surface.tin_surface import TinSurface


def _pipe_cover(centerline, crown_above_center, points, faces, triangles, index):
    if not centerline:
        return None
    start, end = centerline
    a, b = (start.x, start.y), (end.x, end.y)
    if a == b:
        return min((
            faces[i].elevation_at(*a, points) - max(start.z, end.z) - crown_above_center
            for i in index.query(Point(*a), predicate="intersects")
        ), default=None)

    path = LineString((a, b))
    dx, dy = b[0] - a[0], b[1] - a[1]
    ux, uy = dx / path.length, dy / path.length
    dz = end.z - start.z
    intervals = []
    min_cover = None
    for i in index.query(path, predicate="intersects"):
        face = faces[i]
        crossing = triangles[i].intersection(path)
        if crossing.is_empty:
            continue
        fractions = []
        for x, y in crossing.coords:
            fraction = min(1.0, max(0.0, ((x - a[0]) * ux + (y - a[1]) * uy) / path.length))
            fractions.append(fraction)
            cover = face.elevation_at(x, y, points) - (start.z + fraction * dz) - crown_above_center
            min_cover = cover if min_cover is None else min(min_cover, cover)
        intervals.append((min(fractions), max(fractions)))

    cursor = 0.0
    tolerance = max(1e-12, 1e-8 / path.length)
    for low, high in sorted(intervals):
        if low > cursor + tolerance:
            return None
        cursor = max(cursor, high)
    return min_cover if cursor >= 1 - tolerance else None


def minimum_covers(
    runs: Iterable[tuple[tuple["Point3D", ...], float]], surface: "TinSurface",
) -> tuple[float | None, ...]:
    """관 중심선과 외측 관정 높이로 TIN 전체가 덮는 직선 관의 최소 토피를 구한다."""
    points = surface.points
    faces = tuple(face for face in surface.triangles if face.area_2d(points) >= 5e-13)
    triangles = tuple(Polygon([(p.x, p.y) for p in face.vertices(points)]) for face in faces)
    index = STRtree(triangles)
    return tuple(
        _pipe_cover(centerline, crown_above_center, points, faces, triangles, index)
        for centerline, crown_above_center in runs
    )
