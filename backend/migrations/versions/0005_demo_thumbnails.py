"""Bind a demo poster to a video and the accepted source checksum."""

import os

from alembic import op
from sqlalchemy import CheckConstraint, Column, ForeignKey, LargeBinary, String, Uuid

revision = "0005_demo_thumbnails"
down_revision = "0004_demo_expansion"
branch_labels = None
depends_on = None
SCHEMA = "clonetube_demo"


def upgrade() -> None:
    role = os.environ.get("DB_APP_USER", "clonetube_app")
    if not role or role != role.strip():
        raise ValueError("DB_APP_USER must name the separate application role")
    quoted_role = op.get_context().dialect.identifier_preparer.quote_identifier(role)
    op.create_table(
        "thumbnails",
        Column("video_id", Uuid(), ForeignKey("public.videos.id", ondelete="CASCADE"), primary_key=True),
        Column("source_sha", String(64), nullable=False),
        Column("jpeg", LargeBinary(), nullable=False),
        CheckConstraint("source_sha ~ '^[0-9a-f]{64}$'", name="ck_demo_source_sha"),
        CheckConstraint("octet_length(jpeg) BETWEEN 1 AND 524288", name="ck_demo_thumbnail_size"),
        schema=SCHEMA,
    )
    op.execute(f"GRANT SELECT, INSERT ON {SCHEMA}.thumbnails TO {quoted_role}")


def downgrade() -> None:
    op.drop_table("thumbnails", schema=SCHEMA)
