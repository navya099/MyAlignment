from itertools import pairwise
import math
import xml.etree.ElementTree as ET

import pytest

from myalignment.alignment import Alignment
from myalignment.alignment.station_equation_type import StationEquationType
from myalignment.assembly import AssemblyBuilder
from myalignment.assembly.subassemblies.basic_lane import BasicLane
from myalignment.corridor import CorridorBuilder
from myalignment.enitity.spiral_entity import SpiralEntity
from myalignment.profile import Profile, ProfileType
from myalignment.section.section_view_builder import SectionViewBuilder


NS = "http://www.landxml.org/schema/LandXML-1.2"
TAGS = {"": NS}


def _document(path, alignments, units='<Metric linearUnit="meter"/>'):
    path.write_text(
        f'<LandXML xmlns="{NS}" version="1.2"><Units>{units}</Units>'
        f'<Alignments>{alignments}</Alignments></LandXML>', encoding="utf-8",
    )
    return path


@pytest.mark.parametrize("last_elevation", [105, 106])
def test_profsurf_repeated_end_point_and_corridor_baseline(tmp_path, last_elevation):
    path = _document(tmp_path / "terrain-profile.xml", f"""
    <Alignment name="Road" length="20" staStart="100">
      <CoordGeom><Line><Start>0 0</Start><End>0 20</End></Line></CoordGeom>
      <Profile name="Road">
        <ProfSurf name="Ground" state="existing">
          <PntList2D>100 101 120 105 120 {last_elevation}</PntList2D>
        </ProfSurf>
      </Profile>
    </Alignment>
    """)
    if last_elevation != 105:
        with pytest.raises(ValueError, match="raw stations must be strictly increasing"):
            Alignment.from_landxml(path)
        return

    axis = Alignment.from_landxml(path)
    assert axis.eg_profile.profile_type is ProfileType.EG
    assert axis.fg_profile is None
    lane = AssemblyBuilder().add_right(BasicLane()).build()
    corridor = (CorridorBuilder().add_baseline_from_alignment(axis, profile=axis.eg_profile)
                .add_region("Road", 100, 120, lane).build())
    data = SectionViewBuilder.build_data(corridor, axis, 110)
    assert corridor.baselines[0].profile_name == "Ground"
    assert data.max_elevation == pytest.approx(103)


def test_reads_metric_rounding_and_us_survey_units_with_station_equations(tmp_path):
    path = _document(tmp_path / "field.xml", """
    <Alignment name="Road" length="1000" staStart="10000">
      <CoordGeom><Line length="1000"><Start>100 200</Start><End>100 1200</End></Line></CoordGeom>
      <Profile name="Road">
        <ProfSurf name="Ground"><PntList2D>10000 33 11000 37</PntList2D></ProfSurf>
        <ProfAlign name="Design">
          <PVI>10000 30</PVI><ParaCurve length="100">10500 40</ParaCurve><PVI>10999.99999 35</PVI>
        </ProfAlign>
      </Profile>
      <StaEquation staInternal="10300" staBack="10300" staAhead="10400" staIncrement="decreasing"/>
      <StaEquation staInternal="10600" staBack="10100" staAhead="10500" staIncrement="increasing"/>
    </Alignment>
    """, '<Imperial linearUnit="USSurveyFoot"/>')
    axis = Alignment.from_landxml(path)
    factor = 1200 / 3937
    xy = axis.point_at(10500 * factor)
    assert (xy.x, xy.y) == pytest.approx((700 * factor, 100 * factor))
    assert axis.raw_to_display_station(10400 * factor) == pytest.approx(10300 * factor)
    assert axis.raw_to_display_station(10700 * factor) == pytest.approx(10600 * factor)
    assert axis.fg_profile.end_station == axis.end_station
    assert axis.fg_profile.elevation_at(10500 * factor) == pytest.approx(39.625 * factor)
    assert axis.eg_profile.elevation_at(10500 * factor) == pytest.approx(35 * factor)

    output = tmp_path / "written.xml"
    axis.to_landxml(output)
    root = ET.parse(output).getroot()
    assert root.find("Units/Metric", TAGS).get("linearUnit") == "meter"
    assert root.find(".//CoordGeom/Line/Start", TAGS).text == f"{100 * factor} {200 * factor}"
    restored = Alignment.from_landxml(output)
    assert tuple(restored.station_equations) == tuple(axis.station_equations)
    assert restored.eg_profile.profile_type is ProfileType.EG


def test_reads_and_writes_civil_japanese_cubic_spiral_with_recorded_stationing(tmp_path):
    # Independent local cubic y=x³/60000, with 100 m longitude and 101 m reported station length.
    x, y = 100.0, 100**3 / 60000
    path = _document(tmp_path / "transition.xml", f"""
    <Alignment name="Transition" length="101" staStart="1200">
      <CoordGeom>
        <Spiral length="101" spiType="japaneseCubic" rot="ccw" radiusStart="INF"
                radiusEnd="100" totalX="{x}" totalY="{y}">
          <Start>500 1000</Start><End>{500 + y} 1100</End>
        </Spiral>
      </CoordGeom>
    </Alignment>
    """)
    axis = Alignment.from_landxml(path)
    spiral = axis.entities[0]
    assert isinstance(spiral, SpiralEntity)
    xy = spiral.point_at(1250.5)
    dx, dy = xy.x - 1000, xy.y - 500
    assert dy == pytest.approx(dx**3 / 60000)
    assert spiral.end_station == 1301
    assert spiral.end_azimuth == pytest.approx(math.atan(3 * y / x))
    reversed_axis = axis.reversed_alignment()
    output = tmp_path / "reversed.xml"
    reversed_axis.to_landxml(output)
    restored = Alignment.from_landxml(output)
    assert restored.entities[0].geometry.is_reversed
    assert restored.point_at(1250.5).distance_to(xy) < 1e-9


def test_major_arc_and_planned_profiles_round_trip(tmp_path):
    radius, length = 10, 15 * math.pi
    path = _document(tmp_path / "major.xml", f"""
        <Alignment name="Major" length="{length}" staStart="0">
          <CoordGeom><Curve rot="ccw" radius="{radius}" length="{length}">
            <Start>0 10</Start><Center>0 0</Center><End>-10 0</End>
          </Curve></CoordGeom>
        </Alignment>
    """)
    axis = Alignment.from_landxml(path)
    ground = Profile.from_points([(0, 8), (20, 6), (length, 9)], name="Ground")
    design = Profile.from_pvis([(0, 10), (12, 11, 8), (30, 9, (5, 6)), (length, 10)], name="Design")
    with axis.modify() as tx:
        tx.update_profile(ground)
        tx.update_profile(design)
    path = tmp_path / "round-trip.xml"
    tx.result.to_landxml(path)
    result = Alignment.from_landxml(path)
    assert result.length == pytest.approx(length)
    assert result.point_at(math.pi * 10).x == pytest.approx(-10)
    for a, b in zip(design.entities, result.fg_profile.entities, strict=True):
        assert type(a) is type(b)
        assert a.start_station == pytest.approx(b.start_station)
        assert a.end_elevation == pytest.approx(b.end_elevation)


def test_reads_clothoids_written_from_a_native_alignment(tmp_path):
    axis = Alignment.from_pi_coords(
        [(0, 0), (100, 0), (120, 100)], radii=[None, 35, None], entry_lengths=[0, 12, 0],
    )
    path = tmp_path / "axis.xml"
    axis.to_landxml(path)
    restored = Alignment.from_landxml(path)
    for a, b in zip(axis, restored, strict=True):
        assert a.end_coord.distance_to(b.end_coord) < 1e-8
    for a, b in pairwise(restored):
        assert math.remainder(a.end_azimuth - b.start_azimuth, math.tau) == pytest.approx(0, abs=1e-9)


def test_reads_clothoid_with_a_nontrivial_deflection_angle(tmp_path):
    length, radius = 100, 75
    theta = length / (2 * radius)
    # Analytically integrate the cosine and sine series over the normalized station.
    x = length * sum((-1)**k * theta**(2*k) / (math.factorial(2*k) * (4*k+1)) for k in range(12))
    y = length * sum((-1)**k * theta**(2*k+1) / (math.factorial(2*k+1) * (4*k+3)) for k in range(12))
    path = _document(tmp_path / "clothoid.xml", f"""
        <Alignment name="Transition" length="{length}" staStart="0">
          <CoordGeom>
            <Spiral length="{length}" spiType="clothoid" rot="ccw" radiusStart="INF" radiusEnd="{radius}">
              <Start>0 0</Start><End>{y} {x}</End>
            </Spiral>
          </CoordGeom>
        </Alignment>
    """)
    axis = Alignment.from_landxml(path)
    assert axis.tangent_at(length / 2) == pytest.approx(theta / 4)
    assert axis.tangent_at(length) == pytest.approx(theta)
    axis.to_landxml(path)
    assert Alignment.from_landxml(path).point_at(length / 2).distance_to(axis.point_at(length / 2)) < 1e-9


def test_name_selection_and_geometry_validation(tmp_path):
    item = """<Alignment name="A" length="10" staStart="0">
        <CoordGeom><Line length="10"><Start>0 0</Start><End>0 10</End></Line></CoordGeom>
      </Alignment>"""
    path = _document(tmp_path / "selection.xml", item + item.replace('name="A"', 'name="B"'))
    with pytest.raises(ValueError, match="Specify alignment_name"):
        Alignment.from_landxml(path)
    assert Alignment.from_landxml(path, alignment_name="B").name == "B"
    _document(path, item.replace("<End>0 10</End>", "<End>0 8</End>"))
    with pytest.raises(ValueError, match="Line length disagrees"):
        Alignment.from_landxml(path)


def test_offset_spirals_export_with_station_and_profile_remapping(tmp_path):
    from myalignment.alignment.station_equation import StationEquation
    from myalignment.alignment.station_equation_collection import StationEquationCollection
    from dataclasses import replace

    axis = Alignment.from_pi_coords(
        [(0, 0), (100, 0), (120, 100)], radii=[None, 35, None], entry_lengths=[0, 12, 0],
        start_station=100,
    )
    station = axis.entities[1].end_station
    profile = Profile.from_points([(axis.start_station, 10), (station, 12), (axis.end_station, 13)])
    axis = replace(axis, profiles=(profile,), station_equations=StationEquationCollection((
        StationEquation(raw_station_back=station, station_ahead=200),
    )))
    shifted = axis.offset_alignment(2)
    output = tmp_path / "offset.xml"
    with pytest.raises(ValueError, match="requires spiral_tolerance"):
        shifted.to_landxml(output)
    assert not output.exists()

    shifted.to_landxml(output, spiral_tolerance=0.001)
    restored = Alignment.from_landxml(output)
    assert len(restored.entities) > len(shifted.entities)
    assert all(not isinstance(entity, SpiralEntity) for entity in restored)
    assert restored.entities[0].start_coord.distance_to(shifted.entities[0].start_coord) < 1e-9
    assert restored.entities[-1].end_coord.distance_to(shifted.entities[-1].end_coord) < 1e-8
    assert restored.eg_profile.end_station == pytest.approx(restored.end_station)
    equation = next(iter(restored.station_equations))
    assert equation.station_ahead == 200
    assert restored.eg_profile.elevation_at(equation.raw_station_back) == pytest.approx(12)
    assert restored.point_at(equation.raw_station_back).distance_to(
        shifted.point_at(next(iter(shifted.station_equations)).raw_station_back)
    ) < 1e-8

    shifted.to_landxml(output, civil3d_offset=True)
    restored = Alignment.from_landxml(output)
    assert len(restored.entities) == len(shifted.entities)
    assert restored.length == pytest.approx(shifted.length, abs=1e-9)
    assert restored.eg_profile.end_station == pytest.approx(shifted.end_station)



@pytest.mark.parametrize(("offset", "is_exit"), [(2.2, False), (-2.2, True)])
def test_reads_civil_offset_data_and_restores_parallel_cubic(tmp_path, offset, is_exit):
    x, y = 100.0, 5.0
    source = _document(tmp_path / "original.xml", f"""
    <Alignment name="Cubic" length="101" staStart="10">
      <CoordGeom><Spiral length="101" spiType="japaneseCubic" rot="ccw" radiusStart="INF"
          radiusEnd="350" totalX="{x}" totalY="{y}">
        <Start>0 0</Start><End>{y} {x}</End>
      </Spiral></CoordGeom>
    </Alignment>
    """)
    axis = Alignment.from_landxml(source)
    if is_exit:
        axis = axis.reversed_alignment()
    expected = axis.offset_alignment(offset)
    entity = expected.entities[0]
    start, end = entity.start_coord, entity.end_coord
    r0, r1 = ("350", "INF") if is_exit else ("INF", "350")
    o0, o1 = (entity.geometry.radius, "INF") if is_exit else ("INF", entity.geometry.radius)
    output = _document(tmp_path / "civil-offset.xml", f"""
    <Alignment name="Offset" length="{entity.length}" staStart="10">
      <CoordGeom><Spiral length="{entity.length}" spiType="japaneseCubic"
          rot="{'cw' if is_exit else 'ccw'}" radiusStart="{o0}" radiusEnd="{o1}"
          theta="{math.degrees(math.atan(3*y/x))}">
        <Start>{start.y} {start.x}</Start><End>{end.y} {end.x}</End>
        <Feature code="OffsetData" source="Autodesk Civil 3D">
          <Property label="OffsetDistance" value="{offset}" />
          <Property label="OriginalLength" value="101" />
          <Property label="OrgStartRadius" value="{r0}" />
          <Property label="OrgEndRadius" value="{r1}" />
          <Property label="OffStartParam" value="0" />
          <Property label="OffEndParam" value="1" />
        </Feature>
      </Spiral></CoordGeom>
    </Alignment>
    """)
    restored = Alignment.from_landxml(output)
    for fraction in (0, 0.2, 0.5, 0.8, 1):
        station = expected.start_station + fraction * expected.length
        assert restored.point_at(station).distance_to(expected.point_at(station)) < 1e-8

    exported = tmp_path / "civil-style.xml"
    restored.to_landxml(exported, civil3d_offset=True)
    node = ET.parse(exported).find(".//Spiral/Feature[@code='OffsetData']", TAGS)
    assert node is not None
    assert float(node.find("Property[@label='OffsetDistance']", TAGS).get("value")) == pytest.approx(offset)
    round_trip = Alignment.from_landxml(exported)
    assert round_trip.point_at(expected.start_station + expected.length / 2).distance_to(
        expected.point_at(expected.start_station + expected.length / 2)
    ) < 1e-8
