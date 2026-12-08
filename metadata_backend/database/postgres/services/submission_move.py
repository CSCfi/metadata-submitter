from pydantic import BaseModel, ConfigDict

from ....api.exceptions import UserException
from ..models import SubmissionEntity
from ..repositories.object import ObjectRepository
from ..repositories.submission import SubmissionRepository
from .submission import LockedSubmissionUserException, UnknownSubmissionUserException


class SubmissionMove(BaseModel):
    """Move a submission to another project."""

    model_config = ConfigDict(frozen=True)

    submission_id: str
    name: str
    source_project_id: str
    target_project_id: str


class SubmissionMoveService:
    """Service to move a submission to another project.

    A submission can be moved only once it has been published and ingested.
    """

    def __init__(self, submission_repository: SubmissionRepository, object_repository: ObjectRepository) -> None:
        """Initialize the service.

        :param submission_repository: The submission repository.
        :param object_repository: The metadata object repository.
        """
        self.submission_repository = submission_repository
        self.object_repository = object_repository

    async def check_move(self, submission_id: str, target_project_id: str) -> SubmissionMove:
        """Check that the submission can be moved to the project.

        :param submission_id: The submission id.
        :param target_project_id: The project the submission is moved to.
        :returns: The SubmissionMove object.
        :raises UserException: If the submission can't be moved to the project.
        """
        submission = await self.submission_repository.get_submission_by_id(submission_id)
        if submission is None:
            raise UnknownSubmissionUserException(submission_id)

        await self._check_move(submission, target_project_id)

        return SubmissionMove(
            submission_id=submission.submission_id,
            name=submission.name,
            source_project_id=submission.project_id,
            target_project_id=target_project_id,
        )

    async def move_submission(self, submission_id: str, target_project_id: str) -> SubmissionMove:
        """Move the submission and its metadata objects to the project.

        Locks the submission until the transaction ends.

        :param submission_id: The submission id.
        :param target_project_id: The project the submission is moved to.
        :returns: The SubmissionMove object.
        :raises UserException: If the submission can't be moved to the project.
        """
        if await self.submission_repository.get_submission_by_id(submission_id) is None:
            raise UnknownSubmissionUserException(submission_id)
        if not await self.submission_repository.lock_submission(submission_id):
            raise LockedSubmissionUserException(submission_id)

        # Check the move again after locking the submission.
        move = await self.check_move(submission_id, target_project_id)

        async def update_callback(submission: SubmissionEntity) -> None:
            submission.project_id = target_project_id
            # The project is also in the submission document.
            submission.document["projectId"] = target_project_id

        await self.submission_repository.update_submission(submission_id, update_callback)
        await self.object_repository.update_project(submission_id, target_project_id)

        return move

    async def _check_move(self, submission: SubmissionEntity, target_project_id: str) -> None:
        """Check that the submission can be moved to the new project.

        :param submission: The submission.
        :param target_project_id: The project the submission is moved to.
        :raises UserException: If the submission can't be moved to the project.
        """
        submission_id = submission.submission_id

        if not target_project_id.strip():
            raise UserException("The project id must not be empty.")
        if target_project_id == submission.project_id:
            raise UserException(f"Submission '{submission_id}' already belongs to project '{target_project_id}'.")
        if not submission.is_published or not submission.is_ingested:
            raise UserException(
                f"Submission '{submission_id}' can be moved to another project only once it has been "
                "published and ingested."
            )

        await self._check_submission_name_conflict(submission, target_project_id)
        await self.object_repository.check_object_name_conflict(submission_id, target_project_id)

    async def _check_submission_name_conflict(self, submission: SubmissionEntity, target_project_id: str) -> None:
        """Check that the target project has no submission with the same name.

        Submission names are unique within a project.

        :param submission: The submission to be moved.
        :param target_project_id: The project the submission is moved to.
        :raises UserException: If the new project already has a submission with the name.
        """
        if await self.submission_repository.get_submission_by_name(target_project_id, submission.name) is not None:
            raise UserException(
                f"Submission with name '{submission.name}' already exists in project '{target_project_id}'."
            )
