from sqlalchemy import Enum, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from t2c_backend.core.db import AdvancedDeclarativeBase, BigIntPrimaryKey, CommonTableAttributes
from t2c_backend.utils.enums import EmailTemplateType, Language


class EmailTemplate(BigIntPrimaryKey, CommonTableAttributes, AdvancedDeclarativeBase):
    __tablename__ = "email_templates"

    __table_args__ = (UniqueConstraint("type", "language", name="_type_language_unique"),)

    type: Mapped[EmailTemplateType] = mapped_column(Enum(EmailTemplateType), nullable=False)
    language: Mapped[Language] = mapped_column(Enum(Language), nullable=False)
    template_slug: Mapped[str] = mapped_column(Text(), nullable=False)
