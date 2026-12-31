"""A position the record saved stays saved when building its MOVED event fails."""

from cheshire_drivers.plate_side import PlateOrientation

from orca.resource_models.labware import LabwareInstance
from orca.runtime.labware_service import AnnouncedLabwareService, LabwareService
from orca.runtime.labware_store import InMemoryLabwareStore
from orca.runtime.server_events import ServerEvents
from orca.runtime.sinks import CollectorSink


class _OrientationUnreadable(LabwareService):
    async def get_orientation(self, labware_id: str) -> PlateOrientation:
        raise RuntimeError("the store did not answer")


async def test_a_move_whose_event_cannot_read_the_orientation_is_still_saved() -> None:
    store = InMemoryLabwareStore()
    plate = LabwareInstance("plate_1", "96_well")
    await store.register(plate)
    seen = CollectorSink()
    events = ServerEvents()
    events.add_sink(seen)
    service = AnnouncedLabwareService(_OrientationUnreadable(store), events)

    await service.update_location(plate.id, "pad_1", PlateOrientation(turned=True))

    assert store.get_location(plate.id) == "pad_1"
    assert await store.get_orientation(plate.id) == PlateOrientation(turned=True)
    assert seen.events == []
