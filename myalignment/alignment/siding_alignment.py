"""Full-length design profile dependency for a railway siding."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
import math

from myalignment.alignment.alignment import Alignment
from myalignment.profile.profile import Profile
from myalignment.profile.profileentitycollection import ProfileEntityCollection
from myalignment.profile.profiletype import ProfileType
from myalignment.profile.station_mapped_entity import StationMappedProfileEntity


@dataclass(frozen=True, slots=True)
class _StationInterval:
    mainline_start: float
    siding_start: float
    mainline_per_siding: float

    def forward(self, station: float) -> float:
        return self.siding_start + (station - self.mainline_start) / self.mainline_per_siding

    def backward(self, station: float) -> float:
        return self.mainline_start + (station - self.siding_start) * self.mainline_per_siding

    def inverse_rate(self, station: float, *, outgoing: bool) -> float:
        return self.mainline_per_siding


@dataclass(frozen=True, slots=True)
class SidingAlignment:
    """Resolve a siding against the latest immutable mainline alignment.

    Station pairs are (siding station, mainline station) in raw station units.
    They cover the entire siding and increase in both station systems.
    """

    siding: Alignment
    mainline: Callable[[], Alignment]
    station_pairs: tuple[tuple[float, float], ...]
    mainline_profile_name: str | None = None

    def __post_init__(self):
        pairs = tuple(tuple(pair) for pair in self.station_pairs)
        object.__setattr__(self, "station_pairs", pairs)
        if not self.siding.is_valid or not callable(self.mainline):
            raise ValueError("A siding geometry and a mainline provider are required")
        if (len(pairs) < 2 or any(len(pair) != 2 or not all(map(math.isfinite, pair)) for pair in pairs)
                or pairs[0][0] != self.siding.start_station or pairs[-1][0] != self.siding.end_station
                or any(a >= b or c >= d for (a, c), (b, d) in zip(pairs, pairs[1:]))):
            raise ValueError("Siding station pairs must increase and cover the entire siding")

    @property
    def alignment(self) -> Alignment:
        """Build an Alignment snapshot using the current mainline design profile."""
        parent = self.mainline()
        if parent is self.siding:
            raise ValueError("A siding cannot depend on itself")
        profile = self._mainline_profile(parent)
        first, last = self.station_pairs[0][1], self.station_pairs[-1][1]
        if first < max(parent.start_station, profile.start_station) or last > min(parent.end_station, profile.end_station):
            raise ValueError("The mainline design profile must cover every siding station pair")

        mapped = []
        for (s0, m0), (s1, m1) in zip(self.station_pairs, self.station_pairs[1:]):
            station_map = _StationInterval(m0, s0, (m1 - m0) / (s1 - s0))
            for entity in profile.entities:
                start, end = max(m0, entity.start_station), min(m1, entity.end_station)
                if start >= end:
                    continue
                mapped.append(replace(
                    StationMappedProfileEntity.from_entity(entity, station_map),
                    start_station=s0 if start == m0 else station_map.forward(start),
                    end_station=s1 if end == m1 else station_map.forward(end),
                    start_elevation=entity.elevation_at(start), end_elevation=entity.elevation_at(end),
                ))

        previous = self.siding.fg_profile
        name = previous.name if previous is not None else f"{self.siding.name} FG"
        if any(p.name == name and p is not previous for p in self.siding.profiles):
            raise ValueError(f"Duplicate siding profile name {name!r}")
        linked = Profile(name=name, profile_type=ProfileType.FG, entities=ProfileEntityCollection(tuple(mapped)))
        if previous is not None:
            linked = linked.with_label_set(previous.label_set)
        with self.siding.modify() as transaction:
            transaction.update_profile(linked)
        return transaction.result

    def _mainline_profile(self, parent: Alignment) -> Profile:
        candidates = [
            profile for profile in parent.profiles
            if profile.profile_type is ProfileType.FG
            and (self.mainline_profile_name is None or profile.name == self.mainline_profile_name)
        ]
        if len(candidates) != 1 or not candidates[0].is_valid:
            raise ValueError("Expected one valid mainline design profile")
        return candidates[0]
