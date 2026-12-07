from __future__ import annotations

from dataclasses import dataclass
import math
from typing import TYPE_CHECKING

from cadgeom import Point2d

from myalignment.render.primitives_3d import Point3D, Primitive3D, Style3D

if TYPE_CHECKING:
    from myalignment.alignment.alignment import Alignment
    from myalignment.corridor.corridor import Corridor
    from myalignment.profile.profile import Profile

_PIER_STYLE = Style3D(color=8, layer="C-CORRIDOR-PIERS")
_FACES = (
    (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
    (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
    (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7),
)


@dataclass(frozen=True, slots=True)
class PierInstance:
    """월드 좌표의 기둥 배치. footprint는 평면 반시계 방향이다."""

    station: float
    offset: float
    footprint: tuple[Point2d, ...]
    top: float
    bottom: float
    volume: float

    def mesh(self, z_offset: float = 0.0) -> Primitive3D:
        return Primitive3D.mesh(
            (Point3D(p.x, p.y, elevation + z_offset)
             for elevation in (self.bottom, self.top) for p in self.footprint),
            _FACES, _PIER_STYLE,
        )

    def section_offsets(self, center: Point2d, azimuth: float) -> tuple[float, float] | None:
        """횡단 평면과 기둥 평면 외곽이 만나는 횡거 범위."""
        ux, uy = math.cos(azimuth), math.sin(azimuth)
        corners = []
        for p in self.footprint:
            dx, dy = p.x - center.x, p.y - center.y
            along = dx * ux + dy * uy
            corners.append((0.0 if abs(along) <= 1e-9 else along, dx * uy - dy * ux))
        offsets = [offset for along, offset in corners if along == 0]
        for (a, x), (b, y) in zip(corners, corners[1:] + corners[:1]):
            if a * b < 0:
                offsets.append(x + (y - x) * a / (a - b))
        if offsets and max(offsets) - min(offsets) > 1e-9:
            return min(offsets), max(offsets)
        return None


def _instance(alignment, station, placement, profile):
    pier, offset = placement.pier, placement.offset
    center = alignment.point_at(station, offset)
    angle = alignment.tangent_at(station)
    ux, uy = math.cos(angle), math.sin(angle)
    d, w = pier.depth / 2, pier.width / 2
    footprint = tuple(
        Point2d(center.x + dx * ux - dy * uy, center.y + dx * uy + dy * ux)
        for dx, dy in ((-d, -w), (d, -w), (d, w), (-d, w))
    )
    bottom = pier.bottom_elevation
    if pier.bottom_surface is not None:
        surface = pier.bottom_surface
        if surface.triangle_at(center.x, center.y) is None:
            raise ValueError(f"STA {station:g}: pier center is outside the bottom TIN")
        bottom = surface.elevation_at(center.x, center.y)
    top = (profile.elevation_at(station) if profile is not None else 0.0) + pier.top_offset
    if not math.isfinite(top) or top <= bottom:
        raise ValueError(f"STA {station:g}: pier top must be finite and above its bottom")
    return PierInstance(station, offset, footprint, top, bottom, pier.width * pier.depth * (top - bottom))


def _pier_instances(
    corridor: Corridor, alignment: Alignment, *, profile: Profile | None = None,
    baseline_name: str | None = None,
) -> tuple[PierInstance, ...]:
    profiles = {item.name: item for item in alignment.profiles}
    instances = {}
    for region, baseline in corridor._regions_with_baselines(None, alignment.name, baseline_name):
        for placement in getattr(region.assembly, "pier_placements", ()):
            for station in placement.stations:
                if not region.start_station <= station <= region.end_station:
                    continue
                grade = profile
                if grade is None and baseline is not None and baseline.profile_name:
                    grade = profiles.get(baseline.profile_name)
                    if grade is None:
                        raise ValueError(f"Missing profile: {baseline.profile_name}")
                key = (station, placement.offset, baseline.name if baseline is not None else "")
                instance = _instance(alignment, station, placement, grade)
                previous = instances.setdefault(key, instance)
                if previous != instance:
                    raise ValueError(f"STA {station:g}: conflicting pier placements at offset {placement.offset:g}")
    return tuple(instances[key] for key in sorted(instances))
