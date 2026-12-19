import csv
import math

import pytest

from myalignment.alignment import Alignment, alignment_relationship_report, write_alignment_relationship_csv
from myalignment.profile import Profile


def test_reports_normal_crossing_stations_offsets_and_elevations(tmp_path):
    source = Alignment.from_pi_coords(
        [(0, 0), (100, 0)], name="본선", start_station=1000,
        profiles=(Profile.from_pvis([(1000, 100), (1100, 110)]),),
    )
    right = Alignment.from_pi_coords(
        [(10, -10), (90, -50)], name="부본선", start_station=200,
        profiles=(Profile.from_pvis([(200, 80), (290, 89)]),),
    )
    left = Alignment.from_pi_coords([(0, 5), (100, 5)], name="유치선")

    rows = alignment_relationship_report(source, [right, left], 50, end_station=1080)
    assert [row.source_station for row in rows] == [1000, 1000, 1050, 1050, 1080, 1080]
    assert rows[0].target_station is None and rows[0].offset is None
    assert rows[1].offset == pytest.approx(-5)
    assert rows[1].target_elevation is None
    target_station = 200 + math.hypot(40, 20)
    row = rows[2]
    assert (row.target_station, row.offset, row.source_elevation, row.target_elevation) == pytest.approx(
        (target_station, 30, 105, 80 + (target_station - 200) / 10)
    )

    output = tmp_path / "관계.csv"
    write_alignment_relationship_csv(output, rows)
    with output.open(encoding="utf-8-sig", newline="") as stream:
        saved = list(csv.DictReader(stream))
    assert saved[0]["source_alignment"] == "본선"
    assert saved[0]["target_station"] == ""
    assert float(saved[2]["target_elevation"]) == pytest.approx(row.target_elevation)
