"""a labware's saved position carries its orientation

``orientation`` is REFERENCE or TURNED at a site, and the plate side held (ROW_A,
ROW_LAST, COLUMN_1, COLUMN_LAST) in a gripper. It is written with ``position_id``.
Every existing row is REFERENCE.

Revision ID: b7d4e1a9c3f2
Revises: a4c9e2f7b1d3
Create Date: 2026-11-22 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b7d4e1a9c3f2'
down_revision: Union[str, None] = 'a4c9e2f7b1d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'labware_instances',
        sa.Column('orientation', sa.String(length=16), nullable=False, server_default='REFERENCE'),
    )


def downgrade() -> None:
    op.drop_column('labware_instances', 'orientation')
