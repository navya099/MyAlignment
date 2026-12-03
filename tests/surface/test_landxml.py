import xml.etree.ElementTree as ET

import pytest

from myalignment.surface import TinSurface
from myalignment.surface.tin_point import TinPoint
from myalignment.surface.triangle import Triangle


NS = {"lx": "http://www.landxml.org/schema/LandXML-1.2"}
METRIC = '<Metric areaUnit="squareMeter" linearUnit="meter" volumeUnit="cubicMeter" />'
SURFACE = """
<Surface name="Terrain">
  <Definition surfType="TIN">
    <Pnts>
      <P id="20">40 100 7</P><P id="7">40 102 11</P>
      <P id="103">43 102 19</P><P id="55">43 100 13</P>
      <P id="99">40 104 29</P>
    </Pnts>
    <Faces>
      <F>20 7 103</F><F>20 103 55</F><F i="1">7 99 103</F>
    </Faces>
  </Definition>
</Surface>
"""


def write_document(path, surfaces=SURFACE, units=METRIC, version="1.2"):
    path.write_text(
        f'<LandXML xmlns="{NS["lx"]}" version="{version}" date="2026-01-01" time="12:00:00">'
        f"<Units>{units}</Units><Surfaces>{surfaces}</Surfaces></LandXML>",
        encoding="utf-8",
    )
    return path


def test_imports_explicit_diagonal_and_skips_hidden_face(tmp_path):
    surface = TinSurface.from_landxml(write_document(tmp_path / "field.xml"))

    assert surface.name == "Terrain"
    assert len(surface.triangles) == 2
    assert surface.max_elevation == 19
    assert surface.bbox == (100, 40, 102, 43)
    assert surface.area_2d == pytest.approx(6)
    assert surface.elevation_at(101, 41.5) == pytest.approx(13)
    assert surface.triangle_at(103, 41) is None


@pytest.mark.parametrize(("unit", "factor"), [("foot", 0.3048), ("USSurveyFoot", 1200 / 3937)])
def test_imperial_points_and_elevations_in_metres(tmp_path, unit, factor):
    units = f'<Imperial linearUnit="{unit}" areaUnit="squareFoot" volumeUnit="cubicFeet" />'
    surface = TinSurface.from_landxml(write_document(tmp_path / "feet.xml", units=units))

    point = min(surface.points, key=lambda p: p.z)
    assert (point.x, point.y, point.z) == pytest.approx((100 * factor, 40 * factor, 7 * factor), rel=1e-12)
    assert surface.area_2d == pytest.approx(6 * factor**2)


def test_surface_selection_requires_unique_name(tmp_path):
    path = write_document(tmp_path / "multiple.xml", SURFACE + SURFACE.replace("Terrain", "Proposed"))
    with pytest.raises(ValueError):
        TinSurface.from_landxml(path)
    with pytest.raises(ValueError):
        TinSurface.from_landxml(path, surface_name="Missing")
    assert TinSurface.from_landxml(path, surface_name="Proposed").name == "Proposed"
    write_document(path, SURFACE + SURFACE)
    with pytest.raises(ValueError):
        TinSurface.from_landxml(path, surface_name="Terrain")


@pytest.mark.parametrize(
    "content",
    [
        SURFACE.replace("20 7 103", "20 7 400"),
        SURFACE.replace("20 7 103", "20 7"),
        SURFACE.replace('id="7"', 'id="20"'),
        SURFACE.replace("20 7 103", "55 103 20"),
        SURFACE.replace("20 7 103", "20 7 99"),
        SURFACE[:SURFACE.index("<Faces>")] + "</Definition></Surface>",
    ],
    ids=["unknown-point", "incomplete-face", "duplicate-point", "duplicate-face", "degenerate-face", "points-only"],
)
def test_rejects_invalid_mesh_without_retriangulating(tmp_path, content):
    with pytest.raises(ValueError):
        TinSurface.from_landxml(write_document(tmp_path / "invalid.xml", content))


@pytest.mark.parametrize(
    "attributes",
    [{"version": "1.0"}, {"units": METRIC.replace('linearUnit="meter"', 'linearUnit="unknown"')}],
)
def test_rejects_unsupported_version_or_linear_units(tmp_path, attributes):
    with pytest.raises(ValueError):
        TinSurface.from_landxml(write_document(tmp_path / "invalid.xml", **attributes))


def test_export_uses_northing_easting_elevation_and_explicit_faces(tmp_path):
    points = (TinPoint(-2, 4, 3), TinPoint(5, 4, 7), TinPoint(5, 12, 1), TinPoint(9, 5, 13))
    original = TinSurface(name="설계 & EG", points=points, triangles=(Triangle(0, 2, 1),))
    path = tmp_path / "export.xml"
    original.to_landxml(path)

    root = ET.parse(path).getroot()
    assert root.tag == f'{{{NS["lx"]}}}LandXML' and root.get("version") == "1.2"
    assert root.find("lx:Units/lx:Metric", NS).get("linearUnit") == "meter"
    element = root.find("lx:Surfaces/lx:Surface", NS)
    assert element.get("name") == original.name
    definition = element.find("lx:Definition", NS)
    assert definition.get("surfType") == "TIN"
    xml_points = {
        node.get("id"): tuple(map(float, node.text.split()))
        for node in definition.findall("lx:Pnts/lx:P", NS)
    }
    faces = definition.findall("lx:Faces/lx:F", NS)
    assert len(faces) == 1
    assert [xml_points[pid] for pid in faces[0].text.split()] == [(4, -2, 3), (4, 5, 7), (12, 5, 1)]

    restored = TinSurface.from_landxml(path)
    assert restored.name == original.name
    assert restored.area_2d == original.area_2d
    assert restored.elevation_at(3, 6) == pytest.approx(original.elevation_at(3, 6))
    assert restored.triangle_at(8, 5) is None
