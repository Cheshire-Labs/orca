"""The lab for the Hamilton SMC assay: three arms joined by two translators.

`build_topology()` names every device, location, arm and pool. It returns new objects on every call.
"""


from orca.sdk.devices import (
    Centrifuge,
    Delidder,
    LiquidHandler,
    PlatePad,
    PlateWasher,
    Reader,
    ResourcePool,
    Sealer,
    Shaker,
    Storage,
    Thermocycler,
    Translator,
    Transporter,
    Waste,
)
from orca.sdk.build import Topology


SYSTEM_NAME = "Hamilton SMC Assay"
SYSTEM_DESCRIPTION = "IL-6 SMC assay on two Hamilton ML STARs: mlstar_1 captures and detects, mlstar_2 elutes and neutralizes"


def build_topology() -> Topology:
    """
      DDR-1 (zone 1): biotek_1, mlstar_1, waste_1, pads 1-3
        |
      translator_1
        |
      DDR-2 (zone 2): centrifuge, sealer, delidder, stackers 1-8, shakers 1-10, thermocyclers 1-4, pads 4-6
        |
      translator_2
        |
      DDR-3 (zone 3): biotek_2, mlstar_2, plate_hotel, smc_pro, waste_2, pads 7-9
    """

    biotek_1 = PlateWasher("biotek_1")
    biotek_2 = PlateWasher("biotek_2")
    mlstar_1 = LiquidHandler(
        "mlstar_1",
        deck_layout="default",
    )
    mlstar_2 = LiquidHandler(
        "mlstar_2",
        deck_layout="default",
    )
    sealer = Sealer("sealer")
    centrifuge_device = Centrifuge("centrifuge")
    plate_hotel = Storage("plate_hotel")
    delidder = Delidder("delidder")
    smc_pro = Reader("smc_pro")
    waste_1 = Waste("waste_1")
    waste_2 = Waste("waste_2")

    stackers = {f"stacker_{i}": Storage(f"stacker_{i}") for i in range(1, 9)}
    shakers = {f"shaker_{i}": Shaker(f"shaker_{i}") for i in range(1, 11)}
    thermocyclers = {f"thermocycler_{i}": Thermocycler(f"thermocycler_{i}") for i in range(1, 5)}

    # Parking pads: Orca sets a plate down here to clear a blocked route. Three pads per arm.
    parking_pads = {f"pad_{i}": PlatePad(f"pad_{i}") for i in range(1, 10)}

    # The ends of each translator. Orca never parks a plate on them.
    translator_1_start = PlatePad("translator_1_start", supports_deadlock_resolution=False)
    translator_1_end = PlatePad("translator_1_end", supports_deadlock_resolution=False)
    translator_2_start = PlatePad("translator_2_start", supports_deadlock_resolution=False)
    translator_2_end = PlatePad("translator_2_end", supports_deadlock_resolution=False)

    ddr_1 = Transporter("ddr_1")
    ddr_2 = Transporter("ddr_2")
    ddr_3 = Transporter("ddr_3")
    # A translator is one carriage on a rail. Its start and end are the same pad at two positions.
    translator_1 = Translator("translator_1")
    translator_2 = Translator("translator_2")

    shaker_collection = ResourcePool("shaker_collection", list(shakers.values()))

    locations = {
        "biotek_1": biotek_1, "biotek_2": biotek_2,
        "mlstar_1": mlstar_1, "mlstar_2": mlstar_2,
        "sealer": sealer, "centrifuge": centrifuge_device,
        "plate_hotel": plate_hotel, "delidder": delidder,
        "smc_pro": smc_pro,
        "waste_1": waste_1, "waste_2": waste_2,
        **stackers,
        **shakers,
        **thermocyclers,
        **parking_pads,
        "translator_1_start": translator_1_start, "translator_1_end": translator_1_end,
        "translator_2_start": translator_2_start, "translator_2_end": translator_2_end,
    }

    return Topology(
        locations=locations,
        transporters=[ddr_1, ddr_2, ddr_3, translator_1, translator_2],
        pools=[shaker_collection],
    )
