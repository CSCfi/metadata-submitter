"""Application and request state models."""

from typing import TYPE_CHECKING, Protocol, cast

from fastapi import Request
from starlette.types import ASGIApp

from ...database.postgres.repository import SessionFactory
from .models import User

if TYPE_CHECKING:
    from ..services.health import HealthMonitor


class AppState(Protocol):
    """Application state for holding session factory and health monitor."""

    session_factory: SessionFactory
    # None in an app created for unit tests, which runs no monitor.
    health_monitor: "HealthMonitor | None"


class RequestState(Protocol):
    """Request state for holding authorized user."""

    user: User


def app_state(app: ASGIApp) -> AppState:
    """Get application state."""
    return cast(AppState, app.state)  # type: ignore


def request_state(request: Request) -> RequestState:
    """Get request state."""
    return cast(RequestState, request.state)
