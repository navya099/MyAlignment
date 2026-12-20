"""Report the relationship between alignments at regular cross sections."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from myalignment.alignment._report import report_elevation, report_stations, write_report_csv
from myalignment.alignment.alignment_query import AlignmentQuery
from myalignment.alignment.alignment_side import AlignmentSide

if TYPE_CHECKING:
    from myalignment.alignment.alignment import Alignment
    from myalignment.profile.profile import Profile


@dataclass(frozen=True, slots=True)
class AlignmentRelationshipRow:
    source_alignment: str
    source_station: float
    source_elevation: float | None
    target_alignment: str
    target_station: float | None
    offset: float | None
    target_elevation: float | None


def alignment_relationship_report(
    source: Alignment,
    targets: Iterable[Alignment],
    interval: float,
    *,
    start_station: float | None = None,
    end_station: float | None = None,
    source_profile: Profile | None = None,
    target_profiles: Mapping[str, Profile] | None = None,
) -> tuple[AlignmentRelationshipRow, ...]:
    """Sample source raw stations and select each target's nearest normal crossing.

    Offsets are positive on the source's right. Include both range endpoints.
    Missing intersections or elevations are represented by None.
    """
    targets = tuple(targets)
    if not source.is_valid or not targets or any(not target.is_valid for target in targets):
        raise ValueError("The report requires a source and at least one valid target alignment")
    if len({target.name for target in targets}) != len(targets):
        raise ValueError("Report target names must be unique")
    stations = report_stations(source, interval, start_station, end_station)
    source_profile = source_profile or source.fg_profile or source.eg_profile
    profiles = target_profiles or {}
    if profiles.keys() - {target.name for target in targets}:
        raise ValueError("Target profile overrides must be keyed by a report target name")
    paired_targets = tuple((target, profiles.get(target.name, target.fg_profile or target.eg_profile))
                           for target in targets)
    rows = []
    for station in stations:
        point = source.point_at(station)
        azimuth = source.tangent_at(station)
        source_z = report_elevation(source_profile, station)
        for target, profile in paired_targets:
            crossing = AlignmentQuery._nearest_crossing(point, azimuth, target, AlignmentSide.BOTH)
            if crossing is None:
                rows.append(AlignmentRelationshipRow(source.name, station, source_z, target.name, None, None, None))
                continue
            left_positive, target_station = crossing
            rows.append(AlignmentRelationshipRow(
                source.name, station, source_z, target.name, target_station,
                -left_positive if left_positive else 0.0, report_elevation(profile, target_station),
            ))
    return tuple(rows)


def write_alignment_relationship_csv(path: str | Path, rows: Iterable[AlignmentRelationshipRow]) -> None:
    """Write report rows as Excel-compatible UTF-8 CSV."""
    write_report_csv(path, rows, AlignmentRelationshipRow)
