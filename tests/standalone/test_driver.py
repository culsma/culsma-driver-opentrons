from dataclasses import replace
import pytest
from culsma_opentrons.standalone.mapping import ProgramOperationMapper
from culsma_opentrons.config import DeckConfiguration
from culsma_opentrons.models import DriverValidationError
from culsma_opentrons.plugin import SimulatorSessionFactory
from culsma_opentrons.standalone.driver import StandaloneDriver
from .conftest import workstation
from .test_mapping import snapshots


@pytest.fixture
def driver(snapshots, tmp_path):
    prepared, _ = snapshots['entry.s2']
    config = DeckConfiguration.from_dict(workstation())
    session = SimulatorSessionFactory().create(config, tmp_path)
    try:
        yield StandaloneDriver(config, session), prepared
    finally:
        session.close()


def test_driver_check_validate_and_execution_are_separate(driver, monkeypatch):
    from culsma.runtime.material.compute import MaterialCompute

    def unexpected_evaluation(*args, **kwargs):
        pytest.fail("A mapped single operation must reuse the language proposal")

    monkeypatch.setattr(MaterialCompute, 'apply_step', unexpected_evaluation)
    instance, prepared = driver
    mapped = ProgramOperationMapper(instance.config, prepared).map()
    assert instance.validate(prepared, mapped, instance.positions) == 1
    assert instance.check_prepared(prepared).ok
    assert not instance.session.backend.receipts
    result = instance.execute_prepared(prepared)
    assert result.ok and result.payload['operation_kind'] == 'pipette_mix'
    assert not instance.execute_prepared(prepared).ok
    with pytest.raises(DriverValidationError, match='accessible'):
        instance.validate(prepared, mapped, {**instance.positions, 'sample': 'module:rotor'})
    assert not instance.check_prepared(replace(prepared, driver_step=replace(prepared.driver_step, op='image'))).ok


def test_pipette_commands_validate_actual_strokes_without_effects(driver):
    from culsma_opentrons.operations import TransferIntent, TransferAliquot
    instance, prepared = driver
    mixing = ProgramOperationMapper(instance.config, prepared).map()
    commands = instance.pipette_commands(mixing)
    assert len(commands) == 1 and commands[0].volume_uL == 80
    assert commands[0].source == commands[0].target
    identities = [b.reference for b in mixing.bindings]
    source, target = identities
    transfer = replace(mixing, kind='transfer', request=TransferIntent('large', target,
        (TransferAliquot(source, 1500),)), targets=(source.container_id, target.container_id))
    instance.config = replace(instance.config, transfer_policy=replace(instance.config.transfer_policy, stroke_mode='balanced_split'))
    commands = instance.pipette_commands(transfer)
    assert [c.volume_uL for c in commands] == [750, 750]
    assert commands[0].source.id == source.container_id and commands[0].target.id == target.container_id
    assert commands[0].stroke_id != commands[1].stroke_id
    assert not instance.session.backend.receipts
    with pytest.raises(DriverValidationError):
        instance.pipette_commands(replace(mixing, kind='hold'))


def test_projected_routes_do_not_move_sdk_labware(driver):
    instance, prepared = driver
    assert instance.projected_positions('entry.s3')['sample'] == 'C1'
    assert instance.positions['sample'] == 'D1'
    assert instance.session.motion.positions()['sample'] == 'D1'
    assert instance.execute_routes('entry.s3') is None
    assert instance.session.motion.positions()['sample'] == 'C1'
    assert instance.receipts[0]['operation_kind'] == 'labware_move'


def test_direct_operation_receipt_and_private_projection(driver):
    instance, prepared = driver
    operation = ProgramOperationMapper(instance.config, prepared).map()
    result = instance.execute_operation(prepared.driver_step, operation)
    assert result.ok and result.payload['mixed_volume_uL'] == 80
    assert prepared.before_material_state['containers'][operation.targets[0]]['volume_uL'] == 100
    # A dry run updates only the projected driver state, without further SDK effects.
    preview = StandaloneDriver(instance.config, instance.session, preflight=True)
    before = len(instance.session.backend.receipts)
    assert preview.check_prepared(prepared).ok and preview.execute_prepared(prepared).ok
    assert preview.tips_required == 1 and len(instance.session.backend.receipts) == before


def test_preview_does_not_replace_live_evidence(driver):
    from copy import deepcopy
    from culsma.driver.interface import ExecutionStatus

    instance, prepared = driver
    assert not hasattr(instance, "state")
    before = deepcopy(instance.execution_evidence())
    preview = StandaloneDriver(instance.config, instance.session, preflight=True)
    assert preview.driver_capabilities.projection_only and not instance.driver_capabilities.projection_only
    assert preview.check_prepared(prepared).ok
    assert preview.execute_prepared(prepared).status is ExecutionStatus.PROJECTED
    assert instance.execution_evidence() == before


@pytest.mark.parametrize('bad_identity', [True, False])
def test_interrupted_wave_keeps_confirmed_prefix(driver, bad_identity, monkeypatch):
    from types import SimpleNamespace
    from culsma.driver.interface import ExecutionStatus

    instance, _ = driver
    ids = ('a', 'b', 'c')
    waves = tuple(SimpleNamespace(group_id='wave-' + i, requests=[SimpleNamespace(step_id=i)]) for i in ids)
    calls = []

    def execute(prepared, wave):
        calls.append(wave.group_id)
        member = wave.requests[0].step_id
        if member == 'b':
            if not bad_identity:
                raise RuntimeError('lost feedback')
            member = 'c'
        return SimpleNamespace(step_id=wave.group_id, outcome='completed', payload={'member_step_ids': [member]})

    monkeypatch.setattr(instance.session, 'execute_group_wave', execute)
    group = instance.execute_waves(SimpleNamespace(waves=waves), ids)
    assert calls == ['wave-a', 'wave-b']
    assert [r.status for r in group.results] == [
        ExecutionStatus.COMPLETED, ExecutionStatus.UNKNOWN, ExecutionStatus.REJECTED]
    assert group.results[1].error.retryable is False
    assert group.results[2].code == 'DRV_OT_NOT_STARTED'
    assert [r["outcome"] for r in instance.receipts] == ["completed", "unknown"]
    if bad_identity:
        assert group.results[1].error.code == "DRV_OT_WAVE_MISMATCH"
        assert instance.receipts[1]["reported_receipt"]["member_step_ids"] == ["c"]


def test_live_methods_drive_session_and_standalone_checks(driver, monkeypatch):
    from culsma.domains.constraints import ConstraintRequirement
    from culsma_opentrons.standalone import mapping
    from unittest.mock import Mock

    instance, prepared = driver
    session = instance.session
    methods = session.transfers.constraints
    assert instance.mixer.constraints is methods
    step = replace(prepared.driver_step, gate={'constraint': {
        'requirements': [ConstraintRequirement.LOW_CARRYOVER]}})
    proposal = replace(prepared, driver_step=step)
    read = Mock(wraps=mapping.read_requirements)
    monkeypatch.setattr(mapping, 'read_requirements', read)
    assert 'low_carryover' in session.describe_session().transfer_requirements
    assert instance.check_prepared(proposal).ok
    read.assert_called_once_with(step)
    monkeypatch.delitem(methods.methods, 'low_carryover')
    assert 'low_carryover' not in session.describe_session().transfer_requirements
    assert instance.check_prepared(proposal).code == 'DRV_OT_REQUIREMENT_UNSUPPORTED'
    assert instance.execute_prepared(proposal).code == 'DRV_OT_PREPARATION'
    assert not session.backend.receipts


def test_standalone_checks_actual_method_outcome(driver, monkeypatch):
    instance, prepared = driver
    method = instance.session.transfers.constraints.methods['low_carryover']
    apply = method.apply

    def partial_resolution(policy, commands):
        policy, result = apply(policy, commands)
        return policy, replace(result, status='partial')

    monkeypatch.setattr(method, 'apply', partial_resolution)
    step = replace(prepared.driver_step, gate={'constraint': {'requirements': ['low_carryover']}})
    check = instance.check_prepared(replace(prepared, driver_step=step))
    assert check.code == 'DRV_OT_REQUIREMENT_UNSUPPORTED'
    assert not instance.session.backend.receipts
