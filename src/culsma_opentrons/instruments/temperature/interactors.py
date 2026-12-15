from dataclasses import asdict
from uuid import uuid4
from culsma_opentrons.models import DriverValidationError, TransferFeedback
from culsma_opentrons.processing.thermal_models import TemperatureHoldIntent, PreparedTemperatureHold
from culsma_opentrons.processing.configuration import ModuleConfigurationInteractor
from culsma_opentrons.processing.scope import ModuleScopeInteractor


class TemperatureModuleAccessInteractor:
    """Command ownership supplements SDK observations, which can stay idle in simulation."""
    def __init__(self, backend):
        self.backend = backend
        self.active = {}

    def require_idle(self, module_id):
        module = self.backend.modules[module_id]
        if module_id in self.active or module.status != "idle" or module.target is not None:
            raise DriverValidationError("DRV_OT_MODULE_BUSY", "Temperature module must be inactive")

    def validate_transfer(self, operation):
        labware = {address.labware for command in operation.commands
                   for address in (command.source_address, command.target_address)}
        for name in labware:
            module = self.backend.module_for_labware(name)
            if module is not None and self.backend.config.modules[module]["model"] == ModuleConfigurationInteractor.temperature:
                self.require_idle(module)

    def begin_hold(self, module_id, step_id):
        self.require_idle(module_id)
        self.active[module_id] = step_id

    def finish_hold(self, module_id, step_id):
        module = self.backend.modules[module_id]
        if self.active.get(module_id) != step_id or module.status != "idle" or module.target is not None:
            raise DriverValidationError("DRV_OT_MODULE_BUSY", "Temperature module release is unconfirmed")
        self.active.pop(module_id)


class TemperatureHoldInteractor:
    def __init__(self,backend,bindings):
        self.backend,self.bindings=backend,bindings
        self.preparations={}
        self.receipts=[]

    def prepare(self,intent,bindings):
        self.backend.check_ready()
        if not isinstance(intent,TemperatureHoldIntent):
            raise DriverValidationError('DRV_OT_MODULE_REQUEST','Typed temperature hold required')
        t=intent.temperature_celsius
        if not 4<=t<=95 or int(t)!=t:
            raise DriverValidationError('DRV_OT_MODULE_TEMPERATURE','Module requires exact integral Celsius setpoint from 4 to 95')
        module_id, labware = ModuleScopeInteractor(self.backend, self.bindings).resolve(
            intent, bindings, ModuleConfigurationInteractor.temperature)
        self.require_idle(module_id)
        prepared=PreparedTemperatureHold(str(uuid4()),intent,module_id,labware,self.bindings.config.fingerprint())
        self.preparations[prepared.preparation_id]=prepared
        return prepared

    def require_idle(self, module_id):
        self.backend.temperature_access.require_idle(module_id)

    def describe(self,prepared):
        return {'operation_kind':'thermal_hold','resource_requirements':{},
                'module_id':prepared.module_id,'affected_labware':prepared.labware,
                'request':asdict(prepared.intent),'postcondition':'module_idle'}

    def execute(self,prepared):
        self.backend.check_ready()
        if (not isinstance(prepared,PreparedTemperatureHold)
                or self.preparations.get(prepared.preparation_id) is not prepared):
            raise DriverValidationError('DRV_OT_MODULE_PREPARATION','Foreign, modified or consumed preparation')
        if self.bindings.config.fingerprint()!=prepared.configuration_revision:
            raise DriverValidationError('DRV_OT_MODULE_STALE','Configuration changed after preparation')
        if self.backend.module_for_labware(prepared.labware) != prepared.module_id:
            raise DriverValidationError("DRV_OT_MODULE_BINDING", "Plate moved after preparation")
        self.require_idle(prepared.module_id)
        self.preparations.pop(prepared.preparation_id)
        module=self.backend.modules[prepared.module_id]
        start=len(self.backend.protocol.commands());phases={};error=None
        try:
            self.backend.temperature_access.begin_hold(prepared.module_id, prepared.intent.step_id)
            phases['set_temperature']='started'
            module.set_temperature(prepared.intent.temperature_celsius)
            phases['set_temperature']='returned'
            phases['hold']='started'
            self.backend.protocol.delay(seconds=prepared.intent.duration_seconds)
            phases['hold']='returned'
            phases['deactivate']='started'
            module.deactivate()
            phases['deactivate']='returned'
            self.backend.temperature_access.finish_hold(prepared.module_id, prepared.intent.step_id)
        except Exception as failure:
            error=f'{type(failure).__name__}: {failure}'
            self.backend.poisoned=True
        payload={**self.describe(prepared),'commands':self.backend.protocol.commands()[start:],
                 'phases':phases,'evidence_scope':'virtual_module_command_observation',
                 'sample_temperature_measured':False,'duration_clock':'simulated',
                 'readiness_evidence':'blocking_set_temperature_returned' if phases.get('set_temperature')=='returned' else 'unknown',
                 'module_end_status':module.status,'failure':error}
        result=TransferFeedback('unknown' if error else 'completed','simulation',prepared.intent.step_id,
                                prepared.configuration_revision,{},payload)
        self.receipts.append(result)
        return result
