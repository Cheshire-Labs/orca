"""Brings every device and transporter up before a run, once per world, and says which devices a run cannot use."""

import asyncio
from typing import Awaitable, Callable, Mapping

from cheshire_drivers import DeckLayoutConfig
from orca.devices.devices import LiquidHandler
from orca.device_commands.device_fault import DeviceFault
from orca.device_commands.exceptions import CommandNotSavedError, DeviceFaultedError
from orca.modes.run_modes import WorkflowRunMode, current_run_mode
from orca.resource_models.command_effects import SystemCommandPipeline
from orca.resource_models.devices import Device
from orca.resource_models.resource_registry import IResourceRegistry
from orca.resource_models.resources import IInitializable, IModeAware
from orca.resource_models.transporter_base import TransporterBase
from orca.system.device_worlds import DeviceWorlds
from orca.system.errors import DeviceInitializationError, DevicesNotReadyError

SaveEngineCommand = Callable[[str, str, str], Awaitable[None]]
"""Save an engine command a device ran: device name, command, argument text."""

DeckWorldLayout = Callable[[LiquidHandler], Awaitable[DeckLayoutConfig | None]]
"""The layout a handler's driver world holds, laid out the first time; None when it declares none."""


class DeviceBringUp:
    """Brings devices up for a run, a mode switch or a reconnect, and refuses a run whose devices cannot come up."""

    def __init__(
        self,
        resource_registry: IResourceRegistry,
        device_worlds: DeviceWorlds,
        command_pipeline: SystemCommandPipeline,
        save_engine_command: SaveEngineCommand,
        deck_world_layout: DeckWorldLayout,
    ) -> None:
        self._resources = resource_registry
        self._device_worlds = device_worlds
        self._command_pipeline = command_pipeline
        self._save_engine_command = save_engine_command
        self._deck_world_layout = deck_world_layout
        # Lazy first-thread-touch device init, per run mode: see `ensure_runtime_initialized`.
        self._lazy_init_done: set[WorkflowRunMode] = set()
        self._initialized_worlds: set[tuple[str, WorkflowRunMode]] = set()
        self._lazy_init_lock = asyncio.Lock()
        self._fault_of: Callable[[str], DeviceFault | None] = lambda _name: None

    async def ensure_runtime_initialized(self) -> None:
        """Bring up every device and transporter once per run mode, for an entrypoint that seeded `current_run_mode`.

        A sim or live run is brought up at submit by `bring_up_for_a_run`, so this is usually a no-op by the time
        `SystemRuntime._run_workflow` calls it. The first call under a mode lays out each liquid handler's deck and
        initializes each fresh device world; later calls under that mode return at once.

        Done-ness is per world, not per process: orca-client swaps backends per stamped effective mode, so a SIM run
        must not satisfy a later LIVE run. The walk survives partial failure: the mode is marked done only when the
        whole walk succeeds, a freshly configured world keeps its reconcile obligation until a reconcile completes,
        and each device world is marked initialized on its own, so a retry re-initializes only what failed.

        Lock-guarded, so two tasks entering together walk once. Reads outside a seeded context raise LookupError.
        """
        await self._bring_up({})

    def read_faults_from(self, fault_of: Callable[[str], DeviceFault | None]) -> None:
        """Where a bring-up reads a device's standing fault. A faulted device is not brought up, so its fault stands."""
        self._fault_of = fault_of

    async def bring_up_for_a_run(self, unreachable: Mapping[str, str]) -> list[DeviceInitializationError]:
        """Bring up every device and every transporter before a fresh run is accepted.

        A transporter on no route the workflow declares comes up too (owner, 2026-11-13), so an arm with no
        orca-client refuses the run at its start, not at its first pick. `unreachable` names devices whose
        orca-client is not connected, and why; they count as not coming up. Each reachable device's world that owes
        a rebuild is rebuilt here, so a world that cannot be rebuilt refuses the run like a device that did not
        come up. Offline pool members are tried again,
        so one that came back is used. A device with a fault standing is not brought up: a clean initialize would
        clear the fault, and only an operator who looked or a recovery decision may. It counts as not coming up.
        Raises DevicesNotReadyError; returns the failures it tolerated because another device in the pool came up.
        """
        held = {f.device_name for f in self._faulted_failures()}
        if held or any(d.is_offline for d in self._resources.devices):
            self._lazy_init_done.clear()
        tolerated = await self._bring_up(unreachable)
        failures: list[DeviceInitializationError] = []
        for device in self._device_worlds.devices():
            if device.name in unreachable or device.name in held or (isinstance(device, Device) and device.is_offline):
                continue
            try:
                await self._device_worlds.bring_up_to_date(device.name)
            except CommandNotSavedError:
                raise
            except Exception as exc:
                failures.append(DeviceInitializationError(device.name, exc))
        # The pool check marks every device online or offline from the failures it is given, so it gets them all.
        return self._refuse_unless_each_device_or_pool_came_up(tolerated + failures) if failures else tolerated

    def _faulted_failures(self) -> list[DeviceInitializationError]:
        return [
            DeviceInitializationError(resource.name, DeviceFaultedError(fault.describe(), fault))
            for resource in self._resources.resources
            if isinstance(resource, IInitializable) and (fault := self._fault_of(resource.name)) is not None
        ]

    async def _bring_up(self, unreachable: Mapping[str, str]) -> list[DeviceInitializationError]:
        mode = current_run_mode.get()
        if mode in self._lazy_init_done:
            return []
        async with self._lazy_init_lock:
            if mode in self._lazy_init_done:
                return []
            failures = [
                DeviceInitializationError(name, ConnectionError(why))
                for name, why in unreachable.items()
                if self._brought_up_by_the_walk(name)
            ]
            faulted = [f for f in self._faulted_failures() if f.device_name not in unreachable]
            held = {f.device_name for f in faulted}
            for resource in self._resources.resources:
                if isinstance(resource, LiquidHandler) and resource.name not in unreachable and resource.name not in held:
                    try:
                        await self._lay_out_deck_world(resource)
                    except CommandNotSavedError:
                        raise
                    except Exception as exc:
                        failures.append(DeviceInitializationError(resource.name, exc))
            failed = {f.device_name for f in failures} | held
            failures += await self._initialize_fresh_worlds(skip=failed)
            tolerated = self._refuse_unless_each_device_or_pool_came_up(failures + faulted)
            if not held:
                # A held device still owes its bring-up, so the next walk tries it again once its fault is cleared.
                self._lazy_init_done.add(mode)
            return tolerated

    def _brought_up_by_the_walk(self, name: str) -> bool:
        """Every device and every transporter comes up."""
        return self._resources.has_resource(name) and isinstance(self._resources.get_resource(name), IInitializable)

    async def _lay_out_deck_world(self, device: LiquidHandler) -> None:
        if await self._deck_world_layout(device) is None:
            return
        await self._device_worlds.bring_up_to_date(device.name)

    def _refuse_unless_each_device_or_pool_came_up(
        self, failures: list[DeviceInitializationError],
    ) -> list[DeviceInitializationError]:
        """A failed device is tolerated only in pools of several devices, each with a member that came up.

        Tolerated devices are marked offline, so a running pool waits for its other members instead of using them.
        Returns the tolerated failures; raises DevicesNotReadyError for the rest.
        """
        failed = {f.device_name for f in failures}
        refused = self._refused_unless_a_pool_covers(failed)
        for device in self._resources.devices:
            device.mark_offline(device.name in failed - refused)
        if refused:
            raise DevicesNotReadyError([f for f in failures if f.device_name in refused])
        return failures

    def _refused_unless_a_pool_covers(self, failed: set[str]) -> set[str]:
        """The failed devices not covered by a pool of several devices with a member that did not fail."""
        pooled: set[str] = set()
        refused: set[str] = set()
        for pool in self._resources.resource_pools:
            members = {r.name for r in pool.resources}
            if len(members) < 2:
                continue
            pooled |= members
            if members <= failed:
                refused |= members
        return refused | (failed - pooled)

    def refuse_a_join_unless_its_devices_are_reachable(self, unreachable: Mapping[str, str]) -> None:
        failures = [
            DeviceInitializationError(name, ConnectionError(why))
            for name, why in unreachable.items()
            if self._brought_up_by_the_walk(name)
        ]
        refused = self._refused_unless_a_pool_covers({f.device_name for f in failures})
        if refused:
            raise DevicesNotReadyError([f for f in failures if f.device_name in refused])

    async def _initialize_fresh_worlds(self, skip: set[str] | None = None) -> list[DeviceInitializationError]:
        """Initialize each device's resolved world exactly once.

        A world is keyed by mode because orca-client swaps backends per stamped mode: SIM and LIVE are different
        instruments behind the one driver. Successes are marked per world, so a retry after a partial failure only
        re-initializes the devices that failed (initialize takes the device's session and resets its tracking).
        """
        pending: list[tuple[tuple[str, WorkflowRunMode], IInitializable]] = []
        for resource in self._resources.resources:
            if not isinstance(resource, IInitializable):
                continue
            if skip is not None and resource.name in skip:
                continue
            world = await self._uninitialized_world(resource.name, resource)
            if world is not None:
                pending.append((world, resource))
        return await self._initialize_worlds(pending)

    async def _uninitialized_world(
        self, name: str, resource: IInitializable,
    ) -> tuple[str, WorkflowRunMode] | None:
        """The world this resource resolves to, or None when it needs no bring-up there."""
        resolved = (
            await resource.effective_mode() if isinstance(resource, IModeAware)
            else current_run_mode.get()
        )
        world = (name, resolved)
        return None if world in self._initialized_worlds else world

    async def _initialize_worlds(
        self, pending: list[tuple[tuple[str, WorkflowRunMode], IInitializable]],
    ) -> list[DeviceInitializationError]:
        results = await asyncio.gather(
            *(self._initialize_and_save(world[0], resource) for world, resource in pending),
            return_exceptions=True,
        )
        failures: list[DeviceInitializationError] = []
        not_saved: list[CommandNotSavedError] = []
        for (world, _), result in zip(pending, results):
            if isinstance(result, CommandNotSavedError):
                # It came up; only the record of it is missing, so it is not brought up again.
                self._initialized_worlds.add(world)
                not_saved.append(result)
            elif isinstance(result, BaseException):
                failures.append(DeviceInitializationError(world[0], result))
            else:
                self._initialized_worlds.add(world)
        if not_saved:
            raise not_saved[0]
        return failures

    async def _initialize_and_save(self, device_name: str, resource: IInitializable) -> None:
        """A bring-up is saved like every engine command: under the run that brought the device up, if one did."""
        await self._command_pipeline.run_engine_command(
            device_name, "initialize", resource.initialize,
            lambda: self._save_engine_command(device_name, "initialize", "()"), carries_out=None,
        )

    def device_in_use_by(self, device_name: str) -> str | None:
        resource = self._resources.get_resource(device_name)
        if not isinstance(resource, Device | TransporterBase):
            return None
        if resource.lock.locked():
            return resource.lock.wait_subject
        if resource.under_external_control:
            return f"{device_name} is under external control"
        return None

    async def bring_up_device(self, device_name: str) -> None:
        resource = self._resources.get_resource(device_name)
        async with self._lazy_init_lock:
            if isinstance(resource, LiquidHandler):
                await resource.invalidate_deck_world_in_force()
                await self._lay_out_deck_world(resource)
            if not isinstance(resource, IInitializable):
                return
            world = await self._uninitialized_world(device_name, resource)
            if world is None:
                return
            if isinstance(resource, Device | TransporterBase):
                async with resource.lock.held_for("bring-up after a mode switch"):
                    failures = await self._initialize_worlds([(world, resource)])
            else:
                failures = await self._initialize_worlds([(world, resource)])
        if failures:
            raise failures[0]

    def forget_bringup(self, device_name: str) -> None:
        """Drop the record that this device's worlds were brought up.

        The device bridge that answered those bring-ups rebuilt its drivers, so
        what succeeded no longer exists. Nothing re-checks a device before each
        command the way a pick re-checks the arm, so the next walk is where its
        recovery has to land, and the scope gate has to let that walk run:
        `_lazy_init_done` short-circuits before anything looks at a world.
        Other devices keep their record, so only this one comes up again.
        """
        remaining = {
            world for world in self._initialized_worlds if world[0] != device_name
        }
        if remaining == self._initialized_worlds:
            return
        self._initialized_worlds = remaining
        self._lazy_init_done.clear()
