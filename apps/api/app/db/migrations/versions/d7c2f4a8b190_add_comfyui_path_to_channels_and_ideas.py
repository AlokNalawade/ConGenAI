"""add_comfyui_path_to_channels_and_ideas

Revision ID: d7c2f4a8b190
Revises: b8e4c1d9a210
Create Date: 2026-12-13 13:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd7c2f4a8b190'
down_revision: Union[str, Sequence[str], None] = 'b8e4c1d9a210'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add comfyui_path columns to channels and content_ideas."""
    op.add_column('channels', sa.Column('comfyui_path', sa.String(), nullable=True))
    op.add_column('content_ideas', sa.Column('comfyui_path', sa.String(), nullable=True))


def downgrade() -> None:
    """Drop comfyui_path columns from channels and content_ideas."""
    op.drop_column('content_ideas', 'comfyui_path')
    op.drop_column('channels', 'comfyui_path')
