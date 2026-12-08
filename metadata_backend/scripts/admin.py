#!/usr/bin/env python3
"""
Metadata submitter admin CLI. Reads the same environment variables as the server.

    python -m metadata_backend.scripts.admin reencrypt-objects
    python -m metadata_backend.scripts.admin move-submission <submission_id> <target_project_id>
"""

import argparse
import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text

from metadata_backend.api.exceptions import AppException
from metadata_backend.api.services.openbao import OpenBaoService
from metadata_backend.database.postgres.repositories.object import ObjectRepository
from metadata_backend.database.postgres.repositories.submission import SubmissionRepository
from metadata_backend.database.postgres.repository import (
    SessionFactory,
    create_engine,
    create_session_factory,
    transaction,
)
from metadata_backend.database.postgres.services.object import decode_object, encode_object
from metadata_backend.database.postgres.services.submission_move import SubmissionMove, SubmissionMoveService
from metadata_backend.helpers.logger import LOG

# How many objects are read into memory at a time.
BATCH = 500


def _confirm(what_will_happen: str, expected: str) -> bool:
    """Ask the operator to type ``expected`` before something happens that can't be undone."""
    try:
        answer = input(f"{what_will_happen}\nType '{expected}' to confirm, or anything else to abort: ")
    except EOFError:
        return False
    return answer == expected


@asynccontextmanager
async def _database() -> AsyncIterator[SessionFactory]:
    """Connect to the database given by DATABASE_URL."""
    engine = await create_engine()
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


async def reencrypt_objects() -> None:
    """
    Re-encrypt every stored metadata object with the key and method given by OPENBAO_*.

    Unencrypted objects are encrypted, and encrypted objects are decrypted in memory and encrypted again.
    """

    # Raises without OPENBAO_URL, so that no object is stored unencrypted.
    openbao = OpenBaoService()

    try:
        # Check the encryption key before any objects are encrypted.
        await openbao.validate()

        last_object_id = ""
        total = 0

        async with _database() as session_factory:
            while True:
                async with session_factory() as session, session.begin():
                    rows = (
                        await session.execute(
                            text(
                                "SELECT object_id, object FROM objects "
                                "WHERE object_id > :last "
                                "ORDER BY object_id LIMIT :limit"
                            ),
                            {"last": last_object_id, "limit": BATCH},
                        )
                    ).fetchall()

                    if not rows:
                        break

                    updates = [
                        {
                            "object_id": object_id,
                            "object": await encode_object(await decode_object(obj, openbao), openbao),
                        }
                        for object_id, obj in rows
                    ]
                    await session.execute(
                        text("UPDATE objects SET object = :object WHERE object_id = :object_id"),
                        updates,
                    )

                    last_object_id = rows[-1][0]
                    total += len(rows)
                    LOG.info("Re-encrypted %d metadata objects.", total)
    finally:
        await openbao.close()

    LOG.info("Re-encrypted %d metadata objects in total.", total)


async def move_submission(submission_id: str, target_project_id: str) -> SubmissionMove | None:
    """Move a published and ingested submission to another project.

    :param submission_id: The submission id.
    :param target_project_id: The project the submission is moved to.
    :returns: The move, or None if the operator aborted it.
    """
    service = SubmissionMoveService(SubmissionRepository(), ObjectRepository())

    async with _database() as session_factory:
        async with transaction(session_factory):
            move = await service.check_move(submission_id, target_project_id)

        if not _confirm(
            f"Submission '{move.submission_id}' ('{move.name}') and its metadata objects "
            f"will be moved from project '{move.source_project_id}' to project '{move.target_project_id}'. "
            f"Users of project '{move.source_project_id}' will no longer have access to it.",
            move.submission_id,
        ):
            LOG.info("Aborted, nothing was changed.")
            return None

        # The submission is checked again in the transaction that moves it.
        async with transaction(session_factory):
            move = await service.move_submission(submission_id, target_project_id)

    LOG.info(
        "Moved submission '%s' from project '%s' to project '%s'.",
        submission_id,
        move.source_project_id,
        move.target_project_id,
    )
    return move


def main() -> None:
    """Run the admin command given on the command line."""
    parser = argparse.ArgumentParser(description="Metadata submitter admin CLI.")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser(
        "reencrypt-objects",
        help=(
            "Re-encrypt every stored metadata object with the key and method given by the OPENBAO_* "
            "environment variables."
        ),
    )

    move_submission_parser = commands.add_parser(
        "move-submission",
        help=(
            "Move a submission and its metadata objects to another project. In the Bigpicture workflow "
            "the project is the user who owns the submission. Only a submission that has been published "
            "and ingested can be moved."
        ),
    )
    move_submission_parser.add_argument("submission_id", help="The submission id.")
    move_submission_parser.add_argument(
        "target_project_id", help="The project the submission is moved to, or in the Bigpicture workflow the user."
    )

    args = parser.parse_args()

    try:
        if args.command == "reencrypt-objects":
            asyncio.run(reencrypt_objects())
        elif args.command == "move-submission":
            asyncio.run(move_submission(args.submission_id, args.target_project_id))
    except AppException as ex:
        # A refused command is reported without a traceback.
        parser.exit(1, f"Error: {ex}\n")


if __name__ == "__main__":
    main()
