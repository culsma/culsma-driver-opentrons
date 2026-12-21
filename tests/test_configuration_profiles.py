"""Plugin-owned configuration validation and prepared-plan invalidation."""
from dataclasses import replace
import json
from pathlib import Path

import pytest
from culsma_opentrons.config import DeckConfiguration
from culsma_opentrons.policy import TransferPolicy
from .test_operations import prepare_fixture


class ConfigurationProfileFixture:
    def raw(self):
        return json.loads((Path(__file__).resolve().parents[1]/'examples/deck.json').read_text())


class TestConfigurationProfiles:
    @pytest.mark.parametrize('field,value', [
        ('api_level', '2.19'), ('api_level', '2.21'),
        ('mount', 'center'), ('mount', None),
        ('pipette', 'p1000_multi_gen2'), ('pipette', 'p1000_single_gen2'),
        ('schema_version', 3), ('schema_version', True),
    ])
    def test_unsupported_setup_is_rejected(self, field, value):
        raw = ConfigurationProfileFixture().raw()
        raw[field] = value
        with pytest.raises(ValueError):
            DeckConfiguration.from_dict(raw)

    @pytest.mark.parametrize('field', ['aspirate_flow_rate_uL_s', 'dispense_flow_rate_uL_s'])
    @pytest.mark.parametrize('value', [-1, float('inf'), -float('inf'), '3'])
    def test_flow_rate_domain_rejects_invalid_values(self, field, value):
        raw = ConfigurationProfileFixture().raw()
        raw['transfer_policy'] = {field: value}
        with pytest.raises(ValueError):
            DeckConfiguration.from_dict(raw)

    @pytest.mark.parametrize('change', ['mount', 'pipette', 'tiprack-slot', 'labware-slot', 'binding', 'aspirate', 'dispense', 'stroke'])
    def test_configuration_revision_covers_execution_profile(self, change):
        raw = ConfigurationProfileFixture().raw()
        original = DeckConfiguration.from_dict(raw)
        if change == 'mount':
            raw['mount'] = 'left'
        elif change == 'pipette':
            raw['pipette'] = 'p20_single_gen2'
            raw['tiprack']['load_name'] = 'opentrons_96_tiprack_20ul'
        elif change == 'tiprack-slot':
            raw['tiprack']['slot'] = '8'
        elif change == 'labware-slot':
            raw['labware']['tubes']['slot'] = '7'
        elif change == 'binding':
            key = next(iter(raw['bindings']))
            raw['bindings'][key]['well'] = 'D6'
        else:
            raw['transfer_policy'] = {'stroke_mode': 'balanced_split'} if change == 'stroke' else {f'{change}_flow_rate_uL_s': 3.0}
        changed = DeckConfiguration.from_dict(raw)
        assert changed.fingerprint() != original.fingerprint()
        assert DeckConfiguration.from_dict(changed.snapshot()).fingerprint() == changed.fingerprint()
        assert original.snapshot() == DeckConfiguration.from_dict(ConfigurationProfileFixture().raw()).snapshot()

    @pytest.mark.parametrize('field,value', [
        ('stroke_mode', 'balanced_split'),
        ('aspirate_flow_rate_uL_s', 3.0),
        ('dispense_flow_rate_uL_s', 4.0),
    ])
    def test_prepared_policy_change_rejects_without_actions(self, backend, field, value):
        driver, step = prepare_fixture('multi-source', backend)
        prepared = driver.transfers.prepare_transfer(driver.mapper.from_step(step))
        driver.bindings.config = replace(driver.bindings.config, transfer_policy=replace(TransferPolicy(), **{field: value}))
        receipt = driver.transfers.execute_transfer(prepared)
        assert not receipt.ok and receipt.code == 'DRV_OT_PREPARATION_STALE'
        assert receipt.phase == 'rejected' and receipt.action_results == ()
        assert not backend.protocol.commands()
        assert backend.available_tips() == 96
        assert driver.transfers.execute_transfer(prepared).code == 'DRV_OT_PREPARATION_INVALID'


def test_policy_enum_conversion_and_legacy_serialization():
    from culsma_opentrons.instruments.pipetting.policy import StrokeMode, TipDisposal, TipPolicy
    from enum import StrEnum

    class Other(StrEnum):
        AUTO = 'auto'

    raw = {'tip_policy': 'auto', 'tip_disposal': 'return_to_origin', 'stroke_mode': 'balanced_split'}
    policy = TransferPolicy.from_dict(raw)
    assert policy.tip_policy is TipPolicy.AUTO
    assert policy.tip_disposal is TipDisposal.RETURN_TO_ORIGIN
    assert policy.stroke_mode is StrokeMode.BALANCED_SPLIT
    assert replace(policy, tip_policy='fresh_per_stroke').tip_policy is TipPolicy.FRESH_PER_STROKE
    snapshot = DeckConfiguration.from_dict({**ConfigurationProfileFixture().raw(), 'transfer_policy': raw}).snapshot()
    for key, value in raw.items():
        assert type(snapshot['transfer_policy'][key]) is str
        assert snapshot['transfer_policy'][key] == value
        for invalid in ('unknown', None, [], Other.AUTO):
            with pytest.raises(ValueError):
                TransferPolicy.from_dict({key: invalid})
            with pytest.raises(ValueError):
                replace(policy, **{key: invalid})


def test_action_observation_and_sequence_use_fixed_values():
    from culsma_opentrons.instruments.pipetting.policy import TransferAction, TipDisposal, stroke_actions
    from culsma_opentrons.models import ActionStatus, TransferActionObservation

    actions = stroke_actions(0, 1, False, TipDisposal.RETURN_TO_ORIGIN)
    assert actions[-1] is TransferAction.RETURN_TIP
    observation = TransferActionObservation('a', 's', 'return_tip', 'returned')
    assert observation.action is actions[-1]
    assert observation.status is ActionStatus.RETURNED
    assert type(observation.to_record()['action']) is str
    with pytest.raises(ValueError):
        replace(observation, status='done')
    with pytest.raises(ValueError):
        replace(observation, action='return')
    with pytest.raises(ValueError):
        stroke_actions(0, 1, 'false', 'discard')
    with pytest.raises(ValueError):
        stroke_actions(0, 1, False, 'invalid')
