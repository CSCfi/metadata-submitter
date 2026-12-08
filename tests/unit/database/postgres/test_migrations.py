"""Test the Alembic migrations against a temporary SQLite database."""

import pytest
import sqlalchemy as sa
from alembic import command

from metadata_backend.database.postgres.models import (
    UNIQUE_INDEX_OBJECTS_OBJECT_NAME,
    UNIQUE_INDEX_SUBMISSIONS_SUBMISSION_NAME,
)
from metadata_backend.database.postgres.repository import (
    _alembic_config,
    create_engine,
    get_sqllite_db_url,
    migrate_schema,
)


def _execute(path, statement: str, parameters: dict[str, object] | None = None) -> None:
    engine = sa.create_engine(f"sqlite:///{path}")
    try:
        with engine.begin() as connection:
            connection.execute(sa.text(statement), parameters or {})
    finally:
        engine.dispose()


def _indexes(path) -> set[str]:
    engine = sa.create_engine(f"sqlite:///{path}")
    try:
        with engine.connect() as connection:
            inspector = sa.inspect(connection)
            return {index["name"] for table in ("submissions", "objects") for index in inspector.get_indexes(table)}
    finally:
        engine.dispose()


def _add_submission(path, submission_id: str, name: str) -> None:
    _execute(
        path,
        "INSERT INTO submissions (submission_id, name, project_id, workflow, document) "
        "VALUES (:submission_id, :name, 'project', 'Bigpicture', '{}')",
        {"submission_id": submission_id, "name": name},
    )


def _add_object(path, object_id: str, name: str | None) -> None:
    _execute(
        path,
        "INSERT INTO objects (object_id, name, object_type, submission_id, project_id, object) "
        "VALUES (:object_id, :name, 'sample', 'submission_1', 'project', :object)",
        {"object_id": object_id, "name": name, "object": b"<sample/>"},
    )


NEW_INDEXES = {
    UNIQUE_INDEX_SUBMISSIONS_SUBMISSION_NAME,
    UNIQUE_INDEX_OBJECTS_OBJECT_NAME,
    "ix_submissions_published",
}


async def test_migration_20261203_01(monkeypatch, tmp_path):
    """Test that migration 20261203_01 creates the indexes."""
    path = tmp_path / "migrate.db"
    monkeypatch.setenv("DATABASE_URL", get_sqllite_db_url(str(path)))

    # A new database is created from the models at the latest revision.
    engine = await create_engine()
    await engine.dispose()
    assert NEW_INDEXES <= _indexes(path)

    # Go back to 20261016_01, the revision before 20261203_01, and store duplicate names.
    command.downgrade(_alembic_config(), "20261016_01")
    assert NEW_INDEXES.isdisjoint(_indexes(path))

    _add_submission(path, "submission_1", "dataset")
    _add_submission(path, "submission_2", "dataset")
    _add_object(path, "object_1", "sample")
    _add_object(path, "object_2", "sample")
    # Objects without a name are not duplicates.
    _add_object(path, "object_3", None)
    _add_object(path, "object_4", None)

    # The upgrade to 20261203_01 refuses to run while there are duplicate names. It reports the
    # duplicates of both tables in one error, and creates none of the indexes, not even the
    # non-unique index of the publication dates.
    with pytest.raises(RuntimeError) as ex:
        migrate_schema()
    assert "project_id 'project', name 'dataset' (2 submissions)" in str(ex.value)
    assert "project_id 'project', object_type 'sample', name 'sample' (2 objects)" in str(ex.value)
    assert NEW_INDEXES.isdisjoint(_indexes(path))

    # Once the duplicates are removed, the indexes are created.
    _execute(path, "DELETE FROM objects WHERE object_id = 'object_2'")
    _execute(path, "DELETE FROM submissions WHERE submission_id = 'submission_2'")
    migrate_schema()
    assert NEW_INDEXES <= _indexes(path)

    # The indexes reject duplicate names.
    with pytest.raises(sa.exc.IntegrityError):
        _add_submission(path, "submission_3", "dataset")
    with pytest.raises(sa.exc.IntegrityError):
        _add_object(path, "object_5", "sample")
