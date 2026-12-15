"""Optional execution observations shared by hosted and standalone sessions.

One session call is one device sequence step. SDK action observations refine
that step; they never manufacture physical measurements or completed receipts.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from inspect import signature
import logging


class OpentronsRunProgress:
    def __init__(self):
        self.observer = ContextVar('opentrons_progress_observer', default=None)
        self.current = ContextVar('opentrons_progress_current', default=None)

    @contextmanager
    def observe(self, callback):
        token = self.observer.set(callback)
        try:
            yield
        finally:
            self.observer.reset(token)

    def publish(self, observation):
        callback = self.observer.get()
        if callback is not None:
            try:
                callback(observation)
            except Exception:
                logging.getLogger(__name__).exception('Could not publish execution progress')

    @staticmethod
    def step_identity(prepared):
        owner = getattr(prepared, 'intent', None) or getattr(prepared, 'request', None) or prepared
        return getattr(owner, 'step_id', None) or getattr(prepared, 'group_id', None)

    def execute(self, prepared, kind, operation):
        if self.observer.get() is None:
            return operation()
        identity = self.step_identity(prepared)
        if identity is None:
            return operation()
        from culsma_opentrons.instruments.magnet.models import MagneticReleaseIntent
        if isinstance(getattr(prepared, 'intent', None), MagneticReleaseIntent):
            kind = 'magnetic_release'
        step = {'step_id': identity, 'ordinal': 1, 'kind': kind}
        value = {'source': 'opentrons_simulator', 'state': 'observed', 'step_count': 1,
                 'completed_count': 0, 'current_steps': [step], 'last_completed_step': None}
        token = self.current.set(value)
        self.publish(dict(value))
        try:
            result = operation()
            outcome = getattr(result, 'outcome', None)
            succeeded = outcome == 'completed' or (outcome is None and getattr(result, 'ok', False) is True)
            value.update(state='observed' if succeeded else 'attention',
                         completed_count=int(succeeded), current_steps=[] if succeeded else [step],
                         last_completed_step=step if succeeded else None)
            self.publish(dict(value))
            return result
        except BaseException:
            value.update(state='interrupted')
            self.publish(dict(value))
            raise
        finally:
            self.current.reset(token)

    def execute_action(self, name, function, *args):
        value = self.current.get()
        if value is not None:
            value.update(action=name, action_state='start')
            self.publish(dict(value))
        try:
            result = function(*args)
        except BaseException:
            if value is not None:
                value.update(action_state='error', state='attention')
                self.publish(dict(value))
            raise
        if value is not None:
            value.update(action_state='complete')
            self.publish(dict(value))
        return result


def observed_operation(kind, *, session_owner=False, prepared_index=0):
    """Keep telemetry around the existing execution method, never its preparation."""
    def decorate(method):
        prepared_name = tuple(signature(method).parameters)[prepared_index + 1]
        @wraps(method)
        def execute_with_progress(owner, *args, **kwargs):
            session = owner.session if session_owner else owner
            prepared = args[prepared_index] if len(args) > prepared_index else kwargs.get(prepared_name)
            return session.progress.execute(prepared, kind, lambda: method(owner, *args, **kwargs))
        return execute_with_progress
    return decorate
