"""update_asset_type_category_groups

Replace the 9 asset type category field groups with the 7 groups of the EU
Battery Regulation, and move every existing field to its new group.

The new group names are read from data/asset_type_category_group.json, which
always holds the current groups. The old groups and where each one went are
recorded in the mapping in upgrade().

Revision ID: pkg_0009
Revises: pkg_0008
Create Date: 2026-12-09 12:00:00.000000

"""

import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "pkg_0009"
down_revision: str | Sequence[str] | None = "pkg_0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

groups = sa.table(
    "asset_type_category_group",
    sa.column("id", sa.BigInteger),
    sa.column("name", sa.Text),
    sa.column("order", sa.Numeric),
)


def upgrade() -> None:
    """Upgrade schema."""
    with open("data/asset_type_category_group.json") as f:
        new_groups = json.load(f)

    # 1. Move every field to its new group. Only while the old layout is still
    # there (group 9 exists only in it): after a downgrade and a second upgrade,
    # the fields are already in the new groups and must not be moved again.
    op.execute(
        """
        UPDATE asset_type_category_fields
        SET asset_type_category_group_id = CASE asset_type_category_group_id
            WHEN 2 THEN 5   -- Material and composition -> Materials & Composition
            WHEN 3 THEN 7   -- Capacity                 -> Performance & Durability
            WHEN 4 THEN 7   -- Energy                   -> Performance & Durability
            WHEN 5 THEN 7   -- Power capability         -> Performance & Durability
            WHEN 6 THEN 7   -- Round trip efficiency    -> Performance & Durability
            WHEN 7 THEN 3   -- Carbon footprint         -> Carbon Footprint
            WHEN 8 THEN 7   -- Battery lifetime         -> Performance & Durability
            WHEN 9 THEN 7   -- Temperature conditions   -> Performance & Durability
            ELSE asset_type_category_group_id
        END
        WHERE EXISTS (SELECT 1 FROM asset_type_category_group WHERE id = 9)
        """
    )

    # 2. Rename groups 1-7 to the new groups from the JSON.
    for group in new_groups:
        op.execute(
            groups.update()
            .where(groups.c.id == group["id"])
            .values(name=group["name"], order=group["order"])
        )

    # 3. Remove groups 8 and 9. No field points at them any more
    op.execute(groups.delete().where(groups.c.id.in_([8, 9])))


def downgrade() -> None:
    """Downgrade schema.

    Nothing to undo: six old groups were merged into Performance & Durability, so
    there is no way to tell which old group each field came from.
    """
    pass
