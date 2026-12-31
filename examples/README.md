# Examples

Each folder here is a deployment package: a `topology.py`, one `workflows/<name>.py` per workflow, and the setup files (teachpoints, deck layouts, access configs). The daemon builds a package folder and runs its workflows. None of the examples need hardware: `CHECK_RUN` runs every device in simulation.

| Folder | Workflow |
|---|---|
| `hamilton_smc` | `hamilton_smc_assay` |
| `opentrons_flex_smc` | `opentrons_flex_smc_assay` |
| `smc_assay` | `smc_assay` |
| `pylabrobot_example` | `learn_orca` |
| `multi_lineage` | `multi_lineage_example` |
| `simple_venus_example` | `example_workflow` |
| `regrip_pad` | `regrip_pad` |
| `index_plate_pairing` | `index_plate_pairing` |
| `custom_device` | `heat_a_plate` |

## How a workflow file is laid out

Every `workflows/<name>.py` reads top to bottom under five headings. A `Helpers` heading may come between Labware and Actions.

1. **Labware**: the plates, tip racks and troughs.
2. **Actions**: one step on one device. The body is the commands the device runs.
3. **Methods**: a named step of the assay. It lists its actions.
4. **Threads**: the path of one piece of labware. Its start, its methods in order, its end.
5. **Workflow**: the list of threads.

Each question has one place to look. What does this action send to the device? Read its body. What does this method do? Read the actions it yields. Where does this plate go? Read its thread.

```python
"""Shake a plate for one minute."""

import orca.orca as orca

from orca.sdk.build import Topology
from orca.sdk.labware import PlateTemplate
from orca.sdk.workflow import DISPENSE, ActionContext, MethodContext, ThreadContext, WorkflowContext, WorkflowTemplate


# ---------------------------------------------------------------- Labware

plate = PlateTemplate("plate", labware_type="Cor_Falcon_96_wellplate_340ul_Fb_Black")


def build_workflow(topology: Topology) -> WorkflowTemplate:
    shakers = topology.pool("shaker_collection")

    # ------------------------------------------------------------ Actions

    @orca.action(device=shakers, inputs=[plate])
    async def shake_1min(ctx: ActionContext):
        """Shake for 1 minute at 1000 rpm."""
        await ctx.device().shake(duration=60, speed=1000)

    # ------------------------------------------------------------ Methods

    @orca.method
    async def mix(ctx: MethodContext):
        yield shake_1min

    # ------------------------------------------------------------ Threads

    @orca.thread(labware=plate, start=("stacker_3", DISPENSE), end="waste_1")
    async def plate_journey(ctx: ThreadContext):
        yield mix

    # ------------------------------------------------------------ Workflow

    @orca.workflow(name="shake_a_plate")
    def workflow(wf: WorkflowContext):
        wf.start(plate_journey)

    return workflow
```

Rules that keep a file readable. All of them are soft rules: they describe what reads well, and the writer uses judgement. A workflow that breaks one still runs.

- Every decorator sits under its own heading.
- An action's body is the device commands, written out, under a one-line docstring. Do not hide `aspirate`, `dispense` or tip handling in a shared helper that takes volumes as arguments.
- Write each action, method and thread once, never in a loop or a factory. Five plates that get the same treatment are one template, submitted as five groups.
- Write a method in testable chunks: each action is one part of the method that can be checked on its own. This is a soft rule, and where to cut is the writer's judgement. Two liquids that Orca pipettes in one visit to a liquid handler are usually two actions, yielded in order from one method. A step the device runs as one protocol file is one action; to report its parts separately, split the protocol into two files. Labware carried in for the visit goes on every action of the visit, so it is all on the deck before the first action. Labware that already stands on the deck may be listed only where it is used.
- Helpers are few and short, and never do an action's work. They name wells or tips, or read an input file. The `Helpers` section is at most 40 lines; past that, the actions are missing commands that belong in them.
- The file's docstring is at most 10 lines saying what the assay does. A comment is one or two lines and says why.
- Import Orca names from `orca.orca` and `orca.sdk.*` only.

`regrip_pad` is the shortest one to read first. `hamilton_smc` is a full assay.

A run writes its state to `<folder>/.orca/`, which git ignores. A second run starts with the plates the first run left. To start clean, stop the daemon and delete `.orca/`, or copy the folder somewhere else first.

## Where the smaller settings are shown

- **A liquid class**: `run_add_sample` in `hamilton_smc` builds a `PipettingProfile` named `serum` and passes it as `liquid_class=`.
- **A mix**: `run_add_beads` in `hamilton_smc` and `opentrons_flex_smc` passes a `PipettingProfile` with `MixParams` as `technique=`.
- **Grip profiles**: `opentrons_flex_smc/grip_profiles.json` and `regrip_pad/grip_profiles.json` give the width and length the gripper closes on, per labware type.

Volumes, times and shake speeds in the SMC examples come from the kit protocol. Flow rates are starting values to tune on the instrument.

## By CLI

From the repo root:

```bash
ORCA_PACKAGE_DIR=examples/hamilton_smc orca start
orca topology mount
orca run hamilton_smc_assay --run-mode CHECK_RUN --wait
orca shutdown
```

`multi_lineage`, `index_plate_pairing`, `smc_assay` and `simple_venus_example` run a vendor method (`run_protocol`) on a liquid handler. A `CHECK_RUN` or `SIM` run of them needs nothing stated. A `LIVE` run on a handler set to live pauses just before the method until its head is stated empty with `orca device set-mounted-tips <device>`.

`multi_lineage` takes its sample plates as groups at submission:

```bash
ORCA_PACKAGE_DIR=examples/multi_lineage orca start
orca topology mount
orca submission submit multi_lineage_example --run-mode CHECK_RUN --groups-json \
  '[{"id": "g1", "members": [{"thread_template_name": "sample", "acquisition": {"kind": "pool"}}]},
    {"id": "g2", "members": [{"thread_template_name": "sample", "acquisition": {"kind": "pool"}}]}]'
```

`orca submission plan` takes the same options except `--operator-id`, shows where the plates would start and whether they fit, and starts nothing.

`orca submission submit` returns once the run is accepted, and a shutdown before it ends aborts it. Watch `orca execution list`, and run `orca shutdown` once the run reads `completed`.

## From Python

Start the daemon on a fixed port, then drive it with the Python client:

```bash
ORCA_PACKAGE_DIR=examples/hamilton_smc orca start --port 8765
```

```python
import time

from orca.sdk.client import DaemonLoadingClient

client = DaemonLoadingClient("http://127.0.0.1:8765")
client.mount_package()
run = client.submit_workflow("hamilton_smc_assay", run_mode="CHECK_RUN")
while (detail := client.get_execution(run.id)).status not in ("completed", "partial_completed", "failed", "aborted"):
    time.sleep(1)
print(detail.status, detail.error)
```

`orca shutdown` stops the daemon when you are done.
