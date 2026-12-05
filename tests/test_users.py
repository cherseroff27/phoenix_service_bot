from uuid import uuid4

import pytest
from sqlalchemy import text

from app.config import get_settings
from app.database.session import create_engine, create_session_factory
from app.services.users import get_user, save_profile, validate_contact, validate_full_name, validate_phone


def test_valid_full_name():
    assert validate_full_name(' Иванов  Иван Иванович ') == 'Иванов Иван Иванович'
    assert validate_full_name('Анна Смирнова-Иванова') == 'Анна Смирнова-Иванова'


def test_invalid_full_name():
    for value in ('', 'Иван', 'Иванов 123', 'Иванов ---'):
        with pytest.raises(ValueError):
            validate_full_name(value)


def test_valid_manual_phone():
    assert validate_phone('79901234567') == '79901234567'


def test_invalid_manual_phone():
    for value in ('89901234567', '+79901234567', '7990123456', '7abcdefghij', '7１２３４５６７８９０'):
        with pytest.raises(ValueError):
            validate_phone(value)


def test_own_contact():
    assert validate_contact('+7 (990) 123-45-67', 123, 123) == '79901234567'


def test_foreign_or_unverified_contact():
    for user_id in (None, 456):
        with pytest.raises(ValueError):
            validate_contact('79901234567', user_id, 123)


async def test_profile_creation_repeat_and_edit():
    settings = get_settings()
    engine = create_engine(testing=True)
    telegram_id = uuid4().int % (10**15) + 10**15
    try:
        async with create_session_factory(engine)() as session:
            database = await session.scalar(text('SELECT current_database()'))
            assert database == settings.test_postgres_db and database != settings.postgres_db
            assert database.endswith('_test_db')
            try:
                user = await save_profile(session, telegram_id=telegram_id, full_name='Иванов Иван', phone='79901234567', phone_source='manual')
                assert user is not None and user.is_active
                repeated = await save_profile(session, telegram_id=telegram_id, full_name='Петров Пётр', phone='79901234568', phone_source='manual')
                assert repeated.id == user.id and repeated.full_name == 'Иванов Иван'
                changed = await save_profile(session, telegram_id=telegram_id, full_name='Петров Пётр', phone='79901234568', phone_source='telegram_contact', editing=True)
                assert changed.id == user.id and changed.phone == '79901234568'
                assert (await get_user(session, telegram_id)).full_name == 'Петров Пётр'
            finally:
                await session.rollback()
    finally:
        await engine.dispose()
