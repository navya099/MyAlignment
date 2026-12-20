"""Public horizontal alignment API."""

from typing import TYPE_CHECKING

from .curve_label_style import CurveLabelStyle
from .intersection_result import AlignmentIntersection
from .relationship_report import (
    AlignmentRelationshipRow, alignment_relationship_report, write_alignment_relationship_csv,
)
from .spiral_label_style import SpiralLabelStyle
from .station_report import AlignmentStationRow, alignment_station_report, write_alignment_station_csv
from .table_column import AlignmentTableColumn, TableColumnSpec
from .table_style import AlignmentTableStyle
from .table_type import AlignmentTableType

if TYPE_CHECKING:
    from .alignment import Alignment
    from .alignment_builder import AlignmentBuilder
    from .siding_alignment import SidingAlignment

__all__ = [
    "Alignment", "AlignmentBuilder", "SidingAlignment", "AlignmentTableColumn", "AlignmentTableStyle",
    "AlignmentStationRow", "alignment_station_report", "write_alignment_station_csv",
    "AlignmentRelationshipRow", "alignment_relationship_report", "write_alignment_relationship_csv",
    "AlignmentIntersection", "AlignmentTableType", "CurveLabelStyle", "SpiralLabelStyle", "TableColumnSpec",
]


def __getattr__(name: str):
    # RailAlignment imports Alignment and AlignmentBuilder imports RailAlignment.
    if name == "Alignment":
        from .alignment import Alignment

        return Alignment
    if name == "AlignmentBuilder":
        from .alignment_builder import AlignmentBuilder

        return AlignmentBuilder
    if name == "SidingAlignment":
        from .siding_alignment import SidingAlignment

        return SidingAlignment
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
