"""Import supported Subassembly Composer PKT cross sections."""
from __future__ import annotations

import ast
from collections.abc import Mapping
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
    PktAorPoint, PktArc, PktArcLineIntersection, PktDaylight, PktDaylightRounding, PktIntersection, PktPolarPoint,
    PktPosition, PktSection, PktSlopeAndDeltaY, PktSubassembly, PktTarget, PktWorkflowSubassembly,
    _PKT_CANT_FIELDS, _evaluate_pkt_formula,
)
from myalignment.assembly.custom.builder import CustomSubassemblyBuilder
from myalignment.assembly.custom.custom_subassembly import CustomSubassembly
from myalignment.assembly.parameter.parameter import Parameter
from myalignment.assembly.parameter.parameter_set import ParameterSet, _PKT_COMPARE, _PKT_TRIG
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
_FLOW_NODES = tuple(_WF + kind for kind in ("FlowStep", "FlowDecision", "FlowSwitch"))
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
    while start is not None and start.tag != _X + "Null":
        if start.tag == _X + "Reference":
            start = references.get((start.text or "").strip())
        if start is None or start.tag not in _FLOW_NODES or start in visited:
            raise UnsupportedPktError("Only acyclic FlowStep chains are supported")
        visited.add(start)
        if start.tag == _WF + "FlowDecision":
            following = start.find(_WF + ("FlowDecision.True" if decide(start) else "FlowDecision.False"))
        elif start.tag == _WF + "FlowSwitch":
            if start.get(_X + "TypeArguments") != "x:String":
                raise UnsupportedPktError("Only string PKT FlowSwitch cases are supported")
            key = decide(start)
            cases = {child.get(_X + "Key"): child for child in _children(start) if child.get(_X + "Key") is not None}
            if key in cases:
                start = cases[key]
                continue
            following = start.find(_WF + "FlowSwitch.Default")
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


_PKT_MATH = {name: f"_pkt_{name}" for name in ("abs", "round", *_PKT_TRIG)}
_PKT_CALLS = {**{f"_pkt_{name}": (1,) for name in _PKT_TRIG},
              "_pkt_abs": (1,), "_pkt_round": (1, 2), "_pkt_if": (3,)}


def _formula(text, parameters, *, check_length=True, pkt_expressions=False):
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1].strip()
    if check_length and len(text) > 256:
        raise UnsupportedPktError("PKT coordinate formula is too long")
    tree = ast.parse(text, mode="eval")
    calls = {node.func for node in ast.walk(tree)
             if pkt_expressions and isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
             and len(node.args) in _PKT_CALLS.get(node.func.id, ()) and not node.keywords}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id not in parameters and node not in calls:
                raise UnsupportedPktError(f"Unsupported PKT formula variable {node.id!r}")
        elif isinstance(node, ast.Constant):
            if type(node.value) not in (int, float) or not math.isfinite(node.value):
                raise UnsupportedPktError("PKT coordinate constants must be finite numbers")
        elif isinstance(node, ast.Call) and node.func in calls:
            continue
        elif pkt_expressions and isinstance(node, (ast.Compare, *_PKT_COMPARE)):
            continue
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


_STRING_TERM = re.compile(r'\s*(?:"((?:[^"]|"")*)"|([^\W\d]\w*))\s*')


def _string_expression(text, variables):
    if not (text.startswith("[") and text.endswith("]")) or len(text) > 256:
        raise UnsupportedPktError(f"Unsupported PKT string expression {text!r}")
    body = text[1:-1]
    result = []
    cursor = 0
    while True:
        match = _STRING_TERM.match(body, cursor)
        if match is None:
            raise UnsupportedPktError(f"Unsupported PKT string expression {text!r}")
        literal, name = match.groups()
        if name is None:
            result.append(literal.replace('""', '"'))
        elif name.casefold() in variables:
            result.append(variables[name.casefold()])
        else:
            raise UnsupportedPktError(f"Undefined PKT string variable {name!r}")
        cursor = match.end()
        if cursor == len(body):
            if sum(map(len, result)) > 4096:
                raise UnsupportedPktError("PKT string value is too long")
            return "".join(result)
        if body[cursor] != "&":
            raise UnsupportedPktError(f"Unsupported PKT string expression {text!r}")
        cursor += 1


def _labels(action, prop, fallback, strings):
    kind = action.tag.removeprefix(_SAC)
    node = action.find(_SAC + kind + "." + prop)
    if action.get(prop) not in _NULL:
        raise UnsupportedPktError(f"Unsupported PKT {prop} expression")
    values = [] if node is None else [
        (child.text or "").strip() for child in node.iter(_WF + "InArgument")
    ]
    labels = []
    for label in values:
        if label.startswith("["):
            label = _string_expression(label, strings)
        elif label.startswith("{"):
            raise UnsupportedPktError(f"Unsupported PKT {prop} expression")
        if label:
            labels.append(label)
    return tuple(dict.fromkeys(labels)) or (fallback,)


def _arguments(action, kind):
    arguments = action.find(_SAC + kind + ".Arguments")
    if arguments is None:
        raise UnsupportedPktError(f"{kind}: missing PKT arguments")
    dictionary = "{clr-namespace:System.Collections.Generic;assembly=mscorlib}Dictionary"
    if len(arguments) == 1 and arguments[0].tag == dictionary:
        arguments = arguments[0]
    values = {arg.get(_X + "Key"): (arg.text or "").strip() for arg in arguments
              if arg.tag in (_WF + "InArgument", _X + "Null") and not len(arg)}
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


def _condition(text, parameters, enums, targets, geometry_probe):
    if not text or len(text) > 256 or not (text.startswith("[") and text.endswith("]")):
        raise UnsupportedPktError(f"Unsupported PKT condition {text!r}")
    expression = re.sub(r"(?<![<>=!])=(?!=)", "==", text[1:-1])
    expression = re.sub(r"\b(andalso|orelse|and|or|not)\b",
                        lambda m: {"andalso": "and", "orelse": "or"}.get(m[0].lower(), m[0].lower()),
                        expression.replace("<>", "!="), flags=re.IGNORECASE)

    def geometry_values(probe, params, section):
        expressions, operations = probe
        resolved = section.evaluate_operations(params, operations)

        def lookup(key):
            return resolved[key] if key in resolved else params.get_value(key)

        return tuple(_evaluate_pkt_formula(expr, lookup) for expr in expressions)

    def operand(node):
        if isinstance(node, ast.Name) and node.id.casefold() in parameters:
            key = parameters[node.id.casefold()]
            return lambda params, section: params.get_value(key)
        if isinstance(node, ast.Name) and node.id.casefold() in enums:
            value = enums[node.id.casefold()]
            return lambda params, section: value
        if isinstance(node, ast.Name):
            probe = geometry_probe(node.id, "variable")
            if probe is not None:
                return lambda params, section: geometry_values(probe, params, section)[0]
        if isinstance(node, ast.Constant) and type(node.value) in (int, float) and math.isfinite(node.value):
            return lambda params, section: node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _CONDITION_ARITHMETIC:
            operation = _CONDITION_ARITHMETIC[type(node.op)]
            left, right = operand(node.left), operand(node.right)
            return lambda params, section: operation(left(params, section), right(params, section))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            operation = operator.pos if isinstance(node.op, ast.UAdd) else operator.neg
            value = operand(node.operand)
            return lambda params, section: operation(value(params, section))
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            kind = node.attr.casefold()
            if kind == "offset":
                target = targets.get(node.value.id.casefold())
                if target is not None and target.kind is TargetType.OFFSET:
                    return lambda params, section: section.require_offset(target)
            if kind in ("x", "y", "xlength", "ylength"):
                probe = geometry_probe(node.value.id, kind)
                return lambda params, section: geometry_values(probe, params, section)[0]
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name) and len(node.args) == 1 and not node.keywords):
            owner, method = node.func.value.id, node.func.attr.casefold()
            if owner.casefold() == "math" and method == "abs":
                value = operand(node.args[0])
                return lambda params, section: abs(value(params, section))
            if method == "distancetosurface" and isinstance(node.args[0], ast.Name):
                target = targets.get(node.args[0].id.casefold())
                if target is not None and target.kind is TargetType.SURFACE:
                    probe = geometry_probe(owner, "point")
                    return lambda params, section: section.distance_to_surface(
                        target, *geometry_values(probe, params, section),
                    )
        raise UnsupportedPktError(f"Unsupported PKT condition operand in {text!r}")

    def compile_node(node):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id.casefold() == "sa" and node.attr.casefold() == "islayout"):
            return lambda params, section: section.is_layout
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.attr.casefold() == "isvalid"):
            target = targets.get(node.value.id.casefold())
            if target is not None and target.kind in (TargetType.OFFSET, TargetType.SURFACE):
                return lambda params, section: section.valid(target)
        if isinstance(node, ast.BoolOp):
            parts = tuple(map(compile_node, node.values))
            combine = all if isinstance(node.op, ast.And) else any
            return lambda params, section: combine(part(params, section) for part in parts)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            part = compile_node(node.operand)
            return lambda params, section: not part(params, section)
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            compare = _PKT_COMPARE.get(type(node.ops[0]))
            if compare is not None:
                left, right = operand(node.left), operand(node.comparators[0])
                return lambda params, section: compare(left(params, section), right(params, section))
        raise UnsupportedPktError(f"Unsupported PKT condition {text!r}")

    return compile_node(ast.parse(expression.strip(), mode="eval").body)


_CONDITION_ARITHMETIC = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}





def _build(root, name, catalog, external_inputs):
    if root.tag != _WF + "Activity":
        raise UnsupportedPktError("Expected a Subassembly Composer Activity")
    side_default = root.get(_DEFAULT + "Side", "")
    sides = {
        "": 0,
        '[new EnumType(-1, "None", "Side")]': 0,
        '[new EnumType(0, "Right", "Side")]': 1,
        '[new EnumType(1, "Left", "Side")]': -1,
    }
    sides.update({declaration.replace(', "Side"', ''): side for declaration, side in tuple(sides.items())})
    if side_default not in sides:
        raise UnsupportedPktError(f"{name}: unsupported PKT side {side_default!r}")
    side = sides[side_default]
    chart = _single(root.findall(_WF + "Flowchart"), "root Flowchart")
    references = {}
    for node in chart.iter():
        if node.tag not in _FLOW_NODES:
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
    outputs = {}
    for prop in root.findall(_X + "Members/" + _X + "Property"):
        key, kind = prop.get("Name"), prop.get("Type")
        default = root.get(_DEFAULT + key, "") if key else ""
        if kind in ("InArgument(x:Double)", "InArgument(x:Int32)", "InArgument(asw:Slope)", "InArgument(asw:Grade)"):
            if kind == "InArgument(x:Int32)":
                number = int(default or "0")
                if not -(2**31) <= number < 2**31:
                    raise UnsupportedPktError(f"Invalid Int32 PKT parameter {key!r}")
            elif kind == "InArgument(x:Double)":
                number = float(default or "0")
            else:
                wrapper = "Slope" if kind == "InArgument(asw:Slope)" else "Grade"
                match = re.fullmatch(rf"\[\s*new\s+{wrapper}\(\s*([^()]+?)\s*\)\s*\]", default)
                if match is None:
                    raise UnsupportedPktError(f"{key}: unsupported {wrapper} default {default!r}")
                number = float(match[1])
            if not math.isfinite(number) or not key or not key.isidentifier() or key.startswith("_pkt_"):
                raise UnsupportedPktError(f"Invalid numeric PKT parameter {key!r}")
            inputs[key] = number
        elif kind == "OutArgument(x:Double)":
            if not key or not key.isidentifier() or key.startswith("_pkt_"):
                raise UnsupportedPktError(f"Invalid numeric PKT output {key!r}")
            number = float(default or "0")
            if not math.isfinite(number):
                raise UnsupportedPktError(f"Invalid numeric PKT output {key!r}")
            outputs[key.casefold()] = repr(number)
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
            match = re.fullmatch(r'\[new EnumType\((-?\d+),\s*"[^"]+"(?:,\s*"[^"]+")?\)\]', default)
            options = catalog.findall(f"./Tools/Tool/Data/AeccDbSubassembly/Params/{key}/Enum/*") if key and key.isidentifier() else []
            if match is None or not options:
                raise UnsupportedPktError(f"Unsupported PKT enum parameter {key!r}")
            enum_constants.update((option.tag.casefold(), int(option.text)) for option in options)
            enum_parameters.append(Parameter(
                key, ParameterType.ENUM, default=int(match[1]), options=tuple(int(option.text) for option in options),
            ))
    declared = {prop.get("Name", "").casefold() for prop in root.findall(_X + "Members/" + _X + "Property")}
    for key, value in external_inputs.items():
        if (not isinstance(key, str) or not key.isidentifier() or key.casefold().startswith("_pkt_")
                or key.casefold() in declared or type(value) not in (float, int) or not math.isfinite(value)):
            raise ValueError(f"Invalid or conflicting PKT external input {key!r}")
        inputs[key] = value
        declared.add(key.casefold())
    parameter_names = {key.casefold(): key for key in (*inputs, *(p.name for p in enum_parameters))}
    if outputs.keys() & parameter_names.keys():
        raise UnsupportedPktError("PKT numeric outputs must have distinct names from inputs")
    locals_ = {}
    for variable in chart.iter(_WF + "Variable"):
        key = variable.get("Name", "")
        kind = variable.get(_X + "TypeArguments")
        if (not key.isidentifier() or key.startswith("_pkt_") or key.casefold() in parameter_names
                or key.casefold() in locals_ or key.casefold() in outputs
                or any(key.casefold() == target.casefold() for target in targets)):
            raise UnsupportedPktError(f"Unsupported workflow variable {key!r}")
        if kind in ("x:Double", "x:String", "x:Int32") and not variable.get("Modifiers") and variable.get("Default") is None:
            if len(variable):
                raise UnsupportedPktError(f"Unsupported workflow variable initializer {key!r}")
            locals_[key.casefold()] = "Integer" if kind == "x:Int32" else kind.removeprefix("x:")
        elif kind != "asw:EnumType" or variable.get("Modifiers") != "ReadOnly":
            raise UnsupportedPktError(f"Unsupported workflow variable {key!r}")

    target_names = {key.casefold(): target for key, target in targets.items()}
    defaults = ParameterSet(tuple(Parameter(key, default=value) for key, value in inputs.items())
                            + tuple(enum_parameters))

    def workflow(params, section):
        def test_condition(text, geometry_probe):
            return _condition(text, parameter_names, enum_constants, target_names, geometry_probe)(params, section)

        def actions(geometry_probe, string_value):
            def decide(node):
                if node.tag == _WF + "FlowSwitch":
                    return string_value(node.get("Expression", ""))
                return test_condition(node.get("Condition"), geometry_probe)

            return _actions(chart, references, set(), decide)

        try:
            return _compile_geometry(name, side, actions, inputs, targets, defaults, locals_, outputs, params, section, test_condition)
        except (SyntaxError, RecursionError) as error:
            raise ValueError(f"Invalid PKT workflow: {error}") from error

    preview = workflow(defaults, PktSection())
    if any(node.tag in (_WF + "FlowDecision", _WF + "FlowSwitch", _SAC + "CreateCurve")
           or (node.tag == _SAC + "CreateAuxLink" and node.get("ApplyAOR") == "True") for node in chart.iter()):
        model = PktWorkflowSubassembly(
            name=name, side=side, param_set=defaults, geometry_def=preview.geometry_def,
            pkt_targets=tuple(targets.values()), _target_parameters=tuple(targets), workflow=workflow,
        )
    else:
        model = preview
    preview.generate_geometry()
    return model


def _compile_geometry(name, side, actions, inputs, targets, defaults, locals_, outputs, params, section, test_condition):
    builder = CustomSubassemblyBuilder(name).with_side(side)
    for key, value in inputs.items():
        builder.with_parameter(key, value)
    coordinates = {None: ("0", "0")}
    point_probes = {None: (coordinates[None], 0)}
    link_probes = {}
    points = {}
    links = {}
    link_indices = {}
    curved_links = set()
    arcs = {}
    link_count = 0
    operations = []
    strings = {}

    def add_link(number, start, end, labels=None):
        endpoints = coordinates if labels is None else points
        if not number or number in links or start not in endpoints or end not in endpoints:
            raise UnsupportedPktError(f"Invalid PKT link {number!r}: {start!r} to {end!r}")
        links[number] = start, end
        link_probes[number.casefold()] = (start.casefold() if start else None, end.casefold() if end else None)
        if labels is not None:
            link_indices[number] = append_links((start, end), labels)

    def append_links(vertices, labels):
        nonlocal link_count
        primary, *additional = (_code(LinkCode, label) for label in labels)
        indices = tuple(range(link_count, link_count + len(vertices) - 1))
        for start, end in zip(vertices, vertices[1:]):
            builder.add_link(points[start], points[end], primary, additional_codes=tuple(additional))
        link_count += len(indices)
        return indices

    def register_point(number, location, labels=None, *, apply_aor=None):
        if not number or number in coordinates:
            raise UnsupportedPktError(f"Invalid PKT point {number!r}")
        coordinates[number] = location
        point_probes[number.casefold()] = location, len(operations)
        if labels is not None:
            points[number] = len(points)
            primary, *additional = (_code(PointCode, label) for label in labels)
            builder.add_point(primary, *location, additional_codes=tuple(additional), apply_aor=apply_aor)

    def add_point(action, location, auxiliary=False):
        number = action.get("PointNumber")
        flag = action.get("ApplyAOR")
        if flag == "True":
            location = dynamic(PktAorPoint(location))
        labels = None if auxiliary else _labels(action, "PointCodes", number, strings)
        register_point(number, location, labels, apply_aor=None if flag is None else flag == "True")

    def dynamic_locations(operation, count):
        prefix = f"_pkt_{len(operations)}"
        locations = tuple((f"{prefix}_{i}_x", f"{prefix}_{i}_z") for i in range(count))
        operations.append((tuple(axis for location in locations for axis in location), operation))
        return locations

    def dynamic(operation):
        return dynamic_locations(operation, 1)[0]

    variables = dict(outputs)
    variable_prefixes = dict.fromkeys(outputs, 0)
    input_aliases = {key.casefold(): key for key in inputs}

    def formula(text):
        raw = text[1:-1].strip() if text.startswith("[") and text.endswith("]") else text
        if len(raw) > 256:
            raise UnsupportedPktError("PKT coordinate formula is too long")
        expression = re.sub(r"(?<![<>=!])=(?!=)", "==", raw.replace("<>", "!="))
        expression = re.sub(r"\bIf\s*\(", "_pkt_if(", expression, flags=re.IGNORECASE)
        tree = ast.parse(expression, mode="eval")

        class ResolveReferences(ast.NodeTransformer):
            def visit_Call(self, node):
                function = node.func
                function_name = None
                if (isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name)
                        and function.value.id.casefold() == "math"):
                    function_name = _PKT_MATH.get(function.attr.casefold())
                elif isinstance(function, ast.Name) and function.id == "_pkt_if":
                    function_name = "_pkt_if"
                if len(node.args) in _PKT_CALLS.get(function_name, ()) and not node.keywords:
                    if function_name == "_pkt_if" and not (
                        isinstance(node.args[0], ast.Compare) and len(node.args[0].ops) == 1
                        and type(node.args[0].ops[0]) in _PKT_COMPARE
                        or isinstance(node.args[0], ast.Attribute) and isinstance(node.args[0].value, ast.Name)
                        and node.args[0].value.id.casefold() == "cant" and node.args[0].attr.casefold() == "isdefined"
                    ):
                        raise UnsupportedPktError(f"Unsupported PKT If condition {raw!r}")
                    return ast.Call(func=ast.Name(id=function_name, ctx=ast.Load()),
                                    args=[self.visit(arg) for arg in node.args], keywords=[])
                raise UnsupportedPktError(f"Unsupported PKT expression {raw!r}")

            def visit_Attribute(self, node):
                if isinstance(node.value, ast.Name):
                    owner, member = node.value.id.casefold(), node.attr.casefold()
                    if owner == "math" and member == "pi":
                        return ast.Constant(value=math.pi)
                    if owner == "cant" and member in _PKT_CANT_FIELDS:
                        return ast.Name(id=_PKT_CANT_FIELDS[member], ctx=ast.Load())
                if isinstance(node.value, ast.Name) and node.attr.casefold() == "slope":
                    expressions, _ = geometry_probe(node.value.id, "slope")
                    return ast.parse(expressions[0], mode="eval").body
                if isinstance(node.value, ast.Name) and node.attr.casefold() in ("x", "y"):
                    probe = point_probes.get(node.value.id.casefold())
                    if probe is not None:
                        point, _ = probe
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
        allowed = {*inputs, *_PKT_CANT_FIELDS.values(), *(axis for names, _ in operations for axis in names)}
        return _formula(resolved, allowed, check_length=False, pkt_expressions=True)

    def geometry_probe(number, kind):
        if kind == "variable":
            key = number.casefold()
            if key in variables:
                return (variables[key],), operations[:variable_prefixes[key]]
            return None
        if kind in ("xlength", "ylength", "slope"):
            link = link_probes.get(number.casefold())
            if link is None:
                raise UnsupportedPktError(f"Unknown PKT condition link {number!r}")
            start, end = link
            axis = int(kind == "ylength")
            start_xy, start_length = point_probes[start]
            end_xy, end_length = point_probes[end]
            expression = (f"(({end_xy[1]}) - ({start_xy[1]})) / _pkt_abs(({end_xy[0]}) - ({start_xy[0]}))"
                          if kind == "slope" else f"({end_xy[axis]}) - ({start_xy[axis]})")
            return (expression,), operations[:max(start_length, end_length)]
        probe = point_probes.get(number.casefold())
        if probe is None:
            raise UnsupportedPktError(f"Unknown PKT condition point {number!r}")
        coordinate, length = probe
        expressions = coordinate if kind == "point" else (coordinate[int(kind == "y")],)
        return expressions, operations[:length]

    def string_value(text):
        if not re.match(r"\[\s*If\s*\(", text, re.IGNORECASE):
            return _string_expression(text, strings)
        if len(text) > 256 or not text.endswith("]"):
            raise UnsupportedPktError("Unsupported PKT string If expression")
        normalized = re.sub(r"\bIf\s*\(", "_pkt_if(", text[1:-1], flags=re.IGNORECASE)
        normalized = re.sub(r"(?<![<>=!])=(?!=)", "==", normalized.replace("<>", "!="))

        def evaluate(node):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value
            if isinstance(node, ast.Name):
                return _string_expression(f"[{node.id}]", strings)
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_pkt_if"
                    and len(node.args) == 3 and not node.keywords):
                condition = test_condition(f"[{ast.unparse(node.args[0])}]", geometry_probe)
                return evaluate(node.args[1] if condition else node.args[2])
            raise UnsupportedPktError(f"Unsupported PKT string If expression {text!r}")

        return evaluate(ast.parse(normalized.strip(), mode="eval").body)

    for action in actions(geometry_probe, string_value):
        kind = action.tag.removeprefix(_SAC)
        if not action.tag.startswith(_SAC):
            raise UnsupportedPktError(f"{name}: unsupported workflow activity {action.tag}")
        flag = action.get("ApplyAOR", "False")
        if flag == "True" and kind == "CreateAuxLink" and section.aor_angle:
            raise UnsupportedPktError(f"{name}: road ApplyAOR on an auxiliary link is unsupported")
        if flag != "False" and not (flag == "True" and kind in ("CreatePoint", "CreateAuxPoint", "CreateAuxLink")):
            raise UnsupportedPktError(f"{name}: unsupported ApplyAOR on {kind}")
        if action.get("Side") not in (*_NULL, "[Side]"):
            raise UnsupportedPktError(f"{name}: overriding the activity side is unsupported")
        if kind in ("InternalVariableDefine", "SetVariableValue", "SetOutputParameterValue"):
            declaration = kind == "InternalVariableDefine"
            output_assignment = kind == "SetOutputParameterValue"
            property_name, value_name = {
                "InternalVariableDefine": ("Variable", "DefaultValue"),
                "SetVariableValue": ("VariableName", "VariableValue"),
                "SetOutputParameterValue": ("OutputParammeter", "Value"),
            }[kind]
            reference = action.findtext(_SAC + kind + "." + property_name + "/" + _WF + "OutArgument", "").strip()
            value = action.findtext(_SAC + kind + "." + value_name + "/" + _WF + "InArgument")
            key = reference[1:-1].strip().casefold() if reference.startswith("[") and reference.endswith("]") else ""
            variable_type = "Double" if output_assignment and key in outputs else locals_.get(key)
            if (variable_type is None or value is None or (output_assignment and key not in outputs)
                    or declaration == (key in variables or key in strings)
                    or (declaration and (action.get("VariableType") != variable_type
                                         or action.get("VariableName", "").casefold() != key))):
                raise UnsupportedPktError(f"Unsupported PKT variable operation {reference!r}")
            if variable_type == "String":
                strings[key] = string_value(value.strip())
            else:
                variables[key], _ = dynamic(PktPosition(("0", "0"), formula(value.strip()), "0"))
                variable_prefixes[key] = len(operations)
            continue
        if kind in ("CreateLink", "CreateAuxLink") and action.get("IsEnabled", "True") == "True":
            number = action.get("LinkNumber")
            code = _labels(action, "LinkCodes", number, strings) if kind == "CreateLink" else None
            add_link(number, action.get("StartPoint"), action.get("EndPoint"), code)
            continue
        if kind == "CreateCurve":
            number, start, end = (action.get(attr) for attr in ("LinkNumber", "StartPoint", "EndPoint"))
            mode = action.get("CreationType")
            args = _arguments(action, kind)
            reference_key = {"Arc3Points": "ArcPoint2", "ArcGeneral": "CenterPoint"}.get(mode)
            if (not number or number in links or start not in points or end not in points
                    or reference_key is None or set(args) != {reference_key} or args[reference_key] not in coordinates):
                raise UnsupportedPktError(f"{number}: unsupported PKT arc")
            increments = action.get("NoIncrements")
            if not increments:
                raise UnsupportedPktError(f"{number}: missing PKT arc subdivision count")
            count = _evaluate_pkt_formula(formula(increments), params.get_value)
            if not 1 <= count <= 256 or count != int(count):
                raise ValueError(f"{number}: PKT arc subdivision count must be an integer between 1 and 256")
            segments = int(count)
            operation = PktArc(coordinates[start], coordinates[end], coordinates[args[reference_key]],
                               mode == "Arc3Points", segments)
            intermediates = tuple(f"_pkt_arc_{number}_{i}" for i in range(1, segments))
            locations = dynamic_locations(operation, segments - 1)
            for point, location in zip(intermediates, locations, strict=True):
                register_point(point, location, (number,))
            links[number] = start, end
            link_probes[number.casefold()] = start.casefold(), end.casefold()
            link_indices[number] = append_links((start, *intermediates, end), _labels(action, "LinkCodes", number, strings))
            arcs[number] = operation
            curved_links.add(number)
            continue
        if kind == "RoundDayLightActivity":
            args = _arguments(action, kind)
            number = action.get("LinkNumber")
            reference = action.get("DayLightLink")
            if (action.get("RoundOption") != "ArcRounding" or args.get("RoundBy") != "ByRadius"
                    or set(args) != {"RoundBy", "RoundParameter"} or not number or number in links
                    or reference not in links or reference in curved_links):
                raise UnsupportedPktError(f"{number}: unsupported daylight rounding")
            tessellation = action.get("Tessellation", "")
            if not re.fullmatch(r"[0-9]{1,3}", tessellation) or not 1 <= int(tessellation) <= 256:
                raise UnsupportedPktError(f"{number}: invalid daylight rounding tessellation")
            segments = int(tessellation)
            target = _target_argument(action.attrib, "Surface", TargetType.SURFACE, targets)
            if target is None:
                raise UnsupportedPktError(f"{number}: daylight rounding needs a surface target")
            endpoints = tuple(coordinates[point] for point in links[reference])
            operation = PktDaylightRounding(endpoints, target, formula(args["RoundParameter"]), segments)
            vertices = (action.get("StartPointName"),
                        *(f"_pkt_arc_{number}_{i}" for i in range(1, segments)),
                        action.get("EndPointName"))
            locations = dynamic_locations(operation, segments + 1)
            for index, (point, location) in enumerate(zip(vertices, locations, strict=True)):
                prop = "StartPointCodes" if index == 0 else "EndPointCodes"
                labels = _labels(action, prop, point, strings) if index in (0, segments) else (number,)
                register_point(point, location, labels)
            links[number] = vertices[0], vertices[-1]
            link_probes[number.casefold()] = vertices[0].casefold(), vertices[-1].casefold()
            link_indices[number] = append_links(vertices, _labels(action, "LinkCodes", number, strings))
            curved_links.add(number)
            continue
        if kind == "CreateShape":
            number = action.get("ShapeNumber")
            boundary = tuple(part.strip() for part in action.get("Links", "").split(","))
            if not number or any(link not in link_indices for link in boundary):
                raise UnsupportedPktError(f"Invalid PKT shape boundary {number!r}: {boundary}")
            labels = _labels(action, "ShapeCodes", number, strings)
            primary, *additional = (_code(ShapeCode, label) for label in labels)
            builder.add_shape(number, tuple(index for link in boundary for index in link_indices[link]), primary,
                              allow_multiple_rings=True, additional_codes=tuple(additional))
            continue
        if kind in ("LinkIntersection", "AuxIntersection"):
            args = _arguments(action, kind)
            if action.get("CreationType") == "IntersectionLinkPointSlope":
                prefix = "IntersectionLinkPointSlope_"
                line, point = (args.get(prefix + key) for key in ("FirstLink", "Point"))
                flag_keys = ("ExtendFirstLink", "ExtendSlope", "ReverseSlope")
                flags = [args.get(prefix + key, "False") for key in flag_keys]
                if (action.get("Index") != "0" or line not in links or line in curved_links
                        or point not in coordinates or point is None or "Slope2" not in args
                        or set(args) - {"Slope2", *(prefix + key for key in ("FirstLink", "Point", *flag_keys))}
                        or any(flag not in ("True", "False") for flag in flags)):
                    raise UnsupportedPktError(f"{name}: unsupported link and slope intersection")
                start, end = links[line]
                intersection = PktIntersection(
                    (coordinates[start], coordinates[end], coordinates[point]),
                    flags[0] == "True", flags[1] == "True", formula(args["Slope2"]), flags[2] == "True",
                )
                add_point(action, dynamic(intersection), auxiliary=kind == "AuxIntersection")
                continue
            flags = [args.get("ExtendFirstLink1", "False"), args.get("ExtendSecondLink1", "False")]
            pair = [args.get("FirstLink1"), args.get("SecondLink1")]
            index = action.get("Index")
            if (action.get("CreationType") != "IntersectionTwoLinks" or index not in ("0", "1")
                    or set(args) - {"FirstLink1", "SecondLink1", "ExtendFirstLink1", "ExtendSecondLink1"}
                    or any(flag not in ("True", "False") for flag in flags)
                    or any(link not in links for link in pair)):
                raise UnsupportedPktError(f"{name}: unsupported link intersection")
            first, second = pair
            if not curved_links.intersection(pair) and index == "0":
                endpoints = tuple(coordinates[point] for link in pair for point in links[link])
                intersection = PktIntersection(endpoints, flags[0] == "True", flags[1] == "True")
            elif ((first in arcs and second not in curved_links and flags[0] == "False")
                  or (second in arcs and first not in curved_links and flags[1] == "False")):
                arc_no, line_no = (first, second) if first in arcs else (second, first)
                endpoints = tuple(coordinates[point] for point in links[line_no])
                extension = flags[1] if arc_no == first else flags[0]
                intersection = PktArcLineIntersection(arcs[arc_no], endpoints, extension == "True", int(index))
            else:
                raise UnsupportedPktError(f"{name}: unsupported curved link intersection")
            add_point(action, dynamic(intersection), auxiliary=kind == "AuxIntersection")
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
        offset = elevation = surface = operation = None
        slope = False
        if mode == "DeltaXAndDeltaY" and set(args) == {"DeltaX1", "DeltaY1"}:
            dx, vertical = formula(args["DeltaX1"]), formula(args["DeltaY1"])
        elif mode == "SlopeAndDeltaX" and {"DeltaX2", "Slope2"} <= args.keys():
            if set(args) - {"DeltaX2", "Slope2", "OffsetTarget2", "ElevationTarget2", "Superelevation2"}:
                raise UnsupportedPktError(f"{number}: unsupported PKT point arguments")
            if args.get("Superelevation2") not in _NULL:
                raise UnsupportedPktError(f"{number}: superelevation is unsupported")
            dx, vertical = formula(args["DeltaX2"]), formula(args["Slope2"] or "0")
            offset = _target_argument(args, "OffsetTarget2", TargetType.OFFSET, targets)
            elevation = _target_argument(args, "ElevationTarget2", TargetType.ELEVATION, targets)
            slope = True
        elif mode == "AngleAndDistance":
            required = {"Angle8", "Distance8"}
            if (not required <= args.keys()
                    or set(args) - required - {"AngleReferencePoint8", "ReverseAngleReference8"}
                    or args.get("ReverseAngleReference8", "False") not in ("True", "False")):
                raise UnsupportedPktError(f"{number}: unsupported AngleAndDistance reference")
            reference = args.get("AngleReferencePoint8")
            if reference not in (*_NULL, "None") and reference not in coordinates:
                raise UnsupportedPktError(f"{number}: unknown angle reference point {reference!r}")
            operation = PktPolarPoint(coordinates[parent], formula(args["Angle8"]), formula(args["Distance8"]),
                                      coordinates.get(reference) if reference not in (*_NULL, "None") else None,
                                      args.get("ReverseAngleReference8") == "True")
        elif mode == "SlopeToSurface":
            required = {"Slope3", "SurfaceTarget3", "DeltaXForLayout3"}
            if (not required <= args.keys()
                    or set(args) - required - {"ReverseSlopeDirection3", "ShowErrors"}):
                raise UnsupportedPktError(f"{number}: unsupported PKT daylight arguments")
            reverse = args.get("ReverseSlopeDirection3", "False")
            if reverse not in ("True", "False") or args.get("ShowErrors", "True") not in ("True", "False"):
                raise UnsupportedPktError(f"{number}: unsupported PKT daylight flags")
            surface = _target_argument(args, "SurfaceTarget3", TargetType.SURFACE, targets)
            if surface is None:
                raise UnsupportedPktError(f"{number}: daylight requires a surface target")
            layout = formula(args["DeltaXForLayout3"])
            operation = PktDaylight(coordinates[parent], formula(args["Slope3"]), layout,
                                    surface, reverse=reverse == "True")
        elif mode == "SlopeAndDeltaY":
            required = {"Slope5", "DeltaY5"}
            optional = {"ReverseSlopeDirection5", "OffsetTarget5", "ElevationTarget5", "Superelevation5"}
            if not required <= args.keys() or set(args) - required - optional:
                raise UnsupportedPktError(f"{number}: unsupported PKT point arguments")
            if any(args.get(key) not in _NULL for key in ("OffsetTarget5", "ElevationTarget5", "Superelevation5")):
                raise UnsupportedPktError(f"{number}: SlopeAndDeltaY target and superelevation are unsupported")
            reverse = args.get("ReverseSlopeDirection5", "False")
            if reverse not in ("True", "False"):
                raise UnsupportedPktError(f"{number}: unsupported SlopeAndDeltaY direction")
            operation = PktSlopeAndDeltaY(coordinates[parent], formula(args["Slope5"]),
                                         formula(args["DeltaY5"]), number, reverse=reverse == "True")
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
        if operation is not None:
            location = dynamic(operation)
        elif slope or offset or elevation or surface or any(
            token in expr for token in (*_PKT_CALLS, *_PKT_CANT_FIELDS.values()) for expr in (dx, vertical)
        ):
            location = dynamic(PktPosition((parent_x, parent_z), dx, vertical, slope, offset, elevation, surface))
        else:
            location = f"({parent_x}) + ({dx})", f"({parent_z}) + ({vertical})"
        auxiliary = kind == "CreateAuxPoint"
        add_point(action, location, auxiliary)
        auto_link = action.get("AutoLink", "False")
        if auto_link == "True":
            link = action.get("AutoLinkGeometryName")
            if auxiliary and link in _NULL:
                link = f"_pkt_aux_link_{number}"
            code = None if auxiliary else _labels(action, "AutoLinkCodes", link, strings)
            add_link(link, parent, number, code)
        elif auto_link != "False":
            raise UnsupportedPktError(f"{number}: unsupported PKT auto link")
    if not (operations or targets or len(defaults) != len(inputs)):
        return builder._create()
    model = builder._create(PktSubassembly, operations=tuple(operations), pkt_targets=tuple(targets.values()),
                            _target_parameters=tuple(targets))
    return replace(model, param_set=defaults)


def load_pkt(
    path: str | Path, *, member: str | None = None, external_inputs: Mapping[str, float] | None = None,
) -> CustomSubassembly:
    """Read a metric PKT with supported cross-section geometry.

    For a ZIP collection, pass the PKT filename or full ZIP member name.
    Use external_inputs for known numeric inputs missing from the XAML declarations.
    """
    try:
        with _open_package(path, member) as archive:
            name, atc, xaml = _package_parts(archive)
            root = ET.fromstring(_xml_bytes(archive, xaml))
            return _build(root, name, ET.fromstring(_xml_bytes(archive, atc)), dict(external_inputs or {}))
    except (BadZipFile, ET.ParseError, SyntaxError, RecursionError) as error:
        raise ValueError(f"Invalid PKT package: {error}") from error
