import pytest
from cadgeom import Point2d

from myalignment.alignment import Alignment, AlignmentBuilder
from myalignment.profile import Profile, ProfileType
from myalignment.surface import TinSurface


def _terrain(shift=0, *, name="Survey", y_min=-30, y_max=70):
    return TinSurface.from_points([
        (x, y, x + 2 * y + shift) for x in (-20, 70) for y in (y_min, y_max)
    ], name=name)


def test_builder_resamples_explicit_dynamic_profile_on_its_own_alignment():
    axis = Alignment.from_pi_coords([(0, 0), (20, 0)])
    original = Profile.from_surface(axis, _terrain(), dynamic=True, offset=2)
    moved = AlignmentBuilder().with_pi_coords([(0, 5), (20, 5)]).with_profile(original).build()
    assert moved.eg_profile.is_dynamic
    assert moved.eg_profile.elevation_at(10) == pytest.approx(16)
    assert original.elevation_at(10) == pytest.approx(6)
    assert not original.with_entities(original.entities).is_dynamic
    assert not original.reversed().is_dynamic


def test_distinct_surfaces_with_same_name_require_replacing_the_shared_source():
    ground = _terrain()
    axis = Alignment.from_pi_coords([(0, 0), (20, 0)]).with_surface_profile(ground)
    with pytest.raises(ValueError, match="Multiple TIN objects"):
        axis.with_surface_profile(_terrain(3), name="Right", offset=2)
    with pytest.raises(ValueError, match="No dynamic profile"):
        axis.with_updated_surface(_terrain(name="Unrelated"))
    revised = _terrain(3)
    axis = axis.with_updated_surface(revised).with_surface_profile(revised, name="Right", offset=2)
    assert [profile.elevation_at(10) for profile in axis.profiles] == pytest.approx([13, 9])


def test_replacing_one_surface_updates_all_its_egs_and_retains_other_profiles():
    ground = _terrain()
    fg = Profile.from_pvis([(100, 15), (120, 18)], name="Design")
    axis = Alignment.from_pi_coords([(0, 0), (20, 0)], start_station=100, profiles=[fg])
    snapshot = Profile.from_surface(axis, ground, name="Snapshot")
    with axis.modify() as tx:
        tx.update_profile(snapshot)
    original = (tx.result.with_surface_profile(ground, name="Centre")
                .with_surface_profile(ground, name="Right", start_station=104, end_station=117, offset=2)
                .with_surface_profile(_terrain(10, name="Old survey"), name="Historical"))

    updated = original.with_updated_surface(_terrain(7))
    profiles = {p.name: p for p in updated.profiles}
    assert profiles.keys() == {"Centre", "Right", "Historical", "Design", "Snapshot"}
    assert profiles["Centre"].profile_type is ProfileType.EG
    assert profiles["Centre"].elevation_at(110) == pytest.approx(17)
    assert profiles["Right"].elevation_at(110) == pytest.approx(13)
    assert (profiles["Right"].start_station, profiles["Right"].end_station) == (104, 117)
    assert profiles["Historical"].elevation_at(110) == pytest.approx(20)
    assert profiles["Snapshot"] is snapshot and updated.fg_profile is fg
    assert next(p for p in original.profiles if p.name == "Right").elevation_at(110) == pytest.approx(6)


def test_reversal_maps_one_open_bound_and_preserves_physical_side_on_surface_update():
    axis = Alignment.from_pi_coords([(0, 0), (20, 0)], start_station=100)
    original = axis.with_surface_profile(_terrain(), end_station=112, offset=3)
    reversed_axis = original.reversed_alignment().with_updated_surface(_terrain(10))
    ground = reversed_axis.eg_profile
    assert (ground.start_station, ground.end_station) == (108, 120)
    assert ground.elevation_at(108) == pytest.approx(16)
    assert ground.elevation_at(120) == pytest.approx(4)
    restored = reversed_axis.reversed_alignment().eg_profile
    assert (restored.start_station, restored.end_station) == (100, 112)
    assert restored.elevation_at(112) == pytest.approx(16)


def test_rebinding_one_named_eg_replaces_its_source_and_sampling_options():
    first = _terrain()
    other = _terrain(20, name="Resurvey")
    axis = (Alignment.from_pi_coords([(0, 0), (20, 0)])
            .with_surface_profile(first, name="Centre")
            .with_surface_profile(first, name="Shoulder", offset=3))
    rebound = axis.with_surface_profile(other, name="Shoulder", offset=-2, start_station=3)
    refreshed = rebound.with_updated_surface(_terrain(6))
    assert [p.name for p in refreshed.profiles] == ["Centre", "Shoulder"]
    center, shoulder = refreshed.profiles
    assert center.elevation_at(10) == pytest.approx(16)
    assert shoulder.start_station == 3 and shoulder.elevation_at(10) == pytest.approx(34)
    assert axis.profiles[1].elevation_at(10) == pytest.approx(4)


def test_pi_edit_resamples_at_new_xy_and_relocates_end_and_partial_limits():
    axis = Alignment.from_pi_coords([(0, 0), (10, 0), (20, 10)], start_station=100)
    terrain = _terrain()
    original = (axis.with_surface_profile(terrain)
                .with_surface_profile(terrain, name="Partial", end_station=105))
    with original.modify() as tx:
        tx.update_pi_and_radius(1, point=Point2d(10, 7.5))

    axis = tx.result
    assert axis.eg_profile.end_station == pytest.approx(axis.end_station)
    assert axis.eg_profile.elevation_at(112.5) == pytest.approx(25)
    partial = next(p for p in axis.profiles if p.name == "Partial")
    assert partial.end_station == pytest.approx(106.25)
    assert partial.elevation_at(partial.end_station) == pytest.approx(12.5)
    assert original.eg_profile.elevation_at(110) == pytest.approx(10)


def test_offset_alignment_resamples_on_moved_curve_using_original_sampling_interval():
    terrain = _terrain()
    axis = Alignment.from_pi_coords([(0, 0), (35, 0), (35, 35)], radii=[None, 15, None])
    updated = axis.with_surface_profile(terrain, interval=0.5, offset=2).offset_alignment(3)
    ground = updated.eg_profile
    assert ground.end_station == pytest.approx(updated.end_station)
    arc = updated.entities[1]
    station = arc.start_station + arc.length * 0.4
    xy = updated.point_at(station, 2)
    assert ground.elevation_at(station) == pytest.approx(xy.x + 2 * xy.y, abs=0.01)


def test_partial_coverage_during_source_replacement_leaves_all_originals_intact():
    terrain = _terrain()
    axis = (Alignment.from_pi_coords([(0, 0), (20, 0)])
            .with_surface_profile(terrain)
            .with_surface_profile(terrain, name="Right", offset=5))
    with pytest.raises(ValueError):
        axis.with_updated_surface(_terrain(7, y_min=-1))
    assert [p.elevation_at(10) for p in axis.profiles] == pytest.approx([10, 0])
    repaired = axis.with_updated_surface(_terrain(7))
    assert [p.elevation_at(10) for p in repaired.profiles] == pytest.approx([17, 7])


def test_uncovered_pi_edit_leaves_no_partial_transaction_result():
    axis = Alignment.from_pi_coords([(0, 0), (10, 0), (20, 1)])
    axis = axis.with_surface_profile(_terrain(y_min=-2, y_max=2))
    tx = axis.modify()
    with pytest.raises(ValueError):
        with tx:
            tx.update_pi_and_radius(1, point=Point2d(10, 10))
    with pytest.raises(RuntimeError):
        _ = tx.result
    assert axis.eg_profile.elevation_at(10) == pytest.approx(10)
