"""Interpret vendor evidence without language commits, persistence or OS imports."""

from copy import deepcopy
from .models import ActionStatus, ReceiptPhase, TransferFeedback, TransferOutcome
from .instruments.pipetting.policy import TipDisposal, TransferAction, stroke_actions


class OpentronsReceiptNormalizer:

    def interpret(self, description, payload, step_id, configuration_revision):
        raw = deepcopy(payload) if isinstance(payload, dict) else {}
        transfers = description["transfers"]
        observations = raw.get("action_results", [])
        if not isinstance(observations, list) or not all(
            isinstance(a, dict) for a in observations
        ):
            observations = []
        identity_matches = (
            raw.get("schema") == "opentrons_transfer_receipt_v1"
            and raw.get("mode") == "simulation"
            and raw.get("step_id") == step_id
            and raw.get("config_sha256") == configuration_revision
        )
        disposal = TipDisposal.parse(description.get("tip_disposal", TipDisposal.DISCARD))
        expected = [
            (c["stroke_id"], action, f'{c["stroke_id"]}/{action}')
            for i, c in enumerate(transfers)
            for action in stroke_actions(i, len(transfers), description.get("continuous_mix", False),
                                         disposal)
        ]
        actual = [
            (a.get("stroke_id"), a.get("action"), a.get("action_id"))
            for a in observations
        ]
        module_expected = description.get("module_preconditions", [])
        module_actual = raw.get("module_action_results", [])
        module_matches = (isinstance(module_actual, list)
            and all(isinstance(item, dict) for item in module_actual)
            and [{"module_id": item.get("module_id"), "action": item.get("action")} for item in module_actual] == module_expected
            and all(item.get("status") == ActionStatus.RETURNED for item in module_actual))
        expected_methods = description.get('constraint_resolution', [])
        method_matches = raw.get('constraint_resolution', []) == expected_methods
        for method in expected_methods:
            if method['requirement'] == 'high_precision':
                parameters = dict(method['parameters'])
                method_matches = method_matches and all(raw.get('instrument', {}).get(key) == parameters[key]
                    for key in ('aspirate_flow_rate_uL_s','dispense_flow_rate_uL_s'))
        picked = self.channel_count(raw) * sum(
            a.get("action") == TransferAction.PICK_UP_TIP and a.get("status") == ActionStatus.RETURNED for a in observations)
        returned = self.channel_count(raw) * sum(
            a.get("action") == TransferAction.RETURN_TIP and a.get("status") == ActionStatus.RETURNED for a in observations)
        origins = raw.get("consumable_positions", {})
        positions = origins.get("tips", []) if isinstance(origins, dict) else []
        valid_positions = (isinstance(positions, list) and all(type(p) is str and p for p in positions)
                           and len(positions) == len(set(positions)) == picked and origins == {"tips": positions})
        if (not identity_matches or actual != expected or raw.get("transfers") != transfers
                or ("active_channels" in description and self.channel_count(raw) != description["active_channels"])):
            valid_positions = False
        if not valid_positions:
            raw.pop("consumable_positions", None)
        returns = raw.pop("returned_tip_positions", None)
        returning = disposal is TipDisposal.RETURN_TO_ORIGIN
        completed_actions = 0
        for observation in observations:
            if observation.get("status") != ActionStatus.RETURNED:
                break
            completed_actions += 1
        ordered = all(a.get("status") != ActionStatus.RETURNED for a in observations[completed_actions:])
        if (returning and returned and valid_positions and ordered
                and returned <= picked and returns == {"tips": positions[:returned]}):
            raw["returned_tip_positions"] = returns
        complete = (
            (not returning or (picked == returned and "returned_tip_positions" in raw)) and
            method_matches and
            module_matches and
            ("active_channels" not in description or self.channel_count(raw) == description["active_channels"]) and
            identity_matches
            and bool(expected)
            and raw.get("phase") == ReceiptPhase.SIMULATED
            and raw.get("operation_ok") is True
            and raw.get("transfers") == transfers
            and actual == expected
            and all(a.get("status") == ActionStatus.RETURNED for a in observations)
        )
        rejected = (
            identity_matches
            and raw.get("phase") == ReceiptPhase.REJECTED
            and raw.get("operation_ok") is False
            and raw.get("action_results") == []
            and module_actual == []
        )
        outcome = (TransferOutcome.COMPLETED if complete else
                   TransferOutcome.REJECTED if rejected else TransferOutcome.UNKNOWN)
        return TransferFeedback(
            outcome,
            raw.get("mode", "unknown"),
            raw.get("step_id", ""),
            raw.get("config_sha256", ""),
            {"tips": picked},
            raw,
        )

    def channel_count(self, payload):
        instrument = payload.get("instrument", {})
        channels = instrument.get("active_channels", instrument.get("channels", 1))
        capacity = instrument.get("channels", 1)
        return channels if type(capacity) is int and type(channels) is int and 1 <= channels <= capacity <= 8 else 0
