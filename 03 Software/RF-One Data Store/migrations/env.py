import os
import sys
from logging.config import fileConfig
from pathlib import Path

from sqlalchemy import engine_from_config, text
from sqlalchemy import pool

from alembic import context

# Make `rfone_data_store` importable regardless of the working directory
# Alembic is invoked from (this file lives in <RF-One Data Store>/migrations/).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rfone_data_store.database import get_database_url  # noqa: E402
from rfone_data_store import access_profiles as profile_models  # register profile tables
from rfone_data_store import legal_entity_registry as legal_dossier_metadata  # register Legal Entity dossier tables
from rfone_data_store import shift_week_storage as shift_schedule_metadata  # register central Shift tables
from rfone_data_store.models import Base  # noqa: E402
from rfone_data_store import email_service  # noqa: E402,F401
from rfone_data_store.interviews import models as interview_models  # noqa: E402,F401

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    # Keep the caller's loggers: migrations also run in-process (bootstrap of a
    # new private database) and must not silence its warnings (MIGRATIONS.md).
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# The canonical RF-One schema — see rfone_data_store/models.py.
target_metadata = Base.metadata

# The database URL is resolved the same way the rest of this module resolves
# it (RFONE_DATABASE_URL env var → .env → local SQLite default), NOT hard-coded
# in alembic.ini — this lets the same migrations target the staging DB during
# ingestion (via ALEMBIC_DATABASE_URL_OVERRIDE) or a future PostgreSQL URL.
_url_override = os.environ.get("ALEMBIC_DATABASE_URL_OVERRIDE")
config.set_main_option("sqlalchemy.url", _url_override or get_database_url())

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def provision_selection_workspace_after_registry(*, ctx, step, heads, run_args):
    """Reproduce the historical Selection prerequisite on fresh PostgreSQL only.

    The already-applied Enrollment/Hire revisions must stay byte-identical.
    This callback runs in the same Alembic transaction immediately after the
    Registry revision, before the first Training FK into Selection. The caller
    installs it only for an empty PostgreSQL schema. Do not use live ORM DDL:
    later model changes must never rewrite this historical prerequisite.
    """
    if not step.is_upgrade or step.is_stamp or step.up_revision_id != "r9a120261113":
        return

    path = Path(__file__).with_name("selection_workspace_pg_bootstrap.sql")
    # The frozen file consists exclusively of CREATE TABLE/INDEX statements
    # and comments, without quoted semicolons or user-provided values.
    sql = "\n".join(
        line for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("--")
    )
    for statement in sql.split(";"):
        if statement.strip():
            ctx.connection.exec_driver_sql(statement.strip())


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    supplied_connection = config.attributes.get("connection")
    if supplied_connection is not None:
        context.configure(connection=supplied_connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
        return
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        # No existing schema is changed by this bootstrap, including a
        # deployed database at the same historical Registry revision.
        # Finish the inspection transaction before Alembic manages its own.
        fresh_postgresql = False
        if connection.dialect.name == "postgresql":
            with connection.begin():
                fresh_postgresql = not connection.scalar(text("""
                    SELECT EXISTS (
                        SELECT 1 FROM pg_catalog.pg_class AS c
                        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
                          AND n.nspname NOT LIKE 'pg_toast%'
                          AND n.nspname NOT LIKE 'pg_temp_%'
                          AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
                    )
                """))
        context.configure(
            connection=connection, target_metadata=target_metadata,
            on_version_apply=(
                [provision_selection_workspace_after_registry]
                if fresh_postgresql else []
            ),
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
