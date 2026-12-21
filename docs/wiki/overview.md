# Tap2Cloud Backend — Repository Overview

## Repository Purpose

**Tap2Cloud (t2c)** is the open-source core of an **open-core platform for Digital Product Passports (DPP)** and asset lifecycle data. It provides the infrastructure for organizations to create, manage, and exchange structured product data for sustainability reporting, regulatory compliance (e.g. the EU Battery Regulation), and circular-economy initiatives. This repository is a reusable async **FastAPI** package: downstream projects install it as a library, subclass its `CustomFastAPI`, and layer proprietary modules on top.

## Architecture Overview

The codebase has a clean layered architecture. HTTP requests flow through middleware into routers, which delegate to per-request services, which use a generic repository over SQLAlchemy models. Cross-cutting clients are loaded as startup extensions and reached through the app: JWT, cryptography, storage, email (Lettr), Celery and Redis. Outgoing email is asynchronous. Services enqueue Celery tasks on RabbitMQ, and a separate worker process, built from the same app, sends them.

```mermaid
graph TD
  Launcher[Application Bootstrap<br/>launcher / CustomFastAPI] --> Endpoints[API Endpoints]
  Launcher --> Clients[Clients]
  Endpoints --> Security[Security & Permissions]
  Endpoints --> Services[Services]
  Security --> Clients
  Security --> Services
  Services --> Core[Core Infrastructure]
  Services --> Clients
  Services --> Models[Data Models]
  Endpoints --> Schemas[Schemas]
  Schemas --> Models
  Core --> Models
  Migrations[Database Migrations] --> Models
  Core --> Utils[Utilities]
  Models --> Utils
  Clients -->|mail tasks via RabbitMQ| Worker[Celery worker<br/>t2c_backend.main:celery]
```

A request lifecycle: `SQLAlchemyMiddleware` binds a DB session and service registry to the request id → the route's `JWTAPIAccessTokenBearer` verifies the token, re-hydrates the caller's org/location/roles from the DB, and checks the permission flag the route declares → `get_services` wires services onto the request-scoped session → the service runs business logic through `BaseRepository` (with automatic reader/writer engine routing), scoping rows to the caller's `location_id`/`organization_id` → the response schema maps the ORM result to the wire format.

**Accounts are verified by email before they can sign in.**

1. `POST /register` stores the user, with their preferred `language`, and emails a 6-digit code. It returns a token for the frontend's `/verify` page, not a login.
2. The code, submitted with that token, marks the email verified. Only then does `POST /login` issue JWTs; before that it answers 403 `EMAIL_NOT_VERIFIED`.
3. Forgot-password follows the same pattern: an emailed code is exchanged for a one-time reset token.

Codes, resend cooldowns and daily send and failure limits live in **Redis**. The Lettr template for each email type and language comes from the `email_templates` table. See [Services](services.md#email-verification-and-password-reset).

Access control therefore has two independent layers: **role-based permission flags** decide whether an
operation is allowed at all, and **location-based ownership** decides which rows it can touch. See
[Security & Permissions](security-and-permissions.md) and [Permissions Reference](permissions-reference.md).

The digital product passport is the deliberate exception. `GET /asset-pass/{passId}` and its document
sub-route carry no token at all: the `pass_id` — a cryptographically derived, unguessable string — *is*
the capability, so that a scanned passport resolves for anyone holding the code. Those routes stay
read-only and are bounded to the single asset the `pass_id` resolves to. Audit documents follow the same
model: `GET /public/audit-document/{documentId}/download` serves a single document by its id, which is the
link embedded in generated audit-report PDFs. See [API Endpoints](api-endpoints.md).

Uniqueness rules that no database constraint backs — organization names, which are unique per product
pass type — are enforced in the service layer instead. Because a bare "check then insert" pair lets two
concurrent requests both pass the check, those services take a transaction-scoped advisory lock on the
contended values first (`BaseRepository.lock_values`), and normalize the name so that visually identical
inputs cannot slip past the comparison. See
[Concurrency guards](core-infrastructure.md#concurrency-guards). Asset type names, unique per category
(ignoring case and surrounding whitespace), get the same lock-and-check guard and are additionally backed by
a unique index (migration `pkg_0006`); see [Data Models](data-models.md).

## Module Index

| Module | Description |
| --- | --- |
| [Application Bootstrap](application-bootstrap.md) | `CustomFastAPI` app assembly, config, lifespan, extension loader, and the Gunicorn/Uvicorn launcher |
| [Core Infrastructure](core-infrastructure.md) | Async engine with read/write routing, context-scoped sessions, `BaseRepository` (filters + concurrency guards), pagination, middleware (incl. upload size limit), i18n and catalog sync |
| [Data Models](data-models.md) | SQLAlchemy ORM entities for the DPP domain (organizations, assets, asset types, typeplates, audits, users), plus email tokens and email templates |
| [Schemas](schemas.md) | Pydantic request/response DTOs (including the email-verification and password-reset bodies) and the JWT token classes |
| [API Endpoints](api-endpoints.md) | REST routers under `/api/v1`, their auth/DI conventions, the public email-verification routes, and JSON-in-multipart fields |
| [Services](services.md) | Business-logic layer, one service per domain, resolved per request; includes the email verification / forgot-password flows and their Redis rate limits |
| [Security & Permissions](security-and-permissions.md) | JWT bearers, token classes, the bitmask permission check, password hashing, and the verified-email login gate |
| [Permissions Reference](permissions-reference.md) | All 42 permission flags with bit values, the route → permission matrix, and the default role grant |
| [Clients](clients.md) | Pluggable startup clients: token backend, cryptography provider, storage (disk/S3), Lettr email provider, Celery app + mail tasks, Redis |
| [Utilities](utilities.md) | Enums, the `ApplicationError` hierarchy (with structured `errors`), and misc helpers (`DictContainer`, datetime/string, `form_json`, `get_frontend_url`) |
| [Database Migrations](database-migrations.md) | Alembic async migration environment and versioned schema (`pkg_0001` – `pkg_0009`) |
| [Tests](tests.md) | End-to-end integration test suite: ordered, stateful `TestClient` scenarios over a migrated database, with Faker fixtures, shared container pipelines, a fake email client with eager Celery, real Redis, and cross-tenant isolation checks |
| [Development Setup](development-setup.md) | Running the project locally: `uv` environment/dependency management, the `development/docker-compose.yml` Postgres + RabbitMQ + Redis, the required environment, and the Celery worker |
| [Extending Tap2Cloud](extending.md) | How to install the core as a library and add your own models, schemas, services, clients, and endpoints in a private repo |

## Technology Stack

- **Language:** Python ≥ 3.12
- **Web framework:** FastAPI (with `fastapi-pagination`), served by Gunicorn + Uvicorn workers
- **Database:** PostgreSQL via SQLAlchemy 2.1 (async, `asyncpg`), Alembic migrations
- **Auth:** PyJWT (HS256 by default); PBKDF2-HMAC-SHA256 password hashing; role-based bitmask permissions enforced per route
- **Config:** `pydantic-settings` (environment-driven)
- **Email & background work:** Celery (RabbitMQ broker) for mail tasks, Lettr for template-based transactional email, Redis (`redis.asyncio`) for verification codes and rate limits
- **Files/PDF:** `aiofiles` disk storage (S3 backend stubbed in OSS), ReportLab for audit reports
- **Time zones:** `zoneinfo` with the `tzdata` package as a dependency
- **i18n:** gettext + Babel (`en`/`de`/`es`/`fr`/`it`/`nl`); downstream projects merge catalogs with `python -m t2c_backend.core.i18n.sync`
- **Logging:** Loguru (JSON-capable) with stdlib/Gunicorn/Uvicorn interception
- **Tooling:** Ruff (lint/format), pytest (+ pytest-order, pytest-mock, Faker)

## Getting Started

The fastest path to a running local instance uses `uv` for the Python environment and the bundled Docker Compose file for Postgres, RabbitMQ and Redis, so there are no external services to provision. See [Development Setup](development-setup.md) for the full walkthrough.

1. **Environment**: install dependencies with `uv sync --all-groups`, which uses `.python-version` and `uv.lock` to build the `.venv`.
2. **Configuration**: the app is driven by environment variables read into `Config` (`t2c_backend/config.py`) and into each client's own config. They cover:
   - The database connection, `APP_HOST`/`APP_PORT`, `ENVIRONMENT`, `PROJECT_NAME`, `FRONTEND_URL`, `BACKEND_URL`, CORS origins and `MAX_UPLOAD_SIZE_MB`.
   - `REDIS_URL` and the `USER_EMAIL_*` code and token settings.
   - The client settings: `SECRET_KEY`, `CRYPTOGRAPHY_KEY`, `STORAGE_TYPE`, `BUCKET`, `EMAIL_PROVIDER_API_KEY`, `SENDER_EMAIL`, `CELERY_BROKER_URL`.

   The repository does **not** ship an env file (`.env` is gitignored). Create your own, e.g. `.env/.env.development`. The full variable list is in [Development Setup](development-setup.md#putting-it-together).
3. **Services and database**: start Postgres, RabbitMQ and Redis with `docker compose -f development/docker-compose.yml up -d`. Then run `uv run --env-file .env/.env.development alembic upgrade head` from the repository root to create the schema and seed static data, including the email templates for your `ENVIRONMENT`. See [Development Setup](development-setup.md) and [Database Migrations](database-migrations.md).
4. **Run**: `uv run --env-file .env/.env.development python launcher.py` starts Gunicorn with Uvicorn workers, and FastAPI serves the OpenAPI docs under the app's `/api` prefix. To actually send email, also start a worker with `uv run --env-file .env/.env.development celery -A t2c_backend.main:celery worker`.
5. **Orientation** — start with [Application Bootstrap](application-bootstrap.md) to understand how the app is assembled and how clients/services are registered, then read [Core Infrastructure](core-infrastructure.md) (sessions, repository) and [API Endpoints](api-endpoints.md) (request flow). For sign-up, login and password reset, read [Services](services.md#email-verification-and-password-reset) together with [Clients](clients.md). The [Data Models](data-models.md) ER structure is the best map of the domain.
6. **Extending** — install this package as a library, subclass `CustomFastAPI` with your own `config_class` and `get_api_router()`, and register additional clients/services via the extension `setup(app)` pattern. See the full walkthrough in [Extending Tap2Cloud](extending.md).

> **Open-core note:** some capabilities — parts of organizational management, advanced access control, enterprise identity, and the concrete S3 storage backend — are provided through separate proprietary modules and are not part of this repository. The permission *enforcement* mechanism is fully open (flags, bearers, per-route checks); what is thin here is permission *administration* — every default role is seeded with the full bitmask and `POST /organization/roles` does not yet persist a submitted permission list.
