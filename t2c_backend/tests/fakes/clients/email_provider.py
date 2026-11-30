class EmailProvider:
    def __init__(self, app=None) -> None:
        self.app = app
        self.sent_emails: list[dict] = []

    def send_email(
        self,
        to: list,
        template_slug: str,
        tags: dict,
        attachments: list = None,
        metadata: dict[str, str] | None = None,
        idempotency_key: str | None = None,
        project_id: int | None = None,
        from_name: str | None = None,
    ):
        email = {
            "to": to,
            "template_slug": template_slug,
            "tags": tags,
            "attachments": attachments,
            "metadata": metadata,
            "idempotency_key": idempotency_key,
            "project_id": project_id,
            "from_name": from_name,
        }
        self.sent_emails.append(email)
        return email


async def setup(app):
    return app.add_client(EmailProvider(app))
