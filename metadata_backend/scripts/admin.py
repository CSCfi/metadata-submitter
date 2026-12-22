#!/usr/bin/env python3
"""
Metadata submitter admin CLI, installed as admin. Reads the same environment variables as the server.

    admin reencrypt-objects
    admin move-submission <submission_id> <target_project_id>
    admin database create
    admin database upgrade
    admin database stamp [<version>]
    admin sda list-cancelled
    admin sda retry-cancelled <submission_id>

The sda commands exist only in a deployment that ingests files into SDA (DEPLOYMENT=NBIS).
"""

import argparse
import asyncio
import getpass
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

from pydantic import TypeAdapter
from sqlalchemy import CursorResult, select, update

from metadata_backend.api.exceptions import AppException, UserException
from metadata_backend.api.services.ingest import CancelledSubmission, SDAIngestRetryService
from metadata_backend.api.services.openbao import OpenBaoService
from metadata_backend.database.postgres.models import ObjectEntity
from metadata_backend.database.postgres.repositories.dispatch import DispatchRepository
from metadata_backend.database.postgres.repositories.file import FileRepository
from metadata_backend.database.postgres.repositories.object import ObjectRepository
from metadata_backend.database.postgres.repositories.submission import SubmissionRepository
from metadata_backend.database.postgres.repository import (
    ERROR_NO_TABLES,
    SessionFactory,
    check_stamp,
    create_engine,
    create_schema,
    create_session_factory,
    latest_revision,
    migrate_schema,
    stamp_schema,
    transaction,
)
from metadata_backend.database.postgres.services.object import decode_object, encode_object
from metadata_backend.database.postgres.services.submission_move import SubmissionMove, SubmissionMoveService
from metadata_backend.deployment import deployment_profile
from metadata_backend.helpers.logger import LOG, audit_event

# How many objects are read into memory at a time.
BATCH = 500

# Why a database that already has the server's tables is not created again.
ERROR_HAS_TABLES = "The database already has the server's tables. Upgrade them with 'database upgrade'."

# Shown before the latest schema version is recorded.
STAMP_LATEST_WARNING = (
    "The tables match the latest schema. Schema version {revision} will be recorded without changing them."
)

# Shown before an older schema version is recorded.
STAMP_REVISION_WARNING = (
    "Schema version {revision} will be recorded without changing the tables. The tables cannot be checked "
    "against an older version, so confirm only if they are exactly those of version {revision}. "
    "'database upgrade' will then apply only the migrations after it and will not correct any other difference."
)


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


# Unlike the commands that read or change stored data, the database commands do not connect through
# create_engine, which would create the tables of a database that has none.


def create_database() -> None:
    """Create the tables with the latest schema, as the server does when it first starts."""

    if not create_schema():
        raise UserException(ERROR_HAS_TABLES)
    LOG.info("The database tables were created with the latest schema.")


def upgrade_database() -> None:
    """Apply the database migrations that the database does not yet have."""

    if not migrate_schema():
        raise UserException(ERROR_NO_TABLES)
    LOG.info("The database has been upgraded to the latest schema.")


def stamp_database(revision: str | None = None) -> bool:
    """
    Record an Alembic revision, the latest by default, without changing the tables.

    Runs the checks of check_stamp, asks the operator to confirm by typing the revision, and records it
    with stamp_schema, which runs the checks again.

    :param revision: The Alembic revision to record, or None for the latest.
    :returns: True if the revision was recorded, False if the operator aborted it.
    :raises UserException: If any of the checks of check_stamp fails.
    """
    latest = latest_revision()
    revision = revision or latest
    check_stamp(revision)

    warning = STAMP_LATEST_WARNING if revision == latest else STAMP_REVISION_WARNING
    if not _confirm(warning.format(revision=revision), revision):
        LOG.info("Aborted, nothing was changed.")
        return False

    # The database is checked again in the transaction that records the version.
    stamp_schema(revision)
    LOG.info("The database has been stamped with schema version %s. Its tables were not changed.", revision)
    return True


def _sda_ingest_retry_service() -> SDAIngestRetryService:
    return SDAIngestRetryService(SubmissionRepository(), FileRepository(), DispatchRepository())


async def sda_list_cancelled() -> list[CancelledSubmission]:
    """Print the submissions with files whose SDA ingest was cancelled after an error, as a JSON array.

    :returns: The submissions and their cancelled files.
    """
    async with _database() as session_factory:
        async with transaction(session_factory):
            submissions = await _sda_ingest_retry_service().get_cancelled_submissions()

    print(TypeAdapter(list[CancelledSubmission]).dump_json(submissions, indent=2).decode())
    return submissions


async def sda_retry_cancelled(submission_id: str) -> CancelledSubmission:
    """Retry the SDA ingest of a submission's files that were cancelled after an error.

    :param submission_id: The submission id.
    :returns: The submission and the files that will be retried.
    """
    async with _database() as session_factory:
        async with transaction(session_factory):
            submission = await _sda_ingest_retry_service().retry_cancelled(submission_id)

    LOG.info(
        "The next ingest scan will retry %d cancelled file(s) of submission '%s': %s.",
        len(submission.files),
        submission_id,
        ", ".join(file.path for file in submission.files),
    )
    return submission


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

    database_parser = commands.add_parser("database", help="Create, upgrade or stamp the database schema.")
    database_commands = database_parser.add_subparsers(dest="database_command", required=True)

    database_commands.add_parser(
        "create",
        help="Create the database tables with the latest schema. The database must have none of the tables.",
    )

    database_commands.add_parser(
        "upgrade",
        help="Upgrade the database tables to the latest schema. A schema version must be recorded.",
    )

    stamp_help = (
        "Record a schema version, the latest by default, without changing the tables. "
        "No version may be recorded yet. Asks for confirmation."
    )
    stamp_parser = database_commands.add_parser("stamp", help=stamp_help, description=stamp_help)
    stamp_parser.add_argument(
        "revision", nargs="?", metavar="version", help="The schema version to record. Defaults to the latest."
    )

    # Commands for SDA ingest.
    if deployment_profile().sda_ingest:
        sda_commands = commands.add_parser(
            "sda", help="Commands for the ingest of submission files into NeIC SDA."
        ).add_subparsers(dest="sda_command", required=True)

        sda_commands.add_parser(
            "list-cancelled",
            help=(
                "List the submissions with files whose SDA ingest was cancelled after an error that SDA reported "
                "or that a retry will not fix. A cancelled file is not ingested until it is retried with "
                "retry-cancelled."
            ),
        )

        retry_cancelled_parser = sda_commands.add_parser(
            "retry-cancelled",
            help=(
                "Retry the SDA ingest of a submission's files that were cancelled after an error. The next ingest "
                "scan reads their statuses from SDA again, and cancels again any file that SDA still lists as failed."
            ),
        )
        retry_cancelled_parser.add_argument("submission_id", help="The submission id.")

    args = parser.parse_args()

    try:
        if args.command == "reencrypt-objects":
            asyncio.run(reencrypt_objects())
        elif args.command == "move-submission":
            asyncio.run(move_submission(args.submission_id, args.target_project_id))
        elif args.command == "database":
            if args.database_command == "create":
                create_database()
            elif args.database_command == "upgrade":
                upgrade_database()
            elif args.database_command == "stamp":
                stamp_database(args.revision)
        elif args.command == "sda":
            if args.sda_command == "list-cancelled":
                asyncio.run(sda_list_cancelled())
            elif args.sda_command == "retry-cancelled":
                asyncio.run(sda_retry_cancelled(args.submission_id))

    except AppException as ex:
        # A refused command is reported without a traceback.
        parser.exit(1, f"Error: {ex}\n")


if __name__ == "__main__":
    main()
