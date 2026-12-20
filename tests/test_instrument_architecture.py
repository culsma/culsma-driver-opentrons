"""Instrument ownership and compatibility of the pre-migration public imports."""
import ast
import importlib
import importlib.util
import json
from pathlib import Path

import pytest
import culsma_opentrons

ROOT = Path(culsma_opentrons.__file__).parent
COMPATIBILITY = json.loads((Path(__file__).parent / 'fixtures/instrument_imports.json').read_text())


@pytest.mark.parametrize('old, exports', COMPATIBILITY.items())
def test_legacy_exports_are_the_canonical_objects(old, exports):
    legacy = importlib.import_module(old)
    for name, owner in exports.items():
        assert getattr(legacy, name) is getattr(importlib.import_module(owner), name), (old, name)


@pytest.mark.parametrize('old', COMPATIBILITY)
def test_compatibility_modules_have_no_behavior(old):
    path = Path(importlib.util.find_spec(old).origin)
    nodes = ast.parse(path.read_text()).body
    assert all(isinstance(n, (ast.ImportFrom, ast.Expr, ast.Assign)) for n in nodes)
    for node in nodes:
        if isinstance(node, ast.Assign):
            assert [n.id for n in node.targets] == ['__all__']
        elif isinstance(node, ast.Expr):
            assert isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)


def test_implementation_never_imports_compatibility_or_host_layers():
    for path in ROOT.rglob('*.py'):
        relative = path.relative_to(ROOT).with_suffix('').parts
        module = '.'.join(('culsma_opentrons', *relative))
        if module.endswith('.__init__'):
            module = module.removesuffix('.__init__')
        if module in COMPATIBILITY:
            continue
        package = module if path.name == '__init__.py' else module.rsplit('.', 1)[0]
        for node in ast.walk(ast.parse(path.read_text())):
            imports = []
            if isinstance(node, ast.ImportFrom):
                imports = [importlib.util.resolve_name('.' * node.level + (node.module or ''), package)
                           if node.level else node.module or '']
            elif isinstance(node, ast.Import):
                imports = [a.name for a in node.names]
            for name in imports:
                assert not name.startswith("culsma.driver.framework"), (path, name)
                assert name not in COMPATIBILITY, (path, name)
                if 'integrations' not in relative:
                    assert not name.startswith(('culsma_os', 'culsma_opentrons.integrations')), (path, name)
                if path.name != 'backend.py':
                    assert name != 'opentrons' and not name.startswith('opentrons.'), (path, name)


def test_device_modules_have_their_own_implementations():
    owners = {
        'pipetting.transfer': 'OpentronsTransferDriver',
        'pipetting.mixing': 'PipetteMixInteractor',
        'centrifuge.interactors': 'CentrifugeInteractor',
        'plate_transport.interactors': 'LabwareMotionInteractor',
        'magnet.interactors': 'MagneticSeparationInteractor',
        'heater_shaker.interactors': 'OrbitalShakeInteractor',
        'heater_shaker.incubation': 'HeaterShakerHoldInteractor',
        'incubator.environment': 'ReferenceEnvironmentInteractor',
        'temperature.interactors': 'TemperatureHoldInteractor',
        'thermocycler.interactors': 'ThermocyclerHoldInteractor',
    }
    for name, symbol in owners.items():
        owner = 'culsma_opentrons.instruments.' + name
        assert getattr(importlib.import_module(owner), symbol).__module__ == owner
