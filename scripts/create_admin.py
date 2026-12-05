import argparse
import asyncio
import re
from getpass import getpass

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from app.config import get_settings
from app.database.models import Employee
from app.database.session import create_engine, create_session_factory
from app.services.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, hash_password


async def run(testing: bool, login: str, name: str, encoded: str) -> None:
    expected = get_settings().get_database_url(testing=testing).database
    engine = create_engine(testing=testing)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            actual = await session.scalar(text("SELECT current_database()"))
            if actual != expected:
                raise RuntimeError("Unexpected database")
            stmt = insert(Employee).values(
                full_name=name, login=login, password_hash=encoded, role="admin",
            ).on_conflict_do_nothing(index_elements=[Employee.login]).returning(Employee.id)
            admin_id = await session.scalar(stmt)
            if admin_id is None:
                raise RuntimeError("Login already exists; no changes made.")
        print(f"Database: {actual}; administrator created: id={admin_id}, login={login}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", choices=["main", "test"], required=True)
    args = parser.parse_args()
    login = input("Login: ").strip().lower()
    name = " ".join(input("Full name: ").split())
    if not re.fullmatch(r"[a-z0-9_.-]{3,64}", login) or not 3 <= len(name) <= 200:
        parser.error("Invalid login or full name.")
    password = getpass(f"Password ({MIN_PASSWORD_LENGTH}–{MAX_PASSWORD_LENGTH} characters): ")
    if password != getpass("Repeat password: "):
        parser.error("Passwords do not match.")
    try:
        encoded = hash_password(password)
    except ValueError as exc:
        parser.error(str(exc))
    asyncio.run(run(args.db == "test", login, name, encoded))
