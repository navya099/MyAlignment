from zipfile import ZipFile
from xml.etree import ElementTree as ET

import pytest

from myalignment.assembly import AssemblyBuilder
from myalignment.assembly.codes import LinkCode
from myalignment.assembly.custom import UnsupportedPktError, export_pkt, load_pkt


CATALOG = """<Category><Tools><Tool Name="Fixture">
<Data><AeccDbSubassembly><DotNetClass>Subassembly.Fixture</DotNetClass></AeccDbSubassembly>
<Units>m</Units></Data></Tool></Tools></Category>"""

ACTIVITY = """<Activity xmlns="http://schemas.microsoft.com/netfx/2009/xaml/activities"
 xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
 xmlns:this="clr-namespace:"
 xmlns:sac="clr-namespace:Autodesk.SubassemblyComposer.ActivityLibrary;assembly=Subassembly.ActivityLibrary"
 this:Subassembly.Width="7">
 <x:Members><x:Property Name="Width" Type="InArgument(x:Double)" /></x:Members>
 <Flowchart>
  <Flowchart.StartNode><x:Reference>Origin</x:Reference></Flowchart.StartNode>
  <FlowStep x:Name="Second">
   <Sequence>
    <sac:CreatePoint PointNumber="P2" FromPoint="P1" AutoLink="True"
                     AutoLinkGeometryName="L1" Positioning="DeltaXAndDeltaY">
     <sac:CreatePoint.Arguments>
      <InArgument x:Key="DeltaX1">[-Width]</InArgument>
      <InArgument x:Key="DeltaY1">[-Width * 0.03]</InArgument>
     </sac:CreatePoint.Arguments>
     <sac:CreatePoint.AutoLinkCodes><InArgument>Top</InArgument></sac:CreatePoint.AutoLinkCodes>
    </sac:CreatePoint>
   </Sequence>
  </FlowStep>
  <FlowStep x:Name="Origin">
   <sac:CreatePoint PointNumber="P1" Positioning="DeltaXAndDeltaY">
    <sac:CreatePoint.Arguments>
     <InArgument x:Key="DeltaX1">0</InArgument><InArgument x:Key="DeltaY1">-0.683</InArgument>
    </sac:CreatePoint.Arguments>
   </sac:CreatePoint>
   <FlowStep.Next><x:Reference>Second</x:Reference></FlowStep.Next>
  </FlowStep>
 </Flowchart>
</Activity>"""


def _package(path, xaml=ACTIVITY, catalog=CATALOG):
    with ZipFile(path, "w") as package:
        package.writestr("catalog.atc", catalog)
        package.writestr("library.dll", b"opaque fixture")
        if xaml is not None:
            package.writestr("design.xaml", xaml)
    return path


def test_loads_nested_member_in_flow_order_and_builds_section(tmp_path):
    package = _package(tmp_path / "track.pkt")
    outer = tmp_path / "archive.zip"
    with ZipFile(outer, "w") as zipped:
        zipped.write(package, "PKT/track.pkt")
    imported = load_pkt(outer, member="track.pkt")
    assert imported.name == "Fixture"
    assert imported.side == 0
    assert imported.param_set.get_value("Width") == 7
    assembly = AssemblyBuilder().add_center(imported).build()
    _, (link,) = assembly.generate_cross_section()
    assert link.code is LinkCode.TOP
    assert link.start.code.value == "P1" and link.end.code.value == "P2"
    assert (link.start.x, link.start.z, link.end.x, link.end.z) == pytest.approx(
        (0, -0.683, -7, -0.893)
    )
    _, (wider,) = imported.with_params(Width=10).generate_geometry()
    assert (wider.end.x, wider.end.z) == pytest.approx((-10, -0.983))


@pytest.mark.parametrize(("replace_text", "message"), [
    ("[Width + call()]", "Unsupported PKT expression"),
    ("[Unknown]", "Unsupported PKT formula variable"),
])
def test_rejects_expressions_outside_numeric_subset(tmp_path, replace_text, message):
    path = _package(tmp_path / "bad.pkt", ACTIVITY.replace("[-Width]", replace_text))
    with pytest.raises(UnsupportedPktError, match=message):
        load_pkt(path)


def test_compiled_only_package_identifies_the_class(tmp_path):
    path = _package(tmp_path / "compiled.pkt", None)
    with pytest.raises(UnsupportedPktError, match=r"Subassembly\.Fixture: compiled PKT"):
        load_pkt(path)


def test_parent_cycle_reports_unsupported_flow(tmp_path):
    path = _package(tmp_path / "cycle.pkt", ACTIVITY.replace(
        "<x:Reference>Second</x:Reference>", "<x:Reference>Origin</x:Reference>"
    ))
    with pytest.raises(UnsupportedPktError, match="acyclic"):
        load_pkt(path)


def test_export_updates_both_defaults_and_preserves_package_entries(tmp_path):
    catalog = CATALOG.replace("</AeccDbSubassembly>", """
    <Params>
      <Width DataType="double" DisplayName="Section width">7</Width>
      <Grade DataType="double">0.02</Grade>
    </Params></AeccDbSubassembly>""")
    workflow = ACTIVITY.replace('this:Subassembly.Width="7"', """
    xmlns:asw="clr-namespace:Autodesk.SubassemblyComposer.WorkflowEngine;assembly=Subassembly.WorkflowEngine"
    this:Subassembly.Width="7" this:Subassembly.Grade="[new Grade(0.02)]" """).replace(
        "</x:Members>", '<x:Property Name="Grade" Type="InArgument(asw:Grade)"/></x:Members>',
    )
    template = _package(tmp_path / "template.pkt", workflow, catalog)
    outer = tmp_path / "collection.zip"
    with ZipFile(outer, "w") as archive:
        archive.write(template, "track/template.pkt")
    previous_contents = outer.read_bytes()
    output = tmp_path / "wider.pkt"
    export_pkt(outer, output, member="template.pkt", parameters={"Width": 8, "Grade": 0.03})
    assert outer.read_bytes() == previous_contents
    assert load_pkt(template).get_param("Width") == 7
    assert load_pkt(output).get_param("Width") == 8
    _, (link,) = load_pkt(output).generate_geometry()
    assert (link.end.x, link.end.z) == pytest.approx((-8, -0.923))

    with ZipFile(template) as before, ZipFile(output) as after:
        assert after.namelist() == before.namelist()
        assert after.read("library.dll") == before.read("library.dll")
        exported_catalog = ET.fromstring(after.read("catalog.atc"))
        assert exported_catalog.findtext(".//Params/Width") == "8"
        assert exported_catalog.find(".//Params/Width").get("DisplayName") == "Section width"
        assert exported_catalog.findtext(".//Params/Grade") == "0.03"
        xaml = after.read("design.xaml")
        assert b'xmlns:asw=' in xaml  # QName references remain resolvable.
        assert ET.fromstring(xaml).get("{clr-namespace:}Subassembly.Grade") == "[new Grade(0.03)]"


def test_export_keeps_destination_on_failure(tmp_path):
    template = _package(tmp_path / "default.pkt")
    output = tmp_path / "existing.pkt"
    output.write_bytes(b"existing data")
    with pytest.raises(ValueError, match="parameter list"):
        export_pkt(template, output, parameters={"Width": 8})
    assert output.read_bytes() == b"existing data"
    with pytest.raises(ValueError, match="distinct"):
        export_pkt(template, template, parameters={"Width": 8})


def test_export_subassembly_codes_and_parameters(tmp_path):
    from myalignment.assembly.codes import PointCode, ShapeCode
    from myalignment.assembly.custom import CustomSubassemblyBuilder, export_subassembly_pkt

    catalog = CATALOG.replace('<Tool Name="Fixture">', '<Tool Name="Fixture"><ItemID idValue="original"/>'
                              '<Properties><ItemName>Fixture</ItemName></Properties>').replace(
                                  '</AeccDbSubassembly>', '<Params/></AeccDbSubassembly>')
    members = "".join(f'<x:Property Name="{name}" Type="InOutArgument(x:Double)"/>'
                      for name in ('Geometry', 'SubassemblyErrorCenter', 'SubassemblyRunMode', 'Side'))
    workflow = ACTIVITY.replace('</x:Members>', members + '</x:Members>')
    template = tmp_path / "template.pkt"
    with ZipFile(template, "w") as archive:
        archive.writestr("fixture.atc", catalog)
        archive.writestr("fixture.xaml", workflow)
        archive.writestr("fixture.cfg", "metadata")
    model = (CustomSubassemblyBuilder().with_side(0).with_parameter("Width", 8)
             .add_point(PointCode.EDGE, "-Width/2", "0")
             .add_point(PointCode.EDGE, "Width/2", "0")
             .add_point(PointCode.EDGE, "Width/2", "-0.6")
             .add_point(PointCode.EDGE, "-Width/2", "-0.6")
             .add_link(0, 1, LinkCode.TOP).add_link(1, 2, LinkCode.SLOPE)
             .add_link(2, 3, LinkCode.DATUM).add_link(3, 0, LinkCode.SLOPE)
             .add_shape("Pavement", (0, 1, 2, 3), ShapeCode.PAVEMENT).build())
    destination = tmp_path / "coded.pkt"
    export_subassembly_pkt(model, template, destination, class_name="MyAlignment_Coded")
    with ZipFile(destination) as archive:
        catalog_name, = (name for name in archive.namelist() if name.endswith(".atc"))
        atc = ET.fromstring(archive.read(catalog_name))
        assert atc.findtext(".//DotNetClass") == "Subassembly.MyAlignment_Coded"
        assert atc.findtext(".//Params/Width") == "8"
        assert atc.find(".//ItemID").get("idValue") != "original"
        xaml = ET.fromstring(archive.read(atc.find(".//DotNetClass").get("Assembly")))
        assert archive.read(catalog_name.removesuffix(".atc") + ".cfg") == b"metadata"
    assert xaml.get("{clr-namespace:}Subassembly.Width") == "8"
    shape, = (e for e in xaml.iter() if e.tag.endswith("}CreateShape"))
    assert shape.get("Links") == "L1,L2,L3,L4"
    assert any((e.text or "").strip() == "Pavement" for e in shape.iter())
    assert any((e.text or "").strip() == "[-Width/2]" for e in xaml.iter())
    assert [e.get("LinkNumber") for e in xaml.iter() if e.tag.endswith("}CreateLink")] == ["L1", "L2", "L3", "L4"]
    wf = "{http://schemas.microsoft.com/netfx/2009/xaml/activities}"
    x = "{http://schemas.microsoft.com/winfx/2006/xaml}"
    sap = "{http://schemas.microsoft.com/netfx/2009/xaml/activities/presentation}"
    chart = xaml.find(wf + "Flowchart")
    steps = list(chart.iter(wf + "FlowStep"))
    ids = [step.get(x + "Name") for step in steps]
    assert len(ids) == len(set(ids)) == 9
    assert chart.find(wf + "Flowchart.StartNode/" + x + "Reference").text == ids[0]
    assert [ref.text for ref in chart.findall(x + "Reference")] == ids[1:]
    for owner in [chart, *steps]:
        state = owner.find(sap + "WorkflowViewStateService.ViewState")
        keys = {node.get(x + "Key") for node in state.iter()}
        assert {"ShapeLocation", "ShapeSize"} <= keys
        assert ("ConnectorLocation" in keys) == (owner is not steps[-1])
    assert shape.find(sap + "WorkflowViewStateService.ViewState") is not None
