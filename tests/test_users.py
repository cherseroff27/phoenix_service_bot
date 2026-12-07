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


@pytest.mark.parametrize('value', [
    '79901234567', '+79901234567', '9901234567', '89901234567',
    '+7 (990) 123-45-67', '990 123 45 67', '8 (990) 123-45-67',
    '(990) 123-45-67', '  +7 990 123 45 67  ', '+7\u00a0990\u202f123-45-67',
])
def test_valid_manual_phone(value):
    assert validate_phone(value) == '79901234567'


@pytest.mark.parametrize('value', [
    '', '799012345', '799012345678', '7abcdefghij', '7１２３４５６７８９０',
    '+19901234567', '+89901234567', '+9901234567', '99901234567',
    '7+9901234567', '++79901234567', '+7 (990 123-45-67',
    '+7 (990) 123-45-67 доб. 1', 'Телефон: 79901234567',
    '79901234567 / 79901234568', '79901234567-',
])
def test_invalid_manual_phone(value):
    with pytest.raises(ValueError):
        validate_phone(value)


@pytest.mark.parametrize('value', ['+7 (990) 123-45-67', '79901234567', '9901234567', '89901234567'])
def test_own_contact(value):
    assert validate_contact(value, 123, 123) == '79901234567'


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
                user = await save_profile(session, telegram_id=telegram_id, full_name='Иванов Иван', phone='+7 (990) 123-45-67', phone_source='manual')
                assert user is not None and user.is_active and user.phone == '79901234567'
                repeated = await save_profile(session, telegram_id=telegram_id, full_name='Петров Пётр', phone='79901234568', phone_source='manual')
                assert repeated.id == user.id and repeated.full_name == 'Иванов Иван'
                changed = await save_profile(session, telegram_id=telegram_id, full_name='Петров Пётр', phone='9901234568', phone_source='manual', editing=True)
                assert changed.id == user.id and changed.phone == '79901234568'
                assert (await get_user(session, telegram_id)).full_name == 'Петров Пётр'
            finally:
                await session.rollback()
    finally:
        await engine.dispose()
