import math
from enum import Enum

import pytest

from myalignment.alignment import AlignmentBuilder
from myalignment.assembly import AssemblyBuilder
from myalignment.assembly.codes import LinkCode, PointCode
from myalignment.assembly.conditional.builder import ConditionalSubassemblyBuilder
from myalignment.assembly.conditional.condition import Condition
from myalignment.assembly.conditional.condition_type import ConditionType
from myalignment.assembly.custom import CustomSubassemblyBuilder
from myalignment.assembly.subassemblies.basic_lane import BasicLane
from myalignment.assembly.subassemblies.side_slope import SideSlope
from myalignment.corridor import CorridorBuilder, CorridorSurfaceSpec
from myalignment.corridor.link_surface_manager import LinkSurfaceManager
from myalignment.corridor.link_surface_quantity import LinkSurfaceQuantity
from myalignment.corridor.link_surface_spec import LinkSurfaceSpec
from myalignment.corridor.multi_link_surface_builder import MultiLinkSurfaceBuilder
from myalignment.corridor.surface_code import CorridorSurfaceCode
from myalignment.corridor.surface_extraction_mode import SurfaceExtractionMode as Mode
from myalignment.export.dxf_writer import DxfWriter
from myalignment.profile import ProfileBuilder
from myalignment.render.link_surface_renderer import LinkSurfaceRenderer
from myalignment.render.scene import Scene
from myalignment.surface.tin_surface import TinSurface


@pytest.fixture
def road():
    axis = (
        AlignmentBuilder("Axis").with_pi_coords([(100, 200), (100, 230)])
        .with_start_station(1000).build()
    )
    grade = ProfileBuilder("Grade").add_tangent(1000, 1030, 10, 13).build()
    assembly = (
        AssemblyBuilder()
        .add_both(lambda side: BasicLane(width=3, slope=0, side=side))
        .add_both(lambda side: SideSlope(slope_ratio=2, height=1, side=side))
        .build()
    )
    corridor = (
        CorridorBuilder("Road").add_baseline("Axis", "Axis", "Grade", 1000, 1030)
        .add_region("First", 1000, 1008, assembly, frequency=4)
        .add_region("Second", 1020, 1028, assembly, frequency=4).build()
    )
    return corridor, {"alignments": {axis.name: axis}, "profiles": {grade.name: grade}}


@pytest.mark.parametrize("use_boundary", [True, False])
def test_same_code_disjoint_slopes_and_station_gaps(road, use_boundary):
    corridor, sources = road
    spec = LinkSurfaceSpec("Slopes", link_code=LinkCode.SLOPE, use_boundary=use_boundary)
    result = MultiLinkSurfaceBuilder.build_from_spec(corridor, spec, **sources)
    surface = result.surface
    assert surface.area_2d == pytest.approx(64)
    assert result.triangle_count == 16
    assert result.point_count == 24
    assert len(surface.boundaries) == (4 if use_boundary else 0)
    assert surface.elevation_at(104, 204) == pytest.approx(9.9)
    assert surface.triangle_at(100, 204) is None
    assert surface.triangle_at(104, 215) is None
    assert surface.triangle_at(104, 224) is not None


@pytest.mark.parametrize("use_boundary", [True, False])
@pytest.mark.parametrize("selection", [
    {"code": CorridorSurfaceCode.SLOPE},
    {"code": CorridorSurfaceCode.CUSTOM, "link_code": LinkCode.SLOPE},
])
def test_corridor_design_surface_uses_only_actual_link_footprints(road, use_boundary, selection):
    corridor, sources = road
    spec = CorridorSurfaceSpec(**selection, use_boundary=use_boundary, sample_frequency=None)
    surface = corridor.build_surface(spec, **sources)
    assert surface.area_2d == pytest.approx(64)
    assert surface.triangle_at(100, 204) is None   # 차로 사이
    assert surface.triangle_at(104, 215) is None   # 영역 사이
    assert surface.elevation_at(104, 204) == pytest.approx(9.9)

    # 두 사면의 폭은 각각 2 m이며, 원지반과 사면의 평균 표고 차는 1.5 m다.
    ground = TinSurface.from_points([
        (90, 200, 11), (110, 200, 11), (90, 230, 14), (110, 230, 14),
    ])
    assert ground.volume_between(surface) == pytest.approx((96, 0))


def test_point_selection_takes_precedence_over_link_code(road):
    corridor, sources = road
    surface = corridor.build_surface(CorridorSurfaceSpec(
        code=CorridorSurfaceCode.CUSTOM, link_code=LinkCode.SLOPE, point_code=PointCode.CATCH_POINT,
    ), **sources)
    assert surface.area_2d == pytest.approx(160)


def test_custom_link_missing_at_a_station_splits_the_tin_within_a_single_region():
    class SurveyCode(Enum):
        BENCH = "Bench"

    bench = (CustomSubassemblyBuilder().add_point(PointCode.EDGE)
             .add_point(PointCode.EDGE, "3").add_link(0, 1, SurveyCode.BENCH).build())
    middle = Condition(ConditionType.CUSTOM, 10, "==", "station")
    part = ConditionalSubassemblyBuilder().add_branch(middle, BasicLane()).else_(bench).build()
    axis = AlignmentBuilder("Axis").with_pi_coords([(0, 0), (20, 0)]).build()
    corridor = (CorridorBuilder().add_baseline_from_alignment(axis)
                .add_region("Road", 0, 20, AssemblyBuilder().add_right(part).build()).build())
    surface = corridor.build_surface(
        CorridorSurfaceSpec(code=CorridorSurfaceCode.CUSTOM, link_code=SurveyCode.BENCH),
        alignments={axis.name: axis},
    )
    assert surface.area_2d == pytest.approx(30)
    assert surface.triangle_at(10, -1) is None


def test_all_links_skip_vertical_faces_and_preserve_independent_levels(road):
    corridor, sources = road
    manager = LinkSurfaceManager.from_corridor(corridor, **sources)
    assert set(manager.surfaces_by_code()) == {
        LinkCode.LANE, LinkCode.PAVEMENT_TOP, LinkCode.PAVEMENT_BOTTOM, LinkCode.SLOPE,
    }
    top = manager.get_by_link_code(LinkCode.PAVEMENT_TOP).surface
    bottom = manager.get_by_link_code(LinkCode.PAVEMENT_BOTTOM).surface
    assert top.elevation_at(102, 204) - bottom.elevation_at(102, 204) == pytest.approx(0.1)
    assert top.area_2d == pytest.approx(96)
    assert manager.get(top.name).surface is top
    quantity = LinkSurfaceQuantity.from_manager(manager)
    slope = quantity.get_by_code(LinkCode.SLOPE)
    assert slope.area_2d == pytest.approx(64)
    assert slope.area_3d > slope.area_2d
    assert quantity.to_dict()["Slope"]["area_3d"] == slope.area_3d
    assert quantity.total_area_2d == pytest.approx(manager.total_area)


def test_grouped_specs_deduplicate_and_correct_coincident_overhangs(road):
    corridor, sources = road
    top_codes = (LinkCode.LANE, LinkCode.PAVEMENT_TOP, LinkCode.SLOPE)
    spec = LinkSurfaceSpec("Finish", Mode.MULTI_LINK, top_codes)
    finished = MultiLinkSurfaceBuilder.build_from_spec(corridor, spec, **sources).surface
    assert finished.area_2d == pytest.approx(160)

    stacked = (LinkCode.PAVEMENT_BOTTOM, LinkCode.PAVEMENT_TOP)
    with pytest.raises(ValueError, match="Conflicting elevations"):
        MultiLinkSurfaceBuilder.build_from_spec(corridor, LinkSurfaceSpec("Layers", Mode.MULTI_LINK, stacked), **sources)
    upper = MultiLinkSurfaceBuilder.build_from_spec(
        corridor, LinkSurfaceSpec("Upper", Mode.MULTI_LINK, stacked, overhang_correction=True), **sources,
    ).surface
    assert upper.area_2d == pytest.approx(96)
    assert upper.elevation_at(102, 204) == pytest.approx(10.4)


def test_selected_all_and_point_based_specs_and_dxf(road, tmp_path):
    corridor, sources = road
    all_spec = LinkSurfaceSpec(
        "Pavement", Mode.ALL_LINKS, (LinkCode.PAVEMENT_TOP, LinkCode.PAVEMENT_BOTTOM), color=2,
    )
    point_spec = LinkSurfaceSpec("Edges", Mode.POINT_BASED, point_code=PointCode.CATCH_POINT)
    manager = LinkSurfaceManager.from_corridor(corridor, specs=[all_spec, point_spec], **sources)
    assert len(manager) == 3
    assert manager.get("Edges").surface.area_2d == pytest.approx(160)
    scene = LinkSurfaceRenderer.render(Scene(), manager, show_triangles=False)
    assert any(layer.name == "C-CORRIDOR-SURFACE-PAVEMENT_TOP" and layer.color == 2 for layer in scene.layers)
    out = tmp_path / "link-surfaces.dxf"
    DxfWriter(scene).write(out)
    text = out.read_text(encoding="cp949")
    assert "Pavement_Pavement_Top" in text and "C-CORRIDOR-SURFACE-EDGES" in text


def test_data_errors_are_not_skipped(road):
    corridor, sources = road
    with pytest.raises(ValueError, match="Missing profile"):
        LinkSurfaceManager.from_corridor(corridor, alignments=sources["alignments"])
    with pytest.raises(ValueError, match="do not form a TIN"):
        LinkSurfaceManager.from_corridor(
            corridor, specs=[LinkSurfaceSpec("Vertical", link_code=LinkCode.PAVEMENT_SIDE)], **sources,
        )


def test_link_sample_frequency_defaults_to_region_and_can_be_overridden(road):
    corridor, sources = road
    spec = LinkSurfaceSpec("Flat", link_code=LinkCode.PAVEMENT_TOP, sample_frequency=2.5)
    surface = MultiLinkSurfaceBuilder.build_from_spec(corridor, spec, **sources).surface
    assert any(math.isclose(point.y, 202.5) for point in surface.points)
    assert surface.area_2d == pytest.approx(96)


def test_partial_projected_overlap_is_rejected_even_with_overhang_correction():
    axes = {
        name: AlignmentBuilder(name).with_pi_coords([(0, y), (10, y)]).build()
        for name, y in (("South", 0), ("North", 1))
    }
    assembly = AssemblyBuilder().add_right(BasicLane(width=3, slope=0)).build()
    builder = CorridorBuilder()
    for axis in axes.values():
        builder.add_baseline_from_alignment(axis)
        builder.add_region(axis.name, 0, 10, assembly, baseline_name=axis.name)
    spec = LinkSurfaceSpec("Top", link_code=LinkCode.LANE, overhang_correction=True)
    with pytest.raises(ValueError, match="projected link triangles overlap"):
        MultiLinkSurfaceBuilder.build_from_spec(builder.build(), spec, alignments=axes)
