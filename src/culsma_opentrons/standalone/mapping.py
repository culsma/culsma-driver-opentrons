"""Translate resolved core steps; the core remains the material authority."""
from dataclasses import dataclass
from enum import StrEnum
from ..support import read_requirements, UnsupportedGate
from ..instruments.pipetting.interactors import implemented_requirements
from culsma.driver.interface import DriverStepProposal
from culsma.runtime.material.refs import MaterialRefResolver
from culsma.runtime.material.args import arg_call, arg_quantity, call_arg_value
from ..models import DriverValidationError, SimulatorBinding, ContainerHandle
from ..operations import ResolvedContainerRef, TransferIntent, TransferAliquot
from culsma_opentrons.instruments.centrifuge.models import CentrifugeIntent, DriveUnit
from culsma_opentrons.instruments.incubator.environment import EnvironmentRequest
from culsma_opentrons.instruments.pipetting.mixing import PipetteMixRequest
from culsma_opentrons.processing.thermal_models import TemperatureHoldIntent, TemperatureTargetVolume
from culsma_opentrons.instruments.heater_shaker.models import OrbitalShakeIntent
from culsma.runtime.values import RuntimeValueResolver
from culsma.domains.agitation import AgitationMode, ShakeMotion
from culsma.pipeline.external_boundary import DEFAULT_EXTERNAL_PARAMETER_NORMALIZER


class OperationKind(StrEnum):
    PROCESSING = "processing"
    SETUP = "setup"
    HOLD = "hold"
    CENTRIFUGE = "centrifuge"
    NO_ACTION = "no_action"
    MIX = "mix"
    TRANSFER = "transfer"


@dataclass(frozen=True)
class MappedOperation:
    kind: OperationKind
    request: object = None
    bindings: tuple = ()
    environment: EnvironmentRequest | None = None
    targets: tuple[str, ...] = ()
    producer_step_id: str | None = None

    def __post_init__(self):
        object.__setattr__(self, 'kind', OperationKind(self.kind))


def quantity(value, factors):
    parsed = arg_quantity(value)
    if parsed is None or parsed['unit'] not in factors:
        raise DriverValidationError('DRV_OT_QUANTITY', 'Unsupported or unresolved device quantity')
    return parsed['value'] * factors[parsed['unit']]


def environment_request(step, *, hold=False):
    env = (step.gate or {}).get('env', {})
    allowed = {'thermal', 'co2', 'duration'} if hold else {'thermal', 'co2'}
    if set(env) - allowed:
        raise DriverValidationError('DRV_OT_ENVIRONMENT_UNSUPPORTED', 'Unconsumed environment conditions')
    if not env:
        return None
    return EnvironmentRequest(quantity(env.get('thermal'), {'C': 1}),
        quantity(env['duration'], {'s': 1, 'min': 60, 'h': 3600}) if hold and 'duration' in env else 0,
        quantity(env['co2'], {'%': 1}) if 'co2' in env else None)


def method_requirements(step, constraints=None):
    """Decode once. Availability and per-command checks belong to the session."""
    try:
        requirements = read_requirements(step)
    except UnsupportedGate as error:
        raise DriverValidationError('DRV_OT_REQUIREMENT_UNSUPPORTED', str(error)) from error
    if not requirements:
        return ()
    methods = implemented_requirements() if constraints is None else constraints.implemented_requirements()
    unsupported = [name for name in requirements if step.op != 'Mutation' or name not in methods]
    if unsupported:
        raise DriverValidationError('DRV_OT_REQUIREMENT_UNSUPPORTED',
            f'Unsupported requirements for {step.op}: {", ".join(unsupported)}')
    return requirements


class ProgramOperationMapper:
    setup_ops = frozenset({'AllocContainer', 'DefineContent', 'LoadContent'})

    def __init__(self, config, proposal: DriverStepProposal, *, constraints=None):
        self.constraints = constraints
        self.config = config
        self.proposal = proposal
        self.material = proposal.before_material_state

    def bindings(self, material=None):
        result = []
        for identity, container in (self.material if material is None else material).get('containers', {}).items():
            allocation = container.get('metadata', {}).get('allocation_step_id')
            if allocation not in self.config.bindings:
                raise DriverValidationError('DRV_OT_BINDING_MISSING', f'No physical binding for {identity}')
            result.append(SimulatorBinding(ResolvedContainerRef(identity), self.config.bindings[allocation]))
        return tuple(result)

    def resolve(self, expression):
        identity = MaterialRefResolver.resolve_target_ref(self.material, expression)
        if identity is None:
            raise DriverValidationError('DRV_OT_BINDING_MISSING', 'Unresolved container reference')
        return identity

    def targets(self, expressions):
        identities = []
        for expression in expressions:
            group = RuntimeValueResolver().resolve_runtime_ref_group(self.material, expression)
            identities.extend([x['resolved_sample'] for x in group] if group is not None else [self.resolve(expression)])
        if not identities or len(set(identities)) != len(identities):
            raise DriverValidationError('DRV_OT_MODULE_SCOPE', 'Distinct resolved processing targets required')
        return tuple(identities)

    def agitation(self, step, bindings):
        args = DEFAULT_EXTERNAL_PARAMETER_NORMALIZER.normalize_runtime_arguments('agit', step.args)
        if (set(args) - {'sample', 'mode', 'motion', 'rate', 'duration'}
                or args.get('mode') is not AgitationMode.SHAKE
                or args.get('motion', ShakeMotion.ORBITAL) is not ShakeMotion.ORBITAL):
            raise DriverValidationError('DRV_OT_MODULE_REQUEST', 'Only orbital shaking is mapped to native shakers')
        targets = self.targets([args['sample']])
        rpm = quantity(args.get('rate'), {'rpm': 1})
        if int(rpm) != rpm:
            raise DriverValidationError('DRV_OT_MODULE_RATE', 'Integral RPM required')
        duration = quantity(args.get('duration'), {'s': 1, 'min': 60, 'h': 3600})
        env = (step.gate or {}).get('env', {})
        if set(env) - {'thermal', 'duration'}:
            raise DriverValidationError('DRV_OT_ENVIRONMENT_UNSUPPORTED', 'Native shaker does not implement these conditions')
        if env and set(self.targets((step.gate or {}).get('env_targets', []))) != set(targets):
            raise DriverValidationError('DRV_OT_ENVIRONMENT_TARGETS', 'Environment and shaker targets must match')
        if 'duration' in env and quantity(env['duration'], {'s': 1, 'min': 60, 'h': 3600}) != duration:
            raise DriverValidationError('DRV_OT_MODULE_REQUEST', 'Conflicting hold durations')
        request = OrbitalShakeIntent(step.step_id, tuple(ResolvedContainerRef(t) for t in targets), int(rpm), duration,
                                    quantity(env['thermal'], {'C': 1}) if 'thermal' in env else None)
        return MappedOperation(OperationKind.PROCESSING, request, bindings, targets=targets)

    def map(self):
        step = self.proposal.driver_step
        if step.op != "Mutation":
            method_requirements(step, self.constraints)
        result = self.proposal.material_result
        if result is None or not result.ok:
            raise DriverValidationError('DRV_OT_MATERIAL_INVALID', 'Core material resolution failed')
        if step.op in self.setup_ops:
            if (step.gate or {}).get('env'):
                raise DriverValidationError('DRV_OT_ENVIRONMENT_UNSUPPORTED', 'Environment on setup is unsupported')
            return MappedOperation(OperationKind.SETUP, bindings=self.bindings(result.material_state))
        bindings = self.bindings()
        if step.op == 'Mutation':
            if set(step.args) - {'target', 'sources', '_runtime_material_resolution'}:
                raise DriverValidationError('DRV_OT_ARGS_UNSUPPORTED', 'Unconsumed mutation arguments')
            return self.mutation(step, result.delta, bindings)
        if step.op == 'env_hold':
            targets = self.targets((step.gate or {}).get('env_targets', []))
            request = environment_request(step, hold=True)
            if step.args or not targets or request is None or request.duration_seconds <= 0:
                raise DriverValidationError('DRV_OT_HOLD_UNSUPPORTED', 'A timed environment hold with targets is required')
            if request.co2_percent is None and any(m['model'] in {'heaterShakerModuleV1', 'temperature module gen2'} for m in self.config.modules.values()):
                intent = TemperatureHoldIntent(step.step_id, tuple(ResolvedContainerRef(t) for t in targets),
                    request.temperature_celsius, request.duration_seconds,
                    tuple(TemperatureTargetVolume(ResolvedContainerRef(t), self.material['containers'][t].get('volume_uL')) for t in targets))
                return MappedOperation(OperationKind.PROCESSING, intent, bindings, targets=targets)
            return MappedOperation(OperationKind.HOLD, bindings=bindings, environment=request, targets=targets)
        if step.op == 'agit':
            return self.agitation(step, bindings)
        if step.op == 'sep':
            program = arg_call(step.args.get('program'))
            env = (step.gate or {}).get('env', {})
            if (program is None or program.get('name') != 'centrifuge_program'
                    or set(step.args) - {'sample', 'program', 'component_fates'}
                    or {a.get('name') for a in program.get('args', [])} != {'drive'}
                    or set(env) - {'thermal', 'duration'}):
                raise DriverValidationError('DRV_OT_SEPARATION_UNSUPPORTED', 'Unsupported separation request')
            drive = arg_quantity(call_arg_value(program, 'drive'))
            if drive is None or drive['unit'] not in {'g', 'rpm'}:
                raise DriverValidationError('DRV_OT_CENTRIFUGE_DRIVE', 'Centrifuge drive requires g or rpm')
            target = self.resolve(step.args['sample'])
            request = CentrifugeIntent(step.step_id, (ResolvedContainerRef(target),), drive['value'],
                DriveUnit(drive['unit']), quantity(env.get('duration'), {'s': 1, 'min': 60, 'h': 3600}),
                quantity(env['thermal'], {'C': 1}) if 'thermal' in env else None)
            return MappedOperation(OperationKind.CENTRIFUGE, request, bindings, targets=(target,))
        raise DriverValidationError('DRV_OT_OP_UNSUPPORTED', f'Unsupported standalone operation: {step.op}')

    def mutation(self, step, delta, bindings):
        requirements = method_requirements(step, self.constraints)
        sources = delta.get('sources', [])
        target = delta.get('target')
        if not sources or target is None:
            raise DriverValidationError('DRV_OT_TRANSFER_UNSUPPORTED', 'No resolved material transfer')
        environment = environment_request(step)
        sources = [source for source in sources if not (
            source.get("mode") in {"quantified", "quantified_self_noop"}
            and source.get("qty", {}).get("unit") in {"uL", "mL", "L"}
            and source["qty"]["value"] == 0)]
        if not sources:
            return MappedOperation(OperationKind.NO_ACTION, bindings=bindings, environment=environment, targets=(target,))
        if len(sources) == 1 and sources[0].get('mode') == 'quantified_self_noop':
            source = sources[0]
            address = next(b.address for b in bindings if b.reference.container_id == target)
            request = PipetteMixRequest(step.step_id, ContainerHandle(target), address,
                source['qty']['value'] * {'uL': 1, 'mL': 1000, 'L': 1e6}[source['qty']['unit']],
                self.material['containers'][target]['volume_uL'], step.span, requirements)
            return MappedOperation(OperationKind.MIX, request, bindings, environment, (target,))
        aliquots, producer = [], None
        for source in sources:
            if source.get('mode') == 'quantified':
                transfer = source.get('transfer_delta', {})
                volume = transfer.get('moved_uL')
            elif source.get('op') == 'contents_state_transfer':
                content = self.material.get('contents_states', {}).get(source['source'], {})
                if (len(sources) != 1 or source.get('selected_slot') != '0' or not content.get('valid')
                        or content.get('program_kind') != 'centrifuge_program'
                        or content.get('slot_contract', {}).get('0') != 'supernatant'):
                    raise DriverValidationError('DRV_OT_SELECTION_UNSUPPORTED', 'Only centrifuge supernatant selection is supported')
                volume, producer = source.get('moved_uL'), content.get('step_id')
            else:
                raise DriverValidationError('DRV_OT_TRANSFER_UNSUPPORTED', 'Unsupported material transfer mode')
            if volume is None:
                raise DriverValidationError('DRV_OT_VOLUME_UNSUPPORTED', 'Transfer needs an explicit resolved liquid volume')
            aliquots.append(TransferAliquot(ResolvedContainerRef(source['source']), volume))
        request = TransferIntent(step.step_id, ResolvedContainerRef(target), tuple(aliquots), step.span,
            requirements=requirements)
        return MappedOperation(OperationKind.TRANSFER, request, bindings, environment,
            tuple(dict.fromkeys([target, *(a.source.container_id for a in aliquots)])), producer)
