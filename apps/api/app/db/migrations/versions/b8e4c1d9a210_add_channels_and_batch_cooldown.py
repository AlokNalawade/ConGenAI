"""add_channels_and_batch_cooldown

Revision ID: b8e4c1d9a210
Revises: 5a33285fa474
Create Date: 2026-12-11 11:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'b8e4c1d9a210'
down_revision: Union[str, Sequence[str], None] = '5a33285fa474'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create channels table and link content / batches with cooldown support."""
    op.create_table(
        'channels',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('niche', sa.String(), nullable=True),
        sa.Column('description', sa.String(), nullable=True),
        sa.Column('platform', sa.String(), nullable=True),
        sa.Column('content_type', sa.String(), nullable=True),
        sa.Column('visual_style_pack', sa.String(), nullable=True),
        sa.Column('target_duration', sa.Integer(), nullable=True),
        sa.Column('brand_handle', sa.String(), nullable=True),
        sa.Column('reference_channels', sa.JSON(), nullable=True),
        sa.Column('default_cooldown_seconds', sa.Integer(), nullable=True),
        sa.Column('metadata_json', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name'),
    )
    op.add_column('content_batches', sa.Column('channel_id', postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column('content_batches', sa.Column('cooldown_seconds', sa.Integer(), nullable=True))
    op.create_index('ix_content_batches_channel_id', 'content_batches', ['channel_id'], unique=False)
    op.create_foreign_key(
        'fk_content_batches_channel_id',
        'content_batches',
        'channels',
        ['channel_id'],
        ['id'],
        ondelete='SET NULL',
    )

    op.add_column('content', sa.Column('channel_id', postgresql.UUID(as_uuid=True), nullable=True))
    op.create_index('ix_content_channel_id', 'content', ['channel_id'], unique=False)
    op.create_foreign_key(
        'fk_content_channel_id',
        'content',
        'channels',
        ['channel_id'],
        ['id'],
        ondelete='SET NULL',
    )


def downgrade() -> None:
    """Remove channel associations and channels table."""
    op.drop_constraint('fk_content_channel_id', 'content', type_='foreignkey')
    op.drop_index('ix_content_channel_id', table_name='content')
    op.drop_column('content', 'channel_id')

    op.drop_constraint('fk_content_batches_channel_id', 'content_batches', type_='foreignkey')
    op.drop_index('ix_content_batches_channel_id', table_name='content_batches')
    op.drop_column('content_batches', 'cooldown_seconds')
    op.drop_column('content_batches', 'channel_id')

    op.drop_table('channels')
