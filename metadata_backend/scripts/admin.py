#!/usr/bin/env python3
"""
Metadata submitter admin CLI. Reads the same environment variables as the server.

    python -m metadata_backend.scripts.admin reencrypt-objects
    python -m metadata_backend.scripts.admin move-submission <submission_id> <target_project_id>
"""

import argparse
import asyncio
import getpass
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

from sqlalchemy import CursorResult, select, update

from metadata_backend.api.exceptions import AppException
from metadata_backend.api.services.openbao import OpenBaoService
from metadata_backend.database.postgres.models import ObjectEntity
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
from metadata_backend.helpers.logger import LOG, audit_event

# How many objects are read into memory at a time.
BATCH = 500


def _operator() -> str | None:
    """The operating system user running the command, for the audit record, if it can be determined.

    Read from environment variables such as USER, so anyone running the command can set it.
    In a container it is usually a generic user such as root.
    """
    try:
        return getpass.getuser()
    except OSError:
        # A container may run as a user id without a name.
        return None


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

    Can run while the server is running. An object is locked only while its own write-back runs: an
    object the server changes or deletes while this runs is skipped, so that its new content is kept.
    Configure the server with the new key and method before running this, so that whatever the server
    writes is already encrypted with them. The command logs how many objects it skipped; it is safe to
    run again.
    """

    # Raises without OPENBAO_URL, so that no object is stored unencrypted.
    openbao = OpenBaoService()

    try:
        # Check the encryption key before any objects are encrypted.
        await openbao.validate()

        last_object_id = ""
        total = 0
        skipped = 0

        async with _database() as session_factory:
            while True:
                # Read without locks, in a transaction that ends before the objects are re-encrypted.
                async with session_factory() as session, session.begin():
                    rows = (
                        await session.execute(
                            select(ObjectEntity.object_id, ObjectEntity.object)
                            .where(ObjectEntity.object_id > last_object_id)
                            .order_by(ObjectEntity.object_id)
                            .limit(BATCH)
                        )
                    ).fetchall()

                if not rows:
                    break

                updates = [
                    (object_id, bytes(obj), await encode_object(await decode_object(obj, openbao), openbao))
                    for object_id, obj in rows
                ]

                # Write back each object only if its stored value is still the one read above. If the server
                # changed or deleted it meanwhile, the update matches no row and the object is skipped, keeping
                # the server's content. Each object is committed by itself, so that the command holds at most
                # one row lock, and only while that update runs: a batch transaction would keep every updated
                # object locked while waiting on another, and deadlock with a server transaction that writes
                # the same objects in another order. The row count of each update is read by itself, since
                # asyncpg does not report row counts for an update run with many parameter sets (executemany).
                # The object's content does not change, so its modified time is left unchanged.
                updated = 0
                for object_id, old_object, new_object in updates:
                    async with session_factory() as session, session.begin():
                        result = await session.execute(
                            update(ObjectEntity)
                            .where(ObjectEntity.object_id == object_id, ObjectEntity.object == old_object)
                            .values(object=new_object, modified=ObjectEntity.modified)
                            .execution_options(synchronize_session=False)
                        )
                        updated += cast(CursorResult[Any], result).rowcount

                last_object_id = rows[-1][0]
                total += updated
                skipped += len(rows) - updated
                LOG.info("Re-encrypted %d metadata objects, skipped %d changed or deleted meanwhile.", total, skipped)
    finally:
        await openbao.close()

    LOG.info(
        "Re-encrypted %d metadata objects in total, skipped %d that the server changed or deleted meanwhile.",
        total,
        skipped,
    )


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

    # Written once the move has been committed. A command has no authenticated caller, so the
    # record names the operating system user who ran it. It goes to this process's own output, not
    # to the server's audit log: whoever runs the command must capture it.
    audit_event(
        "submission.move",
        f"Submission moved from project '{move.source_project_id}' to project '{move.target_project_id}'",
        submission_id=move.submission_id,
        source_project_id=move.source_project_id,
        target_project_id=move.target_project_id,
        operator=_operator(),
    )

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
            "environment variables. Can run while the server is running. To change the key, configure "
            "the server with the new key first, then run this command with the same settings."
        ),
    )

    move_submission_parser = commands.add_parser(
        "move-submission",
        help=(
            "Move a submission and its metadata objects to another project. In the Bigpicture workflow "
            "the project is the user who owns the submission. A submission of any workflow can be moved once "
            "it has been published and ingested."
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
