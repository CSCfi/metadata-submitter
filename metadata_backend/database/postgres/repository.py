"""Postgres session."""

import os
import re
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import Connection, create_mock_engine, event, inspect, pool, text
from sqlalchemy import create_engine as create_sync_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from ...api.exceptions import SystemException, UserException
from ...conf.database import database_config
from .models import Base

SessionFactory = async_sessionmaker[AsyncSession]

_ALEMBIC_DIR = Path(__file__).parent / "alembic"


# Why a database whose tables record no schema version is not migrated.
ERROR_NO_SCHEMA_VERSION = (
    "The database has the server's tables but records no schema version, so the migrations it needs "
    "are unknown. Record the version of the tables with 'database stamp'."
)

# Why a database without any of the server's tables is not upgraded or stamped.
ERROR_NO_TABLES = "The database has none of the server's tables. Create them with 'database create'."

# Why a revision that is not one of the schema's migrations is not recorded.
ERROR_UNKNOWN_REVISION = "Schema version '{revision}' does not exist. The versions are: {revisions}."

# Why a database that already records its schema version is not stamped.
ERROR_VERSION_RECORDED = "The database already records schema version {version}. Upgrade it with 'database upgrade'."

# Why a database whose tables differ from the latest schema is not stamped with the latest version.
ERROR_SCHEMA_DIFFERS = "The database tables differ from the latest schema."


def _alembic_config() -> Config:
    """Return the Alembic configuration."""
    config = Config()
    config.set_main_option("script_location", str(_ALEMBIC_DIR))
    return config


def _has_tables(connection: Connection) -> bool:
    """Return true if any of the database tables have already been created."""
    return not set(inspect(connection).get_table_names()).isdisjoint(Base.metadata.tables)


def _stamp_schema(connection: Connection, revision: str = "head") -> None:
    """
    Record in the database of the connection that it has the schema of the given Alembic revision,
    the latest by default, without changing anything else.

    Args:
        connection: Synchronous SQLAlchemy connection.
        revision: The Alembic revision.
    """
    script_dir = ScriptDirectory.from_config(_alembic_config())
    MigrationContext.configure(connection).stamp(script_dir, revision)


def _create_schema(connection: Connection) -> bool:
    """
    Create the tables, with their indexes and constraints, from the models if the database has none
    and stamp the latest Alembic revision.

    Args:
        connection: Synchronous SQLAlchemy connection.

    Returns:
        True if the tables were created, False if the database already has some of them.
    """
    if _has_tables(connection):
        return False

    Base.metadata.create_all(connection)
    _stamp_schema(connection)
    return True


def get_sync_database_url() -> str:
    """Return the database URL given by the DATABASE_URL environment variable with a synchronous driver."""
    url = make_url(database_config().DATABASE_URL.get_secret_value())

    driver_map = {
        "postgresql+asyncpg": "postgresql+psycopg",
        "sqlite+aiosqlite": "sqlite",
    }
    if url.drivername in driver_map:
        url = url.set(drivername=driver_map[url.drivername])

    return URL.render_as_string(url, hide_password=False)


def create_schema() -> bool:
    """
    Create the tables, with their indexes and constraints, in the database given by the DATABASE_URL
    environment variable, as the server does when it first starts, and record that the database has
    the latest schema.

    Returns:
        True if the tables were created, False if the database already has some of them.
    """

    engine = create_sync_engine(get_sync_database_url(), poolclass=pool.NullPool)
    try:
        with engine.begin() as connection:
            return _create_schema(connection)
    finally:
        engine.dispose()


def migrate_schema() -> bool:
    """
    Apply the Alembic migrations to the database given by the DATABASE_URL environment variable.

    A database without any of the tables is left alone. There is nothing to migrate, and the server
    creates the tables with the latest schema when it first starts.

    Run before the server starts its event loop.

    Returns:
        True if the migrations were applied, False if the database has none of the tables.

    Raises:
        SystemException: If the database has the tables but records no schema version.
    """

    engine = create_sync_engine(get_sync_database_url(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            if not _has_tables(connection):
                return False
            version = MigrationContext.configure(connection).get_current_revision()
    finally:
        engine.dispose()

    # Without a recorded version, Alembic would apply every migration from the first one to tables
    # that may already have them.
    if version is None:
        raise SystemException(ERROR_NO_SCHEMA_VERSION)

    command.upgrade(_alembic_config(), "head")
    return True


def latest_revision() -> str:
    """
    Return the latest Alembic revision of the schema.

    Raises:
        SystemException: If there is no single latest revision, as when two migrations have the same parent.
    """
    script_dir = ScriptDirectory.from_config(_alembic_config())
    try:
        head = script_dir.get_current_head()
    except CommandError as ex:
        raise SystemException(str(ex)) from ex
    if head is None:
        raise SystemException("There are no schema migrations.")
    return head


def schema_revisions() -> list[str]:
    """Return the Alembic revisions of the schema, the latest first."""
    script_dir = ScriptDirectory.from_config(_alembic_config())
    return [script.revision for script in script_dir.walk_revisions()]


def _include_in_comparison(_: Any, name: str | None, type_: str, reflected: bool, compare_to: Any) -> bool:
    """Leave tables and indexes that exist only in the database out of the comparison."""
    return not (type_ in ("table", "index") and reflected and compare_to is None)


def _schema_matches(connection: Connection) -> bool:
    """
    Return true if the tables of the database of the connection match the latest schema.

    Args:
        connection: Synchronous SQLAlchemy connection.
    """
    context = MigrationContext.configure(
        connection,
        opts={
            "compare_type": True,
            "compare_server_default": True,
            "include_object": _include_in_comparison,
        },
    )
    return not compare_metadata(context, Base.metadata)


def _check_stamp(connection: Connection, revision: str) -> None:
    """
    Raise if the revision is not one of the migrations, if the database of the connection has none of
    the server's tables or already records a version, or, for the latest revision, if _schema_matches
    finds that the tables differ from the latest schema.

    Args:
        connection: Synchronous SQLAlchemy connection.
        revision: The Alembic revision.

    Raises:
        UserException: In any of these cases.
    """
    # The revision must be one of the migrations.
    revisions = schema_revisions()
    if revision not in revisions:
        raise UserException(ERROR_UNKNOWN_REVISION.format(revision=revision, revisions=", ".join(revisions)))

    # The database must have the server's tables.
    if not _has_tables(connection):
        raise UserException(ERROR_NO_TABLES)

    # The database must record no version yet.
    version = MigrationContext.configure(connection).get_current_revision()
    if version is not None:
        raise UserException(ERROR_VERSION_RECORDED.format(version=version))

    # For the latest revision, the tables must match the latest schema.
    if revision == latest_revision() and not _schema_matches(connection):
        raise UserException(ERROR_SCHEMA_DIFFERS)


def check_stamp(revision: str) -> None:
    """
    Run the checks of _check_stamp on the database given by the DATABASE_URL environment variable.

    Args:
        revision: The Alembic revision.

    Raises:
        UserException: If any of the checks of _check_stamp fails.
    """
    engine = create_sync_engine(get_sync_database_url(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            _check_stamp(connection, revision)
    finally:
        engine.dispose()


def stamp_schema(revision: str) -> None:
    """
    Record the given Alembic revision in the database given by the DATABASE_URL environment variable,
    without changing its tables.

    The database is checked, as check_stamp does, in the same transaction that records the revision.

    Args:
        revision: The Alembic revision.

    Raises:
        UserException: If any of the checks of _check_stamp fails.
    """
    engine = create_sync_engine(get_sync_database_url(), poolclass=pool.NullPool)
    try:
        with engine.begin() as connection:
            _check_stamp(connection, revision)
            _stamp_schema(connection, revision)
    finally:
        engine.dispose()


async def create_engine(db_url: str | None = None) -> AsyncEngine:
    """
    Create and return an asynchronous SQLAlchemy 2.0 engine.

    If the db_url is not provided, the DATABASE_URL environment variable will be used.

    Args:
        db_url: The database URL.

    Returns:
         Asynchronous SQLAlchemy 2.0 engine.
    """

    if db_url is None:
        db_url = database_config().DATABASE_URL.get_secret_value()

    # Hide bound parameters from SQL errors: they carry metadata documents and identifiers.
    engine = create_async_engine(db_url, pool_pre_ping=True, echo=False, hide_parameters=True)

    # Enable foreign keys in SQLite.
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def set_sqlite_pragma(dbapi_connection: sqlite3.Connection, _: object) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    # Create the schema if the database has none of the tables.
    async with engine.begin() as connection:
        await connection.run_sync(_create_schema)
    return engine


async def is_healthy(session_factory_provider: Callable[[], SessionFactory]) -> bool:
    session_factory = session_factory_provider()
    async with session_factory() as _session:
        try:
            await _session.execute(text("SELECT 1"))
            return True
        except Exception:
            return False


def save_schema(db_url: str = "postgresql+psycopg2://") -> None:
    """
    Save the SQL to create the schema.

    Args:
        db_url: The database URL.
    """

    sqls: list[str] = []

    # https://docs.sqlalchemy.org/en/20/core/engines.html#sqlalchemy.create_mock_engine
    def _compile_sql(_expr, _, *__, **___):  # type: ignore
        sql = str(_expr.compile(dialect=engine.dialect))
        print(sql)
        sqls.append(re.sub(r"[ \t]+$", "", sql, flags=re.MULTILINE).rstrip() + ";")

    engine = create_mock_engine(db_url, _compile_sql)
    Base.metadata.create_all(engine, checkfirst=False)

    schema_dir = os.path.join(os.path.dirname(__file__), "schema")
    os.makedirs(schema_dir, exist_ok=True)

    output_file = os.path.join(schema_dir, "create.sql")
    with open(output_file, "w", encoding="utf-8") as f:
        f.write("\n".join(sqls))


def get_sqllite_db_url(file: str) -> str:
    """
    Create and return Sqllite database url.

    Args:
        file: the file path
    Returns:
        Sqllite file database url.
    """
    return f"sqlite+aiosqlite:///{file}"


def create_session_factory(engine: AsyncEngine) -> SessionFactory:
    """
    Create session factory.

    Args:
        engine: Asynchronous SQLAlchemy 2.0 engine.

    Returns:
         Session factory.
    """
    return async_sessionmaker(bind=engine, expire_on_commit=False)


# Holds the database AsyncSession for each request in a task-local context variable. The
# AsyncSession is added and removed from the context variable, and the transaction is managed,
# by the SessionMiddleware. The transaction is started before the request processing beings,
# and ended after the request processing is completed but before the response is sent back.
_session_context: ContextVar[AsyncSession | None] = ContextVar("_session_context", default=None)

# Holds the session factory for each request, set by the SessionMiddleware alongside the session,
# so that committed_session can create a separate transaction.
session_factory_context: ContextVar[SessionFactory | None] = ContextVar("session_factory_context", default=None)

# Lets committed_session run its block in the caller's transaction when there is no session factory,
# for example in the unit tests.
allow_no_committed_session: ContextVar[bool] = ContextVar("allow_no_committed_session", default=False)

# How long committed_session waits for a row lock before it fails.
COMMITTED_SESSION_LOCK_TIMEOUT = "10s"


def session() -> AsyncSession:
    """
    Return an existing task-scoped AsyncSession.
    """
    _session = _session_context.get(None)
    if _session is None:
        raise SystemException("No active transaction")
    return _session


@asynccontextmanager
async def transaction(session_factory: SessionFactory) -> AsyncIterator[None]:
    """
    Run the block in a new transaction that the repositories use, committed when the block exits.

    For code that runs outside a request, such as the admin CLI and the background ingest scanner.
    The transaction is rolled back if the block raises.
    """
    async with session_factory() as _session:
        token = _session_context.set(_session)
        try:
            async with _session.begin():
                yield
        finally:
            _session_context.reset(token)


@asynccontextmanager
async def committed_session() -> AsyncIterator[None]:
    """
    Run the block in a new transaction that is committed when the block exits.

    Without a session factory, raises unless allow_no_committed_session is set.
    """
    session_factory = session_factory_context.get(None)
    if session_factory is None:
        if not allow_no_committed_session.get():
            raise SystemException("No session factory has been defined")
        # Run the block in the caller's transaction.
        yield
        return

    # The transaction is committed when the block exits, or rolled back if it raises.
    async with session_factory() as _session, _session.begin():
        if _session.bind.dialect.name == "postgresql":
            await _session.execute(text(f"SET LOCAL lock_timeout = '{COMMITTED_SESSION_LOCK_TIMEOUT}'"))
        token = _session_context.set(_session)
        try:
            yield
        finally:
            _session_context.reset(token)


# python -m metadata_backend.database.postgres.repository
if __name__ == "__main__":
    save_schema()
