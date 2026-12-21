# Utilities

## Module Overview

The `utils` package holds cross-cutting helpers used throughout the codebase:

- The application's enumerations.
- The `ApplicationError` exception hierarchy that drives HTTP error responses.
- A grab-bag of misc functions: async helpers, JWT-friendly datetime conversions, string casing, the multipart JSON-field helpers, frontend-origin detection, and the `DictContainer` that backs the app's service and client registries.

## Architecture Diagram

```mermaid
graph TD
  Enums[enums.py] --> I18n[core.i18n._]
  Errors[errors.py] --> Enums
  Misc[misc.py] --> Session[core.db.session]
  Errors --> Handler[application_exception_handler]
  Enums --> Models[Models]
  Enums --> Schemas[Schemas]
  Misc --> App[CustomFastAPI]
  Misc --> Errors
```

## Components

### Enums (`utils/enums.py`)

All enums are `StrEnum`/`IntEnum` and are used pervasively across models, schemas, and services:

- **`ENVIRONMENT`** — `test` / `development` / `staging` / `production`; governs debug mode, SQL echo, and log level.
- **`Role`** — `Member` / `Admin` / `Owner` / `Super Admin`, with helpers `organization_roles()` (excludes super admin), `from_value()`, and a name-based `__str__`.
- **Domain enums**:
  - `InputType` (dynamic form field types), `AssetStatus` (14 lifecycle states), `DocumentFor` (storage sub-path selector), `ServiceTypes`, `TaskType`, `AuditTaskStatus` (translated via `_()`), `UserStatus`, `SortBy`.
  - `DocumentStatus`, which now includes `approved`. `DocumentType`, which now includes `declaration_of_conformity`.
  - `Status`, the invite status: `pending` / `accepted` / `rejected` / `expired`. `expired` is new, and migration `pkg_0008` adds it to the Postgres `status` type.
  - `Language` (`en`/`de`/`es`/`fr`/`it`/`nl`, one per shipped locale catalog). It is also the type of `users.language` and `email_templates.language`.
  - `TokenType` (email verification vs forgot password).
  - `EmailTemplateType` (`verify_email` / `welcome` / `forgot_password` / `invite` / `account_unblocked`): the key for looking up a Lettr template slug in `email_templates`.
  - `ErrorMessageCodes`, which gained `EMAIL_NOT_VERIFIED` and `TOO_MANY_REQUESTS`.

### Errors (`utils/errors.py`)

`ApplicationError(Exception)` carries `msg`, `error_code` (an `ErrorMessageCodes`), `status_code`, and an optional `errors: list[dict]`. `application_exception_handler` ([Application Bootstrap](application-bootstrap.md)) catches it and serializes it to `{"msg", "errorCode"}`. When `errors` is set, the body also gets an `"errors"` key, which carries structured detail the frontend can act on. The concrete subclasses map to HTTP status codes:

| Error | Status | Code | `errors` payload |
| --- | --- | --- | --- |
| `BadRequestError(msg, errors=None)` | 400 | `BAD_REQUEST` | optional, e.g. `[{"field": "documents", "documents": [...]}]` for repeated filenames |
| `UnAuthorizedError` | 401 | `NOT_AUTHORIZED` | — |
| `UnAuthenticatedError` | 403 | `NOT_AUTHENTICATED` | — |
| `EmailNotVerifiedError` | 403 | `EMAIL_NOT_VERIFIED` | — (raised by login for an unverified email) |
| `NotFoundError` | 404 | `NOT_FOUND` | — |
| `AlreadyExistsError(msg, errors=None)` | 409 | `ALREADY_EXIST` | optional, e.g. the document names that already exist |
| `EmailVerificationLinkExpiredError` | 410 | `TOKEN_EXPIRED` | — (unknown, replaced or expired `/verify` token) |
| `TooManyRequestsError(msg, retry_after=None)` | 429 | `TOO_MANY_REQUESTS` | `[{"retryAfter": <seconds>}]` when `retry_after` is given |
| `InvitationTokenExpiredError` | 498 | `TOKEN_EXPIRED` | — |
| `TokenError` / `TokenBackendError` | 500 | `SERVER_ERROR` | — |
| `EmailProviderError(msg, retryable=False)` | 500 | `SERVER_ERROR` | — (also used when no email template exists) |

Some code adds keys to an existing error's `errors` before re-raising it. `UserEmailTokenService.send_verification_code` does this with the `TooManyRequestsError` from the resend cooldown: it adds the current `/verify` token, so the frontend can still open the code page.

### Misc (`utils/misc.py`)

- **`DictContainer(dict)`** — the backbone of the app's registries. Provides attribute-style access and an optional `session_based` mode: when session-based, packages are stored keyed by session id and `__getattr__` resolves the current request's session via `get_session_context()`. This is how `app.services.user_service` returns the instance bound to the active request. `add_package`, `remove_session` manage lifecycle.
- **Async helpers** — `maybe_coroutine(func, ...)` awaits a result only if it's awaitable; used by the extension loader.
- **Datetime/JWT helpers** — `aware_utcnow()`, `datetime_to_epoch()`, `datetime_from_epoch()` (used by the token classes), plus `datetime` utilities.
- **Client timestamp & timezone validation:**
  - `EpochSeconds` — an `Annotated[int, Field(ge=MIN_EPOCH_SECONDS, le=MAX_EPOCH_SECONDS)]` type for Unix-second timestamps coming from clients. The range is 1900-01-01 to 9998-12-31 UTC, so out-of-range values (e.g. milliseconds sent by mistake) fail with a 422 instead of overflowing `datetime`. Used by asset, service, and audit request schemas (`manufacturingDate`, `expireDate`, `inspectionDate`, `validUntil`, …).
  - `parse_timezone(name)` — resolves an IANA zone name (e.g. `Asia/Kolkata`) to a `ZoneInfo`; `None`/empty means UTC; an unknown name raises `BadRequestError`. Used by the audit report endpoint to interpret its `X-Timezone` header.
- **String helpers** — `underscore("DeviceType") → "device_type"` (used to derive service registry keys), `get_full_name()`, `get_name_from_email()`.
- **Name normalization & LIKE escaping** — the pair that makes duplicate-name checks trustworthy:
  - `normalize_name(name)` applies NFKC (collapsing fullwidth/compatibility characters and decomposed
    accents onto their canonical form), strips the zero-width and bidi characters listed in
    `INVISIBLE_CHARACTERS`, squashes each whitespace run to a single space, and trims. **The result is
    what gets stored and what duplicate checks compare on** — so two names that merely *look* identical
    cannot both be inserted.
  - `escape_like(value)` escapes the `\`, `%`, and `_` metacharacters in a value that should match
    exactly. Without it an unescaped `"Acme_Corp"` would also match `"Acme Corp"`, producing false
    duplicate hits. Postgres treats backslash as the default escape character, which is what callers
    rely on, since the repository's `__ilike` filter cannot pass an explicit `ESCAPE` clause.
- **Reflection/config** — `r_getattr()` (dotted attribute access), `get_project_meta()` (parses `pyproject.toml`), `json_or_text()`, `_is_submodule()`.
- **`get_frontend_url(request)`**: the frontend origin that links in emails should point to.
  - It returns `scheme://host[:port]` from the request's `Origin` header, or from `Referer` if there is no usable `Origin`.
  - If neither header holds a URL with both a scheme and a host, it falls back to `Config.FRONTEND_URL`.
  - The register, organization-create and email-code endpoints pass the result down, so one backend can serve several frontend domains.
  - The value comes from request headers and is **not** checked against `BACKEND_CORS_ORIGINS`. A non-browser client can send any `Origin`, and that origin then appears in the link of the email the backend sends.
- **Multipart JSON fields: `form_json(model, **kwargs)` / `parse_form_model(model, value, field)`.** Several multipart endpoints take a JSON document in one form field, for example `asset_type_data`, `task`, `location` and `productPassType`. This pair keeps that pattern while producing proper OpenAPI and 422 output:
  - `form_json(CreateAuditTask)` registers the model in the module-level `FORM_JSON_MODELS` dict. It returns `Form(..., json_schema_extra={"x-form-json": "<ModelName>"})`, so the parameter is typed as `str | UploadFile` and arrives unparsed.
  - `CustomFastAPI.openapi()` runs `_fix_form_json()`. That function adds every registered model to `components/schemas` and replaces each `x-form-json` property with a `$ref` to its model, so Swagger shows the real structure instead of a plain string.
  - Inside the handler, `parse_form_model(Model, value, "field")` reads an `UploadFile` body if needed and calls `Model.model_validate(value)`. The models' existing `validate_to_json` before-validators do the `json.loads`. A `ValidationError` is re-raised as FastAPI's `RequestValidationError`, with each `loc` prefixed by `("body", field, ...)`, so clients get the standard 422 shape pointing at the exact nested field.

  ```python
  async def create_audit_task(
      task: str | UploadFile = form_json(CreateAuditTask),
      documents: list[UploadFile] = File(...),
      ...
  ):
      task = parse_form_model(CreateAuditTask, task, "task")
  ```

## Dependencies

```mermaid
graph LR
  Utils --> CoreI18n[core.i18n]
  Utils --> CoreSession[core.db.session]
  Models --> Utils
  Schemas --> Utils
  Services --> Utils
```

## Key APIs

```python
raise NotFoundError("User not found")  # → HTTP 404 {"msg": ..., "errorCode": "NOT_FOUND"}
raise TooManyRequestsError("Please wait before requesting a new code", retry_after=42)
# → HTTP 429 {"msg": ..., "errorCode": "TOO_MANY_REQUESTS", "errors": [{"retryAfter": 42}]}

get_frontend_url(request)  # "https://app.example.com" from Origin/Referer, else FRONTEND_URL

underscore("AssetTypeService")  # "asset_type_service"  → service registry key
Role.organization_roles()  # roles excluding Super Admin

normalize_name("  Acme\u200b   Corp ")  # "Acme Corp"  -> zero-width space and
# the whitespace run both collapse
escape_like("Acme_Corp")  # "Acme\\_Corp" → matches literally, not as a wildcard

parse_timezone("Europe/Berlin")  # ZoneInfo("Europe/Berlin"); parse_timezone(None) → UTC
```

## Cross-references

- [Application Bootstrap](application-bootstrap.md) — `DictContainer` registries, error handler, `Config`
- [Core Infrastructure](core-infrastructure.md) — session context that `DictContainer` uses, and the `lock_values` guard that pairs with `normalize_name` / `escape_like`
- [Services](services.md) — `OrganizationService`, the main consumer of the name-normalization pair; `UserEmailTokenService`, the source of the 410/429 errors
- [API Endpoints](api-endpoints.md) — the multipart routes that use `form_json` / `parse_form_model`, and the routes that call `get_frontend_url`
- [Security & Permissions](security-and-permissions.md) — the `Role` enum and token datetime helpers
