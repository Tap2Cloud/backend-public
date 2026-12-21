# Development Setup

This module documents how to run Tap2Cloud locally for development. It covers managing the Python environment with **[uv](https://docs.astral.sh/uv/)**, and standing up throwaway **PostgreSQL**, **RabbitMQ** and **Redis** containers with the provided `development/docker-compose.yml`, so you can run the project without provisioning external services.

## Overview

Local development relies on two things the repository ships out of the box:

1. **`uv`** for the Python toolchain. It reads `.python-version`, creates the `.venv`, and installs the exact dependency set pinned in `uv.lock`.
2. **`development/docker-compose.yml`**, which runs three containers with development defaults:
   - **Postgres 18**: the database.
   - **RabbitMQ 4.3**: the Celery broker for email tasks.
   - **Redis 8.2**: email codes and rate limits.

Sending email also needs a **Celery worker** and a **Lettr** API key. Neither is provided by the compose file.

```mermaid
graph LR
  Dev[Developer] --> UV[uv sync<br/>.venv from uv.lock]
  Dev --> Compose[docker compose up<br/>development/docker-compose.yml]
  Compose --> PG[(t2c-postgresql<br/>Postgres 18, :5432)]
  Compose --> MQ[(t2c-rabbitmq<br/>:5672, UI :15672)]
  Compose --> RD[(t2c-redis<br/>:6379)]
  UV --> App[launcher.py<br/>FastAPI app]
  UV --> Worker[celery worker<br/>t2c_backend.main:celery]
  Env[your env file] --> App
  Env --> Worker
  App -->|asyncpg| PG
  App -->|codes, limits| RD
  App -->|enqueue mail| MQ
  MQ --> Worker
  Worker -->|send| Lettr[(Lettr API)]
```

## Prerequisites

- **Python 3.12** — the version pinned in `.python-version`. `uv` will fetch it automatically if it is not already installed.
- **uv** — install per the [official guide](https://docs.astral.sh/uv/getting-started/installation/) (e.g. `curl -LsSf https://astral.sh/uv/install.sh | sh`).
- **Docker + Docker Compose**: only needed for the local Postgres, RabbitMQ and Redis described below.
- **A Lettr API key and sender address**: needed for real email. Without them the `email_provider` client fails to load, the app still starts, and mail tasks fail in the worker. The test suite needs neither (see [Tests](tests.md)).

## Python Environment with uv

The project is a standard uv-managed project. Dependencies (and their dev/test groups) are declared in `pyproject.toml` and locked in `uv.lock`.

```bash
# Install main dependencies into a fresh .venv (uses .python-version + uv.lock)
uv sync

# Include the dev and test tooling (ruff, pytest, faker, ...)
uv sync --all-groups
```

Relevant `pyproject.toml` groups:

```toml
[dependency-groups]
dev = [
    "ruff>=0.17.6",
]
test = [
    "faker>=40.63.0",
    "pillow>=13.0.0",
    "pytest>=9.2.0",
    "pytest-mock>=3.17.0",
    "pytest-order>=1.5.0",
]
```

The runtime dependencies include `celery`, `lettr` (the email provider SDK) and `redis` for the email features. They also include `tzdata`, so IANA time-zone names (used by the audit report's `X-Timezone` header) resolve even on hosts without a system zoneinfo database.

Once synced, run commands inside the environment with `uv run` (no manual activation needed):

```bash
uv run ruff check .          # lint
uv run pytest                # tests
uv run python launcher.py    # start the app
```

> `uv sync` keeps `.venv` exactly in step with `uv.lock`. Add a dependency with `uv add <pkg>` (or `uv add --group dev <pkg>`), which updates both `pyproject.toml` and the lockfile.

## Local Database with Docker Compose

`development/docker-compose.yml` defines three services, so you don't have to install or configure Postgres, RabbitMQ or Redis on your host.

| Service | Image | Ports | Defaults (override via env) | Volume |
| --- | --- | --- | --- | --- |
| `t2c-postgresql` | `postgres:18.4-alpine` | `5432` | `DATABASE_USER=t2c_user`, `DATABASE_PASSWORD=root`, `DATABASE_NAME=t2c_master` | `t2c_postgresql_data` |
| `t2c-rabbitmq` | `rabbitmq:4.3-management-alpine` | `5672` (AMQP), `15672` (management UI) | `RABBITMQ_DEFAULT_USER=user`, `RABBITMQ_DEFAULT_PASS=root` | `t2c_rabbitmq_data` |
| `t2c-redis` | `redis:8.2-alpine` | `6379` | `REDIS_PASSWORD=root` (passed as `--requirepass`; AOF persistence on) | `t2c_redis_data` |

```yaml
  t2c-rabbitmq:
    image: rabbitmq:4.3-management-alpine
    ports:
      - "5672:5672"
      - "15672:15672"
    environment:
      - RABBITMQ_DEFAULT_USER=${RABBITMQ_DEFAULT_USER:-user}
      - RABBITMQ_DEFAULT_PASS=${RABBITMQ_DEFAULT_PASS:-root}
    volumes:
      - t2c_rabbitmq_data:/var/lib/rabbitmq
      - ./rabbitmq/permit-deprecated.conf:/etc/rabbitmq/conf.d/10-permit-deprecated.conf:ro

  t2c-redis:
    image: redis:8.2-alpine
    ports:
      - "6379:6379"
    command: ["redis-server", "--appendonly", "yes", "--requirepass", "${REDIS_PASSWORD:-root}"]
```

Key points:

- **Defaults line up with the code defaults.**
  - The RabbitMQ credentials match `CELERY_BROKER_URL`'s default, `amqp://user:root@localhost:5672`, so the broker needs no configuration locally.
  - For Redis, set `REDIS_URL` with the password, e.g. `redis://:root@localhost:6379/0`. `REDIS_URL` has no default.
- **`development/rabbitmq/permit-deprecated.conf`** sets `deprecated_features.permit.transient_nonexcl_queues = true`. RabbitMQ 4.x denies transient non-exclusive queues by default, and Celery declares its worker remote-control (pidbox) queue that way. Without this setting, `celery inspect` / `celery control` do not work. The file itself calls the setting a temporary bridge, since RabbitMQ may remove the feature in a future major version.
- **Overridable**: each default reads from your shell or from a compose `.env`.
- **Persistent**: data survives restarts through the three named volumes.
- **Isolated network**: all three run on a dedicated bridge network (`172.16.112.0/24`).

Start the services:

```bash
docker compose -f development/docker-compose.yml up -d
```

Stop it (keeping data):

```bash
docker compose -f development/docker-compose.yml down
```

Stop and wipe the data volume for a clean slate:

```bash
docker compose -f development/docker-compose.yml down -v
```

## Putting It Together

The application reads its configuration from the process environment via `pydantic-settings` (see [Application Bootstrap](application-bootstrap.md)).

**The repository does not ship an environment file.** `.gitignore` excludes `.env`, so a local `.env/.env.development` is something each developer creates. The commands below assume that path. The variables it must define:

- **Core `Config`**:
  - `ENVIRONMENT`, `PROJECT_NAME`.
  - `DATABASE_HOST`, `DATABASE_USER`, `DATABASE_PASSWORD`, `DATABASE_NAME`. `DATABASE_PORT` defaults to 5432.
  - `APP_HOST`, `APP_PORT`, `GUNICORN_WORKERS`, `JSON_LOGS`, `FRONTEND_URL`, `BACKEND_URL`, `REDIS_URL`.
  - `USER_EMAIL_VERIFICATION_TOKEN_EXPIRY_DAYS`, `USER_FORGOT_PASSWORD_TOKEN_EXPIRY_HOURS`, `USER_EMAIL_CODE_EXPIRY_MINUTES`, `USER_EMAIL_CODE_MAX_ATTEMPTS`, `USER_EMAIL_CODE_RESEND_COOLDOWN_SECONDS`.
  - Optional: `USER_EMAIL_CODE_MAX_DAILY_MAILS`, `USER_EMAIL_CODE_MAX_DAILY_FAILURES`, `EMAIL_BLOCK_SECONDS`, `BACKEND_CORS_ORIGINS`, `MAX_UPLOAD_SIZE_MB`.
- **Clients**:
  - `STORAGE_TYPE`, `BUCKET`.
  - `EMAIL_PROVIDER_API_KEY`, `SENDER_EMAIL`, and optionally `SENDER_NAME`.
  - `SECRET_KEY` and `CRYPTOGRAPHY_KEY` default to a random value generated per process. If they are left unset, tokens and `pass_id`s stop matching across restarts and between the API and the worker, so set both.
  - Optional: `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`.
- **Translations**: `PROJECT_ROOT_PATH` (see below).

Set `ENVIRONMENT=development` (or `production`) **before the first migration**. Migration `pkg_0008` seeds only the email-template rows for the current environment, and `data/email_templates.json` has rows for those two environments only. See [Database Migrations](database-migrations.md).

Supply the file to each process. The idiomatic uv way is `--env-file`:

```bash
# 1. Environment + dependencies
uv sync --all-groups

# 2. Start Postgres, RabbitMQ and Redis
docker compose -f development/docker-compose.yml up -d

# 3. Create the schema and seed static data (see Database Migrations); run from the repo root
uv run --env-file .env/.env.development alembic upgrade head

# 4. Compile the translations (.mo files are build output and are not committed)
uv run pybabel compile -d t2c_backend/locales -D messages

# 5. Run the app
uv run --env-file .env/.env.development python launcher.py

# 6. In a second terminal: run the Celery worker that sends email
uv run --env-file .env/.env.development celery -A t2c_backend.main:celery worker --loglevel=info
```

Without step 6, registration, resend and forgot-password requests still succeed: the code is stored and the task is queued in RabbitMQ. The email is only sent once a worker consumes the queue. Use the `:celery` form of `-A`, because plain `-A t2c_backend.main` would make Celery pick up the FastAPI `app` (see [Clients](clients.md#celeryapp-clientscelery_app)).

Re-run step 4 whenever a `t2c_backend/locales/*/LC_MESSAGES/messages.po` file changes. Without
compiled catalogs the app still starts, but every message falls back to English.

## Translations

User-facing strings (e.g. the audit report PDF labels) are translated with gettext. The source catalogs live in `t2c_backend/locales/<lang>/LC_MESSAGES/messages.po` for six languages — `de`, `en`, `es`, `fr`, `it`, `nl` — and all six carry the same set of message ids.

- **Only `.po` files are committed.** `*.mo` is in `.gitignore`, so a fresh checkout has no compiled catalogs until you run `pybabel compile` (step 4 above).
- **Lookup path.** `core/i18n` loads catalogs from `$PROJECT_ROOT_PATH/locales` with `fallback=True`. Point `PROJECT_ROOT_PATH` at the `t2c_backend` directory in your env file, which is why the compile step targets `t2c_backend/locales`. A missing or uncompiled catalog is not an error — the original (English) msgid is returned.
- **Packaging.** `pyproject.toml` ships the `.po` sources as package data (`[tool.setuptools.package-data] t2c_backend = ["locales/*/LC_MESSAGES/*.po"]`) so downstream projects can reuse them.

### Merging core translations into a downstream project

A project built on top of this package keeps its own `messages.po` per language and compiles one `messages.mo` from it. `t2c_backend/core/i18n/sync.py` copies the core messages into those catalogs first:

```bash
python -m t2c_backend.core.i18n.sync path/to/your/locales
pybabel compile -d path/to/your/locales -D messages
```

Copied entries are tagged with a `t2c_backend` auto comment and are dropped and re-added on every run, so edits or removals in the core catalogs propagate. Entries without that marker belong to the downstream project and win over a core entry with the same msgid. Core messages that `pybabel update` had marked obsolete in the downstream catalog are reactivated.

FastAPI then serves the OpenAPI docs under the app's `/api` prefix.

## Cross-references

- [Application Bootstrap](application-bootstrap.md) — how `Config` and the launcher assemble the app
- [Database Migrations](database-migrations.md) — Alembic environment and `alembic upgrade head`
- [Core Infrastructure](core-infrastructure.md) — the async engine and session handling that connect to this database
- [Clients](clients.md) — the Celery, Redis and email clients these containers serve
- [Tests](tests.md) — what the test suite needs (Postgres + Redis, no broker or Lettr)
- [Repository Overview](overview.md) — top-level architecture and technology stack
