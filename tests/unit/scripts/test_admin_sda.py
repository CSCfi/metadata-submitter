"""Tests for the admin CLI's sda commands, which list and retry cancelled SDA ingest."""

import json
import sys
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from metadata_backend.api.exceptions import UserException
from metadata_backend.api.models.models import IngestErrorType, IngestStatus
from metadata_backend.api.models.submission import SubmissionWorkflow
from metadata_backend.database.postgres.models import DispatchEntity, FileEntity, SubmissionEntity
from metadata_backend.database.postgres.repository import create_engine, create_session_factory, get_sqllite_db_url
from metadata_backend.scripts import admin
from metadata_backend.scripts.admin import main, sda_list_cancelled, sda_retry_cancelled
from tests.unit.database.postgres.helpers import create_submission_entity


@pytest.fixture
async def database(monkeypatch, tmp_path):
    """A temporary SQLite database for the admin commands.

    The commands open and commit their own transactions, which the shared session fixture would not allow.
    """

    monkeypatch.setenv("DATABASE_URL", get_sqllite_db_url(str(tmp_path / "admin.db")))
    engine = await create_engine()
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


async def _add_submission(session_factory, *, is_ingested: bool = False) -> SubmissionEntity:
    """Store a published Bigpicture submission."""
    submission = create_submission_entity(workflow=SubmissionWorkflow.BP, is_published=True, is_ingested=is_ingested)
    submission.submission_id = f"submission_{uuid.uuid4()}"
    async with session_factory() as session, session.begin():
        session.add(submission)
    return submission


async def _add_cancelled_submission(session_factory, *, is_ingested: bool = False) -> SubmissionEntity:
    """Store a published Bigpicture submission with two cancelled files and three other files.

    Each file's id names its state, and its path is the id with '.c4gh'. The cancelled files have a user error,
    which SDA reported, and a permanent error. The others have a transient error, which is not cancelled, or are in
    progress. Every file has a request recorded, and the submission a dataset request.
    """
    submission = await _add_submission(session_factory, is_ingested=is_ingested)
    submission_id = submission.submission_id

    def _dispatch(action: str, target: str = "") -> DispatchEntity:
        return DispatchEntity(
            submission_id=submission_id,
            service="sda_admin",
            action=action,
            target=target,
            dispatched_at=datetime.now(timezone.utc),
            attempts=1,
        )

    async with session_factory() as session, session.begin():
        session.add_all(
            FileEntity(
                file_id=file_id,
                submission_id=submission_id,
                path=f"{file_id}.c4gh",
                ingest_status=status,
                ingest_error=error,
                ingest_error_type=error_type,
                ingest_error_count=1 if error_type else None,
            )
            for file_id, status, error, error_type in (
                ("user_error", IngestStatus.ERROR, "Admin API reported fileStatus=error", IngestErrorType.USER_ERROR),
                ("permanent_error", IngestStatus.ERROR, "Bad file path", IngestErrorType.PERMANENT_ERROR),
                ("transient_error", IngestStatus.ERROR, "Timeout", IngestErrorType.TRANSIENT_ERROR),
                ("uploaded", IngestStatus.UPLOADED, None, None),
                ("ready", IngestStatus.READY, None, None),
            )
        )
        session.add_all(
            [
                _dispatch("file_ingest", "user_error"),
                _dispatch("file_accession", "permanent_error"),
                _dispatch("file_ingest", "transient_error"),
                _dispatch("file_ingest", "uploaded"),
                _dispatch("file_accession", "ready"),
                _dispatch("dataset_create"),
            ]
        )
    return submission


async def _read_files(session_factory) -> dict[str, tuple[IngestStatus, IngestErrorType | None]]:
    """Read every file's status and error type, by file id."""
    async with session_factory() as session:
        rows = await session.execute(text("SELECT file_id, ingest_status, ingest_error_type FROM files"))
        return {
            file_id: (IngestStatus(status), IngestErrorType(error_type) if error_type else None)
            for file_id, status, error_type in rows
        }


async def _read_dispatches(session_factory) -> set[tuple[str, str]]:
    async with session_factory() as session:
        return {
            (action, target) for action, target in await session.execute(text("SELECT action, target FROM dispatches"))
        }


async def test_list_cancelled(database, capsys) -> None:
    submission = await _add_cancelled_submission(database)
    # A submission without cancelled files is not listed.
    await _add_submission(database)

    await sda_list_cancelled()

    # Ordered by path. The file with a transient error is not cancelled.
    assert json.loads(capsys.readouterr().out) == [
        {
            "submission_id": submission.submission_id,
            "name": submission.name,
            "project_id": submission.project_id,
            "files": [
                {
                    "file_id": "permanent_error",
                    "path": "permanent_error.c4gh",
                    "ingest_status": "error",
                    "ingest_error": "Bad file path",
                    "ingest_error_type": "permanent_error",
                    "ingest_error_count": 1,
                },
                {
                    "file_id": "user_error",
                    "path": "user_error.c4gh",
                    "ingest_status": "error",
                    "ingest_error": "Admin API reported fileStatus=error",
                    "ingest_error_type": "user_error",
                    "ingest_error_count": 1,
                },
            ],
        }
    ]


async def test_list_cancelled_without_cancelled_files(database, capsys) -> None:
    await _add_submission(database)

    assert await sda_list_cancelled() == []
    assert json.loads(capsys.readouterr().out) == []


async def test_retry_cancelled(database) -> None:
    submission = await _add_cancelled_submission(database)

    retried = await sda_retry_cancelled(submission.submission_id)

    # The files as they were before the retry.
    assert [(file.file_id, file.ingest_error_type) for file in retried.files] == [
        ("permanent_error", IngestErrorType.PERMANENT_ERROR),
        ("user_error", IngestErrorType.USER_ERROR),
    ]
    # The cancelled files are put back to submitted without their errors, so that the next scan reads their
    # statuses from SDA. The other files are left as they are.
    assert await _read_files(database) == {
        "user_error": (IngestStatus.SUBMITTED, None),
        "permanent_error": (IngestStatus.SUBMITTED, None),
        "transient_error": (IngestStatus.ERROR, IngestErrorType.TRANSIENT_ERROR),
        "uploaded": (IngestStatus.UPLOADED, None),
        "ready": (IngestStatus.READY, None),
    }
    # The cancelled files' requests are deleted, and the other records are kept.
    assert await _read_dispatches(database) == {
        ("file_ingest", "transient_error"),
        ("file_ingest", "uploaded"),
        ("file_accession", "ready"),
        ("dataset_create", ""),
    }


@pytest.mark.parametrize(
    ("cancelled", "is_ingested", "error"),
    [
        (False, False, "has no files whose ingest was cancelled."),
        (True, True, "can be retried only once it has been published and before it has been ingested."),
    ],
)
async def test_retry_cancelled_refuses_submission(database, cancelled, is_ingested, error) -> None:
    add = _add_cancelled_submission if cancelled else _add_submission
    submission = await add(database, is_ingested=is_ingested)
    files = await _read_files(database)

    with pytest.raises(UserException) as ex:
        await sda_retry_cancelled(submission.submission_id)

    assert str(ex.value) == f"Submission '{submission.submission_id}' {error}"
    assert await _read_files(database) == files


async def test_retry_cancelled_refuses_unknown_submission(database) -> None:
    with pytest.raises(UserException) as ex:
        await sda_retry_cancelled("unknown")
    assert str(ex.value) == "Submission 'unknown' not found."


async def test_retry_cancelled_refuses_claimed_submission(database, monkeypatch) -> None:
    submission = await _add_cancelled_submission(database)
    files = await _read_files(database)

    # The ingest scanner holds the submission. SQLite has no row locks, so the claim is patched.
    async def _claimed(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        "metadata_backend.database.postgres.repositories.submission.SubmissionRepository.claim_submission_for_ingest",
        _claimed,
    )

    with pytest.raises(UserException) as ex:
        await sda_retry_cancelled(submission.submission_id)

    assert str(ex.value) == (
        f"Submission '{submission.submission_id}' is locked by the ingest scanner. Try again in a minute."
    )
    assert await _read_files(database) == files


@pytest.mark.parametrize(
    ("argv", "command", "args"),
    [
        (["sda", "list-cancelled"], "sda_list_cancelled", ()),
        (["sda", "retry-cancelled", "submission"], "sda_retry_cancelled", ("submission",)),
    ],
)
def test_main_runs_sda_command(monkeypatch, argv, command, args) -> None:
    monkeypatch.setenv("DEPLOYMENT", "NBIS")
    calls = []

    async def _command(*command_args):
        calls.append(command_args)

    monkeypatch.setattr(admin, command, _command)
    monkeypatch.setattr(sys, "argv", ["admin", *argv])

    main()

    assert calls == [args]


def test_main_has_no_sda_commands_without_sda_ingest(monkeypatch, capsys) -> None:
    """A deployment that does not ingest files into SDA neither offers nor runs the sda commands."""
    monkeypatch.setenv("DEPLOYMENT", "CSC")
    monkeypatch.setattr(sys, "argv", ["admin", "--help"])
    with pytest.raises(SystemExit):
        main()
    assert "sda" not in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["admin", "sda", "list-cancelled"])
    with pytest.raises(SystemExit) as ex:
        main()
    assert ex.value.code == 2
    assert "invalid choice: 'sda'" in capsys.readouterr().err
