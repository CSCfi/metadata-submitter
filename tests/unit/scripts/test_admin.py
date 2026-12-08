"""Test the admin CLI."""

import sys
import uuid

import pytest
from sqlalchemy import text

from metadata_backend.api.exceptions import SystemException, UserException
from metadata_backend.api.models.submission import SubmissionWorkflow
from metadata_backend.api.services.openbao import _DIRECT_KIND, _ENVELOPE_KIND, SD_SUBMIT_MAGIC
from metadata_backend.conf.openbao import DIRECT, ENVELOPE
from metadata_backend.database.postgres.models import ObjectEntity, SubmissionEntity
from metadata_backend.database.postgres.repository import create_engine, create_session_factory, get_sqllite_db_url
from metadata_backend.database.postgres.services.object import decode_object, is_encrypted
from metadata_backend.database.postgres.services.submission_move import SubmissionMove
from metadata_backend.scripts import admin
from metadata_backend.scripts.admin import main, move_submission, reencrypt_objects
from tests.unit.database.postgres.helpers import create_submission_entity
from tests.unit.openbao import MockOpenBaoService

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


async def test_move_submission_confirmed(database, monkeypatch) -> None:
    submission = await _add_submission(database)
    source_project_id = submission.project_id
    target_project_id = "target_project"
    prompts = answer(monkeypatch, submission.submission_id)

    assert await move_submission(submission.submission_id, target_project_id) == SubmissionMove(
        submission_id=submission.submission_id,
        name=submission.name,
        source_project_id=source_project_id,
        target_project_id=target_project_id,
    )

    assert source_project_id in prompts[0] and target_project_id in prompts[0]
    assert await _read_project_ids(database, submission.submission_id) == (
        target_project_id,
        target_project_id,
        {target_project_id},
    )


async def test_move_submission_aborted(database, monkeypatch) -> None:
    submission = await _add_submission(database)
    source_project_id = submission.project_id
    target_project_id = "target_project"
    # The operator will answer the confirmation prompt with a near miss of the submission id. The
    # answer is evaluated when move_submission asks for confirmation.
    answer(monkeypatch, submission.submission_id[:-1])

    # Anything but the exact submission id aborts the move.
    assert await move_submission(submission.submission_id, target_project_id) is None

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
