# API Endpoints

## Module Overview

The `endpoints` package exposes the REST API under `/api/v1`. Every domain has a router of fully-spelled-out routes; OpenAPI tags and the `/v1` prefix are applied centrally when sub-routers are included. Routes obtain their dependencies (services, DB session, current token) through FastAPI dependency injection, and list endpoints return the paginated `CustomPage[...]` wrapper.

## Architecture Diagram

```mermaid
graph TD
  Main[CustomFastAPI] --> ApiRouter[api_router /api]
  ApiRouter --> V1[v1 router /v1]
  V1 --> Auth[authentication/register/token]
  V1 --> Verify[verification<br/>email code / forgot password]
  V1 --> AssetR[asset / asset-type / category]
  V1 --> PassR[asset-pass]
  V1 --> AuditR[audit / service / typeplate]
  V1 --> OrgR[organization / user / location / role]
  V1 --> Misc[dashboard / product pass type / health / instruction-manual]
  Auth --> Sec[JWT bearers]
  AssetR --> Svc[get_services → DictContainer]
  PassR --> Svc
```

## Router Wiring

`endpoints/router.py` builds `api_router` and includes the `v1` rest router; `CustomFastAPI` mounts it under `API_STR` (`/api`). The parent router lives in **`endpoints/v1/rest/__init__.py`** — an `APIRouter(prefix="/v1")` that includes each sub-router with a central `tags=[...]`. (`endpoints/v1/__init__.py` itself is empty.) Each sub-router file declares a bare `router = APIRouter()` with full paths on each decorator.

`operation_id` is set on most but not all routes: 58 of 73 today. All six email routes added for verification and password reset have one. The uncovered ones are every route in `audit.py` (including the public audit-document download), plus `POST /login`, `POST /register`, `GET /health`, `GET /token/refresh`, `GET /product-pass-type`, `GET /instruction-manual` and `GET /filter/location`; those fall back to FastAPI's generated ids, which makes their client-SDK method names less stable across refactors.

## Endpoint Groups

### Authentication (public)

- **`POST /login`** checks credentials with `user_service.login`, mints an `AccessToken` and a `RefreshToken` from `app.clients.token_backend`, and returns `UserLoginResponse`. A correct password on an **unverified email** gives **403 `EMAIL_NOT_VERIFIED`** and no tokens.
- **`POST /register`** takes `UserRegisterRequest`, which requires `language` and a password of at least 14 characters.
  - It calls `user_service.register_user(..., frontend_url, language)`, which stores the user and sends a verification code by email.
  - It returns **`VerificationTokenResponse` `{token}`**, the token for the frontend's `/verify?token=…` page. It does **not** log the user in. Earlier versions returned an access/refresh pair here.
  - `frontend_url` comes from `get_frontend_url(request)`: the request's `Origin`/`Referer`, falling back to `FRONTEND_URL`.
- **`GET /token/refresh`** is guarded by `JWTAPIRefreshTokenBearer` and returns a fresh access token (`RefreshTokenResponse`). There is no logout endpoint (stateless JWT).

### Email verification & password reset (public)

`endpoints/v1/rest/verification.py` (tag `verification`), plus one route in `user.py`. All of them are public, and all delegate to `UserEmailTokenService`. Codes are 6 digits (`^\d{6}$`), and every 429 carries `errors: [{"retryAfter": <seconds>}]`. The flows, the Redis keys and the limits are covered in [Services](services.md#email-verification-and-password-reset).

| Route | Body → response | Main outcomes |
| --- | --- | --- |
| `POST /email-verification/code/generate` | `{refreshExpiredToken, email?, token?}` → `{token}` | Sends a new code and returns the `/verify` token. Outcomes: 404 unknown email; 410 unknown/expired token (expired is only an error when `refreshExpiredToken` is false); 409 already verified; 429 cooldown (the error then includes `token`), daily limit, or blocked; 422 when neither `email` nor `token` is given. Uses `get_frontend_url` for the link. |
| `POST /email-verification/token/validate` | `{token}` → empty 200 | The `/verify` page's pre-flight check. 410 unknown or expired, 409 already verified, 429 blocked. |
| `POST /email-verification/code/auth/verify` | `{token, code}` → empty 200 | Marks the email verified. 400 wrong or expired code, 429 too many attempts or blocked, 410 / 409 as above. The user then calls `POST /login`. |
| `POST /forgot-password/code/generate` | `{email}` → empty 200 | Emails a reset code. 404 unknown email, 429 cooldown, daily limit, or blocked. |
| `POST /forgot-password/code/auth/verify` | `{email, code}` → `{resetToken}` | 400 wrong or expired code (also for an unknown email), 429 too many attempts or blocked. |
| `POST /user/password/reset` (in `user.py`) | `{resetToken, password}` → empty 200 | Sets the new password (≥ 14 characters, otherwise 422). 400 for an invalid, expired or already-used reset token. |

### Assets & passports

- `asset` — create/update/delete, `PUT /asset` (filtered paginated list via `SelectiveFilters` body, plus optional `manufacturing_start_date`/`manufacturing_end_date` epoch query params), `GET /asset/{id}`.
- `asset-pass` — the digital product passport surface, in its own router (`asset_pass.py`, tag `asset-pass`). See below.
- `asset-type` — CRUD, filtered list, and document sub-routes (custom-field docs, instruction-manual downloads via streaming); create/update are multipart.
- `asset-type-category` — CRUD (update is `PUT /asset-type-category/{assetTypeCategoryId}`, a full replacement of the field list), category groups, and filter/mapping endpoints backing dropdowns.

#### The `asset-pass` router

`endpoints/v1/rest/asset_pass.py` holds the three passport routes. `GET /asset-pass` is the only guarded one:

| Route | Auth | Purpose |
| --- | --- | --- |
| `GET /asset-pass` | `list_asset_pass` flag | Paginated `DetailedAssetPassResponse` list, scoped to `token.organization_id`. |
| `GET /asset-pass/{passId}` | **public** | The passport view for a single asset, resolved by `pass_id`. |
| `GET /asset-pass/{passId}/document/{documentFor}/{documentId}` | **public** | Streams one document attached to that passport. |

The document route is the passport's read-only file surface — it lets a passport page load its own PDFs and images without a token, given only the (unguessable) `pass_id`:

```python
@router.get(
    "/asset-pass/{passId}/document/{documentFor}/{documentId}", response_class=StreamingResponse
)
async def get_asset_pass_document(
    pass_id: str = Path(..., alias="passId"),
    document_for: DocumentFor = Path(..., alias="documentFor"),
    document_id: str = Path(..., alias="documentId"),
    download: bool = Query(False),
    services: DictContainer = Depends(get_services),
):
    return await services.asset_service.get_asset_pass_document(
        pass_id=pass_id,
        document_for=document_for,
        document_id=document_id,
        as_attachment=download,
    )
```

- `documentFor` is the `DocumentFor` enum, so an unknown value is rejected by FastAPI as **422** before the service runs; a well-formed but unmatched document is **404**.
- `download=true` switches `Content-Disposition` from `inline` to `attachment`; the filename is always the stored document name.
- The declared OpenAPI response content type is `application/octet-stream`, but the handler serves the document's real content type when one is known — octet-stream is only the fallback.
- Reachability is bounded by the passport: the service resolves the asset from `passId` first and then searches **only that asset's** own documents, so a `documentId` belonging to another asset returns 404. See [Services](services.md) for the resolution rules.

### Operations

- `audit` — create tasks (multipart: a `task` JSON field plus `documents`, which is **required** and may not repeat a filename — the 400 lists the repeated names in `errors`), create audits, list, deletes, task-document download, a localized PDF `audit-report`, and a **public** document download. `GET /audit` filters on `inspection_*`/`valid_until_*` date ranges plus `task_type` and a repeatable `task_status`. `audit-report` reads an optional `X-Timezone` header (IANA name, default UTC) used to render dates as the requester's calendar day, and serves the PDF as `audit-report-<auditId>.pdf`.
- `service` — CRUD and paginated list of asset service/maintenance records; the list filters on `service_*`/`expire_*` date ranges and `service_type`.
- `typeplate` — list images, list/get/update typeplates (multipart EU file), delete document, and EU-file streaming download. The typeplate list filters on `typeplate_created_*` dates and a repeatable `typeplate_images_id`.

**Date filters are Unix epoch seconds.** Every date-range query param on the asset, audit, service and typeplate lists is `int | None`, bounded by `MIN_EPOCH_SECONDS`/`MAX_EPOCH_SECONDS` from `utils.misc` (out-of-range values are rejected with 422), and is only applied when **both** ends of the range are supplied. The services convert them with `datetime_from_epoch()` (UTC-aware).

#### Public audit-document download

`GET /public/audit-document/{documentId}/download` streams one audit-task document as an attachment, given only its UUID. It exists so the links embedded in the audit-report PDF work outside an authenticated session: `AuditService._document_link()` builds them from `BACKEND_URL` + `API_STR`. The organization used for the storage lookup is resolved from the document itself (`document → audit_task → audit → asset → location`); a document whose task is not yet attached to an audit returns 404.
- `instruction-manual` — list/upload/delete instruction-manual documents (backed by `asset_type_service`).

### Organization & users

- `organization`: create an organization and its first location, update, delete, get details, and list or create org roles. The role routes raise `UnAuthorizedError` when the token has no organization.
  - Create is multipart: plain `name` and `number` fields, an optional `logo` file, and the JSON fields `productPassType` and `location`.
  - Create also queues the **welcome email** to the caller, linking to `<frontend>/dashboard`, where the frontend is resolved with `get_frontend_url`. Role creation takes `RoleCreate` (`name` + `permissions: list[str]`), though only the name is persisted today — see [Permissions Reference](permissions-reference.md).
- `user`: profile get and update (multipart, with an avatar; update now **requires a `language` form field**, and both return `language`), a paginated org-user listing (`OrganizationUsersCustomPage`), password change (`newPassword` ≥ 14 characters), the public password reset described above, and two deletes: `DELETE /user/{cascadeOrg}` (self) and `DELETE /organization/user/{userId}/{cascadeOrg}` (another member). The `cascadeOrg` path flag decides what happens when the target is the org's **last** user: `true` deletes the whole organization, `false` returns `400 Unable to delete this user`. Because that escalates to org deletion, both routes require `organization_delete` in addition to their own flag when `cascadeOrg` is set.
- `location` — update current location, list org locations.
- `product_pass_type` — list product pass types.

### Misc

- `dashboard` — `GET /dashboard/summary` returns aggregate counts (`DashboardResponse`).
- `health` — `GET /health` returns version + status; no auth, no service.

## Auth & Dependency Injection

```mermaid
sequenceDiagram
  participant C as Client
  participant Route
  participant Bearer as JWTAPIAccessTokenBearer
  participant GS as get_services
  C->>Route: request + Bearer token
  Route->>Bearer: verify + re-hydrate org/location/roles from DB
  Bearer->>Bearer: check required permission flag
  Bearer-->>Route: AccessToken (or 403)
  Route->>GS: Depends(get_services)
  GS->>GS: wire each service with request-scoped session
  GS-->>Route: app.services (DictContainer)
  Route->>Route: services.<name>_service.<method>(...)
```

- **Authentication + authorization** — `token: AccessToken = Depends(JWTAPIAccessTokenBearer(permissions={"asset_delete": True}))`. Almost every protected route declares the permission flag it requires **on the bearer itself**; the bearer re-hydrates the token's org/location/roles from the DB on each request and rejects the call with **403 `Insufficient permissions.`** when the caller's roles don't grant the flag. The full route→flag matrix lives in [Permissions Reference](permissions-reference.md).
- **Row scoping is separate** — the flag says *what kind of* operation is allowed; **which rows** are reachable is enforced inside the services from `token.location_id` / `token.organization_id` (raising `NotFoundError` when no row matches, or `UnAuthorizedError` in the org role routes when the token has no org).
- **Compound operations** — a few handlers add a second check when a request parameter widens the blast radius: both user-delete routes additionally require `organization_delete` when `cascadeOrg` is true, via `JWTAPIAccessTokenBearer.user_permissions(token)`.
- **Services** — `services: DictContainer = Depends(get_services)`, where `get_services` nests `Depends(get_db_session)` and wires every registered service onto the request-scoped session, accessed as `services.<name>_service`.
- **Public routes** (12):
  - `/login`, `/register` and `/health`.
  - The five email routes in `verification.py`, and `POST /user/password/reset`.
  - `/asset-pass/{passId}`, `/asset-pass/{passId}/document/{documentFor}/{documentId}`, and `/public/audit-document/{documentId}/download`. These read-only routes are unauthenticated by design: the `pass_id`, or the audit document's UUID, is the capability, so anyone holding it can read that passport or stream that document.
  - The email routes are protected by possession of the emailed code, plus per-address rate limits in Redis, instead of by a token.
- **Authenticated but unguarded routes** — `POST /organization` (bootstrap: the caller has just registered and holds no org roles yet), `GET /user/profile` (own profile), `GET /product-pass-type` and `GET /asset-type-category-group` (static reference data), and `GET /dashboard/summary`. `GET /token/refresh` requires a valid refresh token but declares no permission — the refresh bearer skips the DB round-trip, so its token has no roles to check.
- **Conventions**:
  - Complex or filtered list endpoints use `PUT` with a body (`SelectiveFilters`) rather than `GET`.
  - Pagination parameters are `page`/`pageSize` (1–1000).
  - File endpoints return `StreamingResponse`.
  - Multipart is used to create or update asset types, typeplates, organizations, the user profile, and audit tasks.
- **JSON inside multipart.** Where a multipart form carries a structured object as one JSON field, the parameter is declared `str | UploadFile = form_json(Model)` and parsed in the handler with `parse_form_model(Model, value, "<field>")`. The handler parameter name is shown in brackets where it differs from the form field.

  | Route | JSON field |
  | --- | --- |
  | `POST /asset-type` | `asset_type_data` (`CreateAssetTypeRequest`) |
  | `PUT /typeplate/{typeplateId}` | `typeplate_data` (`UpdateTypeplateRequest`) |
  | `POST /organization` | `productPassType` (`ProductPassType`), `location` (`LocationCreateRequest`) |
  | `POST /audit/task` | `task` (`CreateAuditTask`) |

  The wire format is unchanged: the field still holds a JSON string or a JSON file part. Swagger now shows the model through a `$ref`, and a 422 points at the nested field (`loc: ["body", "task", "taskName"]`). See [Utilities](utilities.md).

> Minor notes carried from the source: the typeplate download path contains a typo (`/typeplate/docuemnt/...`), and `instruction_manual` routes reuse `asset_type_service`.

## Dependencies

```mermaid
graph LR
  Endpoints --> Services
  Endpoints --> Security
  Endpoints --> Schemas
  Endpoints --> CorePagination[Core: CustomPage]
```

## Cross-references

- [Services](services.md) — the business logic each route delegates to
- [Security & Permissions](security-and-permissions.md) — the JWT bearers and token flows
- [Permissions Reference](permissions-reference.md) — the complete route → permission flag matrix
- [Schemas](schemas.md) — request/response models
- [Core Infrastructure](core-infrastructure.md) — `get_db_session`, pagination
- [Application Bootstrap](application-bootstrap.md) — router mounting and `get_services`
