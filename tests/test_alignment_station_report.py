import csv

import pytest

from myalignment.alignment import Alignment, alignment_station_report, write_alignment_station_csv
from myalignment.profile import Profile


def test_station_report_writes_coordinates_tangent_and_profile_elevation(tmp_path):
    axis = Alignment.from_pi_coords(
        [(10, 30), (10, 85)], start_station=100,
        profiles=(Profile.from_pvis([(100, 80), (145, 89)]),),
    )
    rows = alignment_station_report(axis, interval=20)
    assert [row.station for row in rows] == [100, 120, 140, 155]
    assert (rows[1].x, rows[1].y, rows[1].z, rows[1].tangent_angle_deg, rows[1].elevation) == pytest.approx(
        (10, 50, 84, 90, 84)
    )
    assert rows[-1].z is None and rows[-1].elevation is None

    output = tmp_path / "증분측점.csv"
    write_alignment_station_csv(output, rows)
    with output.open(encoding="utf-8-sig", newline="") as stream:
        saved = list(csv.reader(stream))
    assert saved[0] == ["station", "x", "y", "z", "tangent_angle_deg", "elevation"]
    assert saved[-1][3:] == ["", "90.0", ""]


def test_station_report_optionally_includes_plan_and_profile_geometry_points():
    from myalignment.enitity.arc_entity import ArcEntity
    from myalignment.enitity.spiral_entity import SpiralEntity

    axis = Alignment.from_pi_coords(
        [(0, 0), (100, 0), (120, 100)], radii=[None, 35, None], entry_lengths=[0, 12, 0],
        profiles=(Profile.from_pvis([(0, 100), (60, 106, 20), (150, 103)]),),
    )
    options = {"start_station": 40, "end_station": 120}
    base = alignment_station_report(axis, 20, **options)
    vertical = alignment_station_report(axis, 20, include_vertical_geometry_points=True, **options)
    assert {row.station for row in vertical} - {row.station for row in base} == {50, 70}
    pvi, = [row for row in vertical if row.station == 60]
    assert pvi.elevation == pytest.approx(axis.fg_profile.elevation_at(60))
    assert pvi.elevation != pytest.approx(106)
    combined = alignment_station_report(
        axis, 20, include_horizontal_curve_points=True, include_vertical_geometry_points=True, **options,
    )
    curve_stations = {
        station for entity in axis.entities if isinstance(entity, (ArcEntity, SpiralEntity))
        for station in (entity.start_station, entity.end_station) if 40 <= station <= 120
    }
    stations = [row.station for row in combined]
    assert stations == sorted({row.station for row in vertical} | curve_stations)


@pytest.mark.parametrize(("start", "end", "expected"), [
    (234, 300, [234, 240, 260, 280, 300]),
    (240, 294, [240, 260, 280, 294]),
    (-34, 14, [-34, -20, 0, 14]),
    (234, 234, [234]),
])
def test_aligns_report_to_multiples_of_interval(start, end, expected):
    axis = Alignment.from_pi_coords([(0, 0), (100, 0)], start_station=start)
    rows = alignment_station_report(axis, 20, end_station=end, align_to_interval=True)
    assert [row.station for row in rows] == expected
