# Services

## Module Overview

The `services` package is the business-logic layer between routers and the data layer. Each domain service wraps one primary model in a `BaseRepository`, is constructed per-request with the request-scoped DB session, and is resolved through the session-based `DictContainer` (`app.services.<name>_service`). Services reach peers and external clients through the app (`self.app.services.*`, `self.app.clients.*`).

## Architecture Diagram

```mermaid
graph TD
  GS[get_services] --> Reg[__services__ registry]
  Reg --> Setup[setup app, session]
  Setup --> Add[app.add_service → DictContainer]
  Svc[XService] --> Repo[BaseRepository]
  Repo --> Session[request-scoped AsyncSession]
  Svc --> Peers[self.app.services.*]
  Svc --> Clients[self.app.clients.*]
  Repo --> Lock[lock_values advisory locks]
```

## Conventions

Every domain service follows an identical shape:

```python
class XService:
    _model = SomeModel

    def __init__(self, app, session):
        self.app = app
        self.repository = BaseRepository(app, session, self._model)
```

- **Registration** — each module exposes `setup(app, session, ...)` that calls `app.add_service(XService(app, session), session.info["session_id"])`. The registry key is `underscore(ClassName)` (e.g. `AssetService → asset_service`).
- **Resolution** — `services/__init__.py` builds the `__services__` list of `(class, setup)` pairs and exposes `get_services()`, which wires every service onto the request's session and returns `app.services`. There is **no shared base class** — the pattern is duck-typed convention.
- **Peer calls** — services reuse each other's `.repository` directly (e.g. `OrganizationService` uses `user_service.repository`, `role_service.repository`), sharing the same session-scoped instances.
- **Pagination** — list methods use `fastapi_pagination.ext.sqlalchemy.apaginate` with `CustomParams`/`CustomPage` and a `transformer` mapping ORM rows to `schemas.v1` responses.

## Component Descriptions

### Auth & identity

- **`Authentication`**: the only session-less service (no repository).
  - `generate_encoded_password()`: random salt + PBKDF2-HMAC-SHA256, 100k iterations.
  - `verify_hash()`.
  - Two frontend link builders that take the caller's `frontend_url`, as resolved by `get_frontend_url()`, instead of reading `FRONTEND_URL` themselves:
    - `create_link_for_user_email_verification(token, frontend_url)` returns `<frontend>/verify/?token=<token>`.
    - `create_link_for_dashboard(frontend_url)` returns `<frontend>/dashboard`.
  - The old forgot-password link builder is gone, because the reset flow now uses a code rather than a link.
- **`UserService`** (`User`):
  - `get_user_org_location_and_roles()` is **auth-critical**. It outer-joins `User → Location → Organization` and `User → roles`, and returns the org/location ids plus each role's `permissions` bitmask. The bearer merges this into the token on every request.
  - Also `change_password`, `get_user_profile`, `delete_user`, and `organization_user_handler`, a paginated, filterable org-user listing with status counts that aggregates roles and permissions through `jsonb_build_object`.
  - **`login(email, password)`** raises `UnAuthenticatedError` (401) on a bad email or password. Once the password is correct, it raises **`EmailNotVerifiedError` (403 `EMAIL_NOT_VERIFIED`)** if `is_email_verified` is false. The frontend uses that code to send the user to the verification page, via `POST /email-verification/code/generate` with their email.
  - **`register_user(email, password, first_name, last_name, frontend_url, language=Language.en)`** stores the user with no roles and their `language`, then calls `user_email_token_service.send_verification_code(user, frontend_url)`. A registration therefore always sends a verification code.
  - `update_user_profile(user_id, picture, first_name, last_name, language)` updates the language along with the name and avatar.
  - `mark_email_verified(user)` sets `is_active` and `is_email_verified` to `True`.
  - `reset_password(user_id, password)` re-salts and re-hashes the password. Both are called only by `UserEmailTokenService`.
  - `delete_user(user_id, organization_id, cascade_org)` first verifies the target belongs to the caller's organization *through its location* — the lookup joins `User.location` and filters `Location.organization_id == organization_id`, so a user from another org is simply not found (`NotFoundError`). If **other users remain** in the org it simply deletes the user. If it is the **last** user, it either deletes the whole organization (`cascade_org=True`) or raises `BadRequestError("Unable to delete this user")`. The org-deleting branch is why the endpoints demand `organization_delete` on top of their own permission flag — see [Security & Permissions](security-and-permissions.md).
- **`UserEmailTokenService`** (`UserEmailToken`, plus an `EmailTemplate` repository): owns email verification, forgot-password, and the welcome mail. It combines three stores:
  - DB **tokens** (`UserEmailToken`) that identify a `/verify` page or a reset request.
  - Short-lived 6-digit **codes** in Redis that prove the user has access to the mailbox.
  - **Templates** in `email_templates` that pick the Lettr template for the user's language.

  Mail is never sent inline. The service enqueues a Celery task (`verification_mail`, `welcome_mail` or `forgot_password_mail`), and a worker sends it through `email_provider` (see [Clients](clients.md#celeryapp-clientscelery_app)). The flows are described in [Email verification and password reset](#email-verification-and-password-reset) below.
- **`RoleService`** (`Role`) — `get_roles_by_organisation_id()` and `create_role_by_organisation_id()`. Note the latter persists **only** `name` and `organization_id`: the `permissions: list[str]` field on the `RoleCreate` payload is accepted by the API and then dropped, so an API-created role starts with the column default `0` and grants nothing. See [Permissions Reference](permissions-reference.md).

### Tenancy

- **`OrganizationService`** (`Organization`): `create_organization_with_location(..., frontend_url)` bootstraps an organization, then queues the **welcome mail** with `user_email_token_service.send_welcome_mail(user, organization, frontend_url)`.
  - The bootstrap creates the organization's default roles: `Role.organization_roles()`, i.e. `member`/`admin`/`owner`, each seeded with the **full permission bitmask** `ALL_PERMISSIONS` from `core.permissions`.
  - It also creates the first location and assigns the user `owner`.
  - The welcome mail's `action_url` is `<frontend>/dashboard`, and its `company_name` tag is the organization name.
  - The service also provides update, get (with computed counts) and delete. `ALL_PERMISSIONS` is derived from `Permissions.VALID_FLAGS` at import time, so a newly declared flag is granted to new organizations without touching this service — see [Permissions Reference](permissions-reference.md#default-role-grant).
  - **Duplicate-name guard.** Organization names are unique per `product_pass_type_id`, and that rule is enforced entirely in application code — there is no unique index backing it. Both `create_organization_with_location()` and `update_organization()` therefore run the same three-step sequence: normalize the submitted name with `normalize_name()`, take a `lock_values()` advisory lock on `(lower(name), product_pass_type_id)`, then run the `exists()` check with `name__ilike=escape_like(name)` before writing. The lock is what makes the check-then-insert atomic; without it two concurrent requests both read "not taken" and both commit. The update path adds `id__ne=organization.id` so an organization does not collide with itself. See [Core Infrastructure](core-infrastructure.md#concurrency-guards) for the locking mechanics and [Utilities](utilities.md) for the normalization pair.
- **`LocationService`** (`Location`) — create/update/list locations and user-location lookups.
- **`ProductPassTypeService`** (`ProductPassType`) — read-only product pass type listing.

### Asset definition

- **`AssetTypeCategoryService`** (`AssetTypeCategory`) — manages the reusable category templates (dynamic form definitions with grouped fields and options); create/update/get/list with duplicate-order guards; maps `IntegrityError → AlreadyExistsError`. Every method takes a `location_id` and puts it **in the query** (`get_one_or_none(id=..., location_id=location_id)`), so a row from another location comes back as `NotFoundError` — categories are shared by all users at a location.
  - **`update_asset_type_category()` is a full replacement of the field list**, backing `PUT /asset-type-category/{id}`. It rejects a name already used by another category at the same location (`AlreadyExistsError`), then reconciles fields: existing fields missing from the payload are **removed**, fields with `id=None` are **created** (with their options), and matched fields are updated in place — except `field_type`, which may not change (`BadRequestError("Field type cannot be changed")`). Options are reconciled the same way per field (drop / update / append). Because `option_id` is unique per field, options whose `option_id` is being changed are first saved under a temporary `__parked__{id}` value so that swaps between options don't collide mid-flush. Field orders are written negated during the update and flipped back with `abs()` at the end, with the duplicate-order check run on the normalized value. The result is re-fetched with `user → location` eager-loaded for the response.
- **`AssetTypeService`** (`AssetType`) — the most document-heavy service: builds asset types from a category template, manages custom fields, typeplates, EU files, instruction manuals, and per-field media through `app.clients.storage.save_document` keyed by `DocumentFor`. Provides streaming document downloads. Like categories, asset types are scoped by `location_id` in the lookup query; `user_id` is recorded as created-by only. The list search matches `name` or `manufacturer`; the instruction-manual list search matches the asset type name or any of its document names.
  - **Unique name per category.** `ensure_name_is_free(name, asset_type_category_id, asset_type_id=None)` runs on create and update: it folds the name with `normalized_asset_type_name()` (lower-case, trimmed, whitespace runs collapsed — evaluated in Postgres), takes a `lock_values()` lock on `(asset_type_category_id, folded name)`, and raises `AlreadyExistsError("Asset type name already exists in this category")` on a match (excluding itself on update). Unlike the organization guard, this one is also backed by a unique functional index on `asset_types` (migration `pkg_0006`).
  - **Duplicate-document validation.** `unique_document_names(documents, field)` raises `BadRequestError("Documents uploaded more than once: a.pdf, b.pdf", errors=[{"field": field, "documents": [...]}])` when one request carries the same filename more than once. The names are sorted, and `field` names the form field.
    - It runs on `instruction_manuals` at create, on `documents` in `save_asset_type_document()`, and in `AuditService.create_audit_task()`.
    - `save_asset_type_document()` also rejects filenames that already exist on that asset type, since documents are stored by name: `AlreadyExistsError("Document 'x' already exists for this asset type")`, or the plural "Documents 'x', 'y' already exist …". This error carries `errors=[{"field": "documents", "documents": [...]}]` too.
    - The structured `errors` list lets the frontend mark the offending files.
  - **Storage ordering.** On create and when adding instruction manuals, storage writes are collected and run with `asyncio.gather` after the DB rows are built. Destructive storage calls run **after** the DB change: `delete_asset_type()` deletes the row first and then removes instruction manuals, EU files and per-field media — the last only for fields whose category field type is `image` or `file`; replacing a custom-field document deletes the old file only after the new value is saved.
- **`TypeplateService`** (`Typeplate`) — manages product typeplates (EU declaration files, test results, image mappings); list/get/update/delete with storage-backed documents. The list searches `eu_id` too and can filter on epoch `created_at` bounds and on `typeplate_images_id` (typeplates mapped to any of the given images). Ownership is checked in the query — typeplates by joining `AssetType.location_id`, typeplate documents by joining `Location.organization_id`.

### Asset operations

- **`AssetService`** (`Asset`) — CRUD and listing; generates the passport `pass_id` via `app.clients.cryptography_provider.encode(f"{location.id}_{device_id}")`; deep eager-loaded `list_asset_pass` / `get_asset_pass_by_pass_id` for public passport views (collections are loaded with `selectinload` rather than `joinedload`, to avoid row multiplication).
  - **`create_asset()` enforces a unique device id per location.** The `device_id` is normalized with `normalize_name()` (empty → `BadRequestError("Device ID is required")`), then a `lock_values(device_id, location_id)` lock guards the `exists()` check, raising `AlreadyExistsError("Device ID already exists")`. Since the `pass_id` is derived from `location.id` + `device_id`, this also keeps passport ids unique. `manufacturing_date` is converted with `datetime_from_epoch()`.
  - `list_assets()` searches `device_id` in addition to its other fields and filters on `manufacturing_date` when both epoch bounds are given.
  - `get_asset_by_organization_id()` (the method behind `GET /api/v1/asset/{id}`) reaches the organization **through the asset's location** rather than filtering on a column of `Asset` itself: it joins `Asset.location` and filters `Location.organization_id == organization_id` in the query, so a row from another organization is simply not found (`NotFoundError`). This matches how `UserService.delete_user` and the dashboard counts resolve tenancy, and keeps cross-organization reads returning `404` rather than leaking existence. The tenant boundary is covered by the cross-user asset tests in [Tests](tests.md).
  - **`get_asset_pass_document()`** backs the public document route. It loads the asset by `pass_id` in a single `get_one_or_none` whose `options` eager-load every relationship the lookup can walk — `location`, `asset_type.documents`, `asset_type.typeplate.documents`, `asset_type.fields.asset_type_category_field`, and `audit.audit_tasks.documents`. That eager-loading is load-bearing, not an optimization: touching an unloaded relationship after the await would raise `MissingGreenlet` under the async session. It then delegates to `_resolve_asset_pass_document()` and returns a `StreamingResponse` over `app.clients.storage.get_document`, using the resolved content type (falling back to `application/octet-stream`) and a `Content-Disposition` of `attachment` or `inline` per the `as_attachment` flag. The organization is reached the same indirect way as elsewhere — `asset.location.organization_id`.
  - **`_resolve_asset_pass_document()`** is the static branch table mapping a `DocumentFor` to a `(file_id, file_name, content_type)` triple, searching **only the resolved asset's own relations**. This is what bounds the public route: an id from another asset simply isn't in the scanned collections, so it falls through to `NotFoundError`.

    | `DocumentFor` | Searched in | Storage `file_id` |
    | --- | --- | --- |
    | `InstructionManualDocuments` | `asset.asset_type.documents` | `document.id` |
    | `EuFiles` | `asset.asset_type.typeplate.documents` (typeplate may be absent) | `document.id` |
    | `AuditTaskDocuments` | `asset.audit[*].audit_tasks[*].documents` | **`audit_task.id`** |
    | `AssetTypeFieldSpecificDocuments` | `asset.asset_type.fields` | `field.id` |

    Two branches are deliberately irregular. Audit-task documents are stored under the **task** id rather than the document id, matching how `AuditService.create_audit_task` wrote them. Field documents have no stored content type, so it is guessed from the file name with `mimetypes.guess_type`, and the branch only matches fields whose category field type is `InputType.file` or `InputType.image` — anything else breaks out to the `NotFoundError`.
- **`ServiceService`** (`Service`) — maintenance/service records; validates asset ownership by location (joining `Service.asset` with `Asset.location_id` in the lookup) and blocks editing expired services (`aware_utcnow()`). On update a `null` `expire_date` leaves the current one unchanged; a new one earlier than `service_date` is a `BadRequestError`. The list combines the `service_date`/`expire_date` ranges and `service_type` into one `Asset.services.any(and_(...))` — a **single** service must satisfy all of them — and the same filters restrict which services are eager-loaded. A free-text search also matches `service_name`; unless the asset itself matched, only name-matching services are loaded.
- **`AuditService`** (`Audit`) — inspection audits, tasks, and documents, plus the PDF report.
  - **`create_audit_task()`** validates before writing anything: the five text fields (`task_name`, `performed_by_org`, `role_of_org`, `first_name`, `last_name`) are normalized with `normalize_name()` and must be non-empty (`BadRequestError("<label> is required.")`), and the uploaded `documents` may not repeat a filename. This check calls `asset_type_service.unique_document_names(documents, "documents")`, so the 400 carries the same `errors` payload as asset-type uploads. Any file type is accepted. Documents are stored under the **task** id (`DocumentFor.AuditTaskDocuments`).
  - **`create_audit()`** requires the asset to exist and at least one task. Each referenced task must exist and every document it lists must match a stored `AuditTaskDocument` by `id`, task, `name` and `content_type` — otherwise `BadRequestError`. Matching tasks are then attached to the new audit; dates come in as epoch seconds.
  - **`get_audit_list()`** lists **assets** with their audits. Date ranges, `task_type` and `task_status` are combined with `any(and_(...))`, so a single audit (and a single task within it) must match all filters, and the same conditions restrict which audits/tasks are eager-loaded. A search on `q` matches serial number, asset-type name, or task name; unless the asset itself matched, only audits and tasks whose task name matched are loaded.
  - **Deletes** take the caller's `organization_id` and remove the task documents from storage after the DB delete; `delete_audit` is location-scoped through `Audit.asset`.
  - **`public_document_download(document_id)`** backs the public route: loads the document with `audit_task → audit → asset → location` and streams it as an attachment (`filename*=UTF-8''…`), returning 404 for an unknown id or a task not attached to an audit.
  - **`get_audit_report(asset_id, audit_id, language, timezone=UTC)`** renders a **localized portrait-A4 PDF** with ReportLab + Babel + i18n `_()`: summary cards (inspection date, valid-until, task counts by status), an asset-details block, and a task table with colored status pills and per-document links built by `_document_link()` to the public download route. Dates are converted to the requester's `timezone` before formatting, and a custom canvas draws the header and a "Page N of M" footer on every page.
    - **Long asset type names.** The header subtitle is `<asset type name> · <inspection date>`, with whitespace runs in the name collapsed. `_subtitle_lines()` wraps it to at most **two** lines (`SUBTITLE_MAX_LINES`). The date always stays at the end of the last line, and `_shorten()` binary-searches the longest prefix that fits with a trailing `…`. The header band and the top margin grow by `SUBTITLE_LEADING` for each extra line.
    - **Page breaks inside rows.** The asset-details table and the task and document tables pass `splitInRow`, so a tall row can split across pages instead of overflowing. The asset-details cells are top-aligned.
    - **Filename.** The PDF is served as `audit-report-<audit_id>.pdf`. It used to be named after the localized inspection date.

### Aggregation

- **`DashboardService`** — atypical (`_model = None`, uses `self.session` directly): `get_dashboard_statistics()` returns a 6-tuple of counts — assets, asset types, typeplates, instruction manuals, services, and inspection tasks. Every count reaches the organization through `Location` rather than through the creating user: asset types and typeplates join `AssetType.location_id`, and audit tasks join `Audit → Asset → Location`. The former cross-organization "shop" count (same-product-pass-type assets in other orgs) has been removed along with its response field.

## Email verification and password reset

`UserEmailTokenService` (`services/user_email_token/__init__.py`) implements both flows. Neither one logs the user in. A verified email unlocks `POST /login`, and a verified forgot-password code yields a one-time reset token.

### Sign-up and email verification

```mermaid
sequenceDiagram
  participant FE as Frontend
  participant API
  participant S as UserEmailTokenService
  participant R as Redis
  participant W as Celery worker
  FE->>API: POST /register {email, password, firstName, lastName, language}
  API->>S: send_verification_code(user, frontend_url)
  S->>R: check blocked / daily limit, start cooldown
  S->>S: get-or-create /verify token (DB)
  S->>R: store 6-digit code (TTL)
  S-)W: verification_mail(code, action_url=/verify/?token=…)
  API-->>FE: {token}
  FE->>API: POST /email-verification/token/validate {token}
  FE->>API: POST /email-verification/code/auth/verify {token, code}
  S->>R: match code (attempts, failures)
  S->>S: mark_email_verified, token.is_used = true
  API-->>FE: 200
  FE->>API: POST /login → access + refresh tokens
```

- **`send_verification_code(user, frontend_url) -> token`** works in this order:
  1. Checks that the address is not blocked and is under the daily send limit.
  2. Starts the resend cooldown.
  3. Loads the `verify_email` template for `user.language`.
  4. Gets or creates the user's unused verification token, rotating it if it has expired.
  5. Stores a fresh code, which replaces any earlier one.
  6. Enqueues `verification_mail` with `action_url = <frontend>/verify/?token=<token>`.
  7. Counts the send.

  If one of the checks in steps 1–2 raises a 429, the service adds the current `token` to the error's `errors[0]` before re-raising. A user who presses "resend" too quickly therefore still gets a token that opens the code page for the code already sent.
- **`get_verification_token(user)`**: the token alone, with no email sent. `POST /register` returns it so the frontend can go straight to `/verify?token=…`.
- **`resend_verification_code(refresh_expired_token, email, token, frontend_url)`** backs `POST /email-verification/code/generate`, and identifies the user by `email` or by `token`.
  - Unknown email: **404**. Unknown token: **410**. Already verified: **409**.
  - With `refreshExpiredToken: false`, an existing but expired token gives **410**. The frontend can then repeat the call with `true` to rotate the token and send a new code. That is the "your link expired, send a new one" path.
  - The call then goes through `send_verification_code`.
- **`validate_verification_token(token)`**: a pre-flight check for the `/verify` page.
  - Unknown, replaced, or unused-but-expired token: **410**.
  - Used token or verified user: **409**.
  - Address blocked after too many wrong codes: **429**.
- **`verify_email_code(token, code)`** runs the same token checks, then the code check (below). On success it calls `user_service.mark_email_verified(user)` and marks the token used. The response is an empty 200. Tokens are not issued here; the user signs in next.
- **`send_welcome_mail(user, organization, frontend_url)`**: called by `OrganizationService` after the first organization is created. It enqueues `welcome_mail` with the dashboard URL and the company name. It has no rate limit or code.

### Forgot password

1. **`send_forgot_password_code(email)`** (`POST /forgot-password/code/generate`).
   - An unknown email is a **404** `"Email not registered"`. It used to be a silent success, so this route now reveals whether an address has an account.
   - Otherwise it applies the same blocked, daily-limit and cooldown checks as verification, stores a code, and enqueues `forgot_password_mail`. No token is involved at this point.
2. **`verify_forgot_password_code(email, code) -> reset_token`** (`POST /forgot-password/code/auth/verify`).
   - It checks the code first, then looks up the user. A wrong or expired code, or an unknown email, is a **400** `"Invalid or expired code"`.
   - It returns the user's unused `ForgotPasswordToken`, created or rotated as needed, as `resetToken`.
3. **`reset_password(reset_token, password)`** (`POST /user/password/reset`).
   - The token must be an unused `ForgotPasswordToken` younger than `USER_FORGOT_PASSWORD_TOKEN_EXPIRY_HOURS`, otherwise the call fails with **400** `"Invalid or expired reset token"`.
   - It sets the new password through `user_service.reset_password`, marks the token used, and deletes the forgot-password cooldown key so a new code can be requested immediately.
   - JWTs that are already issued stay valid until they expire, because auth is stateless.

### Email codes and rate limits (Redis)

All per-address state lives in Redis (`app.clients.redis.client`). `<email>` is the stored address. The key prefixes are module constants, so tests can clean them up.

| Key | Type / TTL | Purpose |
| --- | --- | --- |
| `email_verification:<email>` / `forgot_password:<email>` | hash `{code, attempts}`, TTL `USER_EMAIL_CODE_EXPIRY_MINUTES` | The current code. It is rewritten atomically (delete + `HSET` + `EXPIRE` in one transaction) on every send. |
| `<code key>:sent` | counter, TTL `EMAIL_BLOCK_SECONDS` | Codes sent. The TTL is set on the first send and **reset when the count reaches** `USER_EMAIL_CODE_MAX_DAILY_MAILS`, so a capped address waits a full window. |
| `<code key>:failures` | counter, TTL `EMAIL_BLOCK_SECONDS` from the first failure | Wrong codes. At `USER_EMAIL_CODE_MAX_DAILY_FAILURES`, the address is blocked from verifying, from requesting codes, and from validating its `/verify` token until the key expires. A correct code deletes the counter. |
| `email_verification_cooldown:<email>` / `forgot_password_cooldown:<email>` | `SET NX EX USER_EMAIL_CODE_RESEND_COOLDOWN_SECONDS` | The minimum gap between two sends |

Checking a code (`_check_code` → `_match_code`) works as follows:

- **Blocked address**: 429 `"Too many wrong codes, please try again later"`.
- **Each check** first increments `attempts` and reads the stored code in one transaction.
  - **No stored code** (expired or never sent): the key is deleted and the request fails with 400 `"Invalid or expired code"`.
  - **`attempts > USER_EMAIL_CODE_MAX_ATTEMPTS`**: the key is deleted and the request fails with 429 `"Too many attempts, please request a new code"`. The attempt count is checked before the code is compared, so the attempt after the limit fails even when its code is correct.
- **Wrong code**: 400 `"Invalid or expired code"`. Codes are compared with `secrets.compare_digest`. Every 400 from this check increments `:failures`.
- **Correct code**: the code key and the failures counter are deleted.

Every 429 carries `errors: [{"retryAfter": <seconds>}]`, taken from the TTL of the relevant key. Codes are `f"{secrets.randbelow(1_000_000):06d}"`.

Because the Redis writes are not part of the database transaction, they survive a request that later fails. For example, the cooldown is already set if the template lookup afterwards raises `EmailProviderError`.

### Email templates

`get_email_template(type, language)` reads `email_templates`. If there is no row for the user's language, it falls back to `en`. If there is still no row, it raises `EmailProviderError("No '<type>' email template")`, an HTTP 500. The table is seeded by migration `pkg_0008` with only the rows for the current `ENVIRONMENT`, and `data/email_templates.json` only contains `development` and `production` rows. A `test` or `staging` database therefore has no templates until rows are added. See [Database Migrations](database-migrations.md).

`find_by_token()` and `create_token()` remain public helpers. `create_token()` is used internally, while `find_by_token()` has no caller in this repository.

## Dependencies

```mermaid
graph LR
  Services --> Repo[Core: BaseRepository]
  Services --> Models
  Services --> Schemas
  Services --> Clients[Clients: storage, cryptography_provider, redis]
  Services --> Tasks[Clients: celery mail tasks]
  Endpoints --> Services
```

## Key APIs

```python
# Inside a route, services are resolved by name off the request-scoped container:
user = await services.user_service.login(email, password)
ctx = await services.user_service.get_user_org_location_and_roles(user.id)

# Cross-service reuse shares the session-scoped repositories:
await self.app.services.role_service.repository.save_all(default_roles)
```

## Cross-references

- [Core Infrastructure](core-infrastructure.md) — `BaseRepository`, sessions, pagination
- [Data Models](data-models.md) — the entities services persist
- [Security & Permissions](security-and-permissions.md) — how the flag check relates to the location scoping done here
- [Permissions Reference](permissions-reference.md) — the flag catalogue and the default role grant
- [Clients](clients.md) — storage, cryptography_provider, redis, and the Celery mail tasks used by services
- [API Endpoints](api-endpoints.md) — the routes that call these services
- [Application Bootstrap](application-bootstrap.md) — service registration via `add_service`
