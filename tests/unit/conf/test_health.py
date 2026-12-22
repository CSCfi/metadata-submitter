"""Test the background health monitor configuration."""

import pytest
from pydantic import ValidationError

from metadata_backend.conf.health import HealthConfig, health_config


@pytest.fixture(autouse=True)
def _no_health_env(monkeypatch):
    monkeypatch.delenv("HEALTH_CHECK_INTERVAL", raising=False)
    monkeypatch.delenv("HEALTH_CHECK_TIMEOUT", raising=False)


def test_defaults():
    config = health_config()

    assert config.HEALTH_CHECK_INTERVAL == 60
    assert config.HEALTH_CHECK_TIMEOUT == 5


def test_environment(monkeypatch):
    monkeypatch.setenv("HEALTH_CHECK_INTERVAL", "20")
    monkeypatch.setenv("HEALTH_CHECK_TIMEOUT", "2.5")

    config = health_config()

    assert config.HEALTH_CHECK_INTERVAL == 20
    assert config.HEALTH_CHECK_TIMEOUT == 2.5


@pytest.mark.parametrize("interval,timeout", [(10, 10), (10, 11)])
def test_timeout_not_less_than_interval(interval, timeout):
    with pytest.raises(ValidationError, match="HEALTH_CHECK_TIMEOUT must be less than HEALTH_CHECK_INTERVAL"):
        HealthConfig(HEALTH_CHECK_INTERVAL=interval, HEALTH_CHECK_TIMEOUT=timeout)


@pytest.mark.parametrize("field", ["HEALTH_CHECK_INTERVAL", "HEALTH_CHECK_TIMEOUT"])
@pytest.mark.parametrize("value", [0, -1])
def test_not_positive(field, value):
    with pytest.raises(ValidationError, match=field):
        HealthConfig(**{field: value})
