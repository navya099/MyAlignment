"""LandXML 1.2 exchange for alignment geometry, station equations and profiles."""
from __future__ import annotations

from dataclasses import replace
from itertools import groupby
import math
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

from cadgeom import Point2d

from myalignment._landxml import _NS, _TAGS, new_document, read_document, write_document
from myalignment.alignment.station_equation import StationEquation
from myalignment.alignment.station_equation_collection import StationEquationCollection
from myalignment.alignment.station_equation_type import StationEquationType
from myalignment.enitity.arc_entity import ArcEntity
from myalignment.enitity.entity_collection import AlignmentEntityCollection
from myalignment.enitity.line_entity import LineEntity
from myalignment.enitity.spiral_entity import SpiralEntity
from myalignment.enum.spiraltype import SpiralType
from myalignment.geometry.spiral_geometry import _SurveyCubic
from myalignment.profile import Profile, ProfileType
from myalignment.profile.profile_asymmetric_parabola import ProfileAsymmetricParabola
from myalignment.profile.profile_symmetric_parabola import ProfileSymmetricParabola
from myalignment.profile.profiletangent import ProfileTangent
from myalignment.utils import CurveDirection

if TYPE_CHECKING:
    from myalignment.alignment.alignment import Alignment

_XY_TOL = 1e-6
_STATION_TOL = 5e-5  # Civil 3D can round the last profile station to 0.1 mm.
_SPIRAL_TYPES = {"clothoid": SpiralType.Clothoid, "japaneseCubic": SpiralType.JapaneseCubic}
_ROTATIONS = {"ccw": CurveDirection.LEFT, "cw": CurveDirection.RIGHT}


def _tag(node):
    return node.tag.removeprefix(f"{{{_NS}}}")


def _finite(value, factor=1.0):
    number = float(value) * factor
    if not math.isfinite(number):
        raise ValueError(f"Expected a finite number, got {value!r}")
    return number


def _measure(node, name, factor, default=None):
    value = node.get(name, default)
    if value is None:
        raise ValueError(f"{_tag(node)} requires {name}")
    return _finite(value, factor)


def _name(node):
    name = node.get("name", "")
    if not name.strip():
        raise ValueError(f"{_tag(node)} requires a name")
    return name


def _values(node, factor):
    return tuple(_finite(value, factor) for value in (node.text or "").split())


def _xy(node, tag, factor):
    point = node.find(tag, _TAGS)
    if point is None:
        raise ValueError(f"{_tag(node)} requires {tag}")
    values = _values(point, factor)
    if len(values) != 2:
        raise ValueError(f"{tag} requires northing and easting")
    north, east = values
    return Point2d(east, north)


def _bearing(start, end):
    return math.atan2(end.y - start.y, end.x - start.x)


def _positive(value):
    if value <= 0:
        raise ValueError("Curve lengths and radii must be positive")
    return value


def _arc(node, start, station, factor):
    direction = _ROTATIONS.get(node.get("rot"))
    if direction is None or node.get("crvType", "arc") != "arc":
        raise ValueError("Expected a circular arc with rot=cw or ccw")
    radius = _positive(_measure(node, "radius", factor))
    center = _xy(node, "Center", factor)
    length = _positive(_measure(node, "length", factor))
    if length / radius > math.tau + 1e-10:
        raise ValueError("Circular arc exceeds one revolution")
    if abs(center.distance_to(start) - radius) > _XY_TOL:
        raise ValueError("Arc radius disagrees with its center and start")
    sign = 1 if direction is CurveDirection.LEFT else -1
    azimuth = _bearing(center, start) + sign * math.pi / 2
    # The geometry model represents sweeps of at most 180° in one entity.
    delta = length / radius
    count = math.ceil(delta / math.pi)
    for _ in range(count):
        arc = ArcEntity.create(start, azimuth, radius, delta / count, direction, station)
        yield arc
        start, azimuth, station = arc.end_coord, arc.end_azimuth, arc.end_station


def _spiral(node, start, end, station, factor):
    kind = _SPIRAL_TYPES.get(node.get("spiType"))
    direction = _ROTATIONS.get(node.get("rot"))
    if kind is None or direction is None:
        raise ValueError(f"Unsupported spiral type or rotation: {node.get('spiType')!r}, {node.get('rot')!r}")
    radius_start, radius_end = node.get("radiusStart", ""), node.get("radiusEnd", "")
    if (radius_start.upper() == "INF") == (radius_end.upper() == "INF"):
        raise ValueError("A spiral requires one infinite radius and one finite radius")
    is_exit = radius_end.upper() == "INF"
    radius = _positive(_finite(radius_start if is_exit else radius_end, factor))
    length = _positive(_measure(node, "length", factor))
    if is_exit:
        start, end = end, start
        direction = CurveDirection.RIGHT if direction is CurveDirection.LEFT else CurveDirection.LEFT
    sign = 1 if direction is CurveDirection.LEFT else -1
    spiral = SpiralEntity.create(start, 0, radius, length, kind, direction, station)
    geometry = spiral.geometry
    if kind is SpiralType.JapaneseCubic:
        x = _positive(_measure(node, "totalX", factor))
        y = _positive(abs(_measure(node, "totalY", factor)))
        geometry = replace(geometry, _survey_cubic=_SurveyCubic(x, y))
    else:
        # Preserve the native series for its own exports and use integrated
        # clothoid coordinates when they better match a survey file.
        exact = replace(geometry, _integrate_clothoid=True)
        chord = start.distance_to(end)
        if abs(math.hypot(*exact._spiral_xy(length, kind)) - chord) < abs(
            math.hypot(*geometry._spiral_xy(length, kind)) - chord
        ):
            geometry = exact
        x, y = geometry._spiral_xy(length, kind)
    azimuth = _bearing(start, end) - math.atan2(sign * y, x)
    spiral = replace(spiral, start_azimuth=azimuth, geometry=replace(geometry, start_azimuth=azimuth))
    return spiral.reversed() if is_exit else spiral


def _geometry(alignment, factor, station):
    geometry = alignment.find("CoordGeom", _TAGS)
    if geometry is None or not len(geometry):
        raise ValueError("Alignment requires CoordGeom")
    start_station = station
    entities = []
    for index, node in enumerate(geometry, start=1):
        kind = _tag(node)
        try:
            start, end = (_xy(node, tag, factor) for tag in ("Start", "End"))
            if kind == "Line":
                entity = LineEntity.create(start, end, station)
                segment = (entity,)
                length = _measure(node, "length", factor) if "length" in node.attrib else entity.length
                if abs(entity.length - length) > _XY_TOL:
                    raise ValueError("Line length disagrees with its endpoints")
            elif kind == "Curve":
                segment = tuple(_arc(node, start, station, factor))
            elif kind == "Spiral":
                segment = (_spiral(node, start, end, station, factor),)
            else:
                raise ValueError(f"Unsupported geometry {kind!r}")
            if segment[0].start_coord.distance_to(start) > _XY_TOL or segment[-1].end_coord.distance_to(end) > _XY_TOL:
                raise ValueError("Computed geometry disagrees with the recorded endpoints")
        except ValueError as error:
            raise ValueError(f"CoordGeom element {index} ({kind}): {error}") from error
        entities.extend(segment)
        station = segment[-1].end_station
    declared_length = _measure(alignment, "length", factor)
    if abs(station - start_station - declared_length) > _STATION_TOL:
        raise ValueError("Alignment length disagrees with CoordGeom")
    return AlignmentEntityCollection(tuple(entities))


def _station_equations(alignment, factor):
    equations = []
    for node in alignment.findall("StaEquation", _TAGS):
        raw = _measure(node, "staInternal", factor)
        back = _measure(node, "staBack", factor)
        ahead = _measure(node, "staAhead", factor)
        try:
            direction = StationEquationType(node.get("staIncrement", "increasing").capitalize())
        except ValueError as error:
            raise ValueError("Unsupported StaEquation staIncrement") from error
        expected = equations[-1].station_ahead + equations[-1].equation_type.sign * (
            raw - equations[-1].raw_station_back
        ) if equations else raw
        if abs(expected - back) > _STATION_TOL:
            raise ValueError("StaEquation staBack disagrees with the preceding station system")
        equations.append(StationEquation(raw, ahead, direction, node.get("desc", "")))
    return StationEquationCollection(tuple(equations))


def _fit_profile_endpoints(rows, bounds):
    if bounds is not None and len(rows) >= 2:
        # Match Civil 3D's sometimes separately rounded profile and alignment endpoints.
        for index, bound in zip((0, -1), bounds):
            station, *values = rows[index]
            if abs(station - bound) <= _STATION_TOL:
                rows[index] = (bound, *values)
    return rows


def _profile(node, factor, bounds=None):
    name = _name(node)
    kind = _tag(node)
    if kind == "ProfSurf":
        points = []
        for child in node:
            if _tag(child) == "PntList2D":
                values = _values(child, factor)
                if len(values) % 2:
                    raise ValueError(f"Incomplete PntList2D in profile {name!r}")
                points.extend(zip(values[::2], values[1::2]))
            elif _tag(child) != "Feature":
                raise ValueError(f"Unsupported ProfSurf element {_tag(child)!r}")
        # Civil 3D can repeat the exact same point at the end of a ProfSurf.
        points = [point for point, _ in groupby(points)]
        return Profile.from_points(_fit_profile_endpoints(points, bounds), name=name)
    if kind != "ProfAlign":
        raise ValueError(f"Unsupported Profile element {kind!r}")
    rows = []
    for child in node:
        tag = _tag(child)
        if tag == "Feature":
            continue
        station, elevation = _values(child, factor)
        if tag == "PVI":
            curve = None
        elif tag == "ParaCurve":
            curve = _positive(_measure(child, "length", factor))
        elif tag in ("UnsymParaCurve", "AsymParaCurve"):
            curve = tuple(_positive(_measure(child, attr, factor)) for attr in ("lengthIn", "lengthOut"))
        else:
            raise ValueError(f"Unsupported profile geometry {tag!r} in {name!r}")
        rows.append((station, elevation, curve))
    return Profile.from_pvis(_fit_profile_endpoints(rows, bounds), name=name)


def read_alignment(path, name, cls):
    root, factor = read_document(path)
    nodes = [node for node in root.findall("Alignments/Alignment", _TAGS)
             if name is None or node.get("name") == name]
    if len(nodes) != 1:
        raise ValueError(f"Expected one alignment matching {name!r}, found {len(nodes)}. Specify alignment_name.")
    node = nodes[0]
    name = _name(node)
    start = _measure(node, "staStart", factor)
    entities = _geometry(node, factor, start)
    bounds = entities.start_station, entities.end_station
    profiles = tuple(_profile(item, factor, bounds) for group in node.findall("Profile", _TAGS) for item in group
                     if _tag(item) != "Feature")
    if len({profile.name for profile in profiles}) != len(profiles):
        raise ValueError("LandXML profiles on the same alignment must have distinct names")
    return cls(name=name, entities=entities, profiles=profiles, station_equations=_station_equations(node, factor))


def _write_xy(node, tag, point):
    ET.SubElement(node, tag).text = f"{point.y} {point.x}"


def _direction_degrees(angle):
    return math.degrees(angle % math.tau)


def _write_entity(parent, entity):
    if isinstance(entity, LineEntity):
        node = ET.SubElement(parent, "Line", length=str(entity.length),
                             dir=str(_direction_degrees(entity.start_azimuth)))
        _write_xy(node, "Start", entity.start_coord)
        _write_xy(node, "End", entity.end_coord)
        return
    if isinstance(entity, ArcEntity):
        radius = entity.geometry.radius
        sign = 1 if entity.geometry.direction is CurveDirection.LEFT else -1
        azimuth = entity.start_azimuth
        start = entity.start_coord
        center = Point2d(start.x - sign * radius * math.sin(azimuth),
                         start.y + sign * radius * math.cos(azimuth))
        node = ET.SubElement(parent, "Curve", rot="ccw" if sign == 1 else "cw",
                             crvType="arc", radius=str(radius), length=str(entity.length),
                             delta=str(math.degrees(entity.length / radius)),
                             dirStart=str(_direction_degrees(azimuth)),
                             dirEnd=str(_direction_degrees(entity.end_azimuth)))
        _write_xy(node, "Start", start)
        _write_xy(node, "Center", center)
        _write_xy(node, "End", entity.end_coord)
        return
    if not isinstance(entity, SpiralEntity):
        raise ValueError(f"Unsupported LandXML entity: {type(entity).__name__}")
    geometry = entity.geometry
    kind = next((key for key, value in _SPIRAL_TYPES.items() if value is geometry.spiral_type), None)
    if kind is None or geometry._offset:
        raise ValueError("Unsupported LandXML spiral type or parallel spiral")
    length = entity.length
    x, y = geometry._spiral_xy(length, geometry.spiral_type)
    theta = geometry._spiral_tangent(length)
    if kind == "japaneseCubic" and abs(math.atan2(3 * y, x) - theta) > 1e-9:
        raise ValueError("The native Japanese cubic differs from the LandXML Japanese cubic")
    radius = str(geometry.radius)
    node = ET.SubElement(parent, "Spiral", spiType=kind, length=str(length),
                         rot="ccw" if geometry.direction is CurveDirection.LEFT else "cw",
                         radiusStart=radius if geometry.is_reversed else "INF",
                         radiusEnd="INF" if geometry.is_reversed else radius,
                         totalX=str(x), totalY=str(y), theta=str(math.degrees(theta)))
    _write_xy(node, "Start", entity.start_coord)
    sine = abs(math.sin(theta))
    if sine > 1e-12:
        long_tangent = x - y / math.tan(theta)
        origin, azimuth = entity.start_coord, entity.start_azimuth
        if geometry.is_reversed:
            origin, azimuth = entity.end_coord, entity.end_azimuth + math.pi
        _write_xy(node, "PI", Point2d(origin.x + long_tangent * math.cos(azimuth),
                                     origin.y + long_tangent * math.sin(azimuth)))
        node.set("tanLong", str(long_tangent))
        node.set("tanShort", str(y / sine))
    _write_xy(node, "End", entity.end_coord)


def _write_profile(parent, profile):
    entities = profile.entities.entities
    if not entities or not profile.name.strip():
        raise ValueError("LandXML export requires nonempty, named profiles")
    if profile.profile_type is ProfileType.EG:
        if not all(isinstance(entity, ProfileTangent) for entity in entities):
            raise ValueError("LandXML ProfSurf requires a piecewise linear ground profile")
        node = ET.SubElement(parent, "ProfSurf", name=profile.name)
        points = [(entities[0].start_station, entities[0].start_elevation)]
        points.extend((entity.end_station, entity.end_elevation) for entity in entities)
        ET.SubElement(node, "PntList2D").text = " ".join(f"{sta} {z}" for sta, z in points)
        _profile(node, 1.0)
        return
    node = ET.SubElement(parent, "ProfAlign", name=profile.name)
    ET.SubElement(node, "PVI").text = f"{profile.start_station} {entities[0].start_elevation}"
    for index, entity in enumerate(entities):
        if isinstance(entity, ProfileTangent):
            if index + 1 < len(entities) and isinstance(entities[index + 1], ProfileTangent):
                ET.SubElement(node, "PVI").text = f"{entity.end_station} {entity.end_elevation}"
            continue
        if isinstance(entity, ProfileSymmetricParabola):
            item = ET.SubElement(node, "ParaCurve", length=str(entity._curve_length))
        elif isinstance(entity, ProfileAsymmetricParabola):
            item = ET.SubElement(node, "UnsymParaCurve",
                                 lengthIn=str(entity._length_in), lengthOut=str(entity._length_out))
        else:
            raise ValueError(f"Unsupported LandXML profile element: {type(entity).__name__}")
        item.text = f"{entity.pvi_station} {entity.pvi_elevation}"
    ET.SubElement(node, "PVI").text = f"{profile.end_station} {entities[-1].end_elevation}"
    rebuilt = _profile(node, 1.0)
    for entity in entities:
        for fraction in (0.25, 0.5, 0.75):
            station = entity.start_station + entity.length * fraction
            if (abs(rebuilt.elevation_at(station) - entity.elevation_at(station)) > 1e-6
                    or abs(rebuilt.grade_at(station) - entity.grade_at(station)) > 1e-8):
                raise ValueError(f"Profile {profile.name!r} cannot be represented by continuous PVI geometry")


def write_alignment(alignment: Alignment, path):
    if not alignment.name.strip() or not alignment.is_valid:
        raise ValueError("LandXML export requires a named, nonempty alignment")
    root = new_document()
    group = ET.SubElement(root, "Alignments")
    node = ET.SubElement(group, "Alignment", name=alignment.name, length=str(alignment.length),
                         staStart=str(alignment.start_station))
    geometry = ET.SubElement(node, "CoordGeom")
    for entity in alignment.entities:
        _write_entity(geometry, entity)
    if len({p.name for p in alignment.profiles}) != len(alignment.profiles):
        raise ValueError("LandXML profiles on the same alignment must have distinct names")
    if alignment.profiles:
        group = ET.SubElement(node, "Profile", name=alignment.name)
        for profile in alignment.profiles:
            _write_profile(group, profile)
    previous = None
    for equation in alignment.station_equations:
        raw = equation.raw_station_back
        back = previous.station_ahead + previous.equation_type.sign * (
            raw - previous.raw_station_back
        ) if previous else raw
        ET.SubElement(node, "StaEquation", staInternal=str(raw), staBack=str(back),
                      staAhead=str(equation.station_ahead), staIncrement=equation.equation_type.value.lower(),
                      **({"desc": equation.comment} if equation.comment else {}))
        previous = equation
    write_document(root, path)
