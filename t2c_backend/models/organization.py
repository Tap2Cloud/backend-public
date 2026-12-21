from sqlalchemy import (
    FetchedValue,
    ForeignKey,
    Text,
    func,
    select,
)
from sqlalchemy.orm import (
    Mapped,
    column_property,
    mapped_column,
    relationship,
)

from t2c_backend.core.db import (
    AdvancedDeclarativeBase,
    AuditColumns,
    BigIntPrimaryKey,
    CommonTableAttributes,
)
from t2c_backend.core.db.types import ImageType
from t2c_backend.schemas.v1.image import Image


class Organization(BigIntPrimaryKey, CommonTableAttributes, AdvancedDeclarativeBase, AuditColumns):
    __tablename__ = "organizations"
    __mapper_args__ = {"eager_defaults": False}

    product_pass_type_id: Mapped[int] = mapped_column(
        ForeignKey("product_pass_types.id", ondelete="CASCADE")
    )

    name: Mapped[str] = mapped_column(Text())
    number: Mapped[str] = mapped_column(Text(), nullable=True)
    # FetchedValue (no DDL) + eager_defaults off keep the column out of an INSERT that
    # leaves it unset, so migrations that insert organizations before it exists still work.
    gs1_company_prefix: Mapped[str] = mapped_column(
        Text(), nullable=True, unique=True, server_default=FetchedValue()
    )
    logo: Mapped["Image"] = mapped_column(ImageType(), nullable=True)
    product_pass_type = relationship("ProductPassType")

    location = relationship(
        "Location",
        back_populates="organization",
        cascade="all, delete",
        passive_deletes=True,
    )

    def __str__(self) -> str:
        return self.name


def add_location_count(organization_model: type[Organization]):
    from .location import Location

    organization_model.location_count = column_property(
        select(func.count(Location.id))
        .where(Location.organization_id == Organization.id)
        .correlate(organization_model)
        .scalar_subquery()
    )


def add_user_count(organization_model: type[Organization]):
    from .location import Location
    from .user import User

    organization_model.user_count = column_property(
        select(func.count(User.id))
        .join(Location, User.location_id == Location.id)
        .where(Location.organization_id == Organization.id)
        .correlate(Organization)
        .scalar_subquery()
    )


def add_role_count(organization_model: type[Organization]) -> None:
    from .role import Role

    organization_model.role_count = column_property(
        select(func.count(Role.id))
        .where(Role.organization_id == organization_model.id)
        .correlate(organization_model)
        .scalar_subquery()
    )
