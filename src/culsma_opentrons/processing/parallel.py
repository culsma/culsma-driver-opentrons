"""One native processing wave, shared by CLI and OS; no scheduling dependency."""
from dataclasses import dataclass
from uuid import uuid4

from culsma_opentrons.models import DriverValidationError, TransferFeedback
from culsma_opentrons.progress import observed_operation
from culsma_opentrons.instruments.heater_shaker.models import OrbitalShakeIntent
from culsma_opentrons.processing.thermal_models import TemperatureHoldIntent


@dataclass(frozen=True)
class PreparedProcessingWave:
    preparation_id: str
    step_id: str
    members: tuple
    bindings: tuple
    configuration_revision: str


class ParallelProcessingInteractor:
    def __init__(self, session):
        self.session = session
        self.preparations = {}
        self.receipts = []

    def key(self, intent):
        return (type(intent), intent.duration_seconds, intent.temperature_celsius,
                getattr(intent, 'rate_rpm', None))

    def validate_parameters(self, intent, model):
        if not isinstance(intent, (OrbitalShakeIntent, TemperatureHoldIntent)):
            raise DriverValidationError('DRV_OT_MODULE_REQUEST', 'Thermal hold or orbital shaking required')
        if model not in {'heaterShakerModuleV1', 'temperature module gen2'}:
            raise DriverValidationError('DRV_OT_MODULE_REQUEST', 'Module has no parallel implementation')
        if isinstance(intent, OrbitalShakeIntent) and (model != 'heaterShakerModuleV1' or not 200 <= intent.rate_rpm <= 3000):
            raise DriverValidationError('DRV_OT_MODULE_RATE', 'Orbital shaking requires a compatible Heater-Shaker')
        temperature = intent.temperature_celsius
        if temperature is not None and (not (37 if model == 'heaterShakerModuleV1' else 4) <= temperature <= 95
                or isinstance(intent, TemperatureHoldIntent) and int(temperature) != temperature):
            raise DriverValidationError('DRV_OT_MODULE_TEMPERATURE', 'Setpoint outside the implemented module method')

    def prepare(self, step_id, intents, bindings):
        self.session.check_ready()
        if not intents or len({self.key(i) for i in intents}) != 1:
            raise DriverValidationError('DRV_OT_WAVE_CONDITIONS', 'A wave belongs to one treatment with equal conditions')
        members = []
        for intent in intents:
            prepared = (self.session.prepare_orbital_shake(intent, bindings) if isinstance(intent, OrbitalShakeIntent)
                        else self.session.prepare_temperature_hold(intent, bindings))
            model = self.session.bindings.config.modules[prepared.module_id]['model']
            self.validate_parameters(intent, model)
            members.append(prepared)
        return self.from_members(step_id, tuple(members), bindings)

    def from_members(self, step_id, members, bindings):
        if not members or len({self.key(m.intent) for m in members}) != 1:
            raise DriverValidationError('DRV_OT_WAVE_CONDITIONS', 'Equal processing conditions required')
        for member in members:
            model = self.session.bindings.config.modules[member.module_id]['model']
            self.validate_parameters(member.intent, model)
            owner = self.session.agitation if isinstance(member.intent, OrbitalShakeIntent) else self.session.thermal.owner(member)
            if owner.preparations.get(member.preparation_id) is not member:
                raise DriverValidationError('DRV_OT_MODULE_PREPARATION', 'Foreign processing member')
        if (len({m.module_id for m in members}) != len(members)
                or len({m.labware for m in members}) != len(members)
                or len({m.intent.step_id for m in members}) != len(members)):
            raise DriverValidationError('DRV_OT_WAVE_IDENTITY', 'Each concurrent load needs its own module, plate and step')
        value = PreparedProcessingWave(str(uuid4()), step_id, tuple(members), tuple(bindings),
                                       self.session.bindings.config.fingerprint())
        self.preparations[value.preparation_id] = value
        return value

    def describe(self, prepared):
        return {'operation_kind': 'processing_wave', 'resource_requirements': {},
                'module_ids': [m.module_id for m in prepared.members],
                'member_step_ids': [m.intent.step_id for m in prepared.members],
                'affected_labware': [m.labware for m in prepared.members],
                'hold_seconds': prepared.members[0].intent.duration_seconds,
                'postcondition': 'all_modules_idle'}

    def access(self, member):
        backend = self.session.backend
        if self.session.bindings.config.modules[member.module_id]['model'] == 'heaterShakerModuleV1':
            return backend.module_access, 'begin_processing', 'finish_processing'
        return backend.temperature_access, 'begin_hold', 'finish_hold'

    def stop(self, member, events):
        """Best effort on both outputs; a failed stop never skips other modules."""
        module = self.session.backend.modules[member.module_id]
        hhs = self.session.bindings.config.modules[member.module_id]['model'] == 'heaterShakerModuleV1'
        failures = []
        for method in (('deactivate_shaker', 'deactivate_heater') if hhs else ('deactivate',)):
            try:
                getattr(module, method)()
                events.append({'module_id': member.module_id, 'phase': method, 'status': 'returned'})
            except Exception as error:
                failures.append(str(error))
                events.append({'module_id': member.module_id, 'phase': method, 'status': 'unknown', 'error': str(error)})
        return failures

    @observed_operation('processing_wave', session_owner=True)
    def execute(self, prepared):
        session, backend = self.session, self.session.backend
        session.check_ready()
        if self.preparations.get(prepared.preparation_id) is not prepared:
            raise DriverValidationError('DRV_OT_MODULE_PREPARATION', 'Foreign, changed or consumed wave')
        if prepared.configuration_revision != session.bindings.config.fingerprint():
            raise DriverValidationError('DRV_OT_MODULE_STALE', 'Configuration changed')
        for member in prepared.members:
            if backend.module_for_labware(member.labware) != member.module_id:
                raise DriverValidationError('DRV_OT_MODULE_BINDING', 'Plate moved after wave preparation')
            self.access(member)[0].require_idle(member.module_id)
        if backend.pipette.has_tip:
            raise DriverValidationError('DRV_OT_TIP_ATTACHED', 'Remove attached tip before module processing')
        self.preparations.pop(prepared.preparation_id)
        # Consume scalar preparations too, so no alternate execution can replay them.
        for member in prepared.members:
            if session.motion is not None:
                session.motion.consume_processing(member)
            owner = session.agitation if isinstance(member.intent, OrbitalShakeIntent) else session.thermal.owner(member)
            owner.preparations.pop(member.preparation_id)
            if isinstance(member.intent, TemperatureHoldIntent):
                session.thermal.owners.pop(member.preparation_id)
        start = len(backend.protocol.commands())
        events, active, failures = [], [], []
        hold_returned = False
        try:
            for member in prepared.members:
                access, begin, _ = self.access(member)
                getattr(access, begin)(member.module_id, member.intent.step_id)
                active.append(member)
                module = backend.modules[member.module_id]
                if session.bindings.config.modules[member.module_id]['model'] == 'heaterShakerModuleV1':
                    module.close_labware_latch()
                    backend.module_access.require_closed(member.module_id)
                if member.intent.temperature_celsius is not None:
                    setter = getattr(module, 'set_target_temperature', None) or module.start_set_temperature
                    setter(member.intent.temperature_celsius)
                events.append({'module_id': member.module_id, 'phase': 'started', 'status': 'returned'})
            for member in prepared.members:
                module = backend.modules[member.module_id]
                if member.intent.temperature_celsius is not None:
                    if hasattr(module, 'wait_for_temperature'):
                        module.wait_for_temperature()
                    else:
                        module.await_temperature(member.intent.temperature_celsius)
            for member in prepared.members:
                module = backend.modules[member.module_id]
                if isinstance(member.intent, OrbitalShakeIntent):
                    module.set_and_wait_for_shake_speed(member.intent.rate_rpm)
                events.append({'module_id': member.module_id, 'phase': 'ready', 'status': 'returned'})
            # API 2.20: the first shaker keeps running while the next reaches speed.
            # All-ready is the shared hold boundary, followed by one delay, not N.
            backend.protocol.delay(seconds=prepared.members[0].intent.duration_seconds)
            hold_returned = True
        except Exception as error:
            failures.append(str(error))
        finally:
            for member in active:
                stopped = self.stop(member, events)
                failures.extend(stopped)
                if not stopped:
                    try:
                        access, _, finish = self.access(member)
                        getattr(access, finish)(member.module_id, member.intent.step_id)
                    except Exception as error:
                        failures.append(str(error))
        if failures:
            backend.poisoned = True
        payload = {**self.describe(prepared), 'commands': backend.protocol.commands()[start:],
                   'action_results': events, 'hold_returned': hold_returned, 'failures': failures,
                   'duration_clock': 'simulated', 'evidence_scope': 'virtual_module_command_observation',
                   'sample_temperature_measured': False, 'mixing_result_measured': False}
        receipt = TransferFeedback('unknown' if failures else 'completed', 'simulation', prepared.step_id,
                                   prepared.configuration_revision, {}, payload)
        self.receipts.append(receipt)
        return receipt
