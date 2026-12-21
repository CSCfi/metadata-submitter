"""Test the admin CLI."""

import logging
import sys
import uuid
from datetime import datetime, timezone

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import text, update

from metadata_backend.api.exceptions import SystemException, UserException
from metadata_backend.api.models.submission import SubmissionWorkflow
from metadata_backend.api.services.openbao import _DIRECT_KIND, _ENVELOPE_KIND, SD_SUBMIT_MAGIC
from metadata_backend.conf.openbao import DIRECT, ENVELOPE
from metadata_backend.database.postgres.models import Base, ObjectEntity, SubmissionEntity
from metadata_backend.database.postgres.repository import (
    ERROR_NO_SCHEMA_VERSION,
    ERROR_NO_TABLES,
    ERROR_SCHEMA_DIFFERS,
    _alembic_config,
    create_engine,
    create_session_factory,
    get_sqllite_db_url,
    schema_revisions,
)
from metadata_backend.database.postgres.services.object import decode_object, is_encrypted
from metadata_backend.database.postgres.services.submission_move import SubmissionMove
from metadata_backend.scripts import admin
from metadata_backend.scripts.admin import (
    ERROR_HAS_TABLES,
    STAMP_LATEST_WARNING,
    STAMP_REVISION_WARNING,
    create_database,
    main,
    move_submission,
    reencrypt_objects,
    stamp_database,
    upgrade_database,
)
from tests.unit.database.postgres.helpers import create_submission_entity
from tests.unit.openbao import MockOpenBaoService
from tests.unit.sqlite import execute, head_revision, schema_version, table_names

DOCUMENT = '<TEST alias="1"><VALUE>test</VALUE></TEST>'


def _kind(obj: bytes) -> int:
    """Return the byte saying how a stored object was encrypted."""

    return obj[len(SD_SUBMIT_MAGIC)]


def set_openbao_env(monkeypatch, openbao: MockOpenBaoService) -> None:
    monkeypatch.setenv("OPENBAO_URL", "http://openbao:8200")
    monkeypatch.setenv("OPENBAO_TOKEN", "test-token")
    monkeypatch.setenv("OPENBAO_OBJECT_KEY_NAME", "test-key")
    monkeypatch.setattr(admin, "OpenBaoService", lambda: openbao)


def answer(monkeypatch, text_: str) -> list[str]:
    """Answer the confirmation prompt, and return the prompts shown."""
    prompts = []

    def _input(prompt: str) -> str:
        prompts.append(prompt)
        return text_

    monkeypatch.setattr("builtins.input", _input)
    return prompts


@pytest.fixture
async def database(monkeypatch, tmp_path):
    """A database of the script's own, so it commits without the session fixture's transaction."""

    monkeypatch.setenv("DATABASE_URL", get_sqllite_db_url(str(tmp_path / "admin.db")))
    engine = await create_engine()
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


async def _add_objects(session_factory, objects: list[bytes]) -> list[str]:
    """Store the given objects as they are, and return their object ids."""

    submission = SubmissionEntity(
        submission_id=f"submission_{uuid.uuid4()}",
        name="test",
        project_id="test",
        workflow="Bigpicture",
        document={},
    )
    entities = [
        ObjectEntity(
            object_id=f"object_{uuid.uuid4()}",
            name=f"name_{uuid.uuid4()}",
            object_type="test",
            submission_id=submission.submission_id,
            project_id="test",
            object=obj,
        )
        for obj in objects
    ]

    async with session_factory() as session, session.begin():
        session.add(submission)
        session.add_all(entities)

    return [entity.object_id for entity in entities]


async def _read_objects(session_factory, object_ids: list[str]) -> list[bytes]:
    """Read the stored objects as they are, without decoding them."""

    async with session_factory() as session:
        result = await session.execute(text("SELECT object_id, object FROM objects"))
        stored = {object_id: bytes(obj) for object_id, obj in result}

    return [stored[object_id] for object_id in object_ids]


# reencrypt-objects


async def test_objects_are_encrypted(database, monkeypatch) -> None:
    openbao = MockOpenBaoService()
    object_ids = await _add_objects(database, [DOCUMENT.encode("utf-8")])

    set_openbao_env(monkeypatch, openbao)
    await reencrypt_objects()

    for obj in await _read_objects(database, object_ids):
        assert is_encrypted(obj)
        assert await decode_object(obj, openbao) == DOCUMENT


async def test_reencryption_keeps_modified_time(database, monkeypatch) -> None:
    """Re-encryption does not change an object's content, so its modified time is kept."""
    openbao = MockOpenBaoService()
    [object_id] = await _add_objects(database, [DOCUMENT.encode("utf-8")])
    modified = datetime(2020, 1, 1, tzinfo=timezone.utc)
    async with database() as session, session.begin():
        await session.execute(update(ObjectEntity).where(ObjectEntity.object_id == object_id).values(modified=modified))

    set_openbao_env(monkeypatch, openbao)
    await reencrypt_objects()

    async with database() as session:
        obj = await session.get(ObjectEntity, object_id)
        assert obj is not None
        assert is_encrypted(obj.object)
        assert obj.modified.replace(tzinfo=timezone.utc) == modified


async def test_objects_are_re_encrypted(database, monkeypatch) -> None:
    openbao = MockOpenBaoService(ENVELOPE, asymmetric=False)
    written = await openbao.encrypt_direct(DOCUMENT)
    assert _kind(written) == _DIRECT_KIND

    object_ids = await _add_objects(database, [written])

    set_openbao_env(monkeypatch, openbao)
    await reencrypt_objects()

    for obj in await _read_objects(database, object_ids):
        assert _kind(obj) == _ENVELOPE_KIND
        assert await decode_object(obj, openbao) == DOCUMENT


async def test_object_changed_during_reencryption_is_skipped(database, monkeypatch, caplog) -> None:
    """An object the server changes while it is being re-encrypted keeps the server's content.

    The objects are not locked while they are re-encrypted, so the server can change one between its
    read and its write-back. The write-back then leaves it alone instead of restoring its old content.
    """
    openbao = MockOpenBaoService()
    changed_document = '<TEST alias="2"><VALUE>changed</VALUE></TEST>'
    updated_document = '<TEST alias="2"><VALUE>updated</VALUE></TEST>'.encode("utf-8")
    changed_id, unchanged_id = await _add_objects(
        database, [changed_document.encode("utf-8"), DOCUMENT.encode("utf-8")]
    )

    encrypt = openbao.encrypt

    async def encrypt_while_server_writes(document: str) -> bytes:
        # While the changed object is being re-encrypted, after its batch was read and before it is
        # written back, the server writes new content to it.
        if document == changed_document:
            async with database() as session, session.begin():
                await session.execute(
                    text("UPDATE objects SET object = :object WHERE object_id = :object_id"),
                    {"object": updated_document, "object_id": changed_id},
                )
        return await encrypt(document)

    monkeypatch.setattr(openbao, "encrypt", encrypt_while_server_writes)
    set_openbao_env(monkeypatch, openbao)
    caplog.set_level(logging.INFO, logger="server")
    await reencrypt_objects()

    assert (
        "Re-encrypted 1 metadata objects in total, skipped 1 that the server changed or deleted meanwhile."
        in caplog.messages
    )
    changed_object, unchanged_object = await _read_objects(database, [changed_id, unchanged_id])
    assert changed_object == updated_document
    assert is_encrypted(unchanged_object)
    assert await decode_object(unchanged_object, openbao) == DOCUMENT


async def test_object_deleted_during_reencryption_is_skipped(database, monkeypatch, caplog) -> None:
    """An object the server deletes while it is being re-encrypted stays deleted, and is counted as skipped."""
    openbao = MockOpenBaoService()
    deleted_document = '<TEST alias="2"><VALUE>deleted</VALUE></TEST>'
    deleted_id, kept_id = await _add_objects(database, [deleted_document.encode("utf-8"), DOCUMENT.encode("utf-8")])

    encrypt = openbao.encrypt

    async def encrypt_while_server_deletes(document: str) -> bytes:
        # After its batch was read and before it is written back, the server deletes the object.
        if document == deleted_document:
            async with database() as session, session.begin():
                await session.execute(
                    text("DELETE FROM objects WHERE object_id = :object_id"), {"object_id": deleted_id}
                )
        return await encrypt(document)

    monkeypatch.setattr(openbao, "encrypt", encrypt_while_server_deletes)
    set_openbao_env(monkeypatch, openbao)
    caplog.set_level(logging.INFO, logger="server")
    await reencrypt_objects()

    assert (
        "Re-encrypted 1 metadata objects in total, skipped 1 that the server changed or deleted meanwhile."
        in caplog.messages
    )
    async with database() as session:
        stored = set((await session.execute(text("SELECT object_id FROM objects"))).scalars())
    assert deleted_id not in stored
    [kept_object] = await _read_objects(database, [kept_id])
    assert await decode_object(kept_object, openbao) == DOCUMENT


async def test_invalid_key_fails_before_reencryption(database, monkeypatch) -> None:
    """Attempt to use an asymmetric key for direct encryption."""
    openbao = MockOpenBaoService(DIRECT, asymmetric=True)
    object_ids = await _add_objects(database, [DOCUMENT.encode("utf-8")])

    set_openbao_env(monkeypatch, openbao)
    # Re-encryption should fail because direct encryption requires a symmetric key.
    with pytest.raises(SystemException, match="requires a symmetric"):
        await reencrypt_objects()

    assert await _read_objects(database, object_ids) == [DOCUMENT.encode("utf-8")]


async def test_missing_url_fails_before_reencryption(database, monkeypatch) -> None:
    """Attempt to re-encrypt without OPENBAO_URL."""
    openbao = MockOpenBaoService()
    written = await openbao.encrypt(DOCUMENT)
    object_ids = await _add_objects(database, [written])

    monkeypatch.delenv("OPENBAO_URL", raising=False)
    # Re-encryption should fail.
    with pytest.raises(
        SystemException,
        match=r"^OPENBAO_URL and OPENBAO_OBJECT_KEY_NAME are required to encrypt metadata objects\.$",
    ):
        await reencrypt_objects()

    assert await _read_objects(database, object_ids) == [written]


# move-submission


async def _add_submission(session_factory, *, is_ingested: bool = True) -> SubmissionEntity:
    """Store a published Bigpicture submission with one object."""
    submission = create_submission_entity(workflow=SubmissionWorkflow.BP, is_published=True, is_ingested=is_ingested)
    submission.submission_id = f"submission_{uuid.uuid4()}"
    obj = ObjectEntity(
        object_id=f"object_{uuid.uuid4()}",
        name="sample",
        object_type="sample",
        submission_id=submission.submission_id,
        project_id=submission.project_id,
        object=b"<sample/>",
    )
    async with session_factory() as session, session.begin():
        session.add(submission)
        session.add(obj)
    return submission


async def _read_project_ids(session_factory, submission_id: str) -> tuple[str, str, set[str]]:
    """Return the project of the submission, of its document, and of its objects."""
    async with session_factory() as session:
        submission = await session.get(SubmissionEntity, submission_id)
        objects = (
            await session.execute(
                text("SELECT project_id FROM objects WHERE submission_id = :id"), {"id": submission_id}
            )
        ).scalars()
        return submission.project_id, submission.document["projectId"], set(objects)


async def test_move_submission_confirmed(database, monkeypatch, audit_records) -> None:
    submission = await _add_submission(database)
    source_project_id = submission.project_id
    target_project_id = "target_project"
    prompts = answer(monkeypatch, submission.submission_id)
    monkeypatch.setattr("metadata_backend.scripts.admin.getpass.getuser", lambda: "operator1")

    assert await move_submission(submission.submission_id, target_project_id) == SubmissionMove(
        submission_id=submission.submission_id,
        name=submission.name,
        source_project_id=source_project_id,
        target_project_id=target_project_id,
    )

    assert source_project_id in prompts[0] and target_project_id in prompts[0]
    [record] = audit_records()
    del record["time"]
    # A command is not a request, so the record has no caller field, and names the operator instead.
    assert record == {
        "levelname": "AUDIT",
        "action": "submission.move",
        "message": f"Submission moved from project '{source_project_id}' to project '{target_project_id}'",
        "submission_id": submission.submission_id,
        "source_project_id": source_project_id,
        "target_project_id": target_project_id,
        "operator": "operator1",
    }
    assert await _read_project_ids(database, submission.submission_id) == (
        target_project_id,
        target_project_id,
        {target_project_id},
    )


async def test_move_submission_aborted(database, monkeypatch, audit_records) -> None:
    submission = await _add_submission(database)
    source_project_id = submission.project_id
    target_project_id = "target_project"
    # The operator will answer the confirmation prompt with a near miss of the submission id. The
    # answer is evaluated when move_submission asks for confirmation.
    answer(monkeypatch, submission.submission_id[:-1])

    # Anything but the exact submission id aborts the move.
    assert await move_submission(submission.submission_id, target_project_id) is None
    # Nothing was moved, so nothing is audited.
    assert audit_records() == []

    assert await _read_project_ids(database, submission.submission_id) == (
        source_project_id,
        source_project_id,
        {source_project_id},
    )


async def test_move_submission_refused_before_confirmation(database, monkeypatch) -> None:
    submission = await _add_submission(database, is_ingested=False)
    source_project_id = submission.project_id
    target_project_id = "target_project"
    prompts = answer(monkeypatch, submission.submission_id)

    with pytest.raises(UserException) as ex:
        await move_submission(submission.submission_id, target_project_id)
    assert str(ex.value) == (
        f"Submission '{submission.submission_id}' can be moved to another project only once it has been "
        "published and ingested."
    )

    assert prompts == []
    assert await _read_project_ids(database, submission.submission_id) == (
        source_project_id,
        source_project_id,
        {source_project_id},
    )


def test_main_reports_refusal_without_traceback(monkeypatch, capsys) -> None:
    target_project_id = "target_project"

    async def _refuse(submission_id: str, target_project_id: str) -> SubmissionMove | None:
        raise UserException(f"Submission '{submission_id}' can't be moved to '{target_project_id}'.")

    monkeypatch.setattr(admin, "move_submission", _refuse)
    monkeypatch.setattr(sys, "argv", ["admin", "move-submission", "submission", target_project_id])

    with pytest.raises(SystemExit) as ex:
        main()

    assert ex.value.code == 1
    assert capsys.readouterr().err == f"Error: Submission 'submission' can't be moved to '{target_project_id}'.\n"


# database create, upgrade and stamp


def _create_tables_without_alembic_version(path) -> None:
    """Create the tables without the alembic_version table, which records the schema version."""

    engine = sa.create_engine(f"sqlite:///{path}")
    try:
        with engine.begin() as connection:
            Base.metadata.create_all(connection)
    finally:
        engine.dispose()


def test_create_database(sqlite_database_path) -> None:
    create_database()

    assert table_names(sqlite_database_path) == set(Base.metadata.tables) | {"alembic_version"}
    assert schema_version(sqlite_database_path) == head_revision()


def test_create_database_has_tables(sqlite_database_path) -> None:
    """A database that already has the tables is left as it is."""

    _create_tables_without_alembic_version(sqlite_database_path)

    with pytest.raises(UserException, match=ERROR_HAS_TABLES):
        create_database()

    assert "alembic_version" not in table_names(sqlite_database_path)


async def test_upgrade_database(sqlite_database_path) -> None:
    """Upgrading a database at the previous schema version brings it to the latest version."""

    # Create the tables at the latest version, then downgrade them to the previous version.
    engine = await create_engine()
    await engine.dispose()
    previous = ScriptDirectory.from_config(_alembic_config()).get_revision(head_revision()).down_revision
    command.downgrade(_alembic_config(), "-1")
    assert schema_version(sqlite_database_path) == previous

    upgrade_database()

    assert schema_version(sqlite_database_path) == head_revision()


def test_upgrade_database_no_tables(sqlite_database_path) -> None:
    """Upgrading a database without any of the tables is refused, and no tables are created."""

    with pytest.raises(UserException, match=ERROR_NO_TABLES):
        upgrade_database()

    assert table_names(sqlite_database_path) == set()


def test_upgrade_database_no_version(sqlite_database_path) -> None:
    """Upgrading tables without the alembic_version table, for example created with create.sql, is refused."""

    _create_tables_without_alembic_version(sqlite_database_path)

    with pytest.raises(SystemException, match=ERROR_NO_SCHEMA_VERSION):
        upgrade_database()

    assert "alembic_version" not in table_names(sqlite_database_path)


def test_stamp_database(sqlite_database_path, monkeypatch) -> None:
    """Tables that match the latest schema are stamped with the latest version once the operator confirms."""

    _create_tables_without_alembic_version(sqlite_database_path)
    prompts = answer(monkeypatch, head_revision())

    assert stamp_database() is True
    assert schema_version(sqlite_database_path) == head_revision()
    assert STAMP_LATEST_WARNING.format(revision=head_revision()) in prompts[0]


def test_stamp_database_extra_table_and_index(sqlite_database_path, monkeypatch) -> None:
    """A table and an index that exist only in the database do not stop the latest version from being recorded."""

    _create_tables_without_alembic_version(sqlite_database_path)
    execute(sqlite_database_path, "CREATE TABLE extra_table (id INTEGER)")
    execute(sqlite_database_path, "CREATE INDEX ix_extra ON submissions (name)")
    answer(monkeypatch, head_revision())

    assert stamp_database() is True
    assert schema_version(sqlite_database_path) == head_revision()


def test_stamp_database_aborted(sqlite_database_path, monkeypatch) -> None:
    _create_tables_without_alembic_version(sqlite_database_path)
    answer(monkeypatch, "no")

    assert stamp_database() is False
    assert "alembic_version" not in table_names(sqlite_database_path)


def test_stamp_database_schema_differs(sqlite_database_path, monkeypatch) -> None:
    """Tables that differ from the latest schema are not stamped with the latest version, and nothing is asked."""

    _create_tables_without_alembic_version(sqlite_database_path)
    execute(sqlite_database_path, "DROP INDEX uq_objects_object_name")
    prompts = answer(monkeypatch, head_revision())

    with pytest.raises(UserException, match=ERROR_SCHEMA_DIFFERS):
        stamp_database()

    assert prompts == []
    assert "alembic_version" not in table_names(sqlite_database_path)


def test_stamp_database_revision(sqlite_database_path, monkeypatch) -> None:
    """An older version is recorded, without comparing the tables, once the operator confirms."""

    revision = schema_revisions()[1]
    _create_tables_without_alembic_version(sqlite_database_path)
    execute(sqlite_database_path, "DROP INDEX uq_objects_object_name")
    prompts = answer(monkeypatch, revision)

    assert stamp_database(revision) is True
    assert schema_version(sqlite_database_path) == revision
    assert STAMP_REVISION_WARNING.format(revision=revision) in prompts[0]


def test_stamp_database_unknown_revision(sqlite_database_path, monkeypatch) -> None:
    _create_tables_without_alembic_version(sqlite_database_path)
    prompts = answer(monkeypatch, "20990101_01")

    with pytest.raises(UserException, match="Schema version '20990101_01' does not exist"):
        stamp_database("20990101_01")

    assert prompts == []
    assert "alembic_version" not in table_names(sqlite_database_path)


async def test_stamp_database_version_recorded(sqlite_database_path, monkeypatch) -> None:
    """Stamping a database that already records a schema version is refused without asking for confirmation."""

    # Create the tables at the latest version.
    engine = await create_engine()
    await engine.dispose()
    prompts = answer(monkeypatch, head_revision())

    with pytest.raises(UserException, match=f"already records schema version {head_revision()}"):
        stamp_database()

    assert prompts == []


def test_stamp_database_no_tables(sqlite_database_path) -> None:
    with pytest.raises(UserException, match=ERROR_NO_TABLES):
        stamp_database()

    assert table_names(sqlite_database_path) == set()


def test_main_database_stamp_revision(sqlite_database_path, monkeypatch) -> None:
    """The version given on the command line is the one recorded."""

    revision = schema_revisions()[1]
    _create_tables_without_alembic_version(sqlite_database_path)
    answer(monkeypatch, revision)
    monkeypatch.setattr(sys, "argv", ["admin", "database", "stamp", revision])

    main()

    assert schema_version(sqlite_database_path) == revision


def test_main_database_create(sqlite_database_path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", ["admin", "database", "create"])

    main()

    assert schema_version(sqlite_database_path) == head_revision()


async def test_main_database_upgrade(sqlite_database_path, monkeypatch) -> None:
    """The upgrade command brings a database at the previous schema version to the latest version."""

    # Create the tables at the latest version, then downgrade them to the previous version.
    engine = await create_engine()
    await engine.dispose()
    command.downgrade(_alembic_config(), "-1")
    monkeypatch.setattr(sys, "argv", ["admin", "database", "upgrade"])

    main()

    assert schema_version(sqlite_database_path) == head_revision()
