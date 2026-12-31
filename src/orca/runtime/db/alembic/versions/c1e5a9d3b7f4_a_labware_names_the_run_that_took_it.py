"""a labware names the run that took it

``labware_instances.execution_id`` becomes ``used_by_execution_id``: the run whose
thread took the labware. A plate a run took stays used until the operator removes it.

Revision ID: c1e5a9d3b7f4
Revises: b7d4e1a9c3f2
Create Date: 2026-12-13 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


revision: str = 'c1e5a9d3b7f4'
down_revision: Union[str, None] = 'b7d4e1a9c3f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('labware_instances') as batch:
        batch.drop_index('ix_labware_instances_execution_id')
        batch.alter_column('execution_id', new_column_name='used_by_execution_id')
    op.create_index('ix_labware_instances_used_by_execution_id', 'labware_instances', ['used_by_execution_id'])


def downgrade() -> None:
    with op.batch_alter_table('labware_instances') as batch:
        batch.drop_index('ix_labware_instances_used_by_execution_id')
        batch.alter_column('used_by_execution_id', new_column_name='execution_id')
    op.create_index('ix_labware_instances_execution_id', 'labware_instances', ['execution_id'])
