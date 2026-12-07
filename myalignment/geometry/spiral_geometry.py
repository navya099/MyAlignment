# geometry/spiral_geometry.py
from __future__ import annotations
from dataclasses import dataclass, field, replace
import math

from cadgeom import Point2d
from numpy.polynomial.legendre import leggauss
from myalignment.core.projection_result import ProjectionResult
from myalignment.enum.spiraltype import SpiralType
from myalignment.geometry.geometry_base import Geometry
from myalignment.utils import CurveDirection

_QUADRATURE = tuple((float((x + 1) / 2), float(w / 2)) for x, w in zip(*leggauss(12)))


@dataclass(frozen=True, slots=True)
class _SurveyCubic:
    """Japanese cubic determined by its coordinates in the tangent frame."""

    x: float
    y: float
    _length_ratio: float = field(init=False, repr=False)

    def __post_init__(self):
        object.__setattr__(self, "_length_ratio", self._length_at(1.0))

    @property
    def slope(self) -> float:
        return 3 * self.y / self.x

    def _length_at(self, fraction: float) -> float:
        slope = self.slope * fraction**2
        return fraction * sum(w * math.hypot(1, slope * t**2) for t, w in _QUADRATURE)

    def fraction_at(self, station_fraction: float) -> float:
        if station_fraction in (0, 1):
            return station_fraction
        target = station_fraction * self._length_ratio
        f = station_fraction
        for _ in range(10):
            error = self._length_at(f) - target
            if abs(error) <= 1e-14:
                break
            f -= error / math.hypot(1, self.slope * f**2)
        return f


@dataclass(frozen=True, slots=True)
class _KoreanLegacyCubic:
    """Legacy cubic with a fifth-order nominal station-to-X approximation."""

    end_x: float
    correction: float

    @classmethod
    def from_length(cls, length: float, radius: float) -> _KoreanLegacyCubic:
        ratio = length / radius
        # The derivative of the legacy station series must stay positive.
        if not math.isfinite(ratio) or ratio >= math.sqrt(8):
            raise ValueError("KoreanCubicLegacy requires L/R < sqrt(8)")
        low, high = 0.0, 1.0
        for _ in range(56):
            fraction = (low + high) / 2
            if fraction * (1 + (ratio * fraction) ** 2 / 40) < 1:
                low = fraction
            else:
                high = fraction
        return cls(length * ((low + high) / 2), ratio ** 2 / 40)

    def x_at(self, fraction: float) -> float:
        # Scale the truncated series to land exactly at the legacy PC point.
        return self.end_x * (fraction - self.correction * fraction ** 5) / (1 - self.correction)


@dataclass(frozen=True, slots=True)
class SpiralParams:
    """완화곡선 파라미터 (불변)."""
    radius: float  # 곡선 반경
    length: float  # 완화곡선장 L
    spiral_type: SpiralType  # 완화곡선 종류

    def __post_init__(self):
        if self.radius <= 0:
            raise ValueError(f"radius > 0 필요: {self.radius}")
        if self.length <= 0:
            raise ValueError(f"length > 0 필요: {self.length}")
        if self.spiral_type in (
                SpiralType.OffsetInvalidSpiralType,
        ):
            raise ValueError(f"spiral_type 미설정: {self.spiral_type}")


@dataclass(frozen=True, slots=True)
class SpiralGeometry(Geometry):
    """
    완화곡선 기하 요소 (로컬 좌표계).

    `spiral_type`에 따라 3차(일본식)/5차(클로소이드) 분기.
    """
    params: SpiralParams = None
    direction: CurveDirection = CurveDirection.NULL
    _offset: float = field(default=0.0, repr=False, kw_only=True)
    _survey_cubic: _SurveyCubic | None = field(default=None, repr=False, kw_only=True)
    _integrate_clothoid: bool = field(default=False, repr=False, kw_only=True)
    _korean_cubic: _KoreanLegacyCubic | None = field(init=False, default=None, repr=False, compare=False)

    def __post_init__(self):
        if self.params is None:
            raise ValueError("params가 None입니다.")
        if self.direction == CurveDirection.NULL:
            raise ValueError("direction이 NULL입니다.")
        if self.params.spiral_type is SpiralType.KoreanCubicLegacy:
            length, radius = self.params.length, self.params.radius
            if not all(map(math.isfinite, (length, radius))):
                raise ValueError("KoreanCubicLegacy length and radius must be finite")
            object.__setattr__(self, "_korean_cubic", _KoreanLegacyCubic.from_length(length, radius))

    @property
    def length(self) -> float:
        return self._offset_station(self.params.length)

    @property
    def radius(self) -> float:
        sign = 1 if self.direction == CurveDirection.LEFT else -1
        return self.params.radius + sign * self._offset

    @property
    def spiral_type(self) -> SpiralType:
        return self.params.spiral_type

    @property
    def is_valid(self) -> bool:
        return (
                self.params is not None
                and self.direction != CurveDirection.NULL
        )

    def _base_turn(self, s: float) -> float:
        sign = 1 if self.direction == CurveDirection.LEFT else -1
        length = self.params.length
        if self.is_reversed:
            return sign * (self._spiral_tangent(length) - self._spiral_tangent(length - s))
        return sign * self._spiral_tangent(s)

    def _offset_station(self, s: float) -> float:
        # 기존 완화곡선의 명목 측점에 평행곡선의 길이 차 d·Δθ를 더한다.
        return s + self._offset * self._base_turn(s) if self._offset else s

    def _base_station(self, s: float) -> float:
        if not self._offset or s == 0:
            return s
        high = self.params.length
        if s == self.length:
            return high
        low = 0.0
        for _ in range(48):
            middle = (low + high) / 2
            if self._offset_station(middle) < s:
                low = middle
            else:
                high = middle
        return (low + high) / 2

    def _centerline(self, s: float) -> tuple[float, float]:
        """원래 완화곡선의 측점으로 평행곡선의 좌표를 구한다."""
        sign = 1 if self.direction == CurveDirection.LEFT else -1
        length = self.params.length
        if self.is_reversed:
            end_x, end_y = self._spiral_xy(length, self.spiral_type)
            x, y = self._spiral_xy(length - s, self.spiral_type)
            angle = sign * self._spiral_tangent(length)
            dx, dy = end_x - x, -sign * (end_y - y)
            ca, sa = math.cos(angle), math.sin(angle)
            x, y = dx * ca - dy * sa, dx * sa + dy * ca
        else:
            x, y = self._spiral_xy(s, self.spiral_type)
            y *= sign

        if self._offset:
            angle = self._base_turn(s)
            x += self._offset * math.sin(angle)
            y += self._offset * (1 - math.cos(angle))
        return x, y

    def point_at(self, s: float, offset: float = 0.0) -> Point2d:
        s = self._base_station(self._check_s(s))
        x, y = self._centerline(s)
        angle = self._base_turn(s)
        return self._to_local_point(x + offset * math.sin(angle), y - offset * math.cos(angle))

    def tangent_at(self, s: float) -> float:
        return self.start_azimuth + self._base_turn(self._base_station(self._check_s(s)))

    def project_at(self, p: Point2d) -> ProjectionResult:
        """동일한 중심선에서 최근접 측점을 수치적으로 찾는다."""
        lx, ly = self._to_local_coords(p)

        def distance(s):
            x, y = self._centerline(s)
            return math.hypot(lx - x, ly - y)

        length = self.params.length
        samples = [length * i / 100 for i in range(101)]
        best = min(range(len(samples)), key=lambda i: distance(samples[i]))
        lo, hi = samples[max(0, best - 1)], samples[min(100, best + 1)]
        for _ in range(65):
            a, b = lo + (hi - lo) / 3, hi - (hi - lo) / 3
            if distance(a) <= distance(b):
                hi = b
            else:
                lo = a
        s = min((samples[best], (lo + hi) / 2), key=distance)
        px, py = self._centerline(s)
        dx, dy = lx - px, ly - py
        angle = self._base_turn(s)
        tangent = self.start_azimuth + angle
        along = dx * math.cos(angle) + dy * math.sin(angle)
        on_entity = not ((s == 0 and along < -1e-9) or (s == length and along > 1e-9))
        return ProjectionResult(
            point=self._to_local_point(px, py), station=self._offset_station(s),
            offset=dx * math.sin(angle) - dy * math.cos(angle),
            distance=math.hypot(dx, dy), tangent=tangent, is_on_entity=on_entity,
        )

    def reversed(self) -> "SpiralGeometry":
        direction = CurveDirection.RIGHT if self.direction == CurveDirection.LEFT else CurveDirection.LEFT
        return replace(
            self, start_azimuth=(self.tangent_at(self.length) + math.pi) % math.tau,
            direction=direction, is_reversed=not self.is_reversed, _offset=-self._offset,
        )

    def offset_by(self, distance: float) -> "SpiralGeometry":
        """원래 완화곡선의 법선에서 일정 횡거를 갖는 곡선."""
        result = replace(self, _offset=self._offset + distance)
        if not math.isfinite(result._offset) or result.radius <= 0:
            raise ValueError("offset 후 유효하지 않은 완화곡선 반지름")
        stations = [result._offset_station(self.params.length * i / 128) for i in range(129)]
        if any(b <= a for a, b in zip(stations, stations[1:])):
            raise ValueError("offset이 완화곡선의 측점 방향을 뒤집습니다.")
        return result

    # ---- SpiralType별 로컬 좌표 ----
    def _spiral_xy(self, s: float, stype: SpiralType) -> tuple[float, float]:
        """로컬 (x, y). s는 완화곡선 시작 기준."""
        R = self.params.radius
        L = self.params.length
        if self._survey_cubic is not None:
            cubic = self._survey_cubic
            fraction = cubic.fraction_at(s / L)
            return cubic.x * fraction, cubic.y * fraction**3

        if self._korean_cubic is not None:
            end_x = self._korean_cubic.end_x
            x = self._korean_cubic.x_at(s / L)
            fraction = x / end_x
            return x, (end_x / R) * end_x * fraction ** 3 / 6

        if stype in (SpiralType.Clothoid, SpiralType.OffsetClothoid):
            if self._integrate_clothoid:
                angle = s * s / (2 * R * L)
                return (
                    s * sum(weight * math.cos(angle * t**2) for t, weight in _QUADRATURE),
                    s * sum(weight * math.sin(angle * t**2) for t, weight in _QUADRATURE),
                )
            return self._clothoid_xy(s, R, L)
        if stype in (SpiralType.JapaneseCubic, SpiralType.OffsetJapaneseCubic):
            return self._japanese_cubic_xy(s, R, L)
        if stype in (SpiralType.CubicParabola, SpiralType.OffsetCubicParabola):
            return self._cubic_parabola_xy(s, R, L)
        if stype in (SpiralType.SineHalfWave, SpiralType.OffsetHalfWaveLenDimnTangent):
            return self._sine_half_wave_xy(s, R, L)
        raise NotImplementedError(f"지원하지 않는 SpiralType: {stype}")

    @staticmethod
    def _clothoid_xy(s: float, R: float, L: float) -> tuple[float, float]:
        """클로소이드 (5차 급수)."""
        A2 = R * L
        x = s - s ** 5 / (40 * A2 ** 2) + s ** 9 / (3456 * A2 ** 4)
        y = s ** 3 / (6 * A2) - s ** 7 / (336 * A2 ** 3)
        return x, y

    @staticmethod
    def _japanese_cubic_xy(s: float, R: float, L: float) -> tuple[float, float]:
        """일본식 3차 포물선."""
        x = s - s ** 3 / (40 * R * R)  # ← 기존 solve_x1과 일관
        y = s ** 3 / (6 * R * L)
        return x, y

    @staticmethod
    def _cubic_parabola_xy(s: float, R: float, L: float) -> tuple[float, float]:
        """3차 포물선."""
        x = s
        y = s ** 3 / (6 * R * L)
        return x, y

    @staticmethod
    def _sine_half_wave_xy(s: float, R: float, L: float) -> tuple[float, float]:
        """Sine half-wave (근사)."""
        theta_max = L / (2 * R)
        x = s - (L * theta_max / (2 * math.pi)) * math.sin(2 * math.pi * s / L) / 2
        y = (L * theta_max / (2 * math.pi)) * (1 - math.cos(2 * math.pi * s / L)) / 2
        return x, y

    def _spiral_tangent(self, s: float) -> float:
        """로컬 접선각 (rad, 부호 없음)."""
        kind = self.spiral_type
        radius, length = self.params.radius, self.params.length
        if self._survey_cubic is not None:
            cubic = self._survey_cubic
            return math.atan(cubic.slope * cubic.fraction_at(s / length)**2)
        if self._korean_cubic is not None:
            end_x = self._korean_cubic.end_x
            fraction = self._korean_cubic.x_at(s / length) / end_x
            return math.atan((end_x / radius) * fraction ** 2 / 2)
        if kind in (SpiralType.Clothoid, SpiralType.OffsetClothoid):
            angle = s * s / (2 * radius * length)
            if self._integrate_clothoid:
                return angle
            dx = 1 - angle ** 2 / 2 + angle ** 4 / 24
            dy = angle - angle ** 3 / 6
        elif kind in (SpiralType.JapaneseCubic, SpiralType.OffsetJapaneseCubic):
            dx = 1 - 3 * s ** 2 / (40 * radius ** 2)
            dy = s ** 2 / (2 * radius * length)
        elif kind in (SpiralType.CubicParabola, SpiralType.OffsetCubicParabola):
            dx, dy = 1, s ** 2 / (2 * radius * length)
        elif kind in (SpiralType.SineHalfWave, SpiralType.OffsetHalfWaveLenDimnTangent):
            phase = math.tau * s / length
            amplitude = length / (4 * radius)
            dx, dy = 1 - amplitude * math.cos(phase), amplitude * math.sin(phase)
        else:
            raise NotImplementedError(kind)
        return math.atan2(dy, dx)

    # ---- 로컬 변환 ----
    def _to_local_point(self, lx: float, ly: float) -> Point2d:
        ca, sa = math.cos(self.start_azimuth), math.sin(self.start_azimuth)
        return Point2d(lx * ca - ly * sa, lx * sa + ly * ca)

    def _to_local_coords(self, p: Point2d) -> tuple[float, float]:
        ca, sa = math.cos(self.start_azimuth), math.sin(self.start_azimuth)
        return (p.x * ca + p.y * sa, -p.x * sa + p.y * ca)
