import asyncio

from sqlalchemy import text

from app.config import get_settings
from app.database.session import create_engine


async def check_database(
    *,
    testing: bool = False,
) -> None:
    settings = get_settings()
    engine = create_engine(testing=testing)

    label = "TEST" if testing else "MAIN"

    expected_database = (
        settings.test_postgres_db
        if testing
        else settings.postgres_db
    )

    try:
        async with engine.connect() as connection:
            result = await connection.execute(
                text("SELECT current_database()")
            )

            database = result.scalar_one()

            if database != expected_database:
                raise RuntimeError(
                    f"Unexpected database: {database}"
                )

            version = await connection.scalar(
                text("SHOW server_version")
            )

            print(f"[{label}] Connection successful")
            print(f"[{label}] Database: {database}")
            print(f"[{label}] PostgreSQL: {version}")

    finally:
        await engine.dispose()


async def main() -> None:
    print("Checking PostgreSQL connections...\n")

    await check_database(testing=False)

    print()

    await check_database(testing=True)

    print("\nAll database checks passed.")


if __name__ == "__main__":
    asyncio.run(main())