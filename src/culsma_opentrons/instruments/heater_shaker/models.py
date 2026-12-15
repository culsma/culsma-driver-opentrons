from dataclasses import dataclass
from math import isfinite
from culsma_opentrons.operations import ResolvedContainerRef


@dataclass(frozen=True)
class OrbitalShakeIntent:
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    rate_rpm: int
    duration_seconds: float
    temperature_celsius: float | None = None

    def __post_init__(self):
        if (not isinstance(self.step_id, str) or not self.step_id.strip()
                or not isinstance(self.targets, tuple) or not self.targets
                or len(set(self.targets)) != len(self.targets)):
            raise ValueError("A shake requires a step and distinct targets")
        if any(not isinstance(target, ResolvedContainerRef) for target in self.targets):
            raise TypeError("Typed container references are required")
        if type(self.rate_rpm) is not int:
            raise ValueError("Integral rpm is required")
        if type(self.duration_seconds) not in {int, float} or not isfinite(self.duration_seconds) or self.duration_seconds <= 0:
            raise ValueError("Positive finite duration is required")
        if self.temperature_celsius is not None and (
            type(self.temperature_celsius) not in {int, float}
            or not 37 <= self.temperature_celsius <= 95
        ):
            raise ValueError("Heater-Shaker temperature must be between 37 and 95 C")


@dataclass(frozen=True)
class PreparedOrbitalShake:
    preparation_id: str
    intent: OrbitalShakeIntent
    module_id: str
    labware: str
    configuration_revision: str
