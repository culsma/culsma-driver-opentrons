"""Culsma Driver protocol implementation with explicit simulated receipts."""
from culsma.driver.interface import DriverCapabilities, DriverCapabilityResult, DriverResult, ExecutionStatus
from .feedback import OpentronsFeedback
from .support import UnsupportedGate, require_plain_step

from culsma_opentrons.instruments.pipetting.contracts import TransferDriver
from .binding import OpentronsBindingResolver
from .models import DriverValidationError
from culsma_opentrons.instruments.pipetting.request_mapper import TransferRequestMapper

SETUP_OPS = frozenset({"AllocContainer", "DefineContent", "LoadContent", "AnnotateContent"})


class OpentronsSimulatorDriver:
    driver_capabilities = DriverCapabilities()

    def __init__(self, bindings: OpentronsBindingResolver, mapper: TransferRequestMapper, transfers: TransferDriver):
        self.bindings = bindings
        self.mapper = mapper
        self.transfers = transfers
        self.backend = bindings.backend

    def check(self, step) -> DriverCapabilityResult:
        result, _ = self.check_step(step)
        return result

    def check_step(self, step):
        if self.backend.poisoned:
            return DriverCapabilityResult(False, "DRV_OT_SESSION_FAILED", payload={"retry_safe": False}), None
        try:
            if step.op == "Mutation":
                request = self.mapper.from_step(step)
                return self.transfers.check_transfer(request), request
            require_plain_step(step)
            if step.op not in SETUP_OPS:
                return DriverCapabilityResult(False, "DRV_OT_OP_UNSUPPORTED"), None
            allocation = self.bindings.allocation(step) if step.op == "AllocContainer" else None
            return DriverCapabilityResult(True, "DRV_OT_SUPPORTED"), allocation
        except UnsupportedGate as error:
            return error.result, None
        except DriverValidationError as error:
            return DriverCapabilityResult(False, error.code, payload={"message": str(error)}), None

    def execute(self, step) -> DriverResult:
        supported, request = self.check_step(step)
        if not supported.ok:
            return OpentronsFeedback.rejected(supported.code, {**supported.payload, "mode": "simulation"}, phase="check")
        if step.op in SETUP_OPS:
            if step.op == "AllocContainer":
                handle, address = request
                self.bindings.addresses[handle] = address
            return DriverResult.from_status(ExecutionStatus.COMPLETED, "DRV_OT_RUNTIME_SETUP", {"step_id": step.step_id, "op": step.op,
                                "mode": "simulation", "physical_action": False})
        try:
            prepared = self.transfers.prepare_transfer(request)
        except DriverValidationError as error:
            return OpentronsFeedback.rejected(error.code, {"step_id": step.step_id, "message": str(error),
                "mode": "simulation", "error_severity": "fatal", "physical_action": False})
        receipt = self.transfers.execute_transfer(prepared)
        return OpentronsFeedback.receipt(receipt, {
                           "material_resolution": step.args.get("_runtime_material_resolution")})
