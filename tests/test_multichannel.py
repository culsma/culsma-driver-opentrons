"""Official SDK execution: one shared eight-channel wave, not eight scalar calls."""
from dataclasses import replace

import pytest
from culsma_opentrons.config import DeckConfiguration
from culsma_opentrons.models import DriverValidationError, SimulatorBinding, WellAddress
from culsma_opentrons.operations import TransferIntent, TransferAliquot, ResolvedContainerRef
from culsma_opentrons.plugin import SimulatorSessionFactory


class MultichannelFixture:
    def raw(self, pipette="p20_multi_gen2"):
        return {"robot_type": "OT-2", "api_level": "2.20", "pipette": pipette, "mount": "right",
                "tiprack": {"load_name": "opentrons_96_tiprack_20ul" if pipette.startswith("p20") else "opentrons_96_tiprack_300ul", "slot": "2"},
                "labware": {"source": {"load_name": "nest_12_reservoir_15ml", "slot": "1"},
                            "target": {"load_name": "corning_96_wellplate_360ul_flat", "slot": "3"}},
                "bindings": {"source": {"labware": "source", "well": "A1"},
                             **{f"t{i}": {"labware": "target", "well": f"{row}1"} for i, row in enumerate("ABCDEFGH")}}}

    def build(self, tmp_path, pipette="p20_multi_gen2", raw=None):
        config = DeckConfiguration.from_dict(raw or self.raw(pipette))
        session = SimulatorSessionFactory().create(config, tmp_path)
        bindings = tuple(SimulatorBinding(ResolvedContainerRef(k), v) for k, v in config.bindings.items())
        intents = tuple(TransferIntent(f"m{i}", ResolvedContainerRef(f"t{i}"),
                        (TransferAliquot(ResolvedContainerRef("source"), 20.0),)) for i in range(8))
        return session, bindings, intents


class TestMultichannel:
    @pytest.mark.parametrize("pipette", ["p20_multi_gen2", "p300_multi_gen2"])
    def test_real_eight_channel_wave(self, tmp_path, pipette, monkeypatch):
        raw = MultichannelFixture().raw(pipette)
        raw["mount"] = "left" if pipette.startswith("p300") else "right"
        raw["transfer_policy"] = {"aspirate_flow_rate_uL_s": 3, "dispense_flow_rate_uL_s": 4}
        session, bindings, intents = MultichannelFixture().build(tmp_path, pipette, raw)
        try:
            prepared = session.prepare_group("g", intents, bindings)
            before = session.backend.available_tips()
            seen = []
            aspirate, dispense = session.backend.pipette.aspirate, session.backend.pipette.dispense
            def observe_aspirate(volume, location):
                seen.append(("aspirate", volume, location.well_name, session.backend.pipette.flow_rate.aspirate))
                return aspirate(volume, location)
            def observe_dispense(volume, location):
                seen.append(("dispense", volume, location.well_name, session.backend.pipette.flow_rate.dispense))
                return dispense(volume, location)
            monkeypatch.setattr(session.backend.pipette, "aspirate", observe_aspirate)
            monkeypatch.setattr(session.backend.pipette, "dispense", observe_dispense)
            feedback = session.execute_group(prepared)
            assert feedback.outcome == "completed"
            assert session.backend.pipette.channels == 8
            assert len(session.backend.receipts) == 1
            receipt = session.backend.receipts[0]
            assert len(receipt.operation.commands) == 1 and len(receipt.action_results) == 4
            assert receipt.operation.commands[0].volume_uL == 20
            assert feedback.payload["total_source_volume_uL"] == 160
            assert feedback.consumed_resources == {"tips": 8}
            assert session.backend.available_tips() == before - 8
            assert [d["target_address"]["well"] for d in feedback.payload["member_descriptions"]] == [f"{r}1" for r in "ABCDEFGH"]
            assert session.describe_session().transfer_channels == 8
            assert feedback.payload["evidence_scope"] == "shared_eight_channel_wave"
            assert seen == [("aspirate", 20, "A1", 3), ("dispense", 20, "A1", 4)]
        finally:
            session.close()

    @pytest.mark.parametrize("case", ["partial", "reverse", "horizontal", "pool", "unequal", "tube", "split", "multi-aliquot"])
    def test_geometry_and_volume_select_active_nozzles(self, tmp_path, case):
        fixture = MultichannelFixture()
        raw = fixture.raw()
        if case == "horizontal":
            for i in range(8):
                raw["bindings"][f"t{i}"]["well"] = f"A{i + 1}"
        if case == "tube":
            raw["labware"]["source"]["load_name"] = "opentrons_24_tuberack_eppendorf_2ml_safelock_snapcap"
        if case == "split":
            raw["transfer_policy"] = {"stroke_mode": "balanced_split"}
        session, bindings, intents = fixture.build(tmp_path, raw=raw)
        try:
            if case == "partial":
                intents = intents[2:6]
            elif case == "reverse":
                intents = intents[::-1]
            elif case == "unequal":
                intents = (replace(intents[0], aliquots=(replace(intents[0].aliquots[0], volume_uL=10),)), *intents[1:])
            elif case == "pool":
                intents = tuple(replace(r, target=intents[0].target) for r in intents)
            elif case == "split":
                intents = tuple(replace(r, aliquots=(replace(r.aliquots[0], volume_uL=35),)) for r in intents)
            elif case == "multi-aliquot":
                intents = (replace(intents[0], aliquots=intents[0].aliquots * 2),)
            prepared = session.prepare_group("geometry", intents, bindings)
            waves = getattr(prepared, "waves", (prepared,))
            feedback = [(session.execute_group_wave(prepared, w) if hasattr(prepared, "waves")
                         else session.execute_group(w)) for w in waves]
            assert all(f.outcome == "completed" for f in feedback), [f.payload for f in feedback]
            widths = [w.operation.active_channels for w in waves]
            expected = {"partial": [4], "reverse": [8], "horizontal": [1]*8, "pool": [1]*8,
                        "unequal": [1,7], "tube": [1]*8, "split": [8], "multi-aliquot": [1]}
            assert widths == expected[case]
            assert sum(f.consumed_resources["tips"] for f in feedback) == 96 - session.backend.available_tips()
            if case == "partial":
                assert waves[0].operation.commands[0].target_address.well == "F1"
                assert session.backend.pipette.active_channels == 4
        finally:
            session.close()

    def test_duplicate_identity_and_out_of_range_reject_before_actions(self, tmp_path):
        session, bindings, intents = MultichannelFixture().build(tmp_path)
        try:
            oversized = replace(intents[0], aliquots=(replace(intents[0].aliquots[0], volume_uL=21),))
            for bad in ((intents[0], intents[0]), (oversized,)):
                with pytest.raises(DriverValidationError):
                    session.prepare_group("bad", bad, bindings)
            assert not session.backend.protocol.commands()
        finally:
            session.close()

    def test_preparation_is_one_shot_and_versioned(self, tmp_path):
        session, bindings, intents = MultichannelFixture().build(tmp_path)
        try:
            prepared = session.prepare_group("g", intents, bindings)
            with pytest.raises(DriverValidationError): session.execute_group(replace(prepared))
            session.bindings.config = replace(session.bindings.config, mount="left")
            with pytest.raises(DriverValidationError, match="changed"): session.execute_group(prepared)
            with pytest.raises(DriverValidationError, match="consumed"): session.execute_group(prepared)
            assert not session.backend.protocol.commands()
        finally:
            session.close()

    def test_tip_columns_and_restore(self, tmp_path):
        session, bindings, intents = MultichannelFixture().build(tmp_path)
        try:
            session.restore_consumables({"tips": 1})
            assert session.backend.available_tips() == 95
            session.restore_consumables({"tips": 88})
            assert session.backend.available_tips() == 8
            feedback = session.execute_group(session.prepare_group("g", intents, bindings))
            assert feedback.outcome == "completed" and session.backend.available_tips() == 0
            with pytest.raises(DriverValidationError): session.prepare_group("next", intents, bindings)
        finally:
            session.close()

    def test_scalar_path_cannot_move_extra_wells(self, tmp_path):
        session, bindings, intents = MultichannelFixture().build(tmp_path)
        try:
            result = session.execute_transfer(session.prepare_transfer(intents[0], bindings))
            assert result.outcome == "completed" and result.consumed_resources == {"tips": 1}
            assert session.backend.pipette.active_channels == 1
        finally:
            session.close()


@pytest.mark.parametrize("model", ["p20_multi_gen2", "flex_8channel_50", "flex_8channel_1000"])
def test_restart_column_to_column_mix_and_dependency(tmp_path, model):
    from culsma_opentrons.operations.models import PipetteMixIntent
    from culsma_opentrons.nozzles import aligned_endpoint, coupled_stroke, ordered_members, pickup_anchor
    fixture = MultichannelFixture()
    raw = fixture.raw()
    if model.startswith("flex"):
        rack = "opentrons_flex_96_tiprack_" + ("50ul" if model.endswith("50") else "1000ul")
        raw.update(robot_type="Flex", pipette=model, mount="left", tiprack={"load_name":rack, "slot":"C2"})
        raw["labware"]["source"]["slot"] = "D1"
        raw["labware"]["target"]["slot"] = "C3"
    raw["bindings"].update({f"s{i}":{"labware":"target", "well": f"{r}2"} for i,r in enumerate("ABCDEFGH")})
    session, bindings, intents = fixture.build(tmp_path, raw=raw)
    try:
        # Restart in the middle of the first tip column.
        session.restore_consumables({"tips": 5})
        intents = tuple(replace(r, aliquots=(replace(r.aliquots[0],source=ResolvedContainerRef(f"s{i}")),))
                        for i,r in enumerate(intents[:3]))
        prepared = session.prepare_group("plate-to-plate", intents, bindings)
        members = prepared.requests
        assert aligned_endpoint(session.backend, [r.target_address for r in members])
        assert coupled_stroke(session.backend, members)
        assert ordered_members(session.backend, members) == [0,1,2]
        assert pickup_anchor(session.backend.pipette.tip_racks[0], 5, 3).well_name == "H1"
        cmd = prepared.operation.commands[0]
        assert (cmd.source_address.well, cmd.target_address.well) == ("C2","C1")
        result = session.execute_group(prepared)
        assert result.outcome == "completed" and result.consumed_resources == {"tips":3}
        mix = tuple(PipetteMixIntent(r.step_id, r.target, (TransferAliquot(r.target, 20),)) for r in intents)
        result = session.execute_group(session.prepare_group("mix", mix, bindings))
        assert result.outcome == "completed" and session.backend.available_tips() == 85
        assert [m["channel"] for m in result.payload["member_descriptions"]] == [5,6,7]
        chained = (intents[0], replace(intents[1], aliquots=(TransferAliquot(intents[0].target, 20),)))
        plan = session.prepare_group("chain", chained, bindings)
        assert [wave.operation.active_channels for wave in plan.waves] == [1,1]
        assert not session.describe_group(plan)["reordering_required"]
        session.discard_group(plan)
        assert all(w.preparation_id not in session.groups.preparations for w in plan.waves)
    finally:
        session.close()


@pytest.mark.parametrize('pipette', ['p20_single_gen2', 'p20_multi_gen2'])
@pytest.mark.parametrize('disposal', ['discard', 'return_to_origin'])
def test_five_mixes_share_one_tip_and_never_repick_a_returned_tip(tmp_path, pipette, disposal):
    from culsma_opentrons.operations.models import PipetteMixIntent
    fixture = MultichannelFixture()
    raw = fixture.raw(pipette)
    raw['transfer_policy'] = {'tip_disposal': disposal}
    session, bindings, _ = fixture.build(tmp_path, raw=raw)
    try:
        target = ResolvedContainerRef('t0')
        intents = tuple(PipetteMixIntent(f'mix{i}', target, (TransferAliquot(target, 10.0),)) for i in range(5))
        assert session.transfer_assessor.shared_resources(intents) == {i.step_id: ("tips",) for i in intents[1:]}
        for index, position in enumerate(('A1', 'B1')):
            if pipette == 'p20_multi_gen2' and disposal == 'return_to_origin':
                with pytest.raises(DriverValidationError, match='full nozzle layout'):
                    session.prepare_group(f'g{index}', intents, bindings)
                assert not session.backend.protocol.commands()
                assert session.backend.available_tips() == 96
                return
            plan = session.prepare_group(f'g{index}', intents, bindings)
            report = session.describe_group(plan)
            assert report['resource_requirements'] == {'tips': 1}
            assert report['member_step_ids'] == [i.step_id for i in intents]
            feedback = session.execute_group(plan)
            assert feedback.outcome == 'completed', feedback.payload.get('message')
            assert feedback.consumed_resources == {'tips': 1}
            payload = feedback.payload
            assert payload['consumable_positions'] == {'tips': [position]}
            final = 'drop_tip' if disposal == 'discard' else 'return_tip'
            assert [a['action'] for a in payload['action_results']] == [
                'pick_up_tip', *(['aspirate', 'dispense'] * 5), final]
            assert payload.get('returned_tip_positions') == (None if disposal == 'discard' else {'tips': [position]})
            assert session.backend.available_tips() == 95 - index
    finally:
        session.close()


def test_explicit_fresh_policy_still_consumes_each_tip(tmp_path):
    from culsma_opentrons.operations.models import PipetteMixIntent
    fixture = MultichannelFixture()
    raw = fixture.raw()
    raw['transfer_policy'] = {'tip_policy': 'fresh_per_stroke'}
    session, bindings, _ = fixture.build(tmp_path, raw=raw)
    try:
        ref = ResolvedContainerRef('t0')
        intents = tuple(PipetteMixIntent(f'mix{i}', ref, (TransferAliquot(ref, 10.0),)) for i in range(2))
        plan = session.prepare_group('g', intents, bindings)
        assert session.describe_group(plan)['resource_requirements'] == {'tips': 2}
        assert not session.transfer_assessor.shared_resources(intents)
    finally:
        session.close()


@pytest.mark.parametrize('disposal,expected', [('discard', 8), ('return_to_origin', 0)])
def test_count_confirmed_waste_by_active_nozzles(tmp_path, monkeypatch, disposal, expected):
    from culsma_opentrons.instruments.pipetting.policy import TransferAction
    from culsma_opentrons.models import ActionStatus
    fixture = MultichannelFixture()
    raw = fixture.raw()
    raw['transfer_policy'] = {'tip_disposal': disposal}
    session, bindings, intents = fixture.build(tmp_path, raw=raw)
    try:
        def confirmed_drops(payload):
            return sum(row['action'] == TransferAction.DROP_TIP and row['status'] == ActionStatus.RETURNED
                       for row in payload['action_results']) * payload['instrument']['active_channels']

        result = session.execute_group(session.prepare_group('full', intents, bindings))
        assert result.outcome == 'completed'
        assert result.consumed_resources == {'tips': 8}
        assert confirmed_drops(result.payload) == expected
        if disposal == 'discard':
            def interrupt():
                raise RuntimeError('drop not confirmed')
            monkeypatch.setattr(session.backend.pipette, 'drop_tip', interrupt)
            failed = session.execute_group(session.prepare_group('interrupted', intents, bindings))
            assert failed.outcome == 'unknown'
            assert failed.consumed_resources == {'tips': 8}
            assert confirmed_drops(failed.payload) == 0  # No confirmation, actual count unknown.
    finally:
        session.close()


def test_full_column_return_and_failed_return(tmp_path, monkeypatch):
    fixture = MultichannelFixture()
    raw = fixture.raw()
    raw['transfer_policy'] = {'tip_disposal': 'return_to_origin'}
    session, bindings, intents = fixture.build(tmp_path, raw=raw)
    try:
        result = session.execute_group(session.prepare_group('full', intents, bindings))
        assert result.outcome == 'completed', result.payload.get('message')
        assert result.payload['returned_tip_positions'] == {'tips': [r + '1' for r in 'ABCDEFGH']}
        assert session.backend.available_tips() == 88

        def fail():
            raise RuntimeError('return not confirmed')
        monkeypatch.setattr(session.backend.pipette, 'return_tip', fail)
        failed = session.execute_group(session.prepare_group('failed', intents, bindings))
        assert failed.outcome == 'unknown'
        assert failed.consumed_resources == {'tips': 8}
        assert failed.payload['consumable_positions'] == {'tips': [r + '2' for r in 'ABCDEFGH']}
        assert 'returned_tip_positions' not in failed.payload
    finally:
        session.close()
