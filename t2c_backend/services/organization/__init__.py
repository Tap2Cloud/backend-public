from fastapi import UploadFile
from sqlalchemy import exists, func, select
from sqlalchemy.orm import joinedload, make_transient_to_detached

from t2c_backend.core.permissions import ALL_PERMISSIONS
from t2c_backend.core.repository import BaseRepository
from t2c_backend.models import (
    AssetType,
    Location,
    Organization,
    Role,
    User,
)
from t2c_backend.models.organization import add_location_count, add_role_count, add_user_count
from t2c_backend.schemas.v1.image import Image
from t2c_backend.schemas.v1.location import LocationCreateRequest
from t2c_backend.schemas.v1.product_pass_type import ProductPassType
from t2c_backend.utils.enums import Role as RoleEnum
from t2c_backend.utils.errors import AlreadyExistsError, BadRequestError, NotFoundError
from t2c_backend.utils.misc import escape_like, normalize_name


class OrganizationService:
    _model = Organization

    def __init__(self, app, session) -> None:
        self.app = app
        self.repository = BaseRepository(app, session, self._model)

    async def is_gs1_company_prefix_taken(self, gs1_company_prefix: str) -> bool:
        await self.repository.lock_values(gs1_company_prefix=gs1_company_prefix)
        return await self.repository.exists(gs1_company_prefix=gs1_company_prefix)

    async def create_organization_with_location(
        self,
        name: str,
        number: str | None,
        gs1_company_prefix: str | None,
        product_pass_type: ProductPassType,
        logo: UploadFile,
        location_data: LocationCreateRequest,
        user_id: int,
        frontend_url: str,
    ):
        name = normalize_name(name)
        if not name:
            raise BadRequestError(msg="Organization name is required.")

        user = await self.app.services.user_service.repository.get(
            user_id,
            options=[
                joinedload(User.location).joinedload(Location.organization),
                joinedload(User.roles),
            ],
        )

        if user.location_id is not None:
            raise AlreadyExistsError(msg="The organization is already exist with this user.")

        await self.repository.lock_values(
            name=func.lower(name), product_pass_type_id=product_pass_type.id
        )

        is_organization_exists = await self.repository.exists(
            name__ilike=escape_like(name), product_pass_type_id=product_pass_type.id
        )
        if is_organization_exists:
            raise AlreadyExistsError(msg="Organization with this name already exists.")

        if gs1_company_prefix and await self.is_gs1_company_prefix_taken(gs1_company_prefix):
            raise AlreadyExistsError(
                msg="GS1 Company Prefix is already used by another organization."
            )

        make_transient_to_detached(product_pass_type)

        organization = await self.repository.save(
            Organization(
                name=name,
                number=number,
                gs1_company_prefix=gs1_company_prefix,
                logo=await Image.from_file(logo) if logo else None,
                product_pass_type=product_pass_type,
            ),
        )
        # left out of the INSERT when unset, so expired; reload only it
        await self.repository.session.refresh(organization, ["gs1_company_prefix"])

        roles = {
            name: Role(name=name, organization_id=organization.id, permissions=ALL_PERMISSIONS)
            for name, value in RoleEnum.organization_roles()
        }

        await self.app.services.role_service.repository.save_all(roles.values())

        location = await self.app.services.location_service.create_location(
            location_data=location_data,
            user=user,
            role=roles["owner"],
            organization=organization,
        )

        await self.app.services.user_email_token_service.send_welcome_mail(
            user, organization, frontend_url
        )

        return organization, location

    async def update_organization(
        self,
        organization_id: int,
        name: str | None,
        number: str | None,
        gs1_company_prefix: str | None,
        logo: UploadFile | None,
    ):
        organization = await self.repository.get(
            organization_id,
        )

        if not organization:
            raise NotFoundError(f"Organization with ID '{organization_id}' not found")

        if name is not None:
            name = normalize_name(name)
            if not name:
                raise BadRequestError(msg="Organization name is required.")

            await self.repository.lock_values(
                name=func.lower(name),
                product_pass_type_id=organization.product_pass_type_id,
            )

            is_organization_exists = await self.repository.exists(
                name__ilike=escape_like(name),
                product_pass_type_id=organization.product_pass_type_id,
                id__ne=organization.id,
            )

            if is_organization_exists:
                raise AlreadyExistsError(msg="Organization with this name already exists.")

        if gs1_company_prefix is not None:
            if (
                organization.gs1_company_prefix is not None
                and gs1_company_prefix != organization.gs1_company_prefix
                and await self.repository.session.scalar(
                    select(
                        exists().where(
                            AssetType.location_id == Location.id,
                            Location.organization_id == organization.id,
                        )
                    )
                )
            ):
                raise BadRequestError(
                    msg="GS1 Company Prefix can't be changed once the organization has asset types."
                )
            if (
                gs1_company_prefix != organization.gs1_company_prefix
                and await self.is_gs1_company_prefix_taken(gs1_company_prefix)
            ):
                raise AlreadyExistsError(
                    msg="GS1 Company Prefix is already used by another organization."
                )
            organization.gs1_company_prefix = gs1_company_prefix

        update_fields = {
            "name": name,
            "number": number,
            "logo": await Image.from_file(logo) if logo else None,
        }

        for field, value in update_fields.items():
            setattr(organization, field, value)

        return await self.repository.save(organization)

    async def get_organization(self, organization_id: int):
        add_location_count(self._model)
        add_user_count(self._model)
        add_role_count(self._model)
        organization_detail = await self.repository.get_one_or_none(id=organization_id)
        if not organization_detail:
            raise NotFoundError("Organization not found")
        return organization_detail

    async def delete_organization(self, organization_id: int) -> bool:
        await self.repository.delete(id=organization_id)
        return True


def setup(app, session, *args, **kwargs):
    return app.add_service(OrganizationService(app, session), session.info["session_id"])
