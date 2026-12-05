import argparse
import asyncio

from sqlalchemy import text

from app.config import get_settings
from app.database.session import create_engine, create_session_factory
from app.services.initial_data import seed_initial_data


async def run(testing: bool) -> None:
    expected = get_settings().get_database_url(testing=testing).database
    engine = create_engine(testing=testing)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            actual = await session.scalar(text("SELECT current_database()"))
            if actual != expected:
                raise RuntimeError("Unexpected database")
            counts = await seed_initial_data(session)
        print(f"Database: {actual}")
        print("Inserted:", counts)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", choices=["main", "test"], required=True)
    args = parser.parse_args()
    asyncio.run(run(args.db == "test"))
