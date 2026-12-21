"""Helpers for the tests of the database schema, which use the temporary SQLite database of sqlite_database_path."""

from pathlib import Path

import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory

from metadata_backend.database.postgres.repository import _ALEMBIC_DIR


def head_revision() -> str:
    """Return the latest Alembic revision, read without the code under test."""

    config = Config()
    config.set_main_option("script_location", str(_ALEMBIC_DIR))
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    return head


def execute(path: Path, statement: str, parameters: dict[str, object] | None = None) -> None:
    """Run an SQL statement in the SQLite database and commit it."""

    engine = sa.create_engine(f"sqlite:///{path}")
    try:
        with engine.begin() as connection:
            connection.execute(sa.text(statement), parameters or {})
    finally:
        engine.dispose()


def table_names(path: Path) -> set[str]:
    """Return the names of the tables in the SQLite database."""

    engine = sa.create_engine(f"sqlite:///{path}")
    try:
        with engine.connect() as connection:
            return set(sa.inspect(connection).get_table_names())
    finally:
        engine.dispose()


def schema_version(path: Path) -> str | None:
    """Return the schema version recorded in the SQLite database, or None if there is none."""

    engine = sa.create_engine(f"sqlite:///{path}")
    try:
        with engine.connect() as connection:
            if "alembic_version" not in sa.inspect(connection).get_table_names():
                return None
            return connection.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one_or_none()
    finally:
        engine.dispose()
