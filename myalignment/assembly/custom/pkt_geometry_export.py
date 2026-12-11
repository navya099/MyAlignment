"""Export coded linear cross-section geometry as an independent PKT."""
from __future__ import annotations

from pathlib import Path
import re
from uuid import uuid4
from xml.dom import minidom
from xml.etree import ElementTree as ET
from xml.parsers.expat import ExpatError
from zipfile import BadZipFile

from ._pkt_geometry import PktWorkflowSubassembly, PktSubassembly
from .custom_subassembly import CustomSubassembly
from .pkt import UnsupportedPktError, _formula, _open_package, _package_parts, _xml_bytes
from .pkt_export import _DEFAULT_NS, _DEFAULT_PREFIX, _elements, _write_package
from ..parameter.parameter_type import ParameterType

_PROPERTIES = {"Geometry", "SubassemblyErrorCenter", "SubassemblyRunMode", "Side"}
_NAMESPACES = {
    "xmlns:x": "http://schemas.microsoft.com/winfx/2006/xaml",
    "xmlns:this": "clr-namespace:",
    "xmlns:maSac": "clr-namespace:Autodesk.SubassemblyComposer.ActivityLibrary;assembly=Subassembly.ActivityLibrary",
    "xmlns:scg": "clr-namespace:System.Collections.Generic;assembly=mscorlib",
    "xmlns:av": "http://schemas.microsoft.com/winfx/2006/xaml/presentation",
    "xmlns:sap": "http://schemas.microsoft.com/netfx/2009/xaml/activities/presentation",
    "xmlns:mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
}
_ACTIVITY_BASE = {
    "Geometry": "[Geometry]",
    "SubassemblyErrorCenter": "[SubassemblyErrorCenter]",
    "SubassemblyRunMode": "[SubassemblyRunMode]",
    "ShowErrors": "True",
}


def _add(doc, parent, tag, text=None, **attributes):
    child = doc.createElement(tag)
    for key, value in attributes.items():
        child.setAttribute(key, value)
    if text is not None:
        child.appendChild(doc.createTextNode(text))
    parent.appendChild(child)
    return child


def _only(node, tag):
    matches = node.getElementsByTagName(tag)
    if len(matches) != 1:
        raise UnsupportedPktError(f"Expected one PKT template element {tag}")
    return matches[0]


def _clear(node):
    for child in list(node.childNodes):
        node.removeChild(child)


def _codes(doc, activity, prop, primary, additional):
    node = _add(doc, activity, activity.tagName + "." + prop)
    values = _add(doc, node, "scg:List", **{"x:TypeArguments": "InArgument(x:String)"})
    for code in (primary, *additional):
        label = code.value
        if not isinstance(label, str) or not label.strip() or label.startswith(("[", "{")):
            raise UnsupportedPktError(f"Unsupported PKT code {label!r}")
        _add(doc, values, "InArgument", label, **{"x:TypeArguments": "x:String"})


def _catalog(doc, class_name, stem, parameters):
    tool = _only(doc, "Tool")
    for node in doc.getElementsByTagName("ItemID"):
        node.setAttribute("idValue", "{" + str(uuid4()) + "}")
    tool.setAttribute("Name", class_name)
    name = _only(tool, "ItemName")
    _clear(name)
    name.appendChild(doc.createTextNode(class_name))
    entry = _only(tool, "DotNetClass")
    _clear(entry)
    entry.appendChild(doc.createTextNode("Subassembly." + class_name))
    entry.setAttribute("Assembly", stem + ".xaml")
    params = _only(tool, "Params")
    _clear(params)
    for key, value in parameters.items():
        _add(doc, params, key, str(value), DataType="double", TypeInfo="16",
             DisplayName=key, Description=key)


def _shape_links(definition, shape):
    """Order each validated boundary ring independently."""
    remaining = list(shape.link_indices)
    ordered = []
    while remaining:
        first = remaining.pop(0)
        ordered.append(first)
        start, vertex = definition.links[first].start_index, definition.links[first].end_index
        while vertex != start:
            index = next(i for i in remaining if vertex in
                         (definition.links[i].start_index, definition.links[i].end_index))
            remaining.remove(index)
            link = definition.links[index]
            vertex = link.end_index if link.start_index == vertex else link.start_index
            ordered.append(index)
    return [f"L{index + 1}" for index in ordered]


def _view_state(doc, owner, entries):
    state = _add(doc, owner, "sap:WorkflowViewStateService.ViewState")
    values = _add(doc, state, "scg:Dictionary", **{"x:TypeArguments": "x:String, x:Object"})
    for tag, key, value in entries:
        _add(doc, values, tag, value, **{"x:Key": key})


def _workflow(doc, definition, parameters):
    root = doc.documentElement
    for attribute, namespace in _NAMESPACES.items():
        if root.hasAttribute(attribute) and root.getAttribute(attribute) != namespace:
            raise UnsupportedPktError(f"Unexpected PKT template namespace {attribute}")
        root.setAttribute(attribute, namespace)
    ignorable = root.getAttribute("mc:Ignorable").split()
    if "sap" not in ignorable:
        root.setAttribute("mc:Ignorable", " ".join((*ignorable, "sap")))
    members = _only(doc, "x:Members")
    if {node.getAttribute("Name") for node in _elements(members)} & _PROPERTIES != _PROPERTIES:
        raise UnsupportedPktError("PKT template is missing standard workflow inputs")
    for child in _elements(members):
        if child.getAttribute("Name") not in _PROPERTIES:
            members.removeChild(child)
    for attribute in list(root.attributes.values()):
        if attribute.namespaceURI == _DEFAULT_NS and attribute.localName.startswith(_DEFAULT_PREFIX):
            root.removeAttributeNode(attribute)
    root.setAttributeNS(_DEFAULT_NS, "this:Subassembly.Side", '[new EnumType(-1, "None", "Side")]')
    for key, value in parameters.items():
        _add(doc, members, "x:Property", Name=key, Type="InArgument(x:Double)")
        root.setAttributeNS(_DEFAULT_NS, "this:Subassembly." + key, str(value))

    charts = [child for child in _elements(root) if child.tagName == "Flowchart"]
    if len(charts) != 1:
        raise UnsupportedPktError("Expected a Subassembly Composer root Flowchart")
    chart = charts[0]
    variables = [variable.cloneNode(True) for child in _elements(chart)
                 if child.tagName == "Flowchart.Variables" for variable in _elements(child)
                 if variable.tagName == "Variable" and variable.getAttribute("Modifiers") == "ReadOnly"
                 and variable.getAttribute("x:TypeArguments") == "asw:EnumType"]
    _clear(chart)
    if variables:
        collection = _add(doc, chart, "Flowchart.Variables")
        for variable in variables:
            collection.appendChild(variable)
    total = len(definition.points) + len(definition.links) + len(definition.shapes)
    chart.setAttribute("sap:VirtualizedContainerService.HintSize", f"614,{max(636, 150 + total * 62)}")
    _view_state(doc, chart, (
        ("x:Boolean", "IsExpanded", "False"),
        ("av:Point", "ShapeLocation", "270,2.5"),
        ("av:Size", "ShapeSize", "60,75"),
        ("av:PointCollection", "ConnectorLocation", "300,77.5 300,119"),
    ))
    start = _add(doc, chart, "Flowchart.StartNode")
    _add(doc, start, "x:Reference", "__ReferenceID0")
    step = _add(doc, chart, "FlowStep", **{"x:Name": "__ReferenceID0"})
    activity_id = 0

    def activity(tag, name, **attrs):
        nonlocal step, activity_id
        if activity_id:
            step = _add(doc, _add(doc, step, "FlowStep.Next"), "FlowStep",
                        **{"x:Name": f"__ReferenceID{activity_id}"})
        activity_id += 1
        y = 119 + (activity_id - 1) * 62
        state = [("av:Point", "ShapeLocation", f"200,{y}"), ("av:Size", "ShapeSize", "200,22")]
        if activity_id < total:
            state.append(("av:PointCollection", "ConnectorLocation", f"300,{y+22} 300,{y+62}"))
        _view_state(doc, step, state)
        node = _add(doc, step, "maSac:" + tag, DisplayName=name, ActivityId=str(activity_id),
                    **_ACTIVITY_BASE, **attrs, **{"sap:VirtualizedContainerService.HintSize": "200,22"})
        return node

    for i, point in enumerate(definition.points, 1):
        node = activity("CreatePoint", f"P{i}", PointNumber=f"P{i}", Positioning="DeltaXAndDeltaY",
                        FromPoint="{x:Null}", Side="[Side]",
                        ApplyAOR="True" if point.apply_aor else "False", AutoLink="False")
        args = _add(doc, node, "maSac:CreatePoint.Arguments")
        for key, expr in (("DeltaX1", point.x_expr), ("DeltaY1", point.z_expr)):
            formula = _formula(expr, parameters)
            _add(doc, args, "InArgument", f"[{formula}]", **{"x:Key": key, "x:TypeArguments": "x:Double"})
        _codes(doc, node, "PointCodes", point.code, point.additional_codes)

    for i, link in enumerate(definition.links, 1):
        node = activity("CreateLink", f"L{i}", LinkNumber=f"L{i}", IsEnabled="True", ApplyAOR="False",
                        StartPoint=f"P{link.start_index + 1}", EndPoint=f"P{link.end_index + 1}")
        _codes(doc, node, "LinkCodes", link.code, link.additional_codes)

    for i, shape in enumerate(definition.shapes, 1):
        links = _shape_links(definition, shape)
        node = activity("CreateShape", f"S{i}", ShapeNumber=f"S{i}", Links=",".join(links))
        names = _add(doc, node, "maSac:CreateShape.ComponentNames")
        for link in links:
            _add(doc, names, "x:String", link)
        _codes(doc, node, "ShapeCodes", shape.shape_code, shape.additional_codes)

    for step_index in range(1, total):
        _add(doc, chart, "x:Reference", f"__ReferenceID{step_index}")
    for node in doc.getElementsByTagName("*"):
        if node.tagName in {"maSac:CreatePoint", "maSac:CreateLink", "maSac:CreateShape"}:
            _view_state(doc, node, (("x:Boolean", "IsExpanded", "True"),))


def export_subassembly_pkt(
    subassembly: CustomSubassembly, template: str | Path, destination: str | Path, *,
    class_name: str, member: str | None = None,
) -> None:
    """Export a centered CustomSubassembly with point/link/shape codes and numeric inputs."""
    template, destination = Path(template), Path(destination)
    if template.resolve() == destination.resolve():
        raise ValueError("PKT export requires a destination distinct from its template")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", class_name):
        raise ValueError("class_name must be an ASCII identifier")
    if subassembly.side != 0 or subassembly.has_station_binding:
        raise UnsupportedPktError("Only centered PKT geometry without station bindings is supported")
    if isinstance(subassembly, PktWorkflowSubassembly) or (
        isinstance(subassembly, PktSubassembly) and (subassembly.operations or subassembly.pkt_targets)
    ):
        raise UnsupportedPktError("Exporting PKT reference geometry and targets is unsupported")
    definition = subassembly.geometry_def
    if definition is None or any(
        link.shape_code is not None and not any(i in shape.link_indices for shape in definition.shapes)
        for i, link in enumerate(definition.links)
    ):
        raise UnsupportedPktError("Define shape boundaries explicitly to export their codes")
    parameters = {}
    for param in subassembly.param_set:
        if (param.param_type is not ParameterType.INPUT or type(param.current) not in (int, float)
                or param.name in _PROPERTIES or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", param.name)
                or param.min_value is not None or param.max_value is not None or param.options):
            raise UnsupportedPktError(f"Unsupported PKT input {param.name!r}")
        parameters[param.name] = param.current
    subassembly.generate_geometry()
    try:
        with _open_package(template, member) as source:
            _, atc, xaml = _package_parts(source)
            if any(entry.lower().endswith(".dll") for entry in source.namelist()):
                raise UnsupportedPktError("Use a Subassembly Composer template without a compiled DLL")
            if (len(set(source.namelist())) != len(source.namelist())
                    or atc != Path(atc).name or xaml != Path(xaml).name
                    or Path(atc).stem != Path(xaml).stem):
                raise UnsupportedPktError("Expected unique template parts with a shared ATC/XAML name")
            stem = uuid4().hex
            with minidom.parseString(_xml_bytes(source, atc)) as catalog:
                with minidom.parseString(_xml_bytes(source, xaml)) as workflow:
                    _catalog(catalog, class_name, stem, parameters)
                    _workflow(workflow, definition, parameters)
                    updated = {atc: catalog.toxml(encoding="utf-8"), xaml: workflow.toxml(encoding="utf-8")}
            _write_package(source, destination, updated, old_stem=Path(atc).stem, new_stem=stem)
    except (BadZipFile, ET.ParseError, ExpatError, SyntaxError) as error:
        raise ValueError(f"Invalid PKT template or formula: {error}") from error
