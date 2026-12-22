"""Tests for health API handler."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from metadata_backend.api.models.health import Health, ServiceHealth
from metadata_backend.api.services.health import MAX_AGE_INTERVALS, HealthMonitor
from metadata_backend.conf.deployment import Deployment, deployment_config
from metadata_backend.conf.health import HealthConfig
from metadata_backend.server import create_app
from tests.unit.conftest import set_deployment_env
from tests.unit.health import FakeHealthHandler
from tests.unit.patches.openbao_service import patch_create_openbao_service


def _get_health(client) -> ServiceHealth:
    response = client.get(f"{deployment_config().API_PREFIX}/health")
    assert response.status_code == 200
    return ServiceHealth.model_validate(response.json())


@pytest.fixture
def use_monitor(monkeypatch):
    """Serve the health endpoint from the given monitor."""

    def _use(monitor: HealthMonitor) -> None:
        monkeypatch.setattr(
            "metadata_backend.api.handlers.health.app_state", lambda _: SimpleNamespace(health_monitor=monitor)
        )

    return _use


@pytest.mark.parametrize("health", [Health.UP, Health.DEGRADED, Health.DOWN, Health.ERROR])
async def test_get_health(csc_client, use_monitor, health):
    """The endpoint returns the stored result with status 200 whatever the health, and checks no service."""
    handlers = [FakeHealthHandler("database"), FakeHealthHandler("rems", health)]
    monitor = HealthMonitor(handlers, HealthConfig(HEALTH_CHECK_INTERVAL=60, HEALTH_CHECK_TIMEOUT=5))
    stored = await monitor.check_once()
    use_monitor(monitor)

    result = _get_health(csc_client)

    assert result == stored
    assert result.status == health
    assert result.services == {"database": Health.UP, "rems": health}
    assert result.checked is not None
    assert [handler.calls for handler in handlers] == [1, 1]


async def test_get_health_too_old(csc_client, use_monitor):
    """A result older than MAX_AGE_INTERVALS intervals is reported as an error."""
    interval = 0.1
    monitor = HealthMonitor(
        [FakeHealthHandler("database")], HealthConfig(HEALTH_CHECK_INTERVAL=interval, HEALTH_CHECK_TIMEOUT=0.05)
    )
    stored = await monitor.check_once()
    use_monitor(monitor)
    await asyncio.sleep(MAX_AGE_INTERVALS * interval + 0.05)

    result = _get_health(csc_client)

    assert result.status == Health.ERROR
    assert result.services == {"database": Health.UP}
    assert result.checked == stored.checked


def test_get_health_without_monitor(csc_client):
    """A unit-test app runs no monitor, so it has no result: the status is an error, with no services."""
    result = _get_health(csc_client)

    assert result.status == Health.ERROR
    assert result.services == {}
    assert result.checked is None


@pytest.mark.parametrize(
    "deployment,services",
    [
        (Deployment.CSC, {"pid", "metax", "ror", "rems", "auth", "keystone", "database"}),
        (Deployment.NBIS, {"datacite", "rems", "admin", "database", "openbao"}),
    ],
)
def test_create_app_monitors_services(monkeypatch, deployment, services):
    """A server app monitors the services of its deployment."""
    set_deployment_env(monkeypatch, deployment)
    if deployment == Deployment.NBIS:
        patch_create_openbao_service(monkeypatch)

    with patch("metadata_backend.server.HealthMonitor") as monitor:
        create_app()

    (handlers,), _ = monitor.call_args
    assert {handler.service_name for handler in handlers} == services
