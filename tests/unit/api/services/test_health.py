"""Tests for the background health monitor."""

import asyncio
import logging
import time
from datetime import UTC, datetime

import pytest

from metadata_backend.api.models.health import Health
from metadata_backend.api.services.health import MAX_AGE_INTERVALS, HealthMonitor, overall_health
from metadata_backend.conf.health import HealthConfig
from tests.unit.health import FakeHealthHandler


def _config(interval: float = 1, timeout: float = 0.05) -> HealthConfig:
    return HealthConfig(HEALTH_CHECK_INTERVAL=interval, HEALTH_CHECK_TIMEOUT=timeout)


async def _wait_for(condition, timeout: float = 5) -> None:
    """Wait until the condition holds."""
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize(
    "services,expected",
    [
        ([], Health.UP),
        ([Health.UP, Health.UP], Health.UP),
        ([Health.UP, Health.DEGRADED], Health.DEGRADED),
        ([Health.DEGRADED, Health.ERROR], Health.ERROR),
        ([Health.ERROR, Health.DOWN, Health.DEGRADED], Health.DOWN),
    ],
)
def test_overall_health(services, expected):
    assert overall_health(services) == expected


async def test_check_once():
    """A round checks every service and stores the result with the time of the check."""
    handlers = [FakeHealthHandler("a", Health.UP), FakeHealthHandler("b", Health.DEGRADED)]
    monitor = HealthMonitor(handlers, _config())

    before = datetime.now(UTC)
    result = await monitor.check_once()

    assert result.status == Health.DEGRADED
    assert result.services == {"a": Health.UP, "b": Health.DEGRADED}
    assert before <= result.checked <= datetime.now(UTC)
    assert monitor.current() == result
    assert [handler.calls for handler in handlers] == [1, 1]


async def test_check_times_out(caplog):
    """A check that does not finish within the timeout is cancelled and reports the service as degraded."""
    slow = FakeHealthHandler("slow", delay=10)
    monitor = HealthMonitor([slow, FakeHealthHandler("fast")], _config(timeout=0.05))

    start = time.monotonic()
    result = await monitor.check_once()

    assert time.monotonic() - start < 1
    assert result.services == {"slow": Health.DEGRADED, "fast": Health.UP}
    assert result.status == Health.DEGRADED
    assert "Health check of service 'slow' did not finish within 0.05 seconds" in caplog.messages


async def test_check_raises(caplog):
    """A check that raises reports the service as an error, and the other services are still checked."""
    monitor = HealthMonitor(
        [FakeHealthHandler("broken", error=RuntimeError("boom")), FakeHealthHandler("ok")], _config()
    )

    result = await monitor.check_once()

    assert result.services == {"broken": Health.ERROR, "ok": Health.UP}
    assert result.status == Health.ERROR
    assert "Unexpected error during health check for service 'broken'" in caplog.messages


async def test_current_before_any_check():
    """Before the services are checked the status is an error, with no services and no time."""
    result = HealthMonitor([FakeHealthHandler("a")], _config()).current()

    assert result.status == Health.ERROR
    assert result.services == {}
    assert result.checked is None


async def test_current_too_old(caplog):
    """A result older than MAX_AGE_INTERVALS intervals has the status ERROR, and keeps its services."""
    interval = 0.1
    monitor = HealthMonitor([FakeHealthHandler("a")], _config(interval=interval, timeout=0.05))
    stored = await monitor.check_once()
    assert monitor.current().status == Health.UP

    await asyncio.sleep(MAX_AGE_INTERVALS * interval + 0.05)
    with caplog.at_level(logging.ERROR, logger="server"):
        first = monitor.current()
        second = monitor.current()

    for result in (first, second):
        assert result.status == Health.ERROR
        assert result.services == stored.services
        assert result.checked == stored.checked
    # Logged once for the result, not on every request.
    assert len([m for m in caplog.messages if "the health monitor has stopped or hangs" in m]) == 1

    # A new result replaces it.
    await monitor.check_once()
    assert monitor.current().status == Health.UP


async def test_run_forever():
    """The monitor checks again every interval, carries on after a failed round, and stops when cancelled."""
    handler = FakeHealthHandler("a")
    monitor = HealthMonitor([handler], _config(interval=0.05, timeout=0.01))

    check_once = monitor.check_once
    rounds = 0

    async def failing_first_round():
        nonlocal rounds
        rounds += 1
        if rounds == 1:
            raise RuntimeError("round failed")
        return await check_once()

    monitor.check_once = failing_first_round  # type: ignore[method-assign]

    task = asyncio.create_task(monitor.run_forever())
    await _wait_for(lambda: handler.calls >= 2)
    assert monitor.current().status == Health.UP

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    calls = handler.calls
    await asyncio.sleep(0.15)
    assert handler.calls == calls
