import math

from cadgeom import Point2d
import pytest

from myalignment.alignment import Alignment, AlignmentBuilder
from myalignment.enum.spiraltype import SpiralType


# tacoma-nr curve.py, X1 = 6 * 27000 / 1000, R = 600, deflection = 45°.
_LENGTH = 162.295245


@pytest.mark.parametrize("sign", [1, -1])
def test_legacy_cubic_matches_tacoma_control_points(sign):
    axis = (AlignmentBuilder().with_pi_coords([(0, 0), (1000, 0), (2000, sign * 1000)])
            .with_radii([None, 600, None])
            .with_spiral_lengths(entry=[0, _LENGTH, 0], spiral_type=SpiralType.KoreanCubicLegacy)
            .build())
    entry, arc, exit_ = axis.entities[1:4]
    assert [entry.start_station, entry.end_station, arc.end_station, exit_.end_station] == pytest.approx(
        [668.9582910838901, 831.2535360838901, 1141.465960579454, 1303.761205579454], abs=1e-9, rel=0,
    )
    for point, (x, y) in zip(
        (entry.start_coord, entry.end_coord, arc.end_coord, exit_.end_coord),
        ((668.9582910838901, 0), (830.9582910838901, 7.29),
         (1114.3757302430938, 124.6853471127938), (1234.0818372301644, 234.08183723016444)),
        strict=True,
    ):
        assert (point.x, point.y) == pytest.approx((x, sign * y), abs=1e-9, rel=0)
    assert entry.end_azimuth == pytest.approx(sign * math.atan(162 / 1200))
    assert math.remainder(arc.end_azimuth - exit_.start_azimuth, math.tau) == pytest.approx(0, abs=1e-12)

    for fraction, legacy_x, legacy_y in (
        (0.25, 40.57352134551192, 0.11452771315674053),
        (0.50, 81.1383455563813, 0.9159271418568393),
        (0.75, 121.65098695939535, 3.0869485762947986),
    ):
        station = entry.start_station + fraction * entry.length
        point = axis.point_at(station)
        # Endpoint normalization removes the jump in the fifth-order series.
        assert point.distance_to(Point2d(entry.start_coord.x + legacy_x, sign * legacy_y)) < 0.002
        projected = axis.project(axis.point_at(station, 2))
        assert projected.station == pytest.approx(station, abs=1e-6, rel=0)
        assert projected.offset == pytest.approx(2, abs=1e-6, rel=0)

    mapped = axis.offset_alignment(2)
    assert mapped.entities[1].end_coord.distance_to(entry.point_at(entry.end_station, 2)) < 1e-7
    reverse = axis.reversed_alignment()
    assert reverse.point_at(axis.end_station - entry.end_station).distance_to(entry.end_coord) < 1e-7


def test_invalid_legacy_station_series_is_rejected():
    with pytest.raises(ValueError, match="KoreanCubicLegacy"):
        Alignment.from_pi_coords(
            [(0, 0), (1000, 0), (1000, 1000)], radii=[None, 100, None],
            entry_lengths=[0, 300, 0], spiral_type=SpiralType.KoreanCubicLegacy,
        )
