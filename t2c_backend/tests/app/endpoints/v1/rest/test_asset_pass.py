import random
import re

import pytest
from faker import Faker
from fastapi.testclient import TestClient

from t2c_backend.utils.enums import DocumentFor


@pytest.mark.order(after="test_health.py::test_health")
def test_list_asset_pass(
    authenticated_client: TestClient, asset_pass_document_container, asset_pass_container
):
    response = authenticated_client.get("/api/v1/asset-pass")

    asset_type_name = asset_pass_document_container["asset_type_name"]
    asset_pass = next(
        item
        for item in response.json()["items"]
        if item["assetPass"]["assetType"]["name"] == asset_type_name
    )

    eu_file = asset_pass["assetType"]["typeplates"]["euFile"]
    asset_pass_document_container[DocumentFor.EuFiles]["id"] = eu_file["id"]

    asset_pass_document_container["pass_id"] = asset_pass["assetPass"]["passId"]
    asset_pass_container.update({"asset_pass": asset_pass})

    assert eu_file["name"] == asset_pass_document_container[DocumentFor.EuFiles]["name"]
    assert re.fullmatch(r"[A-Za-z0-9]{18}", asset_pass["assetPass"]["passId"])

    assert response.status_code == 200


@pytest.mark.order(after="test_list_asset_pass")
def test_list_asset_pass_with_unauthenticated_client(client: TestClient):
    response = client.get("/api/v1/asset-pass")

    assert response.status_code == 401


@pytest.mark.order(after="test_list_asset_pass_with_unauthenticated_client")
def test_get_asset_pass_instruction_manual_document(
    public_client: TestClient, asset_pass_document_container
):
    document = asset_pass_document_container[DocumentFor.InstructionManualDocuments]

    response = public_client.get(
        f"/api/v1/asset-pass/{asset_pass_document_container['pass_id']}"
        f"/document/{DocumentFor.InstructionManualDocuments}/{document['id']}"
    )

    assert response.status_code == 200
    assert response.content == document["content"]
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == f'inline; filename="{document["name"]}"'


@pytest.mark.order(after="test_get_asset_pass_instruction_manual_document")
def test_get_asset_pass_eu_file_document(public_client: TestClient, asset_pass_document_container):
    document = asset_pass_document_container[DocumentFor.EuFiles]

    response = public_client.get(
        f"/api/v1/asset-pass/{asset_pass_document_container['pass_id']}"
        f"/document/{DocumentFor.EuFiles}/{document['id']}"
    )

    assert response.status_code == 200
    assert response.content == document["content"]
    assert response.headers["content-disposition"] == f'inline; filename="{document["name"]}"'


@pytest.mark.order(after="test_get_asset_pass_eu_file_document")
def test_get_asset_pass_audit_task_document(
    public_client: TestClient, asset_pass_document_container
):
    document = asset_pass_document_container[DocumentFor.AuditTaskDocuments]

    response = public_client.get(
        f"/api/v1/asset-pass/{asset_pass_document_container['pass_id']}"
        f"/document/{DocumentFor.AuditTaskDocuments}/{document['id']}"
    )

    assert response.status_code == 200
    assert response.content == document["content"]
    assert response.headers["content-disposition"] == f'inline; filename="{document["name"]}"'


@pytest.mark.order(after="test_get_asset_pass_audit_task_document")
def test_get_asset_pass_field_specific_document(
    public_client: TestClient, asset_pass_document_container
):
    document = asset_pass_document_container[DocumentFor.AssetTypeFieldSpecificDocuments]

    response = public_client.get(
        f"/api/v1/asset-pass/{asset_pass_document_container['pass_id']}"
        f"/document/{DocumentFor.AssetTypeFieldSpecificDocuments}/{document['id']}"
    )

    assert response.status_code == 200
    assert response.content == document["content"]
    # a field document has no stored content type, it is guessed from the file name
    assert response.headers["content-type"] == "image/png"
    assert response.headers["content-disposition"] == f'inline; filename="{document["name"]}"'


@pytest.mark.order(after="test_get_asset_pass_field_specific_document")
def test_download_asset_pass_document_as_attachment(
    public_client: TestClient, asset_pass_document_container
):
    document = asset_pass_document_container[DocumentFor.InstructionManualDocuments]

    response = public_client.get(
        f"/api/v1/asset-pass/{asset_pass_document_container['pass_id']}"
        f"/document/{DocumentFor.InstructionManualDocuments}/{document['id']}",
        params={"download": True},
    )

    assert response.status_code == 200
    assert response.content == document["content"]
    assert response.headers["content-disposition"] == f'attachment; filename="{document["name"]}"'


@pytest.mark.order(after="test_download_asset_pass_document_as_attachment")
def test_get_asset_pass_document_with_fake_pass_id(
    public_client: TestClient, fake: Faker, asset_pass_document_container
):
    document = asset_pass_document_container[DocumentFor.InstructionManualDocuments]

    response = public_client.get(
        f"/api/v1/asset-pass/{fake.lexify(text='????????????')}"
        f"/document/{DocumentFor.InstructionManualDocuments}/{document['id']}"
    )

    assert response.status_code == 404


@pytest.mark.order(after="test_get_asset_pass_document_with_fake_pass_id")
def test_get_asset_pass_document_with_fake_document_id(
    public_client: TestClient, fake: Faker, asset_pass_document_container
):
    for document_for in DocumentFor:
        response = public_client.get(
            f"/api/v1/asset-pass/{asset_pass_document_container['pass_id']}"
            f"/document/{document_for}/{fake.uuid4()}"
        )

        assert response.status_code == 404, document_for


@pytest.mark.order(after="test_get_asset_pass_document_with_fake_document_id")
def test_get_asset_pass_document_from_another_document_source(
    public_client: TestClient, asset_pass_document_container
):
    for document_for in DocumentFor:
        for other_document_for in DocumentFor:
            if other_document_for == document_for:
                continue

            response = public_client.get(
                f"/api/v1/asset-pass/{asset_pass_document_container['pass_id']}"
                f"/document/{other_document_for}"
                f"/{asset_pass_document_container[document_for]['id']}"
            )

            assert response.status_code == 404, (document_for, other_document_for)


@pytest.mark.order(after="test_get_asset_pass_document_from_another_document_source")
def test_get_asset_pass_document_with_invalid_document_for(
    public_client: TestClient, fake: Faker, asset_pass_document_container
):
    document = asset_pass_document_container[DocumentFor.InstructionManualDocuments]

    response = public_client.get(
        f"/api/v1/asset-pass/{asset_pass_document_container['pass_id']}"
        f"/document/{fake.word()}/{document['id']}"
    )

    assert response.status_code == 422


@pytest.mark.order(after="test_get_asset_pass_document_with_invalid_document_for")
def test_get_asset_pass_by_id(authenticated_client: TestClient, asset_pass_container):
    asset_pass_id = asset_pass_container["asset_pass"]["assetPass"]["passId"]
    response = authenticated_client.get(f"/passport/{asset_pass_id}")

    assert response.status_code == 200


@pytest.mark.order(after="test_get_asset_pass_by_id")
def test_get_asset_pass_by_gtin_id(authenticated_client: TestClient, asset_pass_container):
    asset_pass_id = asset_pass_container["asset_pass"]["assetPass"]["passId"]
    gtin_id = asset_pass_container["asset_pass"]["assetType"]["gtin"]
    response = authenticated_client.get(f"/01/{gtin_id}/21/{asset_pass_id}")

    assert response.status_code == 200


@pytest.mark.order(after="test_get_asset_pass_by_gtin_id")
def test_get_asset_pass_by_invalid_id(authenticated_client: TestClient, asset_pass_container):
    asset_pass_id = asset_pass_container["asset_pass"]["assetPass"]["passId"]
    response = authenticated_client.get(f"/passport/{asset_pass_id + '100'}")

    assert response.status_code == 404


@pytest.mark.order(after="test_get_asset_pass_by_invalid_id")
def test_get_asset_pass_by_invalid_gtin_id(authenticated_client: TestClient, asset_pass_container):
    asset_pass_id = asset_pass_container["asset_pass"]["assetPass"]["passId"]
    gtin_id = asset_pass_container["asset_pass"]["assetType"]["gtin"]

    response = authenticated_client.get(f"/01/{gtin_id + '100'}/21/{asset_pass_id}")

    assert response.status_code == 400


@pytest.mark.order(after="test_get_asset_pass_by_invalid_gtin_id")
def test_set_organization_gs1_company_prefix(
    authenticated_client: TestClient, organization_container, asset_pass_container
):
    data = {
        "name": organization_container["name"],
        "number": organization_container["number"],
        "gs1CompanyPrefix": "".join(random.choices("0123456789", k=10)),
    }

    response = authenticated_client.put("/api/v1/organization", data=data)

    assert response.status_code == 200
    asset_pass_container["gs1_company_prefix"] = data["gs1CompanyPrefix"]


@pytest.mark.order(after="test_set_organization_gs1_company_prefix")
def test_change_organization_gs1_company_prefix_after_assets(
    authenticated_client: TestClient, organization_container
):
    response = authenticated_client.put(
        "/api/v1/organization",
        data={
            "name": organization_container["name"],
            "number": organization_container["number"],
            "gs1CompanyPrefix": "4012346",
        },
    )

    assert response.status_code == 400


@pytest.mark.order(after="test_change_organization_gs1_company_prefix_after_assets")
def test_get_asset_pass_by_company_prefix_for_gtin_asset(
    authenticated_client: TestClient, asset_pass_container
):
    asset_pass_id = asset_pass_container["asset_pass"]["assetPass"]["passId"]
    company_prefix = asset_pass_container["gs1_company_prefix"]
    assert asset_pass_container["asset_pass"]["assetType"]["gtin"]

    response = authenticated_client.get(f"/8004/{company_prefix}{asset_pass_id}")

    assert response.status_code == 404


@pytest.mark.order(after="test_get_asset_pass_by_company_prefix_for_gtin_asset")
@pytest.mark.parametrize(
    "gs1_path",
    [
        pytest.param("01/09506000140445/21/" + "A" * 21, id="serial-over-20-characters"),
        pytest.param("8004/12" + "A" * 18, id="company-prefix-under-4-digits"),
        pytest.param("10/ABC123", id="unsupported-ai"),
    ],
)
def test_get_asset_pass_with_invalid_gs1_path(authenticated_client: TestClient, gs1_path: str):
    response = authenticated_client.get(f"/{gs1_path}")

    assert response.status_code == 400
