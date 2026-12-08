"""Repository for the objects table."""

from typing import AsyncIterator, Callable, Sequence

from sqlalchemy import and_, case, delete, func, select, update
from sqlalchemy.orm import aliased

from metadata_backend.api.exceptions import UserException
from metadata_backend.api.models.submission import SubmissionWorkflow
from metadata_backend.api.services.accession import generate_accession

from ..models import ObjectEntity
from ..repository import session


class ObjectRepository:
    """Repository for the objects table."""

    async def add_object(self, entity: ObjectEntity, workflow: SubmissionWorkflow) -> str:
        """
        Add a new metadata object entity to the database.

        Args:
            entity: The metadata object entity.
            workflow: The submission workflow.

        Returns:
            The object id used as the primary key value.
        """
        # Generate accession.
        if entity.object_id is None:
            entity.object_id = generate_accession(workflow, entity.object_type)

        session().add(entity)
        await session().flush()
        return entity.object_id

    async def get_object_by_id(self, object_id: str) -> ObjectEntity | None:
        """
        Get the object entity using object id.

        Args:
            object_id: The object id.

        Returns:
            The object entity.
        """
        stmt = select(ObjectEntity).where(ObjectEntity.object_id == object_id)
        result = await session().execute(stmt)
        return result.scalar_one_or_none()

    async def get_object_by_name(self, project_id: str, name: str, object_type: str) -> ObjectEntity | None:
        """
        Get the object entity by object name.

        Args:
            project_id: The project id.
            name: The name of the object.
            object_type: The type of the object.

        Returns:
            The object entity.
        """
        stmt = select(ObjectEntity).where(
            ObjectEntity.name == name,
            ObjectEntity.project_id == project_id,
            ObjectEntity.object_type == object_type,
        )
        result = await session().execute(stmt)
        return result.scalar_one_or_none()

    async def get_objects(
        self,
        submission_id: str,
        object_type: str | Sequence[str] | None = None,
        *,
        object_id: str | None = None,
        name: str | None = None,
    ) -> AsyncIterator[ObjectEntity]:
        """
        Get metadata object entities associated with the given submission.

        The objects are ordered by object type(s) in the given order and by created date.

        Args:
            submission_id: the submission id.
            object_type: filter by object type(s).
            object_id: Object id.
            name: Object name.

        Returns:
            An asynchronous iterator of ordered metadata object entities.
        """

        filters = [ObjectEntity.submission_id == submission_id]
        if object_id is not None:
            filters.append(ObjectEntity.object_id == object_id)
        elif name is not None:
            filters.append(ObjectEntity.name == name)

        order_by = None
        if object_type is not None:
            if isinstance(object_type, str):
                filters.append(ObjectEntity.object_type == object_type)
            else:
                filters.append(ObjectEntity.object_type.in_(object_type))
                order_by = case(
                    {val: idx for idx, val in enumerate(object_type)},
                    value=ObjectEntity.object_type,
                )

        stmt = select(ObjectEntity).where(and_(*filters))

        if order_by is not None:
            stmt = stmt.order_by(order_by, ObjectEntity.created.asc())
        else:
            stmt = stmt.order_by(ObjectEntity.created.asc())

        result = await session().execute(stmt)
        for row in result.scalars():
            yield row

    async def count_objects(self, submission_id: str, object_type: str | None = None) -> int:
        """
        Count metadata object entities associated with the given submission.

        Args:
            submission_id: the submission id.
            object_type: filter by object type.

        Returns:
            The number of matching metadata object entities.
        """

        # Apply filters.
        filters = [ObjectEntity.submission_id == submission_id]
        if object_type is not None:
            filters.append(ObjectEntity.object_type == object_type)

        stmt = select(func.count()).select_from(ObjectEntity).where(and_(*filters))

        result = await session().execute(stmt)
        return result.scalar_one()

    async def check_object_name_conflict(self, submission_id: str, target_project_id: str) -> None:
        """
        Check that no metadata object name of the submission is already used in the target project.

        Checked before a submission is moved to the target project.

        Args:
            submission_id: the submission to be moved.
            target_project_id: the project where the submission is moved.

        Raises:
            UserException: If an object of the target project has the type and name of one of the
                submission's objects.
        """
        # The same table is used twice: the submission's objects, and the target project's objects.
        target_object = aliased(ObjectEntity)
        name_in_target = (
            select(target_object.object_id)
            .where(
                target_object.project_id == target_project_id,
                target_object.object_type == ObjectEntity.object_type,
                target_object.name == ObjectEntity.name,
            )
            .exists()
        )
        stmt = (
            select(ObjectEntity.object_type, ObjectEntity.name)
            .where(and_(ObjectEntity.submission_id == submission_id, ObjectEntity.name.is_not(None), name_in_target))
            # Unordered and stops at the first conflict found.
            .limit(1)
        )
        row = (await session().execute(stmt)).first()
        if row is not None:
            raise UserException(
                f"Metadata object {row.object_type} '{row.name}' already exists in project '{target_project_id}'."
            )

    async def update_project(self, submission_id: str, project_id: str) -> int:
        """
        Change the project of every metadata object of the submission.

        Args:
            submission_id: the submission id.
            project_id: the new project id.

        Returns:
            The number of metadata objects changed.
        """
        stmt = update(ObjectEntity).where(ObjectEntity.submission_id == submission_id).values(project_id=project_id)
        result = await session().execute(stmt)
        return int(result.rowcount)  # type: ignore[attr-defined]

    async def update_object(
        self, object_id: str, update_callback: Callable[[ObjectEntity], None]
    ) -> ObjectEntity | None:
        """
        Update the metadata object entity.

        Args:
            object_id: the metadata object id.
            update_callback: A coroutine function that updates the metadata object entity.

        Returns:
            The updated object entity or None if the object id was not found.
        """
        obj = await self.get_object_by_id(object_id)
        if obj is None:
            return None
        update_callback(obj)
        return obj

    async def delete_object_by_id(self, object_id: str) -> bool:
        """
        Delete the object entity using object id.

        Args:
            object_id: The object id.

        Returns:
            True if the object was deleted, False otherwise.
        """
        stmt = delete(ObjectEntity).where(ObjectEntity.object_id == object_id)
        result = await session().execute(stmt)
        return result.rowcount > 0  # type: ignore

    async def delete_object_by_name(self, submission_id: str, name: str) -> bool:
        """
        Delete the object entity using object name.

        Args:
            submission_id: The submission id.
            name: The object name.

        Returns:
            True if the object was deleted, False otherwise.
        """
        stmt = delete(ObjectEntity).where(ObjectEntity.submission_id == submission_id, ObjectEntity.name == name)
        result = await session().execute(stmt)
        return result.rowcount > 0  # type: ignore
