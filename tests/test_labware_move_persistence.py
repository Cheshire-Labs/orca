"""Completed labware moves persist to ILabwareStore, so a restart restores
current positions instead of the positions labware was first placed at.

The gap this pins (state-ownership audit D6): the location service was
memory-only for moves, so rehydration after a crash re-placed every plate at
its registration-time position, hours stale on a long campaign.
"""

import pytest
from cheshire_drivers.plate_side import PlateOrientation, PlateSide
from tests.operation_answers import answered
from orca.config import OrcaConfig
from collections.abc import AsyncGenerator

from orca.operations.labware import (
    EditLabwareLocationOperation, RegisterLabwareOperation, ResetLabwareLocationOperation,
)
from orca.operations.labware_models import (
    EditLabwareLocationRequest, RegisterLabwareRequest, ResetLabwareLocationRequest,
)
from orca.resource_models.device_error import OrientationNotAllowedError
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.labware_placement import (
    Arrival, OrientationStatedForTheOtherKindOfPlaceError, Relocation,
)
from orca.resource_models.resource_pool import ResourcePool
from orca.runtime.labware_service import LabwareService
from orca.runtime.labware_store import InMemoryLabwareStore
from orca.runtime.system_runtime import SystemRuntime
from orca.sdk.events import EventBus
from orca.sdk.system import ResourceRegistry, SystemMap
from orca.sdk.workflow import WorkflowTemplate
from orca.system.SdkToSystemBuilder import SdkToSystemBuilder
from orca.system.system_interface import ISystem
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.action_template import ActionTemplate
from orca.workflow_models.method_template import IMethodTemplate
import orca.orca as orca
from tests.test_helpers import (
    create_test_device,
    create_test_plate_template,
    create_test_transporter,
    wire_system_map,
)
from tests.memory_activity import memory_ops_store, memory_runtime, memory_variable_store
from tests.memory_activity import memory_unsaved_positions
from tests.labware_catalog import bundled_labware_catalog
from orca.resource_models.labware_service_interface import ILabwareService
from tests.memory_activity import memory_labware_service


# The system build must reach every position these runs touch.
pytestmark = pytest.mark.positions_bound_by_the_build

async def _build_system(*, labware_service: ILabwareService | None = None) -> ISystem:
    """One device, one transporter, two pads, one shake workflow."""
    device = create_test_device("shaker1")
    transporter = create_test_transporter("robot1", ["shaker1", "pad1", "pad2"])
    plate = create_test_plate_template("plate_96")

    registry = ResourceRegistry()
    registry.add_resource(device)
    registry.add_resource(transporter)
    pool = ResourcePool("shaker1", [device])
    registry.add_resource_pool(pool)

    system_map = SystemMap(registry)
    await wire_system_map(system_map, devices={"shaker1": device}, pads=["pad1", "pad2"])

    @orca.action(device=pool, inputs=[plate])
    async def shake_action(ctx: ActionContext) -> None:
        await ctx.device().shake(duration=1, speed=500)

    @orca.method
    async def shake_method(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield shake_action

    pad_loc = system_map.get_location("pad1")

    @orca.thread(labware=plate, start=pad_loc, end=pad_loc)
    async def plate_thread(ctx: ThreadContext) -> AsyncGenerator[IMethodTemplate, None]:
        yield shake_method

    workflow = WorkflowTemplate("simple_workflow")
    workflow.add_thread(plate_thread, is_start=True)

    builder = SdkToSystemBuilder(
        name="test_system",
        description="",
        labwares=[plate],
        resources_registry=registry,
        system_map=system_map,
        workflows=[workflow],
        event_bus=EventBus(), config=OrcaConfig(), ops_history_store=memory_ops_store(), variable_store=memory_variable_store(),
        labware_catalog=bundled_labware_catalog(),
        labware_service=labware_service or memory_labware_service(),
        unsaved_positions=memory_unsaved_positions(),
    )
    await builder.bind_labwares()
    return builder.get_system()


async def _started_runtime(store: InMemoryLabwareStore) -> tuple[ISystem, SystemRuntime]:
    system = await _build_system(labware_service=LabwareService(store))
    runtime = await memory_runtime(system)
    await runtime.start()
    return system, runtime


def _held(system: ISystem, plate: LabwareInstance) -> LabwareInstance:
    """The system's own instance of a stored plate: the slots hold that one, not the stored copy."""
    return next(instance for instance in system.labwares if instance.id == plate.id)


class TestMovePersistsToStore:
    async def test_position_update_reaches_the_store(self) -> None:
        """A move recorded on the location service lands in the labware store."""
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)

        await system.labware_placer.relocate(
            _held(system, plate), system.system_map.get_location("pad1"), system.system_map.get_location("pad2"),
            Relocation.BY_THE_DEVICE,
        )

        assert store.get_location(plate.id) == "pad2"
        await runtime.shutdown()

    async def test_restart_restores_the_moved_to_position(self) -> None:
        """The incident shape: place, move, crash, boot. The plate must come
        back where it moved to, not where it was registered."""
        store = InMemoryLabwareStore()
        plate = LabwareInstance("campaign_plate", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")

        system_a, runtime_a = await _started_runtime(store)
        await system_a.labware_placer.relocate(
            _held(system_a, plate), system_a.system_map.get_location("pad1"), system_a.system_map.get_location("pad2"),
            Relocation.BY_THE_DEVICE,
        )
        await runtime_a.shutdown()

        system_b, runtime_b = await _started_runtime(store)
        assert system_b.system_map.get_location("pad2").labware is not None
        assert system_b.system_map.get_location("pad1").labware is None
        await runtime_b.shutdown()

    async def test_a_plate_in_the_jaws_is_persisted_there(self) -> None:
        """Recording the slot the plate was lifted off looks safer and is not:
        after a restart the arm is still holding it, and a model that says
        otherwise sends the arm back into a slot that is now empty."""
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)

        transporter = system.transporters[0]
        await system.labware_placer.picked_up(_held(system, plate), transporter.gripper_location, orientation=PlateOrientation.in_a_gripper(PlateSide.COLUMN_1))

        assert store.get_location(plate.id) == transporter.gripper_location.position_id
        await runtime.shutdown()

    async def test_a_restart_puts_the_plate_back_in_the_jaws(self) -> None:
        """The arm comes back holding what it was holding, so the next move
        places instead of reaching into the slot the plate already left."""
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")

        system_a, runtime_a = await _started_runtime(store)
        transporter_a = system_a.transporters[0]
        await system_a.labware_placer.picked_up(_held(system_a, plate), transporter_a.gripper_location, orientation=PlateOrientation.in_a_gripper(PlateSide.COLUMN_1))
        await runtime_a.shutdown()

        system_b, runtime_b = await _started_runtime(store)
        transporter_b = system_b.transporters[0]
        assert transporter_b.labware is not None
        assert transporter_b.labware.id == plate.id
        await runtime_b.shutdown()

    async def test_unregistered_labware_is_registered_on_first_persist(self) -> None:
        """Thread-spawned labware the store never saw gets registered, so its
        position survives a restart too."""
        store = InMemoryLabwareStore()
        system, runtime = await _started_runtime(store)

        spawned = LabwareInstance("spawned_plate", "96_well")
        await system.labware_placer.arrived(spawned, system.system_map.get_location("pad1"), Arrival.SPAWNED)

        assert await store.get_by_id(spawned.id) is not None
        assert store.get_location(spawned.id) == "pad1"
        await runtime.shutdown()

    async def test_retired_labware_keeps_its_record_but_is_not_rehydrated(self) -> None:
        """Disposal must clear the stored ACTIVE position: persisting the move
        onto the end slot without retiring resurrects the consumed plate there
        on the next boot, blocking the slot for the next run (pinned e2e by the
        slow reconciliation reboot tests). A lifecycle end is not a retraction:
        the identity row and location history survive for after-the-fact reads."""
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system_a, runtime_a = await _started_runtime(store)

        pad2 = system_a.system_map.get_location("pad2")
        held = _held(system_a, plate)
        await system_a.labware_placer.relocate(
            held, system_a.system_map.get_location("pad1"), pad2, Relocation.BY_THE_DEVICE,
        )
        await system_a.labware_placer.left(held, pad2)
        assert await store.get_by_id(plate.id) is not None
        assert store.get_location(plate.id) is None
        assert len(await store.get_location_history(plate.id)) == 2
        await runtime_a.shutdown()

        system_b, runtime_b = await _started_runtime(store)
        assert system_b.system_map.get_location("pad2").labware is None
        assert system_b.system_map.get_location("pad1").labware is None
        await runtime_b.shutdown()

    async def test_reuse_after_retire_persists_the_new_position(self) -> None:
        """A retired labware placed again (same physical container, next run's
        reuse-bind) must persist its new position even when it matches the
        retired one; the retire cleared the active claim, not the identity."""
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)

        pad1 = system.system_map.get_location("pad1")
        held = _held(system, plate)
        await system.labware_placer.left(held, pad1)
        await system.labware_placer.arrived(held, pad1, Arrival.SPAWNED)

        assert store.get_location(plate.id) == "pad1"
        await runtime.shutdown()

    async def test_facade_register_with_location_writes_one_history_row(self) -> None:
        """Operator register-at-location must land exactly one location-history
        row: the placer is the only writer of the saved position, so a direct
        facade store write would double it."""
        store = InMemoryLabwareStore()
        system, runtime = await _started_runtime(store)

        snap = await runtime.labware.register(
            "plate_96", location="pad1", confirm=True,
        )

        history = await store.get_location_history(snap.id)
        assert len(history) == 1
        assert store.get_location(snap.id) == "pad1"
        await runtime.shutdown()

    async def test_facade_reset_location_persists_position_id_once(self) -> None:
        """reset_location persists the RESOLVED position id, exactly once."""
        store = InMemoryLabwareStore()
        system, runtime = await _started_runtime(store)
        snap = await runtime.labware.register(
            "plate_96", location="pad1", confirm=True,
        )

        await runtime.labware.reset_location(
            snap.id, "pad2", confirm=True, reason="test",
        )

        history = await store.get_location_history(snap.id)
        assert [row[0] for row in history] == ["pad1", "pad2"]
        assert store.get_location(snap.id) == "pad2"
        await runtime.shutdown()

    async def test_facade_edit_location_writes_one_history_row(self) -> None:
        """Operator edit_location lands one history row, saved by the placer."""
        store = InMemoryLabwareStore()
        system, runtime = await _started_runtime(store)
        snap = await runtime.labware.register(
            "plate_96", location="pad1", confirm=True,
        )

        await runtime.labware.edit_location(
            snap.id, "pad2", confirm=True, reason="test",
        )

        history = await store.get_location_history(snap.id)
        assert [row[0] for row in history] == ["pad1", "pad2"]
        await runtime.shutdown()

    async def test_unchanged_position_writes_no_duplicate_history(self) -> None:
        """Re-recording the same position (a reuse-bind of a plate already there)
        must not spam the store's location history."""
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)

        pad1 = system.system_map.get_location("pad1")
        held = _held(system, plate)
        await system.labware_placer.arrived(held, pad1, Arrival.BOUND)
        await system.labware_placer.arrived(held, pad1, Arrival.BOUND)

        history = await store.get_location_history(plate.id)
        assert len(history) == 1
        await runtime.shutdown()


class TestPlateOrientationIsSavedWithThePosition:
    async def test_a_pick_saves_the_grip_with_the_gripper_position(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)
        transporter = system.transporters[0]

        held_by_column_last = PlateOrientation.in_a_gripper(PlateSide.COLUMN_LAST)
        await system.labware_placer.picked_up(
            _held(system, plate), transporter.gripper_location, orientation=held_by_column_last,
        )

        assert system.labware_location_service.orientation_of(_held(system, plate)) == held_by_column_last
        assert await store.get_orientation(plate.id) == held_by_column_last
        await runtime.shutdown()

    async def test_a_restart_mid_carry_knows_the_grip(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system_a, runtime_a = await _started_runtime(store)
        await system_a.labware_placer.picked_up(
            _held(system_a, plate), system_a.transporters[0].gripper_location,
            orientation=PlateOrientation.in_a_gripper(PlateSide.ROW_LAST),
        )
        await runtime_a.shutdown()

        system_b, runtime_b = await _started_runtime(store)

        held = system_b.transporters[0].labware
        assert held is not None and held.id == plate.id
        assert system_b.labware_location_service.orientation_of(held) == PlateOrientation.in_a_gripper(PlateSide.ROW_LAST)
        await runtime_b.shutdown()

    async def test_a_set_down_saves_the_orientation_the_plate_landed_at(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)
        jaws = system.transporters[0].gripper_location
        held = _held(system, plate)
        await system.labware_placer.picked_up(held, jaws, orientation=PlateOrientation.in_a_gripper(PlateSide.COLUMN_LAST))

        await system.labware_placer.set_down(
            held, system.system_map.get_location("pad2"), jaws, orientation=PlateOrientation(turned=True),
        )

        assert system.labware_location_service.orientation_of(held) == PlateOrientation(turned=True)
        assert store.get_location(plate.id) == "pad2"
        assert await store.get_orientation(plate.id) == PlateOrientation(turned=True)
        await runtime.shutdown()

    async def test_a_plate_at_rest_comes_back_from_a_restart_at_its_orientation(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1", PlateOrientation(turned=True))

        system, runtime = await _started_runtime(store)

        assert system.labware_location_service.orientation_of(_held(system, plate)) == PlateOrientation(turned=True)
        await runtime.shutdown()

    async def test_a_device_move_keeps_the_orientation(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1", PlateOrientation(turned=True))
        system, runtime = await _started_runtime(store)

        await system.labware_placer.relocate(
            _held(system, plate), system.system_map.get_location("pad1"), system.system_map.get_location("pad2"),
            Relocation.BY_THE_DEVICE,
        )

        assert await store.get_orientation(plate.id) == PlateOrientation(turned=True)
        await runtime.shutdown()

    async def test_an_operator_stating_an_orientation_where_the_plate_already_is_saves_it(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)

        await system.labware_placer.arrived(
            _held(system, plate), system.system_map.get_location("pad1"), Arrival.STATED,
            orientation=PlateOrientation(turned=True),
        )

        assert await store.get_orientation(plate.id) == PlateOrientation(turned=True)
        await runtime.shutdown()


class TestAnOperatorStatesThePlateOrientation:
    async def test_a_plate_stated_in_a_movers_gripper_is_held_by_column_1(self) -> None:
        """A gripper holds a plate by a side; a person who names the gripper says nothing about which one."""
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)
        gripper = system.transporters[0].gripper_location

        await runtime.labware.edit_location(plate.id, gripper.position_id, reason="in the jaws", confirm=True)

        assert store.get_location(plate.id) == gripper.position_id
        assert await store.get_orientation(plate.id) == PlateOrientation.in_a_gripper(PlateSide.COLUMN_1)
        await runtime.shutdown()

    async def test_a_plate_registered_into_a_movers_gripper_is_held_by_column_1(self) -> None:
        system, runtime = await _started_runtime(InMemoryLabwareStore())
        gripper = system.transporters[0].gripper_location

        registered = await runtime.labware.register(
            "plate_96", location=gripper.position_id, confirm=True,
        )

        assert registered.orientation == PlateOrientation.in_a_gripper(PlateSide.COLUMN_1)
        await runtime.shutdown()

    async def test_stating_a_plate_turned_in_a_movers_gripper_is_refused_and_nothing_is_written(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)
        gripper = system.transporters[0].gripper_location.position_id

        with answered() as refused:
            await EditLabwareLocationOperation(runtime).run(EditLabwareLocationRequest(
                labware_id=plate.id, location=gripper, turned=True, reason="in the jaws",
            ))

        assert (refused.value.http_status, refused.value.surface_code()) == (422, "validation_error")
        assert "Leave turned out, and name the side with held_by" in str(refused.value)
        assert store.get_location(plate.id) == "pad1"
        await runtime.shutdown()

    async def test_registering_a_plate_turned_into_a_movers_gripper_is_refused(self) -> None:
        system, runtime = await _started_runtime(InMemoryLabwareStore())
        gripper = system.transporters[0].gripper_location.position_id

        with answered() as refused:
            await RegisterLabwareOperation(runtime).run(RegisterLabwareRequest(
                template_name="plate_96", location=gripper, turned=True,
            ))

        assert (refused.value.http_status, refused.value.surface_code()) == (422, "validation_error")
        assert "Leave turned out, and name the side with held_by" in str(refused.value)
        await runtime.shutdown()

    async def test_stating_a_plate_not_turned_in_a_movers_gripper_is_refused(self) -> None:
        """In a gripper the statement is the side held; turned has no meaning there, either value."""
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)
        gripper = system.transporters[0].gripper_location.position_id

        with answered() as refused:
            await EditLabwareLocationOperation(runtime).run(EditLabwareLocationRequest(
                labware_id=plate.id, location=gripper, turned=False, reason="in the jaws",
            ))

        assert (refused.value.http_status, refused.value.surface_code()) == (422, "validation_error")
        assert store.get_location(plate.id) == "pad1"
        await runtime.shutdown()

    async def test_a_placement_stated_with_no_orientation_is_the_reference_way(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1", PlateOrientation(turned=True))
        system, runtime = await _started_runtime(store)

        await runtime.labware.edit_location(plate.id, "pad2", reason="moved by hand", confirm=True)

        assert await store.get_orientation(plate.id) == PlateOrientation()
        assert (await runtime.labware.get_by_id(plate.id)).orientation == PlateOrientation()
        await runtime.shutdown()

    async def test_a_placement_stated_turned_is_recorded_turned(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)

        await runtime.labware.edit_location(
            plate.id, "pad2", turned=True, reason="moved by hand", confirm=True,
        )

        assert (await runtime.labware.get_by_id(plate.id)).orientation == PlateOrientation(turned=True)
        assert await store.get_orientation(plate.id) == PlateOrientation(turned=True)
        await runtime.shutdown()

    async def test_stating_a_new_orientation_where_the_plate_already_is_records_it(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)

        await runtime.labware.edit_location(
            plate.id, "pad1", turned=True, reason="turned by hand", confirm=True,
        )

        assert await store.get_orientation(plate.id) == PlateOrientation(turned=True)
        await runtime.shutdown()

    async def test_a_device_position_refuses_a_plate_stated_turned_and_nothing_is_written(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)

        with pytest.raises(OrientationNotAllowedError, match="would sit turned at shaker1.*which does not allow that"):
            await runtime.labware.edit_location(
                plate.id, "shaker1", turned=True, reason="moved by hand", confirm=True,
            )

        assert store.get_location(plate.id) == "pad1"
        assert await store.get_orientation(plate.id) == PlateOrientation()
        await runtime.shutdown()

    async def test_a_pad_refuses_a_plate_stated_as_held_by_a_side(self) -> None:
        """A site takes a plate the reference way or turned; a side held is a gripper's orientation."""
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)

        with pytest.raises(OrientationStatedForTheOtherKindOfPlaceError, match="Leave held_by out, and say turned"):
            await runtime.labware.edit_location(
                plate.id, "pad2", held_by=PlateSide.ROW_LAST, reason="moved by hand", confirm=True,
            )

        assert store.get_location(plate.id) == "pad1"
        await runtime.shutdown()

    async def test_a_plate_stated_in_a_movers_gripper_by_a_side_is_held_by_it(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)
        gripper = system.transporters[0].gripper_location.position_id

        await runtime.labware.edit_location(plate.id, gripper, held_by=PlateSide.ROW_A, reason="in the jaws", confirm=True)

        assert await store.get_orientation(plate.id) == PlateOrientation.in_a_gripper(PlateSide.ROW_A)
        await runtime.shutdown()

    async def test_held_by_stated_over_rest_for_a_site_is_refused_with_422(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1")
        system, runtime = await _started_runtime(store)

        with answered() as refused:
            await ResetLabwareLocationOperation(runtime).run(ResetLabwareLocationRequest(
                labware_id=plate.id, location="pad2", held_by=PlateSide.COLUMN_1, reason="moved by hand",
            ))

        assert (refused.value.http_status, refused.value.surface_code()) == (422, "validation_error")
        assert store.get_location(plate.id) == "pad1"
        await runtime.shutdown()

    async def test_a_plate_registered_over_rest_into_a_gripper_is_held_by_the_side_stated(self) -> None:
        system, runtime = await _started_runtime(InMemoryLabwareStore())
        gripper = system.transporters[0].gripper_location.position_id

        registered = await RegisterLabwareOperation(runtime).run(RegisterLabwareRequest(
            template_name="plate_96", location=gripper, held_by=PlateSide.COLUMN_LAST,
        ))

        assert (registered.labware.turned, registered.labware.held_by) == (None, PlateSide.COLUMN_LAST)
        await runtime.shutdown()

    async def test_confirming_a_plate_where_it_is_with_no_orientation_records_it_not_turned(self) -> None:
        """A statement that leaves turned out says not turned, even where the record has the plate already."""
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1", PlateOrientation(turned=True))
        system, runtime = await _started_runtime(store)

        await runtime.labware.edit_location(plate.id, "pad1", reason="still there", confirm=True)

        assert (await runtime.labware.get_by_id(plate.id)).orientation == PlateOrientation()
        assert await store.get_orientation(plate.id) == PlateOrientation()
        await runtime.shutdown()

    async def test_restating_a_plate_where_it_is_with_no_orientation_records_it_not_turned(self) -> None:
        store = InMemoryLabwareStore()
        plate = LabwareInstance("plate_1", "96_well")
        await store.register(plate)
        await store.update_location(plate.id, "pad1", PlateOrientation(turned=True))
        system, runtime = await _started_runtime(store)

        await runtime.labware.reset_location(plate.id, "pad1", reason="still there", confirm=True)

        assert (await runtime.labware.get_by_id(plate.id)).orientation == PlateOrientation()
        assert await store.get_orientation(plate.id) == PlateOrientation()
        await runtime.shutdown()
