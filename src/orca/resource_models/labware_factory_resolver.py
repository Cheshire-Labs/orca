"""Resolve `LabwareDefinition` entries to labware factories.

This module separates "what labware is this?" (catalog lookup, owned by
`ILabwareCatalog`) from "how do I instantiate it?" (factory dispatch,
owned here). `PlateTemplate.create_instance()` and its siblings
ask the catalog for a definition, then ask this resolver to turn it into a
callable. Keeping the resolver here means `labware.py` stays free of any
direct `pylabrobot` or `cheshire_drivers.plr` knowledge.

An entry that names a PyLabRobot definition builds that definition, through the
wrapped factory `cheshire_drivers.plr.plates` has for it. An entry with no
`plr_class_name` is labware a user described, built from the geometry in the entry.
"""

from typing import Any, Callable

from cheshire_drivers.labware_seed import (
    LabwareSeedEntry,
    PlateSeedEntry,
    TipRackSeedEntry,
    TroughSeedEntry,
    TubeSeedEntry,
)
from cheshire_drivers.plr import plates as cd_plr_factories
from cheshire_drivers.plr.labware import tube_factory
from cheshire_drivers.plr.labware_from_geometry import plate_from_geometry, trough_from_geometry


def resolve_plr_factory(definition: LabwareSeedEntry) -> Callable[..., Any]:
    """Return the factory callable for a labware definition.

    Raises `RuntimeError` when the entry names a PyLabRobot definition that
    cheshire-drivers has no wrapped factory for, and `NotImplementedError` for a
    described labware of a category that cannot be built from geometry.
    """
    if isinstance(definition, TubeSeedEntry):
        return tube_factory(definition)
    if definition.plr_class_name is None:
        return _from_geometry(definition)
    factory = getattr(cd_plr_factories, definition.labware_type, None)
    if factory is None:
        raise RuntimeError(
            f"Labware factory {definition.labware_type!r} not found in "
            "cheshire_drivers.plr.plates; the seed catalog references a "
            "labware_type that the cheshire-drivers wheel does not expose "
            "as a wrapped factory. Either add a wrapper or fix the seed."
        )
    return factory


def _from_geometry(definition: LabwareSeedEntry) -> Callable[..., Any]:
    if isinstance(definition, PlateSeedEntry):
        return plate_from_geometry(definition)
    if isinstance(definition, TroughSeedEntry):
        return trough_from_geometry(definition)
    if isinstance(definition, TipRackSeedEntry):
        raise NotImplementedError(
            f"Labware {definition.labware_type!r} is a tip rack with no PyLabRobot definition. A tip rack "
            "cannot be built from its geometry: how a tip fits the pipette is the vendor's, and the entry "
            "does not carry it. Use a tip rack from the built-in catalog."
        )
    raise NotImplementedError(
        f"Labware {definition.labware_type!r} is a {definition.category} with no PyLabRobot definition, "
        f"and a {definition.category} cannot be built from its geometry."
    )
