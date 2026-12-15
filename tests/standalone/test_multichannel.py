"""Execute a CULS plate range through the standalone entry point and the real SDK."""
import json
import pytest

from culsma.driver.models import ProgramExecutionRequest
from culsma.frontend.resolver import resolve_files
from culsma.pipeline.compile import compile_ast
from culsma.pipeline.plan import lower_ir_to_plan
from culsma.runtime.material.args import arg_string
from culsma_opentrons.standalone import StandaloneProgramExecutor
from tests.test_multichannel import MultichannelFixture


@pytest.mark.parametrize(("area", "liquid", "widths"), [
    ("C1:E1", "stock:20uL", [3, 1]),
    ("C1:E1", "series(stock,[20uL,0uL,20uL])", [1, 1, 1]),
    ("A1:H2", "stock:10uL", [8, 8, 1]),
])
def test_cli_columns_then_scalar(tmp_path, area, liquid, widths):
    source = tmp_path / "input.culs"
    source.write_text('let stock=tube(capacity=2000uL,load=[content(kind=formulation,type=buffer,code="PBS"):200uL]);'
                      'let assay=plate(label="Assay",format="96well",capacity=200uL);'
                      f'assay[{area}] << [{liquid}]; assay[F1] << [stock:10uL];')
    compiled = compile_ast(resolve_files([source]).prepared_program)
    plan = lower_ir_to_plan(compiled.ir, analysis=compiled.analysis)
    raw = MultichannelFixture().raw()
    raw["bindings"] = {
        step.step_id: ({"labware":"target", "well":arg_string(step.args["carrier_position"])}
                       if arg_string(step.args.get("kind")) == "well" else {"labware":"source", "well":"A1"})
        for protocol in plan.plans for step in protocol.steps if step.op == "AllocContainer"
    }
    config = tmp_path / "deck.json"
    config.write_text(json.dumps(raw))
    result = StandaloneProgramExecutor().execute(ProgramExecutionRequest((source,), "opentrons-simulator", config, tmp_path/"run"))
    assert result["summary"]["runtime_ok"], result["run"]["state"]["history"][-2:]
    receipts = json.loads((tmp_path/"run/opentrons/evidence.json").read_text())["receipts"]
    assert [r["instrument"]["active_channels"] for r in receipts if "instrument" in r] == widths
