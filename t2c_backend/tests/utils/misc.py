from pydantic import BaseModel


class Pagination(BaseModel):
    page: int
    pagesize: int


def get_sent_code(client, email: str) -> str:
    for mail in reversed(client.app.clients.email_provider.sent_emails):
        if mail["to"] == [email] and "code" in mail["tags"]:
            return mail["tags"]["code"]
    raise AssertionError(f"No code mail sent to {email}")
