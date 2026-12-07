from __future__ import annotations

from dataclasses import dataclass
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from myalignment.surface.tin_surface import TinSurface


@dataclass(frozen=True, slots=True)
class Pier:
    """수직 직사각형 기둥. 폭은 횡방향, 깊이는 종방향 길이이다."""

    width: float
    depth: float
    bottom_elevation: float | None = None
    top_offset: float = 0.0
    bottom_surface: TinSurface | None = None

    def __post_init__(self):
        if not all(math.isfinite(v) and v > 0 for v in (self.width, self.depth)):
            raise ValueError("Pier width and depth must be finite and positive")
        if (self.bottom_elevation is None) == (self.bottom_surface is None):
            raise ValueError("Specify exactly one pier bottom elevation or TIN surface")
        if not math.isfinite(self.top_offset) or (
            self.bottom_elevation is not None and not math.isfinite(self.bottom_elevation)
        ):
            raise ValueError("Pier elevations must be finite")


@dataclass(frozen=True, slots=True)
class PierPlacement:
    """기둥 제원과 원시 측점 및 횡거."""

    pier: Pier
    stations: tuple[float, ...]
    offset: float = 0.0

    def __post_init__(self):
        stations = tuple(self.stations)
        if not stations or not all(map(math.isfinite, (*stations, self.offset))):
            raise ValueError("Pier placement requires finite stations and offset")
        object.__setattr__(self, "stations", tuple(sorted(set(stations))))
