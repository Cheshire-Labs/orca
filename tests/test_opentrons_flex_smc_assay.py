"""Tests for the Opentrons Flex SMC assay example (examples/opentrons_flex_smc).

This assay authors real inline liquid-handler methods pushed to the driver via
PyLabRobot across an Opentrons Flex pair (flex_1 capture/detection, flex_2
elution/neutralize). It is the Hamilton SMC assay re-instrumented onto Flexes:
the chemistry is identical, only the deck model changes. The whole 96-well
plate is processed,
every liquid-handler step is an 8-channel transfer looped over all 12 columns,
reagents are deck-resident troughs, and up to four assay plates pool into the
384-well read plate (this single-plate run writes the read plate's quadrant 0).

The point of running on a Flex is tip-box transit: the SMC assay routes a fresh
tip box per pipetting action, which a Hamilton (human-loaded rail-carrier tips)
cannot do. The DDR arm drops each transit labware at one of the Flex's two
handoff slots and the Flex's internal gripper relays it to the working slot the
action names -- ``test_transit_relays_through_a_handoff_slot`` pins that path.

The full assay runs ONCE per module (`flex_run` fixture) with a ThreadRecorder
attached (a read-only observer). The pipetting operations are
read back from ``system.ops_history`` -- the ISystem-owned single source of truth
that every tracked device writes to via its operation interpreter, driver-agnostic.
Individual tests assert:

1. deck-site derivation (fast, structural);
2. every thread's method sequence is exactly right;
3. every labware's physical journey is correct start-to-end;
4. each Flex executes the exact inline pipetting the assay calls for --
   the ordered per-reagent transfer blocks, each spanning all 12 columns at 8
   channels and the declared volume -- never a protocol string;
5. the tracked well volumes match the recipe across the whole 96-well plate (bead
   draw-down, read-plate fill, neutralization-plate net-zero).

Expected values are derived from the assay recipe (see the workflow
docstring), not merely from whatever the run emitted, so the tests fail
loudly if a step regresses into a plausible-but-wrong shape.
"""

import asyncio
from collections import Counter
from dataclasses import dataclass

import pytest

from tests.real_device_path import on_its_own_device_path

from tests.example_builds import package_setup_stores, OPENTRONS_FLEX_SMC_WORKFLOW as WORKFLOW_NAME, build_opentrons_flex_smc

from tests.thread_recorder import ThreadRecorder
from orca.state.records import (
    AspirateDetails,
    DeviceOperation,
    DispenseDetails,
    OperationRecord,
)
from orca.modes.run_modes import WorkflowRunMode
from tests.test_helpers import assert_translator_carriage_pairs, named_for_template, template_of
from tests.memory_activity import close_memory_activity, memory_runtime

# The system build must reach every position these runs touch.
pytestmark = pytest.mark.positions_bound_by_the_build


# Deck-resident reagents (LEAVE_IN_PLACE) by template -> trough slot: beads +
# detection on flex_1's reagent slots, elution Buffer B + Buffer D on flex_2's.
_FLEX_1_RESIDENTS = {
    "bead_reservoir": "flex_1/B1-slot",
    "detection_reservoir": "flex_1/B2-slot",
}
_FLEX_2_RESIDENTS = {
    "buffer_b_reservoir": "flex_2/B3-slot",
    "buffer_d_reservoir": "flex_2/D3-slot",
}
_RESIDENT_SITES = {**_FLEX_1_RESIDENTS, **_FLEX_2_RESIDENTS}

# The two handoff slots per Flex (the DDR arm's taught entry points); the internal
# gripper relays labware from here to the working slots below.
_HANDOFF_SLOTS = {"D1-slot", "D2-slot"}

# Assay working slots per Flex (non-handoff sites the actions place labware at).
_FLEX_1_WORKING = {
    "flex_1/C1-slot", "flex_1/C2-slot", "flex_1/A1-slot", "flex_1/A2-slot",
    "flex_1/B3-slot", "flex_1/B1-slot", "flex_1/B2-slot",
}
_FLEX_2_WORKING = {
    "flex_2/C1-slot", "flex_2/C2-slot", "flex_2/C3-slot", "flex_2/A1-slot",
    "flex_2/A2-slot", "flex_2/B1-slot", "flex_2/B2-slot", "flex_2/B3-slot",
    "flex_2/D3-slot",
}

# One tip rack per pipetting action; each rack's thread runs delid then its one
# consuming method.
_TIP_CONSUMERS = {
    "tips_sample": "target_capture",
    "tips_beads": "target_capture",
    "tips_detection": "add_detection_antibody",
    "tips_read": "transfer_to_read_plate",
    "tips_buffer_b": "add_elution_buffer_b",
    "tips_buffer_d": "neutralize_and_transfer",
    "tips_eluate": "neutralize_and_transfer",
}


@dataclass
class FlexRun:
    recorder: ThreadRecorder
    all_ops: list[OperationRecord]


async def _run_flex() -> FlexRun:
    build = await build_opentrons_flex_smc()
    runtime = await memory_runtime(build.system, event_bus=build.event_bus, package_setup=package_setup_stores("examples.opentrons_flex_smc"))
    recorder = ThreadRecorder()
    runtime.register_plugin(recorder)

    template = build.system.get_workflow_template(WORKFLOW_NAME)
    await runtime.start()
    submission = await runtime.submit(template, mode=WorkflowRunMode.CHECK_RUN)
    final = await asyncio.wait_for(runtime.wait_for_execution(submission), timeout=300.0)
    assert final.status == "completed", f"assay did not complete: {final.status}: {final.error}"

    history = build.system.ops_history.for_execution(submission.execution_id)
    all_ops = await history.all_operations()
    await runtime.shutdown()
    await close_memory_activity()

    return FlexRun(recorder, all_ops)


@pytest.fixture(scope="module")
def flex_run() -> FlexRun:
    return asyncio.run(on_its_own_device_path(_run_flex))


async def test_deck_sites_are_derived() -> None:
    """Both Flex deck configs derive their 11 flat slot sites; the two arm-taught
    handoff slots are ordinary sites and every reagent's resident slot exists."""
    build = await build_opentrons_flex_smc()

    system_map = build.system.system_map
    for flex_name, residents, working in (
        ("flex_1", _FLEX_1_RESIDENTS, _FLEX_1_WORKING),
        ("flex_2", _FLEX_2_RESIDENTS, _FLEX_2_WORKING),
    ):
        # Every deck site is an equal flat node (handoff-ness is derived from what
        # the arm teaches), so all slot sites are addressable.
        sites = {site.position_id for site in system_map.sites_of(flex_name)}
        assert working <= sites, f"{flex_name} missing working slots: {working - sites}"
        # The arm-taught entry (handoff) slots are ordinary deck sites too.
        assert f"{flex_name}/D1-slot" in sites
        assert f"{flex_name}/D2-slot" in sites
        for site in residents.values():
            assert site in sites, f"resident anchor {site} is not a deck site"


async def test_translators_declare_single_carriage() -> None:
    """Drift guard: the translators must come up on ``SimTranslatorDriver`` so
    the reservation layer gets the one-carriage exclusion groups. A factory
    change that silently hands them the generic arm sim re-arms the N=6
    head-on livelock without failing any unit test."""
    build = await build_opentrons_flex_smc()
    assert_translator_carriage_pairs(build.system.system_map)


@pytest.mark.slow
@pytest.mark.timeout(300)
class TestOpentronsFlexSmcAssay:

    def _thread_methods(self, run: FlexRun, prefix: str) -> list[list[str]]:
        snaps = run.recorder.completed_methods
        return [
            methods for tid, methods in snaps.items()
            if run.recorder.thread_names.get(tid, "").startswith(prefix)
        ]

    def test_method_sequences_are_exact(self, flex_run: FlexRun) -> None:
        """Each thread runs exactly its expected method sequence, in order -- the
        assay step-for-step: capture -> 2 h -> spin -> wash -> detection -> 1 h ->
        wash -> 90 s shake -> final aspiration -> elution -> 10 min -> pellet ->
        neutralize + transfer."""
        run = flex_run

        assert self._thread_methods(run, "plate_1") == [[
            "target_capture", "incubate_2hrs", "post_capture_spin", "post_capture_wash",
            "add_detection_antibody", "incubate_1hr", "post_detection_wash",
            "post_detection_shake", "final_aspiration", "add_elution_buffer_b",
            "incubate_10min", "magnetic_pellet", "neutralize_and_transfer",
        ]]

        assert self._thread_methods(run, "sample_plate") == [["delid", "target_capture"]]

        assert self._thread_methods(run, "neut_plate") == [[
            "neutralize_and_transfer", "neutralize_shake", "centrifuge_neut",
            "transfer_to_read_plate",
        ]]

        assert self._thread_methods(run, "final_plate") == [[
            "transfer_to_read_plate", "centrifuge", "read",
        ]]

        # One tip rack per pipetting action: delid then its one consuming method.
        for tip_name, method in _TIP_CONSUMERS.items():
            assert self._thread_methods(run, tip_name) == [["delid", method]], (
                f"{tip_name} tip rack should run [delid, {method}]"
            )

        # Each deck-resident reagent is offered to exactly its one consuming method.
        assert self._thread_methods(run, "bead_reservoir") == [["target_capture"]]
        assert self._thread_methods(run, "detection_reservoir") == [["add_detection_antibody"]]
        assert self._thread_methods(run, "buffer_b_reservoir") == [["add_elution_buffer_b"]]
        assert self._thread_methods(run, "buffer_d_reservoir") == [["neutralize_and_transfer"]]

    def test_labware_journeys(self, flex_run: FlexRun) -> None:
        """Every labware follows its expected physical journey; residents stay put.

        The assay plate must reach flex_1 (capture/detection) before flex_2
        (elution/neutralize) -- an ordering guard so a step swap can't pass.
        """
        run = flex_run
        journeys = run.recorder.completed_journeys

        def paths(prefix: str) -> list[list[str]]:
            return [
                j for tid, j in journeys.items()
                if run.recorder.thread_names.get(tid, "").startswith(prefix)
            ]

        def devices_of(journey: list[str]) -> set[str]:
            return {loc.split("/")[0] for loc in journey}

        def assert_visits(journey: list[str], expected: list[str], label: str) -> None:
            visited = devices_of(journey)
            for dev in expected:
                assert dev in visited, f"{label} never visited {dev}: {' -> '.join(journey)}"

        counts: Counter[str] = Counter()
        for tid in run.recorder.thread_names:
            counts[run.recorder.thread_names[tid].rsplit("-", 1)[0]] += 1
        assert counts["plate_1"] == 1
        assert counts["sample_plate"] == 1
        assert counts["neut_plate"] == 1
        assert counts["final_plate"] == 1
        for tip_name in _TIP_CONSUMERS:
            assert counts[tip_name] == 1, f"expected one {tip_name} rack, got {counts[tip_name]}"

        # Assay plate: drives the whole run across BOTH Flexes and both corridors.
        (plate_1,) = paths("plate_1")
        assert plate_1[0] == "stacker_3/slot"
        assert plate_1[-1] == "waste_1/slot"
        assert_visits(plate_1, [
            "flex_1", "flex_2", "biotek_1", "biotek_2", "centrifuge",
            "translator_1_start", "translator_1_end", "translator_2_start", "translator_2_end",
        ], "plate_1")
        assert any(d.startswith("shaker_") for d in devices_of(plate_1)), "plate_1 never shook"
        plate_devices = [loc.split("/")[0] for loc in plate_1]
        assert plate_devices.index("flex_1") < plate_devices.index("flex_2"), (
            f"plate_1 reached flex_2 before flex_1: {' -> '.join(plate_1)}"
        )

        (sample,) = paths("sample_plate")
        assert sample[0] == "stacker_1/slot"
        assert sample[-1] == "stacker_2/slot"
        assert_visits(sample, ["delidder", "flex_1"], "sample_plate")

        (neut,) = paths("neut_plate")
        assert neut[0] == "stacker_8/slot"
        assert neut[-1] == "waste_1/slot"
        assert_visits(neut, ["flex_2", "centrifuge"], "neut_plate")

        (final,) = paths("final_plate")
        assert final[0] == "stacker_4/slot"
        assert final[-1] == "plate_hotel/slot"
        assert_visits(final, ["flex_2", "centrifuge", "smc_pro"], "final_plate")

        # Every tip rack is delidded and reaches its consuming Flex.
        flex_1_tips = {"tips_sample", "tips_beads", "tips_detection"}
        for tip_name in _TIP_CONSUMERS:
            (path,) = paths(tip_name)
            assert_visits(path, ["delidder"], tip_name)
            expected_lh = "flex_1" if tip_name in flex_1_tips else "flex_2"
            assert_visits(path, [expected_lh], tip_name)

        # Deck residents never leave their anchored deck slots.
        for template_name, site in _RESIDENT_SITES.items():
            (path,) = paths(template_name)
            assert set(path) == {site}, f"{template_name} moved off its deck slot: {path}"

    def test_transit_relays_through_a_handoff_slot(self, flex_run: FlexRun) -> None:
        """Transit labware enters a Flex deck via a handoff slot and the internal
        gripper relays it onward -- the reason this assay is on a Flex.

        Each tip box is arm-delivered to one of the Flex's two handoff slots
        (D1/D2), then the ``flex_N/gripper`` carries it to its working slot. If
        the arm placed straight onto the working slot (no gripper), no handoff
        slot would appear in the path, so this discriminates the handoff model
        from direct placement.
        """
        run = flex_run
        journeys = run.recorder.completed_journeys

        def path_for(prefix: str) -> list[str]:
            (path,) = [
                j for tid, j in journeys.items()
                if run.recorder.thread_names.get(tid, "").startswith(prefix)
            ]
            return path

        flex_1_tips = {"tips_sample", "tips_beads", "tips_detection"}
        for tip_name in _TIP_CONSUMERS:
            path = path_for(tip_name)
            flex = "flex_1" if tip_name in flex_1_tips else "flex_2"
            # A handoff slot precedes a working slot, relayed by the internal gripper.
            handoff_idx = next(
                (i for i, loc in enumerate(path)
                 if loc.startswith(f"{flex}/") and loc.split("/", 1)[1] in _HANDOFF_SLOTS),
                None,
            )
            assert handoff_idx is not None, (
                f"{tip_name} never entered {flex} via a handoff slot: {' -> '.join(path)}"
            )
            working = _FLEX_1_WORKING if flex == "flex_1" else _FLEX_2_WORKING
            relayed = any(loc in working for loc in path[handoff_idx:])
            assert relayed, (
                f"{tip_name} was not relayed from a handoff slot to a working slot: "
                f"{' -> '.join(path)}"
            )
            assert any(loc.startswith(f"{flex}/gripper") for loc in path), (
                f"{tip_name} never rode the {flex} internal gripper: {' -> '.join(path)}"
            )

    def _transfer_blocks(self, run: FlexRun, device_name: str) -> list[tuple[tuple[str, float, str, float], int]]:
        """Collapse a device's pipetting into ordered (src, vol) -> (dst, vol)
        transfer blocks with repeat counts. Asserts the ops come as full-8-channel
        aspirate/dispense pairs (one pair per plate column)."""
        # Only real pipetting: exclude initial-state / teaching records that ride the
        # same stream with an aspirate-flavoured operation but a non-transfer detail.
        ops = [
            op for op in run.all_ops
            if op.device_name == device_name
            and isinstance(op.details, (AspirateDetails, DispenseDetails))
        ]
        assert ops and len(ops) % 2 == 0, f"{device_name} has unpaired aspirate/dispense: {len(ops)}"
        blocks: list[list] = []
        for i in range(0, len(ops), 2):
            asp, disp = ops[i], ops[i + 1]
            assert isinstance(asp.details, AspirateDetails), f"{device_name} op {i} is not an aspirate"
            assert isinstance(disp.details, DispenseDetails), f"{device_name} op {i+1} is not a dispense"
            assert asp.details.volumes == [asp.details.volumes[0]] * 8, f"{device_name} aspirate not full 8-channel"
            assert disp.details.volumes == [disp.details.volumes[0]] * 8, f"{device_name} dispense not full 8-channel"
            block = (template_of(asp.details.labware), asp.details.volumes[0], template_of(disp.details.labware), disp.details.volumes[0])
            if blocks and blocks[-1][0] == block:
                blocks[-1][1] += 1
            else:
                blocks.append([block, 1])
        return [(block, count) for block, count in blocks]

    def test_inline_operations(self, flex_run: FlexRun) -> None:
        """Each Flex executes the exact inline pipetting the assay calls for, in
        order, spanning all 12 columns (8 channels each), never a protocol string."""
        run = flex_run

        for device in ("flex_1", "flex_2"):
            ops = {op.operation for op in run.all_ops if op.device_name == device}
            assert DeviceOperation.ASPIRATE in ops and DeviceOperation.DISPENSE in ops, (
                f"{device} pushed no inline pipetting"
            )
            assert DeviceOperation.RUN_PROTOCOL not in ops, f"{device} driven by a protocol string"

        # flex_1: 75 uL sample then 100 uL beads into the assay plate, then 20 uL
        # detection antibody -- each reagent block covers all 12 columns.
        assert self._transfer_blocks(run, "flex_1") == [
            (("sample_plate", 75.0, "plate_1", 75.0), 12),
            (("bead_reservoir", 100.0, "plate_1", 100.0), 12),
            (("detection_reservoir", 20.0, "plate_1", 20.0), 12),
        ]

        # flex_2 elution/neutralize/read. Buffer B/D use reverse pipetting, so their
        # first aspirate over-draws to 15 uL (10 + 5 prime); every dispense stays 10 uL.
        assert self._transfer_blocks(run, "flex_2") == [
            (("buffer_b_reservoir", 15.0, "plate_1", 10.0), 1),
            (("buffer_b_reservoir", 10.0, "plate_1", 10.0), 11),
            (("buffer_d_reservoir", 15.0, "neut_plate", 10.0), 1),
            (("buffer_d_reservoir", 10.0, "neut_plate", 10.0), 11),
            (("plate_1", 10.0, "neut_plate", 10.0), 12),
            (("neut_plate", 20.0, "final_plate", 20.0), 12),
        ]

    def _net_volumes(self, run: FlexRun, labware: str) -> dict[str, float]:
        """Net pipetted volume per well of one labware (dispense adds, aspirate
        subtracts), folded straight from ops_history by target labware."""
        totals: dict[str, float] = {}
        for op in run.all_ops:
            d = op.details
            if isinstance(d, AspirateDetails) and named_for_template(d.labware, labware):
                for pos, vol in zip(d.positions, d.volumes):
                    totals[pos] = totals.get(pos, 0.0) - vol
            elif isinstance(d, DispenseDetails) and named_for_template(d.labware, labware):
                for pos, vol in zip(d.positions, d.volumes):
                    totals[pos] = totals.get(pos, 0.0) + vol
        return totals

    def test_net_volume_accounting_matches_recipe(self, flex_run: FlexRun) -> None:
        """Net pipetted volume per labware closes per the recipe across the WHOLE
        96-well plate. Conservation the ordered-op test does not state directly: the
        neutralization plate nets to zero, the read plate holds the final 20 uL in
        its quadrant-0 wells, the assay plate accumulates, the bead trough draws down.
        """
        run = flex_run

        # Assay plate: every well accumulates 100 beads + 75 sample + 20 detection +
        # 10 Buffer B - 10 eluate = 195 (protocol washes are opaque to the ledger).
        plate_1 = self._net_volumes(run, "plate_1")
        assert len(plate_1) == 96, f"assay plate should span 96 wells: {len(plate_1)}"
        assert set(plate_1.values()) == {195.0}, f"plate_1 net not 195 everywhere: {set(plate_1.values())}"

        # Sample plate: 75 uL drawn from every well.
        sample = self._net_volumes(run, "sample_plate")
        assert len(sample) == 96 and set(sample.values()) == {-75.0}, f"sample_plate {set(sample.values())}"

        # Neutralization plate conserves: 10 (Buffer D) + 10 (eluate) - 20 (to read) = 0.
        neut = self._net_volumes(run, "neut_plate")
        assert len(neut) == 96 and set(neut.values()) == {0.0}, f"neut_plate {set(neut.values())}"

        # Read plate: one 20 uL dispense into each of the 96 quadrant-0 wells (rows
        # A,C,E,G,I,K,M,O and odd columns) -- the interleaved 96->384 mapping.
        final = self._net_volumes(run, "final_plate")
        assert len(final) == 96 and set(final.values()) == {20.0}, f"final_plate {set(final.values())}"
        assert all(w[0] in "ACEGIKMO" and int(w[1:]) % 2 == 1 for w in final), (
            f"final_plate wells are not read-plate quadrant 0: {sorted(final)[:6]}"
        )

        # Bead trough: 100 uL drawn per well x 96 wells = 9600 uL out of the one pool.
        beads = self._net_volumes(run, "bead_reservoir")
        assert beads == {"A1": -9600.0}, f"bead_reservoir draw-down {beads}"
