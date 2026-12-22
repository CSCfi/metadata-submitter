"""Test the database health check."""

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from metadata_backend.api.models.health import Health
from metadata_backend.health import DatabaseHealthHandler


async def test_database_health_up(session_factory):
    """Test that a database that answers is up."""

    assert await DatabaseHealthHandler(lambda: session_factory).get_health() == Health.UP


async def test_database_health_down(tmp_path):
    """Test that a database that cannot be connected to is down."""

    # SQLite cannot create a database file in a directory that does not exist.
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'missing' / 'database.db'}")
    try:
        handler = DatabaseHealthHandler(lambda: async_sessionmaker(engine))
        assert await handler.get_health() == Health.DOWN
    finally:
        await engine.dispose()
