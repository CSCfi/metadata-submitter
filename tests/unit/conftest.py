"""Unit test configuration."""

import asyncio
import atexit
import io
import json
import os
import tempfile
from pathlib import Path
from typing import Any, AsyncGenerator, Callable, Generator

import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm
from pydantic import BaseModel, SecretStr
from pydantic_core import PydanticUndefined
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from metadata_backend.conf.admin import AdminConfig
from metadata_backend.conf.bigpicture import BigpictureConfig
from metadata_backend.conf.database import DatabaseConfig
from metadata_backend.conf.datacite import DataciteConfig
from metadata_backend.conf.deployment import Deployment
from metadata_backend.conf.keystone import KeystoneConfig
from metadata_backend.conf.ldap import CscLdapConfig
from metadata_backend.conf.metax import MetaxConfig
from metadata_backend.conf.oidc import DPoPKey, OIDCConfig, parse_dpop_key
from metadata_backend.conf.pid import CscPidConfig
from metadata_backend.conf.rems import RemsConfig
from metadata_backend.conf.ror import RorConfig
from metadata_backend.conf.s3 import S3Config
from metadata_backend.database.postgres.models import (
    DISPATCHES_TABLE,
    FILES_TABLE,
    OBJECTS_TABLE,
    REGISTRATIONS_TABLE,
    SUBMISSIONS_TABLE,
)
from metadata_backend.database.postgres.repositories.dispatch import DispatchRepository
from metadata_backend.database.postgres.repositories.file import FileRepository
from metadata_backend.database.postgres.repositories.object import ObjectRepository
from metadata_backend.database.postgres.repositories.registration import RegistrationRepository
from metadata_backend.database.postgres.repositories.submission import SubmissionRepository
from metadata_backend.database.postgres.repository import (
    SessionFactory,
    _session_context,
    allow_no_committed_session,
    create_engine,
    create_session_factory,
    get_sqllite_db_url,
)
from metadata_backend.database.postgres.services.dispatch import DispatchService
from metadata_backend.database.postgres.services.file import FileService
from metadata_backend.database.postgres.services.object import ObjectService
from metadata_backend.database.postgres.services.registration import RegistrationService
from metadata_backend.database.postgres.services.submission import SubmissionService
from metadata_backend.helpers.logger import _audit_formatter, _audit_handler
from metadata_backend.server import create_app
from tests.sync import sync_clients, sync_key_pair
from tests.unit.patches.openbao_service import patch_create_openbao_service

_engine: AsyncEngine | None = None
_session_factory: SessionFactory | None = None
_submission_repository: SubmissionRepository | None = None
_object_repository: ObjectRepository | None = None
_file_repository: FileRepository | None = None
_registration_repository: RegistrationRepository | None = None
_dispatch_repository: DispatchRepository | None = None

TEST_DISCOVERY_URL = "https://test_discovery/{id}"

TEST_SYNC_AUDIENCE = "https://submitter.test/api/sync"
TEST_SYNC_ISSUER = "sd-search-api"
TEST_SYNC_PRIVATE_KEY, TEST_SYNC_PUBLIC_KEY = sync_key_pair()


def pytest_configure(config):
    def _init_mandatory_envs(_confs: list[type[BaseModel]]) -> None:
        """
        Initialize mandatory environmental variables that do not have default values.
        """
        for _conf_cls in _confs:
            for _name, _field in _conf_cls.model_fields.items():
                if _field.annotation in (str, SecretStr):
                    has_default = (_field.default is not PydanticUndefined) or (_field.default_factory is not None)
                    if not has_default:
                        # Initialize mandatory string fields.
                        os.environ[_name] = "test"

    _init_mandatory_envs(
        [
            DatabaseConfig,
            DataciteConfig,
            CscPidConfig,
            CscLdapConfig,
            MetaxConfig,
            RemsConfig,
            S3Config,
            KeystoneConfig,
            OIDCConfig,
            AdminConfig,
            BigpictureConfig,
            RorConfig,
        ]
    )

    # Initialize mandatory environmental variables with specific validation rules.
    os.environ["CSC_LDAP_HOST"] = "ldap://test"
    os.environ["S3_REGION"] = "us-east-1"
    os.environ["ADMIN_TOKEN"] = "test-admin-token"
    os.environ["DISCOVERY_URL"] = TEST_DISCOVERY_URL
    os.environ["STATIC_S3_ACCESS_KEY_ID"] = "test"
    os.environ["STATIC_S3_SECRET_ACCESS_KEY"] = "test"
    os.environ["SD_SUBMIT_PROJECT_ID"] = "test"


# Postgres session.
#


async def _session_start():
    # Create SQLAlchemy engine and session factory.
    global \
        _engine, \
        _session_factory, \
        _submission_repository, \
        _object_repository, \
        _file_repository, \
        _registration_repository, \
        _dispatch_repository

    # Use SQLLite database.
    _temp_sqlite_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    atexit.register(lambda: os.remove(_temp_sqlite_file.name))

    os.environ["DATABASE_URL"] = get_sqllite_db_url(_temp_sqlite_file.name)

    _engine = await create_engine()
    _session_factory = create_session_factory(_engine)
    _submission_repository = SubmissionRepository()
    _object_repository = ObjectRepository()
    _file_repository = FileRepository()
    _registration_repository = RegistrationRepository()
    _dispatch_repository = DispatchRepository()


async def _session_finish():
    if _engine:
        # Dispose SQLAlchemy engine.
        await _engine.dispose()


def pytest_sessionstart(session):
    asyncio.run(_session_start())


def pytest_sessionfinish(session, exitstatus):
    asyncio.run(_session_finish())


# Database session fixture.


@pytest.fixture
async def session_factory() -> AsyncGenerator[SessionFactory, None]:
    yield _session_factory


@pytest_asyncio.fixture(autouse=True)
async def session(session_factory):
    async with session_factory() as session:
        async with session.begin():
            token = _session_context.set(session)
            # Run committed transactions in the test session.
            token_no_commit = allow_no_committed_session.set(True)
            try:
                # Delete existing rows from tables.
                for table in [REGISTRATIONS_TABLE, DISPATCHES_TABLE, FILES_TABLE, OBJECTS_TABLE, SUBMISSIONS_TABLE]:
                    await session.execute(text(f"DELETE FROM {table}"))
                yield session
                await session.rollback()
            finally:
                allow_no_committed_session.reset(token_no_commit)
                _session_context.reset(token)


# Database repository fixtures.


@pytest.fixture
def submission_repository() -> SubmissionRepository:
    return _submission_repository


@pytest.fixture
def object_repository() -> ObjectRepository:
    return _object_repository


@pytest.fixture
def file_repository() -> FileRepository:
    return _file_repository


@pytest.fixture
def registration_repository() -> RegistrationRepository:
    return _registration_repository


@pytest.fixture
def dispatch_repository() -> DispatchRepository:
    return _dispatch_repository


# Database service fixtures.


@pytest.fixture
def submission_service() -> SubmissionService:
    return SubmissionService(_submission_repository, _registration_repository)


@pytest.fixture
def object_service() -> ObjectService:
    return ObjectService(_object_repository)


@pytest.fixture
def file_service() -> FileService:
    return FileService(_file_repository)


@pytest.fixture
def registration_service() -> RegistrationService:
    return RegistrationService(_registration_repository)


@pytest.fixture
def dispatch_service() -> DispatchService:
    return DispatchService(_dispatch_repository)


def set_deployment_env(monkeypatch, deployment: Deployment) -> None:
    """Set the environment variables with which the app is created for the deployment."""
    monkeypatch.setenv("DEPLOYMENT", deployment)
    monkeypatch.setenv("JWT_KEY", "bW9jay1zZWNyZXQtd2hpY2gtaXMtYXQtbGVhc3QtMzItYnl0ZXM=")
    if deployment == Deployment.NBIS:
        monkeypatch.setenv("SYNC_CLIENTS", sync_clients((TEST_SYNC_ISSUER, TEST_SYNC_PUBLIC_KEY)))
        monkeypatch.setenv("SYNC_AUDIENCE", TEST_SYNC_AUDIENCE)
        monkeypatch.setenv("CRYPT4GH_PUBLIC_KEY_URL", "http://keys.test/key")


@pytest.fixture
def csc_client(monkeypatch, session) -> Generator[TestClient]:
    set_deployment_env(monkeypatch, Deployment.CSC)
    app = create_app(session)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def nbis_client(monkeypatch, session) -> Generator[TestClient]:
    set_deployment_env(monkeypatch, Deployment.NBIS)
    patch_create_openbao_service(monkeypatch)
    app = create_app(session)
    with TestClient(app) as client:
        yield client


# DPoP test fixture.


@pytest.fixture
def sqlite_database_path(monkeypatch, tmp_path: Path) -> Path:
    """
    Create a path for a new SQLite database file in the test's temporary directory, set DATABASE_URL
    to it, and return the path. The file itself is created when something first connects to it.
    """

    path = tmp_path / "database.db"
    monkeypatch.setenv("DATABASE_URL", get_sqllite_db_url(str(path)))
    return path


@pytest.fixture
def dpop_key(monkeypatch) -> DPoPKey:
    """Configure the test DPoP key in OIDC_JWKS.

    :returns: The test key
    """
    jwks = json.dumps({"keys": [json.loads(ECAlgorithm.to_jwk(ec.generate_private_key(ec.SECP256R1())))]})
    monkeypatch.setenv("OIDC_JWKS", jwks)
    return parse_dpop_key(jwks)


@pytest.fixture
def audit_records() -> Generator[Callable[[], list[dict[str, Any]]], None, None]:
    """Capture the lines written by the audit log handler, in the JSON log format.

    :returns: A function that returns the audit records written so far, parsed from JSON.
    """
    handler = _audit_handler
    stream = io.StringIO()
    previous_stream = handler.setStream(stream)
    previous_formatter = handler.formatter
    handler.setFormatter(_audit_formatter("JSON"))
    try:
        yield lambda: [json.loads(line) for line in stream.getvalue().splitlines()]
    finally:
        handler.setStream(previous_stream)
        handler.setFormatter(previous_formatter)
