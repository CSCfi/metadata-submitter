"""Fake health handler for testing the health monitor and endpoint."""

import asyncio
from typing import override

from metadata_backend.api.models.health import Health
from metadata_backend.services.service_handler import HealthHandler


class FakeHealthHandler(HealthHandler):
    """A health handler that reports a given health, after a delay or with an error if given."""

    def __init__(
        self, service_name: str, health: Health = Health.UP, delay: float = 0, error: Exception | None = None
    ) -> None:
        super().__init__(service_name)
        self.health = health
        self.delay = delay
        self.error = error
        self.calls = 0

    @override
    async def get_health(self) -> Health:
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.health
