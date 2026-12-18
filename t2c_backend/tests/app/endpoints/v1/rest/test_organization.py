import json
import random

import pytest
from faker import Faker
from fastapi.testclient import TestClient


@pytest.mark.order(after="test_product_pass_type.py::test_get_product_pass_type")
def test_create_organization_with_location(
    authenticated_client: TestClient,
    fake: Faker,
    location,
    organization,
    container,
    product_pass_type_container,
    user_data,
):
    response = authenticated_client.post(
        "/api/v1/organization",
        data={
            **organization,
            "productPassType": json.dumps(
                random.choice(product_pass_type_container["product_pass_types"])
            ),
            "location": json.dumps(location),
        },
        files=[("logo", ("file", fake.image(), "application/octet-stream"))],
    )
    container["location"] = response.json()
    container["organization_id"] = response.json()["id"]

    assert response.status_code == 200

    mail = authenticated_client.app.clients.email_provider.sent_emails[-1]
    assert mail["to"] == [user_data["credentials"]["email"]]
    assert mail["tags"]["company_name"] == organization["name"]


@pytest.mark.order(after="test_create_organization_with_location")
def test_create_organization_with_location_for_second_user(
    second_user_client: TestClient,
    fake: Faker,
    location,
    organization,
    container,
    product_pass_type_container,
):
    response = second_user_client.post(
        "/api/v1/organization",
        data={
            **organization,
            "productPassType": json.dumps(
                random.choice(product_pass_type_container["product_pass_types"])
            ),
            "location": json.dumps(location),
        },
        files=[("logo", ("file", fake.image(), "application/octet-stream"))],
    )

    container["second_location"] = response.json()
    container["second_organization_id"] = response.json()["id"]

    assert response.status_code == 200


@pytest.mark.order(after="test_create_organization_with_location_for_second_user")
def test_create_organization_without_location(
    authenticated_client: TestClient, organization
) -> None:
    response = authenticated_client.post(
        "/api/v1/organization",
        json={"organization": organization},
    )

    assert response.status_code == 422


@pytest.mark.order(after="test_create_organization_without_location")
def test_create_organization_with_location_only(authenticated_client: TestClient, location) -> None:
    response = authenticated_client.post(
        "/api/v1/organization",
        json={"location": location},
    )

    assert response.status_code == 422


@pytest.mark.order(after="test_create_organization_with_location_only")
def test_create_organization_without_organization_name_only(
    authenticated_client: TestClient, location, organization
) -> None:
    response = authenticated_client.post(
        "/api/v1/organization",
        json={
            "location": location,
            "organization": {
                "number": organization["number"],
            },
        },
    )

    assert response.status_code == 422


@pytest.mark.order(after="test_create_organization_without_organization_name_only")
def test_create_organization_with_unauthenticated_client(
    client: TestClient, location, organization
) -> None:
    response = client.post(
        "/api/v1/organization",
        json={"organization": organization, "location": location},
    )

    assert response.status_code == 401


@pytest.mark.order(after="test_create_organization_with_unauthenticated_client")
def test_get_organization_roles(authenticated_client: TestClient):
    response = authenticated_client.get("/api/v1/organization/roles")

    assert response.status_code == 200


@pytest.mark.order(after="test_get_organization_roles")
def test_get_organization_roles_with_unauthenticated_client(client: TestClient):
    response = client.get(
        "/api/v1/organization/roles",
    )

    assert response.status_code == 401


@pytest.mark.order(after="test_get_organization_roles_with_unauthenticated_client")
def test_get_organization(authenticated_client: TestClient, organization_container):
    response = authenticated_client.get(
        "/api/v1/organization",
    )

    assert response.status_code == 200
    organization_container.update(**response.json())


@pytest.mark.order(after="test_get_organization")
def test_get_organization_with_unauthenticated_client(client: TestClient):
    response = client.get(
        "/api/v1/organization",
    )

    assert response.status_code == 401


@pytest.mark.order(after="test_get_organization_with_unauthenticated_client")
def test_update_organization_with_id(
    authenticated_client: TestClient, organization_container, organization
):
    response = authenticated_client.put(
        "/api/v1/organization",
        data={**organization, "logo": None},
    )

    assert response.status_code == 200
    assert response.json()["name"] != organization_container["name"]
    organization_container.update(response.json())


@pytest.mark.order(after="test_update_organization_with_id")
def test_update_organization_duplicate_name_for_second_user(
    authenticated_client: TestClient, second_user_data, organization, organization_container
):
    login_response = authenticated_client.post(
        "/api/v1/login", json=second_user_data["credentials"]
    )
    updated_organization_name = organization_container["name"]

    response = authenticated_client.put(
        "/api/v1/organization",
        data={
            **organization,
            "name": updated_organization_name,
            "logo": None,
        },
        headers={"Authorization": f"Bearer {login_response.json()['access_token']}"},
    )
    assert response.status_code == 409


@pytest.mark.order(after="test_update_organization_with_id")
def test_update_organization_with_unauthenticated_client(client: TestClient, organization):
    response = client.put(
        "/api/v1/organization",
        data={**organization, "logo": None},
    )

    assert response.status_code == 401


@pytest.mark.order(after="test_update_organization_with_unauthenticated_client")
@pytest.mark.parametrize("gs1_company_prefix", ["123", "12ab", "1234567890123"])
def test_update_organization_with_invalid_gs1_company_prefix(
    authenticated_client: TestClient, organization, gs1_company_prefix: str
):
    response = authenticated_client.put(
        "/api/v1/organization",
        data={**organization, "gs1CompanyPrefix": gs1_company_prefix, "logo": None},
    )

    assert response.status_code == 422


@pytest.mark.order(after="test_update_organization_with_unauthenticated_client")
def test_create_organization_role(authenticated_client: TestClient, organization_role):
    response = authenticated_client.post(
        "/api/v1/organization/roles",
        json=organization_role,
    )
    assert response.status_code == 200


@pytest.mark.order(after="test_create_organization_role")
def test_create_organization_role_with_unauthenticated_client(
    client: TestClient, organization_role
):
    response = client.post(
        "/api/v1/organization/roles",
        json=organization_role,
    )
    assert response.status_code == 401
