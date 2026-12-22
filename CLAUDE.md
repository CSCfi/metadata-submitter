# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Run all checks in parallel (ruff, mypy, vulture, pytest)
tox -p auto

# Individual checks
tox -e ruff     # format and lint
tox -e mypy     # type check
tox -e vulture  # dead code detection (min-confidence 100)
tox -e pytest   # unit tests with coverage

# Run a single test
.venv/bin/pytest tests/unit/path/to/test_file.py::test_name -x

  # Sync dependencies and activate virtualenv. uv downloads from Artifactory (pyproject.toml), which
# needs the UV_* credentials in .env; uv does not read .env itself, and without them it fails with a 401.
set -a; eval "$(grep '^UV_' .env)"; set +a
uv sync --dev
source .venv/bin/activate

# Integration tests exactly as CI runs them: inside the runner container, with its environment
docker compose -f docker-compose.yml --env-file tests/integration/.env --profile ci run --build integration-test-runner

# Admin CLI (metadata_backend/scripts/admin.py), installed as admin. Reads the same environment variables
# as the server.
# Re-encrypt every stored metadata object with the configured OPENBAO_* key and method
admin reencrypt-objects
# Move a published and ingested submission to another project (Bigpicture: another owning user)
admin move-submission <submission_id> <target_project_id>
# Create the tables with the latest schema in an empty database (as the server does at first start)
admin database create
# Apply the pending Alembic migrations (as DATABASE_MIGRATE=true does at server start)
admin database upgrade
# Record the schema version of tables that have none, without changing them
admin database stamp [<version>]
# List the submissions with files whose SDA ingest was cancelled after an error. The sda commands exist only in a
# deployment whose profile sets sda_ingest (NBIS), so they need DEPLOYMENT=NBIS, as the server does.
admin sda list-cancelled
# Retry the SDA ingest of a submission's cancelled files
admin sda retry-cancelled <submission_id>

# Run the API server with its database and mock services
docker compose --profile dev up --build

# Start the server. This is run from Docker and requires the environment variables to be set.
metadata_submitter

# Fetch Vault secrets into .env
export VAULT_ADDR=https://...
make get_env
```

Server listens on `localhost:5430` (CSC) or `localhost:5431` (NBIS) by default; `SERVER_PORT` overrides the port.

## Architecture

### Dual-deployment design

The app has two deployment modes controlled by the `DEPLOYMENT` env var: `CSC` (default) and `NBIS`. Each has a profile in `deployment.py` (`CscDeploymentProfile`, `NbisDeploymentProfile`, looked up with `deployment_profile()`) that holds its default server port, the flags for the endpoints it serves, and the factory for its services and service handlers. `server.py:create_app()` wires the app from the profile rather than checking the deployment. Key differences:

- **CSC**: OIDC login/logout routes, Keystone (OpenStack), Metax, PID, S3/Allas file provider, API key management, submission CRUD.
- **NBIS**: DataCite DOIs, SDA Admin API, S3-Inbox file provider, background ingest scanner task (`SDAIngestService`), no OIDC login routes.

Each submission workflow (SD, FEGA, Bigpicture) likewise has a profile in `api/services/workflow.py`, looked up with `workflow_profile()`, which holds its workflow-specific submission, publishing and metadata object behaviour. A deployment's workflow is `Deployment.workflow` (`conf/deployment.py`), kept off the profile so that `dependencies.py` need not import every service. A deployment accepts only submissions of its own workflow (`dependencies.py:get_workflow`).

When working on CSC-side infrastructure (Allas/S3, Rahti, Pouta, Slurm), the `csc-docs` MCP server (configured in `.mcp.json`) can search `docs.csc.fi` for relevant reference material.

### Layered structure inside `metadata_backend/`

```
deployment.py # Deployment profiles: per-deployment workflow, port, endpoints and services
conf/         # Pydantic-settings config classes, one per external service
services/     # HTTP client wrappers for external services (ServiceHandler base class)
api/
  handlers/   # FastAPI route handlers (thin: validate, delegate, return)
  services/   # Business logic called by handlers
  models/     # Pydantic request/response models
  processors/ # XML parsing/generation (FEGA, Bigpicture, DataCite)
  middlewares.py  # ASGI: AuditMiddleware (audit log) + SessionMiddleware (DB txn) + UserAuthMiddleware (JWT/cookie/API key) + SyncAuthMiddleware (sync token)
database/
  postgres/
    models.py         # SQLAlchemy ORM models
    repositories/     # DB access (one file per domain entity)
    services/         # DB-level business logic wrapping repositories
    repository.py     # Engine/session factory, context variable for sessions, schema creation
    alembic/          # Migration scripts
    schema/create.sql # Readable record of the current schema
```

### Request lifecycle

1. `AuditMiddleware` writes one audit record per `/v1/...` and `/sync/...` request (see *Audit log*). It is the outermost middleware, so that it records the status the client received.
2. `SessionMiddleware` opens a SQLAlchemy async transaction for `/v1/...` and `/sync/...` requests and stores it in a `ContextVar`; commits or rolls back when the response starts. It wraps the authentication middlewares (`middlewares.py:add_middlewares`), so that the session exists when an API key is validated. If the commit fails, the transaction is rolled back, the route's response is dropped and the client receives a 500 error response instead. Sending that response does not commit or roll back the transaction again.
3. `UserAuthMiddleware` validates a JWT bearer token, session cookie or API key on every `/v1/...` request (`middlewares.py:verify_user`), and `SyncAuthMiddleware` a signed sync token on every `/sync/...` request (`verify_sync_client`). Both inherit `AuthMiddleware`, which authenticates every path under its prefix before routing, so an unknown path gives 401 rather than 404. Other paths — `/health`, the OIDC login routes, `/openapi.json` — are passed through and authorize themselves, or not at all.
4. FastAPI dispatches to a handler in `api/handlers/`. Handlers call `api/services/` for business logic and `services/` for external service calls.
5. Repositories retrieve the session from the `ContextVar` directly — they never manage transactions themselves. The one exception is `committed_session()` (`database/postgres/repository.py`), described under *Publishing*.

All the middlewares match `/v1` and `/sync` as whole path segments (`middlewares.py:is_path_under`), so `/v1x` is not under `/v1`.

The background ingest scanner runs outside the middleware: `SDAIngestService._with_session` opens one
transaction per submission and sets the same `ContextVar`. An ingest error other than a database error is
raised only after that transaction commits, so the dispatch records of Admin API calls SDA accepted are kept.

### Health monitor

`/health` contacts no service. It returns the result that `HealthMonitor` (`api/services/health.py`)
stored last, so it answers at once, with the time of the check in `checked`. `lifespan` runs one round
of checks before the server serves, so a result always exists, and then runs the monitor as a task until
shutdown, cancelling it before the OpenBao service, the database engine and the shared health check client
it uses are closed. Each worker process runs its own monitor, like the ingest scanner. An app created for
unit tests (`create_app(session)`) runs none, so its tests do not contact the services; its `/health`
reports `Error` with no services. Tests put a monitor of `tests/unit/health.py:FakeHealthHandler`s in its
place.

A round checks every service at the same time, each within `HEALTH_CHECK_TIMEOUT` (default 5 s), enforced
with `asyncio.timeout` around the whole check, the database's included. A check that runs out of time
reports the service as `Degraded`, and one that raises as `Error`. It is the only timeout of a check:
the shared health check client of `ServiceHandler` has none. The next round
starts `HEALTH_CHECK_INTERVAL` (default 60 s) after a round ends. `conf/health.py` requires both to be
positive and the timeout to be less than the interval, so an invalid value fails at startup.

A result older than `MAX_AGE_INTERVALS` (3) intervals is reported with the status `Error`, keeping each
service's last health. Without that, a monitor task that died, or hung in a check that ignores
cancellation, would leave its last result, possibly `Up`, in place for good; checking that the task is
alive would catch only the first. The age is not configurable: because the timeout is less than the
interval, three intervals always exceed the longest normal gap between results (interval + timeout).

The response status is always 200, so the container probe (`docker-compose.yml`: every 10 s, 3 s timeout,
3 retries, `curl --max-time 2`) shows only that the server responds, and a container is not restarted
because another service is down. The API containers depend on the mocks they check being healthy, so that
the integration tests, which expect every service `Up`, never read a startup round taken before a mock was
up. In the `demo` profile the NBIS API runs without mockadmin, so that dependency is `required: false`.

### Cancelled ingest

The Bigpicture ingest scanner cancels the ingest of a file that ends in an error a retry will not fix: one that SDA
lists as failed, or no longer lists after a transient error (both `user_error`, told apart by `ingest_error`), or one
whose ingest step failed with an unexpected error of our own (`permanent_error`, `_classify_admin_error`). Every failed
Admin API request is transient, whatever its status. SDA returns 404 when the file is not in the status that the
request needs (`uploaded` for ingest, `verified` for the accession), for example because an earlier request that timed
out was accepted after all, and SDA before v4.1.0 returns 400 for that, at least for the accession. So a 400 does not
show that the request is invalid, and an invalid request is sent again until an operator looks into it. It has been
confirmed with SDA that SDA does not retry a file it has reported as failed. The cancelled state is the file row itself, with no schema change: `ingest_status = 'error'`
with one of those two error types (`is_ingest_cancelled`, `api/services/ingest.py`). The status sync skips a cancelled file, so it keeps its error even once SDA lists it
again, for example after the user uploads it again, until an operator retries it with the admin CLI's
`sda retry-cancelled`. The other files of the submission carry on, the submission is not ingested meanwhile, and once
every file is ready or cancelled its inbox is no longer listed. A file is named in a warning on the scan that
cancels it.

A `transient_error` (`ServiceHandlerSystemException`, such as a timeout) does not itself cancel the file: the next sync
puts the file back to the status SDA lists, and the failed request is sent again. If SDA by then lists the file as
failed, or no longer lists it, the sync stores a `user_error` instead, which cancels it. Publishing checked that the
data files were in the inbox, and uploaded the metadata XMLs there, so a file that SDA no longer lists has disappeared
since, and an operator should look at it.

`sda retry-cancelled` (`SDAIngestRetryService`) claims the submission as the scanner does, so the two never work on
it at once, puts its cancelled files back to `submitted` without their errors, and deletes the records of their
earlier requests, so that the retry cooldown does not hold them back. The next scan reads their statuses from SDA,
cancels again a file that SDA still lists as failed, and leaves a file that SDA does not list waiting to be
uploaded. `sda list-cancelled` prints the submissions with cancelled files, and the files, as JSON. The admin
CLI registers the `sda` commands only when the deployment profile's `sda_ingest` is set, as the server starts the
scanner only then.

### Logging

`LOG_FORMAT` (`TEXT` by default, or `JSON`) sets the format of every log. Every log except the audit
log is written by the root logger's handler: uvicorn is started with `log_config=None`, so it
configures no logging of its own. The root logger is at WARNING, so libraries, uvicorn included,
inherit its level and log only problems, even at `LOG_LEVEL=DEBUG`. Uvicorn's request (access) log
and startup lines are INFO, so they are not written: every `/v1` and `/sync` request is in the audit log instead,
and no client IP address is logged. `LOG_LEVEL` sets the level of the `server` logger only. To debug a
library, set its own logger's level. `LOG_FORMAT` and `LOG_LEVEL` are read by
`conf/log.py:LogConfig` when `helpers/logger.py` is imported, unlike the other configs, since logging
is set up before anything logs. Both are matched case-insensitively, and `LOG_LEVEL` also accepts
`WARN` and `FATAL`, as the logging module does. An invalid value fails at startup. In JSON every line
is one python-json-logger object. Both formats write the time in UTC, as ISO 8601 with milliseconds
and `Z` (`2026-10-26T17:42:31.123Z`). The text format escapes control characters in a message (C0,
C1, and U+2028 and U+2029), such as a newline from a decoded `%0A` in a path, and indents the lines
of a traceback or stack, so that request data cannot start a forged log line; JSON escapes them
anyway.

### Audit log

The `audit` logger (`helpers/logger.py`) records who did what. Its level is fixed and it does not
propagate, so it is written whatever `LOG_LEVEL` is. A record has a machine-readable `action`, a readable
`message` and the caller, in the field that `middlewares.py:audit_caller_fields()` names for the
request's path: `user_id` (`User.user_id`) for `/v1`,
and `sync_client`, the issuer of the verified sync token, for `/sync`, since a sync client is a service,
not a user. A new protected path adds its prefix and field to `audit_caller_fields()`, and the field to
`_RESERVED_AUDIT_FIELDS`; an `AuthMiddleware` whose prefix is not there raises when it is created. The
field is written in every record of a request, as null until the caller is authenticated, also when the
request fails before authentication, for example in `SessionMiddleware`, so that a forged one in a
request path is not the only one on a text line. A record written outside a request has no caller field,
for example the admin CLI's `submission.move`, which goes to the command's own output (see *Changing a
submission's project*). In the JSON log format it is one
python-json-logger line; in the text format its fields follow as `key=value`, with the values and the
message quoted as JSON and the message last, so that request data in it, such as a path, cannot add
fields ahead of the real ones. In both formats an audit record is identified by its level, shown as
`AUDIT` although the record's own level is INFO, and it has no logger, process, function or line. Every
text line, audit or not, starts with the time and level; every JSON line has `levelname` and `time`. `AuditMiddleware` writes an `http.request` record
for every `/v1` and `/sync` request, including those that fail authentication (the caller is null); its `status` is null if
the app sent no response, for example if it raised before the response started. Other actions are
recorded with `audit_event(action, message, **details)`, which takes the caller from the
current request: `AuditMiddleware` sets the `audit_state` context variable to an `AuditState` for each
request, with the `caller_field` of its path, and the `AuthMiddleware` of the path sets its
`caller` once the caller is authenticated (the user id, or the verified sync token's `iss`). Details are snake_case. They
are passed to logging as one `details` field, so that no name clashes with a log record attribute, and
the audit formatters write them at the top level of the line. A detail named after a field of the audit
line (`levelname`, `message`, `time`, `action`, `user_id`, `sync_client`) is written with `_` appended, so that it does
not replace the field. Never log tokens, API keys, the authentication method, client IP addresses,
query strings or request bodies.

### Sync endpoints

For clients mirroring published metadata. `/sync` lists the submissions published within a
period, most recently published last; `/sync/{submissionId}` serves one submission's metadata
objects as a zip, with `FILES/files.json` listing its file accessions. A listed submission
carries `ingested` once SDA has released its dataset, since publication comes first. Documented
in `docs/BP_sync.md`.

Mounted **outside `/v1`**, so `UserAuthMiddleware` ignores them and `SyncAuthMiddleware`
verifies a **signed** bearer token instead (`middlewares.py:verify_sync_client`). It authenticates
**every path** under `/sync`, before routing, so a route added later cannot be left open, and
nothing is mounted without `SYNC_CLIENTS` (a `/sync` request then gets 401). As for `/v1`, an error
raised by a route after its response started is logged by the middleware rather than raised further,
and a request rejected by the middleware has no `route` in its audit record.

A syncing service signs a token per request with its private key and we hold only the public
key, so nothing configured here can issue a token this service would accept — which a shared
secret cannot say. `SYNC_CLIENTS` is a JSON array of `{iss, public_keys}`, and a key is verified
against *that* service's issuer alone, so `iss` names whoever signed rather than being a
self-asserted label. Nothing acts on `iss` beyond a debug log and the `sync_client` of the request's
audit record. `jti` is sent but neither
required nor remembered: a token lives a minute.

Three details carry the security:

- **`algorithms=["ES256"]` is an allowlist**, never the token's own `alg`. A verifier honouring
  the header would accept `HS256` signed with the public key it publishes.
- **`aud` is required**, so a token signed for another service, or one recorded in a log, does
  not authenticate here.
- **Every key of every service is tried**, since the token carries no `kid`. That is what lets a
  key be replaced with no moment when only one side has switched.

`conf/sync.py` requires `SYNC_AUDIENCE` and **parses** every key rather than only decoding it,
so one that cannot verify ES256 — not P-256, or a private key pasted by mistake — fails at
startup rather than rejecting every request.

The publication date is the only cursor: a published submission is immutable
(`check_submission_modifiable`), so `published` is stamped once and the client tracks it.
Nothing is paginated; a client narrows the period instead.

Packaging is per deployment through `SyncMetadataProvider` (`api/services/sync.py`), implemented
only by `BigpictureSyncMetadataProvider` and wired in `create_app` for NBIS. A deployment
without a provider does not serve the archive route at all.

Tested in `tests/unit/api/test_middlewares.py` (`verify_sync_client`, and the paths and the
audit record of `SyncAuthMiddleware`) and `tests/unit/api/handlers/test_sync.py` (the endpoints),
both signing through `tests/sync.py`.

### Publishing

A publish registers the submission in external services (DOI, Metax, REMS) before the request
transaction commits, so a failure after any one registration would roll back an identifier that
already exists outside. `RegistrationService` therefore writes each step inside
`committed_session()`, a separate transaction on its own connection that commits when the block
exits. A failed publish keeps what it registered, and a retry resumes from the stored registration
rather than registering again.

A retry also brings the registrations up to date with the submission, which may have changed
since the failure: Metax's title and description, the DataCite metadata (sent again without the
`publish` event once the DOI is findable, `make_findable`), and the REMS catalogue item's title.
An imported dataset's catalogue item may predate this service. Its titles, languages and info URLs are
left unchanged, except that a language without an info URL gets the discovery URL, and an item without
any localization gets an English one.

`publish_submission` checks access, then locks the submission row with `FOR NO KEY UPDATE NOWAIT`,
then checks again that it is unpublished. A concurrent publish fails at once with 409 rather than
waiting. The lock must stay `NO KEY`: the committed transactions insert registrations that
reference the submission, which needs `KEY SHARE`, and `FOR UPDATE` would block them.

`committed_session()`:

- holds a second connection while the request still holds its own, so the request transaction
  must never lock a row that a committed step needs. Postgres cannot detect that deadlock, so
  `SET LOCAL lock_timeout` turns it into an error after 10 seconds.
- raises without the session factory that `SessionMiddleware` sets in `session_factory_context`.
  The unit-test `session` fixture sets `allow_no_committed_session`, so the block runs in the test
  transaction instead. Tests of the real behaviour use a temporary SQLite database
  (`tests/unit/database/postgres/test_repository.py`, and `_transactional_client` in
  `tests/unit/api/handlers/test_publish.py`). The lock is tested against Postgres in
  `tests/integration/test_submission_lock.py`.

### Database schema

The API's database user owns the schema. The server creates the tables and records the latest Alembic
version only when none of its tables exist; with `DATABASE_MIGRATE=true` it also migrates before
starting, refusing tables that record no version. The admin `database` commands do the same without
the server.

A model change needs a migration and a regenerated `schema/create.sql`
(`python -m metadata_backend.database.postgres.repository`), which `tests/integration/test_migrations.py`
checks against the models. `create.sql` is only a readable record; tables created with it need
`database stamp`. Schema unit tests use the `sqlite_database_path` fixture and `tests/unit/sqlite.py`.

### Changing a submission's project

A submission's project can be changed only by an operator, with the admin CLI's `move-submission`
(`SubmissionMoveService`, `database/postgres/services/submission_move.py`). In Bigpicture the
project is the user who owns the submission (`NbisProjectService`). A submission of any workflow can be
moved, but only once it is both published and ingested: until then ingest still uses the project, for
example as the SDA inbox user in Bigpicture. In NBIS (Bigpicture) the ingested flag is set by this service's
`SDAIngestService` (`api/services/ingest.py`, `SubmissionService.update_ingested`), its only caller. SD
submissions can be moved too: SD's ingest sets the ingested flag from outside metadata-submitter, so no code
in this repository sets it for SD, and a published SD submission becomes movable once that ingest has marked
it ingested. The project is stored in `submissions.project_id`, in the submission
document's `projectId` (which ingest reads) and in `objects.project_id`, and all three are changed in
one transaction under the submission lock. Submission names are unique within a project, and object
names by type within a project (unique indexes `uq_submissions_submission_name` and
`uq_objects_object_name`), so the move is refused at the first name the new project
already uses. The submission API itself still refuses to change `projectId`.

A committed move is audited as `submission.move`, with the operating system user who ran the command as
`operator`, since a command has no authenticated caller. The move used to be left outside the audit
mechanism on purpose, and the record still has that limit: the CLI runs as its own process, so the record
goes to that process's own output (the terminal, `kubectl exec` session or job running it), not to the
server's log stream that is collected as the audit log. An operator who needs it in the audit trail must
capture the command's output. `operator` is `getpass.getuser()`, which takes `LOGNAME`, `USER`, `LNAME` or
`USERNAME` from the environment before the password database entry of the process's uid, so it is whatever
the environment says, not an authenticated identity. In a container the command usually runs as the image's
user (often `root` or a generic app user), or as an arbitrary uid without a passwd entry (for example on
OpenShift/Rahti), where it is null. It rarely names the person who ran the command: that comes from the
platform's own record, such as the Kubernetes API audit log of the `exec`.

### Encryption

Stored metadata objects are encrypted with OpenBao (`api/services/openbao.py`) when `OPENBAO_URL`
is set. NBIS (Bigpicture) requires it (`Deployment.requires_object_encryption`):
`create_openbao_service()` raises without `OPENBAO_URL`, and the server and the object column migration
create the service through it, so neither writes objects unencrypted there. It reads `DEPLOYMENT`, so the
migration enforces this only when run with `DEPLOYMENT=NBIS`; the server always has it set.
An NBIS unit-test app needs `tests/unit/patches/openbao_service.py:patch_create_openbao_service`, which replaces OpenBao with `tests/unit/openbao.py:MockOpenBaoService`. OpenBao authenticates with exactly one of `OPENBAO_TOKEN` and `OPENBAO_KUBERNETES_ROLE`.
Files uploaded to the NBIS inbox are Crypt4GH-encrypted (`api/services/crypt.py`).

`admin reencrypt-objects` requires `OPENBAO_URL` in every deployment, so that it never stores an
object unencrypted. It can run while the server is running: each batch is read in a short transaction,
re-encrypted outside any transaction, and written back object by object with
`UPDATE ... WHERE object_id = :id AND object = :old`, each in its own transaction, so that an object the
server changed or deleted meanwhile is skipped rather than written back with its old content. The command
holds at most one row lock, only while that update runs, and a server write to that object waits only for
it. Holding row locks across the OpenBao calls, or across a batch's write-back, would block server writes
to every object already locked, and deadlock with a server transaction that writes several objects in
another order: Postgres would then abort one of them, possibly the server request, losing its write. To change the key, configure the server with the new key and method
before running the command with the same settings, so that whatever the server writes, including an object
the command skipped, is already encrypted with them. The command logs how many objects it skipped. It is
safe to run again, for example if it skipped objects while a server instance may still have had the old
key. Each object is updated by itself, since asyncpg does not report row counts for an update run with
many parameter sets (executemany; SQLite does, so the unit tests would not catch it). The update keeps
the object's `modified` time, since its content does not change; the column's ORM `onupdate` would otherwise set it to
the time of the run. A server write committed before the write-back is tested with SQLite in
`tests/unit/scripts/test_admin.py`. SQLite has no row locks, so the lock waits and the absence of a
deadlock are tested against Postgres in `tests/integration/test_reencrypt_lock.py`. A stored object names its key, so the server
still decrypts objects encrypted with the old one.

GitLab rejects any pushed file ending in `.key` or `.pem`, so test keys are named `*_private.txt`.

### XML processing

Submissions are sent as multipart form data containing XML. `api/processors/processors.py` dispatches to format-specific processors under `api/processors/xml/` (FEGA, Bigpicture, DataCite). Processors parse/validate XML and return typed models used downstream.

### Configuration

All config classes live in `conf/` and inherit from Pydantic `BaseSettings` (env vars loaded lazily via factory functions, not at import time). `conf/deployment.py` is the top-level switch; individual service configs (e.g., `conf/datacite.py`, `conf/metax.py`) are loaded only when those service handlers are instantiated.

A config built with constructor arguments still reads the environment for every other field. On the host,
pytest's environment holds no service settings: `tests/integration/.env` is read only by `docker compose`,
and `tests/integration/conf.py` falls back to defaults. In CI, the `integration-test-runner` service's
`environment:` list sets real variables, for example `OPENBAO_TOKEN`. So a test choosing one of two
exclusive settings must `monkeypatch.delenv` the other, or it passes locally and fails in CI.
