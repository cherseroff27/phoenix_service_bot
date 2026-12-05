import pytest
from sqlalchemy import select, text, update

from app.config import get_settings
from app.database.models import RequestStatus, Service
from app.database.session import create_engine, create_session_factory
from app.services.initial_data import CATALOG, STATUS_ROWS, seed_initial_data
from app.services.passwords import hash_password, verify_password


def test_catalog_definition():
    assert [len(group[2]) for group in CATALOG] == [15, 12, 5]
    keys = [f"{group[0]}.{item[0]}" for group in CATALOG for item in group[2]]
    assert len(set(keys)) == len(keys) == 32


def test_status_definition():
    codes = {row[0] for row in STATUS_ROWS}
    assert len(codes) == 6
    assert sum(row[3] for row in STATUS_ROWS) == 1
    for code, _, transitions, _, terminal, _ in STATUS_ROWS:
        assert set(transitions) <= codes - {code}
        assert terminal == (not transitions)


def test_password_hashing():
    password = "example-test-password"
    encoded = hash_password(password)
    assert encoded != password
    assert encoded.startswith("$argon2id$")
    assert hash_password(password) != encoded
    assert verify_password(password, encoded)
    assert not verify_password("wrong-password", encoded)
    assert not verify_password(password, "invalid-hash")


def test_short_password_rejected():
    with pytest.raises(ValueError):
        hash_password("short")


async def test_seed_idempotency_and_preservation():
    settings = get_settings()
    engine = create_engine(testing=True)
    try:
        async with create_session_factory(engine)() as session:
            actual = await session.scalar(text("SELECT current_database()"))
            assert actual == settings.test_postgres_db
            assert actual != settings.postgres_db
            assert actual.endswith("_test_db")
            try:
                await seed_initial_data(session)
                codes = [f"{group[0]}.{item[0]}" for group in CATALOG for item in group[2]]
                assert len((await session.scalars(select(Service.code).where(Service.code.in_(codes)))).all()) == 32
                assert len((await session.scalars(select(RequestStatus.code).where(RequestStatus.code.in_([row[0] for row in STATUS_ROWS])))).all()) == 6
                await session.execute(update(Service).where(Service.code == "service.plumbing").values(price=4321, is_active=False))
                assert await seed_initial_data(session) == {"categories": 0, "services": 0, "statuses": 0}
                service = await session.scalar(select(Service).where(Service.code == "service.plumbing"))
                assert service.price == 4321
                assert not service.is_active
            finally:
                await session.rollback()
    finally:
        await engine.dispose()
