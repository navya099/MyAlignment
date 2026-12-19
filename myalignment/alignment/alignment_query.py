# alignment/alignment_query.py
from __future__ import annotations
import math
from typing import TYPE_CHECKING

from cadgeom import Point2d

from myalignment.alignment.alignment_side import AlignmentSide
from myalignment.alignment.intersection import (
    _intersection_station_pairs, intersect_ray_with_collection, intersection_stations,
)
from myalignment.alignment.intersection_result import AlignmentIntersection
from myalignment.core.station_offset import StationOffsetPoint

if TYPE_CHECKING:
    from myalignment.alignment.alignment import Alignment
    from myalignment.profile.profile import Profile


class AlignmentQuery:
    """C3D 호환 Alignment 고급 쿼리."""

    # ================================================================
    # DistanceToAlignment
    # ================================================================
    @staticmethod
    def distance_to_alignment(
            alignment: "Alignment",
            station: float,
            other: "Alignment",
            side: AlignmentSide | None = None,
    ) -> tuple[float, float]:
        """
        C3D DistanceToAlignment 호환.

        Args:
            alignment: 기준 선형.
            station: 기준 측점.
            other: 대상 선형.
            side: 탐색 방향 (None이면 BOTH).

        Returns:
            (signed_distance, station_on_other)
            - signed_distance: LEFT(+), RIGHT(−).
            - station_on_other: 대상 선형의 측점.

        Raises:
            ValueError: 교차점이 없을 때.
        """
        if not alignment.is_valid:
            raise ValueError("기준 Alignment가 비어있음")
        if not other.is_valid:
            raise ValueError("대상 Alignment가 비어있음")
        if side is None:
            side = AlignmentSide.BOTH

        result = AlignmentQuery._nearest_crossing(
            alignment.point_at(station), alignment.tangent_at(station), other, side,
        )
        if result is None:
            raise ValueError(
                f"station {station}에서 대상 Alignment와 교차점 없음 "
                f"(side={side.name})"
            )
        return result

    @staticmethod
    def _nearest_crossing(ref_pt, ref_az, other, side):
        # 2) 수직 방향 (LEFT/RIGHT)
        normals: list[tuple[float, int]] = []  # (방위각, 부호)
        if side in (AlignmentSide.LEFT, AlignmentSide.BOTH):
            normals.append((ref_az + math.pi / 2, +1))  # LEFT: +
        if side in (AlignmentSide.RIGHT, AlignmentSide.BOTH):
            normals.append((ref_az - math.pi / 2, -1))  # RIGHT: -

        # 3) 각 수직 반직선과 대상의 교차점 탐색
        candidates: list[tuple[float, float]] = []  # (signed_dist, sta_other)
        for ray_az, sign in normals:
            hits = intersect_ray_with_collection(ref_pt, ray_az, other.entities)
            for pt, sta_other in hits:
                dist = ref_pt.distance_to(pt)
                candidates.append((sign * dist, sta_other))

        return min(candidates, key=lambda candidate: abs(candidate[0]), default=None)

    # ================================================================
    # Intersection
    # ================================================================
    @staticmethod
    def intersection(
            a: "Alignment", b: "Alignment", tol: float = 1e-3
    ) -> list[StationOffsetPoint]:
        """교차점과 요소별 겹침 구간 끝점을 첫 번째 선형의 측점으로 반환한다."""
        if not math.isfinite(tol) or tol < 0:
            raise ValueError("교차점 중복 제거 공차는 유한한 음이 아닌 값이어야 합니다.")
        candidates = [
            StationOffsetPoint(station, 0.0)
            for first in a.entities
            for second in b.entities
            for station in intersection_stations(first, second)
        ]
        return _dedupe_by_station(candidates, tol)

    @staticmethod
    def intersections_with_elevations(
        a: Alignment, b: Alignment, *, source_profile: Profile | None = None,
        target_profile: Profile | None = None, tol: float = 1e-3,
    ) -> list[AlignmentIntersection]:
        """두 선형의 교차 측점에서 선택한 종단의 표고를 조회한다."""
        if not math.isfinite(tol) or tol < 0:
            raise ValueError("교차점 중복 제거 공차는 유한한 음이 아닌 값이어야 합니다.")

        def elevation(profile, station):
            if profile is None or not profile.is_valid or not profile.start_station <= station <= profile.end_station:
                return None
            return profile.elevation_at(station)

        source = source_profile if source_profile is not None else a.fg_profile or a.eg_profile
        target = target_profile if target_profile is not None else b.fg_profile or b.eg_profile
        candidates = sorted(
            pair for first in a.entities for second in b.entities
            for pair in _intersection_station_pairs(first, second)
        )
        results = []
        for sa, sb in candidates:
            duplicate = False
            for previous in reversed(results):
                if sa - previous.source_station > tol:
                    break
                if abs(sb - previous.target_station) <= tol:
                    duplicate = True
                    break
            if not duplicate:
                results.append(AlignmentIntersection(
                    a.point_at(sa), sa, sb, elevation(source, sa), elevation(target, sb),
                ))
        return results

    # ================================================================
    # 편의
    # ================================================================
    @staticmethod
    def nearest_point_on_alignment(
            alignment: "Alignment", point: Point2d
    ) -> StationOffsetPoint:
        """점에서 가장 가까운 선형 위 측점/횡거."""
        pr = alignment.project(point)
        return pr.to_station_offset()

    @staticmethod
    def point_on_alignment_at(
            alignment: "Alignment", station: float, offset: float = 0.0
    ) -> Point2d:
        return alignment.point_at(station, offset)


# ================================================================
# 내부 헬퍼
# ================================================================
def _dedupe_by_station(
        points: list[StationOffsetPoint], tol: float
) -> list[StationOffsetPoint]:
    """측점 기준 중복 제거."""
    if not points:
        return []
    points_sorted = sorted(points, key=lambda p: p.station)
    result = [points_sorted[0]]
    for p in points_sorted[1:]:
        if p.station - result[-1].station > tol:
            result.append(p)
    return result