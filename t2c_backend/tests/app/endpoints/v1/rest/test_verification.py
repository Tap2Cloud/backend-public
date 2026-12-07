import pytest
from faker import Faker
from fastapi.testclient import TestClient

from t2c_backend.services.user_email_token import (
    EMAIL_VERIFICATION_COOLDOWN_KEY,
    FORGOT_PASSWORD_COOLDOWN_KEY,
)
from t2c_backend.tests.utils.misc import get_sent_code

GENERATE_URL = "/api/v1/email-verification/code/generate"
VALIDATE_URL = "/api/v1/email-verification/token/validate"
VERIFY_URL = "/api/v1/email-verification/code/auth/verify"


def generate_code(client: TestClient, email: str) -> tuple[str, str]:
    """Requests a new verification code; returns the token and the code from the fake mail."""
    response = client.post(GENERATE_URL, json={"refreshExpiredToken": False, "email": email})
    assert response.status_code == 200
    return response.json()["token"], get_sent_code(client, email)


@pytest.mark.order(after="test_register.py::test_register_without_firstname_lastname")
def test_login_before_email_verification(client: TestClient, second_user_data):
    response = client.post("/api/v1/login", json=second_user_data["credentials"])

    assert response.status_code == 403
    assert response.json()["errorCode"] == "EMAIL_NOT_VERIFIED"


@pytest.mark.order(after="test_login_before_email_verification")
def test_validate_email_verification_token(client: TestClient, second_user_data):
    token, _ = generate_code(client, second_user_data["credentials"]["email"])

    response = client.post(VALIDATE_URL, json={"token": token})

    assert response.status_code == 200


@pytest.mark.order(after="test_validate_email_verification_token")
def test_validate_email_verification_token_with_invalid_token(client: TestClient, fake: Faker):
    response = client.post(VALIDATE_URL, json={"token": fake.uuid4()})

    assert response.status_code == 410


@pytest.mark.order(after="test_validate_email_verification_token_with_invalid_token")
def test_generate_email_verification_code(client: TestClient, second_user_data):
    email = second_user_data["credentials"]["email"]
    sent_emails = client.app.clients.email_provider.sent_emails
    sent_before = len(sent_emails)

    response = client.post(GENERATE_URL, json={"refreshExpiredToken": False, "email": email})

    assert response.status_code == 200
    assert "token" in response.json()
    assert len(sent_emails) == sent_before + 1
    assert sent_emails[-1]["to"] == [email]
    assert "code" in sent_emails[-1]["tags"]


@pytest.mark.order(after="test_generate_email_verification_code")
def test_generate_email_verification_code_during_cooldown(client: TestClient, second_user_data):
    email = second_user_data["credentials"]["email"]
    token, _ = generate_code(client, email)

    response = client.post(GENERATE_URL, json={"refreshExpiredToken": False, "email": email})

    assert response.status_code == 429
    assert response.json()["errors"][0]["token"] == token


@pytest.mark.order(after="test_generate_email_verification_code_during_cooldown")
def test_generate_email_verification_code_with_token(
    client: TestClient, redis_client, second_user_data
):
    email = second_user_data["credentials"]["email"]
    token, _ = generate_code(client, email)
    redis_client.delete(EMAIL_VERIFICATION_COOLDOWN_KEY.format(email=email))

    response = client.post(GENERATE_URL, json={"refreshExpiredToken": False, "token": token})

    assert response.status_code == 200
    assert response.json()["token"] == token


@pytest.mark.order(after="test_generate_email_verification_code_with_token")
def test_generate_email_verification_code_with_unregistered_email(client: TestClient, fake: Faker):
    response = client.post(GENERATE_URL, json={"refreshExpiredToken": False, "email": fake.email()})

    assert response.status_code == 404


@pytest.mark.order(after="test_generate_email_verification_code_with_unregistered_email")
def test_generate_email_verification_code_without_email_and_token(client: TestClient):
    response = client.post(GENERATE_URL, json={"refreshExpiredToken": False})

    assert response.status_code == 422


@pytest.mark.order(after="test_generate_email_verification_code_without_email_and_token")
def test_verify_email_code_with_wrong_code(client: TestClient, second_user_data):
    token, code = generate_code(client, second_user_data["credentials"]["email"])
    wrong_code = f"{(int(code) + 1) % 1_000_000:06d}"

    response = client.post(VERIFY_URL, json={"token": token, "code": wrong_code})

    assert response.status_code == 400


@pytest.mark.order(after="test_verify_email_code_with_wrong_code")
def test_verify_email_code_with_invalid_token(client: TestClient, fake: Faker):
    response = client.post(VERIFY_URL, json={"token": fake.uuid4(), "code": "123456"})

    assert response.status_code == 410


@pytest.mark.order(after="test_verify_email_code_with_invalid_token")
def test_verify_email_code(client: TestClient, second_user_data):
    token, code = generate_code(client, second_user_data["credentials"]["email"])

    response = client.post(VERIFY_URL, json={"token": token, "code": code})
    assert response.status_code == 200

    response = client.post(VERIFY_URL, json={"token": token, "code": code})
    assert response.status_code == 409

    response = client.post(VALIDATE_URL, json={"token": token})
    assert response.status_code == 409


@pytest.mark.order(after="test_verify_email_code")
def test_generate_email_verification_code_after_verified(client: TestClient, second_user_data):
    response = client.post(
        GENERATE_URL,
        json={"refreshExpiredToken": False, "email": second_user_data["credentials"]["email"]},
    )

    assert response.status_code == 409


FORGOT_PASSWORD_GENERATE_URL = "/api/v1/forgot-password/code/generate"
FORGOT_PASSWORD_VERIFY_URL = "/api/v1/forgot-password/code/auth/verify"
RESET_PASSWORD_URL = "/api/v1/user/password/reset"


def generate_forgot_password_code(client: TestClient, email: str) -> str:
    """Requests a new forgot password code; returns the code from the fake mail."""
    response = client.post(FORGOT_PASSWORD_GENERATE_URL, json={"email": email})
    assert response.status_code == 200
    return get_sent_code(client, email)


@pytest.mark.order(after="test_generate_email_verification_code_after_verified")
def test_generate_forgot_password_code(client: TestClient, second_user_data):
    email = second_user_data["credentials"]["email"]
    sent_emails = client.app.clients.email_provider.sent_emails
    sent_before = len(sent_emails)

    response = client.post(FORGOT_PASSWORD_GENERATE_URL, json={"email": email})

    assert response.status_code == 200
    assert len(sent_emails) == sent_before + 1
    assert sent_emails[-1]["to"] == [email]
    assert "code" in sent_emails[-1]["tags"]


@pytest.mark.order(after="test_generate_forgot_password_code")
def test_generate_forgot_password_code_during_cooldown(client: TestClient, second_user_data):
    email = second_user_data["credentials"]["email"]
    generate_forgot_password_code(client, email)

    response = client.post(FORGOT_PASSWORD_GENERATE_URL, json={"email": email})

    assert response.status_code == 429


@pytest.mark.order(after="test_generate_forgot_password_code_during_cooldown")
def test_generate_forgot_password_code_with_unregistered_email(client: TestClient, fake: Faker):
    response = client.post(FORGOT_PASSWORD_GENERATE_URL, json={"email": fake.email()})

    assert response.status_code == 404


@pytest.mark.order(after="test_generate_forgot_password_code_with_unregistered_email")
def test_verify_forgot_password_code_with_wrong_code(client: TestClient, second_user_data):
    email = second_user_data["credentials"]["email"]
    code = generate_forgot_password_code(client, email)
    wrong_code = f"{(int(code) + 1) % 1_000_000:06d}"

    response = client.post(FORGOT_PASSWORD_VERIFY_URL, json={"email": email, "code": wrong_code})

    assert response.status_code == 400


@pytest.mark.order(after="test_verify_forgot_password_code_with_wrong_code")
def test_verify_forgot_password_code(client: TestClient, second_user_data):
    email = second_user_data["credentials"]["email"]
    code = generate_forgot_password_code(client, email)

    response = client.post(FORGOT_PASSWORD_VERIFY_URL, json={"email": email, "code": code})

    assert response.status_code == 200
    assert response.json()["resetToken"]


@pytest.mark.order(after="test_verify_forgot_password_code")
def test_verify_forgot_password_code_after_max_attempts(client: TestClient, second_user_data):
    email = second_user_data["credentials"]["email"]
    code = generate_forgot_password_code(client, email)
    wrong_code = f"{(int(code) + 1) % 1_000_000:06d}"

    for _ in range(client.app.config.USER_EMAIL_CODE_MAX_ATTEMPTS):
        response = client.post(
            FORGOT_PASSWORD_VERIFY_URL, json={"email": email, "code": wrong_code}
        )
        assert response.status_code == 400

    # the right code no longer works once the attempts are used up
    response = client.post(FORGOT_PASSWORD_VERIFY_URL, json={"email": email, "code": code})

    assert response.status_code == 429


@pytest.mark.order(after="test_verify_forgot_password_code_after_max_attempts")
def test_reset_password_with_invalid_token(client: TestClient, fake: Faker, second_user_data):
    response = client.post(
        RESET_PASSWORD_URL,
        json={"resetToken": fake.uuid4(), "password": second_user_data["credentials"]["password"]},
    )

    assert response.status_code == 400


@pytest.mark.order(after="test_reset_password_with_invalid_token")
def test_reset_password_with_short_password(client: TestClient, fake: Faker):
    response = client.post(
        RESET_PASSWORD_URL, json={"resetToken": fake.uuid4(), "password": "Short1!"}
    )

    assert response.status_code == 422


@pytest.mark.order(after="test_reset_password_with_short_password")
def test_reset_password(client: TestClient, second_user_data):
    email = second_user_data["credentials"]["email"]
    # reset to the same password, so second_user_client keeps working in later tests
    password = second_user_data["credentials"]["password"]
    code = generate_forgot_password_code(client, email)
    response = client.post(FORGOT_PASSWORD_VERIFY_URL, json={"email": email, "code": code})
    reset_token = response.json()["resetToken"]

    response = client.post(
        RESET_PASSWORD_URL, json={"resetToken": reset_token, "password": password}
    )
    assert response.status_code == 200

    response = client.post(
        RESET_PASSWORD_URL, json={"resetToken": reset_token, "password": password}
    )
    assert response.status_code == 400

    response = client.post("/api/v1/login", json=second_user_data["credentials"])
    assert response.status_code == 200


@pytest.mark.order(after="test_reset_password")
def test_verify_forgot_password_code_daily_failure_limit(client: TestClient, second_user_data):
    email = second_user_data["credentials"]["email"]

    for _ in range(client.app.config.USER_EMAIL_CODE_MAX_DAILY_FAILURES):
        response = client.post(FORGOT_PASSWORD_VERIFY_URL, json={"email": email, "code": "000000"})
        assert response.status_code == 400

    response = client.post(FORGOT_PASSWORD_VERIFY_URL, json={"email": email, "code": "000000"})
    assert response.status_code == 429
    assert response.json()["msg"] == "Too many wrong codes, please try again later"
    assert response.json()["errorCode"] == "EMAIL_LIMIT_REACHED"

    # a blocked email can't request a new code either
    response = client.post(FORGOT_PASSWORD_GENERATE_URL, json={"email": email})
    assert response.status_code == 429
    assert response.json()["msg"] == "Too many wrong codes, please try again later"
    assert response.json()["errorCode"] == "EMAIL_LIMIT_REACHED"


@pytest.mark.order(after="test_verify_forgot_password_code_daily_failure_limit")
def test_generate_forgot_password_code_daily_mail_limit(
    client: TestClient, redis_client, second_user_data
):
    email = second_user_data["credentials"]["email"]

    for _ in range(client.app.config.USER_EMAIL_CODE_MAX_DAILY_MAILS):
        generate_forgot_password_code(client, email)
        # skip the resend cooldown so the next request counts toward the daily limit
        redis_client.delete(FORGOT_PASSWORD_COOLDOWN_KEY.format(email=email))

    response = client.post(FORGOT_PASSWORD_GENERATE_URL, json={"email": email})
    assert response.status_code == 429
    assert response.json()["msg"] == "Too many codes requested, please try again later"
    assert response.json()["errorCode"] == "EMAIL_LIMIT_REACHED"
