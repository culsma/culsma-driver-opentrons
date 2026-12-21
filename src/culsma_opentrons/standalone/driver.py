"""Core Driver implementation for a standalone simulated workstation."""
from copy import deepcopy
from ..instruments.pipetting.policy import StrokeMode, TipPolicy
from culsma.runtime.material.compute import MaterialCompute
from culsma.driver.interface import (
    DriverStepProposal, PreparedDriverStep,
    DriverCapabilities, DriverCapabilityResult, DriverError, DriverResult, ExecutionStatus, GroupDriverResult,
)
from ..operations.models import PipetteMixIntent, ResolvedContainerRef, TransferAliquot
from ..feedback import OpentronsFeedback
from ..models import DriverValidationError, ContainerHandle, TransferCommand
from ..faults import OpentronsFaultMappingInteractor
from culsma_opentrons.instruments.plate_transport.interactors import MotionConfigurationInteractor
from culsma_opentrons.instruments.plate_transport.models import LabwareMoveIntent
from culsma_opentrons.instruments.centrifuge.models import CycleSettings
from culsma_opentrons.instruments.incubator.environment import ReferenceEnvironmentInteractor
from culsma_opentrons.instruments.pipetting.mixing import PipetteMixInteractor
from culsma_opentrons.instruments.pipetting.translator import plan_strokes
from .mapping import OperationKind, ProgramOperationMapper


class StandaloneDriver:
    def __init__(self, config, session, *, preflight=False, grouped_ids=()):
        self.config, self.session = config, session
        self.preflight = preflight
        self.driver_capabilities = DriverCapabilities(
            projection_only=preflight, supports_group_execution=True,
        )
        self.grouped_ids = grouped_ids
        self.environment = ReferenceEnvironmentInteractor(config)
        self.constraints = session.transfers.constraints
        self.mixer = PipetteMixInteractor(session.bindings, constraints=self.constraints)
        self.positions = MotionConfigurationInteractor().initial_locations(config)
        self.tips_required = 0
        self.prepared = {}
        self.processing_plans = {}
        self.receipts = []

    def execution_evidence(self):
        return {
            'mode': 'preflight' if self.preflight else 'simulation',
            'configuration_revision': self.config.fingerprint(), 'receipts': deepcopy(self.receipts),
        }

    def projected_positions(self, step_id, current=None):
        positions = dict(self.positions if current is None else current)
        for route in self.config.labware_moves.get(step_id, []):
            destination = route['destination']
            if destination in positions.values():
                raise DriverValidationError('DRV_OT_MOTION_LOCATION', f'Movement destination {destination} is occupied')
            positions[route['labware']] = destination
        return positions

    def pipette_commands(self, operation):
        """Plan stroke volumes for method checks without moving or binding labware."""
        request = operation.request
        addresses = {b.reference.container_id: b.address for b in operation.bindings}
        if operation.kind is OperationKind.MIX:
            target = request.target.id
            aliquots, mode = [(target, request.volume_uL)], StrokeMode.SINGLE
        elif operation.kind is OperationKind.TRANSFER:
            target = request.target.container_id
            aliquots = [(a.source.container_id, a.volume_uL) for a in request.aliquots]
            mode = self.config.transfer_policy.stroke_mode
        else:
            raise DriverValidationError('DRV_OT_OP_UNSUPPORTED', 'Pipette commands require transfer or mixing')
        pipette = self.session.backend.pipette
        commands = []
        for index, (source, volume) in enumerate(aliquots):
            strokes = plan_strokes(volume, pipette.min_volume, pipette.max_volume, mode)
            aliquot_id = f'{request.step_id}/aliquot/{index}'
            for stroke, amount in enumerate(strokes):
                commands.append(TransferCommand(request.step_id, ContainerHandle(source), ContainerHandle(target),
                    addresses[source], addresses[target], amount, aliquot_id, f'{aliquot_id}/stroke/{stroke}'))
        return tuple(commands)

    def validate(self, proposal: DriverStepProposal, operation, positions, *, grouped=False):
        step = proposal.driver_step
        backend = self.session.backend
        result = proposal.material_result
        addresses = {b.reference.container_id: b.address for b in operation.bindings}
        for identity, address in addresses.items():
            container = result.material_state['containers'][identity]
            if container.get('metadata', {}).get('kind') not in {'well', 'tube'}:
                raise DriverValidationError('DRV_OT_LABWARE_UNSUPPORTED', 'Only well/tube allocations are mapped')
            if container.get('volume_uL', 0) > backend.well(address).max_volume:
                raise DriverValidationError('DRV_OT_CAPACITY', 'Resolved liquid exceeds physical well capacity')
            capacity = container.get('metadata', {}).get('capacity_uL')
            if capacity is None or capacity > backend.well(address).max_volume:
                raise DriverValidationError('DRV_OT_CAPACITY', 'An explicit capacity within the physical well limit is required')
        labwares = {addresses[t].labware for t in operation.targets}
        tips = 0
        if operation.environment is not None:
            self.environment.select(operation.environment, labwares, positions,
                transfer=operation.kind in (OperationKind.MIX, OperationKind.TRANSFER))
            # One plate shares its environment; all bound samples must be declared.
            if operation.kind is OperationKind.HOLD and {b.reference.container_id for b in operation.bindings if b.address.labware in labwares} != set(operation.targets):
                raise DriverValidationError('DRV_OT_ENVIRONMENT_TARGETS', 'Declare all affected samples on the incubated plate')
        if operation.kind in (OperationKind.MIX, OperationKind.TRANSFER):
            if any(positions[lw].startswith('module:') for lw in labwares):
                raise DriverValidationError('DRV_OT_TRANSFER_LOCATION', 'Move the plate to an accessible deck location before pipetting')
            if operation.kind is OperationKind.MIX:
                request = operation.request
                if not 0 < request.volume_uL <= request.available_uL:
                    raise DriverValidationError('DRV_OT_MIX_VOLUME', 'Mixing exceeds available liquid')
            if not grouped:
                self.config.transfer_policy.validate_disposal(backend.pipette.channels, 1)
            commands = self.pipette_commands(operation)
            _, resolutions = self.constraints.resolve(operation.request.requirements, commands)
            if any(item.status in {'partial', 'unmet'} for item in resolutions):
                raise DriverValidationError('DRV_OT_REQUIREMENT_UNSUPPORTED', 'Incomplete transfer method')
            tips = len(commands)
            if self.tips_required + tips > sum(len(r.wells()) for r in backend.pipette.tip_racks):
                raise DriverValidationError('DRV_OT_TIPS_INSUFFICIENT', 'The complete program exceeds configured tip capacity')
        if operation.kind is OperationKind.PROCESSING:
            self.processing_plans[step.step_id] = self.session.processing_pool.plan(operation.request, operation.bindings, positions)
        if operation.kind is OperationKind.CENTRIFUGE:
            if len(labwares) != 1:
                raise DriverValidationError('DRV_OT_CENTRIFUGE_BINDING', 'One sample plate is required')
            labware = next(iter(labwares))
            location = positions[labware]
            dock = self.config.reference_devices.get(location.removeprefix('module:'))
            if not location.startswith('module:') or dock is None or labware not in dock.sample_masses_grams:
                raise DriverValidationError('DRV_OT_CENTRIFUGE_LOAD', 'Move the sample plate to a compatible centrifuge')
            if {b.reference.container_id for b in operation.bindings if b.address.labware == labware} != set(operation.targets):
                raise DriverValidationError('DRV_OT_CENTRIFUGE_BINDING', 'Declare all samples on the centrifuged plate')
            p, r = dock.profile, operation.request
            p.validate(CycleSettings(labware, p.convert_drive(r.drive_value, r.drive_unit), p.drive_unit,
                                     r.duration_seconds, r.temperature_celsius))
            if abs(dock.sample_masses_grams[labware] - dock.counterweight.mass_grams) > p.max_imbalance_grams:
                raise DriverValidationError('DRV_OT_CENTRIFUGE_IMBALANCE', 'Configured rotor loads are unbalanced')
        return tips

    def check_prepared(self, proposal: DriverStepProposal):
        step = proposal.driver_step
        self.prepared.pop(step.step_id, None)
        # The core supplies the projected material for each member to execute_group.
        if self.driver_capabilities.supports_group_execution and step.step_id in self.grouped_ids:
            return DriverCapabilityResult(True, "DRV_OT_GROUP_MEMBER")
        try:
            if not self.preflight:
                self.session.check_ready()
            operation = ProgramOperationMapper(self.config, proposal, constraints=self.constraints).map()
            positions = self.projected_positions(step.step_id)
            tips = self.validate(proposal, operation, positions)
            self.prepared[step.step_id] = (step, operation, positions, tips)
            return DriverCapabilityResult(True, 'DRV_OT_SUPPORTED')
        except (ValueError, TypeError, KeyError) as error:
            code = getattr(error, 'code', 'DRV_OT_MAPPING_INVALID')
            phase = 'preflight' if self.preflight else 'check'
            return DriverCapabilityResult(
                False, code, error=DriverError(code, phase=phase, retryable=self.preflight),
                payload={'message': str(error), 'step_id': step.step_id, 'phase': phase, 'retry_safe': self.preflight},
            )

    def preserves_group_material(self, group, description):
        if not description.get("reordering_required"):
            return True
        # Only a different physical order needs a new language projection.
        compute = MaterialCompute()
        material = group.members[0].before_material_state
        for wave in description["waves"]:
            for index in wave["semantic_ordinals"]:
                member = group.members[index]
                if (member.runtime_step.gate or {}).get("runtime_conditions"):
                    return False
                result = compute.apply_step(member.runtime_step, material)
                if not result.ok:
                    return False
                material = result.material_state
        return material == group.members[-1].material_result.material_state

    def execute_group(self, group):
        ids = group.member_ids
        operations = []
        positions = self.positions
        try:
            for member in group.members:
                step = member.driver_step
                operation = ProgramOperationMapper(self.config, member, constraints=self.constraints).map()
                positions = self.projected_positions(step.step_id, positions)
                tips = self.validate(member, operation, positions, grouped=True)
                operations.append((step, operation, positions, tips))
            serial = not self.session.supports_collective_execution
            shared_mix = (len(operations) > 1 and self.config.transfer_policy.tip_policy is TipPolicy.AUTO
                          and all(op.kind is OperationKind.MIX and not op.request.requirements and
                                  op.request.target == operations[0][1].request.target
                                  for _, op, _, _ in operations))
            if (serial and not shared_mix) or any(
                    op.kind is OperationKind.NO_ACTION or op.environment or op.producer_step_id or self.config.labware_moves.get(step.step_id)
                    for step, op, _, _ in operations):
                if any(item[3] for item in operations):
                    self.config.transfer_policy.validate_disposal(self.session.backend.pipette.channels, 1)
                if self.tips_required + sum(item[3] for item in operations) > self.session.backend.tip_capacity():
                    raise DriverValidationError("DRV_OT_TIPS_INSUFFICIENT", "Insufficient tips for this group")
                results = []
                for member, item in zip(group.members, operations, strict=True):
                    self.prepared[item[0].step_id] = item
                    result = self.execute_prepared(member)
                    results.append(result)
                    if not result.ok:
                        break
                results.extend([OpentronsFeedback.rejected("DRV_OT_NOT_STARTED")] * (len(ids) - len(results)))
                return GroupDriverResult(ids, tuple(results))
            intents = []
            for step, op, _, _ in operations:
                if op.kind is OperationKind.MIX:
                    ref = ResolvedContainerRef(op.request.target.id)
                    intents.append(PipetteMixIntent(step.step_id, ref, (TransferAliquot(ref, op.request.volume_uL),),
                                                   step.span, op.request.requirements))
                else:
                    intents.append(op.request)
            prepared = self.session.prepare_group(group.step_id, intents, operations[0][1].bindings,
                                                  previous_tips=self.tips_required if self.preflight else None)
            description = self.session.describe_group(prepared)
            if not self.preserves_group_material(group, description):
                self.session.discard_group(prepared)
                prepared = self.session.prepare_group(group.step_id, intents, operations[0][1].bindings,
                    previous_tips=self.tips_required if self.preflight else None, preserve_order=True)
                description = self.session.describe_group(prepared)
            self.tips_required += description["resource_requirements"]["tips"]
            if self.preflight:
                self.session.discard_group(prepared)
                return GroupDriverResult(ids, tuple(DriverResult.from_status(ExecutionStatus.PROJECTED, "DRV_OT_PREFLIGHT") for _ in ids))
            return self.execute_waves(prepared, ids)
        except (ValueError, KeyError, TypeError) as error:
            failure = OpentronsFeedback.rejected(getattr(error, "code", "DRV_OT_GROUP_INVALID"),
                                   {"message": str(error), "error_severity": "fatal"})
            return GroupDriverResult(ids, (failure,) * len(ids))

    def execute_waves(self, prepared, ids):
        waves = getattr(prepared, "waves", ())
        results = {}
        for wave in waves or (prepared,):
            expected = tuple(request.step_id for request in wave.requests)
            try:
                feedback = (self.session.execute_group_wave(prepared, wave) if waves
                            else self.session.execute_group(prepared))
                payload = {**feedback.payload, "outcome": feedback.outcome, "error_severity": "fatal"}
                if feedback.step_id != wave.group_id or tuple(payload.get("member_step_ids", ())) != expected:
                    result = OpentronsFeedback.outcome("unknown", "DRV_OT_WAVE_MISMATCH", {
                        "wave_id": wave.group_id, "member_step_ids": list(expected),
                        "reported_step_id": feedback.step_id, "reported_receipt": payload, "retry_safe": False,
                    })
                    self.receipts.append(deepcopy(result.payload))
                else:
                    result = OpentronsFeedback.outcome(feedback.outcome, "DRV_OT_TRANSFER_FAILED",
                                                        {"wave_id": wave.group_id})
                    self.receipts.append(payload)
            except Exception as error:
                evidence = {"wave_id": wave.group_id, "member_step_ids": list(expected),
                            "message": str(error), "exception_type": type(error).__name__, "retry_safe": False}
                result = OpentronsFeedback.outcome("unknown", "DRV_OT_EXECUTION_UNKNOWN", evidence)
                self.receipts.append(deepcopy(result.payload))
            for member_id in expected:
                results[member_id] = result
            if not result.ok:
                self.session.backend.poisoned = True
                break
        not_started = OpentronsFeedback.rejected("DRV_OT_NOT_STARTED")
        return GroupDriverResult(ids, tuple(results.get(identity, not_started) for identity in ids))

    def execute_routes(self, step_id):
        for index, route in enumerate(self.config.labware_moves.get(step_id, [])):
            motion = self.session.motion
            intent = LabwareMoveIntent(f'{step_id}/move/{index}', route['labware'],
                motion.positions()[route['labware']], route['destination'], motion.state['revision'])
            feedback = self.session.execute_labware_move(self.session.prepare_labware_move(intent))
            self.receipts.append({'step_id': step_id, 'outcome': feedback.outcome, **feedback.payload})
            if feedback.outcome != 'completed':
                return OpentronsFeedback.outcome(feedback.outcome, 'DRV_OT_MOTION_FAILED', {**feedback.payload, 'error_severity': 'fatal'})
        return None

    def execute_operation(self, step, operation):
        addresses = {b.reference.container_id: b.address for b in operation.bindings}
        payload = {'operation_kind': operation.kind.value, 'step_id': step.step_id, 'mode': 'simulation'}
        if operation.environment is not None:
            payload['environment'] = self.environment.execute(step.step_id, operation.environment,
                {addresses[t].labware for t in operation.targets}, self.positions, operation.targets,
                transfer=operation.kind in (OperationKind.MIX, OperationKind.TRANSFER))
        if operation.kind is OperationKind.PROCESSING:
            ok, receipts = self.session.processing_pool.execute(operation.request, operation.bindings, self.processing_plans[step.step_id])
            self.positions = self.session.motion.positions() if self.session.motion else self.positions
            return OpentronsFeedback.outcome('completed' if ok else 'unknown', 'DRV_OT_PROCESSING_FAILED',
                {**payload, 'round_receipts': receipts, 'error_severity': 'fatal'})
        if operation.kind is OperationKind.TRANSFER:
            if operation.producer_step_id:
                prepared = self.session.prepare_centrifuge_supernatant(operation.request, operation.bindings, operation.producer_step_id)
            else:
                prepared = self.session.prepare_transfer(operation.request, operation.bindings)
            feedback = self.session.execute_transfer(prepared)
            return OpentronsFeedback.outcome(feedback.outcome, 'DRV_OT_TRANSFER_FAILED',
                                {**payload, **feedback.payload, 'error_severity': 'fatal'})
        if operation.kind is OperationKind.MIX:
            self.session.bind_references(operation.bindings)
            receipt = self.mixer.execute(self.mixer.prepare(operation.request))
            return OpentronsFeedback.receipt(receipt, {**payload,
                'operation_kind': 'pipette_mix', 'mixed_volume_uL': operation.request.volume_uL,
                'material_net_transfer_uL': 0, 'error_severity': 'fatal'})
        if operation.kind is OperationKind.CENTRIFUGE:
            prepared = self.session.prepare_centrifuge(operation.request, operation.bindings)
            feedback = self.session.execute_centrifuge(prepared)
            return OpentronsFeedback.outcome(feedback.outcome, 'DRV_OT_CENTRIFUGE_FAILED',
                                {**payload, **feedback.payload, 'error_severity': 'fatal'})
        if operation.kind is OperationKind.NO_ACTION:
            payload['evidence_scope'] = 'no_liquid_movement'
        if operation.kind is OperationKind.SETUP:
            payload['evidence_scope'] = 'declared_preloaded_materials'
        return DriverResult.from_status(ExecutionStatus.COMPLETED, 'DRV_OT_SIMULATED', payload)

    def execute_prepared(self, request: PreparedDriverStep):
        step = request.driver_step
        prepared = self.prepared.pop(step.step_id, None)
        if prepared is None or prepared[0] != step:
            return OpentronsFeedback.rejected('DRV_OT_PREPARATION', {'message': 'Check must precede execution', 'error_severity': 'fatal'})
        _, operation, positions, tips = prepared
        if self.preflight:
            self.positions, self.tips_required = positions, self.tips_required + tips
            return DriverResult.from_status(ExecutionStatus.PROJECTED, 'DRV_OT_PREFLIGHT', {'operation_kind': operation.kind.value, 'mode': 'preflight'})
        try:
            route_failure = self.execute_routes(step.step_id)
            if route_failure is not None:
                return route_failure
            self.positions = positions
            self.tips_required += tips
            result = self.execute_operation(step, operation)
        except Exception as error:
            result = OpentronsFeedback.outcome('unknown', getattr(error, 'code', 'DRV_OT_EXECUTION_UNKNOWN'),
                {'message': str(error), 'exception_type': type(error).__name__, 'step_id': step.step_id,
                 'operation_kind': operation.kind.value, 'error_severity': 'fatal', 'retry_safe': False,
                 'faults': [OpentronsFaultMappingInteractor(schema_version=2).completion_fault(
                     error, step.step_id, operation.kind.value, {})]})
        if not result.ok:
            self.session.backend.poisoned = True
        self.receipts.append(deepcopy(result.payload))
        return result
