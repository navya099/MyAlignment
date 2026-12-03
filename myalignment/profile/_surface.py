"""Sample a continuous ground profile on the visible faces of a TIN."""
from __future__ import annotations

from itertools import pairwise
import math

from cadgeom import Point2d
from shapely import LineString, Point, Polygon, STRtree, box

from myalignment.alignment.intersection import intersection_stations
from myalignment.alignment.offset_station_map import OffsetStationMap
from myalignment.enitity.entity_collection import AlignmentEntityCollection
from myalignment.enitity.line_entity import LineEntity
from myalignment.enitity.spiral_entity import SpiralEntity
from myalignment.surface.breakline_type import BreaklineType


def _xy_roundoff(point, length):
    return 16 * math.ulp(max(1.0, abs(point.x), abs(point.y), length))


def _crossing_stations(entity, start, end, offset, faces, index, points):
    path = entity.offset_by(offset) if offset else entity
    station_map = None
    if offset:
        station_map = OffsetStationMap(AlignmentEntityCollection((entity,)), AlignmentEntityCollection((path,)))
    if isinstance(path, LineEntity):
        a, b = entity.point_at(start, offset), entity.point_at(end, offset)
        line = LineString(((a.x, a.y), (b.x, b.y)))
        tolerance = max(_xy_roundoff(a, path.length), _xy_roundoff(b, path.length))
        candidates = index.query(line, predicate="dwithin", distance=tolerance)
    else:
        radius = path.length
        if isinstance(path, SpiralEntity):
            # Some spiral formulas use a nominal length, not true arc length.
            # At L/R <= 2 each supported base curve has |dXY/ds| <= 2. A
            # parallel curve adds at most two offset lengths to displacement.
            geometry = path.geometry
            if geometry.params.length <= 2 * geometry.params.radius:
                radius = 2 * (geometry.params.length + abs(geometry._offset))
            else:
                radius = math.inf
        a = path.start_coord
        candidates = (index.query(box(a.x - radius, a.y - radius, a.x + radius, a.y + radius))
                      if math.isfinite(radius) else range(len(faces)))

    edges = set()
    for idx in candidates:
        face = faces[idx]
        for i, j in ((face.a, face.b), (face.b, face.c), (face.c, face.a)):
            edges.add((min(i, j), max(i, j)))
    for i, j in edges:
        a, b = points[i], points[j]
        edge = LineEntity.create(Point2d(a.x, a.y), Point2d(b.x, b.y))
        for hit in intersection_stations(path, edge):
            station = station_map.backward(hit) if station_map else hit
            if start < station < end:
                yield station


def _stations(entity, start, end, offset, interval, faces, index, points):
    interior = list(_crossing_stations(entity, start, end, offset, faces, index, points))
    if not isinstance(entity, LineEntity):
        count = math.ceil((end - start) / interval)
        interior.extend(start + (end - start) * i / count for i in range(1, count))
    yield start
    previous = start
    tolerance = max(1e-9, 4 * math.ulp(start), 4 * math.ulp(end))
    for station in sorted(interior):
        if station - previous > tolerance and end - station > tolerance:
            yield station
            previous = station
    yield end


def surface_profile_points(alignment, surface, start_station, end_station, offset, interval):
    start = alignment.start_station if start_station is None else start_station
    end = alignment.end_station if end_station is None else end_station
    if not alignment.is_valid:
        raise ValueError("Cannot create a surface profile on an empty alignment")
    if not (alignment.start_station <= start < end <= alignment.end_station):
        raise ValueError("Surface profile range must lie within the raw alignment station range")
    if not math.isfinite(offset) or not math.isfinite(interval) or interval <= 0:
        raise ValueError("Surface profile offset must be finite and interval must be finite and positive")

    points = surface.points
    faces = tuple(f for f in surface.triangles if f.area_2d(points) >= 5e-13)
    index = STRtree([Polygon([(p.x, p.y) for p in f.vertices(points)]) for f in faces])
    walls = tuple(line for line in surface.breaklines if line.breakline_type is BreaklineType.WALL)
    last_point = None
    last_elevation = None
    for entity in alignment.entities:
        low, high = max(start, entity.start_station), min(end, entity.end_station)
        if low >= high:
            continue
        first_point = entity.point_at(low, offset)
        if last_point is not None and last_point.distance_to(first_point) > 1e-6:
            raise ValueError(f"Offset path is discontinuous at raw station {low:g}")
        stations = _stations(entity, low, high, offset, interval, faces, index, points)
        for a, b in pairwise(stations):
            mid = a + (b - a) / 2
            center = entity.point_at(mid, offset)
            xy = Point(center.x, center.y)
            hits = index.query(xy, predicate="intersects")
            if not len(hits):
                # Trigonometry on a TIN boundary can displace the midpoint by a few ulps.
                hits = index.query_nearest(xy, max_distance=_xy_roundoff(center, entity.length))
            if not len(hits):
                raise ValueError(f"No TIN coverage between raw stations {a:g} and {b:g}")
            # On a shared wall edge, use the TIN's designated wall-side elevation.
            face = faces[hits[0]]
            if len(hits) > 1:
                for wall in walls:
                    target = wall.elevation_at_x_y(center.x, center.y)
                    if target is not None:
                        face = min(
                            (faces[i] for i in hits),
                            key=lambda f: abs(f.elevation_at(center.x, center.y, points) - target),
                        )
                        break
            p, q = entity.point_at(a, offset), entity.point_at(b, offset)
            z_start, z_end = face.elevation_at(p.x, p.y, points), face.elevation_at(q.x, q.y, points)
            if last_elevation is None:
                yield a, z_start
            elif not math.isclose(last_elevation, z_start, rel_tol=0, abs_tol=1e-6):
                raise ValueError(f"Discontinuous TIN elevation at raw station {a:g}")
            yield b, z_end
            last_elevation, last_point = z_end, q
