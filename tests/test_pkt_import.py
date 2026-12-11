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
             .add_point(PointCode.EDGE, "-Width/2", "0", additional_codes=(PointCode.DAYLIGHT,))
             .add_point(PointCode.EDGE, "Width/2", "0")
             .add_point(PointCode.EDGE, "Width/2", "-0.6")
             .add_point(PointCode.EDGE, "-Width/2", "-0.6")
             .add_link(0, 1, LinkCode.TOP, additional_codes=(LinkCode.DATUM, LinkCode.SLOPE)).add_link(1, 2, LinkCode.SLOPE)
             .add_link(2, 3, LinkCode.DATUM).add_link(3, 0, LinkCode.SLOPE)
             .add_link(2, 0, LinkCode.DATUM)
             .add_shape("Pavement", (0, 1, 4), ShapeCode.PAVEMENT, additional_codes=(ShapeCode.SUBBASE,))
             .add_shape("Shoulder", (2, 3, 4), ShapeCode.SHOULDER).build())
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
    shape, adjacent = (e for e in xaml.iter() if e.tag.endswith("}CreateShape"))
    assert shape.get("Links") == "L1,L2,L5"
    assert adjacent.get("Links") == "L3,L4,L5"
    assert any((e.text or "").strip() == "Pavement" for e in shape.iter())
    assert any((e.text or "").strip() == "[-Width/2]" for e in xaml.iter())
    assert [e.get("LinkNumber") for e in xaml.iter() if e.tag.endswith("}CreateLink")] == ["L1", "L2", "L3", "L4", "L5"]
    wf = "{http://schemas.microsoft.com/netfx/2009/xaml/activities}"
    x = "{http://schemas.microsoft.com/winfx/2006/xaml}"
    sap = "{http://schemas.microsoft.com/netfx/2009/xaml/activities/presentation}"
    chart = xaml.find(wf + "Flowchart")
    steps = list(chart.iter(wf + "FlowStep"))
    ids = [step.get(x + "Name") for step in steps]
    assert len(ids) == len(set(ids)) == 11
    assert chart.find(wf + "Flowchart.StartNode/" + x + "Reference").text == ids[0]
    assert [ref.text for ref in chart.findall(x + "Reference")] == ids[1:]
    for owner in [chart, *steps]:
        state = owner.find(sap + "WorkflowViewStateService.ViewState")
        keys = {node.get(x + "Key") for node in state.iter()}
        assert {"ShapeLocation", "ShapeSize"} <= keys
        assert ("ConnectorLocation" in keys) == (owner is not steps[-1])
    assert shape.find(sap + "WorkflowViewStateService.ViewState") is not None
    restored = load_pkt(destination).with_params(Width=12)
    points, links = restored.generate_geometry()
    assert [point.x for point in points] == [-6, 6, 6, -6]
    assert [point.z for point in points] == [0, 0, -0.6, -0.6]
    assert [shape.link_indices for shape in restored.geometry_def.shapes] == [(0, 1, 4), (2, 3, 4)]
    assert len(links) == 5
    assert links[2].shape_codes == (ShapeCode.SHOULDER,)
    assert links[4].shape_codes == (ShapeCode.PAVEMENT, ShapeCode.SUBBASE, ShapeCode.SHOULDER)
    assert points[0].codes == (PointCode.EDGE, PointCode.DAYLIGHT)
    assert links[0].codes == (LinkCode.TOP, LinkCode.DATUM, LinkCode.SLOPE)
    assert links[0].shape_codes == (ShapeCode.PAVEMENT, ShapeCode.SUBBASE)
    placed_points, placed_links = restored.place_at(6, 0)
    assert placed_points[0].codes == points[0].codes
    assert placed_links[0].codes == links[0].codes
    assert placed_links[4].shape_codes == links[4].shape_codes
    assert points[0].offset_by(6, 0).codes == points[0].codes


def test_imports_reference_geometry_and_resolves_section_targets(tmp_path):
    from myalignment.assembly.section_context import SectionContext
    from myalignment.target.mapping import TargetMapping
    from myalignment.target.reference import TargetObjectType, TargetReference
    from myalignment.target.target_type import TargetType

    workflow = ACTIVITY[:ACTIVITY.index(" <x:Members>")] + """
    <x:Members>
      <x:Property Name="Width" Type="InArgument(x:Double)" />
      <x:Property Name="Ground" Type="InArgument(asw:SurfaceTarget)" />
      <x:Property Name="Edge" Type="InArgument(asw:OffsetTarget)" />
      <x:Property Name="Level" Type="InArgument(asw:ElevationTarget)" />
    </x:Members>
    <Flowchart><Flowchart.StartNode><FlowStep><Sequence>
      <sac:CreatePoint PointNumber="P1" Positioning="DeltaXAndDeltaY">
        <sac:CreatePoint.Arguments>
          <InArgument x:Key="DeltaX1">0</InArgument><InArgument x:Key="DeltaY1">0</InArgument>
        </sac:CreatePoint.Arguments>
      </sac:CreatePoint>
      <sac:CreateAuxPoint PointNumber="AP1" FromPoint="P1" Positioning="SlopeAndDeltaX">
        <sac:CreateAuxPoint.Arguments>
          <InArgument x:Key="Slope2">0</InArgument><InArgument x:Key="DeltaX2">[Width]</InArgument>
          <InArgument x:Key="ElevationTarget2">[Level]</InArgument>
        </sac:CreateAuxPoint.Arguments>
      </sac:CreateAuxPoint>
      <sac:CreateAuxPoint PointNumber="AP2" FromPoint="AP1" Positioning="DeltaXAndDeltaY"
                          AutoLink="True" AutoLinkGeometryName="AL1">
        <sac:CreateAuxPoint.Arguments>
          <InArgument x:Key="DeltaX1">0</InArgument><InArgument x:Key="DeltaY1">-30</InArgument>
        </sac:CreateAuxPoint.Arguments>
      </sac:CreateAuxPoint>
      <sac:CreateAuxPoint PointNumber="AP3" FromPoint="P1" Positioning="DeltaXOnSurface">
        <sac:CreateAuxPoint.Arguments>
          <InArgument x:Key="DeltaX4">2</InArgument>
          <InArgument x:Key="DeltaYForLayout4">-3</InArgument>
          <InArgument x:Key="OffsetTarget4">[Edge]</InArgument>
          <InArgument x:Key="SurfaceTarget4">[Ground]</InArgument>
        </sac:CreateAuxPoint.Arguments>
      </sac:CreateAuxPoint>
      <sac:CreateAuxLink LinkNumber="AL2" StartPoint="P1" EndPoint="AP3" />
      <sac:LinkIntersection PointNumber="P2" CreationType="IntersectionTwoLinks" Index="0">
        <sac:LinkIntersection.Arguments>
          <InArgument x:Key="FirstLink1">AL1</InArgument>
          <InArgument x:Key="SecondLink1">AL2</InArgument>
          <InArgument x:Key="ExtendSecondLink1">True</InArgument>
        </sac:LinkIntersection.Arguments>
      </sac:LinkIntersection>
      <sac:CreateLink LinkNumber="L1" StartPoint="P1" EndPoint="P2" />
    </Sequence></FlowStep></Flowchart.StartNode></Flowchart></Activity>
    """
    model = load_pkt(_package(tmp_path / "references.pkt", workflow))
    assert model.target_parameters == ("Ground", "Edge", "Level")
    assert model.get_param("Width") == 7
    mapping = TargetMapping((
        TargetReference("Ground", TargetType.SURFACE, TargetObjectType.SURFACE, "Terrain"),
        TargetReference("Edge", TargetType.OFFSET, TargetObjectType.ALIGNMENT, "Edge alignment"),
        TargetReference("Level", TargetType.ELEVATION, TargetObjectType.PROFILE, "Design profile"),
    ))
    context = SectionContext(
        base_elevation=100, target_offsets={"Edge alignment": 9}, values={"Design profile": 107},
        surface_elevation_at=lambda name, offset: 100 + offset if name == "Terrain" else None,
    )
    points, links = model.with_params(Width=4).place_at(2, 1, target_mapping=mapping, context=context)
    assert (points[0].x, points[0].z, points[1].x, points[1].z) == pytest.approx((2, 1, 6, 39 / 7))
    assert len(links) == 1
    assert links[0].start is points[0] and links[0].end is points[1]
    with pytest.raises(ValueError, match="Ground: no target value"):
        model.place_at(2, 1, target_mapping=mapping, context=SectionContext(
            base_elevation=100, target_offsets={"Edge alignment": 9}, values={"Design profile": 107},
        ))


def test_decision_selects_geometry_per_section_and_preserves_variable_assignment(tmp_path):
    from myalignment.assembly.section_context import SectionContext

    workflow = ACTIVITY[:ACTIVITY.index(" <x:Members>")] + """
    <x:Members>
      <x:Property Name="Width" Type="InArgument(x:Double)" />
      <x:Property Name="Edge" Type="InArgument(asw:OffsetTarget)" />
    </x:Members>
    <Flowchart>
      <Flowchart.Variables><Variable x:TypeArguments="x:Double" Name="Finish" /></Flowchart.Variables>
      <Flowchart.StartNode><FlowStep><Sequence>
        <sac:InternalVariableDefine VariableName="Finish" VariableType="Double">
          <sac:InternalVariableDefine.Variable><OutArgument>[Finish]</OutArgument></sac:InternalVariableDefine.Variable>
          <sac:InternalVariableDefine.DefaultValue><InArgument>[0]</InArgument></sac:InternalVariableDefine.DefaultValue>
        </sac:InternalVariableDefine>
        <sac:CreatePoint PointNumber="P1" Positioning="DeltaXAndDeltaY">
          <sac:CreatePoint.Arguments>
            <InArgument x:Key="DeltaX1">0</InArgument><InArgument x:Key="DeltaY1">0</InArgument>
          </sac:CreatePoint.Arguments>
        </sac:CreatePoint>
      </Sequence><FlowStep.Next><FlowDecision Condition="[Edge.IsValid AndAlso Width &gt; 2]">
        <FlowDecision.True><FlowStep><Sequence>
          <sac:CreateAuxPoint PointNumber="AP1" Positioning="SlopeAndDeltaX">
            <sac:CreateAuxPoint.Arguments>
              <InArgument x:Key="DeltaX2">[Width]</InArgument><InArgument x:Key="Slope2">0</InArgument>
              <InArgument x:Key="OffsetTarget2">[Edge]</InArgument>
            </sac:CreateAuxPoint.Arguments>
          </sac:CreateAuxPoint>
          <sac:SetVariableValue>
            <sac:SetVariableValue.VariableName><OutArgument>[Finish]</OutArgument></sac:SetVariableValue.VariableName>
            <sac:SetVariableValue.VariableValue><InArgument>[AP1.X]</InArgument></sac:SetVariableValue.VariableValue>
          </sac:SetVariableValue>
        </Sequence><FlowStep.Next><x:Reference>End</x:Reference></FlowStep.Next></FlowStep></FlowDecision.True>
        <FlowDecision.False><x:Reference>End</x:Reference></FlowDecision.False>
      </FlowDecision></FlowStep.Next></FlowStep></Flowchart.StartNode>
      <FlowStep x:Name="End">
        <sac:CreatePoint PointNumber="P2" FromPoint="P1" Positioning="DeltaXAndDeltaY">
          <sac:CreatePoint.Arguments>
            <InArgument x:Key="DeltaX1">[finish + Width]</InArgument><InArgument x:Key="DeltaY1">0</InArgument>
          </sac:CreatePoint.Arguments>
        </sac:CreatePoint>
      </FlowStep>
    </Flowchart></Activity>
    """
    model = load_pkt(_package(tmp_path / "decision.pkt", workflow))
    assembly = AssemblyBuilder().add_center(model).build()
    assert assembly.generate_cross_section(context=SectionContext(station=10))[0][-1].x == 7
    assert assembly.generate_cross_section(context=SectionContext(
        station=20, target_offsets={"Edge": 5},
    ))[0][-1].x == 12
    assert assembly.generate_cross_section(context=SectionContext(station=30))[0][-1].x == 7
    assert model.with_params(Width=2).generate_geometry(context=SectionContext(
        target_offsets={"Edge": 5},
    ))[0][-1].x == 2
    with pytest.raises(UnsupportedPktError, match="Unsupported PKT condition"):
        load_pkt(_package(tmp_path / "bad-decision.pkt", workflow.replace(
            "Edge.IsValid AndAlso Width &gt; 2", "call()",
        )))


@pytest.mark.parametrize(("side_default", "side", "reverse"), [
    ('0, "Right"', 1, False),
    ('1, "Left"', -1, False),
    ('1, "Left"', -1, True),
])
def test_daylight_uses_first_surface_hit_in_placement_direction(tmp_path, side_default, side, reverse):
    from myalignment.assembly.section_context import SectionContext
    from myalignment.target.mapping import TargetMapping
    from myalignment.target.reference import TargetObjectType, TargetReference
    from myalignment.target.target_type import TargetType

    workflow = ACTIVITY[:ACTIVITY.index(" <x:Members>")].rstrip()[:-1] + f"""
     this:Subassembly.Side='[new EnumType({side_default}, "Side")]'
     this:Subassembly.Rate="[new Slope(0.5)]" this:Subassembly.Bench="[new Grade(0.04)]">
    <x:Members>
      <x:Property Name="Rate" Type="InArgument(asw:Slope)" />
      <x:Property Name="Bench" Type="InArgument(asw:Grade)" />
      <x:Property Name="Ground" Type="InArgument(asw:SurfaceTarget)" />
    </x:Members>
    <Flowchart><Flowchart.StartNode><FlowStep><Sequence>
      <sac:CreatePoint PointNumber="P1" Positioning="DeltaXAndDeltaY">
        <sac:CreatePoint.Arguments>
          <InArgument x:Key="DeltaX1">1</InArgument><InArgument x:Key="DeltaY1">0</InArgument>
        </sac:CreatePoint.Arguments>
      </sac:CreatePoint>
      <sac:CreatePoint PointNumber="P2" FromPoint="P1" Positioning="SlopeToSurface"
                       AutoLink="True" AutoLinkGeometryName="L1">
        <sac:CreatePoint.Arguments>
          <InArgument x:Key="Slope3">[-math.abs(rate)]</InArgument>
          <InArgument x:Key="SurfaceTarget3">[Ground]</InArgument>
          <InArgument x:Key="DeltaXForLayout3">5</InArgument>
          <InArgument x:Key="ReverseSlopeDirection3">{reverse}</InArgument>
        </sac:CreatePoint.Arguments>
      </sac:CreatePoint>
    </Sequence></FlowStep></Flowchart.StartNode></Flowchart></Activity>
    """
    model = load_pkt(_package(tmp_path / "slope.pkt", workflow))
    assert (model.side, model.get_param("Rate"), model.get_param("Bench")) == (side, 0.5, 0.04)
    direction = -1 if reverse else 1
    preview = model.generate_geometry()[0][-1]
    assert (preview.x, preview.z) == (1 + 5 * direction, -2.5)

    mapping = TargetMapping((
        TargetReference("Ground", TargetType.SURFACE, TargetObjectType.SURFACE, "Terrain"),
    ))
    hinge = 10 + side
    out = side * direction

    def section(name):
        assert name == "Terrain"
        return (
            ((hinge + 7 * out, 97), (hinge + 8 * out, 100)),  # farther crossing
            ((hinge, 100), (hinge + 4 * out, 100)),
            ((hinge, 104), (hinge - 8 * out, 104)),          # behind the ray
        )

    context = SectionContext(base_elevation=100, surface_section_at=section)
    _, (link,) = model.place_at(10, 1, target_mapping=mapping, context=context)
    assert (link.start.x, link.start.z) == (hinge, 1)
    assert (link.end.x, link.end.z) == pytest.approx((hinge + 2 * out, 0))
    with pytest.raises(ValueError, match="no daylight intersection"):
        model.place_at(10, 1, target_mapping=mapping,
                       context=SectionContext(base_elevation=100, surface_section_at=lambda _: ()))


def test_layout_decision_resolves_string_codes_per_branch(tmp_path):
    from myalignment.assembly.section_context import SectionContext

    workflow = ACTIVITY.replace(
        '<Flowchart.StartNode>',
        '<Flowchart.Variables><Variable Name="HingePtCode" x:TypeArguments="x:String"/>'
        '</Flowchart.Variables><Flowchart.StartNode>',
    ).replace(
        '<FlowStep x:Name="Origin">', '''<FlowStep x:Name="Origin"><Sequence>
        <sac:InternalVariableDefine VariableName="HingePtCode" VariableType="String">
          <sac:InternalVariableDefine.Variable><OutArgument>[HingePtCode]</OutArgument></sac:InternalVariableDefine.Variable>
          <sac:InternalVariableDefine.DefaultValue><InArgument>["Hinge"]</InArgument></sac:InternalVariableDefine.DefaultValue>
        </sac:InternalVariableDefine>''',
    ).replace(
        '<FlowStep.Next><x:Reference>Second</x:Reference></FlowStep.Next>',
        '''</Sequence><FlowStep.Next><FlowDecision Condition="[SA.islayout]">
        <FlowDecision.True><FlowStep>
          <sac:SetVariableValue>
            <sac:SetVariableValue.VariableName><OutArgument>[HingePtCode]</OutArgument></sac:SetVariableValue.VariableName>
            <sac:SetVariableValue.VariableValue><InArgument>[hingeptcode &amp; "_Preview"]</InArgument></sac:SetVariableValue.VariableValue>
          </sac:SetVariableValue>
          <FlowStep.Next><x:Reference>Second</x:Reference></FlowStep.Next>
        </FlowStep></FlowDecision.True>
        <FlowDecision.False><x:Reference>Second</x:Reference></FlowDecision.False>
        </FlowDecision></FlowStep.Next>''',
    ).replace(
        '<InArgument>Top</InArgument>',
        '<InArgument>[HingePtCode &amp; "_Link"]</InArgument>',
    ).replace(
        '<sac:CreatePoint.AutoLinkCodes>',
        '<sac:CreatePoint.PointCodes><InArgument>[HingePtCode]</InArgument></sac:CreatePoint.PointCodes>'
        '<sac:CreatePoint.AutoLinkCodes>',
    )
    model = load_pkt(_package(tmp_path / "layout-codes.pkt", workflow))
    for context, label in ((None, "Hinge_Preview"), (SectionContext(station=10), "Hinge"), (None, "Hinge_Preview")):
        points, (link,) = model.generate_geometry(context=context)
        assert points[-1].code.value == label
        assert link.code.value == f"{label}_Link"
    with pytest.raises(UnsupportedPktError, match="Undefined PKT string variable"):
        load_pkt(_package(tmp_path / "invalid-code.pkt", workflow.replace(
            '[HingePtCode &amp; "_Link"]', '[Unknown]',
        )))


def test_assembly_retains_multiple_codes_at_shared_origin():
    from myalignment.assembly.codes import PointCode
    from myalignment.assembly.custom import CustomSubassemblyBuilder

    imported_geometry = (CustomSubassemblyBuilder().with_side(0)
                         .add_point(PointCode.EDGE, additional_codes=(PointCode.DAYLIGHT,))
                         .add_point(PointCode.EDGE, "2")
                         .add_link(0, 1, LinkCode.TOP).build())
    points, (link,) = AssemblyBuilder().add_center(imported_geometry).build().generate_cross_section()
    assert len(points) == 2
    assert points[0].codes == (PointCode.CENTERLINE, PointCode.EDGE, PointCode.DAYLIGHT)
    assert link.start.codes == (PointCode.EDGE, PointCode.DAYLIGHT)


@pytest.mark.parametrize(("dz", "side", "reverse", "expected_x"), [
    (3, 1, False, 16),
    (-3, 1, False, 16),
    (-3, 1, True, 4),
    (3, -1, False, 4),
    (-3, -1, True, 16),
])
def test_slope_and_delta_y_uses_vertical_change_and_direction(tmp_path, dz, side, reverse, expected_x):
    sac_side = '0, "Right"' if side > 0 else '1, "Left"'
    workflow = ACTIVITY.replace(
        'this:Subassembly.Width="7"',
        f'''this:Subassembly.Width="0.5" this:Subassembly.Side='[new EnumType({sac_side}, "Side")]' ''',
    ).replace('AutoLinkGeometryName="L1" Positioning="DeltaXAndDeltaY"',
              'AutoLinkGeometryName="L1" Positioning="SlopeAndDeltaY"').replace(
        '<InArgument x:Key="DeltaX1">[-Width]</InArgument>',
        f'<InArgument x:Key="Slope5">[{"-" if dz < 0 else ""}Math.Abs(width)]</InArgument>',
    ).replace(
        '<InArgument x:Key="DeltaY1">[-Width * 0.03]</InArgument>',
        f'<InArgument x:Key="DeltaY5">[{dz * 2} / Math.Abs(-2)]</InArgument>'
        f'<InArgument x:Key="ReverseSlopeDirection5">{reverse}</InArgument>',
    )
    model = load_pkt(_package(tmp_path / "slope-delta-y.pkt", workflow))
    points, (link,) = model.place_at(10, 2)
    assert (points[-1].x, points[-1].z) == pytest.approx((expected_x, 2 - 0.683 + dz))
    assert link.end is points[-1]
    with pytest.raises(ValueError, match="P2: SlopeAndDeltaY requires a nonzero slope"):
        model.with_params(Width=0).generate_geometry()


def test_surface_distance_decision_samples_world_position_and_short_circuits(tmp_path):
    from myalignment.assembly.section_context import SectionContext
    from myalignment.target.mapping import TargetMapping
    from myalignment.target.reference import TargetObjectType, TargetReference
    from myalignment.target.target_type import TargetType

    workflow = ACTIVITY.replace(
        '</x:Members>',
        '<x:Property Name="Ground" Type="InArgument(asw:SurfaceTarget)" /></x:Members>',
    ).replace(
        '<InArgument x:Key="DeltaX1">0</InArgument><InArgument x:Key="DeltaY1">-0.683</InArgument>',
        '<InArgument x:Key="DeltaX1">2</InArgument><InArgument x:Key="DeltaY1">1</InArgument>',
    ).replace(
        '<FlowStep.Next><x:Reference>Second</x:Reference></FlowStep.Next>',
        '''<FlowStep.Next><FlowDecision Condition="[Ground.IsValid AndAlso p1.DistanceToSurface(Ground) &gt; 0]">
             <FlowDecision.True><x:Reference>Second</x:Reference></FlowDecision.True>
           </FlowDecision></FlowStep.Next>''',
    )
    model = load_pkt(_package(tmp_path / "surface-decision.pkt", workflow))
    mapping = TargetMapping((
        TargetReference("Ground", TargetType.SURFACE, TargetObjectType.SURFACE, "EG"),
    ))
    assert len(model.generate_geometry()[1]) == 0  # Layout has no surface target.

    def context(ground):
        def sample(name, offset):
            assert name == "EG"
            assert offset == 8  # Placement origin 10, mirrored local point offset 2.
            return ground

        return SectionContext(
            station=40, base_elevation=100, surface_elevation_at=sample,
            surface_section_at=lambda name: (((0, ground), (20, ground)),),
        )

    for ground, link_count in ((103, 1), (104, 0), (105, 0)):
        points, links = model.place_at(10, 3, -1, mapping, context=context(ground))
        assert (points[0].x, points[0].z) == (8, 4)
        assert len(links) == link_count

    def unexpected_sample(name, offset):
        pytest.fail("DistanceToSurface must not sample an unavailable surface")

    missing = SectionContext(base_elevation=100, surface_elevation_at=unexpected_sample,
                             surface_section_at=lambda name: ())
    assert len(model.place_at(10, 3, -1, mapping, context=missing)[1]) == 0


def test_bench_decision_compares_aux_link_height_with_computed_threshold(tmp_path):
    workflow = ACTIVITY.replace(
        '<FlowStep.Next><x:Reference>Second</x:Reference></FlowStep.Next>',
        '''</Sequence><FlowStep.Next>
          <FlowDecision Condition="[Math.Abs(al1.YLength) &gt; (Width + 2 * 0.5)
                                     AndAlso AL1.XLength = 2 AndAlso AP1.Y &lt; P1.Y]">
            <FlowDecision.True><x:Reference>Second</x:Reference></FlowDecision.True>
          </FlowDecision>
        </FlowStep.Next>''',
    ).replace(
        '<FlowStep x:Name="Origin">', '<FlowStep x:Name="Origin"><Sequence>',
    ).replace(
        '</sac:CreatePoint>\n   </Sequence><FlowStep.Next>',
        '''</sac:CreatePoint>
          <sac:CreateAuxPoint PointNumber="AP1" FromPoint="P1" AutoLink="True"
                              AutoLinkGeometryName="AL1" Positioning="DeltaXAndDeltaY">
            <sac:CreateAuxPoint.Arguments>
              <InArgument x:Key="DeltaX1">2</InArgument>
              <InArgument x:Key="DeltaY1">[-Math.Abs(8)]</InArgument>
            </sac:CreateAuxPoint.Arguments>
          </sac:CreateAuxPoint>
        </Sequence><FlowStep.Next>''',
    )
    model = load_pkt(_package(tmp_path / "bench-decision.pkt", workflow))

    for width, expected_links in ((6, 1), (7, 0), (8, 0), (6, 1)):
        assembly = AssemblyBuilder().add_center(model.with_params(Width=width)).build()
        _, links = assembly.generate_cross_section()
        assert len(links) == expected_links

    with pytest.raises(UnsupportedPktError, match="Unknown PKT condition link"):
        load_pkt(_package(tmp_path / "unknown-link.pkt", workflow.replace("al1.YLength", "AL2.YLength")))


def test_executes_only_selected_workflow_path_across_many_decisions(tmp_path):
    decisions = []
    for threshold in range(1, 13):
        next_node = f"Decision{threshold + 1}" if threshold < 12 else "End"
        decisions.append(f'''
          <FlowDecision x:Name="Decision{threshold}" Condition="[Width &gt;= {threshold}]">
            <FlowDecision.True><FlowStep>
              <sac:CreatePoint PointNumber="P{threshold}" Positioning="DeltaXAndDeltaY">
                <sac:CreatePoint.Arguments>
                  <InArgument x:Key="DeltaX1">{threshold}</InArgument>
                  <InArgument x:Key="DeltaY1">0</InArgument>
                </sac:CreatePoint.Arguments>
              </sac:CreatePoint>
              <FlowStep.Next><x:Reference>{next_node}</x:Reference></FlowStep.Next>
            </FlowStep></FlowDecision.True>
            <FlowDecision.False><x:Reference>{next_node}</x:Reference></FlowDecision.False>
          </FlowDecision>''')
    workflow = ACTIVITY[:ACTIVITY.index(" <Flowchart>")] + """
      <Flowchart><Flowchart.StartNode><x:Reference>Decision1</x:Reference></Flowchart.StartNode>
      """ + "".join(decisions) + """
        <FlowStep x:Name="End">
          <sac:CreatePoint PointNumber="Origin" Positioning="DeltaXAndDeltaY">
            <sac:CreatePoint.Arguments>
              <InArgument x:Key="DeltaX1">0</InArgument><InArgument x:Key="DeltaY1">0</InArgument>
            </sac:CreatePoint.Arguments>
          </sac:CreatePoint>
        </FlowStep>
      </Flowchart></Activity>
      """
    model = load_pkt(_package(tmp_path / "many-decisions.pkt", workflow))
    for width in (7, 0, 12, 7):
        points, links = model.with_params(Width=width).generate_geometry()
        assert [point.x for point in points] == [*range(1, width + 1), 0]
        assert links == ()

    broken_workflow = workflow.replace(
        'PointNumber="P12" Positioning="DeltaXAndDeltaY"',
        'PointNumber="P12" Positioning="UnsupportedMode"',
    )
    model = load_pkt(_package(tmp_path / "conditional-unsupported.pkt", broken_workflow))
    with pytest.raises(UnsupportedPktError, match="UnsupportedMode"):
        model.with_params(Width=12).generate_geometry()


def test_decision_reads_numeric_locals_and_output_assignments_in_execution_order(tmp_path):
    workflow = ACTIVITY.replace(
        '</x:Members>',
        '<x:Property Name="Height2" Type="OutArgument(x:Double)" /></x:Members>',
    ).replace(
        '<Flowchart.StartNode>',
        '<Flowchart.Variables><Variable Name="Limit" x:TypeArguments="x:Double"/>'
        '</Flowchart.Variables><Flowchart.StartNode>',
    ).replace(
        '<FlowStep x:Name="Origin">',
        '<FlowStep x:Name="Origin"><Sequence>',
    ).replace(
        '<FlowStep.Next><x:Reference>Second</x:Reference></FlowStep.Next>',
        '''<sac:InternalVariableDefine VariableName="Limit" VariableType="Double">
          <sac:InternalVariableDefine.Variable><OutArgument>[Limit]</OutArgument></sac:InternalVariableDefine.Variable>
          <sac:InternalVariableDefine.DefaultValue><InArgument>[Width]</InArgument></sac:InternalVariableDefine.DefaultValue>
        </sac:InternalVariableDefine>
        <sac:SetOutputParameterValue>
          <sac:SetOutputParameterValue.OutputParammeter><OutArgument>[Height2]</OutArgument>
          </sac:SetOutputParameterValue.OutputParammeter>
          <sac:SetOutputParameterValue.Value><InArgument>[Height2 + Math.Abs(p1.Y) + Limit]</InArgument>
          </sac:SetOutputParameterValue.Value>
        </sac:SetOutputParameterValue>
        <sac:SetOutputParameterValue>
          <sac:SetOutputParameterValue.OutputParammeter><OutArgument>[Height2]</OutArgument>
          </sac:SetOutputParameterValue.OutputParammeter>
          <sac:SetOutputParameterValue.Value><InArgument>[Height2 * 2]</InArgument>
          </sac:SetOutputParameterValue.Value>
        </sac:SetOutputParameterValue>
        </Sequence><FlowStep.Next><FlowDecision Condition="[height2 &gt; limit + 8]">
          <FlowDecision.True><x:Reference>Second</x:Reference></FlowDecision.True>
        </FlowDecision></FlowStep.Next>''',
    ).replace('[-Width]</InArgument>', '[Height2]</InArgument>')
    model = load_pkt(_package(tmp_path / "output-decision.pkt", workflow))

    for width, expected in ((7, 15.366), (6, None), (8, 17.366), (7, 15.366)):
        points, links = model.with_params(Width=width).generate_geometry()
        if expected is None:
            assert len(points) == 1 and not links
        else:
            assert len(links) == 1
            assert points[-1].x == pytest.approx(expected)


@pytest.mark.parametrize("side", (1, -1))
def test_radius_daylight_rounding_preserves_tangency_codes_and_shape_boundary(tmp_path, side):
    from myalignment.assembly.section_context import SectionContext

    workflow = ACTIVITY.replace(
        '<x:Members>',
        '<x:Members><x:Property Name="Ground" Type="InArgument(asw:SurfaceTarget)" />',
    ).replace(
        '<FlowStep.Next><x:Reference>Second</x:Reference></FlowStep.Next>',
        '''<FlowStep.Next><FlowDecision Condition="[Not SA.IsLayout]">
             <FlowDecision.True><x:Reference>Round</x:Reference></FlowDecision.True>
           </FlowDecision></FlowStep.Next>''',
    ).replace(
        '</Flowchart>',
        '''<FlowStep x:Name="Round"><Sequence>
          <sac:CreateAuxPoint PointNumber="AP1" FromPoint="P1" Positioning="SlopeToSurface"
                              AutoLink="True" AutoLinkGeometryName="AL1">
            <sac:CreateAuxPoint.Arguments>
              <InArgument x:Key="Slope3">1</InArgument>
              <InArgument x:Key="SurfaceTarget3">[Ground]</InArgument>
              <InArgument x:Key="DeltaXForLayout3">5</InArgument>
            </sac:CreateAuxPoint.Arguments>
          </sac:CreateAuxPoint>
          <sac:RoundDayLightActivity LinkNumber="LArc" DayLightLink="AL1" RoundOption="ArcRounding"
                                    StartPointName="P2" EndPointName="P3" Surface="[Ground]" Tessellation="4">
            <sac:RoundDayLightActivity.Arguments>
              <InArgument x:Key="RoundBy">ByRadius</InArgument>
              <InArgument x:Key="RoundParameter">[Width]</InArgument>
            </sac:RoundDayLightActivity.Arguments>
            <sac:RoundDayLightActivity.StartPointCodes><InArgument>Hinge</InArgument></sac:RoundDayLightActivity.StartPointCodes>
            <sac:RoundDayLightActivity.EndPointCodes><InArgument>Daylight</InArgument></sac:RoundDayLightActivity.EndPointCodes>
            <sac:RoundDayLightActivity.LinkCodes><InArgument>Top</InArgument><InArgument>Datum</InArgument></sac:RoundDayLightActivity.LinkCodes>
          </sac:RoundDayLightActivity>
          <sac:CreateLink LinkNumber="L1" StartPoint="P1" EndPoint="P2" />
          <sac:CreateLink LinkNumber="L2" StartPoint="P3" EndPoint="P1" />
          <sac:CreateShape ShapeNumber="S1" Links="L1,LArc,L2">
            <sac:CreateShape.ShapeCodes><InArgument>Subbase</InArgument></sac:CreateShape.ShapeCodes>
          </sac:CreateShape>
        </Sequence></FlowStep></Flowchart>''',
    ).replace('x:Name="Second"', 'x:Name="Unused"').replace(
        '<InArgument x:Key="DeltaY1">-0.683</InArgument>', '<InArgument x:Key="DeltaY1">0</InArgument>',
    )
    model = load_pkt(_package(tmp_path / "round-daylight.pkt", workflow)).with_params(Width=2)
    context = SectionContext(base_elevation=99, surface_section_at=lambda name: (((-20, 104), (30, 104)),))
    points, links = model.place_at(10, 1, side, context=context)
    assert len(points) == len(links) == 6
    assert all(link.shape_code.value == "Subbase" for link in links)
    arc = links[:4]
    assert all(link.codes == (LinkCode.TOP, LinkCode.DATUM) for link in arc)
    assert (arc[0].start.code.value, arc[-1].end.code.value) == ("Hinge", "Daylight")
    tangent = 2 * (2 ** 0.5 - 1)
    start_x = 4 - tangent / 2 ** 0.5
    end_x = 4 + tangent
    assert (arc[0].start.x, arc[0].start.z) == pytest.approx((10 + side * start_x, 1 + start_x))
    assert (arc[-1].end.x, arc[-1].end.z) == pytest.approx((10 + side * end_x, 5))
    for point in points[1:]:
        assert ((point.x - (10 + side * end_x)) ** 2 + (point.z - 3) ** 2) ** 0.5 == pytest.approx(2)
    with pytest.raises(ValueError, match="cannot fit its radius"):
        model.with_params(Width=20).place_at(10, 1, side, context=context)


def test_pkt_round_and_nested_if_match_sac_numeric_expressions(tmp_path):
    workflow = ACTIVITY.replace(
        '[-Width]</InArgument>',
        '[If(Math.Round(Width, 2) = 2.68, 11, If(Math.Round(Width, 1) = -2.2, 22, 1 / 0))]</InArgument>',
    ).replace('this:Subassembly.Width="7"', 'this:Subassembly.Width="2.675"')
    model = load_pkt(_package(tmp_path / "round-if.pkt", workflow))

    assert model.generate_geometry()[0][-1].x == 11
    assert model.with_params(Width=-2.25).generate_geometry()[0][-1].x == 22
    with pytest.raises(ValueError, match="division by zero"):
        model.with_params(Width=4).generate_geometry()

    invalid = workflow.replace('Math.Round(Width, 2)', 'Math.Round(Width, 16)')
    with pytest.raises(ValueError, match="integer precision from 0 to 15"):
        load_pkt(_package(tmp_path / "invalid-round.pkt", invalid))


def test_pkts_apply_aor_before_building_dependent_points(tmp_path):
    from myalignment.assembly.parameter.superelevation_binding import SuperelevationBinding
    from myalignment.assembly.section_context import SectionContext

    workflow = ACTIVITY.replace(
        'this:Subassembly.Width="7"', 'this:Subassembly.Width="2"',
    ).replace(
        'FromPoint="P1" AutoLink="True"', 'FromPoint="P1" AutoLink="True" ApplyAOR="True"',
    ).replace(
        '[-Width]</InArgument>', '[Width]</InArgument>',
    ).replace(
        '[-Width * 0.03]</InArgument>', '1</InArgument>',
    ).replace(
        '>-0.683</InArgument>', '>0</InArgument>',
    ).replace(
        '<FlowStep.Next><x:Reference>Second</x:Reference></FlowStep.Next>',
        '''<FlowStep.Next><FlowDecision Condition="[Not SA.IsLayout]">
             <FlowDecision.True><x:Reference>Second</x:Reference></FlowDecision.True>
           </FlowDecision></FlowStep.Next>''',
    ).replace(
        '   </Sequence>',
        '''    <sac:CreatePoint PointNumber="P3" FromPoint="P2" Positioning="DeltaXAndDeltaY"
                             ApplyAOR="False" AutoLink="True" AutoLinkGeometryName="L2">
            <sac:CreatePoint.Arguments>
              <InArgument x:Key="DeltaX1">1</InArgument>
              <InArgument x:Key="DeltaY1">0</InArgument>
            </sac:CreatePoint.Arguments>
          </sac:CreatePoint>
        </Sequence>''',
        1,
    )
    context = SectionContext(station=15)
    model = load_pkt(_package(tmp_path / "apply-aor.pkt", workflow))
    points, links = model.generate_geometry(context=context)
    assert [(point.x, point.z) for point in points] == [(0, 0), (2, 1), (3, 1)]
    assert points[1].apply_aor is True
    assert points[2].apply_aor is False
    rotated = model.with_superelevation(SuperelevationBinding(default_slope=0.75))
    points, links = rotated.place_at(10, 5, -1, context=context)
    assert [coord for point in points for coord in (point.x, point.z)] == pytest.approx([10, 5, 9, 7, 8, 7])
    assert links[0].end is points[1] and links[1].start is points[1]
    assert points[1].apply_aor is False


def test_natm_curves_subdivide_and_form_closed_shape(tmp_path):
    workflow = ACTIVITY[:ACTIVITY.index(" <x:Members>")] + """
    <x:Members><x:Property Name="Width" Type="InArgument(x:Int32)" /></x:Members>
    <Flowchart><Flowchart.StartNode><FlowStep><Sequence>
      <sac:CreatePoint PointNumber="P1" Positioning="DeltaXAndDeltaY">
        <sac:CreatePoint.Arguments>
          <InArgument x:Key="DeltaX1">-1</InArgument><InArgument x:Key="DeltaY1">0</InArgument>
        </sac:CreatePoint.Arguments>
      </sac:CreatePoint>
      <sac:CreatePoint PointNumber="P2" Positioning="DeltaXAndDeltaY">
        <sac:CreatePoint.Arguments>
          <InArgument x:Key="DeltaX1">1</InArgument><InArgument x:Key="DeltaY1">0</InArgument>
        </sac:CreatePoint.Arguments>
      </sac:CreatePoint>
      <sac:CreateAuxPoint PointNumber="AP1" Positioning="DeltaXAndDeltaY">
        <sac:CreateAuxPoint.Arguments>
          <InArgument x:Key="DeltaX1">0</InArgument><InArgument x:Key="DeltaY1">1</InArgument>
        </sac:CreateAuxPoint.Arguments>
      </sac:CreateAuxPoint>
      <sac:CreateCurve LinkNumber="L1" StartPoint="P1" EndPoint="P2"
                       CreationType="Arc3Points" NoIncrements="[Width]">
        <sac:CreateCurve.Arguments><InArgument x:Key="ArcPoint2">AP1</InArgument></sac:CreateCurve.Arguments>
      </sac:CreateCurve>
      <sac:CreateAuxPoint PointNumber="AP2" Positioning="DeltaXAndDeltaY">
        <sac:CreateAuxPoint.Arguments>
          <InArgument x:Key="DeltaX1">0</InArgument><InArgument x:Key="DeltaY1">0</InArgument>
        </sac:CreateAuxPoint.Arguments>
      </sac:CreateAuxPoint>
      <sac:CreatePoint PointNumber="P3" FromPoint="AP2" Positioning="AngleAndDistance">
        <sac:CreatePoint.Arguments>
          <scg:Dictionary xmlns:scg="clr-namespace:System.Collections.Generic;assembly=mscorlib">
            <x:Null x:Key="AngleReferencePoint8" />
            <InArgument x:Key="Angle8">-90</InArgument><InArgument x:Key="Distance8">1</InArgument>
          </scg:Dictionary>
        </sac:CreatePoint.Arguments>
      </sac:CreatePoint>
      <sac:CreateCurve LinkNumber="L2" StartPoint="P2" EndPoint="P3"
                       CreationType="ArcGeneral" NoIncrements="2">
        <sac:CreateCurve.Arguments><InArgument x:Key="CenterPoint">AP2</InArgument></sac:CreateCurve.Arguments>
      </sac:CreateCurve>
      <sac:CreateAuxLink LinkNumber="AL1" StartPoint="P1" EndPoint="P2" />
      <sac:CreateAuxLink LinkNumber="AL2" StartPoint="AP1" EndPoint="P3" />
      <sac:AuxIntersection CreationType="IntersectionTwoLinks" PointNumber="AP3" Index="0">
        <sac:AuxIntersection.Arguments>
          <InArgument x:Key="FirstLink1">AL1</InArgument><InArgument x:Key="SecondLink1">AL2</InArgument>
        </sac:AuxIntersection.Arguments>
      </sac:AuxIntersection>
      <sac:CreatePoint PointNumber="P4" FromPoint="AP3" Positioning="DeltaXAndDeltaY">
        <sac:CreatePoint.Arguments>
          <InArgument x:Key="DeltaX1">0</InArgument><InArgument x:Key="DeltaY1">0</InArgument>
        </sac:CreatePoint.Arguments>
      </sac:CreatePoint>
      <sac:LinkIntersection CreationType="IntersectionTwoLinks" PointNumber="P5" Index="0">
        <sac:LinkIntersection.Arguments>
          <InArgument x:Key="FirstLink1">L1</InArgument><InArgument x:Key="SecondLink1">AL2</InArgument>
        </sac:LinkIntersection.Arguments>
      </sac:LinkIntersection>
      <sac:CreateLink LinkNumber="L3" StartPoint="P3" EndPoint="P1" />
      <sac:CreateShape ShapeNumber="S1" Links="L1,L2,L3" />
      <Flowchart><Flowchart.StartNode><x:Null /></Flowchart.StartNode></Flowchart>
    </Sequence></FlowStep></Flowchart.StartNode></Flowchart></Activity>
    """
    model = load_pkt(_package(tmp_path / "natm-curves.pkt", workflow))
    assert type(model.get_param("Width")) is int
    for segments in (1, 2, 6):
        points, links = model.with_params(Width=segments).generate_geometry()
        assert len(links) == segments + 3
        assert (points[-2].x, points[-2].z) == pytest.approx((0, 0))
        assert (points[-1].x, points[-1].z) == pytest.approx((0, 1))
        assert all(link.shape_code.value == "S1" for link in links)
        assert all(a.end is b.start for a, b in zip(links, (*links[1:], links[0])))
        if segments > 1:
            middle = links[segments // 2 - 1].end
            assert (middle.x, middle.z) == pytest.approx((0, 1))
        assert (links[segments].end.x, links[segments].end.z) == pytest.approx((2**-0.5, -2**-0.5))
    with pytest.raises(ValueError, match="subdivision count must be an integer"):
        model.with_params(Width=2.5).generate_geometry()


def test_legacy_pkt_switch_uses_cant_and_explicit_external_input(tmp_path):
    from myalignment.assembly.parameter.cant_binding import CantBinding

    workflow = ACTIVITY.replace(
        'this:Subassembly.Width="7"',
        """this:Subassembly.Width="7" this:Subassembly.Side='[new EnumType(-1, "None")]'""",
    ).replace(
        '<Flowchart.StartNode>',
        '<Flowchart.Variables><Variable Name="Pivot" x:TypeArguments="x:Int32"/>'
        '<Variable Name="Mode" x:TypeArguments="x:String"/></Flowchart.Variables><Flowchart.StartNode>',
    ).replace(
        '<FlowStep x:Name="Origin">',
        '''<FlowStep x:Name="Origin"><Sequence>
        <sac:InternalVariableDefine VariableName="Pivot" VariableType="Integer">
          <sac:InternalVariableDefine.Variable><OutArgument>[Pivot]</OutArgument></sac:InternalVariableDefine.Variable>
          <sac:InternalVariableDefine.DefaultValue><InArgument>[Cant.PivotType]</InArgument></sac:InternalVariableDefine.DefaultValue>
        </sac:InternalVariableDefine>
        <sac:InternalVariableDefine VariableName="Mode" VariableType="String">
          <sac:InternalVariableDefine.Variable><OutArgument>[Mode]</OutArgument></sac:InternalVariableDefine.Variable>
          <sac:InternalVariableDefine.DefaultValue><InArgument>[If(Pivot=-1,"Low",If(Pivot=0,"Center","High"))]</InArgument></sac:InternalVariableDefine.DefaultValue>
        </sac:InternalVariableDefine>''',
    ).replace(
        '<FlowStep.Next><x:Reference>Second</x:Reference></FlowStep.Next>',
        '''</Sequence><FlowStep.Next><FlowSwitch Expression="[Mode]" x:TypeArguments="x:String">
          <x:Reference x:Key="Low">Second</x:Reference>
          <x:Reference x:Key="Center">Second</x:Reference>
        </FlowSwitch></FlowStep.Next>''',
    ).replace(
        '[-Width]</InArgument>', '[Width * SubBallastSlope]</InArgument>',
    ).replace(
        '[-Width * 0.03]</InArgument>',
        '[If(Cant.IsDefined,Math.Asin(Cant.RightRailDeltaElevation / Width) * 180 / Math.PI,0)]</InArgument>',
    )
    path = _package(tmp_path / "legacy-cant.pkt", workflow)
    with pytest.raises(UnsupportedPktError, match="SubBallastSlope"):
        load_pkt(path)
    with pytest.raises(ValueError, match="conflicting"):
        load_pkt(path, external_inputs={"width": 2})

    model = load_pkt(path, external_inputs={"SubBallastSlope": 0.02})
    assert model.side == 0
    end = model.generate_geometry()[1][0].end
    assert (end.x, end.z) == pytest.approx((0.14, -0.683))
    end = model.with_cant(CantBinding(default_cant=140)).generate_geometry()[1][0].end
    assert end.z == pytest.approx(-0.683 + 0.5729673448571527)


def test_offset_decision_uses_local_value_or_reports_unavailable_target(tmp_path):
    from myalignment.assembly.section_context import SectionContext
    from myalignment.target.mapping import TargetMapping
    from myalignment.target.reference import TargetObjectType, TargetReference
    from myalignment.target.target_type import TargetType

    workflow = ACTIVITY.replace(
        'this:Subassembly.Width="7"',
        '''this:Subassembly.Width="7"
        this:Subassembly.Edge='[new PreviewOffsetTarget("Edge", True, 3)]' ''',
    ).replace(
        '</x:Members>',
        '<x:Property Name="Edge" Type="InArgument(asw:OffsetTarget)" /></x:Members>',
    ).replace(
        '<FlowStep.Next><x:Reference>Second</x:Reference></FlowStep.Next>',
        '''<FlowStep.Next><FlowDecision Condition="[Edge.Offset &gt; 2 OrElse Edge.Offset &lt; -2]">
        <FlowDecision.True><x:Reference>Second</x:Reference></FlowDecision.True>
        </FlowDecision></FlowStep.Next>''',
    )
    model = load_pkt(_package(tmp_path / "offset-decision.pkt", workflow))
    assert len(model.generate_geometry()[1]) == 1
    mapping = TargetMapping((
        TargetReference("Edge", TargetType.OFFSET, TargetObjectType.ALIGNMENT, "TrackAxis"),
    ))
    for offset, count in ((7, 1), (8, 0), (10, 0), (12, 0), (13, 1)):
        context = SectionContext(station=25, target_offsets={"TrackAxis": offset})
        _, links = model.place_at(10, 0, -1, target_mapping=mapping, context=context)
        assert len(links) == count
    with pytest.raises(ValueError, match="Edge: PKT condition requires a valid offset target"):
        model.generate_geometry(context=SectionContext())


def test_cant_acos_expression_and_slope_intersection(tmp_path):
    from math import acos, degrees

    from myalignment.assembly.parameter.cant_binding import CantBinding
    from myalignment.assembly.section_context import SectionContext
    from myalignment.cant.curve import CantCriticalStation, CantCurve

    workflow = ACTIVITY.replace(
        '>-0.683</InArgument>',
        '>[Math.Acos((Math.Abs(Cant.LeftRailDeltaElevation) + Math.Abs(Cant.RightRailDeltaElevation))/Width)*180/Math.PI]</InArgument>',
    ).replace(
        '[-Width * 0.03]</InArgument>', '0</InArgument>',
    ).replace(
        '   </Sequence>',
        '''    <sac:CreatePoint PointNumber="P3" FromPoint="P1" Positioning="DeltaXAndDeltaY">
            <sac:CreatePoint.Arguments>
              <InArgument x:Key="DeltaX1">0</InArgument>
              <InArgument x:Key="DeltaY1">[1+L1.Slope]</InArgument>
            </sac:CreatePoint.Arguments>
          </sac:CreatePoint>
          <sac:LinkIntersection PointNumber="P4" CreationType="IntersectionLinkPointSlope" Index="0">
            <sac:LinkIntersection.Arguments>
              <InArgument x:Key="IntersectionLinkPointSlope_FirstLink">L1</InArgument>
              <InArgument x:Key="IntersectionLinkPointSlope_Point">P3</InArgument>
              <InArgument x:Key="IntersectionLinkPointSlope_ReverseSlope">True</InArgument>
              <InArgument x:Key="Slope2">-1</InArgument>
            </sac:LinkIntersection.Arguments>
          </sac:LinkIntersection>
        </Sequence>''',
        1,
    )
    model = load_pkt(_package(tmp_path / "cant-acos.pkt", workflow))
    assert (model.generate_geometry()[0][-1].x, model.generate_geometry()[0][-1].z) == pytest.approx((-1, 90))
    curve = CantCurve(start_station=0, end_station=20, critical_stations=(
        CantCriticalStation(0, 0), CantCriticalStation(20, 0.14),
    ))
    bound = model.with_cant(CantBinding(cant_curves=(curve,)))
    for station, cant in ((0, 0), (10, 0.07), (20, 0.14)):
        points, _ = bound.generate_geometry(context=SectionContext(station=station))
        assert (points[-1].x, points[-1].z) == pytest.approx((-1, degrees(acos(cant / 7))))
