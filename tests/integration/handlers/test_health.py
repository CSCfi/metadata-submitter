"""Test health handler."""

import logging

from metadata_backend.api.models.health import Health, ServiceHealth
from metadata_backend.api.services.health import overall_health
from metadata_backend.conf.deployment import deployment_config

LOG = logging.getLogger(__name__)
LOG.setLevel(logging.DEBUG)


class TestPublicEndpoints:
    """Test health handler."""

    async def test_healthcheck_csc(self, sd_client, monkeypatch):
        """Test healthcheck endpoint for CSC deployment."""

        async with sd_client.get(f"{deployment_config().API_PREFIX}/health") as resp:
            assert resp.status == 200
            result = await resp.json()
            health = ServiceHealth.model_validate(result)
            # The result of the background health monitor, which checked the services before the server started.
            assert health.checked is not None

            # Check overall service health.

            assert health.status == overall_health(health.services.values())

            # Check individual service health.

            # The services must be UP during integration tests.
            assert "datacite" not in health.services
            assert health.services["pid"] == Health.UP
            assert health.services["metax"] == Health.UP
            assert health.services["ror"] == Health.UP
            assert health.services["rems"] == Health.UP
            assert health.services["auth"] == Health.UP
            assert health.services["keystone"] == Health.UP
            assert health.services["database"] == Health.UP

    async def test_healthcheck_nbis(self, nbis_client, monkeypatch):
        """Test healthcheck endpoint for NBIS deployment."""

        monkeypatch.setenv("DEPLOYMENT", "NBIS")

        async with nbis_client.get(f"{deployment_config().API_PREFIX}/health") as resp:
            assert resp.status == 200
            result = await resp.json()
            health = ServiceHealth.model_validate(result)
            # The result of the background health monitor, which checked the services before the server started.
            assert health.checked is not None

            # Check overall service health.

            assert health.status == overall_health(health.services.values())

            # Check individual service health.

            # The services must be UP during integration tests.
            assert health.services["datacite"] == Health.UP
            assert "pid" not in health.services
            assert "metax" not in health.services
            assert "ror" not in health.services
            assert health.services["rems"] == Health.UP
            assert "keystone" not in health.services
            assert health.services["database"] == Health.UP
