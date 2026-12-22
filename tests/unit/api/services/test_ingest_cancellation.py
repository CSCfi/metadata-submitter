# TODO(improve): move these tests into test_ingest.py once feature/update_minor_version is merged, using its database
# setup instead of the test doubles here. They are in their own file so that the two branches do not conflict.

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from metadata_backend.api.exceptions import ServiceHandlerSystemException
from metadata_backend.api.models.models import IngestErrorType, IngestFileState, IngestStatus
from metadata_backend.api.models.sda import FileItem, IngestFileRequest
from metadata_backend.api.services.ingest import SDAIngestService, is_ingest_cancelled
from metadata_backend.database.postgres.services.dispatch import DispatchKey, DispatchService
from tests.unit.patches.user import MOCK_USER_ID

_SUBMISSION_ID = "submission"
_REPORTED_ERROR = "Admin API reported fileStatus=error"


def _file(path: str, status: IngestStatus, error_type: IngestErrorType | None = None) -> IngestFileState:
    """Build a stored file with the id 'id-<path>', and an error if an error type is given."""
    return IngestFileState(
        file_id=f"id-{path}",
        path=path,
        ingest_status=status,
        ingest_error=error_type and "Earlier error",
        ingest_error_type=error_type,
    )


def _admin_file(path: str, status: str) -> FileItem:
    """Build a file as the Admin API lists it."""
    return FileItem(fileID=str(uuid.uuid4()), inboxPath=path, fileStatus=status, createdAt="2024-01-01T00:00:00Z")


def _admin_error(status_code: int | None = None) -> ServiceHandlerSystemException:
    return ServiceHandlerSystemException("SDA Admin API", service_status_code=status_code)


def _dispatch_services() -> MagicMock:
    """Build a dispatch service double backed by a dict."""
    store: dict[DispatchKey, datetime] = {}

    async def _get_dispatches(_submission_id: str, _service: str):
        return dict(store)

    async def _mark_dispatched(_submission_id: str, _service: str, action: str, target: str = "") -> None:
        store[DispatchKey(action, target)] = datetime.now(timezone.utc)

    dispatch = MagicMock(spec=DispatchService)
    dispatch.store = store
    dispatch.get_dispatches.side_effect = _get_dispatches
    dispatch.mark_dispatched.side_effect = _mark_dispatched
    return dispatch


def _file_services(*files: IngestFileState) -> SimpleNamespace:
    """Build a file service double whose status updates are seen by later reads."""
    states = {file.file_id: file for file in files}

    async def _get_ingest_file_states(_submission_id: str):
        return list(states.values())

    async def _update_ingest_status(file_id, ingest_status, *, ingest_error=None, ingest_error_type=None):
        states[file_id] = states[file_id].model_copy(
            update={
                "ingest_status": ingest_status,
                "ingest_error": ingest_error,
                "ingest_error_type": ingest_error_type,
            }
        )

    return SimpleNamespace(
        states=states,
        get_ingest_file_states=_get_ingest_file_states,
        update_ingest_status=AsyncMock(side_effect=_update_ingest_status),
    )


def _ingest_service(*files: IngestFileState, admin_files: list[FileItem] | None = None) -> SDAIngestService:
    """Build an ingest service for one submission with the given files, run without a database session.

    The doubles are on the service as ``services`` and ``handlers``.
    """
    services = SimpleNamespace(
        submission=SimpleNamespace(
            claim_submission_for_ingest=AsyncMock(
                return_value=SimpleNamespace(projectId=MOCK_USER_ID, submissionId=_SUBMISSION_ID, imported=None)
            ),
            update_ingested=AsyncMock(),
        ),
        file=_file_services(*files),
        dispatch=_dispatch_services(),
    )
    handlers = SimpleNamespace(admin=AsyncMock())
    handlers.admin.get_user_files.return_value = admin_files or []
    service = SDAIngestService(services, handlers, session_factory_provider=lambda: None)  # type: ignore[arg-type]

    async def _with_session(action):
        return await action()

    service._with_session = _with_session  # type: ignore[method-assign]
    service.services, service.handlers = services, handlers
    return service


async def _scan(service: SDAIngestService, caplog) -> list[str]:
    """Run one ingest scan, which must not finish the submission, and return its cancellation warnings."""
    caplog.clear()
    with caplog.at_level("WARNING", logger="server"):
        assert await service.ingest_submission_with_session(_SUBMISSION_ID) is False
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("Cancelled ingest")]


def _cancel_warning(path: str, error: str) -> str:
    return (
        f"Cancelled ingest of submission {_SUBMISSION_ID} file_id=id-{path} path={path} after an error: {error}. "
        f"The file will not be ingested until it is retried with the admin command "
        f"'sda retry-cancelled {_SUBMISSION_ID}'."
    )


@pytest.mark.parametrize(
    ("ingest_status", "ingest_error_type", "cancelled"),
    [
        (IngestStatus.ERROR, IngestErrorType.USER_ERROR, True),
        (IngestStatus.ERROR, IngestErrorType.PERMANENT_ERROR, True),
        (IngestStatus.ERROR, IngestErrorType.TRANSIENT_ERROR, False),
        (IngestStatus.ERROR, None, False),
        (IngestStatus.UPLOADED, None, False),
    ],
)
def test_is_ingest_cancelled(ingest_status, ingest_error_type, cancelled) -> None:
    assert is_ingest_cancelled(ingest_status, ingest_error_type) is cancelled


@pytest.mark.parametrize(
    ("exc", "error_type"),
    [
        # The file is not in the status that the request needs, for example because it has already moved on. SDA before
        # v4.1.0 returns 400 for this.
        (_admin_error(400), IngestErrorType.TRANSIENT_ERROR),
        (_admin_error(404), IngestErrorType.TRANSIENT_ERROR),
        # 4xx statuses that are not about the file: our credentials, or a request that may already be done.
        (_admin_error(401), IngestErrorType.TRANSIENT_ERROR),
        (_admin_error(403), IngestErrorType.TRANSIENT_ERROR),
        (_admin_error(409), IngestErrorType.TRANSIENT_ERROR),
        # 4xx statuses that the service handler retries, server errors, and failures without a response.
        (_admin_error(408), IngestErrorType.TRANSIENT_ERROR),
        (_admin_error(429), IngestErrorType.TRANSIENT_ERROR),
        (_admin_error(500), IngestErrorType.TRANSIENT_ERROR),
        (_admin_error(), IngestErrorType.TRANSIENT_ERROR),
        (RuntimeError("Unexpected"), IngestErrorType.PERMANENT_ERROR),
    ],
)
def test_classify_admin_error(exc, error_type) -> None:
    assert _ingest_service()._classify_admin_error(exc) == error_type


async def test_sda_ingest_cancels_file_reported_as_error(caplog) -> None:
    """A file that SDA reports as failed is cancelled, and is left as it is even once it is uploaded again."""
    service = _ingest_service(
        _file("f1", IngestStatus.UPLOADED),
        _file("f2", IngestStatus.UPLOADED),
        admin_files=[_admin_file("f1", "error"), _admin_file("f2", "uploaded")],
    )
    states, admin = service.services.file.states, service.handlers.admin

    assert await _scan(service, caplog) == [_cancel_warning("f1", _REPORTED_ERROR)]
    assert states["id-f1"].ingest_error_type == IngestErrorType.USER_ERROR
    # The other file carries on.
    admin.ingest_file.assert_awaited_once_with(data=IngestFileRequest(user=MOCK_USER_ID, filepath="f2"))

    # The user uploads the file again, but it waits for an operator to retry it. It is not logged again.
    admin.get_user_files.return_value = [_admin_file("f1", "uploaded"), _admin_file("f2", "verified")]
    assert await _scan(service, caplog) == []
    assert states["id-f1"].ingest_status == IngestStatus.ERROR
    assert states["id-f2"].ingest_status == IngestStatus.VERIFIED
    admin.ingest_file.assert_awaited_once()


@pytest.mark.parametrize(
    ("status", "method", "exc", "error"),
    [
        ("uploaded", "ingest_file", RuntimeError("Unexpected"), "file_ingest failed: Unexpected"),
        ("verified", "post_accession_id", RuntimeError("Unexpected"), "file_accession failed: Unexpected"),
    ],
)
async def test_sda_ingest_cancels_file_whose_request_failed_permanently(caplog, status, method, exc, error) -> None:
    """A file whose ingest step fails with an unexpected error is cancelled, and the request is not sent again."""
    service = _ingest_service(_file("f1", IngestStatus(status)), admin_files=[_admin_file("f1", status)])
    states, send_request = service.services.file.states, getattr(service.handlers.admin, method)
    send_request.side_effect = exc

    assert await _scan(service, caplog) == [_cancel_warning("f1", error)]
    assert states["id-f1"].ingest_error_type == IngestErrorType.PERMANENT_ERROR
    assert states["id-f1"].ingest_error == error

    # The next scan neither puts the file back to the status SDA lists nor sends the request again.
    assert await _scan(service, caplog) == []
    assert states["id-f1"].ingest_status == IngestStatus.ERROR
    send_request.assert_awaited_once()


@pytest.mark.parametrize(
    ("exc", "error"),
    [
        # Without a response there is no status code.
        (_admin_error(), "file_ingest failed: External service error: SDA Admin API"),
        (_admin_error(400), "file_ingest failed: External service error: SDA Admin API (status 400)"),
        (_admin_error(404), "file_ingest failed: External service error: SDA Admin API (status 404)"),
    ],
)
async def test_sda_ingest_retries_file_whose_request_failed_transiently(caplog, exc, error) -> None:
    """A file whose Admin API request fails with a transient error is not cancelled, and is retried on the next scan."""
    service = _ingest_service(_file("f1", IngestStatus.UPLOADED), admin_files=[_admin_file("f1", "uploaded")])
    states, admin = service.services.file.states, service.handlers.admin
    admin.ingest_file.side_effect = [exc, None]

    assert await _scan(service, caplog) == []
    assert states["id-f1"].ingest_error_type == IngestErrorType.TRANSIENT_ERROR
    assert states["id-f1"].ingest_error == error

    # The next scan puts the file back to the status SDA lists, and sends the request again.
    assert await _scan(service, caplog) == []
    assert states["id-f1"].ingest_status == IngestStatus.UPLOADED
    assert admin.ingest_file.await_count == 2
    assert DispatchKey("file_ingest", "id-f1") in service.services.dispatch.store


@pytest.mark.parametrize(
    ("admin_files", "error"),
    [
        # The request that timed out reached SDA, and the file failed there.
        ([_admin_file("f1", "error")], _REPORTED_ERROR),
        # The file was removed from the inbox, so nothing would retry it.
        ([], "Admin API no longer lists the file"),
    ],
)
async def test_sda_ingest_cancels_file_with_transient_error(caplog, admin_files, error) -> None:
    """A file whose request failed transiently is cancelled if SDA then lists it as failed, or no longer lists it."""
    service = _ingest_service(
        _file("f1", IngestStatus.ERROR, IngestErrorType.TRANSIENT_ERROR),
        # A file that SDA does not list yet keeps its status.
        _file("f2", IngestStatus.SUBMITTED),
        admin_files=admin_files,
    )
    states = service.services.file.states

    assert await _scan(service, caplog) == [_cancel_warning("f1", error)]
    assert states["id-f1"].ingest_error_type == IngestErrorType.USER_ERROR
    assert states["id-f2"].ingest_status == IngestStatus.SUBMITTED
    service.handlers.admin.ingest_file.assert_not_awaited()


@pytest.mark.parametrize("admin_files", [[], [_admin_file("f1", "error")]])
async def test_sda_ingest_sync_leaves_other_errors_as_they_are(admin_files) -> None:
    """The sync replaces only a transient error when SDA lists the file as failed or no longer lists it."""
    file = _file("f1", IngestStatus.ERROR, IngestErrorType.PERMANENT_ERROR)
    service = _ingest_service(file, admin_files=admin_files)

    # Called directly with the file, which the scan would not sync, since it is cancelled.
    await service._sync_file_ingest_states(
        user_id=MOCK_USER_ID, submission_id=_SUBMISSION_ID, file_states=[file], dataset_dir=""
    )

    service.services.file.update_ingest_status.assert_not_awaited()


async def test_sda_ingest_skips_status_sync_when_only_cancelled_files_remain(caplog) -> None:
    """A submission whose files are all ready or cancelled is not listed in SDA, and is not ingested."""
    service = _ingest_service(
        _file("f1", IngestStatus.ERROR, IngestErrorType.USER_ERROR), _file("f2", IngestStatus.READY)
    )

    assert await _scan(service, caplog) == []

    service.handlers.admin.get_user_files.assert_not_awaited()
    service.handlers.admin.create_dataset.assert_not_awaited()
    service.services.submission.update_ingested.assert_not_awaited()
