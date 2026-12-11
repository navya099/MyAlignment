# assembly/link.py
from __future__ import annotations
from dataclasses import dataclass, field
import math
from enum import Enum

from myalignment.assembly.point import AssemblyPoint


@dataclass(frozen=True, slots=True)
class AssemblyLink:
    """
    두 접점 사이의 연결 (불변).

    포장면/사면/배수로 등의 선분.
    """
    code: Enum = field(default=None)  # 도로/철도 등 모든 종류의 Code Enum 허용
    start: AssemblyPoint = None
    end: AssemblyPoint = None
    shape_code: Enum | None = None  # 형상(면적) 코드 (재료 물량)

    additional_codes: tuple[Enum, ...] = field(default=(), kw_only=True)
    additional_shape_codes: tuple[Enum, ...] = field(default=(), kw_only=True)

    def __post_init__(self):
        object.__setattr__(self, "additional_codes", tuple(self.additional_codes))
        object.__setattr__(self, "additional_shape_codes", tuple(self.additional_shape_codes))
        if self.start is None or self.end is None:
            raise ValueError("start/end가 None입니다.")

    @property
    def codes(self) -> tuple[Enum, ...]:
        return ((self.code,) if self.code is not None else ()) + self.additional_codes

    @property
    def shape_codes(self) -> tuple[Enum, ...]:
        return ((self.shape_code,) if self.shape_code is not None else ()) + self.additional_shape_codes

    @property
    def length(self) -> float:
        return math.hypot(
            self.end.x - self.start.x,
            self.end.z - self.start.z,
        )

    @property
    def slope(self) -> float:
        """기울기 (z/x). x=0이면 inf."""
        dx = self.end.x - self.start.x
        if abs(dx) < 1e-9:
            return math.inf if self.end.z > self.start.z else -math.inf
        return (self.end.z - self.start.z) / dx

    def __repr__(self) -> str:
        return f"Link({self.code.name}, {self.start.code.name}→{self.end.code.name}, L={self.length:.3f})"