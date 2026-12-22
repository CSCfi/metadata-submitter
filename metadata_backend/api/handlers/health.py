"""Health API handler."""

from fastapi import Request

from ..models.app import app_state
from ..models.health import Health, ServiceHealth


class HealthAPIHandler:
    """Health API handler."""

    @staticmethod
    async def get_health_status(request: Request) -> ServiceHealth:
        """
        Get the health of the services, as the background health monitor last found it.

        No service is contacted, so the response does not wait for any. The response status is
        200 whatever the health is.
        """
        monitor = app_state(request.app).health_monitor
        if monitor is None:
            return ServiceHealth(status=Health.ERROR, services={})
        return monitor.current()
