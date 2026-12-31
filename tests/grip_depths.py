"""Grip depths for the labware the tests move; a type left out is gripped half way down."""

from pydantic import JsonValue

TEST_GRIP_DEPTHS: dict[str, JsonValue] = {
    # A transporter a test builds outside a system has no labware catalog, so each height is stated too.
    "Cor_Falcon_96_wellplate_340ul_Fb_Black": {"resource_height": 14.4, "grip_distance_from_top": 7.2},
    "Cor_Falcon_tube_15mL_Vb": {"resource_height": 120.0, "grip_distance_from_top": 20.0},
    "vial_2mL_12x32": {"resource_height": 32.0, "grip_distance_from_top": 8.0},
    "flex_96_tiprack_1000ul": {"resource_height": 99.0, "grip_distance_from_top": 10.0},
    "_sim_plate": {"resource_height": 14.0, "grip_distance_from_top": 7.0},
    "_sim_tip_rack": {"resource_height": 20.0, "grip_distance_from_top": 10.0},
    "_sim_trough": {"resource_height": 30.0, "grip_distance_from_top": 15.0},
}
