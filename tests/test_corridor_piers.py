from dataclasses import replace

import pytest

from myalignment.alignment import Alignment
from myalignment.assembly import AssemblyBuilder, Pier
from myalignment.assembly.subassemblies.basic_lane import BasicLane
from myalignment.corridor import CorridorBuilder
from myalignment.corridor.corridor_3d_renderer import Corridor3DRenderer
from myalignment.profile import Profile
from myalignment.render.corridor_3d_mesh_renderer import Corridor3DMeshRenderer
from myalignment.section.section_view_builder import SectionViewBuilder
from myalignment.surface import TinSurface


def test_piers_share_an_assembly_but_are_independent_of_sample_spacing():
    profile = Profile.from_pvis([(100, 10), (120, 10)])
    axis = Alignment.from_pi_coords([(1000, 500), (1020, 500)], start_station=100, profiles=[profile])
    builder = AssemblyBuilder().add_right(BasicLane())
    continuous = builder.build()
    assembly = builder.add_pier(Pier(2, 2, bottom_elevation=3), stations=[105, 110, 115], offset=2).build()
    assert assembly.generate_cross_section() == continuous.generate_cross_section()
    corridor = (CorridorBuilder().add_baseline_from_alignment(axis, profile)
                .add_region("A", 100, 110, assembly).add_region("B", 110, 120, assembly).build())
    piers = corridor.pier_instances(axis)
    assert [pier.station for pier in piers] == [105, 110, 115]
    assert [pier.volume for pier in piers] == [28, 28, 28]
    assert min(point.y for point in piers[0].footprint) == pytest.approx(497)
    meshes = tuple(pier.mesh() for pier in piers)
    for renderer in (Corridor3DRenderer, Corridor3DMeshRenderer):
        for interval in (2, 7):
            scene = renderer.render_mesh(corridor, axis, sample_frequency=interval)
            assert tuple(p for p in scene.primitives if p.style.layer == "C-CORRIDOR-PIERS") == meshes
    assert not any(link.code == "Pier" for link in SectionViewBuilder.build_data(corridor, axis, 107).links)
    sliced = SectionViewBuilder.build_data(corridor, axis, 105.5)
    assert len([link for link in sliced.links if link.code == "Pier"]) == 4
    assert sliced.min_elevation == pytest.approx(3)

    reversed_axis = axis.add_corridor(corridor).reversed_alignment()
    reversed_piers = reversed_axis.primary_corridor.pier_instances(reversed_axis)
    assert reversed_piers[-1].offset == -2
    assert set(reversed_piers[-1].footprint) == set(piers[0].footprint)


def test_pier_bottom_samples_tin_at_its_center():
    axis = Alignment.from_pi_coords([(0, 0), (10, 0)], profiles=[Profile.from_pvis([(0, 10), (10, 10)])])
    terrain = TinSurface.from_points([(0, -3, 2), (10, -3, 2), (10, 3, 2), (0, 3, 2)])
    pier = Pier(2, 1, top_offset=-1, bottom_surface=terrain)
    builder = CorridorBuilder().add_baseline_from_alignment(axis, axis.fg_profile)
    assembly = AssemblyBuilder().add_pier(pier, stations=[5]).build()
    corridor = builder.add_region("A", 0, 10, assembly).build()
    placed, = corridor.pier_instances(axis)
    assert (placed.top, placed.bottom, placed.volume) == (9, 2, 14)
    misplaced = replace(assembly, pier_placements=(replace(assembly.pier_placements[0], offset=4),))
    with pytest.raises(ValueError, match="outside the bottom TIN"):
        replace(corridor, regions=(replace(corridor.regions[0], assembly=misplaced),)).pier_instances(axis)
