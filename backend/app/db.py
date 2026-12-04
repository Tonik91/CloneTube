from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, create_engine
from sqlalchemy.engine import Engine

from app.settings import BACKEND_ROOT


def create_database_engine(url: URL) -> Engine:
    return create_engine(
        url,
        connect_args={"connect_timeout": 3, "options": "-c statement_timeout=3000"},
        pool_pre_ping=True,
        hide_parameters=True,
        pool_timeout=3,
        isolation_level="READ COMMITTED",
    )


def expected_schema_heads() -> frozenset[str]:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    return frozenset(ScriptDirectory.from_config(config).get_heads())


def is_database_ready(engine: Engine, expected_heads: frozenset[str]) -> bool:
    with engine.connect() as connection:
        migration_context = MigrationContext.configure(
            connection, opts={"version_table_schema": "public"}
        )
        return frozenset(migration_context.get_current_heads()) == expected_heads
