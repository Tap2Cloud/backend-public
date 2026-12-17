from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile

from t2c_backend.core.security import JWTAPIAccessTokenBearer
from t2c_backend.schemas.v1.location import Location, LocationCreateRequest
from t2c_backend.schemas.v1.organization import (
    OrganizationDetails,
    UpdateOrganizationResponse,
)
from t2c_backend.schemas.v1.product_pass_type import ProductPassType
from t2c_backend.schemas.v1.role import RoleBase, RoleCreate
from t2c_backend.schemas.v1.token import AccessToken
from t2c_backend.services import get_services
from t2c_backend.utils.errors import UnAuthorizedError
from t2c_backend.utils.misc import (
    DictContainer,
    datetime_to_epoch,
    form_json,
    get_frontend_url,
    parse_form_model,
)

router = APIRouter()


@router.post(
    "/organization", operation_id="create organization", response_model=Location, status_code=200
)
async def create_organization_with_location(
    request: Request,
    name: str = Form(...),
    number: str | None = Form(...),
    gs1_company_prefix: str | None = Form(None, alias="gs1CompanyPrefix", pattern=r"^[0-9]{4,12}$"),
    product_pass_type: str | UploadFile = form_json(ProductPassType, alias="productPassType"),
    logo: UploadFile | None = File(None),
    location: str | UploadFile = form_json(LocationCreateRequest),
    token: AccessToken = Depends(JWTAPIAccessTokenBearer()),
    services: DictContainer = Depends(get_services),
):
    product_pass_type = parse_form_model(ProductPassType, product_pass_type, "productPassType")
    location = parse_form_model(LocationCreateRequest, location, "location")
    frontend_url = get_frontend_url(request)
    (
        org,
        location,
    ) = await services.organization_service.create_organization_with_location(
        name=name,
        number=number,
        gs1_company_prefix=gs1_company_prefix,
        product_pass_type=ProductPassType.to_orm(product_pass_type),
        logo=logo,
        location_data=location,
        user_id=token.user_id,
        frontend_url=frontend_url,
    )

    return Location.convert(location=location, organization=org)


@router.put(
    "/organization",
    operation_id="update organization",
    response_model=UpdateOrganizationResponse,
    status_code=200,
)
async def update_organization(
    name: str = Form(...),
    number: str | None = Form(...),
    gs1_company_prefix: str | None = Form(None, alias="gs1CompanyPrefix", pattern=r"^[0-9]{4,12}$"),
    logo: UploadFile = File(None),
    token: AccessToken = Depends(
        JWTAPIAccessTokenBearer(permissions={"organization_update": True})
    ),
    services: DictContainer = Depends(get_services),
):
    organization = await services.organization_service.update_organization(
        token.organization_id,
        name=name,
        number=number,
        gs1_company_prefix=gs1_company_prefix,
        logo=logo,
    )

    return UpdateOrganizationResponse(
        id=organization.id,
        name=organization.name,
        number=organization.number,
        gs1CompanyPrefix=organization.gs1_company_prefix,
        logo=organization.logo.get_string() if organization.logo else None,
        createdAt=datetime_to_epoch(organization.created_at),
    )


@router.get(
    "/organization/roles",
    operation_id="get organization roles",
    response_model=list[RoleBase],
    status_code=200,
)
async def get_organization_roles(
    token: AccessToken = Depends(JWTAPIAccessTokenBearer(permissions={"get_role": True})),
    services: DictContainer = Depends(get_services),
):
    if token.organization_id is None:
        raise UnAuthorizedError(msg="Unauthorized to get roles.")

    roles = await services.role_service.get_roles_by_organisation_id(
        organization_id=token.organization_id,
    )

    return RoleBase.convert(roles=roles)


@router.post(
    "/organization/roles",
    operation_id="create organizations roles",
    response_model=RoleBase,
    status_code=200,
)
async def create_organization_roles(
    role_data: RoleCreate,
    token: AccessToken = Depends(JWTAPIAccessTokenBearer(permissions={"create_role": True})),
    services: DictContainer = Depends(get_services),
):
    if token.organization_id is None:
        raise UnAuthorizedError(msg="Unauthorized to create role.")

    role = await services.role_service.create_role_by_organisation_id(
        organization_id=token.organization_id,
        role_data=role_data,
    )

    return RoleBase.convert_(role=role)


@router.delete("/organization", operation_id="delete organization", status_code=200)
async def delete_organization_handler(
    token: AccessToken = Depends(
        JWTAPIAccessTokenBearer(permissions={"organization_delete": True})
    ),
    services: DictContainer = Depends(get_services),
):
    await services.organization_service.delete_organization(token.organization_id)
    return Response(status_code=200)


@router.get(
    "/organization",
    operation_id="get organization details",
    response_model=OrganizationDetails,
    status_code=200,
)
async def get_organization_details(
    token: AccessToken = Depends(JWTAPIAccessTokenBearer(permissions={"organization_read": True})),
    services: DictContainer = Depends(get_services),
):
    organization_details = await services.organization_service.get_organization(
        token.organization_id
    )
    return OrganizationDetails.from_model(organization_details)
