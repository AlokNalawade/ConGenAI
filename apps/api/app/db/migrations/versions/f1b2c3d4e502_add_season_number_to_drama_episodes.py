"""add_season_number_to_drama_episodes

Revision ID: f1b2c3d4e502
Revises: e9a1b2c3d401
Create Date: 2026-12-16 15:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "f1b2c3d4e502"
down_revision: Union[str, Sequence[str], None] = "e9a1b2c3d401"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "drama_episodes",
        sa.Column("season_number", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    op.drop_column("drama_episodes", "season_number")
