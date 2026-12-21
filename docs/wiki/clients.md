# Clients

## Module Overview

Clients are pluggable, app-scoped singletons loaded at startup through the extension system. Each one exposes a `setup(app)` that calls `app.add_client(...)`. The open-source core ships six:

- **token_backend**: JWT encode/decode.
- **cryptography_provider**: reversible ID obfuscation.
- **storage**: pluggable file storage with disk and S3 backends.
- **email_provider**: transactional email through Lettr templates.
- **celery_app**: the Celery application that runs mail tasks.
- **redis**: an async Redis connection used for email codes and rate limits.

Once loaded, a client is reachable as `app.clients.<name>` (e.g. `app.clients.token_backend`). The name is `underscore(ClassName)` unless `setup` passes one explicitly.

## Architecture Diagram

```mermaid
graph TD
  Setup[setup_hook<br/>initial_clients] --> TB[TokenBackend]
  Setup --> Crypto[CryptographyProvider]
  Setup --> Store[Storage.create]
  Setup --> Email[EmailProvider]
  Setup --> Celery[CeleryApp]
  Setup --> Redis[Redis]
  Store --> Disk[DiskStorage]
  Store --> S3[S3Storage]
  TB --> JWT[PyJWT]
  Email --> Lettr[Lettr SDK]
  Celery --> Tasks[tasks.py<br/>verification / welcome / forgot-password mail]
  Tasks --> Email
  Redis --> RedisPy[redis.asyncio]
```

## Loading order and failure behaviour

`t2c_backend/main.py` lists the modules in `initial_clients`, and `CustomFastAPI.setup_hook()` loads them in this order:

| Order | Module | Registered as |
| --- | --- | --- |
| 1 | `t2c_backend.clients.token_backend` | `app.clients.token_backend` |
| 2 | `t2c_backend.clients.cryptography_provider` | `app.clients.cryptography_provider` |
| 3 | `t2c_backend.clients.storage` | `app.clients.storage` |
| 4 | `t2c_backend.clients.email_provider` | `app.clients.email_provider` |
| 5 | `t2c_backend.clients.celery_app` | `app.clients.celery_app` |
| 6 | `t2c_backend.clients.redis` | `app.clients.redis` |

`setup_hook()` catches the exception from each failed extension, logs a warning and a traceback, and goes on to the next one. **A client that fails to load does not stop the app from starting.** It is simply missing from `app.clients`. In practice:

- If `EMAIL_PROVIDER_API_KEY` or `SENDER_EMAIL` is missing, or Lettr rejects the key at startup, the app still starts but has no `email_provider`. The failure only shows up when a mail task runs.
- If the Redis server is down, `redis` still loads, because `from_url` does not connect. Requests that need Redis then fail when they first touch it.

## Components

### `TokenBackend` (`clients/token_backend/__init__.py`)

Wraps **PyJWT** for signing and verifying tokens. At construction it checks the algorithm against `ALLOWED_ALGORITHMS` (HS/RS/ES 256/384/512), and for asymmetric algorithms it confirms that `cryptography` is installed. It supports symmetric keys, static verifying keys, and JWKS URLs (`PyJWKClient`).

| Method | Purpose |
| --- | --- |
| `encode(payload)` | Sign a payload (adding `aud`/`iss` when configured); returns a JWT string |
| `decode(token, verify=True)` | Validate the signature, claims and expiry, and return the payload; raises `TokenBackendError` on failure |
| `get_verifying_key(token)` | Resolve the key: the signing key for HS*, otherwise the JWKS or verifying key |
| `get_leeway()` | Normalize the configured leeway to a `timedelta` |

`DecimalEncoder` serializes `Decimal` claims as int or float. `setup(app)` registers a `TokenBackend` that uses `HS256` and `Config().SECRET_KEY`. It underpins the token classes in [Security & Permissions](security-and-permissions.md).

### `CryptographyProvider` (`clients/cryptography_provider/__init__.py`)

A small reversible codec keyed by a custom alphabet (`Config().CRYPTOGRAPHY_KEY`). `encode(string)` treats the UTF-8 bytes as a big integer and writes it in the custom base; `decode(encoded_string)` reverses that. `AssetService` uses it to derive the passport `pass_id` (`app.clients.cryptography_provider.encode(f"{location.id}_{device_id}")`).

This client used to be `Cryptography` in `clients/cryptography/`. The package was renamed, so code written against the old name must change both the import path and the registry key, from `app.clients.cryptography` to `app.clients.cryptography_provider`.

> Note: this scheme obfuscates values with a shared alphabet. It is not authenticated encryption, so do not treat encoded values as secret ciphertext.

### Storage (`clients/storage/`)

A file store that uses the strategy pattern; configuration picks the backend.

- **`StorageInterface`** (`interface.py`): the abstract contract.
  - `save` / `delete` / `get` take raw paths. `save_document` / `delete_document` / `get_document` derive the path from `(organization_id, document_for, file_id)`, where `document_for` is a `DocumentFor` enum. The `get*` methods return async generators of byte chunks for streaming.
  - It also provides a concrete static helper, `ensure_safe_filename(filename)`. Every backend should call it before joining a client-supplied name onto a storage path. It raises `BadRequestError` if the name is empty, equals `.` or `..`, or contains `/`, `\` or a NUL byte; otherwise it returns the name unchanged. This blocks path traversal through upload filenames, or through custom-field values used as filenames.
- **`Storage.create(app)`** (`__init__.py`): a factory that reads `STORAGE_TYPE` from config and returns a `DiskStorage` or an `S3Storage`. `setup(app)` registers the result under the name `"Storage"`, so it is reached as `app.clients.storage`.
- **`DiskStorage`** (`disk/__init__.py`): a full implementation over `aiofiles`.
  - Writes under `<project_root>/<BUCKET>/...`.
  - Passes every filename through `ensure_safe_filename` on save, on delete, and on document reads.
  - Avoids overwrites with `add_unique_postfix` (`name(2).ext`, `name(3).ext`, …).
  - Removes empty parent directories on delete, and streams reads in configurable chunk sizes.
- **`S3Storage`** (`s3/__init__.py`): a stub in the open-source core (constructor only). The concrete S3 implementation is part of the proprietary offering.

Configuration (`clients/storage/config.py`): `STORAGE_TYPE` (`"DISK"` | `"S3"`) and `BUCKET`.

### `EmailProvider` (`clients/email_provider/__init__.py`)

A thin wrapper over the **Lettr** SDK. Every email is a **Lettr template** referenced by slug, filled in from a dict of substitution tags. The HTML itself lives in Lettr, not in this repository.

- **Construction** calls `lettr.Lettr(EMAIL_PROVIDER_API_KEY).auth_check()`. This is a network call at startup that fails fast on a bad key, and the failure is then swallowed by `setup_hook` (see above).
- **`send_email(to, template_slug, tags, attachments=None, metadata=None, idempotency_key=None)`** calls `client.emails.send(...)`:
  - The sender comes from `SENDER_EMAIL` and, if set, `SENDER_NAME`.
  - `tags` is sent as the template's `substitution_data`.
  - Any `lettr.LettrError` is logged with its field errors or error code, then re-raised as `EmailProviderError` (HTTP 500, `SERVER_ERROR`).
  - `retryable=True` is set on that error for `lettr.RateLimitError` and `lettr.ServerError` (429 / 5xx). Nothing reads the flag yet: the Celery tasks retry on every exception.
- **`attachments(name, attachment_type, content)`** is a static helper that builds a `lettr.Attachment`. Nothing in the core calls it yet.

Configuration (`clients/email_provider/config.py`): `EMAIL_PROVIDER_API_KEY` (required), `SENDER_EMAIL` (required), and `SENDER_NAME` (optional).

The test suite replaces this client with `tests/fakes/clients/email_provider.py`, which records every call in `sent_emails` and never contacts Lettr. See [Tests](tests.md).

### `CeleryApp` (`clients/celery_app/`)

Requests never send email inline. A service enqueues a Celery task, and a separate worker process sends the mail through `email_provider`.

- **`CeleryApp(app)`** takes Celery's **default app** (`celery.current_app`), sets `celery_app.fast_app = app` so that tasks can reach `self.app.fast_app.clients.*`, and configures it:
  - `config_from_object(Config(), namespace="CELERY")`, so `CELERY_BROKER_URL` becomes `broker_url`.
  - `task_serializer` / `result_serializer` = `pickle`, and `accept_content = ["pickle", "json"]`.
  - `task_track_started`, `result_expires=200`, `result_persistent`, `worker_send_task_events=False`, `worker_prefetch_multiplier=1`, `broker_connection_retry_on_startup`, and timezone `UTC`.
- The Celery instance is available as `app.clients.celery_app.celery`.

Because the worker accepts **pickle**, anyone who can publish to the broker can run code in the worker. Keep the broker private.

Configuration (`clients/celery_app/config.py`):

| Setting | Default | Notes |
| --- | --- | --- |
| `CELERY_BROKER_URL` | `amqp://user:root@localhost:5672` | Matches the RabbitMQ defaults in `development/docker-compose.yml` |
| `RESULT_BACKEND` (env `CELERY_RESULT_BACKEND`) | `rpc://` | **The default is never applied.** With `namespace="CELERY"`, Celery only picks up attributes prefixed `CELERY_`, so it ignores `RESULT_BACKEND`. A result backend exists only if `CELERY_RESULT_BACKEND` is set in the process environment, because Celery's `Settings.result_backend` reads that variable directly. The mail tasks are fire-and-forget, so nothing depends on results today. |

**Tasks** (`clients/celery_app/tasks.py`) are `@shared_task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={"max_retries": 3})`. Each one calls `email_provider.send_email` with `metadata={"correlation_id": <task id>}` and `idempotency_key=<task id>`, so a retried task never sends a second email.

| Task | Tags sent to the template |
| --- | --- |
| `verification_mail` | `first_name`, `user_email`, `code`, `expiry_minutes`, `action_url` (the `/verify?token=…` page) |
| `welcome_mail` | `first_name`, `company_name`, `action_url` (the `/dashboard` page) |
| `forgot_password_mail` | `first_name`, `user_email`, `code`, `expiry_minutes` |

`UserEmailTokenService` enqueues them with `apply_async(kwargs=...)`, passing the template slug looked up from the `email_templates` table. See [Services](services.md).

**Running a worker.** `t2c_backend.main` exposes a lazy `celery` attribute next to the lazy `app`. Reading it builds the full app, with all clients, and returns `app.clients.celery_app.celery`:

```bash
celery -A t2c_backend.main:celery worker
```

The `:celery` suffix matters. With a bare `-A t2c_backend.main`, Celery's `find_app` reads the module's `app` attribute first, and that is the FastAPI instance, not the Celery app. Downstream projects should expose the same kind of `celery` attribute from their own `main` module (see [Extending Tap2Cloud](extending.md)). The repository has no worker entry point or process file of its own.

### `Redis` (`clients/redis/__init__.py`)

`Redis(app)` creates `redis.asyncio.Redis.from_url(app.config.REDIS_URL, decode_responses=True)` and exposes it as `app.clients.redis.client`. `REDIS_URL` is a required field on the core `Config`, not on a client-level config. `UserEmailTokenService` is currently the only consumer: it stores email codes, resend cooldowns, and the daily send and failure counters. The key layout is in [Services](services.md#email-codes-and-rate-limits-redis).

## Dependencies

```mermaid
graph LR
  Clients --> Utils[Utilities]
  Clients --> Config[Config]
  Security --> Clients
  Services --> Clients
  Clients --> Lettr[(Lettr API)]
  Clients --> Broker[(RabbitMQ broker)]
  Clients --> RedisSrv[(Redis)]
```

## Key APIs

```python
# Access clients from the app
token = app.clients.token_backend.encode({"user_id": 1})
payload = app.clients.token_backend.decode(token)

obfuscated = app.clients.cryptography_provider.encode("42")

await app.clients.storage.save_document(org_id, DocumentFor.EuFiles, file_id, upload)
async for chunk in app.clients.storage.get_document(org_id, doc_for, file_id, name, 4096):
    ...

await app.clients.redis.client.get("some:key")

# Mail goes through a task, never through email_provider directly from a request:
verification_mail.apply_async(kwargs={"user_email": ..., "template_slug": ..., ...})
```

## Cross-references

- [Application Bootstrap](application-bootstrap.md): the extension loader, `add_client`, and the lazy `app` / `celery` attributes
- [Security & Permissions](security-and-permissions.md): JWT bearers built on `TokenBackend`
- [Services](services.md): storage consumers (documents, typeplates, audits) and the email/Redis flows in `UserEmailTokenService`
- [Development Setup](development-setup.md): the RabbitMQ and Redis containers
- [Utilities](utilities.md): the `DocumentFor` enum and `EmailProviderError`
