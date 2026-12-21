# Data Models

## Module Overview

The `models` package defines the SQLAlchemy ORM entities backing the Digital Product Passport domain. The schema cleanly separates a **definition layer** (categories, fields, asset types, typeplates) from a **runtime/instance layer** (assets, services, audits), threaded together by **tenancy** (Organization → Location → User). All models build on `AdvancedDeclarativeBase` and most mix in `BigIntPrimaryKey` and `CommonTableAttributes` from [Core Infrastructure](core-infrastructure.md); document tables typically use UUID primary keys instead. `AuditColumns` (the `created_at`/`updated_at` pair) is **not** universal. Only these models mix it in: `Organization`, `User`, `AssetType`, `AssetTypeDocument`, `AssetTypeCategory`, `Typeplate`, `TypeplateDocument`, `TypeplateImage`, `TypelateImageMapping`, `Document`, `AuditTaskDocument` and `UserInvite`. In particular, `Location`, `Role`, `Service`, `ProductPassType`, `Audit`/`AuditTask`, `EmailTemplate` and the association tables carry no timestamps.

## Entity-Relationship Diagram

```mermaid
graph TD
  ProductPassType --> Organization
  Organization --> Location
  Location --> User
  Location --> Asset
  User --> Role
  User --> UserEmailToken
  User -.->|language| EmailTemplate
  Location --> AssetTypeCategory
  Location --> AssetType
  User -.->|created_by| AssetTypeCategory
  User -.->|created_by| AssetType
  AssetTypeCategory --> AssetTypeCategoryField
  AssetTypeCategoryField --> AssetTypeCategoryFieldOption
  AssetTypeCategory --> AssetType
  AssetType --> AssetTypeField
  AssetType --> Typeplate
  Asset --> AssetType
  Asset --> Service
  Asset --> Audit
  Audit --> AuditTask
```

## Component Descriptions

### Tenancy & people

- **`Organization`** (`organizations`) — the top-level tenant, classified by a `ProductPassType`, owning many `Location`s. Exposes dynamically-attached computed counts (`add_location_count`, `add_user_count`, `add_role_count`) as column properties. Has a `logo` (`ImageType`).
- **`ProductPassType`** (`product_pass_types`) — classification/type used to categorize organizations (`name`, `display_name`).
- **`Location`** (`locations`) — a physical site of an organization; hosts users and assets. Deliberately minimal: besides `organization_id` it carries only `city` and `country`. Migration `pkg_0005_reduce_register_field` dropped the former address/contact columns (`name`, `email`, `tel_number`, `fax_number`, `street`, `postcode`, `mobile_number`, `region`) to shrink the registration form — see [Database Migrations](database-migrations.md).
- **`User`** (`users`): an authenticated person tied to a `Location`. It has `hashed_password`/`salt`, a unique `email`, `profile_avatar`, the helpers `get_full_name()`/`get_short_name()`, `email_tokens`, and a many-to-many link to `Role`.
  - **Flags.** `is_active` defaults to `True`. `is_email_verified` defaults to `False`, and login is refused (403 `EMAIL_NOT_VERIFIED`) until a code sets it.
  - **`language`** is a `Language` enum, `NOT NULL`, server default `en`, added by migration `pkg_0008`. Registration requires it, the profile endpoints return and update it, and it selects the language of the user's email templates.
  - **`__mapper_args__ = {"eager_defaults": False}`**: SQLAlchemy does not fetch server-generated defaults back right after an insert or update.
- **`Role`** (`roles`) — org-scoped permission set. `permissions` is a `Numeric` bitmask column (default `0`) holding the bitwise OR of the granted `Permissions` flags; it is the *only* place authorization data lives, and it is read on every request. `organization_id` is nullable with `ON DELETE CASCADE`. Linked to users via `user_roles` and to invitees via `user_invite_roles`. New organizations are seeded with `member`/`admin`/`owner`, all three carrying the full bitmask — see [Permissions Reference](permissions-reference.md).
- **`UserRole`** (`user_roles`) — user↔role association table (composite PK, both FKs `ON DELETE CASCADE`). A user may hold several roles; the effective permission set is the **union** of their bitmasks.
- **`UserEmailToken`** (`user_email_verification`): an email-verification or password-reset token (`user_token`, `type` = `TokenType`, `is_used`, `time`).
  - `UserEmailTokenService` reuses the user's existing unused token of a given type. Once that token is older than its lifetime, the service gives it a new `user_token` value and resets `time` on the same row, instead of inserting another one.
  - The lifetime is `USER_EMAIL_VERIFICATION_TOKEN_EXPIRY_DAYS` for verification tokens and `USER_FORGOT_PASSWORD_TOKEN_EXPIRY_HOURS` for reset tokens.
  - The token alone never proves anything. It identifies the `/verify` page or the reset request, and the 6-digit code, which lives in Redis rather than in this table, is still required. See [Services](services.md).
- **`EmailTemplate`** (`email_templates`, added in `pkg_0008`): maps an `(type, language)` pair to the **Lettr template slug** used to send that email.
  - `type` is `EmailTemplateType`, `language` is `Language`, and `template_slug` is `Text`. It is unique on `(type, language)` (`_type_language_unique`).
  - It mixes in `BigIntPrimaryKey` and `CommonTableAttributes`, but not `AuditColumns`.
  - Rows come from `data/email_templates.json`, filtered by environment when the migration runs. `UserEmailTokenService.get_email_template()` falls back to the `en` row when the user's language has none.
- **`UserInvite`** / **`UserInviteRole`**: pending invitations with assigned roles. They are defined in `user.py` and referenced by `Role` relationships, but not re-exported by `models/__init__.py`.
  - `UserInvite` mixes in `AuditColumns` instead of declaring its own `created_at`, which added `updated_at` to `user_invites` (migration `pkg_0007`).
  - Invite status is the shared `Status` enum, which gained `expired` in `pkg_0008`. Nothing in this repository sets it; the invite flow itself lives outside the open-source core.

### Asset definition (schema) layer

- **`AssetTypeCategory`** (`asset_type_categories`) — a **location-owned** template defining the schema for asset types; has `has_typeplates`, ordered `fields`. Unique on `(name, location_id)`. The `fields` relationship (and each field's `options`) uses `cascade="all, delete-orphan"`, so removing a field or option from the collection deletes its row — this is what lets a category update replace its field list in place.
- **`AssetTypeCategoryGroup`** (`asset_type_category_group`): a logical grouping or section for organizing category fields (`name`, `order`). It is static reference data seeded from `data/asset_type_category_group.json`. Since migration `pkg_0009` there are **7 groups**, following the EU Battery Regulation:

  | id | name |
  | --- | --- |
  | 1 | General Information |
  | 2 | Compliance, Markings & Certificates |
  | 3 | Carbon Footprint |
  | 4 | Supply Chain Due Diligence |
  | 5 | Materials & Composition |
  | 6 | Circular Economy & Resource Efficiency |
  | 7 | Performance & Durability |

  Before `pkg_0009` there were 9 battery-attribute groups (Capacity, Energy, Power capability, …). Existing fields were moved to the new groups, and groups 8 and 9 were deleted. A field's `fieldGroupId` is therefore always in `1–7`. See [Database Migrations](database-migrations.md).
- **`AssetTypeCategoryField`** (`asset_type_category_fields`) — a field definition within a category (`field_type` = `InputType`, name/placeholder/display/required/order), with `options`.
- **`AssetTypeCategoryFieldOption`** (`asset_type_category_field_options`) — a selectable option (`option_id`, `option_label`) for a category field.
- **`AssetType`** (`asset_types`) — a **location-owned** model/template belonging to a category; carries media links, `weight`, `manufacturer`, instantiates the category's schema as concrete `fields`, and optionally owns one `Typeplate` plus `documents`. Its timestamps come solely from `AuditColumns` (the redundant `created_at` override was removed). Names are **unique per category** via a functional index — see [Asset type name uniqueness](#asset-type-name-uniqueness) below.
- **`AssetTypeField`** / **`AssetTypeFieldOptions`** — concrete field values (and selected options) on an asset type, instantiated from the category definitions.
- **`Typeplate`** (`typeplates`) — one-to-one compliance nameplate for an asset type (`test_results`, `eu_id`, `carbon_footprint_label`), with `documents` and image mappings.
- **`TypeplateDocument`** / **`TypeplateImage`** / **`TypelateImageMapping`** — typeplate document files, shared images, and the typeplate↔image association table.

### Asset instance / operational layer

- **`Asset`** (`assets`) — the operational core: references an `AssetType` (definition) and a `Location` (placement), carries `pass_id` (the digital-passport identifier), `device_id`, `status` (`AssetStatus`), `serial_no`, `economic_operator`. Unique on `(device_id, location_id)`. Aggregates `services` and `audit`.
- **`Service`** (`services`) — a maintenance/service record on an asset (`service_type` = `ServiceTypes`, provider, `expire_date`, `service_date`).
- **`Audit`** (`audits`) — an inspection event on an asset by a user (`inspection_date`, `valid_until`), decomposed into `audit_tasks`. `valid_until` is a timezone-aware `DateTime` (it was a `Date` before migration `pkg_0007`).
- **`AuditTask`** (`audit_tasks`) — a step within an audit (`task_type` = `TaskType`, `status` = `AuditTaskStatus`, performer info), with `documents`.
- **`AuditTaskDocument`** (`audit_task_documents`) — a file attached to an audit task (UUID PK).

### Timestamp defaults

Column defaults that stamp "now" (`Asset.manufacturing_date`, `Audit.inspection_date`, `Service.service_date`, `UserEmailToken.time`) use the callable `aware_utcnow` from `utils.misc`, so the time is taken per insert. Previously several used `default=datetime.now(UTC)`, which is evaluated once at import time and stamped every row with the process start time. On the wire these values are epoch seconds, converted with `datetime_to_epoch` / `datetime_from_epoch` — see [Schemas](schemas.md).

### Asset type name uniqueness

`asset_types` has a unique functional index `uq_asset_type_name_per_category` on `(asset_type_category_id, lower(btrim(regexp_replace(name, '\s+', ' ', 'g'))))`, so two asset types in the same category cannot differ only by case or whitespace. The expression is built by `normalized_asset_type_name()` in `models/asset_type.py` (index name in `ASSET_TYPE_NAME_UNIQUE_INDEX`), and `AssetTypeService` reuses it for its duplicate-name check so the query and the index compare the same normalized form. Its regex literals are `literal_column`s rather than bound parameters, because a bound backslash can render differently from the index definition and Postgres would then not use the index.

```python
def normalized_asset_type_name(name: ColumnElement[str]) -> ColumnElement[str]:
    return func.lower(
        func.btrim(func.regexp_replace(name, _WHITESPACE_RUN, _SINGLE_SPACE, _GLOBAL))
    )
```

### Document satellites

Files are modeled per-owner rather than centrally: **`Document`** (location-scoped general docs, UUID PK, `type`/`status` enums), **`AssetTypeDocument`**, **`TypeplateDocument`**, and **`AuditTaskDocument`**. Most use UUID primary keys and `AuditColumns`.

### Ownership: `location_id`, not `user_id`

Domain data is owned by a **location**, and the organization is reached through it
(`user → location → organization`). `user_id`, where it still exists on these tables, is a *"created
by"* acknowledgement only — it is **never** used for scoping, filtering, or authorization decisions.

```mermaid
graph TD
  Org[Organization] --> Loc[Location]
  Loc --> User[User]
  Loc -->|owns| AT[AssetType]
  Loc -->|owns| ATC[AssetTypeCategory]
  Loc -->|owns| Doc[Document / AssetTypeDocument / TypeplateDocument]
  Loc -->|owns| Asset
  Asset --> Audit
  User -.->|user_id = created by, SET NULL| AT
  User -.->|user_id = created by, SET NULL| ATC
  User -.->|user_id = created by, SET NULL| Doc
  User -.->|user_id = created by, SET NULL| Audit
```

Two deliberate consequences of this design:

1. **Scoping is location-based.** Services filter on `location_id` taken from `token.location_id`, so
   data created by one user is visible to every user at the same location. `AssetTypeCategory`'s
   uniqueness moved from `(name, user_id)` to `(name, location_id)` accordingly — category names are
   unique per site, not per person.
2. **Deleting a user never deletes location data.** The `user_id` FKs on `asset_types`,
   `asset_type_categories`, `audits`, `documents`, `asset_types_documents`, and `typeplate_documents`
   are `nullable=True` with `ON DELETE SET NULL`. Removing an employee orphans the created-by
   attribution but preserves the organization's asset definitions, documents, and audit history.
   Contrast this with `Location`/`Organization` FKs, which remain `ON DELETE CASCADE` — deleting a
   *location* or *organization* does remove its data.

Migrations `pkg_0003_location_based_asset_types` and `pkg_0004_created_by_set_null_on_user_delete`
introduced this shape (later revisions are listed in [Database Migrations](database-migrations.md)); see [Database Migrations](database-migrations.md). The authorization side of the
same story — flags vs rows — is in [Security & Permissions](security-and-permissions.md).

## Dependencies

```mermaid
graph LR
  Models --> CoreDB[Core Infrastructure: base/mixins]
  Models --> Utils[Utilities: enums, Image type]
  Services --> Models
  Migrations --> Models
```

## Key APIs

```python
# Filtering flows through BaseRepository (see Core Infrastructure):
await asset_repo.get_one_or_none(device_id="X", location_id=1)

# Computed counts are attached dynamically before querying an organization.
# Each takes the model class itself and installs a column_property on it:
add_location_count(Organization)
add_user_count(Organization)
add_role_count(Organization)

# Duplicate-name check that matches the unique index expression (AssetTypeService):
folded_name = normalized_asset_type_name(cast(literal(name), Text))
await self.repository.get_one_or_none(
    where=[normalized_asset_type_name(self._model.name) == folded_name],
    asset_type_category_id=asset_type_category_id,
)
```

## Cross-references

- [Core Infrastructure](core-infrastructure.md) — `AdvancedDeclarativeBase`, `BigIntPrimaryKey`, `AuditColumns`, repository
- [Schemas](schemas.md) — the Pydantic DTOs that mirror these models
- [Services](services.md) — the business logic operating on these models
- [Database Migrations](database-migrations.md) — how the schema is created/seeded
- [Utilities](utilities.md) — the enums used as column types, `aware_utcnow`
