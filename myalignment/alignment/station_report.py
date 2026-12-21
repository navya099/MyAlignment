"""Incremental station reports for horizontal alignment and profile geometry."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import math
from pathlib import Path
from typing import TYPE_CHECKING

from myalignment.alignment._report import report_elevation, report_stations, write_report_csv

from myalignment.enitity.arc_entity import ArcEntity
from myalignment.enitity.spiral_entity import SpiralEntity
from myalignment.profile.vertical_geometry_extractor import VerticalGeometryExtractor
from myalignment.profile.vertical_geometry_type import VerticalGeometryPointType

if TYPE_CHECKING:
    from myalignment.alignment.alignment import Alignment
    from myalignment.profile.profile import Profile


@dataclass(frozen=True, slots=True)
class AlignmentStationRow:
    station: float
    x: float
    y: float
    z: float | None
    tangent_angle_deg: float
    elevation: float | None


def alignment_station_report(
    alignment: Alignment,
    interval: float,
    *,
    start_station: float | None = None,
    end_station: float | None = None,
    profile: Profile | None = None,
    align_to_interval: bool = False,
    include_horizontal_curve_points: bool = False,
    include_vertical_geometry_points: bool = False,
) -> tuple[AlignmentStationRow, ...]:
    """Sample raw stations, including both endpoints, with world XY and profile Z.

    With align_to_interval, intermediate stations are multiples of interval from raw station zero.
    The tangent angle is measured counterclockwise from world +X in degrees.
    Z and elevation both represent the selected profile's elevation.
    """
    stations = report_stations(
        alignment, interval, start_station, end_station, align_to_interval=align_to_interval,
    )
    profile = profile if profile is not None else alignment.fg_profile or alignment.eg_profile
    extra_stations = []
    if include_horizontal_curve_points:
        extra_stations.extend(
            station for entity in alignment.entities if isinstance(entity, (ArcEntity, SpiralEntity))
            for station in (entity.start_station, entity.end_station)
        )
    if include_vertical_geometry_points and profile is not None:
        types = (VerticalGeometryPointType.VPC, VerticalGeometryPointType.PVI, VerticalGeometryPointType.VPT)
        extra_stations.extend(point.station for point in VerticalGeometryExtractor.extract(profile)
                              if point.point_type in types)

    start, end = stations[0], stations[-1]
    merged = [start]
    for station in sorted(set(stations).union(s for s in extra_stations if start < s < end)):
        if merged[-1] < station < end and station - merged[-1] > max(math.ulp(station), math.ulp(merged[-1])):
            if end - station > math.ulp(end):
                merged.append(station)
    if end > start:
        merged.append(end)

    rows = []
    for station in merged:
        point = alignment.point_at(station)
        elevation = report_elevation(profile, station)
        angle = math.degrees(alignment.tangent_at(station)) % 360.0
        rows.append(AlignmentStationRow(station, point.x, point.y, elevation, angle, elevation))
    return tuple(rows)


def write_alignment_station_csv(path: str | Path, rows: Iterable[AlignmentStationRow]) -> None:
    """Write incremental station rows as Excel-compatible UTF-8 CSV."""
    write_report_csv(path, rows, AlignmentStationRow)
