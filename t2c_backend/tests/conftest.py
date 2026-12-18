import asyncio
import random
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from typing import Any

import alembic.config
import pytest
import redis
from faker import Faker
from fastapi.testclient import TestClient

import t2c_backend.main as t2c_main
from t2c_backend.main import CustomFastAPI
from t2c_backend.services.user_email_token import (
    EMAIL_VERIFICATION_COOLDOWN_KEY,
    EMAIL_VERIFICATION_KEY,
    FORGOT_PASSWORD_COOLDOWN_KEY,
    FORGOT_PASSWORD_KEY,
)
from t2c_backend.tests.utils.misc import Pagination
from t2c_backend.utils.enums import (
    AssetStatus,
    AuditTaskStatus,
    InputType,
    ServiceTypes,
    TaskType,
)
from t2c_backend.utils.misc import gtin_check_digit

# Clients are created when `app` is first accessed, so the fake email client has to replace
# the real one in initial_clients before that. The real Lettr client is then never created.
t2c_main.initial_clients[t2c_main.initial_clients.index("t2c_backend.clients.email_provider")] = (
    "t2c_backend.tests.fakes.clients.email_provider"
)
app = t2c_main.app

# Run celery tasks inline instead of sending them to the broker, so the mail tasks
# call the fake email client and no broker or worker is needed.
app.clients.celery_app.celery.conf.update(task_always_eager=True, task_eager_propagates=True)


@pytest.fixture(scope="session")
def fake() -> Faker:
    return Faker(locale="fr_FR")


@pytest.fixture(scope="function")
def gtin() -> str:
    first13 = "".join(random.choices("0123456789", k=13))
    return f"{first13}{gtin_check_digit(first13)}"


@pytest.fixture(scope="session")
def user_data_factory(fake: Faker):
    def _create_user() -> dict[str, dict[str, str]]:
        return {
            "credentials": {
                "email": fake.email(),
                "password": fake.password(
                    length=16,
                    special_chars=True,
                    digits=True,
                    upper_case=True,
                    lower_case=True,
                ),
            },
            "basics": {
                "firstName": fake.first_name(),
                "lastName": fake.last_name(),
                "language": "en",
            },
        }

    return _create_user


@pytest.fixture(scope="session")
def user_data(user_data_factory) -> dict[str, dict[str, str]]:
    return user_data_factory()


@pytest.fixture(scope="session")
def second_user_data(user_data_factory):
    return user_data_factory()


@pytest.fixture(scope="session")
def redis_client() -> redis.Redis:
    """Sync client on the same Redis the app uses, for test setup and cleanup."""
    return redis.Redis.from_url(app.config.REDIS_URL)


@pytest.fixture(autouse=True)
def clear_email_code_keys(redis_client, user_data, second_user_data):
    """Deletes the test users' email code keys from Redis after every test."""
    yield
    keys = []
    for email in (user_data["credentials"]["email"], second_user_data["credentials"]["email"]):
        for code_key, cooldown_key in (
            (EMAIL_VERIFICATION_KEY, EMAIL_VERIFICATION_COOLDOWN_KEY),
            (FORGOT_PASSWORD_KEY, FORGOT_PASSWORD_COOLDOWN_KEY),
        ):
            key = code_key.format(email=email)
            keys += [key, f"{key}:sent", f"{key}:failures", cooldown_key.format(email=email)]
    redis_client.delete(*keys)


@pytest.fixture(autouse=True)
def clear_gs1_rate_limit(redis_client):
    """Resets the GS1 resolver's 10/minute limit before every test, since all test
    clients share one counter and it survives between runs."""
    keys = list(redis_client.scan_iter(match="*waygate:ratelimit:GET:/{gs1Path:path}:testclient/*"))
    if keys:
        redis_client.delete(*keys)


@pytest.fixture(scope="function")
def location(fake: Faker) -> dict[str, str]:
    return {
        "city": fake.city(),
        "country": fake.country(),
    }


@pytest.fixture(scope="function")
def organization(fake: Faker) -> dict[str, str]:
    return {
        "name": fake.company(),
        "number": fake.phone_number(),
    }


@pytest.fixture(scope="session")
def organization_container():
    return {}


@pytest.fixture(scope="session")
def database_migration() -> None:
    alembic_args = [
        "--raiseerr",
        "upgrade",
        "head",
    ]
    alembic.config.main(argv=alembic_args)


def _build_app() -> CustomFastAPI:
    """Build a fresh app instance.

    Each test client gets its own app (and therefore its own waygate engine),
    mirroring production where every worker process is a separate instance with
    its own engine and event loop. Sharing a single app across two ``TestClient``
    contexts starts/stops the same engine on two different event loops, so at
    teardown ``waygate_engine.stop()`` awaits the global-config-listener task
    from another loop and raises
    ``RuntimeError: ... got Future ... attached to a different loop``.
    """
    return asyncio.run(CustomFastAPI.create())


@pytest.fixture(scope="session")
def client(database_migration) -> Generator:
    """Return the (unauthenticated) test client."""
    with TestClient(_build_app()) as c:
        yield c


@pytest.fixture(scope="session")
def authenticated_client(database_migration, user_data) -> Generator:
    """Return the authenticated test client."""
    with TestClient(_build_app()) as c:
        r = c.post("/api/v1/login", json=user_data["credentials"])
        c.headers.update({"Authorization": f"Bearer {r.json()['access_token']}"})
        yield c


@pytest.fixture(scope="function")
def second_user_client(authenticated_client, second_user_data) -> Generator:
    """Return the session client authenticated as the second user."""
    authorization = authenticated_client.headers["Authorization"]
    try:
        response = authenticated_client.post(
            "/api/v1/login",
            json=second_user_data["credentials"],
        )
        assert response.status_code == 200
        token = response.json()["access_token"]
        authenticated_client.headers["Authorization"] = f"Bearer {token}"
        yield authenticated_client
    finally:
        authenticated_client.headers["Authorization"] = authorization


@pytest.fixture(scope="function")
def public_client(authenticated_client) -> Generator:
    """Return a client without an Authorization header, for routes that need no token.

    Entering a TestClient runs the app lifespan, which rebuilds app.database_engine on
    the entering client's event loop, so only the client that entered last can talk to
    the database. Public routes are therefore exercised by dropping the header from the
    authenticated client for the duration of a single test instead of by building a
    second client.
    """
    authorization = authenticated_client.headers["Authorization"]
    try:
        del authenticated_client.headers["Authorization"]
        yield authenticated_client
    finally:
        authenticated_client.headers["Authorization"] = authorization


@pytest.fixture(scope="session")
def asset_type_category_group_container():
    return {}


@pytest.fixture(scope="session")
def asset_type_category_mapping_container():
    return {}


@pytest.fixture(scope="session")
def product_pass_type_container():
    return {}


@pytest.fixture(scope="session")
def asset_type_category_field_options(fake: Faker) -> list[dict[str, str]]:
    return [
        {"optionLabel": fake.name(), "optionId": f"{fake.random_int()}"},
        {"optionLabel": fake.name(), "optionId": f"{fake.random_int()}"},
    ]


@pytest.fixture(scope="function")
def asset_type_category_field(fake: Faker) -> dict[str, str | bool | int | InputType | list[Any]]:
    return {
        "fieldName": fake.name(),
        "fieldPlaceHolder": fake.name(),
        "fieldDisplayName": fake.name(),
        "fieldIsRequired": True,
        "fieldOrder": fake.random_int(min=1),
        "fieldType": InputType.text,
        "fieldGroupId": fake.random_int(min=1, max=7),
        "options": [],
    }


@pytest.fixture(scope="function")
def asset_type_category_fields(fake: Faker) -> list[dict]:
    return [
        {
            "fieldName": fake.name(),
            "fieldPlaceHolder": fake.name(),
            "fieldDisplayName": fake.name(),
            "fieldIsRequired": True,
            "fieldOrder": fake.random_int(min=1),
            "fieldType": InputType.text,
            "fieldGroupId": fake.random_int(min=1, max=7),
            "options": [],
        },
        {
            "fieldName": fake.name(),
            "fieldPlaceHolder": fake.name(),
            "fieldDisplayName": fake.name(),
            "fieldIsRequired": fake.boolean(),
            "fieldOrder": fake.random_int(min=1),
            "fieldType": InputType.text,
            "fieldGroupId": fake.random_int(min=1, max=7),
            "options": [],
        },
    ]


@pytest.fixture(scope="function")
def asset_type_category(fake: Faker) -> dict[str, str]:
    return {"name": fake.name(), "hasTypeplates": fake.boolean()}


@pytest.fixture(scope="session")
def asset_type_category_detail_container(fake: Faker) -> dict[str, str]:
    return {}


@pytest.fixture(scope="session")
def asset_type_field_options(fake: Faker) -> list[dict[str, str]]:
    return [
        {"optionId": f"{fake.random_int()}"},
    ]


@pytest.fixture(scope="session")
def asset_type_field(fake: Faker) -> dict[str, str | list[Any] | InputType]:
    return {
        "fieldId": fake.random_int(),
        "responseValue": fake.name(),
        "assetTypeFieldOptions": [],
    }


@pytest.fixture(scope="session")
def asset_type(fake: Faker) -> dict[str, str]:
    return {
        "name": fake.name(),
        "videoTitle": fake.name(),
        "videoLinks": fake.name(),
        "webLink": fake.name(),
        "webLinkTitle": fake.name(),
        "description": fake.name(),
        "weight": fake.random_int(),
        "manufacturer": fake.name(),
        "gtin": "09506000140445",
    }


@pytest.fixture(scope="function")
def updated_asset_type(fake: Faker) -> dict[str, str]:
    return {
        "name": fake.name(),
        "videoTitle": fake.name(),
        "videoLinks": fake.name(),
        "webLink": fake.name(),
        "webLinkTitle": fake.name(),
        "description": fake.name(),
        "weight": fake.random_int(),
        "manufacturer": fake.name(),
        "gtin": "09506000140445",
    }


@pytest.fixture(scope="session")
def asset(fake: Faker) -> dict[str, int]:
    return {
        "location": fake.random_number(fix_len=True),
        "assetId": f"{fake.random_number(fix_len=True)}",
        "manufacturingDate": int(fake.date_time(tzinfo=UTC).timestamp()),
        "status": fake.name(),
        "serialNo": f"{fake.random_number(fix_len=True)}",
        "economicOperator": fake.name(),
        "assetType": fake.random_number(fix_len=True),
        "services": [],
        "deviceId": fake.uuid4(),
    }


@pytest.fixture(scope="function")
def update_asset(fake: Faker) -> dict:
    return {
        "location": fake.random_number(fix_len=True),
        "assetId": f"{fake.random_number(fix_len=True)}",
        "manufacturingDate": int(fake.date_time(tzinfo=UTC).timestamp()),
        "status": random.choice(list(AssetStatus)),
        "serialNo": f"{fake.random_number(fix_len=True)}",
        "economicOperator": fake.name(),
        "assetType": fake.random_number(fix_len=True),
    }


@pytest.fixture(scope="session")
def typeplate_details(fake: Faker) -> dict[str, str]:
    return {
        "testResults": fake.name(),
        "euId": fake.name(),
        "carbonFootprintLabel": fake.name(),
    }


@pytest.fixture(scope="session")
def typeplate_container() -> dict[str, str]:
    return {}


@pytest.fixture(scope="session")
def typeplate_images() -> dict[str, str]:
    return {}


@pytest.fixture(scope="session")
def container():
    return {}


@pytest.fixture(scope="session")
def asset_type_container():
    return {}


@pytest.fixture(scope="session")
def asset_container():
    return {}


@pytest.fixture(scope="function")
def asset_service(fake: Faker):
    service_date = int(
        fake.date_time_between(start_date="+1d", end_date="+365d", tzinfo=UTC).timestamp()
    )
    return {
        "serviceName": fake.name(),
        "serviceProviderName": fake.name(),
        "contact": fake.phone_number(),
        "expireDate": service_date + 3600 * 24,
        "serviceDate": service_date,
        "serviceType": ServiceTypes.basic,
        "web": fake.url(),
        "email": fake.email(),
    }


@pytest.fixture(scope="session")
def service_container():
    return []


@pytest.fixture(scope="session")
def display_asset_container():
    return {}


@pytest.fixture(scope="session")
def asset_usage_session_container():
    return {}


@pytest.fixture(scope="function")
def audit_task(fake: Faker) -> dict[str, str | AuditTaskStatus]:
    return {
        "taskName": fake.word(),
        "taskType": random.choice(list(TaskType)),
        "status": random.choice(list(AuditTaskStatus)),
        "performedByOrg": fake.word(),
        "roleOfOrg": fake.word(),
        "firstName": fake.first_name(),
        "lastName": fake.last_name(),
    }


@pytest.fixture(scope="session")
def audit_task_container():
    return []


@pytest.fixture(scope="session")
def audit(fake: Faker) -> dict[str, int | list[Any]]:
    now = datetime.now(UTC)
    return {
        "inspectionDate": int(now.timestamp()),
        "validUntil": int((now + timedelta(days=random.randint(1, 60))).timestamp()),
        "auditTasks": [],
    }


@pytest.fixture(scope="session")
def audit_container():
    return []


@pytest.fixture(scope="session")
def asset_type_with_documents_container():
    return {}


@pytest.fixture(scope="session")
def asset_pass_document_container():
    return {}


@pytest.fixture(scope="session")
def create_pagination(fake: Faker):
    page_size = fake.random_int(1, 10)
    page = fake.random_int(1, 1)

    return Pagination(pagesize=page_size, page=page)


@pytest.fixture(scope="function")
def invalid_id(fake: Faker):
    return fake.random_int(min=10_00_001, max=20_00_000)


@pytest.fixture(scope="function")
def word_to_search(fake: Faker):
    return fake.domain_name()


@pytest.fixture(scope="function")
def organization_role(fake: Faker):
    return {
        "name": fake.first_name(),
        "permissions": [
            fake.last_name(),
        ],
    }


@pytest.fixture(scope="session")
def asset_pass_container():
    return {}
