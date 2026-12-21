"""Test the Alembic migrations against a temporary PostgreSQL database."""

import asyncio
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext

from metadata_backend.api.exceptions import SystemException
from metadata_backend.database.postgres.models import Base
from metadata_backend.database.postgres.repository import (
    ERROR_NO_SCHEMA_VERSION,
    _alembic_config,
    _schema_matches,
    create_engine,
    latest_revision,
    migrate_schema,
    stamp_schema,
)

from .conf import nbis_database_url

pytestmark = pytest.mark.skipif(nbis_database_url is None, reason="Needs the NBIS database server.")

_XML = "<DATASET><TITLE>Migrated</TITLE></DATASET>"

_CREATE_SQL = Path(__file__).parents[2] / "metadata_backend" / "database" / "postgres" / "schema" / "create.sql"


async def _create_schema() -> None:
    """Create the schema as the server does when it starts."""
    engine = await create_engine()
    await engine.dispose()


def _version(connection: sa.Connection) -> str | None:
    return MigrationContext.configure(connection).get_current_revision()


def test_downgrade_and_upgrade(temp_nbis_database_url):
    """Test that every migration downgrades to the bottom and upgrades back to the models' schema."""

    # A new database is created from the models and stamped with the latest revision.
    asyncio.run(_create_schema())

    engine = sa.create_engine(temp_nbis_database_url)
    try:
        with engine.begin() as connection:
            head = _version(connection)
            assert head is not None
            connection.execute(
                sa.text(
                    "INSERT INTO submissions (submission_id, name, project_id, workflow, metadata_version, document) "
                    "VALUES ('bp', 'bp', 'project', 'Bigpicture', '2.0', '{}')"
                )
            )
            connection.execute(
                sa.text(
                    "INSERT INTO objects (object_id, object_type, submission_id, project_id, object) "
                    "VALUES ('object', 'dataset', 'bp', 'project', :object)"
                ),
                {"object": _XML.encode("utf-8")},
            )

        command.downgrade(_alembic_config(), "base")
        with engine.connect() as connection:
            assert _version(connection) is None

            # The initial schema before migrations.
            inspector = sa.inspect(connection)
            assert "dispatches" not in inspector.get_table_names()
            assert "metadata_version" not in {column["name"] for column in inspector.get_columns("submissions")}
            assert {column["name"] for column in inspector.get_columns("objects")} >= {"xml_document", "document"}

        command.upgrade(_alembic_config(), "head")
        with engine.connect() as connection:
            assert _version(connection) == head

            # The schema after migrations.
            inspector = sa.inspect(connection)
            assert "dispatches" in inspector.get_table_names()
            assert "metadata_version" in {column["name"] for column in inspector.get_columns("submissions")}
            objects_columns = {column["name"] for column in inspector.get_columns("objects")}
            assert "object" in objects_columns
            assert objects_columns.isdisjoint({"xml_document", "document"})

            # The schema matches the models again.
            assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []

            # The data survives the migrations.
            assert connection.execute(sa.text("SELECT metadata_version FROM submissions")).scalar_one() == "2.0"
            assert connection.execute(sa.text("SELECT object FROM objects")).scalar_one() == _XML.encode("utf-8")
    finally:
        engine.dispose()


def test_creation_and_migration_with_create_sql(temp_nbis_database_url):
    """
    Test creating the tables with create.sql, stamping them with the latest version and migrating them.

    Fails if create.sql does not match the models.
    """

    engine = sa.create_engine(temp_nbis_database_url)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(_CREATE_SQL.read_text())

        with engine.connect() as connection:
            assert _version(connection) is None
            assert _schema_matches(connection)

        # Without a recorded version, the database is not migrated.
        with pytest.raises(SystemException, match=ERROR_NO_SCHEMA_VERSION):
            migrate_schema()

        # A table and an index that exist only in the database are ignored, but an extra column is not.
        with engine.begin() as connection:
            connection.execute(sa.text("CREATE TABLE extra_table (id INTEGER PRIMARY KEY)"))
            connection.execute(sa.text("CREATE INDEX ix_extra ON submissions (name)"))
        with engine.connect() as connection:
            assert _schema_matches(connection)
        with engine.begin() as connection:
            connection.execute(sa.text("ALTER TABLE files ADD COLUMN extra INTEGER"))
        with engine.connect() as connection:
            assert not _schema_matches(connection)
        with engine.begin() as connection:
            connection.execute(sa.text("ALTER TABLE files DROP COLUMN extra"))

        stamp_schema(latest_revision())
        with engine.connect() as connection:
            assert _version(connection) == latest_revision()

        # The stamped database is migrated, with nothing left to apply.
        assert migrate_schema() is True
    finally:
        engine.dispose()
