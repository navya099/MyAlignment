"""Shared station sampling and CSV formatting for alignment reports."""
from __future__ import annotations

import csv
from dataclasses import astuple, fields
import math
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from myalignment.alignment.alignment import Alignment
    from myalignment.profile.profile import Profile


def report_stations(
    alignment: Alignment, interval: float, start_station, end_station, *, align_to_interval: bool = False,
) -> list[float]:
    if not alignment.is_valid:
        raise ValueError("The report requires a valid source alignment")
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError("Report interval must be finite and positive")
    start = alignment.start_station if start_station is None else start_station
    end = alignment.end_station if end_station is None else end_station
    if not alignment.start_station <= start <= end <= alignment.end_station:
        raise ValueError("Report station range must be within the source alignment")
    step_count = (end - start) / interval
    if not math.isfinite(step_count) or (start < end and start + interval == start):
        raise ValueError("The interval is too small for the station range")
    if align_to_interval and start < end:
        first, last = start / interval, end / interval
        if not (math.isfinite(first) and math.isfinite(last)):
            raise ValueError("The interval is too small for the station range")
        grid = (index * interval for index in range(math.floor(first) + 1, math.ceil(last)))
        return [start, *(station for station in grid if start < station < end), end]

    stations = [start + index * interval for index in range(math.ceil(step_count))]
    if stations and math.isclose(stations[-1], end, rel_tol=0, abs_tol=math.ulp(end)):
        stations.pop()
    stations.append(end)

    return stations


def report_elevation(profile: Profile | None, station: float) -> float | None:
    if profile is not None and profile.is_valid and profile.start_station <= station <= profile.end_station:
        return profile.elevation_at(station)
    return None


def write_report_csv(path, rows, row_type):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(field.name for field in fields(row_type))
        writer.writerows(astuple(row) for row in rows)
