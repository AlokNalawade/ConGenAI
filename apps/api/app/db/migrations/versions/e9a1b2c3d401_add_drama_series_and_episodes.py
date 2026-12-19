"""add_drama_series_and_episodes

Revision ID: e9a1b2c3d401
Revises: d7c2f4a8b190
Create Date: 2026-12-16 15:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "e9a1b2c3d401"
down_revision: Union[str, Sequence[str], None] = "d7c2f4a8b190"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "drama_series",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("premise", sa.String(), nullable=False),
        sa.Column("style_theme", sa.String(), nullable=True),
        sa.Column("episode_count", sa.Integer(), nullable=True),
        sa.Column("episode_duration", sa.Integer(), nullable=True),
        sa.Column("cooldown_seconds", sa.Integer(), nullable=True),
        sa.Column("enable_tts", sa.Integer(), nullable=True),
        sa.Column("enable_subtitles", sa.Integer(), nullable=True),
        sa.Column("enable_music", sa.Integer(), nullable=True),
        sa.Column("comfyui_path", sa.String(), nullable=True),
        sa.Column("story_bible", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "drama_episodes",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("series_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("episode_number", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("synopsis", sa.String(), nullable=True),
        sa.Column("cliffhanger", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=True),
        sa.Column("script_json", sa.JSON(), nullable=True),
        sa.Column("locations_json", sa.JSON(), nullable=True),
        sa.Column("props_json", sa.JSON(), nullable=True),
        sa.Column("final_video_path", sa.String(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["series_id"], ["drama_series.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_drama_episodes_series_id"), "drama_episodes", ["series_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_drama_episodes_series_id"), table_name="drama_episodes")
    op.drop_table("drama_episodes")
    op.drop_table("drama_series")
