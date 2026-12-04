import os

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from app.settings import DatabaseSettings


def run_migrations() -> None:
    if context.is_offline_mode():
        context.configure(dialect_name="postgresql", version_table_schema="public")
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = create_engine(
        DatabaseSettings(os.environ).url,
        connect_args={"connect_timeout": 5},
        poolclass=NullPool,
    )
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, version_table_schema="public")
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
