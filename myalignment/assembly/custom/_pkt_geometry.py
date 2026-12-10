"""Evaluate supported PKT reference geometry in section coordinates."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
import math

from myalignment.assembly.custom.custom_subassembly import CustomSubassembly
from myalignment.assembly.parameter.parameter_set import ParameterSet, _evaluate_formula
from myalignment.assembly.section_context import SectionContext
from myalignment.target.target_type import TargetType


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
        parent_x, parent_z = (_evaluate_formula(expr, lookup) for expr in self.parent)
        x = parent_x + _evaluate_formula(self.dx, lookup)
        if self.offset is not None:
            target_x = target_value(self.offset, x)
            if target_x is not None:
                x = target_x
        vertical = _evaluate_formula(self.vertical, lookup)
        z = parent_z + (vertical * abs(x - parent_x) if self.slope else vertical)
        target = self.elevation or self.surface
        if target is not None:
            target_z = target_value(target, x)
            if target_z is not None:
                z = target_z
        return x, z


@dataclass(frozen=True, slots=True)
class PktIntersection:
    endpoints: tuple[tuple[str, str], ...]
    extend_first: bool
    extend_second: bool

    def evaluate(self, lookup, target_value):
        a, b, c, d = (tuple(_evaluate_formula(expr, lookup) for expr in point)
                      for point in self.endpoints)
        ux, uz = b[0] - a[0], b[1] - a[1]
        vx, vz = d[0] - c[0], d[1] - c[1]
        wx, wz = c[0] - a[0], c[1] - a[1]
        determinant = ux * vz - uz * vx
        if abs(determinant) <= 1e-12 * math.hypot(ux, uz) * math.hypot(vx, vz):
            raise ValueError("PKT intersection requires two nonparallel links")
        t = (wx * vz - wz * vx) / determinant
        s = (wx * uz - wz * ux) / determinant
        if ((not self.extend_first and not -1e-9 <= t <= 1 + 1e-9)
                or (not self.extend_second and not -1e-9 <= s <= 1 + 1e-9)):
            raise ValueError("PKT intersection lies outside its reference links")
        return a[0] + t * ux, a[1] + t * uz


@dataclass(frozen=True, slots=True)
class PktSubassembly(CustomSubassembly):
    operations: tuple[tuple[str, str, PktPosition | PktIntersection], ...] = ()
    pkt_targets: tuple[PktTarget, ...] = ()

    def _geometry_at(self, params, mapping, context, origin_x, origin_z, sign):
        values = {p.name: p.current for p in params}
        generated = {}

        def target_value(target, x):
            if context is None and mapping is None:
                return target.preview
            ref = mapping.get(target.name) if mapping is not None else None
            if ref is not None and ref.target_type is not target.kind:
                raise ValueError(f"{target.name}: expected {target.kind.value} target")
            if context is None:
                if ref is not None:
                    raise ValueError(f"{target.name}: target requires a section context")
                return None
            key = ref.object_name if ref is not None else target.name
            if target.kind is TargetType.OFFSET:
                offset = context.target_offsets.get(key)
                value = None if offset is None else (offset - origin_x) / sign
            else:
                elevation = (context.surface_elevation_at(key, origin_x + x * sign)
                             if target.kind is TargetType.SURFACE and context.surface_elevation_at is not None
                             else context.values.get(key) if target.kind is TargetType.ELEVATION else None)
                value = (None if elevation is None or context.base_elevation is None
                         else elevation - context.base_elevation - origin_z)
            if value is None and ref is not None:
                raise ValueError(f"{target.name}: no target value for {key!r} at station {context.station}")
            return value

        for x, z, operation in self.operations:
            generated[x], generated[z] = operation.evaluate((values | generated).__getitem__, target_value)
        section = context or SectionContext(station=self.current_station)
        section = replace(section, values={**section.values, **generated})
        return super(PktSubassembly, self)._geometry_at(params, mapping, section, origin_x, origin_z, sign)


@dataclass(frozen=True, slots=True)
class PktDecision:
    condition: Callable[[ParameterSet, Callable[[PktTarget], bool]], bool]
    when_true: PktDecision | CustomSubassembly
    when_false: PktDecision | CustomSubassembly


@dataclass(frozen=True, slots=True)
class PktConditionalSubassembly(PktSubassembly):
    decision: PktDecision = field(kw_only=True, repr=False)

    def _geometry_at(self, params, mapping, context, origin_x, origin_z, sign):
        def valid(target):
            if context is None and mapping is None:
                return target.preview is not None
            reference = mapping.get(target.name) if mapping is not None else None
            if reference is not None and reference.target_type is not TargetType.OFFSET:
                raise ValueError(f"{target.name}: expected offset target")
            key = reference.object_name if reference is not None else target.name
            return context is not None and key in context.target_offsets

        selected = self.decision
        while isinstance(selected, PktDecision):
            result = selected.condition(params, valid)
            selected = selected.when_true if result else selected.when_false
        return selected._geometry_at(params, mapping, context, origin_x, origin_z, sign)
