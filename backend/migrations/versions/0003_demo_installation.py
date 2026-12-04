"""Track demo installation completion atomically with its social records."""

import os

from alembic import op
import sqlalchemy as sa


revision = "0003_demo_installation"
down_revision = "0002_video_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    role = os.environ.get("DB_APP_USER", "clonetube_app")
    if not role or role != role.strip():
        raise ValueError("DB_APP_USER must name the separate application role")
    quoted_role = op.get_context().dialect.identifier_preparer.quote_identifier(role)

    op.execute("CREATE SCHEMA clonetube_demo")
    op.create_table(
        "installation",
        sa.Column("singleton", sa.Boolean(), primary_key=True, server_default=sa.true()),
        sa.Column("manifest_id", sa.Uuid(), nullable=False),
        sa.Column("complete", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.CheckConstraint("singleton", name="ck_demo_installation_singleton"),
        schema="clonetube_demo",
    )
    op.execute(f"GRANT USAGE ON SCHEMA clonetube_demo TO {quoted_role}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE (complete) ON clonetube_demo.installation TO {quoted_role}")


def downgrade() -> None:
    op.drop_table("installation", schema="clonetube_demo")
    op.execute("DROP SCHEMA clonetube_demo")
