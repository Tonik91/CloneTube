"""Store a bounded optional preference snapshot for each user."""

import os

from alembic import op
from sqlalchemy import Boolean, CheckConstraint, Column, Float, ForeignKey, Text, Uuid


revision = "0008_user_preferences"
down_revision = "0007_comment_threads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    role = os.environ.get("DB_APP_USER", "clonetube_app")
    if not role or role != role.strip():
        raise ValueError("DB_APP_USER must name the separate application role")
    quoted_role = op.get_context().dialect.identifier_preparer.quote_identifier(role)
    op.create_table(
        "user_preferences",
        Column("user_id", Uuid(), ForeignKey("public.users.id", ondelete="CASCADE"), primary_key=True),
        Column("theme", Text(), nullable=False),
        Column("comment_mode", Text(), nullable=False),
        Column("autoplay", Boolean(), nullable=False),
        Column("autoplay_next", Boolean(), nullable=False),
        Column("playback_rate", Float(precision=53), nullable=False),
        CheckConstraint("theme IN ('system', 'light', 'dark')", name="ck_user_preferences_theme"),
        CheckConstraint("comment_mode IN ('flat', 'tree')", name="ck_user_preferences_comment_mode"),
        CheckConstraint(
            "playback_rate IN (0.25, 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2)", name="ck_user_preferences_rate",
        ),
        schema="public",
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON public.user_preferences TO {quoted_role}")


def downgrade() -> None:
    op.drop_table("user_preferences", schema="public")
