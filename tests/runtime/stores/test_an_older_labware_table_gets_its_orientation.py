"""A labware table made before orientation was saved gets the column when the store opens it, with every row the
reference way."""

from pathlib import Path

import sqlalchemy as sa
from cheshire_drivers.plate_side import PlateOrientation

from orca.runtime.db import create_all_tables, create_sqlite_engine, make_session_factory
from orca.runtime.sql_labware_store import SqlLabwareStore


async def test_an_older_labware_table_reads_every_labware_the_reference_way_and_saves_turned(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "activity.db")
    await create_all_tables(engine)
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE labware_instances DROP COLUMN orientation"))
        await conn.execute(sa.text(
            "INSERT INTO labware_instances (id, template_name, labware_type, position_id, created_at) "
            "VALUES ('plate-1', 'sample_plate', 'plate_96', 'pad_1', '2026-11-22 00:00:00')"
        ))

    await create_all_tables(engine)
    store = SqlLabwareStore(make_session_factory(engine))
    at_first = await store.get_orientation("plate-1")
    await store.update_location("plate-1", "pad_2", PlateOrientation(turned=True))
    after_a_save = await store.get_orientation("plate-1")
    await engine.dispose()

    assert (at_first, after_a_save) == (PlateOrientation(), PlateOrientation(turned=True))
