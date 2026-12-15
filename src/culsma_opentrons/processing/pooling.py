"""Standalone load assignment and exchange; native waves are also usable by OS."""
from dataclasses import dataclass, replace, asdict

from culsma_opentrons.models import DriverValidationError
from culsma_opentrons.instruments.plate_transport.models import LabwareMoveIntent
from culsma_opentrons.instruments.plate_transport.interactors import MotionConfigurationInteractor
from culsma_opentrons.instruments.heater_shaker.models import OrbitalShakeIntent


@dataclass(frozen=True)
class ProcessingLoad:
    intent: object
    labware: str
    module_id: str
    home: str


class ProcessingPoolInteractor:
    def __init__(self, session):
        self.session = session

    def plan(self, intent, bindings, positions=None):
        session = self.session
        config = session.bindings.config
        positions = dict(positions if positions is not None else
                         session.motion.positions() if session.motion else MotionConfigurationInteractor().initial_locations(config))
        addresses = {b.reference: b.address for b in bindings}
        if len(addresses) != len(bindings) or any(t not in addresses for t in intent.targets):
            raise DriverValidationError('DRV_OT_MODULE_BINDING', 'All targets need unique physical bindings')
        plates = {}
        for target in intent.targets:
            plates.setdefault(addresses[target].labware, []).append(target)
        if any(b.address.labware in plates and b.reference not in intent.targets for b in bindings):
            raise DriverValidationError('DRV_OT_MODULE_SCOPE', 'Include all declared samples on each affected plate')
        capabilities = session.processing_capabilities().get(
            'orbital_shake' if isinstance(intent, OrbitalShakeIntent) else 'thermal_hold', {})
        choices = {}
        for plate in plates:
            choices[plate] = []
            for name, cap in sorted(capabilities.items()):
                if plate not in cap['labware']:
                    continue
                try:
                    session.processing_wave.validate_parameters(intent, config.modules[name]['model'])
                except DriverValidationError:
                    continue
                dock = 'module:'+name
                if positions[plate] != dock:
                    if session.motion is None or positions[plate].startswith('module:') or dock in positions.values():
                        continue
                choices[plate].append(name)
            if not choices[plate]:
                raise DriverValidationError('DRV_OT_PROCESSING_NO_ROUTE', f'No compatible available module for {plate}')
        assignments = self.assign(choices)
        queues = {name: [p for p in plates if assignments[p] == name] for name in sorted(set(assignments.values()))}
        waves, ordinal = [], 0
        while any(queues.values()):
            wave = []
            for module, queue in queues.items():
                if not queue:
                    continue
                plate = queue.pop(0)
                targets = tuple(plates[plate])
                changes = {'targets': targets, 'step_id': f'{intent.step_id}/load/{ordinal}'}
                if hasattr(intent, 'material_volumes'):
                    changes['material_volumes'] = tuple(v for v in intent.material_volumes if v.reference in targets)
                wave.append(ProcessingLoad(replace(intent, **changes), plate, module, positions[plate]))
                ordinal += 1
            waves.append(tuple(wave))
        return tuple(waves)

    def assign(self, choices):
        counts, result = {}, {}
        for plate in sorted(choices, key=lambda p: len(choices[p])):
            module = min(choices[plate], key=lambda m: (counts.get(m, 0), m))
            result[plate] = module
            counts[module] = counts.get(module, 0)+1
        return result

    def move(self, step_id, plate, destination):
        motion = self.session.motion
        if motion.positions()[plate] == destination:
            return None
        intent = LabwareMoveIntent(step_id, plate, motion.positions()[plate], destination, motion.state['revision'])
        return self.session.execute_labware_move(self.session.prepare_labware_move(intent))

    def execute(self, intent, bindings, plan):
        # Recompute from actual state before any action, rather than trust stale preflight.
        if plan != self.plan(intent, bindings):
            raise DriverValidationError('DRV_OT_MODULE_STALE', 'Processing positions or assignments changed')
        receipts = []
        for index, wave in enumerate(plan):
            for load in wave:
                if load.home != 'module:'+load.module_id:
                    result = self.move(load.intent.step_id+'/load', load.labware, 'module:'+load.module_id)
                    receipts.append(asdict(result))
                    if result.outcome != 'completed':
                        return False, receipts
            prepared = self.session.processing_wave.prepare(f'{intent.step_id}/wave/{index}',
                                                            tuple(l.intent for l in wave), bindings)
            result = self.session.processing_wave.execute(prepared)
            receipts.append(asdict(result))
            if result.outcome != 'completed':
                return False, receipts
            for load in wave:
                if load.home != 'module:'+load.module_id:
                    result = self.move(load.intent.step_id+'/unload', load.labware, load.home)
                    receipts.append(asdict(result))
                    if result.outcome != 'completed':
                        return False, receipts
        return True, receipts
