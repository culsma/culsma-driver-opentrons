"""Read operator-update choices without constructing a simulator session."""
import json
from types import SimpleNamespace
from culsma_opentrons.config import DeckConfiguration
from culsma_opentrons.instruments.plate_transport.interactors import MotionConfigurationInteractor


class OpentronsWorkspaceStateReader:
    def execute(self, path):
        config = DeckConfiguration.from_dict(json.loads(path.read_text(encoding='utf-8')))
        return SimpleNamespace(device_id='opentrons', mode='simulation', simulation_scope='station',
            configuration_revision=config.fingerprint(), consumable_positions={},
            motion_capabilities=MotionConfigurationInteractor().capabilities(config))
