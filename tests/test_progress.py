from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from culsma_opentrons.progress import OpentronsRunProgress, observed_operation
from culsma_opentrons.plugin import SimulatorSessionFactory
from culsma_opentrons.models import SimulatorBinding, WellAddress
from culsma_opentrons.operations import TransferIntent, TransferAliquot, ResolvedContainerRef


def test_observation_is_optional_isolated_and_never_replays():
    progress = OpentronsRunProgress()
    prepared = SimpleNamespace(request=SimpleNamespace(step_id='transfer'))
    result = SimpleNamespace(outcome='completed')
    calls, events = [], []
    def operation():
        calls.append('execute')
        return result
    assert progress.execute(prepared, 'transfer', operation) is result
    with progress.observe(events.append):
        assert progress.execute(prepared, 'transfer', operation) is result
    assert calls == ['execute', 'execute']
    assert [e['completed_count'] for e in events] == [0, 1]
    assert events[0]['current_steps'][0]['step_id'] == 'transfer'
    assert events[-1]['current_steps'] == []
    assert progress.observer.get() is None and progress.current.get() is None
    def broken_callback(event):
        raise RuntimeError('UI unavailable')
    with progress.observe(broken_callback):
        assert progress.execute(prepared, 'transfer', operation) is result
    assert len(calls) == 3


@pytest.mark.parametrize('outcome', ['unknown', 'rejected'])
def test_unsuccessful_receipts_do_not_advance(outcome):
    progress, events = OpentronsRunProgress(), []
    with progress.observe(events.append):
        progress.execute(SimpleNamespace(step_id='s'), 'thermal_hold', lambda: SimpleNamespace(outcome=outcome))
    assert events[-1]['state'] == 'attention'
    assert events[-1]['completed_count'] == 0


def test_sdk_exception_retains_action_and_restores_observer():
    progress, events = OpentronsRunProgress(), []
    def fail():
        raise ValueError('aspiration failed')
    with progress.observe(events.append), pytest.raises(ValueError, match='aspiration failed'):
        progress.execute(SimpleNamespace(step_id='s'), 'transfer',
                         lambda: progress.execute_action('aspirate', fail))
    assert events[-1]['state'] == 'interrupted'
    assert events[-1]['action'] == 'aspirate' and events[-1]['action_state'] == 'error'
    assert events[-1]['completed_count'] == 0
    assert progress.current.get() is None and progress.observer.get() is None


def test_wave_decorator_uses_selected_wave_identity():
    class Session:
        progress = OpentronsRunProgress()
        @observed_operation('transfer', prepared_index=1)
        def execute_wave(self, batch, wave):
            return SimpleNamespace(outcome='completed')
    session, events = Session(), []
    with session.progress.observe(events.append):
        session.execute_wave(SimpleNamespace(group_id='batch'), wave=SimpleNamespace(group_id='batch/wave/2'))
    assert events[0]['current_steps'][0]['step_id'] == 'batch/wave/2'


def test_official_session_transfer_emits_actual_sdk_actions(config, tmp_path):
    session = SimulatorSessionFactory().create(config, tmp_path)
    source, target = ResolvedContainerRef('s'), ResolvedContainerRef('d')
    bindings = (SimulatorBinding(source, WellAddress('tubes', 'A1')),
                SimulatorBinding(target, WellAddress('tubes', 'A2')))
    intent = TransferIntent('transfer', target, (TransferAliquot(source, 50),))
    events = []
    try:
        with session.observe_progress(events.append):
            prepared = session.prepare_transfer(intent, bindings)
            assert events == []
            receipt = session.execute_transfer(prepared)
        assert receipt.outcome == 'completed'
        assert [(e['action'], e['action_state']) for e in events[1:-1]] == [
            (action, state) for action in ('pick_up_tip', 'aspirate', 'dispense', 'drop_tip')
            for state in ('start', 'complete')]
        assert all(e['completed_count'] == 0 for e in events[:-1])
        assert events[-1]['completed_count'] == 1
    finally:
        session.close()


def test_cli_executor_shares_session_progress_without_os(config, tmp_path):
    import json
    from culsma.driver.models import ProgramExecutionRequest
    from culsma_opentrons.standalone import StandaloneProgramExecutor
    program = tmp_path / 'input.culs'
    program.write_text('let s=tube(capacity=2mL,load=[content(kind=formulation,type=buffer,code="PBS"):100uL]);\n'
                       'let d=tube(capacity=2mL);\nd << [s:50uL];\n')
    deck = tmp_path / 'deck.json'
    deck.write_text(json.dumps(config.snapshot()))
    events = []
    with ExitStack() as scopes:
        class ObservedSessions(SimulatorSessionFactory):
            def create(self, *args, **kwargs):
                session = super().create(*args, **kwargs)
                scopes.enter_context(session.observe_progress(events.append))
                return session
        result = StandaloneProgramExecutor(ObservedSessions()).execute(
            ProgramExecutionRequest((program,), 'opentrons-simulator', deck, tmp_path / 'run'))
    assert result['summary']['runtime_ok']
    assert len([e for e in events if e['completed_count'] == 1]) == 1
    assert events[-1]['last_completed_step']['step_id'] == 'entry.s2'
