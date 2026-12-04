"""Preserve installed demo stages and bind the additional author accounts."""

import os

from alembic import op
from sqlalchemy import Boolean, CheckConstraint, Column, ForeignKey, SmallInteger, String, Uuid, false, text


revision = "0004_demo_expansion"
down_revision = "0003_demo_installation"
branch_labels = None
depends_on = None
SCHEMA = "clonetube_demo"


def _app_role():
    role = os.environ.get("DB_APP_USER", "clonetube_app")
    if not role or role != role.strip():
        raise ValueError("DB_APP_USER must name the separate application role")
    return op.get_context().dialect.identifier_preparer.quote_identifier(role)


def upgrade() -> None:
    role = _app_role()
    op.add_column(
        "installation", Column("completed_version", SmallInteger, nullable=False, server_default=text("0")),
        schema=SCHEMA,
    )
    op.execute(f"UPDATE {SCHEMA}.installation SET completed_version = 1 WHERE complete")
    op.drop_column("installation", "complete", schema=SCHEMA)
    op.create_check_constraint(
        "ck_demo_installation_version", "installation", "completed_version BETWEEN 0 AND 2", schema=SCHEMA,
    )
    op.execute(f"GRANT UPDATE (completed_version) ON {SCHEMA}.installation TO {role}")
    op.create_table(
        "bootstrap_authors",
        Column("slot", String(8), primary_key=True),
        Column("user_id", Uuid(), ForeignKey("public.users.id"), nullable=False, unique=True),
        CheckConstraint("slot ~ '^AUTHOR0[1-9]$'", name="ck_bootstrap_author_slot"),
        schema=SCHEMA,
    )
    op.execute(f"GRANT SELECT, INSERT ON {SCHEMA}.bootstrap_authors TO {role}")


def downgrade() -> None:
    role = _app_role()
    op.drop_table("bootstrap_authors", schema=SCHEMA)
    op.add_column("installation", Column("complete", Boolean, nullable=False, server_default=false()), schema=SCHEMA)
    op.execute(f"UPDATE {SCHEMA}.installation SET complete = TRUE WHERE completed_version > 0")
    op.drop_constraint("ck_demo_installation_version", "installation", schema=SCHEMA)
    op.drop_column("installation", "completed_version", schema=SCHEMA)
    op.execute(f"GRANT UPDATE (complete) ON {SCHEMA}.installation TO {role}")
