"""Evaluate supported PKT reference geometry in section coordinates."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
import math

from myalignment.assembly.custom.custom_subassembly import CustomSubassembly
from myalignment.assembly.parameter.parameter_set import ParameterSet, _evaluate_formula
from myalignment.assembly.section_context import SectionContext
from myalignment.assembly.parameterized.parametric_slope import _intersect
from myalignment.target.mapping import TargetMapping
from myalignment.cant.curve import CantPivotMethod
from myalignment.target.target_type import TargetType


def _evaluate_pkt_formula(expression, lookup):
    return _evaluate_formula(expression, lookup, pkt_expressions=True)


@dataclass(frozen=True, slots=True)
class PktTarget:
    name: str
    kind: TargetType
    preview: float | None = None


@dataclass(frozen=True, slots=True)
class PktPosition:
    parent: tuple[str, str]
    dx: str
    vertical: str
    slope: bool = False
    offset: PktTarget | None = None
    elevation: PktTarget | None = None
    surface: PktTarget | None = None

    def evaluate(self, lookup, target_value):
        parent_x, parent_z = (_evaluate_pkt_formula(expr, lookup) for expr in self.parent)
        x = parent_x + _evaluate_pkt_formula(self.dx, lookup)
        if self.offset is not None:
            target_x = target_value(self.offset, x)
            if target_x is not None:
                x = target_x
        vertical = _evaluate_pkt_formula(self.vertical, lookup)
        z = parent_z + (vertical * abs(x - parent_x) if self.slope else vertical)
        target = self.elevation or self.surface
        if target is not None:
            target_z = target_value(target, x)
            if target_z is not None:
                z = target_z
        return x, z


@dataclass(frozen=True, slots=True)
class PktSlopeAndDeltaY:
    parent: tuple[str, str]
    slope: str
    delta_y: str
    point_number: str
    reverse: bool = False

    def evaluate(self, lookup, target_value):
        x, z = (_evaluate_pkt_formula(expr, lookup) for expr in self.parent)
        slope = _evaluate_pkt_formula(self.slope, lookup)
        dz = _evaluate_pkt_formula(self.delta_y, lookup)
        if slope == 0:
            raise ValueError(f"{self.point_number}: SlopeAndDeltaY requires a nonzero slope")
        # SAC's slope sign describes climbing or falling along the chosen ray.
        distance = abs(dz / slope)
        return x - distance if self.reverse else x + distance, z + dz


@dataclass(frozen=True, slots=True)
class PktDaylight:
    parent: tuple[str, str]
    slope: str
    layout_dx: str
    target: PktTarget
    reverse: bool = False

    def evaluate(self, lookup, surface_hit):
        x, z = (_evaluate_pkt_formula(expr, lookup) for expr in self.parent)
        slope = _evaluate_pkt_formula(self.slope, lookup)
        direction = -1 if self.reverse else 1
        distance = surface_hit(self.target, x, z, direction, slope)
        if distance is None:
            distance = abs(_evaluate_pkt_formula(self.layout_dx, lookup))
        return x + direction * distance, z + slope * distance


@dataclass(frozen=True, slots=True)
class PktIntersection:
    endpoints: tuple[tuple[str, str], ...]
    extend_first: bool
    extend_second: bool
    ray_slope: str | None = None
    reverse_ray: bool = False

    def evaluate(self, lookup, target_value):
        locations = tuple(tuple(_evaluate_pkt_formula(expr, lookup) for expr in point)
                          for point in self.endpoints)
        a, b, c = locations[:3]
        ux, uz = b[0] - a[0], b[1] - a[1]
        if self.ray_slope is None:
            d = locations[3]
            vx, vz = d[0] - c[0], d[1] - c[1]
            limit = 1 + 1e-9
        else:
            vx, vz = (-1 if self.reverse_ray else 1), _evaluate_pkt_formula(self.ray_slope, lookup)
            limit = math.inf
        wx, wz = c[0] - a[0], c[1] - a[1]
        determinant = ux * vz - uz * vx
        if abs(determinant) <= 1e-12 * math.hypot(ux, uz) * math.hypot(vx, vz):
            raise ValueError("PKT intersection requires two nonparallel links")
        t = (wx * vz - wz * vx) / determinant
        s = (wx * uz - wz * ux) / determinant
        if ((not self.extend_first and not -1e-9 <= t <= 1 + 1e-9)
                or (not self.extend_second and not -1e-9 <= s <= limit)):
            raise ValueError("PKT intersection lies outside its reference links")
        return a[0] + t * ux, a[1] + t * uz


@dataclass(frozen=True, slots=True)
class PktDaylightRounding:
    endpoints: tuple[tuple[str, str], tuple[str, str]]
    target: PktTarget
    radius: str
    segments: int

    def evaluate(self, lookup, surface_segments):
        start, corner = (tuple(_evaluate_pkt_formula(expr, lookup) for expr in point)
                         for point in self.endpoints)
        radius = _evaluate_pkt_formula(self.radius, lookup)
        dx, dz = corner[0] - start[0], corner[1] - start[1]
        length = math.hypot(dx, dz)
        if radius <= 0 or length == 0 or dx == 0:
            raise ValueError("PKT daylight rounding requires a positive radius and a nonvertical daylight link")
        ux, uz = dx / length, dz / length
        direction = math.copysign(1, dx)
        tolerance = 1e-8

        for segment in surface_segments(self.target):
            a, b = sorted(segment, key=lambda point: direction * point[0])
            vx, vz = b[0] - a[0], b[1] - a[1]
            span = math.hypot(vx, vz)
            if abs(vx) <= tolerance:
                continue
            vx, vz = vx / span, vz / span
            along = (corner[0] - a[0]) / vx
            if not -tolerance <= along < span - tolerance:
                continue
            if abs(a[1] + along * vz - corner[1]) > tolerance:
                continue
            turn = math.atan2(ux * vz - uz * vx, ux * vx + uz * vz)
            if abs(turn) <= tolerance:
                continue
            tangent = radius * math.tan(abs(turn) / 2)
            if tangent > min(length, span - along) + tolerance:
                continue
            x, z = corner[0] - tangent * ux, corner[1] - tangent * uz
            rotation_sign = math.copysign(1, turn)
            cx, cz = x - rotation_sign * radius * uz, z + rotation_sign * radius * ux
            angle = math.atan2(z - cz, x - cx)
            vertices = [(x, z)]
            for step in range(1, self.segments):
                theta = angle + turn * step / self.segments
                vertices.append((cx + radius * math.cos(theta), cz + radius * math.sin(theta)))
            vertices.append((corner[0] + tangent * vx, corner[1] + tangent * vz))
            return tuple(value for vertex in vertices for value in vertex)
        raise ValueError(f"{self.target.name}: daylight rounding cannot fit its radius at the surface intersection")


@dataclass(frozen=True, slots=True)
class PktAorPoint:
    coordinate: tuple[str, str]

    def evaluate(self, lookup, rotate):
        return rotate(*(_evaluate_pkt_formula(expr, lookup) for expr in self.coordinate))


@dataclass(frozen=True, slots=True)
class PktPolarPoint:
    parent: tuple[str, str]
    angle: str
    distance: str
    reference: tuple[str, str] | None = None
    reverse: bool = False

    def evaluate(self, lookup, target_value):
        x, z = (_evaluate_pkt_formula(expr, lookup) for expr in self.parent)
        angle = math.radians(_evaluate_pkt_formula(self.angle, lookup))
        distance = _evaluate_pkt_formula(self.distance, lookup)
        if self.reference is not None:
            rx, rz = (_evaluate_pkt_formula(expr, lookup) for expr in self.reference)
            if math.hypot(rx - x, rz - z) <= 1e-12:
                raise ValueError("PKT angle reference point must differ from the parent point")
            angle += math.atan2(rz - z, rx - x)
        if self.reverse:
            angle += math.pi
        return x + distance * math.cos(angle), z + distance * math.sin(angle)


@dataclass(frozen=True, slots=True)
class PktArc:
    start: tuple[str, str]
    end: tuple[str, str]
    reference: tuple[str, str]
    through_point: bool
    segments: int

    def circle_at(self, lookup):
        a, b, ref = (tuple(_evaluate_pkt_formula(expr, lookup) for expr in point)
                     for point in (self.start, self.end, self.reference))
        if self.through_point:
            ux, uz = ref[0] - a[0], ref[1] - a[1]
            vx, vz = b[0] - a[0], b[1] - a[1]
            determinant = 2 * (ux * vz - uz * vx)
            if abs(determinant) <= 1e-12 * math.hypot(ux, uz) * math.hypot(vx, vz):
                raise ValueError("PKT three-point arc requires non-collinear points")
            u2, v2 = ux * ux + uz * uz, vx * vx + vz * vz
            center = (a[0] + (u2 * vz - v2 * uz) / determinant,
                      a[1] + (ux * v2 - vx * u2) / determinant)
        else:
            center = ref

        ax, az = a[0] - center[0], a[1] - center[1]
        bx, bz = b[0] - center[0], b[1] - center[1]
        radius = math.hypot(ax, az)
        if radius == 0 or a == b or not math.isclose(radius, math.hypot(bx, bz), rel_tol=1e-9, abs_tol=1e-9):
            raise ValueError("PKT arc endpoints must be distinct and at the same radius")
        start_angle = math.atan2(az, ax)
        sweep = math.atan2(bz, bx) - start_angle
        if self.through_point:
            sweep %= math.tau
            mid_angle = math.atan2(ref[1] - center[1], ref[0] - center[0])
            if (mid_angle - start_angle) % math.tau > sweep:
                sweep -= math.tau
        else:
            sweep = math.remainder(sweep, math.tau)

        return center, radius, start_angle, sweep

    def evaluate(self, lookup, target_value):
        (cx, cz), radius, start_angle, sweep = self.circle_at(lookup)
        vertices = []
        for index in range(1, self.segments):
            angle = start_angle + sweep * index / self.segments
            vertices.extend((cx + radius * math.cos(angle), cz + radius * math.sin(angle)))
        return tuple(vertices)


@dataclass(frozen=True, slots=True)
class PktArcLineIntersection:
    arc: PktArc
    endpoints: tuple[tuple[str, str], tuple[str, str]]
    extend_line: bool
    index: int

    def evaluate(self, lookup, target_value):
        (cx, cz), radius, start_angle, sweep = self.arc.circle_at(lookup)
        (sx, sz), (ex, ez) = (tuple(_evaluate_pkt_formula(expr, lookup) for expr in point)
                              for point in self.endpoints)
        length = math.hypot(ex - sx, ez - sz)
        if length == 0:
            raise ValueError("PKT arc intersection requires a nonzero line")
        ux, uz = (ex - sx) / length, (ez - sz) / length
        projection = (cx - sx) * ux + (cz - sz) * uz
        separation = (cx - sx) * uz - (cz - sz) * ux
        radicand = (radius - abs(separation)) * (radius + abs(separation))
        tolerance = 1e-9
        distances = ()
        if math.isclose(abs(separation), radius, rel_tol=1e-12, abs_tol=1e-12):
            distances = (projection,)
        elif radicand > 0:
            offset = math.sqrt(radicand)
            distances = (projection - offset, projection + offset)
        hits = []
        for distance in distances:
            if not self.extend_line and not -tolerance <= distance <= length + tolerance:
                continue
            x, z = sx + distance * ux, sz + distance * uz
            angle = math.atan2(z - cz, x - cx)
            delta = ((angle - start_angle) if sweep >= 0 else (start_angle - angle)) % math.tau
            if delta <= abs(sweep) + tolerance or math.tau - delta <= tolerance:
                hits.append((x, z))
        if self.index >= len(hits):
            raise ValueError("PKT arc and line do not have the requested intersection")
        return hits[self.index]


PktOperation = PktPosition | PktIntersection | PktDaylight | PktSlopeAndDeltaY | PktDaylightRounding | PktAorPoint | PktPolarPoint | PktArc | PktArcLineIntersection
PktOperations = tuple[tuple[tuple[str, ...], PktOperation], ...]


_PKT_CANT_FIELDS = {
    "isdefined": "_pkt_cant_defined",
    "leftraildeltaelevation": "_pkt_cant_left",
    "rightraildeltaelevation": "_pkt_cant_right",
    "pivottype": "_pkt_cant_pivot",
}


@dataclass(frozen=True, slots=True)
class PktSection:
    mapping: TargetMapping | None = None
    context: SectionContext | None = None
    origin_x: float = 0.0
    origin_z: float = 0.0
    sign: int = 1
    aor_angle: float = 0.0
    cant: tuple[float, float, int] | None = None

    @property
    def is_layout(self):
        return self.context is None and self.mapping is None

    def target_key(self, target):
        ref = self.mapping.get(target.name) if self.mapping is not None else None
        if ref is not None and ref.target_type is not target.kind:
            raise ValueError(f"{target.name}: expected {target.kind.value} target")
        return (ref.object_name, True) if ref is not None else (target.name, False)

    def valid(self, target):
        if self.is_layout:
            return target.preview is not None
        key, _ = self.target_key(target)
        context = self.context
        if context is None:
            return False
        if target.kind is TargetType.OFFSET:
            return key in context.target_offsets
        if context.surface_section_at is not None:
            return next(iter(context.surface_section_at(key)), None) is not None
        return self.surface_elevation(key, 0) is not None

    def surface_elevation(self, key, x):
        context = self.context
        if context is None or context.surface_elevation_at is None:
            return None
        return context.surface_elevation_at(key, self.origin_x + x * self.sign)

    def target_value(self, target, x):
        if self.is_layout:
            return target.preview
        key, mapped = self.target_key(target)
        context = self.context
        if context is None:
            if mapped:
                raise ValueError(f"{target.name}: target requires a section context")
            return None
        if target.kind is TargetType.OFFSET:
            offset = context.target_offsets.get(key)
            value = None if offset is None else (offset - self.origin_x) / self.sign
        else:
            elevation = (self.surface_elevation(key, x) if target.kind is TargetType.SURFACE
                         else context.values.get(key))
            value = (None if elevation is None or context.base_elevation is None
                     else elevation - context.base_elevation - self.origin_z)
        if value is None and mapped:
            raise ValueError(f"{target.name}: no target value for {key!r} at station {context.station}")
        return value

    def require_offset(self, target):
        offset = self.target_value(target, 0)
        if offset is None:
            raise ValueError(f"{target.name}: PKT condition requires a valid offset target")
        return offset

    def distance_to_surface(self, target, x, z):
        key, _ = self.target_key(target)
        elevation = self.surface_elevation(key, x)
        context = self.context
        if context is None or elevation is None or context.base_elevation is None:
            raise ValueError(f"{target.name}: DistanceToSurface requires a surface elevation and a base elevation")
        return context.base_elevation + self.origin_z + z - elevation

    def surface_hit(self, target, x, z, direction, slope):
        if self.is_layout:
            return None
        key, _ = self.target_key(target)
        context = self.context
        if context is None or context.surface_section_at is None or context.base_elevation is None:
            raise ValueError(f"{target.name}: daylight requires surface sections and a base elevation")
        offset = self.origin_x + x * self.sign
        elevation = context.base_elevation + self.origin_z + z
        hits = (_intersect(segment, offset, elevation, self.sign * direction, slope)
                for segment in context.surface_section_at(key))
        distance = min((hit for hit in hits if hit is not None), default=None)
        if distance is None:
            raise ValueError(f"{target.name}: no daylight intersection at station {context.station}")
        return distance

    def local_surface_segments(self, target):
        key, _ = self.target_key(target)
        context = self.context
        if context is None or context.surface_section_at is None or context.base_elevation is None:
            raise ValueError(f"{target.name}: daylight rounding requires surface sections and a base elevation")
        elevation = context.base_elevation + self.origin_z
        for a, b in context.surface_section_at(key):
            yield (((a[0] - self.origin_x) / self.sign, a[1] - elevation),
                   ((b[0] - self.origin_x) / self.sign, b[1] - elevation))

    def rotate(self, x, z):
        cosine, sine = math.cos(self.aor_angle), math.sin(self.aor_angle)
        return x * cosine - z * sine, x * sine + z * cosine

    def evaluate_operations(self, params, operations):
        left, right, pivot = self.cant or (0.0, 0.0, -1)
        values = {p.name: p.current for p in params}
        values.update(_pkt_cant_defined=int(self.cant is not None), _pkt_cant_left=left,
                      _pkt_cant_right=right, _pkt_cant_pivot=pivot)
        generated = {}

        def lookup(key):
            return generated[key] if key in generated else values[key]

        for names, operation in operations:
            if isinstance(operation, PktDaylightRounding):
                resolver = self.local_surface_segments
            elif isinstance(operation, PktDaylight):
                resolver = self.surface_hit
            elif isinstance(operation, PktAorPoint):
                resolver = self.rotate
            else:
                resolver = self.target_value
            generated.update(zip(names, operation.evaluate(lookup, resolver), strict=True))
        return generated


@dataclass(frozen=True, slots=True)
class PktSubassembly(CustomSubassembly):
    operations: PktOperations = ()
    pkt_targets: tuple[PktTarget, ...] = ()

    def _section(self, mapping, context, origin_x, origin_z, sign):
        angle = 0.0
        cant = None
        station = self.current_station if context is None else context.station
        if context is not None and context.binding_station is not None:
            station = context.binding_station
        if self.superelevation_binding is not None:
            angle = math.atan(self.superelevation_binding.slope_at(station))
        if self.cant_binding is not None:
            left, right = self.cant_binding.rail_offsets_at(station)
            method = self.cant_binding.pivot_method
            if method is CantPivotMethod.CENTERLINE:
                pivot = 0
            else:
                low_rail = CantPivotMethod.LEFT_RAIL if left <= right else CantPivotMethod.RIGHT_RAIL
                pivot = -1 if method is low_rail else 1
            cant = left, right, pivot
        return PktSection(mapping, context, origin_x, origin_z, sign, angle, cant)

    def _geometry_at(self, params, mapping, context, origin_x, origin_z, sign):
        section = self._section(mapping, context, origin_x, origin_z, sign)
        return self._geometry_in_section(params, section, self.superelevation_binding is not None)

    def _geometry_in_section(self, params, section, has_road_rotation):
        generated = section.evaluate_operations(params, self.operations)
        context = section.context or SectionContext(station=self.current_station)
        context = replace(context, values={**context.values, **generated})
        model = self
        if has_road_rotation and any(point.apply_aor for point in self.geometry_def.points):
            points = tuple(replace(point, apply_aor=False) if point.apply_aor else point
                           for point in self.geometry_def.points)
            model = replace(self, geometry_def=replace(self.geometry_def, points=points))
        return CustomSubassembly._geometry_at(
            model, params, section.mapping, context, section.origin_x, section.origin_z, section.sign,
        )


@dataclass(frozen=True, slots=True)
class PktWorkflowSubassembly(PktSubassembly):
    workflow: Callable[[ParameterSet, PktSection], CustomSubassembly] = field(kw_only=True, repr=False)

    def _geometry_at(self, params, mapping, context, origin_x, origin_z, sign):
        section = self._section(mapping, context, origin_x, origin_z, sign)
        selected = self.workflow(params, section)
        if isinstance(selected, PktSubassembly):
            return selected._geometry_in_section(params, section, self.superelevation_binding is not None)
        return selected._geometry_at(params, mapping, context, origin_x, origin_z, sign)
