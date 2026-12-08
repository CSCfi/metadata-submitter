"""Test moving a submission to another project."""

import uuid

import pytest

from metadata_backend.api.exceptions import UserException
from metadata_backend.api.models.submission import SubmissionWorkflow
from metadata_backend.database.postgres.repositories.object import ObjectRepository
from metadata_backend.database.postgres.repositories.submission import SubmissionRepository
from metadata_backend.database.postgres.services.submission import UnknownSubmissionUserException
from metadata_backend.database.postgres.services.submission_move import SubmissionMove, SubmissionMoveService
from tests.unit.database.postgres.helpers import create_object_entity, create_submission_entity


@pytest.fixture
def service(submission_repository: SubmissionRepository, object_repository: ObjectRepository):
    return SubmissionMoveService(submission_repository, object_repository)


async def _add_submission(
    submission_repository: SubmissionRepository,
    object_repository: ObjectRepository,
    *,
    project_id: str | None = None,
    name: str | None = None,
    object_names: tuple[str, ...] = (),
    is_published: bool = True,
    is_ingested: bool = True,
    workflow: SubmissionWorkflow = SubmissionWorkflow.BP,
) -> tuple[str, list[str]]:
    """Add a submission and its objects, and return their ids."""
    submission = create_submission_entity(
        project_id=project_id,
        name=name,
        workflow=workflow,
        is_published=is_published,
        is_ingested=is_ingested,
    )
    submission_id = await submission_repository.add_submission(submission)

    object_ids = []
    for object_name in object_names or (None,):
        obj = create_object_entity(submission.project_id, submission_id, name=object_name, object_type="sample")
        # Set, so that no accession is generated for the workflow.
        obj.object_id = f"object_{uuid.uuid4()}"
        object_ids.append(await object_repository.add_object(obj, workflow))

    return submission_id, object_ids


@pytest.mark.parametrize("workflow", list(SubmissionWorkflow))
async def test_move_submission(service, submission_repository, object_repository, workflow):
    submission_id, object_ids = await _add_submission(submission_repository, object_repository, workflow=workflow)
    source_project_id = (await submission_repository.get_submission_by_id(submission_id)).project_id
    target_project_id = f"project_{uuid.uuid4()}"

    move = await service.move_submission(submission_id, target_project_id)

    assert move.source_project_id == source_project_id
    assert move.target_project_id == target_project_id

    submission = await submission_repository.get_submission_by_id(submission_id)
    assert submission.project_id == target_project_id
    assert submission.document["projectId"] == target_project_id
    for object_id in object_ids:
        assert (await object_repository.get_object_by_id(object_id)).project_id == target_project_id


@pytest.mark.parametrize("is_published,is_ingested", [(False, False), (True, False), (False, True)])
async def test_move_submission_requires_published_and_ingested(
    service, submission_repository, object_repository, is_published, is_ingested
):
    submission_id, _ = await _add_submission(
        submission_repository, object_repository, is_published=is_published, is_ingested=is_ingested
    )
    source_project_id = (await submission_repository.get_submission_by_id(submission_id)).project_id

    with pytest.raises(UserException) as ex:
        await service.move_submission(submission_id, f"project_{uuid.uuid4()}")
    assert str(ex.value) == (
        f"Submission '{submission_id}' can be moved to another project only once it has been published and ingested."
    )

    assert (await submission_repository.get_submission_by_id(submission_id)).project_id == source_project_id


async def test_move_submission_unknown_submission(service):
    with pytest.raises(UnknownSubmissionUserException):
        await service.move_submission("unknown", "project")
    with pytest.raises(UnknownSubmissionUserException):
        await service.check_move("unknown", "project")


async def test_move_submission_same_project(service, submission_repository, object_repository):
    submission_id, _ = await _add_submission(submission_repository, object_repository)
    project_id = (await submission_repository.get_submission_by_id(submission_id)).project_id

    with pytest.raises(UserException, match="already belongs to project"):
        await service.move_submission(submission_id, project_id)


async def test_move_submission_empty_project(service, submission_repository, object_repository):
    submission_id, _ = await _add_submission(submission_repository, object_repository)

    with pytest.raises(UserException, match="must not be empty"):
        await service.move_submission(submission_id, " ")


async def test_move_submission_submission_name_conflict(service, submission_repository, object_repository):
    target_project_id = f"project_{uuid.uuid4()}"
    submission_id, _ = await _add_submission(submission_repository, object_repository, name="dataset")
    await _add_submission(submission_repository, object_repository, project_id=target_project_id, name="dataset")

    with pytest.raises(UserException, match="Submission with name 'dataset' already exists"):
        await service.move_submission(submission_id, target_project_id)


async def test_move_submission_object_name_conflict(service, submission_repository, object_repository):
    target_project_id = f"project_{uuid.uuid4()}"
    submission_id, object_ids = await _add_submission(
        submission_repository, object_repository, object_names=("a", "b", "c")
    )
    await _add_submission(
        submission_repository, object_repository, project_id=target_project_id, object_names=("c", "a")
    )
    source_project_id = (await submission_repository.get_submission_by_id(submission_id)).project_id

    # Only one of the names in use is reported, whichever is found first.
    with pytest.raises(UserException, match=r"^Metadata object sample '[ac]' already exists in project '[^']+'\.$"):
        await service.move_submission(submission_id, target_project_id)

    # Nothing was changed.
    assert (await submission_repository.get_submission_by_id(submission_id)).project_id == source_project_id
    for object_id in object_ids:
        assert (await object_repository.get_object_by_id(object_id)).project_id == source_project_id


async def test_check_move(service, submission_repository, object_repository):
    submission_id, object_ids = await _add_submission(
        submission_repository, object_repository, name="dataset", object_names=("a", "b")
    )
    source_project_id = (await submission_repository.get_submission_by_id(submission_id)).project_id
    target_project_id = f"project_{uuid.uuid4()}"

    move = await service.check_move(submission_id, target_project_id)

    assert move == SubmissionMove(
        submission_id=submission_id,
        name="dataset",
        source_project_id=source_project_id,
        target_project_id=target_project_id,
    )

    # Nothing was changed.
    submission = await submission_repository.get_submission_by_id(submission_id)
    assert submission.project_id == source_project_id
    assert submission.document["projectId"] == source_project_id
    for object_id in object_ids:
        assert (await object_repository.get_object_by_id(object_id)).project_id == source_project_id
