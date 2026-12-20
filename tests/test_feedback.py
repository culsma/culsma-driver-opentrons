import pytest
from culsma.driver.interface import ExecutionStatus
from culsma_opentrons.feedback import OpentronsFeedback


@pytest.mark.parametrize("outcome,status", [
    ("completed", ExecutionStatus.COMPLETED), ("rejected", ExecutionStatus.REJECTED),
    ("unknown", ExecutionStatus.UNKNOWN), ("unexpected", ExecutionStatus.UNKNOWN),
])
def test_opentrons_outcome_uses_semantic_result(outcome, status):
    result = OpentronsFeedback.outcome(outcome, "OT_ERROR", {"evidence": 1})
    assert result.status is status and result.payload["evidence"] == 1
    if not result.ok:
        assert result.error.code == "OT_ERROR" and result.error.phase == "execute"
