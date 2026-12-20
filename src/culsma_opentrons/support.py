"""Validate the language inputs consumed by the Opentrons adapters."""
from culsma.driver.interface import DriverCapabilityResult, RequirementCapability
from .models import DriverValidationError


def validate_plan_support(plan) -> None:
    for protocol in plan.plans:
        for step in protocol.steps:
            if step.op == "sep":
                raise DriverValidationError("DRV_OT_SEPARATION_UNSUPPORTED",
                    f"DRV_OT_SEPARATION_UNSUPPORTED: {step.step_id}: separation requires a program-specific device executor")


class UnsupportedGate(DriverValidationError):
    def __init__(self, step, code, message, *, requirements=(), options=(), **details):
        super().__init__(code, message)
        self.result = DriverCapabilityResult(
            False, code, requirements, options,
            {"step_id": step.step_id, "op": step.op, **details},
        )


def read_requirements(step):
    """Read standard identities only. Device methods decide what they can implement."""
    gate = {} if step.gate is None else step.gate
    if not isinstance(gate, dict):
        raise UnsupportedGate(step, "DRV_OT_GATE_UNSUPPORTED", "Invalid step gate")
    require_implicit_medium(step, gate)

    constraint = gate.get("constraint", {})
    try:
        return RequirementCapability.resolve_standard(constraint)
    except (TypeError, ValueError, KeyError) as error:
        # Keep the direct simulator's public diagnostics at the adapter boundary.
        fields = constraint if isinstance(constraint, dict) else {}
        options = fields.get("options")
        names = fields.get("requirements")
        if fields.get("requirement_types"):
            raise UnsupportedGate(step, "DRV_REQ_TYPE_UNSUPPORTED", "Unsupported requirement types") from error
        if isinstance(options, dict) and options and all(type(key) is str for key in options):
            raise UnsupportedGate(step, "DRV_REQ_OPTION_UNSUPPORTED", f"Unsupported options: {', '.join(options)}",
                                  options=tuple(options), constraint=constraint) from error
        if isinstance(names, (list, tuple)) and names and all(isinstance(n, str) and n for n in names):
            raise UnsupportedGate(step, "DRV_REQ_UNSUPPORTED", f"Unsupported requirements: {', '.join(names)}",
                                  requirements=tuple(names), constraint=constraint) from error
        raise UnsupportedGate(step, "DRV_OT_GATE_UNSUPPORTED", "Invalid constraint fields") from error


def require_implicit_medium(step, gate):
    """Explicit media require support even on an enclosing environment layer."""
    layers = gate.get("env_layers", [])
    if not isinstance(layers, list) or not all(isinstance(layer, dict) for layer in layers):
        raise UnsupportedGate(step, "DRV_OT_GATE_UNSUPPORTED", "Invalid environment layers")
    for layer in [gate, *layers]:
        env = layer.get("env", {})
        if not isinstance(env, dict):
            raise UnsupportedGate(step, "DRV_OT_GATE_UNSUPPORTED", "Invalid environment")
        if "medium" in env:
            raise UnsupportedGate(step, "DRV_REQ_UNSUPPORTED", "Unsupported medium",
                                  requirements=("medium",), medium=env["medium"])


def require_plain_step(step):
    """The direct simulator accepts plain setup and transfer steps only."""
    requirements = read_requirements(step)
    gate = step.gate or {}
    if requirements:
        raise UnsupportedGate(step, "DRV_REQ_UNSUPPORTED", "Plain steps cannot request device methods",
                              requirements=requirements, constraint=gate["constraint"])
    if "env" in gate or "env_targets" in gate or gate.get("env_layers"):
        raise UnsupportedGate(step, "DRV_OT_GATE_UNSUPPORTED", "Unconsumed environment")
