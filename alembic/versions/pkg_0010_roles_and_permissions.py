"""roles_and_permissions

Make the built-in Owner, Admin and Member roles shared by every organization instead of one
copy per organization: create one row of each with organization_id null, move users and
pending invites onto them, then delete the per-organization copies. Owner keeps every
permission; Admin and Member lose the ones in ADMIN_EXCLUDED_PERMISSIONS and
MEMBER_EXCLUDED_PERMISSIONS.

Revision ID: pkg_0010
Revises: pkg_0009
Create Date: 2026-12-25 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from t2c_backend.core.permissions import (
    ADMIN_EXCLUDED_PERMISSIONS,
    ALL_PERMISSIONS,
    MEMBER_EXCLUDED_PERMISSIONS,
    Permissions,
)

# revision identifiers, used by Alembic.
revision: str = "pkg_0010"
down_revision: str | Sequence[str] | None = "pkg_0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BUILT_IN = "('owner', 'admin', 'member')"


def upgrade() -> None:
    """Upgrade schema."""
    conn = op.get_bind()

    permissions = {
        "owner": ALL_PERMISSIONS,
        "admin": Permissions(
            **dict.fromkeys(Permissions.VALID_FLAGS.keys() - ADMIN_EXCLUDED_PERMISSIONS, True)
        ).value,
        "member": Permissions(
            **dict.fromkeys(Permissions.VALID_FLAGS.keys() - MEMBER_EXCLUDED_PERMISSIONS, True)
        ).value,
    }
    for name, value in permissions.items():
        conn.execute(
            sa.text(
                "INSERT INTO roles (id, name, organization_id, permissions) "
                "SELECT nextval('roles_id_seq'), :name, NULL, CAST(:permissions AS NUMERIC) "
                "WHERE NOT EXISTS "
                "(SELECT 1 FROM roles WHERE organization_id IS NULL AND name = :name)"
            ),
            {"name": name, "permissions": str(value)},
        )

    # Copy every user's and invite's built-in role onto the shared one before deleting the
    # per-organization copies: the delete cascades to user_roles and user_invite_roles.
    for table, column in (("user_roles", "user_id"), ("user_invite_roles", "invitee_id")):
        op.execute(
            f"INSERT INTO {table} (role_id, {column}) "
            f"SELECT DISTINCT shared_role.id, {table}.{column} FROM {table} "
            f"JOIN roles AS org_role ON org_role.id = {table}.role_id "
            "JOIN roles AS shared_role ON shared_role.organization_id IS NULL "
            "AND shared_role.name = lower(org_role.name) "
            f"WHERE org_role.organization_id IS NOT NULL AND lower(org_role.name) IN {BUILT_IN} "
            "ON CONFLICT DO NOTHING"
        )
    op.execute(f"DELETE FROM roles WHERE organization_id IS NOT NULL AND lower(name) IN {BUILT_IN}")


def downgrade() -> None:
    """Downgrade schema: give every organization its own Owner, Admin and Member again."""
    op.execute(
        sa.text(
            "INSERT INTO roles (id, name, organization_id, permissions) "
            "SELECT nextval('roles_id_seq'), built_in.name, organizations.id, "
            "CAST(:permissions AS NUMERIC) "
            "FROM organizations "
            "CROSS JOIN (VALUES ('owner'), ('admin'), ('member')) AS built_in(name) "
            "WHERE NOT EXISTS (SELECT 1 FROM roles WHERE roles.organization_id = organizations.id "
            "AND lower(roles.name) = built_in.name)"
        ).bindparams(permissions=str(ALL_PERMISSIONS))
    )
    for table, column, to_organization in (
        (
            "user_roles",
            "user_id",
            "JOIN users ON users.id = user_roles.user_id "
            "JOIN locations ON locations.id = users.location_id",
        ),
        (
            "user_invite_roles",
            "invitee_id",
            "JOIN user_invites ON user_invites.id = user_invite_roles.invitee_id "
            "JOIN locations ON locations.id = user_invites.location_id",
        ),
    ):
        op.execute(
            f"INSERT INTO {table} (role_id, {column}) "
            f"SELECT DISTINCT org_role.id, {table}.{column} FROM {table} "
            f"JOIN roles AS shared_role ON shared_role.id = {table}.role_id "
            f"AND shared_role.organization_id IS NULL AND shared_role.name IN {BUILT_IN} "
            f"{to_organization} "
            "JOIN roles AS org_role ON org_role.organization_id = locations.organization_id "
            "AND org_role.name = shared_role.name "
            "ON CONFLICT DO NOTHING"
        )
    op.execute(f"DELETE FROM roles WHERE organization_id IS NULL AND name IN {BUILT_IN}")
