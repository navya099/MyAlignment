from dataclasses import dataclass

from cadgeom import Point2d


@dataclass(frozen=True, slots=True)
class AlignmentIntersection:
    """평면 교차점과 두 선형의 원시 측점 및 종단 표고."""

    point: Point2d
    source_station: float
    target_station: float
    source_elevation: float | None
    target_elevation: float | None
