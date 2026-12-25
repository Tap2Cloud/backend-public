from sqlalchemy import and_, or_, select

from t2c_backend.core.repository import BaseRepository
from t2c_backend.models import Role
from t2c_backend.utils.enums import Role as RoleEnum


class RoleService:
    _model = Role

    def __init__(self, app, session) -> None:
        self.app = app
        self.repository = BaseRepository(app, session, self._model)

    async def get_roles_by_organisation_id(
        self,
        organization_id: int,
    ):
        """The organization's own roles plus the built-in ones every organization shares."""
        result = await self.repository.execute(
            select(Role)
            .where(
                or_(
                    Role.organization_id == organization_id,
                    and_(
                        Role.organization_id.is_(None),
                        Role.name.in_([name for name, _ in RoleEnum.organization_roles()]),
                    ),
                )
            )
            .order_by(Role.id)
        )
        return result.scalars().all()


def setup(app, session, *args, **kwargs):
    return app.add_service(RoleService(app, session), session.info["session_id"])
