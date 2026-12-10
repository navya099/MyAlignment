"""Import supported Subassembly Composer PKT cross sections."""
from __future__ import annotations

import ast
from dataclasses import replace
from contextlib import contextmanager
from enum import Enum
from functools import lru_cache
from io import BytesIO
import math
from pathlib import Path, PurePosixPath
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from myalignment.assembly.codes import LinkCode, PointCode, ShapeCode
from myalignment.assembly.custom._pkt_geometry import PktIntersection, PktPosition, PktSubassembly, PktTarget
from myalignment.assembly.custom.builder import CustomSubassemblyBuilder
from myalignment.assembly.custom.custom_subassembly import CustomSubassembly
from myalignment.assembly.parameter.parameter import Parameter
from myalignment.assembly.parameter.parameter_set import ParameterSet
from myalignment.assembly.parameter.parameter_type import ParameterType
from myalignment.target.target_type import TargetType

_X = "{http://schemas.microsoft.com/winfx/2006/xaml}"
_WF = "{http://schemas.microsoft.com/netfx/2009/xaml/activities}"
_SAC = "{clr-namespace:Autodesk.SubassemblyComposer.ActivityLibrary;assembly=Subassembly.ActivityLibrary}"
_DEFAULT = "{clr-namespace:}Subassembly."
_DESIGN = (
    "{http://schemas.microsoft.com/netfx/2009/xaml/activities/presentation}",
    "{http://schemas.microsoft.com/netfx/2010/xaml/activities/debugger}",
)
_NULL = (None, "", "{x:Null}")
_MAX_MEMBER_SIZE = 8 * 1024 * 1024


class UnsupportedPktError(ValueError):
    """The PKT uses Civil 3D behavior outside the supported XAML subset."""


def _read(archive, member):
    if archive.getinfo(member).file_size > _MAX_MEMBER_SIZE:
        raise ValueError(f"PKT member exceeds the supported size: {member}")
    return archive.read(member)


def _unique_member(archive, suffix, requested=None):
    matches = [name for name in archive.namelist() if name.lower().endswith(suffix)
               and (requested is None or requested in (name, PurePosixPath(name).name))]
    if len(matches) != 1:
        raise ValueError(f"Expected one {suffix} member matching {requested!r}, found {len(matches)}")
    return matches[0]


def _xml_bytes(archive, member):
    data = _read(archive, member)
    if b"<!DOCTYPE" in data.replace(b"\0", b"").upper():
        raise ValueError("PKT XML document types are unsupported")
    return data


@contextmanager
def _open_package(path, member):
    with ZipFile(path) as archive:
        if member is not None or Path(path).suffix.lower() == ".zip":
            selected = _unique_member(archive, ".pkt", member)
            with ZipFile(BytesIO(_read(archive, selected))) as package:
                yield package
        else:
            yield archive


def _package_parts(archive):
    catalog_member = _unique_member(archive, ".atc")
    catalog = ET.fromstring(_xml_bytes(archive, catalog_member))
    tools = catalog.findall("./Tools/Tool")
    if len(tools) != 1:
        raise UnsupportedPktError("Expected one tool in the PKT catalog")
    tool = tools[0]
    name = tool.get("Name") or tool.findtext("Properties/ItemName")
    if not name or not name.strip():
        raise ValueError("PKT catalog tool is unnamed")
    units = tool.findtext("Data/Units")
    if units != "m":
        raise UnsupportedPktError(f"{name}: unsupported PKT units {units!r}")
    if not any(item.lower().endswith(".xaml") for item in archive.namelist()):
        class_name = tool.findtext("Data/AeccDbSubassembly/DotNetClass", name)
        raise UnsupportedPktError(f"{class_name}: compiled PKT has no Subassembly Composer XAML")
    return name, catalog_member, _unique_member(archive, ".xaml")


def _children(node):
    return [child for child in node if not child.tag.startswith(_DESIGN)]


def _single(nodes, description):
    if len(nodes) != 1:
        raise UnsupportedPktError(f"Expected one {description}")
    return nodes[0]


def _actions(chart, references, active_charts):
    if chart in active_charts:
        raise UnsupportedPktError("Recursive Flowchart references are unsupported")
    active_charts = active_charts | {chart}
    start_node = chart.find(_WF + "Flowchart.StartNode")
    if start_node is None:
        raise UnsupportedPktError("Missing Flowchart start node")
    start = _single(_children(start_node), "Flowchart start node")
    visited = set()
    while start is not None:
        if start.tag == _X + "Reference":
            start = references.get((start.text or "").strip())
        if start is None or start.tag != _WF + "FlowStep" or start in visited:
            raise UnsupportedPktError("Only acyclic FlowStep chains are supported")
        visited.add(start)
        next_tag = _WF + "FlowStep.Next"
        action = _single([child for child in _children(start) if child.tag != next_tag], "FlowStep action")
        yield from _expand(action, references, active_charts)
        following = start.find(next_tag)
        start = _single(_children(following), "FlowStep successor") if following is not None else None


def _expand(action, references, active_charts):
    if action.tag == _WF + "Flowchart":
        yield from _actions(action, references, active_charts)
    elif action.tag == _WF + "Sequence":
        for child in _children(action):
            yield from _expand(child, references, active_charts)
    else:
        yield action


def _formula(text, parameters):
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1].strip()
    if len(text) > 256:
        raise UnsupportedPktError("PKT coordinate formula is too long")
    tree = ast.parse(text, mode="eval")
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id not in parameters:
                raise UnsupportedPktError(f"Unsupported PKT formula variable {node.id!r}")
        elif isinstance(node, ast.Constant):
            if type(node.value) not in (int, float) or not math.isfinite(node.value):
                raise UnsupportedPktError("PKT coordinate constants must be finite numbers")
        elif not isinstance(node, (ast.Expression, ast.Load, ast.BinOp, ast.UnaryOp,
                                   ast.Add, ast.Sub, ast.Mult, ast.Div, ast.UAdd, ast.USub)):
            raise UnsupportedPktError(f"Unsupported PKT expression {text!r}")
    return text


@lru_cache(maxsize=256)
def _code(enum, label):
    try:
        return enum(label)
    except ValueError:
        # Uncoded geometry uses its source ID rather than a standard material/surface code.
        return Enum(f"Pkt{enum.__name__}", {"PKT": label}).PKT


def _label(action, prop, fallback):
    kind = action.tag.removeprefix(_SAC)
    node = action.find(_SAC + kind + "." + prop)
    if action.get(prop) not in _NULL:
        raise UnsupportedPktError(f"Unsupported PKT {prop} expression")
    values = [] if node is None else [
        (child.text or "").strip() for child in node.iter(_WF + "InArgument")
    ]
    if len(values) > 1 or any(value.startswith(("[", "{")) for value in values):
        raise UnsupportedPktError(f"Unsupported PKT {prop} code list")
    return (values[0] if values else "") or fallback


def _arguments(action, kind):
    arguments = action.find(_SAC + kind + ".Arguments")
    if arguments is None:
        raise UnsupportedPktError(f"{kind}: missing PKT arguments")
    values = {arg.get(_X + "Key"): (arg.text or "").strip() for arg in arguments
              if arg.tag == _WF + "InArgument" and not len(arg)}
    if None in values or len(values) != len(arguments):
        raise UnsupportedPktError(f"{kind}: unsupported PKT arguments")
    return values


_TARGET_TYPES = {
    "InArgument(asw:SurfaceTarget)": TargetType.SURFACE,
    "InArgument(asw:ElevationTarget)": TargetType.ELEVATION,
    "InArgument(asw:OffsetTarget)": TargetType.OFFSET,
}


def _target_argument(values, key, kind, targets):
    argument = values.get(key, "")
    if argument in _NULL:
        return None
    target = targets.get(argument[1:-1]) if argument.startswith("[") and argument.endswith("]") else None
    if target is None or target.kind is not kind:
        raise UnsupportedPktError(f"{key}: expected a declared {kind.value} target, got {argument!r}")
    return target


def _build(root, name, catalog):
    if root.tag != _WF + "Activity":
        raise UnsupportedPktError("Expected a Subassembly Composer Activity")
    side = root.get(_DEFAULT + "Side", "")
    if side not in ("", '[new EnumType(-1, "None", "Side")]'):
        raise UnsupportedPktError(f"{name}: only center-mounted PKT definitions are supported")
    chart = _single(root.findall(_WF + "Flowchart"), "root Flowchart")
    references = {}
    for node in chart.iter(_WF + "FlowStep"):
        key = node.get(_X + "Name")
        if key is not None:
            if key in references:
                raise UnsupportedPktError(f"Duplicate FlowStep name {key!r}")
            references[key] = node
    builder = CustomSubassemblyBuilder(name).with_side(0)
    inputs = {}
    targets = {}
    enum_parameters = []
    for prop in root.findall(_X + "Members/" + _X + "Property"):
        key, kind = prop.get("Name"), prop.get("Type")
        default = root.get(_DEFAULT + key, "") if key else ""
        if kind == "InArgument(x:Double)":
            number = float(default or "0")
            if not math.isfinite(number) or not key or not key.isidentifier() or key.startswith("_pkt_"):
                raise UnsupportedPktError(f"Invalid numeric PKT parameter {key!r}")
            inputs[key] = number
            builder.with_parameter(key, number)
        elif kind in _TARGET_TYPES:
            target_kind = _TARGET_TYPES[kind]
            preview = None
            if target_kind is not TargetType.SURFACE:
                constructor = "PreviewElevationTarget" if target_kind is TargetType.ELEVATION else "PreviewOffsetTarget"
                match = re.fullmatch(r'\[new ' + constructor + r'\("[^"]+",\s*True,\s*([^,()]+)\)\]', default)
                if match:
                    preview = float(match[1])
                    if not math.isfinite(preview):
                        raise UnsupportedPktError(f"Invalid preview target {key!r}")
            targets[key] = PktTarget(key, target_kind, preview)
        elif kind == "InArgument(asw:EnumType)" and key != "Side":
            match = re.fullmatch(r'\[new EnumType\((-?\d+),\s*"[^"]+",\s*"[^"]+"\)\]', default)
            options = catalog.findall(f"./Tools/Tool/Data/AeccDbSubassembly/Params/{key}/Enum/*") if key and key.isidentifier() else []
            if match is None or not options:
                raise UnsupportedPktError(f"Unsupported PKT enum parameter {key!r}")
            enum_parameters.append(Parameter(
                key, ParameterType.ENUM, default=int(match[1]), options=tuple(int(option.text) for option in options),
            ))
    for variable in chart.iter(_WF + "Variable"):
        if (variable.get(_X + "TypeArguments") != "asw:EnumType"
                or variable.get("Name") in {**inputs, **targets}
                or any(variable.get("Name") == parameter.name for parameter in enum_parameters)
                or variable.get("Modifiers") != "ReadOnly"):
            raise UnsupportedPktError(f"Unsupported workflow variable {variable.get('Name')!r}")
    coordinates = {None: ("0", "0")}
    points = {}
    links = {}
    link_indices = {}
    operations = []

    def add_link(number, start, end, code=None):
        endpoints = coordinates if code is None else points
        if not number or number in links or start not in endpoints or end not in endpoints:
            raise UnsupportedPktError(f"Invalid PKT link {number!r}: {start!r} to {end!r}")
        links[number] = start, end
        if code is not None:
            link_indices[number] = len(link_indices)
            builder.add_link(points[start], points[end], _code(LinkCode, code))

    def add_point(action, location, auxiliary=False):
        number = action.get("PointNumber")
        if not number or number in coordinates:
            raise UnsupportedPktError(f"Invalid PKT point {number!r}")
        coordinates[number] = location
        if not auxiliary:
            points[number] = len(points)
            builder.add_point(_code(PointCode, _label(action, "PointCodes", number)), *location)

    def dynamic(operation):
        prefix = f"_pkt_{len(operations)}"
        x, z = prefix + "_x", prefix + "_z"
        operations.append((x, z, operation))
        return x, z

    for action in _actions(chart, references, set()):
        kind = action.tag.removeprefix(_SAC)
        if not action.tag.startswith(_SAC):
            raise UnsupportedPktError(f"{name}: unsupported workflow activity {action.tag}")
        if action.get("ApplyAOR", "False") != "False":
            raise UnsupportedPktError(f"{name}: ApplyAOR is unsupported")
        if action.get("Side") not in (*_NULL, "[Side]"):
            raise UnsupportedPktError(f"{name}: overriding the activity side is unsupported")
        if kind in ("CreateLink", "CreateAuxLink") and action.get("IsEnabled", "True") == "True":
            number = action.get("LinkNumber")
            code = _label(action, "LinkCodes", number) if kind == "CreateLink" else None
            add_link(number, action.get("StartPoint"), action.get("EndPoint"), code)
            continue
        if kind == "CreateShape":
            number = action.get("ShapeNumber")
            boundary = tuple(part.strip() for part in action.get("Links", "").split(","))
            if not number or any(link not in link_indices for link in boundary):
                raise UnsupportedPktError(f"Invalid PKT shape boundary {number!r}: {boundary}")
            builder.add_shape(number, tuple(link_indices[link] for link in boundary),
                              _code(ShapeCode, _label(action, "ShapeCodes", number)))
            continue
        if kind == "LinkIntersection":
            args = _arguments(action, kind)
            flags = [args.get("ExtendFirstLink1", "False"), args.get("ExtendSecondLink1", "False")]
            pair = [args.get("FirstLink1"), args.get("SecondLink1")]
            if (action.get("CreationType") != "IntersectionTwoLinks" or action.get("Index") != "0"
                    or set(args) - {"FirstLink1", "SecondLink1", "ExtendFirstLink1", "ExtendSecondLink1"}
                    or any(flag not in ("True", "False") for flag in flags)
                    or any(link not in links for link in pair)):
                raise UnsupportedPktError(f"{name}: unsupported link intersection")
            endpoints = tuple(coordinates[point] for link in pair for point in links[link])
            add_point(action, dynamic(PktIntersection(endpoints, flags[0] == "True", flags[1] == "True")))
            continue
        if kind not in ("CreatePoint", "CreateAuxPoint"):
            raise UnsupportedPktError(f"{name}: unsupported activity {kind}")
        number = action.get("PointNumber")
        parent = action.get("FromPoint")
        parent = None if parent in _NULL else parent
        if parent not in coordinates:
            raise UnsupportedPktError(f"Invalid PKT point {number!r} from {parent!r}")
        mode = action.get("Positioning")
        args = _arguments(action, kind)
        offset = elevation = surface = None
        slope = False
        if mode == "DeltaXAndDeltaY" and set(args) == {"DeltaX1", "DeltaY1"}:
            dx, vertical = _formula(args["DeltaX1"], inputs), _formula(args["DeltaY1"], inputs)
        elif mode == "SlopeAndDeltaX" and {"DeltaX2", "Slope2"} <= args.keys():
            if set(args) - {"DeltaX2", "Slope2", "OffsetTarget2", "ElevationTarget2", "Superelevation2"}:
                raise UnsupportedPktError(f"{number}: unsupported PKT point arguments")
            if args.get("Superelevation2") not in _NULL:
                raise UnsupportedPktError(f"{number}: superelevation is unsupported")
            dx, vertical = _formula(args["DeltaX2"], inputs), _formula(args["Slope2"], inputs)
            offset = _target_argument(args, "OffsetTarget2", TargetType.OFFSET, targets)
            elevation = _target_argument(args, "ElevationTarget2", TargetType.ELEVATION, targets)
            slope = True
        elif mode == "DeltaXOnSurface" and {"DeltaX4", "SurfaceTarget4", "DeltaYForLayout4"} <= args.keys():
            if set(args) - {"DeltaX4", "SurfaceTarget4", "DeltaYForLayout4", "OffsetTarget4"}:
                raise UnsupportedPktError(f"{number}: unsupported PKT point arguments")
            dx, vertical = _formula(args["DeltaX4"], inputs), _formula(args["DeltaYForLayout4"], inputs)
            offset = _target_argument(args, "OffsetTarget4", TargetType.OFFSET, targets)
            surface = _target_argument(args, "SurfaceTarget4", TargetType.SURFACE, targets)
        else:
            raise UnsupportedPktError(f"{name}: unsupported positioning or arguments {mode!r}")
        parent_x, parent_z = coordinates[parent]
        # Keep literal, untargeted slopes representable by the static exporter.
        if slope and offset is None and elevation is None and re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", dx):
            try:
                distance = float(dx)
            except ValueError:
                pass
            else:
                vertical = f"({abs(distance)!r}) * ({vertical})"
                slope = False
        if slope or offset or elevation or surface:
            location = dynamic(PktPosition((parent_x, parent_z), dx, vertical, slope, offset, elevation, surface))
        else:
            location = f"({parent_x}) + ({dx})", f"({parent_z}) + ({vertical})"
        auxiliary = kind == "CreateAuxPoint"
        add_point(action, location, auxiliary)
        auto_link = action.get("AutoLink", "False")
        if auto_link == "True":
            link = action.get("AutoLinkGeometryName")
            code = None if auxiliary else _label(action, "AutoLinkCodes", link)
            add_link(link, parent, number, code)
        elif auto_link != "False":
            raise UnsupportedPktError(f"{number}: unsupported PKT auto link")
    if not (operations or targets or enum_parameters):
        return builder.build()
    model = builder._create(PktSubassembly, operations=tuple(operations), pkt_targets=tuple(targets.values()),
                            _target_parameters=tuple(targets))
    model = replace(model, param_set=ParameterSet((*model.param_set, *enum_parameters)))
    model.generate_geometry()
    return model


def load_pkt(path: str | Path, *, member: str | None = None) -> CustomSubassembly:
    """Read a metric, center-mounted PKT with supported cross-section geometry.

    For a ZIP collection, pass the PKT filename or full ZIP member name.
    """
    try:
        with _open_package(path, member) as archive:
            name, atc, xaml = _package_parts(archive)
            root = ET.fromstring(_xml_bytes(archive, xaml))
            return _build(root, name, ET.fromstring(_xml_bytes(archive, atc)))
    except (BadZipFile, ET.ParseError, SyntaxError, RecursionError) as error:
        raise ValueError(f"Invalid PKT package: {error}") from error
