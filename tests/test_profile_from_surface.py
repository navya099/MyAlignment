from dataclasses import replace

import pytest

from myalignment.alignment import Alignment
from myalignment.profile import Profile, ProfileType
from myalignment.surface import TinSurface
from myalignment.surface.boundary import Boundary
from myalignment.surface.boundary_type import BoundaryType
from myalignment.surface.breakline import Breakline
from myalignment.surface.breakline_set import BreaklineSet
from myalignment.surface.breakline_type import BreaklineType


def _sloping_plane():
    return TinSurface.from_points([
        (x, y, x + 2 * y) for x in (-20, 100) for y in (-20, 100)
    ])


def test_ridge_is_preserved_between_samples_and_on_raw_stations():
    surface = TinSurface.from_points([
        (x, y, z) for x, z in [(0, 0), (3, 12), (10, 0)] for y in (0, 10)
    ])
    axis = Alignment.from_pi_coords([(0, 5), (10, 5)], start_station=100).add_station_equation(103, 500)
    ground = Profile.from_surface(axis, surface, name="Survey", start_station=101, end_station=109, interval=50)

    assert ground.name == "Survey" and ground.profile_type is ProfileType.EG
    assert (ground.start_station, ground.end_station) == (101, 109)
    assert ground.elevation_at(102) == pytest.approx(8)
    assert ground.elevation_at(103) == pytest.approx(12)
    assert ground.elevation_at(106.5) == pytest.approx(6)


@pytest.mark.parametrize("offset", [-2, 2])
def test_offset_has_the_alignment_sign_and_uses_raw_station_range(offset):
    axis = Alignment.from_pi_coords([(0, 5), (10, 5)], start_station=100)
    ground = Profile.from_surface(axis, _sloping_plane(), start_station=101, end_station=108, offset=offset)
    assert (ground.start_station, ground.end_station) == (101, 108)
    assert ground.elevation_at(103) == pytest.approx(3 + 2 * (5 - offset))


def test_offset_across_sharp_pi_rejects_jump_but_each_side_can_be_extracted():
    surface = _sloping_plane()
    axis = Alignment.from_pi_coords([(0, 0), (10, 0), (10, 10)])
    with pytest.raises(ValueError):
        Profile.from_surface(axis, surface, offset=2)
    before = Profile.from_surface(axis, surface, end_station=10, offset=2)
    after = Profile.from_surface(axis, surface, start_station=10, offset=2)
    assert before.elevation_at(10) == pytest.approx(6)
    assert after.elevation_at(10) == pytest.approx(12)
    assert Profile.from_surface(axis, surface).elevation_at(10) == pytest.approx(10)


def test_hidden_strip_between_samples_cannot_be_interpolated_over():
    surface = _sloping_plane().with_boundary(
        Boundary.rectangle(3, 3, 3.2, 7, boundary_type=BoundaryType.HIDE)
    )
    axis = Alignment.from_pi_coords([(0, 5), (10, 5)])
    with pytest.raises(ValueError):
        Profile.from_surface(axis, surface, interval=100)
    assert Profile.from_surface(axis, surface, end_station=2).elevation_at(1) == pytest.approx(11)


def test_outside_mesh_or_empty_surface_rejects_extrapolation():
    axis = Alignment.from_pi_coords([(-21, 5), (10, 5)])
    with pytest.raises(ValueError):
        Profile.from_surface(axis, _sloping_plane())
    with pytest.raises(ValueError):
        Profile.from_surface(axis, TinSurface())


def test_vertical_wall_cannot_be_smoothed_into_a_grade():
    wall = Breakline.from_coords([(0, 5, 100), (10, 5, 100)], breakline_type=BreaklineType.WALL)
    surface = TinSurface.from_points(
        [(x, y, 90 if y == 0 else 100) for x in (0, 10) for y in (0, 10)],
        breaklines=BreaklineSet((replace(wall, right_elevations=(90, 90)),)),
    )
    crossing = Alignment.from_pi_coords([(4, 1), (4, 9)])
    with pytest.raises(ValueError):
        Profile.from_surface(crossing, surface, interval=100)


def test_curved_offset_is_sampled_on_axis_station_and_detects_narrow_hidden_area():
    axis = Alignment.from_pi_coords([(0, 0), (50, 0), (50, 50)], radii=[None, 20, None])
    surface = _sloping_plane()
    arc = axis.entities[1]
    profile = Profile.from_surface(axis, surface, offset=2, interval=2)
    for fraction in (0.1, 0.34, 0.7, 0.98):
        sta = arc.start_station + arc.length * fraction
        xy = axis.point_at(sta, 2)
        assert profile.elevation_at(sta) == pytest.approx(xy.x + 2 * xy.y, abs=0.1)

    xy = axis.point_at(arc.start_station + arc.length / 3, 2)
    hidden = surface.with_boundary(
        Boundary.rectangle(xy.x - 0.05, xy.y - 0.05, xy.x + 0.05, xy.y + 0.05, boundary_type=BoundaryType.HIDE)
    )
    with pytest.raises(ValueError):
        Profile.from_surface(axis, hidden, offset=2, interval=100)


@pytest.mark.parametrize("kwargs", [
    {"interval": 0}, {"interval": float("nan")}, {"offset": float("inf")},
    {"start_station": 5, "end_station": 4}, {"end_station": 11}, {"start_station": -1},
])
def test_rejects_invalid_sampling_parameters(kwargs):
    axis = Alignment.from_pi_coords([(0, 0), (10, 0)])
    with pytest.raises(ValueError):
        Profile.from_surface(axis, _sloping_plane(), **kwargs)


def test_survey_coordinate_roundoff_on_a_visible_tin_edge():
    a = (153588.20043066892, 136568.89169125856, 2)
    b = (105799.89247747068, 150743.57331894204, 6)
    c = (110799.89247747068, 147743.57331894204, 32)
    axis = Alignment.from_pi_coords([a[:2], b[:2]])
    ground = Profile.from_surface(axis, TinSurface.from_points([a, b, c]))
    assert ground.elevation_at(axis.end_station / 2) == pytest.approx(4)


def test_entrance_and_exit_spirals_use_base_stations_on_an_offset_profile():
    axis = Alignment.from_pi_coords(
        [(0, 0), (50, 0), (50, 50)], radii=[None, 20, None], start_station=400,
        entry_lengths=[0, 8, 0], exit_lengths=[0, 12, 0],
    )
    ground = Profile.from_surface(axis, _sloping_plane(), offset=2, interval=2)
    for spiral in (axis.entities[1], axis.entities[3]):
        for fraction in (0, 0.47, 1):
            sta = spiral.start_station + spiral.length * fraction
            xy = spiral.point_at(sta, 2)
            assert ground.elevation_at(sta) == pytest.approx(xy.x + 2 * xy.y, abs=0.1)
