# Application Bootstrap

## Module Overview

This module covers how the Tap2Cloud backend is assembled, configured, and launched. It centers on a custom `FastAPI` subclass that wires middleware, routers, exception handlers, and a plugin-style extension system for clients and services, plus the Gunicorn/Uvicorn launcher that serves the app in production. Downstream projects install this package as a library, subclass `CustomFastAPI`, and build their own app with their own `Config`.

## Architecture Diagram

```mermaid
graph TD
  Launcher[launcher.py<br/>Gunicorn StandaloneApplication] --> App[main.app]
  App --> CFA[CustomFastAPI]
  CFA --> Cfg[Config]
  CFA --> MW[get_middleware_stack]
  MW --> ULM[UploadLimitMiddleware]
  CFA --> Router[api_router]
  CFA --> EH[application_exception_handler]
  CFA --> Life[lifespan]
  CFA --> Ext[load_extension → clients]
  Life --> Engine[database_engine]
  Ext --> TB[token_backend]
  Ext --> Crypto[cryptography_provider]
  Ext --> Store[storage]
  Ext --> Mail[email_provider]
  Ext --> Cel[celery_app]
  Ext --> Rds[redis]
  Worker[celery worker<br/>-A t2c_backend.main:celery] --> App
```

## Components

### `CustomFastAPI` (`t2c_backend/main.py`)

A `FastAPI` subclass that encapsulates all application setup. Instantiating it builds the fully configured ASGI app; `CustomFastAPI.create()` additionally runs the async `setup_hook()` to load client extensions.

Key responsibilities:

- **Configuration** — reads a `Config` instance (overridable via the `config_class` attribute so subclasses can supply their own settings), and derives `title`, `version` (from `project_meta`), and `debug` (on unless `ENVIRONMENT == PRODUCTION`).
- **Middleware & routers** — installs the middleware stack from `get_middleware_stack()` (see below) and includes `api_router` under the configured `API_STR` prefix (default `/api`). `get_api_router()` is a hook subclasses can override to swap the route table.
- **Exception handling** — registers `application_exception_handler` for all `ApplicationError` subclasses.
- **Extension system**: a lightweight plugin loader (`load_extension`, `_load_from_module_spec`, `_call_module_finalizers`). Each extension module exposes a `setup(app)` coroutine or function, and optionally a `teardown(app)`.
  - `setup_hook()` loads the `initial_clients`: `token_backend`, `cryptography_provider`, `storage`, `email_provider`, `celery_app` and `redis`, in that order.
  - It catches and logs an extension that fails to load, so one broken client (e.g. a missing Lettr key) leaves that client absent without stopping the app. See [Clients](clients.md#loading-order-and-failure-behaviour).
- **Registries**: `self.clients` (a `DictContainer`) holds singleton clients registered with `add_client()`. `self.services` (a session-scoped `DictContainer`) holds per-request service instances registered with `add_service()`.
- **OpenAPI**: `openapi()` post-processes the schema in two steps.
  - `_fix_binary()` corrects the types of binary file-upload fields.
  - `_fix_form_json()` replaces each multipart field declared with `form_json(Model)` (marked `x-form-json` in the generated schema) with a `$ref` to that model. It first adds every model in `utils.misc.FORM_JSON_MODELS` to `components/schemas`, built with Pydantic's `models_json_schema`. Swagger therefore documents the JSON structure expected inside fields such as `asset_type_data` or `task`, instead of a bare string. See [Utilities](utilities.md).

Key methods:

| Method | Purpose |
| --- | --- |
| `create()` (classmethod) | Build an instance and run `setup_hook()` — the canonical entry point |
| `setup_hook()` | Load all `initial_clients` extensions, logging failures |
| `load_extension(name, *, package)` | Import a module and call its `setup(app)` |
| `add_client(client, client_name)` | Register a singleton client (rejects duplicates) |
| `add_service(service, session_id)` | Register a per-session service instance |
| `openapi()` | Generate and cache the OpenAPI schema with binary fixups |

The module also defines a lazy `__getattr__` for two names:

- **`app`**: importing `t2c_backend.main.app` builds the standalone app on demand, via `asyncio.run(CustomFastAPI.create())`.
- **`celery`**: reading `t2c_backend.main.celery` builds `app` the same way and returns `app.clients.celery_app.celery`. This is the target for a Celery worker: `celery -A t2c_backend.main:celery worker`. Use the `:celery` form, because a bare `-A t2c_backend.main` makes Celery pick up `app`, which is the FastAPI instance. The worker therefore runs a fully initialized app, with every client loaded, in its own process.

Importing `CustomFastAPI` itself never builds an app. This matters for library consumers.

### `Config` (`t2c_backend/config.py`)

A `pydantic_settings.BaseSettings` model that reads configuration from the environment (case-sensitive, empty values ignored). Notable fields:

- `ENVIRONMENT` (`ENVIRONMENT` enum), `PROJECT_NAME`, `API_STR`
- Database: `DATABASE_HOST`, `DATABASE_PORT` (default 5432), `DATABASE_USER`, `DATABASE_PASSWORD`, `DATABASE_NAME`
- Server: `APP_HOST`, `APP_PORT`, `GUNICORN_WORKERS`, `JSON_LOGS`
- `BACKEND_CORS_ORIGINS` (with an `assemble_cors_origins` validator that accepts a comma-separated string or list), `REQUEST_ID_HEADER_NAME` (default `X-Request-Id`)
- `FRONTEND_URL`, `BACKEND_URL` — public base URLs; `BACKEND_URL` is used to build absolute links back to the API (e.g. public audit-document download links)
- `MAX_UPLOAD_SIZE_MB` (default 100): the combined size cap for all files in one multipart request, enforced by `UploadLimitMiddleware`.
- `FRONTEND_URL` is also the fallback for links in emails. Endpoints that send mail first try the request's own `Origin`/`Referer` through `get_frontend_url()`. See [Utilities](utilities.md).
- `REDIS_URL` (required): the connection URL for the `redis` client.
- Email code and token lifetimes, all read by `UserEmailTokenService`:

  | Setting | Default | Meaning |
  | --- | --- | --- |
  | `USER_EMAIL_VERIFICATION_TOKEN_EXPIRY_DAYS` | *required* | Lifetime of an unused `/verify?token=…` link. After it expires, signing in or asking for a resend issues a new token. |
  | `USER_FORGOT_PASSWORD_TOKEN_EXPIRY_HOURS` | *required* | Lifetime of the reset token returned after a forgot-password code is verified |
  | `USER_EMAIL_CODE_EXPIRY_MINUTES` | *required* | TTL of a 6-digit code in Redis (also sent to the template as `expiry_minutes`) |
  | `USER_EMAIL_CODE_MAX_ATTEMPTS` | *required* | Wrong guesses allowed against one code before it is deleted |
  | `USER_EMAIL_CODE_RESEND_COOLDOWN_SECONDS` | *required* | Minimum gap between two code emails to the same address |
  | `USER_EMAIL_CODE_MAX_DAILY_MAILS` | `20` | Code emails per address within one `EMAIL_BLOCK_SECONDS` window |
  | `USER_EMAIL_CODE_MAX_DAILY_FAILURES` | `20` | Wrong codes per address before it is blocked for the rest of the window |
  | `EMAIL_BLOCK_SECONDS` | `86400` | Length of the send-count and failure-count windows |

Clients read their own settings through their own `Config` classes, not this one. These include `SECRET_KEY`, `CRYPTOGRAPHY_KEY`, `STORAGE_TYPE`/`BUCKET`, `EMAIL_PROVIDER_API_KEY`/`SENDER_EMAIL`/`SENDER_NAME`, and `CELERY_BROKER_URL`. See [Clients](clients.md).

Properties `project_root_path` (also exported to the `PROJECT_ROOT_PATH` env var) and `project_meta` (parsed from `pyproject.toml`) support file storage and version reporting.

### Middleware stack (`get_middleware_stack` in `t2c_backend/main.py`)

`get_middleware_stack(app_config)` returns the ordered list of Starlette `Middleware` entries:

| Order | Middleware | Purpose |
| --- | --- | --- |
| 1 | `CORSMiddleware` | CORS using `BACKEND_CORS_ORIGINS` |
| 2 | `CorrelationIdMiddleware` | Request ID in `REQUEST_ID_HEADER_NAME` (uuid4 hex, validated) |
| 3 | `SQLAlchemyMiddleware` | Per-request DB session + service scoping |
| 4 | `LanguageMiddleware` | Sets the gettext locale from `Accept-Language` |
| 5 | `UploadLimitMiddleware` | Rejects multipart uploads over `MAX_UPLOAD_SIZE_MB` with a 413 |

`UploadLimitMiddleware` is deliberately placed after `LanguageMiddleware` so its rejection message is translated. See [Core Infrastructure](core-infrastructure.md) for each middleware's behaviour.

### `lifespan` / event handlers (`t2c_backend/core/event_handlers.py`)

An `asynccontextmanager` used as the FastAPI `lifespan`. On startup, `_startup()` constructs the `Engine` and attaches it as `app.database_engine`, using the DB settings from `Config` and enabling SQL echo outside production. `_shutdown()` is currently a no-op.

### `application_exception_handler` (`t2c_backend/core/error_handlers.py`)

Converts any `ApplicationError` into a `JSONResponse` with the error's `status_code` and a body of `{"msg": ..., "errorCode": ...}`. If the error carries a non-empty `errors` list, the body also gets `"errors": [...]`. Examples are `[{"retryAfter": 42}]` on a 429, and `[{"field": "documents", "documents": [...]}]` on a repeated-filename 400. See [Utilities](utilities.md) for the error hierarchy.

FastAPI's own validation errors (422) do not pass through this handler. Multipart JSON fields produce them through `parse_form_model`, so their `loc` points into the nested JSON.

### Launcher (`launcher.py`)

Runs the app under Gunicorn with the Uvicorn worker class:

- `StandaloneApplication` — a `gunicorn.app.base.BaseApplication` that binds host/port, sets worker count, and loads the ASGI `app`.
- `setup_logging()` / `InterceptHandler` / `StubbedGunicornLogger` — route stdlib logging, Gunicorn, and Uvicorn logs through **Loguru**, with optional JSON serialization (`JSON_LOGS`) and file rotation at 500 MB.
- `BASE_DIR` — the project root, also consumed by Alembic. Log level is mapped from `ENVIRONMENT`.

## Dependencies

```mermaid
graph LR
  Bootstrap --> CoreInfra[Core Infrastructure]
  Bootstrap --> Clients[Clients]
  Bootstrap --> Endpoints[API Endpoints]
  Bootstrap --> Utils[Utilities]
```

## Key APIs

```python
# Build a fully-initialized app (loads client extensions)
app = await CustomFastAPI.create()

# Lazily-built module attributes (standalone use):
from t2c_backend.main import app  # FastAPI app, used by launcher.py
# celery -A t2c_backend.main:celery worker   → app.clients.celery_app.celery


# Library consumers subclass and override config / routes
class MyApp(CustomFastAPI):
    config_class = MyConfig

    def get_api_router(self):
        return my_router
```

## Cross-references

- [Core Infrastructure](core-infrastructure.md) — database engine, sessions, middleware
- [Clients](clients.md) — the extensions loaded at startup
- [API Endpoints](api-endpoints.md) — the router mounted under `API_STR`
- [Utilities](utilities.md) — `Config` enums, `ApplicationError`, `DictContainer`
