import pytest
from sqlalchemy import text

from app.config import get_settings
from app.database.session import (
    create_engine,
    create_session_factory,
)


@pytest.mark.asyncio
async def test_database_connection():
    settings = get_settings()
    engine = create_engine(testing=True)

    try:
        async with engine.connect() as connection:
            database = await connection.scalar(
                text("SELECT current_database()")
            )

            assert database == settings.test_postgres_db
            assert database != settings.postgres_db
            assert database.endswith("_test_db")

    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_database_session():
    engine = create_engine(testing=True)

    session_factory = create_session_factory(engine)

    try:
        async with session_factory() as session:
            database = await session.scalar(
                text("SELECT current_database()")
            )

            assert database == (
                get_settings().test_postgres_db
            )

            result = await session.scalar(
                text("SELECT 1")
            )

            assert result == 1

    finally:
        await engine.dispose()