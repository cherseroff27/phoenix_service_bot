"""Explicit paid off-schedule visit, separate from dispatch priority."""
import re
from decimal import Decimal

from sqlalchemy import select, text
from app.database.models import Employee, UrgentCallSettings
from app.services.catalog import format_price


class UrgentCallError(ValueError):
    pass


def parse_fee(raw):
    raw = raw.strip().replace(',', '.')
    if not raw:
        return None
    if not re.fullmatch(r'[0-9]{1,10}(?:\.[0-9]{1,2})?', raw) or Decimal(raw) <= 0:
        raise UrgentCallError('Укажите положительную сумму в рублях, не более двух знаков после запятой, или оставьте поле пустым для отключения.')
    return Decimal(raw)


async def get_settings(session, *, lock=False):
    query = select(UrgentCallSettings).where(UrgentCallSettings.id == 1)
    if lock:
        query = query.with_for_update(read=True)
    return await session.scalar(query.execution_options(populate_existing=True))


async def get_fee(session, *, lock=False):
    settings = await get_settings(session, lock=lock)
    return settings.fee if settings is not None else None


async def save_settings(session, *, actor_id, expected_revision, raw_fee):
    fee = parse_fee(raw_fee)
    actor = await session.scalar(select(Employee).where(Employee.id == actor_id).with_for_update().execution_options(populate_existing=True))
    if actor is None or not actor.is_active or actor.role != 'admin':
        raise UrgentCallError('Доступ запрещён.')
    # Serialize first initialization as well as later edits.
    await session.execute(text('SELECT pg_advisory_xact_lock(73510942)'))
    current = await session.scalar(select(UrgentCallSettings).where(UrgentCallSettings.id == 1).with_for_update().execution_options(populate_existing=True))
    if expected_revision != (current.revision if current else 0):
        raise UrgentCallError('Настройки уже изменились. Проверьте текущую стоимость.')
    if current is None:
        session.add(UrgentCallSettings(id=1, fee=fee, revision=1, updated_by_id=actor.id))
    else:
        current.fee, current.revision, current.updated_by_id = fee, current.revision + 1, actor.id
    await session.flush()


def priority_text(fee):
    lines = ['Выберите приоритет заявки:', '',
             '🟢 Планово — обычное согласование времени.',
             '🔴 Срочно — приоритетная обработка диспетчером, без гарантии внеочередного выезда. Доплаты за приоритет нет.']
    if fee is not None:
        lines.extend(['', '⚡ Внеочередной вызов мастера — отдельная платная опция. При наличии возможности мастер перенесёт ранее запланированные работы ради вашего вызова. Диспетчер согласует выезд.',
                      f'Доплата за вызов: {format_price(fee)} к стоимости работ.',
                      'Выберите эту опцию только если согласны на доплату.'])
    else:
        lines.extend(['', 'Платный внеочередной вызов сейчас недоступен.'])
    return '\n'.join(lines)


def fee_text(fee):
    return f'Внеочередной вызов: +{format_price(fee)} (выбран клиентом; возможность выезда согласует диспетчер).'
