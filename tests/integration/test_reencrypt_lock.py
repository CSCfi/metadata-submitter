"""Test the row locks of admin reencrypt-objects against a temporary PostgreSQL database."""

import asyncio
import logging

import pytest
from sqlalchemy import text

from metadata_backend.database.postgres.repository import create_engine, create_session_factory
from metadata_backend.scripts.admin import reencrypt_objects
from tests.unit.openbao import MockOpenBaoService
from tests.unit.scripts.test_admin import DOCUMENT, _add_objects, _read_objects, set_openbao_env

from .conf import nbis_database_url

pytestmark = pytest.mark.skipif(nbis_database_url is None, reason="Needs the NBIS database server.")

# How long the re-encryption is given to reach the object the server holds.
_TIMEOUT = 30


async def _wait_until_blocked_by(session_factory, pid: int, task: asyncio.Task[None]) -> None:
    """Wait until another session waits for a lock held by the session with the given process id.

    Each check runs in its own transaction, since Postgres reads pg_stat_activity once per transaction.
    Fails if the task ends first, since it can then no longer be blocked.
    """
    query = text("SELECT count(*) FROM pg_stat_activity WHERE CAST(:pid AS integer) = ANY(pg_blocking_pids(pid))")
    async with asyncio.timeout(_TIMEOUT):
        while True:
            async with session_factory() as session, session.begin():
                if await session.scalar(query, {"pid": pid}):
                    return
            assert not task.done(), "The re-encryption ended without waiting for the server's lock."
            await asyncio.sleep(0.05)


async def test_reencrypt_does_not_deadlock_with_server(temp_nbis_database_url, monkeypatch, caplog):
    """A server transaction that writes objects while they are re-encrypted is neither blocked nor aborted.

    The server's transaction holds object B, so the command's write-back of B waits for it. The same
    transaction then writes object A, which the command has already written back. If the command still
    held A, the two would wait on each other, and Postgres would abort one of them, possibly the server
    request, losing its writes. Each write-back commits by itself, so A is free: the server request
    commits, and the command then skips both objects, keeping the server's content.
    """
    engine = await create_engine()
    session_factory = create_session_factory(engine)
    openbao = MockOpenBaoService()
    set_openbao_env(monkeypatch, openbao)
    caplog.set_level(logging.INFO, logger="server")
    try:
        object_a, object_b = sorted(await _add_objects(session_factory, [DOCUMENT.encode(), DOCUMENT.encode()]))
        update = text("UPDATE objects SET object = :object WHERE object_id = :object_id")

        async with session_factory() as server, server.begin():
            # The server writes B, and has not committed yet.
            await server.execute(update, {"object": b"server B", "object_id": object_b})
            server_pid = await server.scalar(text("SELECT pg_backend_pid()"))

            reencryption = asyncio.create_task(reencrypt_objects())
            # The command writes the objects back in object id order, each in its own transaction. Once it
            # waits for the server's lock on B, it has committed A.
            await _wait_until_blocked_by(session_factory, server_pid, reencryption)

            # The server writes A too. It would deadlock here if the command still held A.
            await asyncio.wait_for(server.execute(update, {"object": b"server A", "object_id": object_a}), timeout=10)

        await asyncio.wait_for(reencryption, timeout=_TIMEOUT)

        # The command wrote A back before the server changed it, and skipped B, which the server had changed.
        assert await _read_objects(session_factory, [object_a, object_b]) == [b"server A", b"server B"]
        assert (
            "Re-encrypted 1 metadata objects in total, skipped 1 that the server changed or deleted meanwhile."
            in caplog.messages
        )
    finally:
        await engine.dispose()
