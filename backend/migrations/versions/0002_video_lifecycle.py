"""Add retained video tombstones and indexes from API 0.3.0."""

from alembic import op
import sqlalchemy as sa


revision = "0002_video_lifecycle"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None

LIVE_STATUSES = "'UPLOADING', 'QUEUED', 'PROCESSING', 'READY', 'FAILED'"


def upgrade() -> None:
    op.add_column("videos", sa.Column("deleted_at", sa.DateTime(timezone=True)), schema="public")
    op.add_column("videos", sa.Column("metadata_purged_at", sa.DateTime(timezone=True)), schema="public")
    op.drop_constraint("ck_videos_status", "videos", schema="public", type_="check")
    op.create_check_constraint(
        "ck_videos_status", "videos", f"status IN ({LIVE_STATUSES}, 'DELETED')", schema="public",
    )
    op.create_check_constraint(
        "ck_videos_deleted_at", "videos", "(status = 'DELETED') = (deleted_at IS NOT NULL)",
        schema="public",
    )
    op.create_check_constraint(
        "ck_videos_metadata_purged_at", "videos",
        "metadata_purged_at IS NULL OR (deleted_at IS NOT NULL AND metadata_purged_at >= deleted_at)",
        schema="public",
    )
    op.create_check_constraint(
        "ck_videos_deleted_payload", "videos",
        "status <> 'DELETED' OR ("
        "upload_token IS NULL AND upload_expires_at IS NULL AND published_token IS NULL "
        "AND source_bytes IS NULL AND duration_ms IS NULL AND failure_code IS NULL)",
        schema="public",
    )
    op.create_index(
        "ix_videos_pending_purge", "videos", ["deleted_at", "id"], schema="public",
        postgresql_where=sa.text("deleted_at IS NOT NULL AND metadata_purged_at IS NULL"),
    )
    op.create_index(
        "ix_subscriptions_subscriber_created", "subscriptions",
        ["subscriber_id", sa.text("created_at DESC"), sa.text("channel_id DESC")],
        schema="public",
    )


def downgrade() -> None:
    # This constraint rejects a downgrade after deletion, preserving tombstones and audit links.
    op.drop_constraint("ck_videos_status", "videos", schema="public", type_="check")
    op.create_check_constraint(
        "ck_videos_status", "videos", f"status IN ({LIVE_STATUSES})", schema="public",
    )
    op.drop_index("ix_subscriptions_subscriber_created", table_name="subscriptions", schema="public")
    op.drop_index("ix_videos_pending_purge", table_name="videos", schema="public")
    for constraint in ("ck_videos_deleted_payload", "ck_videos_metadata_purged_at", "ck_videos_deleted_at"):
        op.drop_constraint(constraint, "videos", schema="public", type_="check")
    op.drop_column("videos", "metadata_purged_at", schema="public")
    op.drop_column("videos", "deleted_at", schema="public")
