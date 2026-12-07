"""Client registration and profile access; callers own the transaction."""
import re

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import User


def validate_full_name(value: str) -> str:
    value = ' '.join(value.split())
    parts = value.split()
    if not 3 <= len(value) <= 200 or len(parts) < 2 or not all(
        any(c.isalpha() for c in part)
        and all(c.isalpha() or c in "-'’" for c in part)
        for part in parts
    ):
        raise ValueError('Укажите фамилию и имя (отчество при наличии), без цифр.')
    return value


def validate_phone(value: str) -> str:
    """Normalize a Russian phone number to the existing 7XXXXXXXXXX storage format."""
    value = value.strip()
    # Only known phone formatting characters are allowed; never extract a number
    # from free text, extensions, multiple numbers or another country code.
    error = 'Введите номер телефона: +79901234567, 79901234567, 89901234567 или 9901234567.'
    if not re.fullmatch(r'\+?(?:[0-9]|\()[0-9() \u00a0\u202f-]*[0-9]', value):
        raise ValueError(error)
    compact = re.sub(r'[ \u00a0\u202f-]', '', value)
    if not re.fullmatch(r'(?:\+7|7|8)?(?:\([0-9]{3}\)|[0-9]{3})[0-9]{7}', compact):
        raise ValueError(error)
    digits = re.sub(r'[+()]', '', compact)
    return '7' + digits[-10:]


def validate_contact(phone: str, contact_user_id: int | None, sender_id: int) -> str:
    if contact_user_id is None or contact_user_id != sender_id:
        raise ValueError('Это не подтверждённый контакт вашего аккаунта. Введите номер вручную.')
    return validate_phone(phone)


async def get_user(session: AsyncSession, telegram_id: int) -> User | None:
    return await session.scalar(select(User).where(User.telegram_id == telegram_id))


async def save_profile(
    session: AsyncSession, *, telegram_id: int, full_name: str, phone: str,
    phone_source: str, editing: bool = False,
) -> User | None:
    full_name = validate_full_name(full_name)
    phone = validate_phone(phone)
    if phone_source not in {'manual', 'telegram_contact'} or telegram_id <= 0:
        raise ValueError('Invalid profile parameters')
    values = dict(full_name=full_name, phone=phone, phone_source=phone_source)
    if editing:
        await session.execute(update(User).where(
            User.telegram_id == telegram_id, User.is_active.is_(True)
        ).values(**values))
    else:
        await session.execute(insert(User).values(telegram_id=telegram_id, **values)
                              .on_conflict_do_nothing(index_elements=[User.telegram_id]))
    return await get_user(session, telegram_id)
