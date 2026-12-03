"""LandXML 1.2 지표면의 완성된 TIN 삼각망 입출력."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

from myalignment._landxml import _TAGS, new_document, read_document, write_document
from myalignment.surface.tin_point import TinPoint
from myalignment.surface.triangle import Triangle

if TYPE_CHECKING:
    from myalignment.surface.tin_surface import TinSurface


def _ordered_vertices(face: Triangle, points: tuple[TinPoint, ...], seen: set) -> tuple[int, int, int]:
    """평면 면적과 중복 면을 검사하고 LandXML의 반시계 방향 순서를 반환한다."""
    a, b, c = face.vertices(points)
    cross = (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x)
    if cross == 0:
        raise ValueError(f"Zero-area TIN face: {face}")
    key = tuple(sorted((face.a, face.b, face.c)))
    if key in seen:
        raise ValueError(f"Duplicate TIN face: {face}")
    seen.add(key)
    if cross < 0:
        return face.a, face.c, face.b
    return face.a, face.b, face.c


def read_mesh(path: str | Path, name: str | None) -> tuple[str, tuple[TinPoint, ...], tuple[Triangle, ...]]:
    root, factor = read_document(path)
    surfaces = root.findall("Surfaces/Surface", _TAGS)
    selected = [s for s in surfaces if name is None or s.get("name") == name]
    if len(selected) != 1:
        raise ValueError(f"Expected one surface matching {name!r}, found {len(selected)}. Specify surface_name.")
    surface = selected[0]
    definition = surface.find("Definition", _TAGS)
    if definition is None or definition.get("surfType") != "TIN":
        raise ValueError("Expected a TIN surface Definition")
    surface_name = surface.get("name")
    if not surface_name or not surface_name.strip():
        raise ValueError("Expected a named LandXML surface")

    indices = {}
    vertices = []
    for node in definition.iterfind("Pnts/P", _TAGS):
        identifier = node.get("id")
        if not identifier or identifier in indices:
            raise ValueError(f"Missing or duplicate TIN point ID: {identifier!r}")
        try:
            north, east, elevation = (float(value) * factor for value in (node.text or "").split())
            point = TinPoint(east, north, elevation)
        except ValueError as error:
            raise ValueError(f"Invalid northing, easting or elevation at TIN point {identifier!r}") from error
        indices[identifier] = len(vertices)
        vertices.append(point)

    points = tuple(vertices)
    faces = []
    face_keys = set()
    active_indices = set()
    for node in definition.iterfind("Faces/F", _TAGS):
        hidden = node.get("i", "0")
        if hidden in ("1", "true"):
            continue
        if hidden not in ("0", "false"):
            raise ValueError(f"Invalid TIN face visibility: {hidden!r}")
        refs = (node.text or "").split()
        if len(refs) != 3:
            raise ValueError(f"Expected three point IDs in TIN face: {refs}")
        try:
            face = Triangle(*(indices[ref] for ref in refs))
        except KeyError as error:
            raise ValueError(f"Unknown TIN point ID in face: {error}") from error
        _ordered_vertices(face, points, face_keys)
        faces.append(face)
        active_indices.update((face.a, face.b, face.c))
    if not faces:
        raise ValueError("Expected at least one visible TIN face")
    # Hidden-only vertices would otherwise influence the TIN's extents and elevation range.
    if len(active_indices) != len(points):
        ordered = sorted(active_indices)
        remap = {old: new for new, old in enumerate(ordered)}
        points = tuple(points[i] for i in ordered)
        faces = [Triangle(remap[f.a], remap[f.b], remap[f.c]) for f in faces]
    return surface_name, points, tuple(faces)


def write_mesh(surface: TinSurface, path: str | Path) -> None:
    if not surface.name.strip() or not surface.triangles:
        raise ValueError("LandXML export requires a named TIN with at least one face")
    root = new_document()
    surfaces = ET.SubElement(root, "Surfaces")
    tin = ET.SubElement(surfaces, "Surface", name=surface.name)
    definition = ET.SubElement(tin, "Definition", surfType="TIN")
    nodes = ET.SubElement(definition, "Pnts")
    for identifier, point in enumerate(surface.points, start=1):
        ET.SubElement(nodes, "P", id=str(identifier)).text = f"{point.y} {point.x} {point.z}"
    faces = ET.SubElement(definition, "Faces")
    face_keys = set()
    for face in surface.triangles:
        ids = _ordered_vertices(face, surface.points, face_keys)
        ET.SubElement(faces, "F").text = " ".join(str(i + 1) for i in ids)

    write_document(root, path)
