# Tests

## Module Overview

The `t2c_backend/tests` package is an **end-to-end integration test suite** that exercises the REST API through FastAPI's `TestClient` against a real, migrated database. Rather than unit-testing components in isolation, the suite boots the actual `main.app`, applies Alembic migrations, and drives the full request lifecycle (middleware → auth → services → repository → DB) for every `/api/v1` endpoint. Tests are **globally ordered** and **stateful**: they run as one long scripted scenario (register → authenticate → create organization → create asset types → create assets → services → audits → cleanup), sharing data between test files through container fixtures.

## Layout

```
t2c_backend/tests/
├── conftest.py                     # Shared fixtures (Faker factories, clients, containers, Redis cleanup)
│                                   # + module-level setup: fake email client, eager Celery
├── utils/
│   └── misc.py                     # Pagination helper model, get_sent_code()
├── fakes/
│   └── clients/
│       └── email_provider.py       # In-memory stand-in for the Lettr client
└── app/
    └── endpoints/v1/rest/          # One test module per REST resource
        ├── test_health.py
        ├── test_register.py
        ├── test_verification.py
        ├── test_authentication.py
        ├── test_product_pass_type.py
        ├── test_organization.py
        ├── test_location.py
        ├── test_user.py
        ├── test_asset_type_category.py
        ├── test_asset_type.py
        ├── test_asset.py
        ├── test_asset_pass.py
        ├── test_service.py
        ├── test_typeplate.py
        ├── test_audit.py
        └── test_instruction_manual.py
```

The test directory mirrors the production endpoint tree (`app/endpoints/v1/rest`), so each router has a co-located test module. There are 297 test functions across 16 REST modules. `test_verification.py` has 23 of them, and the largest are `test_asset_type_category.py` (60), `test_asset_type.py` (46), and `test_service.py` / `test_audit.py` (30 each).

## Architecture

The suite is built from three collaborating pieces: **fixtures** that produce clients and fake data, **container fixtures** that carry created entities forward, and **ordered test modules** that read and write those containers in sequence.

```mermaid
graph TD
  Conftest[conftest.py<br/>fixtures] --> Client[TestClient<br/>client / authenticated_client / second_user_client]
  Conftest --> Faker[Faker data factories]
  Conftest --> Containers[Container fixtures<br/>session-scoped dicts/lists]
  Conftest --> Fakes[Fake email client<br/>+ eager Celery]
  Conftest --> RedisFx[redis_client / clear_email_code_keys]
  Fakes --> App
  Migration[database_migration<br/>alembic upgrade head] --> Client
  Client --> Tests[Ordered test modules]
  Faker --> Tests
  Containers --> Tests
  Tests --> App[main.app<br/>real FastAPI + DB]
  Tests -.->|write created ids| Containers
```

## How It Works

### Real app, real database

`conftest.py` builds the production application itself. Before building it, at import time, it swaps in two test doubles:

```python
import t2c_backend.main as t2c_main

# Clients are created when `app` is first accessed, so the fake email client has to replace
# the real one in initial_clients before that. The real Lettr client is then never created.
t2c_main.initial_clients[t2c_main.initial_clients.index("t2c_backend.clients.email_provider")] = (
    "t2c_backend.tests.fakes.clients.email_provider"
)
app = t2c_main.app

# Run celery tasks inline instead of sending them to the broker, so the mail tasks
# call the fake email client and no broker or worker is needed.
app.clients.celery_app.celery.conf.update(task_always_eager=True, task_eager_propagates=True)


@pytest.fixture(scope="session")
def database_migration() -> None:
    alembic.config.main(argv=["--raiseerr", "upgrade", "head"])


@pytest.fixture(scope="session")
def client(database_migration) -> Generator:
    with TestClient(app) as c:
        yield c
```

Every client fixture depends on `database_migration`, so the schema and the seeded static data, including the `email_templates` rows for the current `ENVIRONMENT`, are created once per session before any request.

The startup clients are loaded when `t2c_main.app` is first read, through `CustomFastAPI.create()` → `setup_hook()`. Token backend, cryptography, storage, Celery and Redis are the real ones. Email is the fake, and Celery runs tasks eagerly. The `TestClient` lifespan only builds the database engine.

What the suite needs at runtime:

- **PostgreSQL** reachable through the app's `Config`.
- **Redis** at `REDIS_URL`. The verification flows store codes there, and the autouse `clear_email_code_keys` fixture talks to it after **every** test.
- **No RabbitMQ, no Celery worker and no Lettr account.** No real email is ever sent.
- The email settings must still be present (e.g. `USER_EMAIL_CODE_*`), because the core `Config` requires them. Registration also needs a `verify_email` template row, which exists only if the database was migrated with `ENVIRONMENT=development` or `production` (see [Database Migrations](database-migrations.md)).

### Four client fixtures

| Fixture | Scope | Purpose |
| --- | --- | --- |
| `client` | session | Unauthenticated client — used for health checks, register/login flows, and negative auth tests (expecting `401`/`422`). |
| `authenticated_client` | session | Logs in with `user_data["credentials"]` and pre-sets the `Authorization: Bearer <token>` header for every request. |
| `second_user_client` | function | Borrows `authenticated_client`, swaps its header for a token obtained by logging in as `second_user_data`, and always restores the original header afterwards — including when the login fails. |
| `public_client` | function | Borrows `authenticated_client` and **removes** its header for the duration of one test, so public routes are exercised with no token at all. Restores it afterwards. |

`client` and `authenticated_client` are **session-scoped**, so the same client (and its auth header)
persists across all test modules.

`second_user_client` is **function-scoped** and wraps the session client rather than creating a new one:

```python
@pytest.fixture(scope="function")
def second_user_client(authenticated_client, second_user_data) -> Generator:
    """Return the session client authenticated as the second user."""
    authorization = authenticated_client.headers["Authorization"]
    try:
        response = authenticated_client.post(
            "/api/v1/login",
            json=second_user_data["credentials"],
        )
        assert response.status_code == 200
        token = response.json()["access_token"]
        authenticated_client.headers["Authorization"] = f"Bearer {token}"
        yield authenticated_client
    finally:
        authenticated_client.headers["Authorization"] = authorization
```

Three details make this safe inside the shared, ordered suite:

- The first user's header is **read, not removed**, before the login runs. Because `authenticated_client`
  is session-scoped, a fixture that popped the header first and only restored it after a successful
  `yield` would strand the shared client: a failed second-user login raises during setup, pytest never
  runs the teardown, and every later test keeps using a client that has lost the first user's token.
  Reading the value instead means the header is only ever overwritten once a token is in hand, so the
  failure path leaves the client untouched.
- The restore lives in a `finally`, so the swap is undone on every exit path — test failure, or the
  generator being closed during teardown — and the fixture stays correct if a fallible step is ever
  added after the header is swapped.
- `POST /api/v1/login` reads credentials from the request body and never inspects the `Authorization`
  header, so the header does not need to be removed for the login itself — it is swapped purely so that
  requests made *through the fixture* act as the second user.

Multi-tenant tests therefore just declare the fixture and post normally — no manual login call and no
per-request `headers={"Authorization": ...}` override:

```python
@pytest.mark.order(after="test_create_organization_with_location")
def test_create_organization_with_location_for_second_user(
    second_user_client: TestClient,
    ...
):
    response = second_user_client.post("/api/v1/organization", data={...})
```

It is used by the `*_for_second_user` tests in `test_organization.py`,
`test_asset_type_category.py`, `test_asset_type.py`, and `test_asset.py`.

`public_client` follows the same borrow-and-restore shape, but removes the header instead of swapping it:

```python
@pytest.fixture(scope="function")
def public_client(authenticated_client) -> Generator:
    """Return a client without an Authorization header, for routes that need no token."""
    authorization = authenticated_client.headers["Authorization"]
    try:
        del authenticated_client.headers["Authorization"]
        yield authenticated_client
    finally:
        authenticated_client.headers["Authorization"] = authorization
```

It exists because the obvious alternative — standing up a second `TestClient` — does not work here. Entering
a `TestClient` runs the app lifespan, which rebuilds `app.database_engine` on the entering client's event
loop, so only the client that entered **last** can still reach the database. Borrowing the session client
and dropping its header for one test sidesteps that entirely.

The ordering follows the same rule as `second_user_client`: the header is **read before the `try`**, where
nothing has been mutated yet, and the only mutation happens inside the `try` so the `finally` restore is
guaranteed to run. Registering the finalizer this way is what keeps a failure from stranding the shared
session client without its token.

Note the distinction from `client`, which is also unauthenticated: `client` is a separate session-scoped
client that never logged in, so it is the right fixture for `401` negative tests. `public_client` is the
*authenticated* session client with its token temporarily removed, which is what lets a test reach a public
route while the surrounding ordered scenario keeps its logged-in state. The public document tests in
`test_asset_pass.py` use it.

### Fake data with Faker

`conftest.py` centralizes payload generation with a session-scoped `Faker(locale="fr_FR")` instance. Data fixtures fall into two shapes:

- **`session`-scoped fixtures** (e.g. `user_data`, `asset`, `asset_type`, `audit`) — produced once and reused, so the same identity/entity is referenced consistently across the ordered scenario.
- **`function`-scoped fixtures** (e.g. `location`, `organization`, `asset_type_category`, `update_asset`) — regenerated per test, used where each test needs fresh input or a distinct update payload.

Where randomness would make a payload flaky against server-side validation, the fixtures pin it down:

- Asset type category field fixtures use `fieldOrder: fake.random_int(min=1)` (always a positive order) and, for the fields the tests rely on, `fieldIsRequired: True` rather than a random boolean. `fieldGroupId` is drawn from `1–7`, matching the seven field groups left by migration `pkg_0009`.
- `user_data_factory` generates 16-character passwords, above the 14-character minimum, and sets `basics.language` to `"en"`, which `POST /register` requires.
- Timestamps are generated timezone-aware — `fake.date_time(tzinfo=UTC)` for `manufacturingDate` in `asset` / `update_asset` — so the epoch value does not shift with the host's local timezone.
- `asset_service` draws its service date from `fake.date_time_between(start_date="+1d", end_date="+365d", tzinfo=UTC)`, so it is always a future date between one day and one year ahead.

A `user_data_factory` builds nested credential/basics dicts, and `user_data` / `second_user_data` use it to model two independent users (the suite verifies multi-tenant isolation by creating parallel data for a second user). `second_user_data` is consumed directly by `test_register.py` and, for every authenticated call, through the `second_user_client` fixture described above.

### Container fixtures — the data pipeline

The defining pattern of this suite is the **container fixture**: an empty session-scoped `dict` or `list` that tests mutate to pass created entities downstream.

```python
@pytest.fixture(scope="session")
def container():
    return {}

# In test_organization.py — write:
container["organization_id"] = response.json()["id"]

# Later in test_asset.py — read:
"location": container["location"],
```

Because these are session-scoped, a value written by an early test is visible to every later test. Containers include `container`, `product_pass_type_container`, `asset_type_container`, `asset_container`, `asset_type_category_mapping_container`, `typeplate_container`, `service_container`, `audit_container`, `organization_container`, `asset_pass_document_container`, and others. This is what lets, for example, `test_asset.py` create an asset that references an organization created back in `test_organization.py` and an asset type created in `test_asset_type.py`.

`asset_pass_document_container` is the widest-reaching of these, and shows how far a container can span. It is keyed by `DocumentFor` and accumulates one known-good document per source as the scenario walks through the modules that create them — the instruction manual and field document in `test_asset_type.py`, the EU file in `test_typeplate.py`, the task document in `test_audit.py` — recording each document's name and raw bytes at upload time. `test_asset.py::test_create_asset` then pins the new asset to that same asset type — selecting it by the recorded `asset_type_name` rather than at random, so the passport is guaranteed to carry the documents under test. `test_asset_pass.py` closes the loop: `test_list_asset_pass` captures the resulting `passId`, and the public document tests replay each entry against `GET /asset-pass/{passId}/document/{documentFor}/{documentId}`, asserting the streamed bytes match what was uploaded. That is why those upload tests carry small additions in this suite: they are feeding the passport assertions downstream.

This is also why `test_asset_pass.py` runs **last**, after `test_health.py::test_health`, rather than next to `test_asset.py`: its container is not fully populated until the audit module has created its task document, so the passport assertions have to follow every module that contributes a document.

### Global ordering with pytest-order

Because tests depend on entities created by earlier tests, execution order is fixed with the
**`pytest-order`** plugin. Ordering is expressed **relatively**, not as a global numeric sequence:
essentially every mark in the suite is `@pytest.mark.order(after=...)`, naming the test it must follow.
Within a module the target is a bare test name; across modules it is qualified with the file:

```python
# test_register.py — chains within the module
@pytest.mark.order(after="test_register")
def test_register_without_firstname_lastname(...): ...

# test_verification.py — chains onto the end of test_register.py
@pytest.mark.order(after="test_register.py::test_register_without_firstname_lastname")
def test_login_before_email_verification(...): ...

# test_authentication.py — chains onto the last verification test
@pytest.mark.order(
    after="test_verification.py::test_generate_forgot_password_code_daily_mail_limit"
)
def test_authentication(...): ...

# test_product_pass_type.py — continues the cross-file chain
@pytest.mark.order(after="test_authentication.py::test_authentication_without_password")
def test_product_pass_type(...): ...
```

This forms one long dependency chain, so the container pipeline above always has its data ready:

register → email verification / forgot password → authenticate → product pass types → organization → asset type category → asset type → asset → service/audit → health → asset pass

Verification has to come before authentication, because login now rejects unverified emails.
`test_register.py::test_register` verifies the **first** user straight away, reading the code from the fake email client. The **second** user stays unverified until `test_verification.py::test_verify_email_code`, and `test_login_before_email_verification` relies on that to assert the 403. `test_reset_password` resets the second user's password *to the same value*, so `second_user_client` can still log in later. Relative marks are more robust than fixed numbers: inserting a
test in the middle does not require renumbering everything after it.

The chain is also what lets a module be split without disturbing the run: `test_asset_pass.py` was carved
out of `test_asset.py` to mirror the `asset_pass.py` router, and because its own marks are internal bare
names anchored to a single cross-file mark (`after="test_health.py::test_health"`), the eleven tests moved
as one block and kept their position at the tail of the suite.

Numeric marks (`@pytest.mark.order(3)`) are supported by the plugin but are **not** used here — the only
one in the tree is commented out (`# @pytest.mark.order(104)` at `test_asset_type.py:1315`). Tests with no mark at all (mostly negative
cases like "without password" or "unauthenticated client") are order-independent.

### Faking external clients

Third-party integrations are replaced with **client fakes**: modules with the same `setup(app)` contract,
substituted into `t2c_main.initial_clients` before the app is built (see above).

- **`fakes/clients/email_provider.py`** defines an `EmailProvider` with the real client's `send_email(...)`
  signature. It appends every call (`to`, `template_slug`, `tags`, `attachments`, `metadata`,
  `idempotency_key`) to `sent_emails` and returns it, without any network access. Because Celery runs
  eagerly, a request that queues a mail task has written to `sent_emails` by the time the response comes
  back. Tests assert on it directly, for example the welcome mail check in
  `test_create_organization_with_location`.
- **Redis is real, not faked.** The session-scoped `redis_client` fixture is a *sync* `redis.Redis` on the
  app's `REDIS_URL`. The **autouse** `clear_email_code_keys` fixture deletes, after every test, the
  code, `:sent`, `:failures` and cooldown keys for both test users and both flows. It builds those names
  from the key templates exported by `services.user_email_token`. Tests that need to skip the resend
  cooldown, such as the daily-mail-limit test, delete the cooldown key through `redis_client`.

`pytest-mock` is declared as a dependency, but `mocker` is not used anywhere in the tests today.

### Helpers

`tests/utils/misc.py` provides:

- `Pagination`, a small Pydantic model (`page`, `pagesize`) used by the `create_pagination` fixture to exercise paginated list endpoints.
- `get_sent_code(client, email)`, which returns the `code` tag of the most recent mail sent to `email`, read from `client.app.clients.email_provider.sent_emails`. If there is none, it raises `AssertionError`. This is how tests get through verification and forgot-password flows without a mailbox.

### Email verification coverage (`test_verification.py`)

The module drives both flows end to end against real Redis, using the second user:

- **Login before verification** returns 403 `EMAIL_NOT_VERIFIED`.
- **Token validation**: a valid token gives 200, and an unknown one gives 410.
- **Code generation** by email and by token:
  - 429 during the resend cooldown.
  - 404 for an unregistered email.
  - 422 with neither email nor token.
  - 409 once the user is verified.
- **Code verification**: 400 for a wrong code, 410 for an unknown token, 200 on success, and 409 when the same code or token is reused.
- **Forgot password**:
  - Code generation, cooldown 429, and 404 for an unknown email.
  - Wrong code 400, then a valid code returns a `resetToken`.
  - Exceeding `USER_EMAIL_CODE_MAX_ATTEMPTS` gives 429.
  - Reset gives 200, a second use of the same token gives 400, a short password gives 422, and a login with the new password succeeds.
- **Daily limits**: `USER_EMAIL_CODE_MAX_DAILY_FAILURES` wrong codes block the address. Further verifies *and* new code requests then return 429. `USER_EMAIL_CODE_MAX_DAILY_MAILS` sends exhaust the daily quota.

## Assertion Style

Tests assert on HTTP semantics rather than internal state:

- **Success:** `assert response.status_code == 200` (or `201` for creates).
- **Validation errors:** `assert response.status_code == 422` for malformed/missing-field payloads.
- **Auth:** `assert response.status_code == 401` when calling protected routes with the unauthenticated `client`.
- **Response shape:** subset checks like `assert {"refresh_token", "access_token"} <= response.json().keys()`, or `assert "token" in response.json()` for registration.
- **Error codes and messages:** for domain errors the tests also check the body, e.g. `response.json()["errorCode"] == "EMAIL_NOT_VERIFIED"` or the exact 429 `msg`.

## Configuration

Test discovery and paths are configured in `pyproject.toml`:

```toml
[tool.pytest.ini_options]
pythonpath = [".", "t2c_backend"]
testpaths = ["t2c_backend/tests"]

[dependency-groups]
test = [
    "faker>=40.63.0",
    "pillow>=13.0.0",
    "pytest>=9.2.0",
    "pytest-mock>=3.17.0",
    "pytest-order>=1.5.0",
]
```

The tests import production code by its full package path (`import t2c_backend.main`, `from t2c_backend.utils.enums import ...`). The older short-name imports (`from main import app`, `from utils.enums import ...`) are gone, although `pythonpath` still lists `t2c_backend`. `pillow` supports image-upload tests (e.g. `fake.image()` for organization logos).

## Running the Tests

```bash
# Install the test dependency group, then:
pytest                      # runs the full ordered suite against a migrated DB
pytest t2c_backend/tests/app/endpoints/v1/rest/test_health.py   # a single module
```

> **Note:** Because of the shared-container/global-order design, running an isolated subset of ordered tests may fail on missing prerequisite data — the suite is intended to run as a whole. A test database reachable by the app's `Config` must be available for the `alembic upgrade head` migration step, and so must a Redis server at `REDIS_URL` (`docker compose -f development/docker-compose.yml up -d` starts both).

## What the suite covers about authorization

The suite exercises the **happy path** of the permission system and the **unauthenticated** path, but
not the *insufficient-permission* path:

- `authenticated_client` registers a user and creates an organization, which seeds the `member`/`admin`/
  `owner` roles with the full permission bitmask. That user therefore satisfies every route's flag, so
  the `permissions={...}` requirements are covered only in the "granted" direction.
- Nearly every module has a `*_with_unauthenticated_client` counterpart asserting **401** for a request
  with no token.
- No test asserts **403 `Insufficient permissions.`** — there is no fixture for a user with a narrow
  role, so a typo'd or missing flag on a route would not fail the suite. Keep this in mind when adding
  guarded endpoints (see [Extending Tap2Cloud](extending.md)).
- `test_create_organization_role` posts an `organization_role` fixture whose `permissions` is a list of
  arbitrary Faker strings and asserts only `200` — consistent with `RoleService` discarding that list.

**Tenant isolation is covered separately from permissions.** Where the flag checks are only exercised in
the "granted" direction, the *location-based ownership* layer does get negative coverage, using the two
parallel users the fixtures build:

- `test_asset.py` asserts the boundary in both directions — `test_get_second_user_asset_by_id_with_first_authenticated_client`
  and `test_get_first_user_asset_by_id_with_second_user_client` each fetch an asset belonging to the other
  user by id and assert **404**, pinning the `location.organization_id` check in
  `AssetService.get_asset_by_organization_id`
  (see [Services](services.md)).
- `test_organization.py::test_update_organization_duplicate_name_for_second_user` renames the second
  user's organization to the first user's name and asserts **409**, covering the duplicate-name guard.
  Note this test logs in inline and passes an explicit `Authorization` header rather than using the
  `second_user_client` fixture, because it needs the first user's name read *before* the swap.

## Dependencies

```mermaid
graph LR
  Tests[Tests] --> Bootstrap[Application Bootstrap<br/>main.app]
  Tests --> Endpoints[API Endpoints]
  Tests --> Migrations[Database Migrations<br/>alembic upgrade head]
  Tests --> Utils[Utilities<br/>enums, misc]
```

The suite touches nearly every module transitively — booting `main.app` pulls in [Application Bootstrap](application-bootstrap.md), and each request flows through [API Endpoints](api-endpoints.md), [Services](services.md), [Core Infrastructure](core-infrastructure.md), and [Data Models](data-models.md). The migration fixture depends on [Database Migrations](database-migrations.md), and fixtures import enums/helpers from [Utilities](utilities.md).

## Cross-references

- [API Endpoints](api-endpoints.md) — the routers each test module targets
- [Application Bootstrap](application-bootstrap.md) — how `main.app` is assembled and its lifespan runs under `TestClient`
- [Database Migrations](database-migrations.md) — the `alembic upgrade head` invoked by the `database_migration` fixture
- [Security & Permissions](security-and-permissions.md) — the JWT flow behind `authenticated_client`
- [Permissions Reference](permissions-reference.md) — the flags the seeded roles grant
- [Overview](overview.md) — repository-wide architecture
