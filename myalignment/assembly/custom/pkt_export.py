"""Save edited numeric defaults in a copy of a Subassembly Composer package."""
from __future__ import annotations

from collections.abc import Mapping
from copy import copy
import math
from pathlib import Path
import re
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from xml.dom import Node, minidom
from xml.parsers.expat import ExpatError
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from .pkt import UnsupportedPktError, _DEFAULT, _WF, _X, _open_package, _package_parts, _xml_bytes

_TYPES = {"InArgument(x:Double)": None, "InArgument(asw:Grade)": "Grade", "InArgument(asw:Slope)": "Slope"}
_DEFAULT_NS, _DEFAULT_PREFIX = _DEFAULT[1:].split("}")
_XAML_NS = _X[1:-1]


def _elements(node):
    return [child for child in node.childNodes if child.nodeType == Node.ELEMENT_NODE]


def _numeric_default(original: str, wrapper: str | None, value: str) -> str:
    if wrapper is None:
        number = original
        replacement = value
    else:
        match = re.fullmatch(rf"\[\s*new\s+{wrapper}\(\s*([^()]+?)\s*\)\s*\]", original)
        if match is None:
            raise UnsupportedPktError(f"Unsupported {wrapper} default: {original!r}")
        number = match[1]
        replacement = f"[new {wrapper}({value})]"
    try:
        if math.isfinite(float(number)):
            return replacement
    except ValueError:
        pass
    raise UnsupportedPktError(f"Expected a literal numeric PKT default, got {original!r}")


def _update_documents(xaml, catalog, values):
    root = xaml.documentElement
    if (root.namespaceURI, root.localName) != (_WF[1:-1], "Activity"):
        raise UnsupportedPktError("Expected a Subassembly Composer Activity")
    properties = [
        prop for members in _elements(root) if (members.namespaceURI, members.localName) == (_XAML_NS, "Members")
        for prop in _elements(members) if (prop.namespaceURI, prop.localName) == (_XAML_NS, "Property")
    ]
    params = catalog.getElementsByTagName("Params")
    if len(params) != 1:
        raise UnsupportedPktError("Expected one PKT catalog parameter list")
    catalog_params = _elements(params[0])

    for name, value in values.items():
        matches = [prop for prop in properties if prop.getAttribute("Name") == name]
        if len(matches) != 1:
            raise ValueError(f"Unknown or ambiguous PKT input parameter {name!r}")
        arg_type = matches[0].getAttribute("Type")
        if arg_type not in _TYPES:
            raise UnsupportedPktError(f"{name}: unsupported PKT input type {arg_type!r}")

        attr = root.getAttributeNodeNS(_DEFAULT_NS, _DEFAULT_PREFIX + name)
        if attr is None:
            raise UnsupportedPktError(f"{name}: expected an explicit XAML default")
        entries = [param for param in catalog_params if param.tagName == name]
        if len(entries) != 1 or entries[0].getAttribute("DataType") != "double" or _elements(entries[0]):
            raise UnsupportedPktError(f"{name}: expected one numeric ATC default")
        entry = entries[0]
        original = "".join(child.data for child in entry.childNodes if child.nodeType == Node.TEXT_NODE)
        _numeric_default(original, None, value)

        attr.value = _numeric_default(attr.value, _TYPES[arg_type], value)
        for child in list(entry.childNodes):
            if child.nodeType == Node.TEXT_NODE:
                entry.removeChild(child)
        entry.insertBefore(catalog.createTextNode(value), entry.firstChild)


def export_pkt(
    template: str | Path, destination: str | Path, *,
    parameters: Mapping[str, float], member: str | None = None,
) -> None:
    """Save a template copy with selected numeric XAML and ATC defaults updated.

    Set member to select a PKT inside a ZIP. The original template stays intact.
    """
    template, destination = Path(template), Path(destination)
    if template.resolve() == destination.resolve():
        raise ValueError("PKT export requires a destination distinct from its template")
    if not parameters:
        raise ValueError("Select at least one numeric PKT input parameter")
    values = {}
    for name, value in parameters.items():
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"{name}: PKT default must be a finite number")
        values[name] = str(value)

    try:
        with _open_package(template, member) as source:
            _, atc, xaml = _package_parts(source)
            if len(set(source.namelist())) != len(source.namelist()):
                raise ValueError("Duplicate member names in PKT template")
            with minidom.parseString(_xml_bytes(source, xaml)) as workflow:
                with minidom.parseString(_xml_bytes(source, atc)) as catalog:
                    _update_documents(workflow, catalog, values)
                    updated = {atc: catalog.toxml(encoding="utf-8"), xaml: workflow.toxml(encoding="utf-8")}

            _write_package(source, destination, updated)
    except (BadZipFile, ET.ParseError, ExpatError) as error:
        raise ValueError(f"Invalid PKT package: {error}") from error


def _write_package(source, destination, updated, *, old_stem="", new_stem=""):
    with TemporaryDirectory(dir=destination.parent) as temporary:
        output = Path(temporary) / "export.pkt"
        with ZipFile(output, "w") as archive:
            archive.comment = source.comment
            for info in source.infolist():
                target = copy(info)
                if old_stem and target.filename.startswith(old_stem + "."):
                    target.filename = new_stem + target.filename[len(old_stem):]
                if info.filename in updated:
                    archive.writestr(target, updated[info.filename])
                else:
                    with source.open(info) as reader, archive.open(target, "w") as writer:
                        copyfileobj(reader, writer)
        output.replace(destination)
