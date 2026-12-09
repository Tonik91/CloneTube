"""Add lifetime aggregates and the rolling view deduplication window."""

import os

from alembic import op
from sqlalchemy import BigInteger, CheckConstraint, Column, DateTime, ForeignKey, LargeBinary, Uuid, text

revision = "0006_video_views"
down_revision = "0005_demo_thumbnails"
branch_labels = None
depends_on = None


def upgrade() -> None:
    role = os.environ.get("DB_APP_USER", "clonetube_app")
    if not role or role != role.strip():
        raise ValueError("DB_APP_USER must name the separate application role")
    quoted_role = op.get_context().dialect.identifier_preparer.quote_identifier(role)
    op.add_column(
        "videos", Column("views_count", BigInteger(), nullable=False, server_default=text("0")), schema="public",
    )
    op.create_check_constraint("ck_videos_views_count", "videos", "views_count >= 0", schema="public")
    op.create_table(
        "video_views",
        Column("video_id", Uuid(), ForeignKey("public.videos.id", ondelete="CASCADE"), primary_key=True),
        Column("viewer_key", LargeBinary(), primary_key=True),
        Column("counted_at", DateTime(timezone=True), nullable=False),
        CheckConstraint("octet_length(viewer_key) = 32", name="ck_video_views_key_size"),
        schema="public",
    )
    op.create_index("ix_video_views_counted_at", "video_views", ["counted_at"], schema="public")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.video_views TO {quoted_role}")

    op.add_column("thumbnails", Column("initial_views_count", BigInteger()), schema="clonetube_demo")
    op.create_check_constraint(
        "ck_demo_initial_views_count", "thumbnails", "initial_views_count > 0", schema="clonetube_demo",
    )
    op.execute(f"GRANT UPDATE (initial_views_count) ON clonetube_demo.thumbnails TO {quoted_role}")


def downgrade() -> None:
    op.drop_column("thumbnails", "initial_views_count", schema="clonetube_demo")
    op.drop_table("video_views", schema="public")
    op.drop_column("videos", "views_count", schema="public")
