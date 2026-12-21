"""Explicit, validated transfer execution strategy."""
from dataclasses import asdict, dataclass
from enum import StrEnum
import math
from numbers import Real


class PolicyValue(StrEnum):
    @classmethod
    def parse(cls, value, message=None):
        if isinstance(value, cls):
            return value
        if type(value) is str:
            try:
                return cls(value)
            except ValueError:
                pass
        raise ValueError(message or f"Expected {cls.__name__}")


class TipPolicy(PolicyValue):
    AUTO = "auto"
    FRESH_PER_STROKE = "fresh_per_stroke"


class TipDisposal(PolicyValue):
    DISCARD = "discard"
    RETURN_TO_ORIGIN = "return_to_origin"


class StrokeMode(PolicyValue):
    SINGLE = "single"
    BALANCED_SPLIT = "balanced_split"


class TransferAction(StrEnum):
    PICK_UP_TIP = "pick_up_tip"
    ASPIRATE = "aspirate"
    DISPENSE = "dispense"
    DROP_TIP = "drop_tip"
    RETURN_TIP = "return_tip"


@dataclass(frozen=True)
class PrecisionMethod:
    method_id: str
    revision: str
    pipette: str
    minimum_volume_uL: float
    maximum_volume_uL: float
    aspirate_flow_rate_uL_s: float
    dispense_flow_rate_uL_s: float

    @classmethod
    def from_dict(cls, raw):
        if not isinstance(raw, dict) or set(raw) != set(cls.__dataclass_fields__):
            raise ValueError("precision_method requires identity, pipette, volume bounds and flow rates")
        if any(not isinstance(raw[k], str) or not raw[k].strip() for k in ('method_id','revision','pipette')):
            raise ValueError("Precision method identity, revision and pipette must be nonempty")
        for key in ('minimum_volume_uL','maximum_volume_uL','aspirate_flow_rate_uL_s','dispense_flow_rate_uL_s'):
            value = raw[key]
            if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value) or value <= 0:
                raise ValueError("Precision method numeric parameters must be finite and positive")
        if raw['minimum_volume_uL'] > raw['maximum_volume_uL']:
            raise ValueError("Precision method volume bounds are reversed")
        return cls(**raw)


@dataclass(frozen=True)
class TransferPolicy:
    tip_policy: TipPolicy = TipPolicy.AUTO
    stroke_mode: StrokeMode = StrokeMode.SINGLE
    aspirate_flow_rate_uL_s: float | None = None
    dispense_flow_rate_uL_s: float | None = None

    precision_method: PrecisionMethod | None = None
    tip_disposal: TipDisposal = TipDisposal.DISCARD

    def __post_init__(self):
        object.__setattr__(self, "tip_policy", TipPolicy.parse(self.tip_policy, "Unknown tip policy"))
        object.__setattr__(self, "tip_disposal", TipDisposal.parse(self.tip_disposal, "Unknown tip disposal"))
        object.__setattr__(self, "stroke_mode", StrokeMode.parse(
            self.stroke_mode, "stroke_mode must be single or balanced_split"))

    def to_record(self):
        return {**asdict(self), "tip_policy": self.tip_policy.value,
                "stroke_mode": self.stroke_mode.value, "tip_disposal": self.tip_disposal.value}

    def validate_disposal(self, channels, active_channels):
        # The official engine rejects rack returns with a partial nozzle layout.
        if self.tip_disposal is TipDisposal.RETURN_TO_ORIGIN and active_channels != channels:
            from culsma_opentrons.models import DriverValidationError
            raise DriverValidationError("DRV_OT_PARTIAL_TIP_RETURN", "Rack return requires a full nozzle layout")

    @classmethod
    def from_dict(cls, raw):
        if not isinstance(raw, dict) or set(raw) - cls.__dataclass_fields__.keys():
            raise ValueError("Unknown transfer_policy fields")
        for key in ("aspirate_flow_rate_uL_s", "dispense_flow_rate_uL_s"):
            if key in raw and raw[key] is not None:
                value = raw[key]
                if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value) or value <= 0:
                    raise ValueError(f"{key} must be a positive finite number")
        value = dict(raw)
        if value.get('precision_method') is not None:
            value['precision_method'] = PrecisionMethod.from_dict(value['precision_method'])
        return cls(**value)


def stroke_actions(index: int, count: int, continuous_mix: bool, disposal: TipDisposal) -> tuple[TransferAction, ...]:
    """One action sequence for the SDK and the receipt verifier."""
    disposal = TipDisposal.parse(disposal)
    if type(continuous_mix) is not bool:
        raise ValueError("continuous_mix must be a boolean")
    actions = [] if continuous_mix and index else [TransferAction.PICK_UP_TIP]
    actions.extend((TransferAction.ASPIRATE, TransferAction.DISPENSE))
    if not continuous_mix or index == count - 1:
        actions.append(TransferAction.RETURN_TIP if disposal is TipDisposal.RETURN_TO_ORIGIN else TransferAction.DROP_TIP)
    return tuple(actions)
