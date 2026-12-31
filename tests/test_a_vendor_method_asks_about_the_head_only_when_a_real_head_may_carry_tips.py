"""A vendor method asks about the head only when a real head may carry tips.

Orca cannot see the tips a vendor method (a Venus method, a VWorks protocol) takes on or off, so it runs one on a
real head only when the record knows that head is empty. Time passing with nobody watching (a restart, a reconnect,
an error pause, a switch to sim) moves no tip, so it never asks on its own. A failed vendor method may have left tips
on, so it does. A simulated head is never asked about unless the record says it carries tips. The check runs just
before each method is sent; a run is never refused at submit, since nothing knows before it runs which heads it uses.
"""

import asyncio
import contextvars
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

import pytest
from cheshire_drivers import CartesianCoordinates as C, Teachpoint
from cheshire_drivers.device_setup import DeviceSetup, RealDriverSetup, VenusProtocols
from cheshire_drivers.protocol_runner_models import RunProtocolRequest
from cheshire_drivers.sims import SimStorageDriver, SimTransporterDriver
from pydantic import JsonValue

import orca.orca as orca
from orca.devices.devices import LiquidHandler, LiquidHandlerProtocol, Storage
from orca.events.event_bus import EventBus
from orca.modes.device_modes import DeviceMode
from orca.modes.run_modes import WorkflowRunMode
from orca.resource_models.device_error import HeadNotReadyError
from orca.resource_models.transporter import Transporter
from orca.resource_models.vendor_protocol_head import why_a_vendor_method_cannot_run
from orca.runtime.status_models import ConnectionCard
from orca.runtime.system_build import Topology
from orca.runtime.system_runtime import SystemRuntime
from orca.sdk.labware import PlateTemplate
from orca.spawn import DISPENSE
from orca.state.mounted import MountedTip, MountedTips
from orca.state.provenance import Provenance
from orca.state.records import ObservationGapCause
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.status_enums import RecoveryDecision
from orca.workflow_models.thread_context import ThreadContext
from tests.device_modes import set_to
from tests.gateway._operator_command import run_operator_command
from tests.memory_activity import memory_ops_store, memory_runtime
from tests.no_devices import NullGatewayRegistry
from tests.real_device_path import the_real_device_path
from tests.recording_handler import RecordingHandler
from tests.runtime.registries.test_device_registry import FakeConnectionSource
from tests.setup_package import package_stores, with_deck_layouts, with_teachpoints, write_deck_layouts, write_teachpoints
from tests.test_deck_resident_reagent_pipetting import ARM_DECK_ENTRY, DECK_CONFIG_PIPETTE
from tests.test_helpers import run_to_quiescence, wait_for_paused_thread, wait_for_runtime_condition

pytestmark = pytest.mark.timeout(60)

_A_TIP = ("tips", "A1")
_UNWATCHED = [
    ObservationGapCause.RUNTIME_RESTART, ObservationGapCause.DEVICE_RECONNECT,
    ObservationGapCause.ERROR_PAUSE, ObservationGapCause.MODE_SWITCHED,
]


class _HandlerWhoseProtocolFailsOnce(RecordingHandler):
    async def run_protocol(self, request: RunProtocolRequest) -> None:
        await super().run_protocol(request)
        if sum(1 for call in self.calls if call.method == "run_protocol") == 1:
            raise RuntimeError("the method stopped with an error")


@dataclass
class _Bench:
    runtime: SystemRuntime
    driver: RecordingHandler

    def protocols_sent(self) -> int:
        return sum(1 for call in self.driver.calls if call.method == "run_protocol")

    async def head(self) -> MountedTips:
        return await self.runtime.system.mounted_tips.of("lh")

    async def state_the_head(self, by_channel: dict[int, tuple[str, str]]) -> None:
        await self.runtime.system.mounted_tips.assert_mounted("lh", by_channel)

    async def run(self, mode: WorkflowRunMode) -> str:
        record = await self.runtime.submit_workflow("protocol_run", mode=mode)
        return record.id

    async def finished(self, run_id: str, mode: WorkflowRunMode) -> bool:
        """The plate went through: a live run then waits for someone to take it off the waste."""
        end = "AWAITING_MANUAL_REMOVE" if mode is WorkflowRunMode.LIVE else "COMPLETED"
        return set((await run_to_quiescence(self.runtime, run_id)).values()) == {end}


async def _by_hand(bench: _Bench, params: dict[str, JsonValue]) -> None:
    """Sent the way a request sends it: in a fresh context, with no run mode set."""
    await contextvars.Context().run(
        asyncio.create_task,
        run_operator_command(the_real_device_path().gateway, bench.runtime, "lh", "run_protocol", params),
    )


def _connected() -> FakeConnectionSource:
    now = datetime.now(timezone.utc)
    advertised = {
        "lh": RecordingHandler.interfaces, "stacker": SimStorageDriver.interfaces,
        "waste": SimStorageDriver.interfaces, "arm": SimTransporterDriver.interfaces,
    }
    return FakeConnectionSource([
        ConnectionCard(
            name=name, client_id="lab-pc", connection_id=f"conn-{name}", last_heartbeat=now,
            advertised_kind="test", advertised_interfaces=interfaces,
        )
        for name, interfaces in advertised.items()
    ], now=now)


@asynccontextmanager
async def _bench(driver: RecordingHandler, setting: DeviceMode) -> AsyncIterator[_Bench]:
    """One plate through one vendor method on `lh`, whose own sim or live setting is `setting`."""
    stores = package_stores()
    the_real_device_path().simulate_with("lh", driver)
    plate = PlateTemplate("plate", labware_type="Cor_Falcon_96_wellplate_340ul_Fb_Black")
    lh = with_deck_layouts(
        LiquidHandler("lh", deck_layout="default"), write_deck_layouts(stores, "lh", {"default": DECK_CONFIG_PIPETTE}),
    )
    set_to(lh, "lh", setting)
    arm = with_teachpoints(Transporter("arm"), write_teachpoints(stores, "arm", [
        Teachpoint("stacker", C(0, 200, 300, 0, 90, 180), orientation="right"),
        Teachpoint(ARM_DECK_ENTRY, C(400, 200, 300, 0, 90, 180), orientation="right"),
        Teachpoint("waste", C(600, 200, 300, 0, 90, 180), orientation="right"),
    ]))

    @orca.action(device=lh, inputs=[plate], deck_positions={plate: "carrier-7-0"})
    async def vendor_method(ctx: ActionContext) -> None:
        """Add buffer with a Venus method."""
        await ctx.device().run_protocol("AddBuffer.hsl", {})

    @orca.method
    async def protocol_method(ctx: MethodContext):
        yield vendor_method

    @orca.thread(labware=plate, start=("stacker", DISPENSE), end="waste")
    async def plate_journey(ctx: ThreadContext):
        yield protocol_method

    @orca.workflow(name="protocol_run")
    def workflow(wf):
        wf.start(plate_journey)

    topology = Topology(
        locations={"stacker": Storage("stacker"), "lh": lh, "waste": Storage("waste")}, transporters=[arm],
    )
    build = await orca.build_system(
        name="One vendor method", workflow=workflow, topology=topology, stores=stores,
        event_bus=EventBus(), ops_history_store=memory_ops_store(),
    )
    runtime = await memory_runtime(
        build.system, event_bus=build.event_bus,
        gateway_registry=NullGatewayRegistry(), connection_source=_connected(),
    )
    await runtime.start()
    try:
        yield _Bench(runtime, driver)
    finally:
        await runtime.shutdown()


def _give_lh_a_real_driver() -> None:
    the_real_device_path().set_up("lh", DeviceSetup(real=RealDriverSetup(type="venus", venus=VenusProtocols())))


def _is_known_empty(head: MountedTips) -> bool:
    return head.provenance is Provenance.KNOWN and not head.by_channel and not head.head96


_TIP = MountedTip("tips", "A1", channel_is_inferred=False)


@pytest.mark.parametrize("head, mode, why", [
    (MountedTips({}, Provenance.KNOWN), WorkflowRunMode.LIVE, None),
    (MountedTips({}, Provenance.UNKNOWN), WorkflowRunMode.LIVE, "nothing has ever stated what it carries"),
    (MountedTips({0: _TIP}, Provenance.KNOWN), WorkflowRunMode.LIVE, "the record says tips are on it"),
    (MountedTips({}, Provenance.KNOWN, head96={0: _TIP}), WorkflowRunMode.LIVE, "the record says tips are on it"),
    *[(MountedTips({}, Provenance.STALE, frozenset({cause})), WorkflowRunMode.LIVE, None) for cause in _UNWATCHED],
    (
        MountedTips({}, Provenance.STALE, frozenset({ObservationGapCause.OPERATIONS_DROPPED})), WorkflowRunMode.LIVE,
        "a stop, a timeout or a failure cut a command off at the device",
    ),
    (MountedTips({}, Provenance.UNKNOWN), WorkflowRunMode.SIM, None),
    (MountedTips({}, Provenance.UNKNOWN), WorkflowRunMode.CHECK_RUN, None),
    (MountedTips({}, Provenance.STALE, frozenset({ObservationGapCause.OPERATIONS_DROPPED})), WorkflowRunMode.SIM, None),
    (MountedTips({0: _TIP}, Provenance.KNOWN), WorkflowRunMode.SIM, "the record says tips are on it"),
    (MountedTips({0: _TIP}, Provenance.KNOWN), WorkflowRunMode.CHECK_RUN, "the record says tips are on it"),
])
def test_the_rule_asks_about_time_passing_never_and_about_a_simulated_head_only_when_it_carries_tips(
    head: MountedTips, mode: WorkflowRunMode, why: str | None,
) -> None:
    assert why_a_vendor_method_cannot_run(head, mode) == why


@pytest.mark.asyncio
@pytest.mark.slow
async def test_a_live_head_known_empty_runs_the_method_and_stays_empty() -> None:
    async with _bench(RecordingHandler(), DeviceMode.LIVE) as bench:
        await bench.state_the_head({})
        run_id = await bench.run(WorkflowRunMode.LIVE)

        assert await bench.finished(run_id, WorkflowRunMode.LIVE)
        assert bench.protocols_sent() == 1
        assert _is_known_empty(await bench.head())


@pytest.mark.asyncio
async def test_a_live_run_on_a_head_nobody_has_stated_stops_before_the_method_is_sent() -> None:
    async with _bench(RecordingHandler(), DeviceMode.LIVE) as bench:
        run_id = await bench.run(WorkflowRunMode.LIVE)

        paused = await wait_for_paused_thread(bench.runtime, run_id)
        assert "nothing has ever stated what it carries" in str(paused.last_error)
        assert "orca device set-mounted-tips lh" in str(paused.last_error)
        assert bench.protocols_sent() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("channels, head96", [({0: _A_TIP}, {}), ({}, {0: _A_TIP})])
async def test_tips_on_either_head_stop_a_live_run_before_the_method_is_sent(
    channels: dict[int, tuple[str, str]], head96: dict[int, tuple[str, str]],
) -> None:
    async with _bench(RecordingHandler(), DeviceMode.LIVE) as bench:
        await bench.runtime.system.mounted_tips.assert_mounted("lh", channels, head96)
        run_id = await bench.run(WorkflowRunMode.LIVE)

        paused = await wait_for_paused_thread(bench.runtime, run_id)
        assert "the record says tips are on it" in str(paused.last_error)
        assert bench.protocols_sent() == 0


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.parametrize("cause", _UNWATCHED)
async def test_time_passing_with_nobody_watching_does_not_ask_about_a_head_known_empty(
    cause: ObservationGapCause,
) -> None:
    async with _bench(RecordingHandler(), DeviceMode.LIVE) as bench:
        await bench.state_the_head({})
        await bench.runtime.system.mounted_tips.note_observation_gap("lh", cause)
        assert (await bench.head()).provenance is Provenance.STALE

        run_id = await bench.run(WorkflowRunMode.LIVE)

        assert await bench.finished(run_id, WorkflowRunMode.LIVE)
        assert bench.protocols_sent() == 1


@pytest.mark.asyncio
@pytest.mark.slow
async def test_a_failed_vendor_method_leaves_the_head_in_doubt_and_retry_asks_first() -> None:
    async with _bench(_HandlerWhoseProtocolFailsOnce(), DeviceMode.LIVE) as bench:
        await bench.state_the_head({})
        run_id = await bench.run(WorkflowRunMode.LIVE)
        paused = await wait_for_paused_thread(bench.runtime, run_id)
        head = await bench.head()
        assert head.provenance is Provenance.STALE
        assert ObservationGapCause.OPERATIONS_DROPPED in head.gaps
        await the_real_device_path().gateway.controller.clear_fault("lh")

        bench.runtime.recover_thread(run_id, paused.id, RecoveryDecision.RETRY)
        await wait_for_runtime_condition(
            bench.runtime,
            lambda: "a stop, a timeout or a failure cut a command off at the device" in str(
                bench.runtime.list_threads(run_id)[0].last_error),
            message="RETRY stopped by the head check",
        )
        assert bench.protocols_sent() == 1, "RETRY on a head in doubt does not send the method"

        await bench.state_the_head({})
        bench.runtime.recover_thread(run_id, paused.id, RecoveryDecision.RETRY)
        assert await bench.finished(run_id, WorkflowRunMode.LIVE)
        assert bench.protocols_sent() == 2


@pytest.mark.asyncio
async def test_a_switch_to_live_puts_the_head_in_doubt_because_sim_runs_write_the_same_record() -> None:
    async with _bench(RecordingHandler(), DeviceMode.SIM) as bench:
        await bench.state_the_head({})
        _give_lh_a_real_driver()

        await bench.runtime.switch_device_mode("lh", DeviceMode.LIVE, confirm=True)

        assert ObservationGapCause.SWITCHED_TO_LIVE in (await bench.head()).gaps
        assert why_a_vendor_method_cannot_run(await bench.head(), WorkflowRunMode.LIVE) == (
            "it was switched to live, and a sim run may have changed the record"
        )


@pytest.mark.asyncio
async def test_a_switch_to_sim_leaves_the_head_only_unwatched() -> None:
    async with _bench(RecordingHandler(), DeviceMode.LIVE) as bench:
        await bench.state_the_head({})
        _give_lh_a_real_driver()

        await bench.runtime.switch_device_mode("lh", DeviceMode.SIM, confirm=True)

        assert (await bench.head()).gaps == {ObservationGapCause.MODE_SWITCHED}


@pytest.mark.asyncio
async def test_a_failed_vendor_method_puts_both_heads_in_doubt() -> None:
    async with _bench(RecordingHandler(), DeviceMode.LIVE) as bench:
        await bench.runtime.system.mounted_tips.assert_mounted("lh", {}, {})
        await bench.runtime.system.note_no_answer("lh", None, [], "run_protocol")

        head = await bench.head()
        assert head.provenance is Provenance.STALE
        assert head.gaps == frozenset({ObservationGapCause.OPERATIONS_DROPPED})


@pytest.mark.asyncio
async def test_a_method_sent_by_hand_to_a_live_head_is_held_to_the_same_rule() -> None:
    async with _bench(RecordingHandler(), DeviceMode.LIVE) as bench:
        params: dict[str, JsonValue] = {"protocol_filepath": "AddBuffer.hsl", "params": {}}

        with pytest.raises(HeadNotReadyError) as refused:
            await _by_hand(bench, params)
        assert "nothing has ever stated what it carries" in str(refused.value)
        assert bench.protocols_sent() == 0
        await bench.state_the_head({})
        await _by_hand(bench, params)
        assert bench.protocols_sent() == 1


@pytest.mark.asyncio
@pytest.mark.slow
async def test_a_method_sent_by_hand_while_a_sim_run_is_active_is_sent_in_sim_and_not_asked() -> None:
    async with _bench(_HandlerWhoseProtocolFailsOnce(), DeviceMode.LIVE) as bench:
        run_id = await bench.run(WorkflowRunMode.SIM)
        await wait_for_paused_thread(bench.runtime, run_id)
        await the_real_device_path().gateway.controller.clear_fault("lh")

        await _by_hand(bench, {"protocol_filepath": "AddBuffer.hsl", "params": {}})

        assert bench.protocols_sent() == 2


@pytest.mark.asyncio
async def test_a_method_sent_by_hand_to_a_simulated_head_nobody_has_stated_runs() -> None:
    async with _bench(RecordingHandler(), DeviceMode.SIM) as bench:
        gateway = the_real_device_path().gateway
        params: dict[str, JsonValue] = {"protocol_filepath": "AddBuffer.hsl", "params": {}}

        await run_operator_command(gateway, bench.runtime, "lh", "run_protocol", params)

        assert bench.protocols_sent() == 1
        assert (await bench.head()).provenance is Provenance.UNKNOWN, "a simulated method states nothing"


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.parametrize("mode, setting", [
    (WorkflowRunMode.CHECK_RUN, DeviceMode.SIM),
    (WorkflowRunMode.CHECK_RUN, DeviceMode.LIVE),
    (WorkflowRunMode.LIVE, DeviceMode.SIM),
])
async def test_a_simulated_head_nobody_has_stated_runs_the_method(mode: WorkflowRunMode, setting: DeviceMode) -> None:
    async with _bench(RecordingHandler(), setting) as bench:
        run_id = await bench.run(mode)

        assert await bench.finished(run_id, mode)
        assert bench.protocols_sent() == 1
        assert (await bench.head()).provenance is Provenance.UNKNOWN


@pytest.mark.asyncio
async def test_a_check_run_on_a_head_the_record_says_carries_tips_is_accepted_and_stops_before_the_method() -> None:
    async with _bench(RecordingHandler(), DeviceMode.SIM) as bench:
        await bench.state_the_head({0: _A_TIP})
        run_id = await bench.run(WorkflowRunMode.CHECK_RUN)

        paused = await wait_for_paused_thread(bench.runtime, run_id)
        assert "the record says tips are on it" in str(paused.last_error)
        assert bench.protocols_sent() == 0


@pytest.mark.asyncio
async def test_a_restart_does_not_ask_about_a_protocol_only_handlers_head_known_empty() -> None:
    stores = package_stores()
    plate = PlateTemplate("plate", labware_type="Cor_Falcon_96_wellplate_340ul_Fb_Black")
    bravo = LiquidHandlerProtocol("bravo", site_names=["site"])
    set_to(bravo, "bravo", DeviceMode.LIVE)
    arm = with_teachpoints(Transporter("arm"), write_teachpoints(stores, "arm", [
        Teachpoint("stacker", C(0, 200, 300, 0, 90, 180), orientation="right"),
        Teachpoint("bravo/site", C(400, 200, 300, 0, 90, 180), orientation="right"),
        Teachpoint("waste", C(600, 200, 300, 0, 90, 180), orientation="right"),
    ]))

    @orca.action(device=bravo, inputs=[plate])
    async def vendor_method(ctx: ActionContext) -> None:
        """Wash with a VWorks protocol."""
        await ctx.device().run_protocol("Wash.pro", {})

    @orca.method
    async def protocol_method(ctx: MethodContext):
        yield vendor_method

    @orca.thread(labware=plate, start=("stacker", DISPENSE), end="waste")
    async def plate_journey(ctx: ThreadContext):
        yield protocol_method

    @orca.workflow(name="bravo_run")
    def workflow(wf):
        wf.start(plate_journey)

    topology = Topology(
        locations={"stacker": Storage("stacker"), "bravo": bravo, "waste": Storage("waste")}, transporters=[arm],
    )
    build = await orca.build_system(
        name="One protocol-only handler", workflow=workflow, topology=topology, stores=stores,
        event_bus=EventBus(), ops_history_store=memory_ops_store(),
    )
    await build.system.mounted_tips.assert_mounted("bravo", {})
    runtime = await memory_runtime(build.system, event_bus=build.event_bus)
    await runtime.start()
    try:
        head = await build.system.mounted_tips.of("bravo")
        assert head.provenance is Provenance.STALE
        assert why_a_vendor_method_cannot_run(head, WorkflowRunMode.LIVE) is None
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_a_check_run_stopped_for_the_head_says_to_start_it_again_and_a_live_run_says_to_retry() -> None:
    async with _bench(RecordingHandler(), DeviceMode.SIM) as bench:
        await bench.state_the_head({0: _A_TIP})
        check_run = await bench.run(WorkflowRunMode.CHECK_RUN)
        assert "abort that run and start it again" in str((await wait_for_paused_thread(bench.runtime, check_run)).last_error)

    async with _bench(RecordingHandler(), DeviceMode.LIVE) as bench:
        await bench.state_the_head({0: _A_TIP})
        live_run = await bench.run(WorkflowRunMode.LIVE)
        assert "start it again" not in str((await wait_for_paused_thread(bench.runtime, live_run)).last_error)
