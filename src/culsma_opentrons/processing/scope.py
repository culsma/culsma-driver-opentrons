from culsma_opentrons.models import DriverValidationError


class ModuleScopeInteractor:
    def __init__(self, backend, bindings):
        self.backend, self.bindings = backend, bindings

    def resolve(self, intent, bindings, model):
        addresses = {binding.reference: binding.address for binding in bindings}
        try:
            locations = [addresses[target] for target in intent.targets]
        except KeyError as error:
            raise DriverValidationError("DRV_OT_MODULE_BINDING", "Missing target binding") from error
        if len({p.labware for p in locations}) != 1:
            raise DriverValidationError("DRV_OT_MODULE_SCOPE", "One module labware per request")
        labware = locations[0].labware
        module_id = self.backend.module_for_labware(labware)
        spec = self.bindings.config.modules.get(module_id, {})
        models = (model,) if isinstance(model, str) else model
        if module_id not in self.backend.modules or spec.get("model") not in models:
            raise DriverValidationError("DRV_OT_MODULE_BINDING", "Target is not on a compatible configured module")
        if any(b.address.labware == labware and b.reference not in intent.targets for b in bindings):
            raise DriverValidationError("DRV_OT_MODULE_SCOPE", "Every declared container on affected labware must be included")
        return module_id, labware
