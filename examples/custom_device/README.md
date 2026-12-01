# Custom device

A lab with a device Orca does not ship: a bench heater. The heater's driver, its simulator and the arm's real driver are written for this example, in `driver_package/`. Orca and cheshire-drivers are not changed.

| File | What it holds |
|---|---|
| `driver_package/my_lab_drivers/heater.py` | `HeaterDriver` (real) and `SimHeaterDriver`. Each public `async` method is a command. |
| `driver_package/my_lab_drivers/arm.py` | `ArmDriver`, a real driver for an arm. Orca's own arm simulator is used for sim. |
| `driver_package/pyproject.toml` | Registers the three classes under names: `my_lab_heater`, `my_lab_heater_sim`, `my_lab_arm`. |
| `devices/heater.json`, `devices/arm.json` | Name the registered drivers and give the connection values their constructors take. |
| `topology.py` | `Heater`, a `CustomDevice` with one method per command, and a plain `Transporter` for the arm. |
| `workflows/heat_a_plate.py` | Heats one plate to `heat_c` and publishes the heater's reading. |

## Install the drivers

Install the driver package in the Python environment that runs orca-client. Install it in the daemon's environment too, so a check run uses your simulator:

```bash
pip install -e examples/custom_device/driver_package
```

Without it in the daemon's environment a check run still completes. The heater then runs on a stand-in that accepts every command and answers nothing, and the run sends a `DEVICE.heater.ON_A_STAND_IN` event.

## Check run

```bash
ORCA_PACKAGE_DIR=examples/custom_device orca start
orca topology mount
orca run heat_a_plate --run-mode CHECK_RUN --vars heat_c=55 --wait
orca events list
```

The `CUSTOM.heated.EMITTED` event holds the target and the reading the simulator answered.

## SIM and LIVE

SIM and LIVE send every command through orca-client. Start one with `"client_id": "local"` in its config:

```bash
python -m orca_client --config config.json
orca run heat_a_plate --run-mode SIM
```

The thread needs a plate at `input_pad`. Put it there and register it, before the run or when the thread asks for it:

```bash
orca labware register plate --location input_pad
```

A device starts as sim. `orca device mode heater LIVE --confirm` switches the heater to `HeaterDriver`, which connects to the host in `devices/heater.json`. The arm switches the same way. A command can also be sent by hand: `orca device send heater heat celsius=55`.

## When a command fails

A failed command pauses its thread and the run waits for a decision. `orca incident list` shows what failed. Decide with:

```bash
orca execution thread recover <execution_id> <thread_id> retry
```

The other decisions are `retry-action`, `continue`, `abort-action`, `abort-method` and `abort-thread`.

## Writing your own

- A driver for a new kind subclasses `BaseDriver`. A driver for a kind Orca ships subclasses that kind's interface, as `ArmDriver` subclasses `ITransporterDriver`.
- Raise `DriverRejectedError` for a command the instrument does not have, and `DriverOutcomeUnknownError` when a command was sent and no answer came back. Orca reads the error class to decide whether the instrument may have moved.
- An arm driver must answer `ensure_seeded`, `seed_position`, `unseed_position` and `reset_world`. They keep a simulated arm's copy of the plate record in step. A real arm does nothing in them.
- An action, a method and a thread take their name from their function. Pass `name=` to the decorator for functions made in a loop.
- A command of your own device has 10 minutes to answer in SIM and LIVE. For a longer one, give the device method an argument named `duration`, in seconds: Orca then allows that long plus its usual margin.
- A thread decides what to do next between its methods. The code after `yield method` runs when that method has finished.
