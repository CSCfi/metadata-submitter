# Bigpicture deployment configuration

Environment variables of the SD Submit API in the Bigpicture (NBIS) deployment. Variables of
individual features are also described in their own documents: importing existing datasets in
[BP_import.md](BP_import.md) and syncing published submissions in [BP_sync.md](BP_sync.md).

## Environment variables

| Variable                      | Description                                                                                                                                                                                                                                                                       |
|-------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| DEPLOYMENT                    | Deployment configuration ("NBIS").                                                                                                                                                                                                                                                |
| API_PREFIX                    | API root path (default value "").                                                                                                                                                                                                                                                 |
| SERVER_PORT                   | Port the server listens on (default value "5431").                                                                                                                                                                                                                                |
| ALLOW_REGISTRATION            | Register published submissions with DataCite and REMS (true/false, default true).                                                                                                                                                                                                 |
| BP_CENTER_ID                  | Center ID used in Bigpicture IDs assigned by the API.                                                                                                                                                                                                                             |
| IMPORT_USERS                  | JSON array of the ids of the users allowed to import existing datasets. See [BP_import.md](BP_import.md).                                                                                                                                                                         |
| S3_ENDPOINT                   | Bigpicture Inbox S3 bucket.                                                                                                                                                                                                                                                       |
| S3_REGION                     | Bigpicture Inbox S3 bucket region.                                                                                                                                                                                                                                                |
| CRYPT4GH_PUBLIC_KEY           | Base64 encoded PEM public Crypt4GH key for encrypting metadata objects written out after publish. Alternative to CRYPT4GH_PUBLIC_KEY_URL. Does not support key rotation.                                                                                                          |
| CRYPT4GH_PUBLIC_KEY_URL       | URL providing the PEM public Crypt4GH key for encrypting metadata objects written out after publish. Cached for one hour. Supports key rotation.                                                                                                                                  |
| OPENBAO_URL                   | Required. OpenBao server URL. Metadata objects stored in the database are encrypted using OpenBao. The server refuses to run without it.                                                                                                                                          |
| OPENBAO_TOKEN                 | OpenBao token. Alternative to OPENBAO_KUBERNETES_ROLE.                                                                                                                                                                                                                            |
| OPENBAO_KUBERNETES_ROLE       | OpenBao role for Kubernetes service account authentication. The service account token is exchanged for an OpenBao token. Alternative to OPENBAO_TOKEN.                                                                                                                            |
| OPENBAO_KUBERNETES_MOUNT      | OpenBao Kubernetes authentication method mount path (default value "kubernetes").                                                                                                                                                                                                 |
| OPENBAO_TRANSIT_MOUNT         | OpenBao transit secrets engine mount path holding OPENBAO_OBJECT_KEY_NAME (default value "transit").                                                                                                                                                                              |
| OPENBAO_OBJECT_KEY_NAME       | OpenBao encryption key used to encrypt the metadata objects stored in the database. Required when OPENBAO_URL is defined.                                                                                                                                                         |
| OPENBAO_OBJECT_ENCRYPTION     | Encryption method used for metadata objects stored in the database. "envelope" (default): metadata objects are encrypted with data encryption keys created for the provided key encryption key. "direct": metadata object are directly encrypted with the provided symmetric key. |
| ADMIN_URL                     | NeIC SDA Admin API URL.                                                                                                                                                                                                                                                           |
| ADMIN_TOKEN                   | NeIC SDA Admin API token.                                                                                                                                                                                                                                                         |
| INGEST_SCAN_INTERVAL          | Interval in seconds of the background scanner that ingests the files of published submissions (default value 60).                                                                                                                                                                 |
| INGEST_WORKERS                | Maximum number of submissions ingested concurrently (default value 4).                                                                                                                                                                                                            |
| INGEST_RETRY_COOLDOWN_SECONDS | Minimum time in seconds before an SDA Admin API request that still looks pending is sent again, in case the original was lost (default value 21600).                                                                                                                              |
| JWT_ISSUER                    | User's JWT token issuer.                                                                                                                                                                                                                                                          |
| JWT_ALGORITHM                 | Algorithm used to sign and verify user's JWT.                                                                                                                                                                                                                                     |
| JWT_KEY                       | Public key used to verify the user's JWT signature.                                                                                                                                                                                                                               |
| DATABASE_URL                  | Submit API database URL (postgresql+asyncpg://username:password@host:port/database). See [Database](#database).                                                                                                                                                                   |
| DATABASE_MIGRATE              | Apply database migrations when the server starts (true/false, default false). See [Database](#database).                                                                                                                                                                          |
| LOG_LEVEL                     | Log level of the server log: "DEBUG", "INFO" (default), "WARNING", "ERROR" or "CRITICAL". Matched case-insensitively. "WARN" and "FATAL" are also accepted. Libraries log warnings and errors only. Log level does not affect audit logs.                                         |
| LOG_FORMAT                    | Log format: "TEXT" (default) or "JSON", for all logs.                                                                                                                                                                                                                             |
| HEALTH_CHECK_INTERVAL         | Seconds between the end of one round of health checks and the start of the next (default value 60). Must be greater than HEALTH_CHECK_TIMEOUT. See [Health](#health).                                                                                                             |
| HEALTH_CHECK_TIMEOUT          | Seconds allowed for the health check of one service, after which the service is reported as "Degraded" (default value 5). See [Health](#health).                                                                                                                                  |
| DISCOVERY_URL                 | URL used by REMS and DataCite to direct users to the dataset. Must include the placeholder {id}, which is replaced with the dataset ID (e.g., https://datasets.bigpicture.eu/datasets/{id}.html).                                                                                 |
| DATACITE_API                  | DataCite API URL.                                                                                                                                                                                                                                                                 |
| DATACITE_USER                 | DataCite user.                                                                                                                                                                                                                                                                    |
| DATACITE_KEY                  | DataCite key.                                                                                                                                                                                                                                                                     |
| DATACITE_DOI_PREFIX           | DataCite DOI prefix.                                                                                                                                                                                                                                                              |
| REMS_URL                      | REMS API URL.                                                                                                                                                                                                                                                                     |
| REMS_USER                     | REMS API user.                                                                                                                                                                                                                                                                    |
| REMS_KEY                      | REMS API key.                                                                                                                                                                                                                                                                     |
| SYNC_CLIENTS                  | Clients allowed to sync published submissions. See [BP_sync.md](BP_sync.md).                                                                                                                                                                                                      |
| SYNC_AUDIENCE                 | Audience of the JWT tokens for syncing published submissions.                                                                                                                                                                                                                     |

## Database

The API's database user, the one in `DATABASE_URL`, is expected to own the schema: it creates the
tables and applies the migrations. Run the commands below as that user.

There are two supported ways to create the tables, both with the latest schema:

- Start the server with an empty database. It creates the tables the first time it starts.
- Or create them without starting the server:

  ```bash
  admin database create
  ```

There are two supported ways to apply the migrations of a release that changes the schema:

- Start the server with DATABASE_MIGRATE=true.
- Or apply them without starting the server:

  ```bash
  admin database upgrade
  ```

The migrations must be applied before the server of the new release starts serving requests.
DATABASE_MIGRATE=true does this itself. With `database upgrade`, run it before starting the new
release's server.

The commands read the same environment variables as the server, and `admin` is on the `PATH` in the
server image.

Creating the tables with `metadata_backend/database/postgres/schema/create.sql` is not
recommended. It records no schema version, so the database cannot be migrated. If the tables were
created with it anyway, record the latest schema version before the database is next migrated:

```bash
admin database stamp
```

It records the latest version only if the tables match the latest schema, and asks for confirmation.

See [Database schema](../README.md#database-schema) for details.

## Health

`GET /health` returns the health of the services as last checked in the background (every
HEALTH_CHECK_INTERVAL amount of seconds), with the time of the check in `checked`. The status is "Error" if
that check is older than three intervals. The response status is always 200.
