import pytest

from myalignment.alignment import Alignment, SidingAlignment
from myalignment.profile import Profile


def test_siding_follows_updated_design_profile_across_all_station_intervals():
    design = Profile.from_pvis([(0, 100), (50, 110, 20), (100, 110)], name="FG")
    main = Alignment.from_pi_coords([(0, 0), (100, 0)], profiles=(design,))
    siding = Alignment.from_pi_coords([(0, 5), (60, 5)], start_station=1000)
    link = SidingAlignment(siding, lambda: main, ((1000, 10), (1020, 40), (1060, 90)))
    snapshot = link.alignment
    for child_station, parent_station in ((1000, 10), (1010, 25), (1020, 40), (1040, 65), (1060, 90)):
        assert snapshot.fg_profile.elevation_at(child_station) == pytest.approx(design.elevation_at(parent_station))
    assert snapshot.fg_profile.grade_at(1010) == pytest.approx(0.3)

    replacement = Profile.from_pvis([(0, 105), (50, 115, 20), (100, 115)], name="FG")
    with main.modify() as edit:
        edit.update_profile(replacement)
    main = edit.result
    assert link.alignment.fg_profile.elevation_at(1030) == pytest.approx(snapshot.fg_profile.elevation_at(1030) + 5)


def test_siding_rejects_partial_or_uncovered_station_ranges():
    parent = Alignment.from_pi_coords([(0, 0), (100, 0)])
    siding = Alignment.from_pi_coords([(0, 5), (60, 5)])
    with pytest.raises(ValueError, match="entire siding"):
        SidingAlignment(siding, lambda: parent, ((0, 10), (59, 90)))

    design = Profile.from_pvis([(10, 100), (90, 101)])
    with parent.modify() as edit:
        edit.update_profile(design)
    linked = SidingAlignment(siding, lambda: edit.result, ((0, 0), (60, 60)))
    with pytest.raises(ValueError, match="must cover"):
        _ = linked.alignment
