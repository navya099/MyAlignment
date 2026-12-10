"""Import supported Subassembly Composer PKT cross sections."""
from __future__ import annotations

import ast
from dataclasses import replace
from contextlib import contextmanager
from enum import Enum
from functools import lru_cache
from io import BytesIO
import math
import operator
from pathlib import Path, PurePosixPath
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from myalignment.assembly.codes import LinkCode, PointCode, ShapeCode
from myalignment.assembly.custom._pkt_geometry import (
    PktConditionalSubassembly, PktDecision, PktIntersection, PktPosition, PktSubassembly, PktTarget,
)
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


def _actions(chart, references, active_charts, decide):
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
        if start is None or start.tag not in (_WF + "FlowStep", _WF + "FlowDecision") or start in visited:
            raise UnsupportedPktError("Only acyclic FlowStep chains are supported")
        visited.add(start)
        if start.tag == _WF + "FlowDecision":
            following = start.find(_WF + ("FlowDecision.True" if decide(start) else "FlowDecision.False"))
        else:
            next_tag = _WF + "FlowStep.Next"
            action = _single([child for child in _children(start) if child.tag != next_tag], "FlowStep action")
            yield from _expand(action, references, active_charts, decide)
            following = start.find(next_tag)
        start = _single(_children(following), "Flowchart successor") if following is not None else None


def _expand(action, references, active_charts, decide):
    if action.tag == _WF + "Flowchart":
        yield from _actions(action, references, active_charts, decide)
    elif action.tag == _WF + "Sequence":
        for child in _children(action):
            yield from _expand(child, references, active_charts, decide)
    else:
        yield action


def _formula(text, parameters, *, check_length=True):
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1].strip()
    if check_length and len(text) > 256:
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


def _condition(text, parameters, enums, targets):
    if not text or len(text) > 256 or not (text.startswith("[") and text.endswith("]")):
        raise UnsupportedPktError(f"Unsupported PKT condition {text!r}")
    expression = re.sub(r"(?<![<>=!])=(?!=)", "==", text[1:-1])
    expression = re.sub(r"\b(andalso|orelse|and|or|not)\b",
                        lambda m: {"andalso": "and", "orelse": "or"}.get(m[0].lower(), m[0].lower()),
                        expression.replace("<>", "!="), flags=re.IGNORECASE)

    def operand(node):
        if isinstance(node, ast.Name) and node.id.casefold() in parameters:
            key = parameters[node.id.casefold()]
            return lambda params: params.get_value(key)
        if isinstance(node, ast.Name) and node.id.casefold() in enums:
            value = enums[node.id.casefold()]
            return lambda params: value
        if isinstance(node, ast.Constant) and type(node.value) in (int, float) and math.isfinite(node.value):
            return lambda params: node.value
        raise UnsupportedPktError(f"Unsupported PKT condition operand in {text!r}")

    def compile_node(node):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.attr.casefold() == "isvalid"):
            target = targets.get(node.value.id.casefold())
            if target is not None and target.kind is TargetType.OFFSET:
                return lambda params, valid: valid(target)
        if isinstance(node, ast.BoolOp):
            parts = tuple(map(compile_node, node.values))
            combine = all if isinstance(node.op, ast.And) else any
            return lambda params, valid: combine(part(params, valid) for part in parts)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            part = compile_node(node.operand)
            return lambda params, valid: not part(params, valid)
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            compare = _COMPARISONS.get(type(node.ops[0]))
            if compare is not None:
                left, right = operand(node.left), operand(node.comparators[0])
                return lambda params, valid: compare(left(params), right(params))
        raise UnsupportedPktError(f"Unsupported PKT condition {text!r}")

    return compile_node(ast.parse(expression.strip(), mode="eval").body)


_COMPARISONS = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
    ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
}


class _DecisionRequired(Exception):
    def __init__(self, node):
        self.node = node


def _build(root, name, catalog):
    if root.tag != _WF + "Activity":
        raise UnsupportedPktError("Expected a Subassembly Composer Activity")
    side = root.get(_DEFAULT + "Side", "")
    if side not in ("", '[new EnumType(-1, "None", "Side")]'):
        raise UnsupportedPktError(f"{name}: only center-mounted PKT definitions are supported")
    chart = _single(root.findall(_WF + "Flowchart"), "root Flowchart")
    references = {}
    for node in chart.iter():
        if node.tag not in (_WF + "FlowStep", _WF + "FlowDecision"):
            continue
        key = node.get(_X + "Name")
        if key is not None:
            if key in references:
                raise UnsupportedPktError(f"Duplicate FlowStep name {key!r}")
            references[key] = node
    inputs = {}
    targets = {}
    enum_parameters = []
    enum_constants = {}
    for prop in root.findall(_X + "Members/" + _X + "Property"):
        key, kind = prop.get("Name"), prop.get("Type")
        default = root.get(_DEFAULT + key, "") if key else ""
        if kind == "InArgument(x:Double)":
            number = float(default or "0")
            if not math.isfinite(number) or not key or not key.isidentifier() or key.startswith("_pkt_"):
                raise UnsupportedPktError(f"Invalid numeric PKT parameter {key!r}")
            inputs[key] = number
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
            enum_constants.update((option.tag.casefold(), int(option.text)) for option in options)
            enum_parameters.append(Parameter(
                key, ParameterType.ENUM, default=int(match[1]), options=tuple(int(option.text) for option in options),
            ))
    parameter_names = {key.casefold(): key for key in (*inputs, *(p.name for p in enum_parameters))}
    locals_ = {}
    for variable in chart.iter(_WF + "Variable"):
        key = variable.get("Name", "")
        kind = variable.get(_X + "TypeArguments")
        if (not key.isidentifier() or key.startswith("_pkt_") or key.casefold() in parameter_names
                or key.casefold() in locals_ or any(key.casefold() == target.casefold() for target in targets)):
            raise UnsupportedPktError(f"Unsupported workflow variable {key!r}")
        if kind == "x:Double" and not variable.get("Modifiers") and variable.get("Default") is None:
            if len(variable):
                raise UnsupportedPktError(f"Unsupported workflow variable initializer {key!r}")
            locals_[key.casefold()] = key
        elif kind != "asw:EnumType" or variable.get("Modifiers") != "ReadOnly":
            raise UnsupportedPktError(f"Unsupported workflow variable {key!r}")

    choices = {}
    # Compile both outcomes once so section evaluation never traverses XML.
    target_names = {key.casefold(): target for key, target in targets.items()}

    def decide(node):
        if node not in choices:
            raise _DecisionRequired(node)
        return choices[node]

    def compile_paths():
        try:
            actions = tuple(_actions(chart, references, set(), decide))
        except _DecisionRequired as pending:
            node = pending.node
        else:
            return _compile_geometry(name, actions, inputs, targets, enum_parameters, locals_)
        if len(choices) >= 6:
            raise UnsupportedPktError("PKT contains too many nested or sequential decisions")
        condition = _condition(node.get("Condition"), parameter_names, enum_constants, target_names)
        choices[node] = True
        when_true = compile_paths()
        choices[node] = False
        when_false = compile_paths()
        del choices[node]
        return PktDecision(condition, when_true, when_false)

    compiled = compile_paths()
    preview = compiled
    defaults = ParameterSet(tuple(Parameter(key, default=value) for key, value in inputs.items())
                            + tuple(enum_parameters))
    while isinstance(preview, PktDecision):
        result = preview.condition(defaults, lambda target: target.preview is not None)
        preview = preview.when_true if result else preview.when_false
    if isinstance(compiled, PktDecision):
        model = PktConditionalSubassembly(
            name=name, side=0, param_set=preview.param_set, geometry_def=preview.geometry_def,
            pkt_targets=tuple(targets.values()), _target_parameters=tuple(targets), decision=compiled,
        )
    else:
        model = compiled
    model.generate_geometry()
    return model


def _compile_geometry(name, actions, inputs, targets, enum_parameters, locals_):
    builder = CustomSubassemblyBuilder(name).with_side(0)
    for key, value in inputs.items():
        builder.with_parameter(key, value)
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

    variables = {}
    input_aliases = {key.casefold(): key for key in inputs}

    def formula(text):
        raw = text[1:-1].strip() if text.startswith("[") and text.endswith("]") else text
        if len(raw) > 256:
            raise UnsupportedPktError("PKT coordinate formula is too long")
        tree = ast.parse(raw, mode="eval")

        class ResolveReferences(ast.NodeTransformer):
            def visit_Attribute(self, node):
                if isinstance(node.value, ast.Name) and node.attr.casefold() in ("x", "y"):
                    point = coordinates.get(node.value.id)
                    if point is not None:
                        return ast.parse(point[node.attr.casefold() == "y"], mode="eval").body
                raise UnsupportedPktError(f"Unsupported PKT coordinate reference {ast.unparse(node)!r}")

            def visit_Name(self, node):
                key = node.id.casefold()
                if key in variables:
                    return ast.parse(variables[key], mode="eval").body
                if key in input_aliases:
                    node.id = input_aliases[key]
                return node

        resolved = ast.unparse(ResolveReferences().visit(tree))
        allowed = {*inputs, *(axis for x, z, _ in operations for axis in (x, z))}
        return _formula(resolved, allowed, check_length=False)

    for action in actions:
        kind = action.tag.removeprefix(_SAC)
        if not action.tag.startswith(_SAC):
            raise UnsupportedPktError(f"{name}: unsupported workflow activity {action.tag}")
        if action.get("ApplyAOR", "False") != "False":
            raise UnsupportedPktError(f"{name}: ApplyAOR is unsupported")
        if action.get("Side") not in (*_NULL, "[Side]"):
            raise UnsupportedPktError(f"{name}: overriding the activity side is unsupported")
        if kind in ("InternalVariableDefine", "SetVariableValue"):
            declaration = kind == "InternalVariableDefine"
            property_name = "Variable" if declaration else "VariableName"
            value_name = "DefaultValue" if declaration else "VariableValue"
            reference = action.findtext(_SAC + kind + "." + property_name + "/" + _WF + "OutArgument", "").strip()
            value = action.findtext(_SAC + kind + "." + value_name + "/" + _WF + "InArgument")
            key = reference[1:-1].casefold() if reference.startswith("[") and reference.endswith("]") else ""
            if (key not in locals_ or value is None or declaration == (key in variables)
                    or (declaration and (action.get("VariableType") != "Double"
                                         or action.get("VariableName", "").casefold() != key))):
                raise UnsupportedPktError(f"Unsupported PKT variable operation {reference!r}")
            variables[key], _ = dynamic(PktPosition(("0", "0"), formula(value.strip()), "0"))
            continue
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
                              _code(ShapeCode, _label(action, "ShapeCodes", number)), allow_multiple_rings=True)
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
            dx, vertical = formula(args["DeltaX1"]), formula(args["DeltaY1"])
        elif mode == "SlopeAndDeltaX" and {"DeltaX2", "Slope2"} <= args.keys():
            if set(args) - {"DeltaX2", "Slope2", "OffsetTarget2", "ElevationTarget2", "Superelevation2"}:
                raise UnsupportedPktError(f"{number}: unsupported PKT point arguments")
            if args.get("Superelevation2") not in _NULL:
                raise UnsupportedPktError(f"{number}: superelevation is unsupported")
            dx, vertical = formula(args["DeltaX2"]), formula(args["Slope2"])
            offset = _target_argument(args, "OffsetTarget2", TargetType.OFFSET, targets)
            elevation = _target_argument(args, "ElevationTarget2", TargetType.ELEVATION, targets)
            slope = True
        elif mode == "DeltaXOnSurface" and {"DeltaX4", "SurfaceTarget4", "DeltaYForLayout4"} <= args.keys():
            if set(args) - {"DeltaX4", "SurfaceTarget4", "DeltaYForLayout4", "OffsetTarget4"}:
                raise UnsupportedPktError(f"{number}: unsupported PKT point arguments")
            dx, vertical = formula(args["DeltaX4"]), formula(args["DeltaYForLayout4"])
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
        return builder._create()
    model = builder._create(PktSubassembly, operations=tuple(operations), pkt_targets=tuple(targets.values()),
                            _target_parameters=tuple(targets))
    model = replace(model, param_set=ParameterSet((*model.param_set, *enum_parameters)))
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
