from dataclasses import dataclass
from math import isfinite
from typing import Protocol
from culsma_opentrons.operations import ResolvedContainerRef


@dataclass(frozen=True)
class TemperatureTargetVolume:
    reference: ResolvedContainerRef
    volume_uL: float | None

    def __post_init__(self):
        if not isinstance(self.reference, ResolvedContainerRef):
            raise TypeError("Typed material reference required")
        if self.volume_uL is not None and (type(self.volume_uL) not in {int, float}
                or not isfinite(self.volume_uL) or self.volume_uL < 0):
            raise ValueError("Known finite nonnegative volume or explicit unknown required")


@dataclass(frozen=True)
class TemperatureHoldIntent:
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    temperature_celsius: float
    duration_seconds: float
    material_volumes: tuple[TemperatureTargetVolume, ...] = ()

    def __post_init__(self):
        if (not isinstance(self.step_id, str) or not self.step_id.strip()
                or not isinstance(self.targets, tuple) or not self.targets
                or len(set(self.targets)) != len(self.targets)):
            raise ValueError("A hold requires a step and distinct typed targets")
        if any(not isinstance(t, ResolvedContainerRef) for t in self.targets):
            raise TypeError("Typed container references are required")
        if any(type(v) not in {int,float} or not isfinite(v) for v in (self.temperature_celsius,self.duration_seconds)) or self.duration_seconds <= 0:
            raise ValueError("Finite temperature and positive duration are required")
        if (not isinstance(self.material_volumes, tuple)
                or any(not isinstance(value, TemperatureTargetVolume) for value in self.material_volumes)):
            raise TypeError("Typed material volumes required")


@dataclass(frozen=True)
class PreparedTemperatureHold:
    preparation_id: str
    intent: TemperatureHoldIntent
    module_id: str
    labware: str
    configuration_revision: str
    block_max_volume_uL: float | None = None


class TemperatureHoldPort(Protocol):
    def prepare(self, intent: TemperatureHoldIntent, bindings) -> PreparedTemperatureHold: ...
    def describe(self, prepared: PreparedTemperatureHold) -> dict: ...
    def execute(self, prepared: PreparedTemperatureHold): ...
