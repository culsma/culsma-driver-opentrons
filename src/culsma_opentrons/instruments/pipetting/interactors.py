"""Prepare coupled transfers and resolve pipetting methods."""
from dataclasses import asdict, replace
from collections.abc import Mapping
from culsma_opentrons.instruments.pipetting.contracts import TransferConstraintMethodPort
from uuid import uuid4
from .policy import TipPolicy
from math import isfinite

from culsma_opentrons.models import LimitationStatus, MethodLimitation
from culsma_opentrons.models import DriverValidationError, PreparedMultichannelTransfer, PreparedMultichannelBatch, TransferCommand, TransferOperation, TransferFeedback
from culsma_opentrons.instruments.pipetting.translator import plan_strokes


class MultichannelTransferInteractor:
    def __init__(self, backend, bindings, normalizer):
        self.backend, self.bindings, self.normalizer = backend, bindings, normalizer
        self.preparations = {}

    def plan_mix(self, group_id, requests):
        from .translator import OpentronsTransferTranslator
        if not group_id or len({r.step_id for r in requests}) != len(requests):
            raise DriverValidationError("DRV_OT_MULTICHANNEL_COVERAGE", "Distinct mix members required")
        translator = OpentronsTransferTranslator(self.bindings)
        operations = [translator.prepare_transfer(request) for request in requests]
        if (len(operations) < 2 or any(not r.pipette_mix or r.target != requests[0].target
                or r.target_address != requests[0].target_address or r.requirements for r in requests)
                or any(len(op.commands) != 1 or op.policy.tip_policy is not TipPolicy.AUTO for op in operations)):
            raise DriverValidationError("DRV_OT_MIX_INVALID", "Incompatible continuous mix")
        operation = replace(operations[0], step_id=group_id, continuous_mix=True,
                            commands=tuple(op.commands[0] for op in operations))
        self.backend.module_access.validate(operation)
        return operation

    def plan(self, group_id, requests):
        from culsma_opentrons.instruments.pipetting.nozzles import coupled_stroke
        from culsma_opentrons.instruments.pipetting.translator import validate_endpoint
        self.backend.check_ready()
        width = len(requests)
        if (self.backend.pipette.channels != 8 or not group_id or not 1 <= width <= 8
                or len({r.step_id for r in requests}) != width):
            raise DriverValidationError("DRV_OT_MULTICHANNEL_COVERAGE", "Invalid nozzle wave membership")
        if not coupled_stroke(self.backend, requests):
            raise DriverValidationError("DRV_OT_MULTICHANNEL_ALIGNMENT", "Endpoints or volumes require separate strokes")
        for r in requests:
            if r.pipette_mix and len(r.aliquots) != 1:
                raise DriverValidationError("DRV_OT_MIX_VOLUME", "A mixing stroke needs one same-well aliquot")
            validate_endpoint(self.bindings, r.target, r.target_address)
            if not r.aliquots:
                raise DriverValidationError("DRV_OT_MULTICHANNEL_SOURCE", "Missing source aliquot")
            for a in r.aliquots:
                validate_endpoint(self.bindings, a.source, a.source_address)
                if (a.source == r.target) != r.pipette_mix:
                    raise DriverValidationError("DRV_OT_SELF_TRANSFER_UNSUPPORTED", "Same-well strokes require a mixing intent")
                if not isinstance(a.volume_uL, (int, float)) or isinstance(a.volume_uL, bool) or not isfinite(a.volume_uL) or a.volume_uL <= 0:
                    raise DriverValidationError("DRV_OT_VOLUME_RANGE", "Positive finite volume required")
        representative = requests[0 if width == 8 else -1]
        policy = self.bindings.config.transfer_policy
        pipette = self.backend.pipette
        policy.validate_disposal(pipette.channels, width)
        commands = []
        for i, aliquot in enumerate(representative.aliquots):
            strokes = plan_strokes(aliquot.volume_uL, pipette.min_volume, pipette.max_volume, policy.stroke_mode)
            aliquot_id = f"{group_id}/aliquot/{i}"
            for j, volume in enumerate(strokes):
                commands.append(TransferCommand(group_id, aliquot.source, representative.target,
                    aliquot.source_address, representative.target_address, volume, aliquot_id, f"{aliquot_id}/stroke/{j}"))
        if pipette.has_tip or self.backend.available_tips() < width * len(commands):
            raise DriverValidationError("DRV_OT_TIPS_INSUFFICIENT", "Insufficient fresh tips for this wave")
        policy, resolutions = TransferConstraintMethodInteractor(self.bindings).resolve(representative.requirements, commands)
        operation = TransferOperation(group_id, tuple(commands), policy, representative.span,
                                      constraint_resolution=resolutions, active_channels=width)
        self.backend.module_access.validate(operation)
        return operation

    def prepare(self, group_id, intents, requests):
        operation = self.plan(group_id, requests)
        return self.register_wave(group_id, intents, requests, operation)

    def register_wave(self, group_id, intents, requests, operation):
        prepared = PreparedMultichannelTransfer(str(uuid4()), group_id, tuple(intents), tuple(requests),
                                                operation, self.bindings.config.fingerprint())
        self.preparations[prepared.preparation_id] = prepared
        return prepared

    def describe(self, prepared):
        width = prepared.operation.active_channels
        continuous = prepared.operation.continuous_mix
        return {
            **prepared.operation.tip_plan(),
            **({"operation_kind": "pipette_mix", "material_net_transfer_uL": 0} if continuous else {}),
            "resource_requirements": {"tips": 1 if continuous else width * len(prepared.operation.commands)},
            "member_step_ids": [r.step_id for r in prepared.requests],
            "member_descriptions": [{"resource_requirements": {}, "channel": self.backend.pipette.channels - width + (0 if continuous else channel),
                                      "aliquots": [asdict(a) for a in r.aliquots],
                                      "source_address": asdict(r.aliquots[0].source_address),
                                      "target_address": asdict(r.target_address),
                                      "volume_uL": r.aliquots[0].volume_uL}
                                     for channel, r in enumerate(prepared.requests)],
            "wave_count": 1, "channels": width,
        }

    def execute(self, prepared):
        if not isinstance(prepared, PreparedMultichannelTransfer):
            raise DriverValidationError("DRV_OT_PREPARATION_INVALID", "Prepared group is required")
        issued = self.preparations.get(prepared.preparation_id)
        if issued is not prepared:
            raise DriverValidationError("DRV_OT_PREPARATION_INVALID", "Preparation is foreign, modified or consumed")
        del self.preparations[prepared.preparation_id]
        plan = self.plan_mix if prepared.operation.continuous_mix else self.plan
        if (prepared.configuration_revision != self.bindings.config.fingerprint()
                or plan(prepared.group_id, prepared.requests) != prepared.operation):
            raise DriverValidationError("DRV_OT_PREPARATION_STALE", "Group preparation changed")
        description = {**prepared.operation.tip_plan(), "active_channels": prepared.operation.active_channels,
                       "transfers": [asdict(c) for c in prepared.operation.commands],
             "constraint_resolution": [c.to_payload() for c in prepared.operation.constraint_resolution],
             "module_preconditions": self.backend.module_access.describe(prepared.operation)}
        receipt = self.backend.run_prepared(prepared.operation)
        feedback = self.normalizer.interpret(description, receipt.to_payload(), prepared.group_id, prepared.configuration_revision)
        return TransferFeedback(feedback.outcome, feedback.mode, feedback.step_id,
                                feedback.configuration_revision, feedback.consumed_resources,
                                {**feedback.payload, **self.describe(prepared),
                                 "evidence_scope": ("continuous_mix" if prepared.operation.continuous_mix else
                                                    "shared_eight_channel_wave" if len(prepared.requests) == 8 else "active_nozzle_wave"),
                                 "total_source_volume_uL": sum(c.volume_uL for c in prepared.operation.commands) * prepared.operation.active_channels})


class MultichannelBatchInteractor:
    """Declare physical order; semantic equivalence admission belongs to the host."""

    def __init__(self, columns):
        self.columns = columns
        self.preparations = {}
        self.next_wave = {}

    def prepare(self, group_id, intents, requests, *, previous_tips=None, preserve_order=False):
        backend = self.columns.backend
        backend.check_ready()
        from culsma_opentrons.instruments.pipetting.nozzles import ordered_members, coupled_stroke
        if not requests or not group_id or len({r.step_id for r in requests}) != len(requests):
            raise DriverValidationError("DRV_OT_MULTICHANNEL_COVERAGE", "Distinct group member IDs required")
        order = list(range(len(requests))) if preserve_order else ordered_members(backend, requests)
        offset = 0
        used = backend.tip_capacity() - backend.available_tips() if previous_tips is None else previous_tips
        waves = []
        try:
            while offset < len(order):
                wave_id = f"{group_id}/wave/{len(waves)}"
                width = min(8 - used % 8, len(order) - offset)
                while width:
                    indices = order[offset:offset + width]
                    members = tuple(requests[i] for i in indices)
                    if coupled_stroke(backend, members):
                        one_wave = offset == 0 and indices == list(range(len(requests)))
                        operation = self.columns.plan(group_id if one_wave else wave_id, members)
                        if all((used + j * width) % 8 + width <= 8 for j in range(len(operation.commands))):
                            break
                    width -= 1
                used += width * len(operation.commands)
                if used > backend.tip_capacity():
                    raise DriverValidationError("DRV_OT_TIPS_INSUFFICIENT", "Insufficient tips for the complete group")
                wave = self.columns.register_wave(operation.step_id, tuple(intents[i] for i in indices), members, operation)
                if one_wave:
                    return wave
                waves.append(wave)
                offset += width
        except BaseException:
            for wave in waves:
                self.columns.preparations.pop(wave.preparation_id, None)
            raise
        batch = PreparedMultichannelBatch(str(uuid4()), group_id, tuple(requests), tuple(waves),
                                         self.columns.bindings.config.fingerprint())
        self.preparations[batch.preparation_id] = batch
        self.next_wave[batch.preparation_id] = 0
        return batch

    def describe(self, batch):
        ordinal_by_id = {r.step_id: i for i, r in enumerate(batch.requests)}
        waves, members = [], {}
        for wave in batch.waves:
            description = self.columns.describe(wave)
            ids = description["member_step_ids"]
            waves.append({"step_id": wave.group_id, "member_step_ids": ids,
                          "semantic_ordinals": [ordinal_by_id[i] for i in ids],
                          "resource_requirements": description["resource_requirements"]})
            members.update(zip(ids, description["member_descriptions"]))
        return {"resource_requirements": {"tips": sum(w["resource_requirements"]["tips"] for w in waves)},
                "channels": 8, "wave_count": len(waves),
                "member_step_ids": [r.step_id for r in batch.requests],
                "member_descriptions": [members[r.step_id] for r in batch.requests],
                "waves": waves, "reordering_required": [i for w in waves for i in w["semantic_ordinals"]] != list(range(len(batch.requests)))}

    def execute_wave(self, batch, wave):
        if not isinstance(batch, PreparedMultichannelBatch) or self.preparations.get(batch.preparation_id) is not batch:
            raise DriverValidationError("DRV_OT_PREPARATION_INVALID", "Foreign or modified batch")
        index = self.next_wave.get(batch.preparation_id)
        if index is None or index >= len(batch.waves) or batch.waves[index] is not wave:
            raise DriverValidationError("DRV_OT_PREPARATION_INVALID", "Wave already consumed, blocked or out of order")
        # Any attempted wave blocks retries and later waves unless its receipt completes.
        self.next_wave[batch.preparation_id] = None
        if self.columns.bindings.config.fingerprint() != batch.configuration_revision:
            raise DriverValidationError("DRV_OT_PREPARATION_STALE", "Batch configuration changed")
        feedback = self.columns.execute(wave)
        if feedback.outcome == "completed" and index + 1 < len(batch.waves):
            self.next_wave[batch.preparation_id] = index + 1
        else:
            self.preparations.pop(batch.preparation_id)
            self.next_wave.pop(batch.preparation_id)
            for unexecuted in batch.waves[index + 1:]:
                self.columns.preparations.pop(unexecuted.preparation_id, None)
        return feedback


class TransferConstraintMethodInteractor:
    """Resolve qualitative requirements through injected device method implementations."""
    def __init__(self, bindings, methods: Mapping[str, TransferConstraintMethodPort] | None = None):
        self.bindings = bindings
        self.methods = dict(methods) if methods is not None else {
            name: factory(bindings) for name, factory in DEFAULT_METHODS.items()
        }
        if methods is None:
            from .simulation import SimulatedTransferMethod
            for name in SimulatedTransferMethod.parse_requirements(bindings.config.simulation_requirements):
                self.methods[name] = SimulatedTransferMethod(bindings, name)

    def implemented_requirements(self):
        return implemented_requirements(self.methods)

    def capabilities(self):
        return tuple(name for name in self.implemented_requirements() if self.methods[name].available())

    def limitations(self, supported):
        """Describe only unavailable methods and incomplete fallbacks, without applying a policy."""
        for name, method in self.methods.items():
            if name in supported:
                continue
            if getattr(method, 'limitation', None) and method.available():
                yield MethodLimitation(name, LimitationStatus(method.status), method.limitation)
            elif reason := getattr(method, 'unavailable_reason', None):
                yield MethodLimitation(name, LimitationStatus.UNAVAILABLE, reason)

    def require_available(self, requirements):
        for name in requirements:
            method = self.methods.get(name)
            if method is None or not method.available():
                raise DriverValidationError('DRV_OT_CONSTRAINT_METHOD', f'No configured method for {name}')

    def resolve(self, requirements, commands):
        requirements = tuple(dict.fromkeys(requirements))
        self.require_available(requirements)
        policy = self.bindings.config.transfer_policy
        resolutions = []
        for requirement in requirements:
            policy, resolution = self.methods[requirement].apply(policy, commands)
            if resolution.requirement != requirement:
                raise DriverValidationError('DRV_OT_CONSTRAINT_METHOD', 'Method resolution does not match requirement')
            resolutions.append(resolution)
        return policy, tuple(resolutions)


class LowCarryoverMethodInteractor:
    unavailable_reason = 'This method requires a single-channel pipette and a fresh tip for each aspiration.'

    def __init__(self, bindings):
        self.bindings = bindings

    def available(self):
        return self.bindings.backend.pipette.channels == 1 and self.bindings.config.transfer_policy.tip_policy in (TipPolicy.AUTO, TipPolicy.FRESH_PER_STROKE)

    def apply(self, policy, commands):
        from culsma_opentrons.models import AppliedTransferConstraint
        if not self.available() or policy.tip_policy not in (TipPolicy.AUTO, TipPolicy.FRESH_PER_STROKE):
            raise DriverValidationError('DRV_OT_CONSTRAINT_METHOD', 'Low carryover requires a fresh tip for every aspiration')
        policy = replace(policy, tip_policy=TipPolicy.FRESH_PER_STROKE)
        return policy, AppliedTransferConstraint('low_carryover', 'fresh-tip-per-stroke', '1', (('tip_policy', policy.tip_policy.value),))


class AsepticTransferMethodInteractor(LowCarryoverMethodInteractor):
    status = LimitationStatus.PARTIAL.value
    limitation = 'Fresh tips reduce carryover. Sterility is unverified.'

    def apply(self, policy, commands):
        policy, resolution = super().apply(policy, commands)
        return policy, replace(resolution, requirement='aseptic', status=self.status,
            limitation=self.limitation)


class FixedPositionSpreadFallbackInteractor:
    status = LimitationStatus.UNMET.value
    limitation = 'Liquid is dispensed at the configured location. No surface spreading is performed.'
    unavailable_reason = 'This configuration has no method for surface spreading.'

    def __init__(self, bindings):
        self.bindings = bindings

    def available(self):
        return self.bindings.backend.pipette.channels == 1

    def apply(self, policy, commands):
        from culsma_opentrons.models import AppliedTransferConstraint
        return policy, AppliedTransferConstraint(
            'spread', 'dispense-at-configured-location', '1', (),
            status=self.status, limitation=self.limitation,
        )


class PrecisionTransferMethodInteractor:
    @property
    def unavailable_reason(self):
        if self.bindings.backend.pipette.channels != 1:
            return 'The precision method requires a single-channel pipette.'
        return 'No precision method is configured for this pipette.'

    def __init__(self, bindings):
        self.bindings = bindings

    def available(self):
        method = self.bindings.config.transfer_policy.precision_method
        if self.bindings.backend.pipette.channels != 1 or method is None:
            return False
        self.validate_method(method)
        return True

    def validate_method(self, method):
        pipette = self.bindings.backend.pipette
        if (method.pipette != self.bindings.config.pipette
                or not pipette.min_volume <= method.minimum_volume_uL <= method.maximum_volume_uL <= pipette.max_volume):
            raise DriverValidationError('DRV_OT_CONSTRAINT_METHOD', 'Precision method does not match configured pipette and operating range')

    def apply(self, policy, commands):
        from dataclasses import replace
        from culsma_opentrons.models import AppliedTransferConstraint
        if not self.available():
            raise DriverValidationError('DRV_OT_CONSTRAINT_METHOD', 'Precision method is not configured')
        method = self.bindings.config.transfer_policy.precision_method
        if any(not method.minimum_volume_uL <= c.volume_uL <= method.maximum_volume_uL for c in commands):
            raise DriverValidationError('DRV_OT_CONSTRAINT_METHOD', 'Stroke is outside the configured precision method range')
        policy = replace(policy, aspirate_flow_rate_uL_s=method.aspirate_flow_rate_uL_s,
            dispense_flow_rate_uL_s=method.dispense_flow_rate_uL_s)
        return policy, AppliedTransferConstraint('high_precision', method.method_id, method.revision,
            tuple((k, getattr(method,k)) for k in ('pipette','minimum_volume_uL','maximum_volume_uL',
                'aspirate_flow_rate_uL_s','dispense_flow_rate_uL_s')))


DEFAULT_METHODS = {
    'low_carryover': LowCarryoverMethodInteractor,
    'high_precision': PrecisionTransferMethodInteractor,
    'aseptic': AsepticTransferMethodInteractor,
    'spread': FixedPositionSpreadFallbackInteractor,
}


def implemented_requirements(methods=DEFAULT_METHODS):
    """Exclude methods that can only report a partial or unmet requirement."""
    return tuple(name for name, method in methods.items() if getattr(method, "status", None) is None)
