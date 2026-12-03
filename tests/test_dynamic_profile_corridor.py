import pytest

from myalignment.alignment import Alignment
from myalignment.assembly import AssemblyBuilder
from myalignment.assembly.subassemblies.basic_lane import BasicLane
from myalignment.corridor import CorridorBuilder, CorridorSurfaceSpec
from myalignment.profile import Profile
from myalignment.profile.view_style import ProfileViewStyle
from myalignment.render.profile_renderer import ProfileRenderer
from myalignment.render.profile_view_renderer import ProfileViewRenderer
from myalignment.section.section_view_builder import SectionViewBuilder
from myalignment.surface import TinSurface


def _terrain(elevation):
    return TinSurface.from_points(
        [(x, y, elevation) for x in (0, 10) for y in (-5, 5)], name="Survey"
    )


def _corridor(axis, profile):
    lane = AssemblyBuilder().add_right(BasicLane(width=3, slope=0)).build()
    corridor = (CorridorBuilder(profile.name).add_baseline_from_alignment(axis, profile)
                .add_region("Paving", 0, 10, lane).build())
    alignments = {axis.name: axis}
    surface = corridor.build_surface(CorridorSurfaceSpec(), alignments=alignments)
    return corridor.with_surface(surface).extract_feature_lines(alignments=alignments)


def test_revised_terrain_updates_profile_view_section_and_dependent_corridor_products():
    design = Profile.from_pvis([(0, 25), (10, 25)], name="Design")
    axis = Alignment.from_pi_coords([(0, 0), (10, 0)], profiles=[design])
    axis = axis.with_surface_profile(_terrain(10), name="Ground")
    ground_road = _corridor(axis, axis.eg_profile)
    design_road = _corridor(axis, design)
    axis = axis.add_corridor(ground_road).add_corridor(design_road)

    revised = axis.with_updated_surface(_terrain(20))
    ground = revised.corridor_by_name("Ground")
    assert not ground.surfaces and not ground.feature_lines
    assert revised.corridor_by_name("Design") is design_road
    assert axis.eg_profile.elevation_at(5) == 10
    assert len(ground_road.surfaces) == 1
    assert ground_road.feature_lines.get("Right_LaneEdge").point_at_station(5).z == 10

    alignments = {revised.name: revised}
    surface = ground.build_surface(CorridorSurfaceSpec(), alignments=alignments)
    line = ground.extract_feature_lines(alignments=alignments).feature_lines.get("Right_LaneEdge")
    assert surface.elevation_at(5, -1) == pytest.approx(20)
    assert line.point_at_station(5).z == pytest.approx(20)
    assert SectionViewBuilder.build_data(ground, revised, 5).max_elevation == pytest.approx(20)

    style = ProfileViewStyle(vertical_exaggeration=1)
    view = ProfileViewRenderer.render(revised.profiles, revised.name, style)
    ground_line, = (p for p in view.primitives if p.style.layer == ProfileRenderer.EG_LAYER)
    assert all(p.y == pytest.approx(20) for p in ground_line.points)
