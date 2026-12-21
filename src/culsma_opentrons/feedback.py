"""Translate Opentrons evidence at the language boundary."""
from culsma.driver.interface import DriverError, DriverResult, ExecutionStatus
from .models import ReceiptPhase, TransferOutcome


class OpentronsFeedback:
    @staticmethod
    def rejected(code, payload=None, *, phase="prepare") -> DriverResult:
        evidence = {"error_severity": "fatal", **(payload or {})}
        retry = evidence.get("retry_safe")
        return DriverResult.from_status(
            ExecutionStatus.REJECTED, code, evidence,
            error=DriverError(code, phase=phase, retryable=retry if type(retry) is bool else None),
        )

    @classmethod
    def outcome(cls, outcome, failure_code, payload) -> DriverResult:
        evidence = {**payload, "outcome": outcome.value if isinstance(outcome, TransferOutcome) else outcome}
        if outcome == TransferOutcome.COMPLETED:
            return DriverResult.from_status(ExecutionStatus.COMPLETED, "DRV_OT_SIMULATED", evidence)
        if outcome == TransferOutcome.REJECTED:
            return cls.rejected(failure_code, evidence, phase="execute")
        # A partial or unrecognized response cannot establish which effects occurred.
        return DriverResult.from_status(
            ExecutionStatus.UNKNOWN, failure_code, evidence,
            error=DriverError(failure_code, retryable=False),
        )

    @classmethod
    def receipt(cls, receipt, detail) -> DriverResult:
        payload = {**receipt.to_payload(), **detail}
        outcome = (TransferOutcome.COMPLETED if receipt.ok else
                   TransferOutcome.REJECTED if receipt.phase == ReceiptPhase.REJECTED else TransferOutcome.UNKNOWN)
        return cls.outcome(outcome, receipt.code, payload)
