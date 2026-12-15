from dataclasses import asdict
from uuid import uuid4
from culsma_opentrons.models import DriverValidationError, TransferFeedback
from culsma_opentrons.instruments.heater_shaker.models import OrbitalShakeIntent, PreparedOrbitalShake
from culsma_opentrons.processing.configuration import ModuleConfigurationInteractor
from culsma_opentrons.processing.scope import ModuleScopeInteractor


class OrbitalShakeInteractor:
    def __init__(self, backend, bindings):
        self.backend, self.bindings = backend, bindings
        self.preparations = {}
        self.receipts = []

    def prepare(self, intent, bindings):
        self.backend.check_ready()
        if not isinstance(intent, OrbitalShakeIntent):
            raise DriverValidationError("DRV_OT_MODULE_REQUEST", "Typed orbital shake required")
        if not 200 <= intent.rate_rpm <= 3000:
            raise DriverValidationError("DRV_OT_MODULE_RATE", "Heater-Shaker requires integral 200-3000 rpm")
        module_id, labware = ModuleScopeInteractor(self.backend, self.bindings).resolve(
            intent, bindings, ModuleConfigurationInteractor.heater_shaker)
        if self.backend.pipette.channels != 1:
            raise DriverValidationError("DRV_OT_MODULE_PIPETTE", "This profile requires a single-channel pipette")
        self.backend.module_access.require_idle(module_id)
        if self.backend.pipette.has_tip:
            raise DriverValidationError("DRV_OT_TIP_ATTACHED", "Latching requires no attached tip")
        prepared = PreparedOrbitalShake(str(uuid4()), intent, module_id, labware, self.bindings.config.fingerprint())
        self.preparations[prepared.preparation_id] = prepared
        return prepared

    def describe(self, prepared):
        request = asdict(prepared.intent)
        heated = request["temperature_celsius"] is not None
        if not heated:
            request.pop("temperature_celsius")
        return {"operation_kind": "orbital_shake", "resource_requirements": {},
                "module_id": prepared.module_id, "affected_labware": prepared.labware,
                "request": request,
                "postcondition": "shaker_and_heater_deactivated" if heated else "shaker_deactivated"}

    def execute(self, prepared):
        self.backend.check_ready()
        if (not isinstance(prepared, PreparedOrbitalShake)
                or self.preparations.get(prepared.preparation_id) is not prepared):
            raise DriverValidationError("DRV_OT_MODULE_PREPARATION", "Foreign, modified or consumed preparation")
        if self.bindings.config.fingerprint() != prepared.configuration_revision:
            raise DriverValidationError("DRV_OT_MODULE_STALE", "Configuration changed after preparation")
        if self.backend.module_for_labware(prepared.labware) != prepared.module_id:
            raise DriverValidationError("DRV_OT_MODULE_BINDING", "Plate moved after preparation")
        self.backend.module_access.require_idle(prepared.module_id)
        if self.backend.pipette.has_tip:
            raise DriverValidationError("DRV_OT_TIP_ATTACHED", "Latching requires no attached tip")
        self.preparations.pop(prepared.preparation_id)
        module = self.backend.modules[prepared.module_id]
        start = len(self.backend.protocol.commands())
        phases, failure = {}, None
        try:
            self.backend.module_access.begin_processing(prepared.module_id, prepared.intent.step_id)
            phases["close_latch"] = "started"
            module.close_labware_latch()
            self.backend.module_access.require_closed(prepared.module_id)
            phases["close_latch"] = "returned"
            temperature = prepared.intent.temperature_celsius
            if temperature is not None:
                phases["set_temperature"] = "started"
                module.set_and_wait_for_temperature(temperature)
                phases["set_temperature"] = "returned"
            phases["set_speed"] = "started"
            module.set_and_wait_for_shake_speed(prepared.intent.rate_rpm)
            phases["set_speed"] = "returned"
            phases["hold"] = "started"
            self.backend.protocol.delay(seconds=prepared.intent.duration_seconds)
            phases["hold"] = "returned"
            phases["deactivate"] = "started"
            module.deactivate_shaker()
            phases["deactivate"] = "returned"
            if temperature is not None:
                phases["deactivate_heater"] = "started"
                module.deactivate_heater()
                phases["deactivate_heater"] = "returned"
            self.backend.module_access.finish_processing(prepared.module_id, prepared.intent.step_id)
        except Exception as error:
            failure = f"{type(error).__name__}: {error}"
            self.backend.poisoned = True
        payload = {**self.describe(prepared), "commands": self.backend.protocol.commands()[start:],
                   "phases": phases, "evidence_scope": "virtual_module_command_observation",
                   "speed_measured": False, "mixing_result_measured": False, "duration_clock": "simulated",
                   "latch_observed_status": module.labware_latch_status, "speed_observed_status": module.speed_status,
                   "readiness_evidence": "blocking_set_speed_returned" if phases.get("set_speed") == "returned" else "unknown",
                   "failure": failure}
        if prepared.intent.temperature_celsius is not None:
            payload["sample_temperature_measured"] = False
            payload["temperature_observed_status"] = module.temperature_status
        result = TransferFeedback("unknown" if failure else "completed", "simulation", prepared.intent.step_id,
                                  prepared.configuration_revision, {}, payload)
        self.receipts.append(result)
        return result
