"""The optional OS integration must not become a dependency of standalone use."""
import subprocess
import sys


def test_standalone_imports_without_os_or_its_integration():
    code = '''
import importlib.abc
import sys
class NoHost(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'culsma_os' or fullname.startswith(('culsma_os.', 'culsma_opentrons.integrations.')):
            raise AssertionError('Standalone imported host integration: ' + fullname)
sys.meta_path.insert(0, NoHost())
from culsma_opentrons.plugin import OpentronsSimulatorFactory
from culsma_opentrons.standalone import StandaloneProgramExecutorFactory
assert callable(OpentronsSimulatorFactory().open)
assert callable(StandaloneProgramExecutorFactory().build().execute)
'''
    result = subprocess.run([sys.executable, '-c', code], text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
