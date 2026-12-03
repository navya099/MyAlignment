import pytest
from cadgeom import Point2d

from myalignment.alignment import Alignment
from myalignment.profile import Profile
from myalignment.surface import TinSurface


def _ground(name, width):
    return TinSurface.from_points(
        [(x, y, 100 + y) for x in (-10, 110) for y in (-width, width)], name=name,
    )


def _axis():
    return (
        Alignment.from_pi_coords([(0, 0), (50, 0), (100, 0)], start_station=100)
        .with_surface_profile(_ground("Regional survey", 40), name="Regional EG")
        .with_surface_profile(_ground("Strip survey", 2), name="Strip EG")
    )


@pytest.mark.parametrize("profile_first", [True, False])
def test_atomic_pi_edit_only_samples_surviving_dynamic_profiles(profile_first):
    original = _axis()
    replacement = Profile.from_points([(100, 80), (220, 86)], name="Strip EG")
    with original.modify() as tx:
        if profile_first:
            tx.update_profile(replacement)
        tx.update_pi_and_radius(1, point=Point2d(50, 20))
        if not profile_first:
            tx.update_profile(replacement)

    updated = tx.result
    regional, strip = updated.profiles
    assert regional.name == "Regional EG"
    assert regional.elevation_at(updated.entities[1].start_station) == pytest.approx(120)
    assert strip is replacement
    assert strip.end_station == 220
    assert [p.elevation_at(150) for p in original.profiles] == pytest.approx([100, 100])


def test_retained_dynamic_profile_outside_coverage_aborts_whole_transaction():
    original = _axis()
    transaction = original.modify()
    with pytest.raises(ValueError):
        with transaction:
            transaction.update_profile(Profile.from_points([(100, 0), (220, 3)], name="Regional EG"))
            transaction.update_pi_and_radius(1, point=Point2d(50, 20))
    with pytest.raises(RuntimeError):
        _ = transaction.result
    assert original.entities[1].start_coord == Point2d(50, 0)
    assert all(p.is_dynamic for p in original.profiles)
    assert [p.elevation_at(150) for p in original.profiles] == pytest.approx([100, 100])
