"""FastAPI endpoint dependencies."""

from typing import Annotated

from fastapi import Depends, Path
from starlette.requests import Request

from ..api.models.models import User
from ..conf.deployment import deployment_config
from .models.app import request_state
from .models.submission import SubmissionWorkflow


def get_user(request: Request) -> User:
    """Get authorized user as a FastAPI dependency."""
    return request_state(request).user


def get_workflow() -> SubmissionWorkflow:
    """Get deployment-specific workflow."""
    return deployment_config().DEPLOYMENT.workflow


# Type aliases
#

UserDependency = Annotated[User, Depends(get_user)]
WorkflowDependency = Annotated[SubmissionWorkflow, Depends(get_workflow)]
SubmissionIdPathParam = Annotated[str, Path(alias="submissionId", description="The submission ID")]
SubmissionIdOrNamePathParam = Annotated[str, Path(alias="submissionId", description="The submission ID or name")]
