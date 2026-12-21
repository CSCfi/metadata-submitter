# SD Submit API

[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?logo=pre-commit&logoColor=white)](https://github.com/pre-commit/pre-commit)

SD Submit API supports sensitive data submissions.

The SD Submit UI is contained within a separate repository, [metadata-submitter-frontend](https://github.com/CSCfi/metadata-submitter-frontend).

SD Submit API integrates with the following external services:

- OIDC Client of an OpenID Provider
- PostgreSQL database
- CSC LDAP service
- Keystone (OpenStack Identity API) ([docs](https://docs.openstack.org/api-ref/identity/v3/))
- S3 ([docs](https://docs.aws.amazon.com/AmazonS3/latest/API/Type_API_Reference.html))
- DataCite ([docs](https://support.datacite.org/docs/api))
- CSC PID
- Metax ([docs](https://metax.fairdata.fi/docs/))
- ROR ([docs](https://ror.readme.io/docs/rest-api))
- REMS ([source code](https://github.com/CSCfi/rems))
- NeIC Sensitive Data Archive ([docs](https://neic-sda.readthedocs.io/en/latest/))
- Imaging Beacon ([source code](https://github.com/CSCfi/imaging-beacon))

```mermaid
flowchart LR
    subgraph SD Submit
        UI(SD Submit UI) --> API(SD Submit API)
    end
    subgraph External services
        direction LR
        API -->|User authentication| OIDC(OIDC Client)
        API -->|All database operations| Postgres(PostgreSQL DB)
        API -->|User project listing| LDAP(LDAP Service)
        API -->|EC2 credential handling| Keystone(Keystone) --> OS(Object storage)
        API -->|Bucket/object operations| Allas(S3 API) --> OS
        API -->|DOI creation for Bigpicture| DataCiteAPI(DataCite API) --> DataCite
        API -->|DOI creation for SD| PID(PID API) --> DataCite(DataCite)
        API -->|Discovery metadata mapping| Metax(Metax API) --> Fairdata-Etsin(FairData Etsin)
        API -->|Organization identifier fetching| ROR(ROR API)
        API -->|Dataset access registeration| REMS(REMS API) --> Apply(SD Apply/REMS)
        API -->|Bigpicture file ingestion| Admin(Admin API) --> SDA(NEIC SDA)
        API -->|Bigpicture metadata| Beacon(Imaging Beacon API) --> BP-Discovery(Bigpicture Discovery)
    end
```

## 💻 Development

<details><summary>Click to expand</summary>


### Prerequisites

- `Docker`
- [`Vault CLI`](https://developer.hashicorp.com/vault/docs/get-vault)


### Initialise the project for development and testing

Clone the repository and go to the project directory:

```bash
git clone
cd metadata-submitter
```

Install `uv`, `tox` and `pre-commit` tools for development:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
uv tool install tox --with tox-uv
uv tool install pre-commit --with pre-commit-uv
pre-commit install
```

The project is managed by [`uv`](https://docs.astral.sh/uv/) (Python package and project manager),
which creates a virtual Python environment in `.venv` directory using the version defined in the [
`.python-version`](.python-version).
`uv` installs the dependencies in `uv.lock` file that are specified in the `pyproject.toml` file.

`uv` downloads the dependencies from Artifactory, which requires authentication. The credentials are the
`UV_INDEX_ARTIFACTORY_USERNAME` and `UV_INDEX_ARTIFACTORY_PASSWORD` variables in the `.env` file, so first
[configure environment variables](#configure-environment-variables). `uv` does not read the `.env` file itself.
Without the credentials, `uv sync` fails with `HTTP status client error (401 )`.

Whenever initiating a local development environment, it is a good idea to run the following commands:

```bash
uv self update  # update uv
set -a; eval "$(grep '^UV_' .env)"; set +a  # export the Artifactory credentials from .env
uv sync --dev  # sync all python dependencies
source .venv/bin/activate  # activate the uv venv
```

### Configure environment variables

Secret values for live services can be written into the `.env` file automatically with:

```bash
export VAULT_ADDR=  # Define URL address for a Vault instance
make get_env  # This will prompt a login in the web browser
```

### Run the web service and database locally

Launch both server and database with Docker by running: `docker compose --profile dev up --build` (add `-d` flag to the command to run
containers in the background).

Server can then be found from `http://localhost:5430`.

> **If you also need to initiate the graphical UI for developing the API**, check
> out [metadata-submitter-frontend](https://github.com/CSCfi/metadata-submitter-frontend/) repository and follow its
> development instructions. You will then also need to set the `REDIRECT_URL` environment variable to the UI address (
> e.g.
> add `REDIRECT_URL=http://localhost:3000` into the `.env` file) and relaunch the development environment as specified
> above.

### Keeping Python requirements up to date

The project Python package dependencies are automatically being kept up to date
with [renovatebot](https://github.com/renovatebot/renovate).

Dependencies are added and removed to the project using the `uv` commands or by directly editing the `pyproject.toml`
file. In the latter case run `uv sync` or `uv sync --dev` to update the `uv.lock` file. Like any `uv` command that downloads packages, these need the Artifactory credentials exported from `.env`
[as described above](#initialise-the-project-for-development-and-testing).

</details>


## 🛠️ Contributing

<details><summary>Click to expand</summary>

Development team members should check
[the internal contributing guidelines for Gitlab](https://gitlab.ci.csc.fi/groups/sds-dev/-/wikis/Guides/Contributing).

If you are not part of CSC and our development team, your help is nevertheless very welcome. Please
see [contributing guidelines for Github](CONTRIBUTING.md).

</details>


## 🧪 Testing

<details><summary>Click to expand</summary>

For local testing, see [above instructions](#initialise-the-project-for-development-and-testing)
for installing `uv` to create a virtual environment.

Install all testing dependencies in the virtual environment by running the following commands:

```bash
uv pip install ".[verify,test]"
source .venv/bin/activate  # activate uv virtual env
```

A pre-commit hook will execute all linting and unit tests before each commit.
All tests are also run in the Gitlab CI/CD pipeline for every merge request.


### Linting and Unit tests

The majority of the automated tests (such as unit tests, code style checks etc.)
can be run with [`tox`](https://tox.wiki/en/4.24.2/) automation with the following command:

```bash
tox -p auto
```

### Integration tests

Integration tests are run with [`pytest`](https://docs.pytest.org/en/stable/)
after the containerized testing environment has been set up.

Integration tests may be run with the following commands:

```bash
export VAULT_ADDR=https://vault.example.com:8200

# Get secrets and write .env file
make get_env

# Build and run all backend containers
docker compose --env-file tests/integration/.env --profile dev up --build -d

# Run tests
pytest tests/integration
```

To run integration tests from your local development environment and call
the /login endpoint of the API running in docker compose, you must ensure that the
mockauth hostname resolves from your machine to the container network.

To do this, edit the `/etc/hosts` file:

```bash
sudo nano /etc/hosts
```

and add:

```bash
127.0.0.1   mockauth
```

</details>


## Resources

<details><summary>Click to expand</summary>

Two resource files used by Metax are stored in metadata_backend/resource/metax directory:

- `geo_locations.json`
- `languages.json`

These files can be refreshed by running:

```bash
uv run metadata_backend/scripts/fetch_metax.py
```

</details>


## 🚀 Deployment

<details><summary>Click to expand</summary>


### Dockerfile

The Docker image can be built using the Dockerfile located in dockerfiles directory:

```bash
docker build --no-cache -f dockerfiles/Dockerfile --secret id=vault_secrets,src=.env -t cscfi/metadata-submitter .
```

Once built, run the container with:

```bash
docker run -p 5430:5430 cscfi/metadata-submitter
```


### Helm charts

> Helm charts for a kubernetes cluster deployment will also be available soon™️.


### Database schema

The server keeps its data in the PostgreSQL database given by `DATABASE_URL`.
[Alembic](https://alembic.sqlalchemy.org/en/latest/index.html) records which version of the schema a
database has, and upgrades it from one version to the next.

#### Database user

The API's database user, the one in `DATABASE_URL`, is expected to own the schema: it creates the
tables and applies the migrations. Run the `database` commands below as that user. Another user is
not supported. Nothing grants the API's user access to tables that another user created, and in
PostgreSQL only the owner of a table can apply a migration to it.

#### Creating the database for the first time

There are two supported ways to create the tables. Both create them with the latest schema and
record in Alembic that the database is at the latest version.

- Start the server. Create an empty PostgreSQL database and give it to the server in `DATABASE_URL`.
  When the server starts and finds none of its tables in the database, it creates them. Nothing else
  needs to be done, and `DATABASE_MIGRATE` makes no difference to a new database.
- Or create them without starting the server, with the same step as the server:

  ```bash
  admin database create
  ```

  It refuses a database that already has any of the server's tables.

#### Upgrading an existing database

A release that changes the schema comes with an Alembic migration for the change. The server does
not apply it unless told to: a server started against a database with an older schema may fail on
requests that use what has changed. There are two supported ways to apply the migrations:

- Start the server with `DATABASE_MIGRATE=true`. It then applies any migrations the database does not
  yet have once, before it starts serving requests. The Docker Compose files set this.
- Or apply them without starting the server:

  ```bash
  admin database upgrade
  ```

  It refuses a database that has none of the server's tables.

Both fail if the database has the tables but records no schema version, since the migrations it needs
are then unknown. See [Creating the tables with create.sql](#creating-the-tables-with-createsql).

The migrations must be applied before the server of the new release starts serving requests.
`DATABASE_MIGRATE=true` does this itself. With `database upgrade`, run it before starting the new
release's server.

Migrations read the same environment variables as the server. Most need only `DATABASE_URL`, but the
migration that moves metadata objects into a single column (`20260917_01`) also encrypts them with the
`OPENBAO_*` settings, and with `DEPLOYMENT=NBIS` it refuses to run without `OPENBAO_URL`.

A migration that cannot be applied leaves the database as it was. For example, the migration that
makes submission and metadata object names unique (`20261203_01`) stops if a project already has two
submissions, or two metadata objects of the same type, with the same name, and lists them so that
they can be renamed or removed first.

The `database` commands are in the admin CLI, `admin` (`metadata_backend/scripts/admin.py`), which
reads the same environment variables as the server. It is on the `PATH` in the server image. Locally,
activate the virtual environment first, or run it as `.venv/bin/admin`.

#### Creating the tables with create.sql

`metadata_backend/database/postgres/schema/create.sql` is kept as a readable record of the current
schema, so that a change to the schema shows as a diff. Using it to create the tables is not
recommended: it records no schema version, so the database cannot be migrated.

If the tables were created with it anyway, record the latest schema version before the database is
next migrated:

```bash
admin database stamp
```

This changes no tables. It compares the tables' columns, types, defaults, indexes and unique and
foreign key constraints with the latest schema, and records the latest version only if they match.
Tables and indexes added beside the server's own are ignored, and check constraints are not compared.
If they differ, it records nothing; the `create.sql` used was then not that of the release being
deployed. It refuses a database that already records a version, and asks for confirmation by typing
the version.

`database stamp <version>` records an older version instead, for example `database stamp 20261016_01`.
The tables cannot be compared with an older version, so give one only if the tables are exactly
those of that version: `database upgrade` then applies only the migrations after it.

#### Changing the schema

When you change the SQLAlchemy models in `metadata_backend/database/postgres/models.py`, do both of the
following, so that new and existing databases end up with the same schema:

- Add an Alembic migration under `metadata_backend/database/postgres/alembic/versions/` that makes the
  same change to an existing database. A migration does nothing to a database without the server's
  tables, since the server creates those with the current schema.
- Update `create.sql`, the readable record of the schema. It is generated from the models:

  ```bash
  python -m metadata_backend.database.postgres.repository
  ```

  The generated file lists the `CREATE INDEX` statements of a table in a different order on each run,
  and has no newline at the end. Keep only the statements that changed, so that the diff shows the
  schema change alone. The integration tests fail if `create.sql` no longer matches the models.

</details>


## Release Process

Tagged releases are made when appropriate, following the [calver](https://calver.org/) versioning scheme, which leads to releases being named YEAR.MONTH.POINT.

Images are internally pushed to artifactory, however they are only pushed to the Github Container Registry when releases are made.


## 📜 License

<details><summary>Click to expand</summary>

Metadata submission interface is released under `MIT`, see [LICENSE](LICENSE).

</details>
