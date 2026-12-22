"""Background health monitor configuration."""

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings


class HealthConfig(BaseSettings):
    """Background health monitor configuration."""

    model_config = {"extra": "allow"}  # Allow creation using the constructor.

    HEALTH_CHECK_INTERVAL: float = Field(
        60,
        gt=0,
        description="Seconds between the end of one round of health checks and the start of the next.",
    )
    HEALTH_CHECK_TIMEOUT: float = Field(
        5,
        gt=0,
        description="Seconds allowed for checking one service. A check that takes longer reports it as degraded.",
    )

    @model_validator(mode="after")
    def validate_timeout(self) -> "HealthConfig":
        # A round then always ends before the next one is due, and a result older than
        # MAX_AGE_INTERVALS intervals (api/services/health.py) is always one that the monitor
        # should have replaced.
        if self.HEALTH_CHECK_TIMEOUT >= self.HEALTH_CHECK_INTERVAL:
            raise ValueError("HEALTH_CHECK_TIMEOUT must be less than HEALTH_CHECK_INTERVAL")
        return self


def health_config() -> HealthConfig:
    """Get background health monitor configuration."""

    # Avoid loading environment variables when module is imported.
    return HealthConfig()
