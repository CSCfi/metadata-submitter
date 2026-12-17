from abc import ABC, abstractmethod
from contextvars import ContextVar
from http.cookies import SimpleCookie
from typing import Any, Callable, MutableMapping

import anyio.to_thread
import jwt
from fastapi.security.utils import get_authorization_scheme_param
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..api.errors import app_exception_response, server_error_response
from ..api.exceptions import AppException, SystemException, UnauthorizedUserException
from ..api.models.models import User
from ..api.services.auth import AuthService
from ..conf.deployment import deployment_config
from ..conf.sync import sync_config
from ..database.postgres.repository import SessionFactory, session_factory_context
from ..helpers.logger import (
    LOG,
    SYNC_CLIENT_FIELD,
    USER_ID_FIELD,
    AuditState,
    audit_event,
    audit_state,
)
from .models.app import app_state

AUTH_COOKIE = "access_token"

# The allowlist for algorithms the sync JWT tokens are signed with.
SYNC_TOKEN_ALGORITHM = "ES256"

# How much the clock of the sync client may differ from ours.
SYNC_TOKEN_LEEWAY = 30

# Mandatory sync JWT token claims.
SYNC_TOKEN_CLAIMS = ["iss", "sub", "aud", "iat", "exp"]


def is_path_under(path: str, *prefixes: str) -> bool:
    """
    Check if a path is under one of the path prefixes.

    A prefix is matched as whole path segments, so that '/v1x' is not under '/v1'.

    :param path: The request path.
    :param prefixes: The path prefixes.
    :returns: True if the path is under one of the prefixes.
    """
    return any(path == prefix or path.startswith(f"{prefix}/") for prefix in prefixes)


def audit_caller_fields() -> dict[str, str]:
    """
    The audited path prefixes, and the audit field that names the caller of a request under each.

    AuditMiddleware writes the field in every record of a request under the prefix, null until the
    request's AuthMiddleware authenticates the caller, so that a forged one in the request path is
    never the only one on a text line, also when the request fails before it is authenticated.
    A field must be in helpers/logger.py:_RESERVED_AUDIT_FIELDS.

    :returns: The caller field of each audited path prefix.
    """
    config = deployment_config()
    return {config.API_PREFIX_V1: USER_ID_FIELD, config.API_PREFIX_SYNC: SYNC_CLIENT_FIELD}


class SessionMiddleware:
    """
    Assigns database sessions to API requests and puts them in a task- and request-specific
    context variable.

    Starts the database transaction before the request processing begins, and ends it after
    the request processing is completed but before the response is sent back.

    Repositories retrieve the session from the task- and request-specific context variable
    to use the database. The repositories should not begin, commit or rollback the transaction.
    """

    def __init__(
        self,
        app: ASGIApp,
        session_context: ContextVar[AsyncSession],
        session_factory_provider: Callable[[], SessionFactory],
    ):
        """
        Initialize the middleware.

        :param app: The wrapped ASGI app.
        :param session_context: The context variable for the request session.
        :param session_factory_provider: Returns the session factory, which is set when the app starts.
        """
        self.app = app
        self.session_context = session_context
        self.session_factory_provider = session_factory_provider
        config = deployment_config()
        # The paths whose requests are wrapped in a database transaction.
        self.transaction_paths = (config.API_PREFIX_V1, config.API_PREFIX_SYNC)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")

        # Only intercept HTTP requests.
        if scope["type"] != "http":
            await self.app(scope, receive, send)
        # Only intercept requests that are given a database transaction.
        elif not is_path_under(path, *self.transaction_paths):
            await self.app(scope, receive, send)
        else:
            method = scope["method"]

            # Runs before response is processed by the route.
            if self.session_context.get() is not None:
                LOG.error("Session middleware context already set: method: %s, path: %s", method, path)
                raise SystemException("Session context is already set")

            session_factory = self.session_factory_provider()
            async with session_factory() as session:
                response_started = False
                # One transaction ended flag per request.
                transaction_ended = False

                async def rollback() -> None:
                    # A transaction that failed to commit may have been closed already, and
                    # rolling back a closed transaction raises.
                    if transaction.is_active:
                        await transaction.rollback()

                async def end_transaction(commit: bool) -> None:
                    """Commit or rollback the transaction, unless it has already ended."""
                    nonlocal transaction_ended
                    if transaction_ended:
                        # Transaction has already ended.
                        return
                    transaction_ended = True
                    if commit:
                        try:
                            await transaction.commit()
                        except Exception:
                            await rollback()
                            raise
                    else:
                        await rollback()

                async def transactional_send(message: Message) -> None:
                    nonlocal response_started

                    # In ASGI, `http.response.start` message ends the status code and headers
                    # to the client. After this response is considered started.
                    # https://asgi.readthedocs.io/en/latest/specs/www.html#response-start-send-event
                    if message["type"] == "http.response.start" and not response_started:
                        # Commit or rollback before sending headers.
                        status = message.get("status", None)
                        commit = status is not None and not 400 <= status < 600
                        LOG.debug(f"{'Commit' if commit else 'Rollback'} session in middleware, status code: {status}")
                        await end_transaction(commit)

                        response_started = True

                    await send(message)

                try:
                    token = self.session_context.set(session)
                    factory_token = session_factory_context.set(session_factory)

                    transaction = await session.begin()

                    await self.app(scope, receive, transactional_send)

                    if not response_started:
                        LOG.error("Unexpected session middleware state (response not started)")
                        await end_transaction(commit=False)

                except Exception as exc:
                    await end_transaction(commit=False)

                    if not response_started:
                        await _send_error_response(scope, receive, send, exc)
                    else:
                        # Response has started, we can't send an error response anymore.
                        raise

                finally:
                    session_factory_context.reset(factory_token)
                    self.session_context.reset(token)


class AuthMiddleware(ABC):
    """
    Authenticate the requests under a path prefix.

    Decides which requests are authenticated, records the caller for the audit records, and
    sends an error response if the authentication or the request fails. Subclasses implement
    the authentication itself.
    """

    def __init__(self, app: ASGIApp, prefix: str):
        """
        Initialize the middleware.

        :param app: The wrapped ASGI app.
        :param prefix: The path prefix of the requests to authenticate. It must be audited
            (audit_caller_fields), so that the audit records name the caller.
        :raises ValueError: if the prefix is not audited.
        """
        if prefix not in audit_caller_fields():
            raise ValueError(f"The authenticated path prefix '{prefix}' is not audited.")
        self.app = app
        self.prefix = prefix

    def is_protected(self, path: str) -> bool:
        """
        Check if a path is protected by this middleware, which then requires the request to be authenticated.

        :param path: The request path.
        :returns: True if the path is protected by this middleware.
        """
        return is_path_under(path, self.prefix)

    @abstractmethod
    async def authenticate(self, scope: Scope) -> str:
        """
        Authenticate the request, and save the caller for the route.

        :param scope: The ASGI scope of the request.
        :returns: The caller, written in the caller field of the request's audit records.
        :raises UnauthorizedUserException: if the authentication failed.
        """

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")

        # Only intercept HTTP requests that this middleware authenticates.
        if scope["type"] != "http" or not self.is_protected(path):
            await self.app(scope, receive, send)
            return

        method = scope["method"]
        LOG.debug("Authenticating request: method: %s, path: %s", method, path)

        response_started = False

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            await send(message)
            # The response has started only once its start has been sent.
            if message["type"] == "http.response.start":
                response_started = True

        try:
            caller = await self.authenticate(scope)
            # AuditMiddleware has named the field the records write the caller in.
            audit = audit_state.get()
            if audit is not None:
                audit.caller = caller
            await self.app(scope, receive, tracking_send)
        except Exception as exc:
            if response_started:
                # FastAPI has already sent a response, such as its generic 500 error, which cannot be replaced.
                LOG.exception("Exception after the response started: method: %s, path: %s", method, path)
            else:
                await _send_error_response(scope, receive, send, exc)


class UserAuthMiddleware(AuthMiddleware):
    """Authenticate the user of an API request with a JWT token, session cookie or API key."""

    def __init__(self, app: ASGIApp, auth_service: AuthService):
        """
        Initialize the middleware.

        :param app: The wrapped ASGI app.
        :param auth_service: The service to validate JWT tokens and API keys.
        """
        super().__init__(app, deployment_config().API_PREFIX_V1)
        self.auth_service = auth_service

    async def authenticate(self, scope: Scope) -> str:
        method, path = scope["method"], scope.get("path", "")

        # Extract JWT token or API key.
        jwt_token, api_key = await extract_jwt_token_and_api_key(method, path, scope)

        # Authenticate user.
        user = await verify_user(method, path, self.auth_service, jwt_token, api_key)

        # Save user in the request state.
        state = scope.setdefault("state", {})
        state["user"] = user

        return user.user_id


class SyncAuthMiddleware(AuthMiddleware):
    """Authenticate the sync client of a sync request with its signed bearer token.

    A sync client is a service, not a user, so the audit records name it in their own field.
    """

    def __init__(self, app: ASGIApp):
        """
        Initialize the middleware.

        :param app: The wrapped ASGI app.
        """
        super().__init__(app, deployment_config().API_PREFIX_SYNC)

    async def authenticate(self, scope: Scope) -> str:
        # The signature is checked against every configured key, so off the event loop.
        return await anyio.to_thread.run_sync(verify_sync_client, Headers(scope=scope).get("authorization"))


class AuditMiddleware:
    """
    Write an audit record of every API and sync request.

    This is the outermost middleware, so that the record has the status the client received.
    It sets the audit_state context variable for the request, naming the field of the caller
    from the request's path (audit_caller_fields), and the authentication middleware of the path
    sets the state's caller (AuthMiddleware), so that the record has it.
    """

    def __init__(self, app: ASGIApp):
        self.app = app
        # The audited path prefixes, and the field that names the caller under each.
        self.caller_fields = audit_caller_fields()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        caller_field = next(
            (field for prefix, field in self.caller_fields.items() if is_path_under(path, prefix)),
            None,
        )

        # Only intercept HTTP requests.
        if scope["type"] != "http":
            await self.app(scope, receive, send)
        # Only intercept API and sync requests.
        elif caller_field is None:
            await self.app(scope, receive, send)
        else:
            # The records name the caller in this field, null until it is authenticated.
            token = audit_state.set(AuditState(caller_field=caller_field))
            status: int | None = None

            async def audit_send(message: Message) -> None:
                nonlocal status
                if message["type"] == "http.response.start":
                    status = message["status"]
                await send(message)

            try:
                await self.app(scope, receive, audit_send)
            finally:
                audit_event(
                    "http.request",
                    f"{scope['method']} {path} {status if status is not None else 'no response'}",
                    method=scope["method"],
                    path=path,
                    route=getattr(scope.get("route"), "path", None),
                    status=status,
                )
                audit_state.reset(token)


def add_middlewares(app: ASGIApp, auth_service: AuthService, session_context: ContextVar[AsyncSession]) -> ASGIApp:
    """
    Wrap the app with the audit, session and authentication middlewares.

    The audit middleware is the outermost one, so that it records the status the client received.
    The session middleware wraps the authentication middlewares, so that the database session is
    available when UserAuthMiddleware validates an API key.

    :param app: The FastAPI app.
    :param auth_service: The service to validate JWT tokens and API keys.
    :param session_context: The context variable for the request session.
    :returns: The wrapped app.
    """
    auth_middleware = add_auth_middlewares(app, auth_service)
    session_middleware = SessionMiddleware(auth_middleware, session_context, lambda: app_state(app).session_factory)
    return AuditMiddleware(session_middleware)


def add_auth_middlewares(app: ASGIApp, auth_service: AuthService) -> ASGIApp:
    """
    Wrap the app with the user and sync authentication middlewares.

    :param app: The FastAPI app.
    :param auth_service: The service to validate JWT tokens and API keys.
    :returns: The wrapped app.
    """
    return UserAuthMiddleware(SyncAuthMiddleware(app), auth_service)


async def _send_error_response(scope: Scope, receive: Receive, send: Send, exc: Exception) -> None:
    """Send error response for middleware exceptions."""
    request = Request(scope, receive)
    if isinstance(exc, AppException):
        response: Response = app_exception_response(request, exc)
    else:
        # With the traceback, since the exception is not raised further for the server to log.
        LOG.error("Unexpected middleware exception: %s", exc, exc_info=exc)
        response = server_error_response(request, 500, "Unexpected error")
    await response(scope, receive, send)


async def extract_jwt_token_and_api_key(
    method: str, path: str, scope: MutableMapping[str, Any]
) -> tuple[str | None, str | None]:
    headers = Headers(scope=scope)
    cookies = {}
    if headers.get("cookie"):
        c = SimpleCookie()
        c.load(headers.get("cookie"))
        cookies = {k: v.value for k, v in c.items()}

    # Extract JWT token from the Secure HttpOnly cookie.
    jwt_token = cookies.get(AUTH_COOKIE)
    if jwt_token:
        LOG.debug("JWT Authorization token in cookie: method: %s, path: %s", method, path)

    # Extract JWT token or API key from the Authorization header.
    api_key = None
    if not jwt_token:
        auth_header = headers.get("authorization")
        if auth_header:
            parts = auth_header.split()
            if len(parts) == 2 and parts[0].lower() == "bearer":
                api_key_or_jwt_token = parts[1]
                try:
                    # Check if token is a JWT
                    jwt.get_unverified_header(api_key_or_jwt_token)
                    jwt_token = api_key_or_jwt_token
                    LOG.debug(
                        "JWT Authorization token in Authorization header: method: %s, path: %s",
                        method,
                        path,
                    )
                except Exception:
                    # Not a JWT -> treat as API key
                    api_key = api_key_or_jwt_token
                    LOG.debug("API key in Authorization header: method: %s, path: %s", method, path)

    return jwt_token, api_key


async def verify_user(
    method: str,
    path: str,
    auth_service: AuthService,
    jwt_token: str | None = None,
    api_key: str | None = None,
) -> User:
    """Authenticate the user of an API request with a JWT token or an API key.

    The sync client of a sync request is authenticated by verify_sync_client instead.

    :param method: The HTTP method.
    :param path: The request path.
    :param auth_service: service to validate JWT tokens and API keys.
    :param jwt_token: The JWT token.
    :param api_key: The API key.
    :returns: The authenticated user.
    """

    if jwt_token:
        try:
            # Verify the JWT token.
            user_id, user_name = auth_service.validate_jwt_token(jwt_token)
            return User(user_id=user_id, user_name=user_name)
        except Exception as exc:
            LOG.warning("App middleware JWT authorization failed: method: %s, path: %s, error: %s", method, path, exc)
            raise UnauthorizedUserException("Authorization failed")
    elif api_key:
        try:
            # Verify the API key.
            user_id = await auth_service.validate_api_key(api_key)
            if user_id is None:
                LOG.warning("App middleware API key authorization failed: method: %s, path: %s", method, path)
                raise UnauthorizedUserException("Authorization failed")
            return User(user_id=user_id, user_name=user_id)
        except Exception as exc:
            LOG.warning(
                "App middleware API key authorization failed: method: %s, path: %s, error: %s", method, path, exc
            )
            raise UnauthorizedUserException("Authorization failed")
    else:
        raise UnauthorizedUserException("Authorization failed")


def verify_sync_client(authorization: str | None) -> str:
    """Authenticate the sync client of a sync request with its signed bearer token.

    The sync client signs the JWT token with its private key, and this service verifies it
    with the client's public key from SYNC_CLIENTS.

    :param authorization: The Authorization header.
    :returns: The issuer of the sync client whose key verified the token.
    :raises UnauthorizedUserException: if the bearer token verification failed.
    """

    scheme, token = get_authorization_scheme_param(authorization)

    config = sync_config()
    if scheme.lower() != "bearer" or not token or not config.SYNC_CLIENTS:
        raise UnauthorizedUserException("Authorization failed")

    # Every configured public key is tried. This allows the sync client to
    # replace a key while the previous one is still accepted.
    error: jwt.InvalidTokenError | None = None
    for client in config.SYNC_CLIENTS:
        for public_key in client.public_keys:
            try:
                jwt.decode(
                    token,
                    key=public_key,
                    algorithms=[SYNC_TOKEN_ALGORITHM],
                    audience=config.SYNC_AUDIENCE,
                    issuer=client.iss,
                    leeway=SYNC_TOKEN_LEEWAY,
                    options={"require": SYNC_TOKEN_CLAIMS},
                )
                LOG.debug("Sync request authorized for %s.", client.iss)
                return client.iss
            except jwt.InvalidSignatureError as ex:
                # Not the key this token was signed with, which is the expected
                # answer from every key but one.
                if error is None:
                    error = ex
            except jwt.InvalidTokenError as ex:
                # A key verified the signature, so this is about the token itself.
                error = ex

    # The specific error is logged but not reported to the caller.
    LOG.info("Sync token verification failed: %s", error)
    raise UnauthorizedUserException("Authorization failed")
