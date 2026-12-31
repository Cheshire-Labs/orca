"""A reagent never runs dry in a simulation or a check run; a stated well still does.

A reagent is labware a thread starts with REUSE_EXISTING: it stays on the deck and
serves every run. In Live it runs dry like anything else.
"""

from collections.abc import AsyncGenerator

import pytest

from orca.resource_models.labware import LabwareInitialState, LabwareInstance, LabwareTemplate
from orca.modes.run_modes import WorkflowRunMode
from orca.spawn import REUSE_EXISTING
from orca.state.ops_history import OpsHistory
from orca.workflow_models.method_template import IMethodTemplate
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.thread_template import ThreadTemplate
from tests.memory_activity import memory_ops_store
from tests.test_helpers import (
    FactoryPlateTemplate as PlateTemplate,
    FactoryTroughTemplate as TroughTemplate,
    bind_ledger,
)
from tests.test_rehydrated_labware_well_state import _plate_factory, _trough_factory

pytestmark = pytest.mark.asyncio

STATED = LabwareInitialState(uniform_volume=50.0)
DECLARED_REPLENISHED = LabwareInitialState(uniform_volume=50.0, replenished=True)


async def _nothing(ctx: ThreadContext) -> AsyncGenerator[IMethodTemplate, None]:
    del ctx
    return
    yield


def _a_reagent(template: LabwareTemplate) -> LabwareTemplate:
    ThreadTemplate(template, start=("deck_slot", REUSE_EXISTING), end="deck_slot", func=_nothing)
    return template


async def _seeded(template: LabwareTemplate) -> LabwareInstance:
    instance = await template.create_instance()
    await instance.enter_record(bind_ledger(instance, OpsHistory(store=memory_ops_store())))
    return instance


@pytest.mark.parametrize("mode", [WorkflowRunMode.SIM, WorkflowRunMode.CHECK_RUN])
async def test_a_reagent_is_seeded_bottomless_in_a_simulation(mode: WorkflowRunMode) -> None:
    dye = await _seeded(_a_reagent(PlateTemplate("dye", _plate_factory(), initial_state=STATED)))

    state = await dye.driver_well_state(mode)

    assert state is not None and state.replenished is True


async def test_a_reagent_runs_dry_in_live() -> None:
    dye = await _seeded(_a_reagent(PlateTemplate("dye", _plate_factory(), initial_state=STATED)))

    state = await dye.driver_well_state(WorkflowRunMode.LIVE)

    assert state is not None and state.replenished is False


@pytest.mark.parametrize("mode", list(WorkflowRunMode))
async def test_a_stated_plate_that_is_not_a_reagent_runs_dry_in_every_mode(mode: WorkflowRunMode) -> None:
    sample = await _seeded(PlateTemplate("sample", _plate_factory(), initial_state=STATED))

    state = await sample.driver_well_state(mode)

    assert state is not None and state.replenished is False


@pytest.mark.parametrize("mode", [WorkflowRunMode.SIM, WorkflowRunMode.CHECK_RUN])
async def test_declared_replenished_labware_is_bottomless_outside_live(mode: WorkflowRunMode) -> None:
    dye = await _seeded(PlateTemplate("dye", _plate_factory(), initial_state=DECLARED_REPLENISHED))

    state = await dye.driver_well_state(mode)

    assert state is not None and state.replenished is True


async def test_declared_replenished_labware_runs_dry_in_live() -> None:
    dye = await _seeded(PlateTemplate("dye", _plate_factory(), initial_state=DECLARED_REPLENISHED))

    state = await dye.driver_well_state(WorkflowRunMode.LIVE)

    assert state is not None and state.replenished is False


async def test_the_trough_check_lets_a_reagent_through_in_a_simulation_only() -> None:
    trough = await _seeded(_a_reagent(TroughTemplate("dmso", _trough_factory(max_volume=100.0), initial_state=STATED)))

    assert await trough.reagent_short_by(80.0, WorkflowRunMode.SIM) == 0.0
    assert await trough.reagent_short_by(80.0, WorkflowRunMode.CHECK_RUN) == 0.0
    assert await trough.reagent_short_by(80.0, WorkflowRunMode.LIVE) == pytest.approx(30.0)
