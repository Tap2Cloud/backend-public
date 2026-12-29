import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from t2c_backend.core.db import Engine
from t2c_backend.utils.enums import ENVIRONMENT

logger = logging.getLogger(__name__)


async def _startup(app) -> None:
    app.database_engine = Engine(
        app.config.DATABASE_NAME,
        app.config.DATABASE_USER,
        app.config.DATABASE_PASSWORD,
        app.config.DATABASE_HOST,
        app.config.DATABASE_PORT,
        echo=app.config.ENVIRONMENT != ENVIRONMENT.PRODUCTION,
        pool_size=app.config.DATABASE_POOL_SIZE,
        max_overflow=app.config.DATABASE_MAX_OVERFLOW,
    )


async def _shutdown(app) -> None:
    pass


@asynccontextmanager
async def lifespan(app) -> AsyncIterator[None]:
    logger.info("Running app start handler.")
    await _startup(app)
    yield
    logger.info("Running app shutdown handler.")
    await _shutdown(app)
