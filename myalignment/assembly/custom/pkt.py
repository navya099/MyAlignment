"""Import the linear point and link subset of Subassembly Composer PKT files."""
from __future__ import annotations

import ast
from contextlib import contextmanager
from enum import Enum
from functools import lru_cache
from io import BytesIO
import math
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from myalignment.assembly.codes import LinkCode, PointCode
from myalignment.assembly.custom.builder import CustomSubassemblyBuilder
from myalignment.assembly.custom.custom_subassembly import CustomSubassembly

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


def _build(root, name):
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
    for prop in root.findall(_X + "Members/" + _X + "Property"):
        key = prop.get("Name")
        if prop.get("Type") != "InArgument(x:Double)":
            continue
        default = float(root.get(_DEFAULT + key, "0"))
        if not math.isfinite(default) or not key.isidentifier():
            raise UnsupportedPktError(f"Invalid numeric PKT parameter {key!r}")
        inputs[key] = default
        builder.with_parameter(key, default)
    for variable in chart.iter(_WF + "Variable"):
        if (variable.get(_X + "TypeArguments") != "asw:EnumType"
                or variable.get("Name") in inputs or variable.get("Modifiers") != "ReadOnly"):
            raise UnsupportedPktError(f"Unsupported workflow variable {variable.get('Name')!r}")
    coordinates = {None: ("0", "0")}
    points = {}
    links = set()

    def add_link(number, start, end, code):
        if not number or number in links or start not in points or end not in points:
            raise UnsupportedPktError(f"Invalid PKT link {number!r}: {start!r} to {end!r}")
        builder.add_link(points[start], points[end], _code(LinkCode, code))
        links.add(number)

    for action in _actions(chart, references, set()):
        kind = action.tag.removeprefix(_SAC)
        if not action.tag.startswith(_SAC):
            raise UnsupportedPktError(f"{name}: unsupported workflow activity {action.tag}")
        if action.get("ApplyAOR", "False") != "False":
            raise UnsupportedPktError(f"{name}: ApplyAOR is unsupported")
        if action.get("Side") not in (*_NULL, "[Side]"):
            raise UnsupportedPktError(f"{name}: overriding the activity side is unsupported")
        if kind == "CreateLink" and action.get("IsEnabled", "True") == "True":
            number = action.get("LinkNumber")
            add_link(number, action.get("StartPoint"), action.get("EndPoint"), _label(action, "LinkCodes", number))
            continue
        if kind not in ("CreatePoint", "CreateAuxPoint"):
            raise UnsupportedPktError(f"{name}: unsupported activity {kind}")
        number = action.get("PointNumber")
        parent = action.get("FromPoint")
        parent = None if parent in _NULL else parent
        if not number or number in coordinates or parent not in coordinates:
            raise UnsupportedPktError(f"Invalid PKT point {number!r} from {parent!r}")
        mode = action.get("Positioning")
        if mode not in ("DeltaXAndDeltaY", "SlopeAndDeltaX"):
            raise UnsupportedPktError(f"{name}: unsupported positioning {mode!r}")
        arguments = action.find(_SAC + kind + ".Arguments")
        if arguments is None:
            raise UnsupportedPktError(f"{number}: missing PKT point arguments")
        values = {arg.get(_X + "Key"): (arg.text or "").strip() for arg in arguments
                  if arg.tag == _WF + "InArgument" and not len(arg)}
        if len(values) != len(arguments):
            raise UnsupportedPktError(f"{number}: unsupported PKT point arguments")
        if mode == "DeltaXAndDeltaY" and set(values) == {"DeltaX1", "DeltaY1"}:
            dx = _formula(values["DeltaX1"], inputs)
            dz = _formula(values["DeltaY1"], inputs)
        elif mode == "SlopeAndDeltaX" and {"DeltaX2", "Slope2"} <= values.keys():
            target_keys = {"OffsetTarget2", "ElevationTarget2", "Superelevation2"}
            if any(key not in target_keys or value for key, value in values.items()
                   if key not in ("DeltaX2", "Slope2")):
                raise UnsupportedPktError(f"{number}: target and superelevation arguments are unsupported")
            try:
                distance = float(values["DeltaX2"])
            except ValueError as error:
                raise UnsupportedPktError(f"{number}: slope positioning needs a literal offset") from error
            if not math.isfinite(distance):
                raise UnsupportedPktError(f"{number}: offset must be finite")
            dx = repr(distance)
            dz = f"({abs(distance)}) * ({_formula(values['Slope2'], inputs)})"
        else:
            raise UnsupportedPktError(f"{number}: unsupported PKT point arguments")
        parent_x, parent_z = coordinates[parent]
        x = f"({parent_x}) + ({dx})"
        z = f"({parent_z}) + ({dz})"
        coordinates[number] = x, z
        if kind == "CreatePoint":
            points[number] = len(points)
            builder.add_point(_code(PointCode, _label(action, "PointCodes", number)), x, z)
        auto_link = action.get("AutoLink", "False")
        if auto_link == "True" and kind == "CreatePoint":
            link = action.get("AutoLinkGeometryName")
            add_link(link, parent, number, _label(action, "AutoLinkCodes", link))
        elif auto_link != "False":
            raise UnsupportedPktError(f"{number}: unsupported PKT auto link")
    return builder.build()


def load_pkt(path: str | Path, *, member: str | None = None) -> CustomSubassembly:
    """Read a metric, center-mounted PKT with linear point/link geometry.

    For a ZIP collection, pass the PKT filename or full ZIP member name.
    """
    try:
        with _open_package(path, member) as archive:
            name, _, xaml = _package_parts(archive)
            root = ET.fromstring(_xml_bytes(archive, xaml))
            return _build(root, name)
    except (BadZipFile, ET.ParseError, SyntaxError, RecursionError) as error:
        raise ValueError(f"Invalid PKT package: {error}") from error
