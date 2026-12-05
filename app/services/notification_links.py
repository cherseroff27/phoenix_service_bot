"""Short-lived proof of access to a private Telegram chat."""
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.database.models import Employee
from app.services.employees import EmployeeError, can_edit, require_admin


def serializer(secret):
    if len(secret) < 32 or secret.startswith('replace_with'):
        raise ValueError('WEB_SECRET_KEY must be configured')
    return URLSafeTimedSerializer(secret, salt='phoenix-staff-chat-v1')


def make_link_code(secret, telegram_id, bot_id):
    return serializer(secret).dumps({'chat': telegram_id, 'bot': bot_id})


def read_link_code(secret, code, bot_id):
    try:
        data = serializer(secret).loads(code.strip(), max_age=600)
        chat = data['chat']
        if data['bot'] != bot_id or type(chat) is not int or not 0 < chat < 2**63:
            raise ValueError
        return chat
    except (BadData, ValueError, TypeError, KeyError) as exc:
        raise EmployeeError('Код недействителен или просрочен. Запросите новый /staff_link.') from exc


async def set_staff_chat(session, *, actor_id, employee_id, expected_updated_at, telegram_id):
    actor = await require_admin(session, actor_id)
    target = await session.scalar(select(Employee).where(Employee.id == employee_id)
        .with_for_update().execution_options(populate_existing=True))
    if target is None:
        raise EmployeeError('Сотрудник не найден.', 404)
    if not can_edit(actor, target) or target.role not in ('admin', 'dispatcher'):
        raise EmployeeError('Привязка для этого сотрудника недоступна.', 403)
    if target.updated_at.isoformat() != expected_updated_at:
        raise EmployeeError('Карточка уже изменена. Обновите страницу.', 409)
    if telegram_id is not None and not target.is_active:
        raise EmployeeError('Сотрудник отключён.', 409)
    target.telegram_id = telegram_id
    try:
        await session.flush()
    except IntegrityError as exc:
        raise EmployeeError('Этот Telegram уже привязан к другому сотруднику.', 409) from exc
