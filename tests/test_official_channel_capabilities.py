"""Vendor capability checks, independent of the Culsma planner's supported layouts."""
import pytest
from opentrons.protocol_api import ALL, COLUMN, PARTIAL_COLUMN, ROW, SINGLE
from opentrons.simulate import get_protocol_api


@pytest.mark.parametrize(("model", "rated_channels", "tip_volume"), [
    ("p20_single_gen2", 1, 20),
    ("p300_single_gen2", 1, 300),
    ("p1000_single_gen2", 1, 1000),
    ("p20_multi_gen2", 8, 20),
    ("p300_multi_gen2", 8, 300),
    ("flex_1channel_50", 1, 50),
    ("flex_1channel_1000", 1, 1000),
    ("flex_8channel_50", 8, 50),
    ("flex_8channel_1000", 8, 1000),
    ("flex_96channel_200", 96, 200),
    ("flex_96channel_1000", 96, 1000),
])
def test_official_full_head_transfer(model, rated_channels, tip_volume):
    assert_simulated_transfer(model, rated_channels, tip_volume, ALL, None, None,
                              "A1", "ABCDEFGH" if rated_channels > 1 else "A",
                              range(1, 13) if rated_channels == 96 else [1])


@pytest.mark.parametrize("tip_volume", [200, 1000])
@pytest.mark.parametrize(("layout", "start", "anchor", "rows", "columns"), [
    (ROW, "H1", "H1", "H", range(1, 13)),
    (COLUMN, "A1", "A2", "ABCDEFGH", [2]),
    (SINGLE, "A1", "C4", "C", [4]),
])
def test_flex_96_partial_pickup(tip_volume, layout, start, anchor, rows, columns):
    assert_simulated_transfer(f"flex_96channel_{tip_volume}", 96, tip_volume,
                              layout, start, None, anchor, rows, columns)


@pytest.mark.parametrize("model", ["p20_multi_gen2", "flex_8channel_50"])
@pytest.mark.parametrize("count", range(1, 8))
def test_official_eight_channel_partial_column(model, count):
    rows = "ABCDEFGH"[:count]
    layout = SINGLE if count == 1 else PARTIAL_COLUMN
    end = None if count == 1 else "ABCDEFGH"[8 - count] + "1"
    assert_simulated_transfer(model, 8, 50 if model.startswith("flex") else 20,
                              layout, "H1", end, rows[-1] + "2", rows, [2])


def assert_simulated_transfer(model, rated_channels, tip_volume, layout, start, end,
                              anchor, rows, columns):
    flex = model.startswith("flex")
    # 2.27 exposes the vendor's well-volume tracking for per-well assertions.
    protocol = get_protocol_api("2.27", robot_type="Flex" if flex else "OT-2")
    try:
        rack_name = f"opentrons_{'flex_' if flex else ''}96_tiprack_{tip_volume}ul"
        if rated_channels == 96 and layout == ALL:
            rack = protocol.load_adapter("opentrons_flex_96_tiprack_adapter", "B1").load_labware(rack_name)
        else:
            rack = protocol.load_labware(rack_name, "B1" if flex else "4")
        source = protocol.load_labware("corning_96_wellplate_360ul_flat", "D2" if flex else "2")
        target = protocol.load_labware(source.load_name, "D3" if flex else "3")
        if flex:
            protocol.load_trash_bin("A3")
        pipette = protocol.load_instrument(model, "left", tip_racks=[rack])
        if layout != ALL:
            pipette.configure_nozzle_layout(style=layout, start=start, end=end, tip_racks=[rack])
        water = protocol.define_liquid(name="Water", description="Test liquid", display_color="#3399ff")
        volume = max(20, pipette.min_volume)
        for well in source.wells():
            well.load_liquid(water, volume * 2)
        for well in target.wells():
            well.load_liquid(water, 0)
        expected = {f"{row}{col}" for row in rows for col in columns}
        assert (pipette.channels, pipette.active_channels) == (rated_channels, len(expected))
        pipette.pick_up_tip()
        pipette.aspirate(volume, source[anchor])
        pipette.dispense(volume, target[anchor])
        pipette.drop_tip()
        assert not pipette.has_tip
        assert sum(not well.has_tip for well in rack.wells()) == len(expected)
        for name, well in target.wells_by_name().items():
            transferred = volume if name in expected else 0
            assert well.current_liquid_volume() == pytest.approx(transferred), name
            assert source[name].current_liquid_volume() == pytest.approx(volume * 2 - transferred), name
    finally:
        protocol.cleanup()
