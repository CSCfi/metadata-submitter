"""Background monitor of the health of the services the API uses."""

import asyncio
import time
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Final

from ...conf.health import HealthConfig, health_config
from ...helpers.logger import LOG
from ...services.service_handler import HealthHandler
from ..models.health import Health, ServiceHealth

# A stored result older than this many check intervals is reported as an error, since the monitor
# should have replaced it. HealthConfig requires the timeout of a round to be less than one interval,
# so a working monitor replaces its result well within this age.
MAX_AGE_INTERVALS: Final = 3


def overall_health(services: Iterable[Health]) -> Health:
    """Get the overall health of the services.

    :param services: The health of each service.
    :returns: The overall health.
    """
    services = set(services)
    for health in (Health.DOWN, Health.ERROR, Health.DEGRADED):
        if health in services:
            return health
    return Health.UP


class HealthMonitor:
    """Checks the health of the services on a schedule and stores the result.

    The health endpoint returns the stored result, so a request never waits for a service. Each worker
    process runs its own monitor.
    """

    def __init__(self, handlers: Sequence[HealthHandler], config: HealthConfig | None = None) -> None:
        """Create the monitor.

        :param handlers: The health handlers of the services to check.
        :param config: The monitor configuration. Read from the environment if not given.
        """
        config = config or health_config()
        self._handlers = list(handlers)
        self._interval = config.HEALTH_CHECK_INTERVAL
        self._timeout = config.HEALTH_CHECK_TIMEOUT
        self._max_age = MAX_AGE_INTERVALS * self._interval
        self._result: ServiceHealth | None = None
        # The monotonic time of the stored result, for its age: unlike the wall clock it never jumps.
        self._stored_at = 0.0
        self._stale_logged = False

    async def _check(self, handler: HealthHandler) -> tuple[str, Health]:
        """Check one service, within the timeout.

        :param handler: The health handler of the service.
        :returns: The service name and its health.
        """
        try:
            async with asyncio.timeout(self._timeout):
                return handler.service_name, await handler.get_health()
        except TimeoutError:
            LOG.warning(
                "Health check of service '%s' did not finish within %s seconds",
                handler.service_name,
                self._timeout,
            )
            return handler.service_name, Health.DEGRADED
        except Exception:
            LOG.exception("Unexpected error during health check for service '%s'", handler.service_name)
            return handler.service_name, Health.ERROR

    async def check_once(self) -> ServiceHealth:
        """Check every service at the same time and store the result.

        :returns: The result.
        """
        async with asyncio.TaskGroup() as tg:
            tasks = [tg.create_task(self._check(handler)) for handler in self._handlers]
        services = dict(task.result() for task in tasks)
        result = ServiceHealth(
            status=overall_health(services.values()),
            services=services,
            checked=datetime.now(UTC),
        )
        self._result = result
        self._stored_at = time.monotonic()
        self._stale_logged = False
        return result

    async def run_forever(self) -> None:
        """Check the services every interval until the task is cancelled. The first round is run by the caller."""
        LOG.info(
            "Starting background health monitor (interval_seconds=%s, timeout_seconds=%s)",
            self._interval,
            self._timeout,
        )
        while True:
            await asyncio.sleep(self._interval)
            try:
                await self.check_once()
            except Exception:
                LOG.exception("Background health check failed")

    def current(self) -> ServiceHealth:
        """Get the stored result.

        A result older than MAX_AGE_INTERVALS intervals has the status ERROR, so that a monitor that has
        stopped or hangs does not leave its last result, possibly UP, in place. Its services keep their
        last health.

        :returns: The stored result, or ERROR with no services if the services have not been checked.
        """
        if self._result is None:
            return ServiceHealth(status=Health.ERROR, services={})
        age = time.monotonic() - self._stored_at
        if age > self._max_age:
            if not self._stale_logged:
                LOG.error(
                    "The last health check finished %.0f seconds ago: the health monitor has stopped or hangs", age
                )
                self._stale_logged = True
            return self._result.model_copy(update={"status": Health.ERROR})
        return self._result
