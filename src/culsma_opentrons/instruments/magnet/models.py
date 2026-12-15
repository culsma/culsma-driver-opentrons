from dataclasses import dataclass
from math import isfinite
from culsma_opentrons.operations import ResolvedContainerRef


@dataclass(frozen=True)
class MagneticSeparationIntent:
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    duration_seconds: float

    def __post_init__(self):
        if not isinstance(self.step_id, str) or not self.step_id.strip():
            raise ValueError("A separation step identity is required")
        if (not isinstance(self.targets, tuple) or not self.targets
                or any(not isinstance(t, ResolvedContainerRef) for t in self.targets)
                or len(set(self.targets)) != len(self.targets)):
            raise ValueError("Distinct typed targets are required")
        if type(self.duration_seconds) not in {int, float} or not isfinite(self.duration_seconds) or self.duration_seconds <= 0:
            raise ValueError("Positive finite duration is required")


@dataclass(frozen=True)
class MagneticReleaseIntent:
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    producer_step_id: str

    def __post_init__(self):
        if (not isinstance(self.step_id, str) or not self.step_id.strip()
                or not isinstance(self.producer_step_id, str) or not self.producer_step_id.strip()
                or not isinstance(self.targets, tuple) or not self.targets
                or any(not isinstance(t, ResolvedContainerRef) for t in self.targets)
                or len(set(self.targets)) != len(self.targets)):
            raise ValueError("A release requires identities and distinct typed targets")


@dataclass(frozen=True)
class PreparedMagneticOperation:
    preparation_id: str
    intent: MagneticSeparationIntent | MagneticReleaseIntent
    module_id: str
    labware: str
    configuration_revision: str


@dataclass(frozen=True)
class MagneticSourceSelection:
    source_id: str
    producer_step_id: str
    output_slot: str = "1"
