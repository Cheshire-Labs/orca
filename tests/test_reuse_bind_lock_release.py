"""A reuse bind claims its spot under the spot's lock and lets go of the lock before the slow store write.

The read, the store lookup and the claim are one step, so two binds on one spot share one labware. The store
write after the claim runs outside the lock, so a slow database does not hold up other spawns on the spot.
"""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from orca.resource_models.labware import LabwareInstance
from orca.resource_models.location import Location
from orca.resource_models.plate_pad import PlatePad
from orca.state.contents import LabwareContentsLedger
from orca.state.ops_history import OpsHistory
from orca.runtime.labware_service import LabwareService
from orca.runtime.labware_store import InMemoryLabwareStore
from orca.workflow_models.workflows.executing_workflow import (
    ExecutingWorkflow, ResolvedAcquisition,
)
from tests.memory_activity import memory_ops_store


class _BlockingStore(InMemoryLabwareStore):
    """Wraps InMemoryLabwareStore but blocks `register` on a gate event
    so the test can observe lock state in the middle of the I/O step."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = asyncio.Event()
        self.register_entered = asyncio.Event()

    async def register(
        self, instance: LabwareInstance, execution_id: str | None = None,
    ) -> None:
        self.register_entered.set()
        await self.gate.wait()
        await super().register(instance, execution_id)


def _make_labware_template(name: str) -> Any:
    """Stub template with a create_instance() that returns a fresh
    LabwareInstance carrying the template name."""
    template = MagicMock()
    template.name = name
    template.create_instance = AsyncMock(side_effect=lambda: LabwareInstance(name, "96_well"))
    return template


def _make_thread_template(template_name: str, start_loc: Location) -> Any:
    tt = MagicMock()
    tt.name = "reuse-thread"
    tt.start_reuse_existing = True
    tt.labware_template = _make_labware_template(template_name)
    tt.start_location = start_loc
    tt.start_locations = [start_loc]
    return tt


def _make_system_stub():
    system = MagicMock()
    system.labwares = []
    system.add_labware = lambda lw: system.labwares.append(lw)
    # Reuse-bind finishes through the placement chokepoint (arrived with Arrival.BOUND);
    # awaited, so it must be async on the stub.
    system.labware_placer = MagicMock(
        arrived=AsyncMock(), claim=lambda labware, at: at.initialize_labware(labware),
    )
    # A real ledger: the bound labware gets its opening entry before
    # arrived projects it.
    system.labware_contents = LabwareContentsLedger(OpsHistory(store=memory_ops_store()))
    return system


def _make_executing_workflow_stub(
    system: Any, store: InMemoryLabwareStore,
) -> ExecutingWorkflow:
    """Construct an ExecutingWorkflow with the minimum scaffolding the
    `_resolve_reuse_bind` method touches. We pull the method off the
    class and bind it to a SimpleNamespace-style holder so we don't have
    to spin up the full constructor."""

    class _Holder:
        pass

    holder = _Holder()
    holder._labware_service = LabwareService(store)
    holder._system = system
    holder._workflow = MagicMock(id="exec-test")
    holder._thread_manager = MagicMock(threads=[])
    for name in ("_resolve_reuse_bind", "_labware_standing_on", "_claim", "_finish_the_bind", "_a_free_start"):
        setattr(holder, name, getattr(ExecutingWorkflow, name).__get__(holder, _Holder))
    return holder


async def test_spawn_lock_released_before_store_register() -> None:
    """While the slow store write runs, the spot's lock is already released and the claim already shows."""
    store = _BlockingStore()
    system = _make_system_stub()
    pad = PlatePad("pad1")
    start_loc = Location("pad1", resource=pad)
    template = _make_thread_template("plate_x", start_loc)
    ew = _make_executing_workflow_stub(system, store)

    task = asyncio.create_task(ew._resolve_reuse_bind(template))
    await store.register_entered.wait()

    assert start_loc.spawn_lock.locked() is False, "spawn_lock still held during the slow store.register()"
    assert start_loc.labware is not None
    assert start_loc.labware.template_name == "plate_x"

    # Release the I/O and confirm the task completes cleanly.
    store.gate.set()
    resolved: ResolvedAcquisition = await task
    assert resolved.labware_instance is start_loc.labware
    assert resolved.created_fresh is True


async def test_a_matching_labware_already_on_the_spot_is_bound_without_a_store_write() -> None:
    """The slot already holds a matching instance: it is bound as it stands and nothing is registered."""
    store = _BlockingStore()
    system = _make_system_stub()
    pad = PlatePad("pad1")
    start_loc = Location("pad1", resource=pad)

    existing = LabwareInstance("plate_x", "96_well")
    start_loc.initialize_labware(existing)

    template = _make_thread_template("plate_x", start_loc)
    ew = _make_executing_workflow_stub(system, store)

    # The bind branch returns synchronously without calling store.register.
    resolved = await ew._resolve_reuse_bind(template)

    assert resolved.labware_instance is existing
    assert resolved.created_fresh is False
    # Lock released after the bind returned.
    assert start_loc.spawn_lock.locked() is False
    # No I/O happened on the bind path.
    assert store.register_entered.is_set() is False


class _YieldingStore(InMemoryLabwareStore):
    """A store whose position lookup gives other tasks a turn, as a database round trip does."""

    async def get_by_position(self, position_id: str) -> LabwareInstance | None:
        await asyncio.sleep(0)
        return await super().get_by_position(position_id)


async def test_two_binds_on_one_empty_spot_share_one_labware() -> None:
    """The read, the store lookup and the claim are one step, so a second bind sees the first one's labware."""
    store = _YieldingStore()
    system = _make_system_stub()
    start_loc = Location("pad1", resource=PlatePad("pad1"))
    template = _make_thread_template("plate_x", start_loc)
    first = _make_executing_workflow_stub(system, store)
    second = _make_executing_workflow_stub(system, store)

    one, two = await asyncio.gather(first._resolve_reuse_bind(template), second._resolve_reuse_bind(template))

    assert one is not None and two is not None
    assert one.labware_instance is two.labware_instance is start_loc.labware
