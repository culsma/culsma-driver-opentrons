"""Explicit symbolic requirement models for software simulation."""

from culsma_opentrons.models import AppliedTransferConstraint, DriverValidationError


class SimulatedTransferMethod:
    assumptions = {
        "spread": "Transferred volume is distributed over the target surface; no trajectory or coverage prediction.",
        "aseptic": "Aseptic handling is assumed; contamination and sterility are not predicted.",
    }

    @classmethod
    def parse_requirements(cls, value):
        if (not isinstance(value, (list, tuple))
                or any(type(name) is not str or name not in cls.assumptions for name in value)
                or len(value) != len(set(value))):
            raise ValueError("simulation_requirements must list distinct supported symbolic models")
        return tuple(value)

    def __init__(self, bindings, requirement):
        self.bindings = bindings
        self.requirement, = self.parse_requirements([requirement])

    def available(self):
        return self.bindings.backend.protocol.is_simulating()

    def apply(self, policy, commands):
        if not self.available():
            raise DriverValidationError("DRV_OT_CONSTRAINT_METHOD", "Symbolic methods require simulation")
        return policy, AppliedTransferConstraint(
            self.requirement, "symbolic-" + self.requirement, "1",
            (("assumption", self.assumptions[self.requirement]),),
            evidence_scope="symbolic_simulation",
        )
