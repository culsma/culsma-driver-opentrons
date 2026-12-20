"""The optional OS integration must not become a dependency of standalone use."""
from pathlib import Path
import subprocess
import sys


def test_standalone_runs_without_host_or_language_framework(tmp_path):
    code = '''
import importlib.abc
import sys
class NoHost(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith(('culsma_os', 'culsma_opentrons.integrations', 'culsma.driver.framework', 'culsma.driver.stub')):
            raise AssertionError('Unexpected standalone dependency: ' + fullname)
sys.meta_path.insert(0, NoHost())
from culsma_opentrons.plugin import OpentronsSimulatorFactory
from culsma_opentrons.standalone import StandaloneProgramExecutorFactory
assert callable(OpentronsSimulatorFactory().open)
from pathlib import Path
from culsma.driver.interface import ProgramExecutionRequest
examples, artifacts = map(Path, sys.argv[1:])
request = ProgramExecutionRequest((examples / 'transfer.culs',), 'opentrons-simulator',
                                  examples / 'deck.json', artifacts)
report = StandaloneProgramExecutorFactory().build().execute(request)
assert report['summary']['device_preflight_ok'] and report['summary']['runtime_ok'], report['summary']
'''
    examples = Path(__file__).resolve().parents[1] / 'examples'
    result = subprocess.run([sys.executable, '-c', code, str(examples), str(tmp_path)],
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
