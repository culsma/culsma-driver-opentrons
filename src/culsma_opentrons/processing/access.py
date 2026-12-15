from culsma_opentrons.models import DriverValidationError
from culsma_opentrons.processing.configuration import ModuleConfigurationInteractor


class TransferModuleAccessInteractor:
    """Shared Heater-Shaker ownership and authorized Transfer prerequisites."""
    def __init__(self, backend):
        self.backend = backend
        self.active = {}

    def modules_for(self, operation):
        labware = {address.labware for command in operation.commands
                   for address in (command.source_address, command.target_address)}
        modules = {self.backend.module_for_labware(name) for name in labware}
        return tuple(sorted(name for name in modules if name is not None
                            and self.backend.config.modules[name]["model"] == ModuleConfigurationInteractor.heater_shaker))

    def require_idle(self, module_id):
        if module_id in self.active:
            raise DriverValidationError("DRV_OT_MODULE_BUSY", "Heater-Shaker operation has not released ownership")
        self.require_observed_idle(module_id)

    def begin_processing(self, module_id, step_id):
        self.require_idle(module_id)
        self.active[module_id] = step_id

    def finish_processing(self, module_id, step_id):
        if self.active.get(module_id) != step_id:
            raise DriverValidationError("DRV_OT_MODULE_BUSY", "Heater-Shaker owner does not match")
        self.require_observed_idle(module_id)
        self.active.pop(module_id)

    def require_observed_idle(self, module_id):
        module = self.backend.modules[module_id]
        if module.speed_status != "idle" or module.target_speed not in (None, 0):
            raise DriverValidationError("DRV_OT_MODULE_BUSY", "Shaker must be idle before this operation")
        if module.temperature_status != "idle" or module.target_temperature is not None:
            raise DriverValidationError("DRV_OT_MODULE_BUSY", "Heater must be inactive before this operation")

    def require_closed(self, module_id):
        if self.backend.modules[module_id].labware_latch_status not in {"idle_closed", "idle_unknown"}:
            raise DriverValidationError("DRV_OT_LATCH_UNCONFIRMED", "Latch close is contradicted by module state")

    def validate(self, operation):
        self.backend.temperature_access.validate_transfer(operation)
        self.backend.magnetic_access.validate(operation)
        self.backend.thermocycler_access.validate(operation)
        for module_id in self.modules_for(operation):
            self.require_idle(module_id)

    def describe(self, operation):
        return ([{"module_id": name, "action": "close_labware_latch"} for name in self.modules_for(operation)]
                + self.backend.magnetic_access.describe(operation)
                + self.backend.thermocycler_access.describe(operation))

    def execute(self, operation):
        self.validate(operation)
        self.backend.magnetic_access.observe(operation)
        for item in [{"module_id": name, "action": "close_labware_latch"} for name in self.modules_for(operation)]:
            observation = {**item, "status": "completion_unknown"}
            self.backend.module_action_results.append(observation)
            module = self.backend.modules[item["module_id"]]
            module.close_labware_latch()
            self.require_closed(item["module_id"])
            observation.update(status="returned", latch_observed_status=module.labware_latch_status,
                               evidence="blocking_close_latch_returned")
        self.backend.thermocycler_access.execute(operation)
