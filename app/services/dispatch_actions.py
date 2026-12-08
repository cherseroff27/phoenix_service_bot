"""Atomic dispatcher actions; the caller owns commit/rollback."""
import re
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import (
    Appointment, Employee, Notification, RequestStatus, RequestStatusHistory,
    ServiceRequest, User,
)
from app.services.dispatch import WEB_ROLES
from app.services.requests import ENTERPRISE_TZ


class DispatchError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def clean_text(value: str, limit: int, label: str) -> str | None:
    value = value.strip()
    if len(value) > limit or '\x00' in value:
        raise DispatchError(f'{label}: не более {limit} символов, без нулевых символов.')
    return value or None


def parse_price(value: str) -> Decimal | None:
    value = value.strip().replace(',', '.')
    if not value:
        return None
    if not re.fullmatch(r'[0-9]{1,10}(?:\.[0-9]{1,2})?', value):
        raise DispatchError('Укажите стоимость от 0 до 9999999999,99, не более двух знаков после запятой.')
    return Decimal(value)


def parse_scheduled_at(value: str) -> datetime | None:
    if not isinstance(value, str):
        raise DispatchError('Укажите корректные дату и время оказания услуги.')
    value = value.strip()
    if not value:
        return None
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}', value):
        raise DispatchError('Укажите корректные дату и время оказания услуги.')
    try:
        local = datetime.strptime(value, '%Y-%m-%dT%H:%M')
        return local.replace(tzinfo=ENTERPRISE_TZ).astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise DispatchError('Укажите корректные дату и время оказания услуги.') from exc


def allowed_actions(row, employee, statuses):
    """UI hints only: permissions and status rules are checked again under lock."""
    r = row[0]
    current = next((s for s in statuses if s.code == r.status_code), None)
    if getattr(r, 'trashed_at', None) is not None or current is None or getattr(current, 'is_terminal', False):
        return False, False, []
    permitted = getattr(current, 'allowed_transitions', []) or []
    initial = getattr(current, 'is_initial', r.status_code == 'new')
    assigned = getattr(r, 'dispatcher_id', None)
    take = initial and assigned is None and 'in_progress' in permitted
    edit = not initial and assigned is not None and (assigned == employee.id or employee.role == 'admin')
    targets = [s for s in statuses if s.code in permitted and s.code != r.status_code
               and not getattr(s, 'is_initial', False)] if edit else []
    return take, edit, targets


async def apply_action(session: AsyncSession, *, request_id: int, actor_id: int,
                       expected_version: int, action: str, target_status: str = '',
                       address: str = '', agreed_price: str = '', internal_comment: str = '',
                       rejection_reason: str = '', scheduled_at: str | None = None) -> None:
    # Re-read staff permissions and serialize request mutations, including stale forms.
    actor = await session.scalar(select(Employee).where(Employee.id == actor_id).with_for_update().execution_options(populate_existing=True))
    if actor is None or not actor.is_active or actor.role not in WEB_ROLES:
        raise DispatchError('Доступ запрещён.', 403)
    r = await session.scalar(select(ServiceRequest).where(ServiceRequest.id == request_id).with_for_update().execution_options(populate_existing=True))
    if r is None or getattr(r, 'trashed_at', None) is not None:
        raise DispatchError('Заявка не найдена.', 404)
    if r.version != expected_version:
        raise DispatchError('Заявка уже изменена. Проверьте актуальные данные и повторите действие.', 409)
    current = await session.get(RequestStatus, r.status_code)
    if current is None or current.is_terminal:
        raise DispatchError('Заявка завершена или статус недоступен.', 409)
    old = r.status_code
    previous_scheduled = r.scheduled_at
    previous_price = r.agreed_price
    next_code = old
    reason = None
    if action == 'take':
        if not current.is_initial or r.dispatcher_id is not None or 'in_progress' not in current.allowed_transitions:
            raise DispatchError('Заявку уже нельзя принять.', 409)
        next_code = 'in_progress'
    elif action in ('save', 'transition'):
        if current.is_initial or r.dispatcher_id is None or (r.dispatcher_id != actor.id and actor.role != 'admin'):
            raise DispatchError('Изменять заявку может её диспетчер или администратор.', 403)
        if action == 'transition':
            if target_status == old or target_status not in current.allowed_transitions:
                raise DispatchError('Недопустимый переход статуса.', 409)
            next_code = target_status
        new_address = clean_text(address, 500, 'Адрес')
        price = parse_price(agreed_price)
        note = clean_text(internal_comment, 2000, 'Внутренний комментарий')
        scheduled = r.scheduled_at if scheduled_at is None else parse_scheduled_at(scheduled_at)
        # Agreed and later operational statuses must retain the negotiated terms.
        if next_code in ('agreed', 'performing', 'completed') and (new_address is None or price is None):
            raise DispatchError('Укажите адрес и согласованную стоимость.')
    else:
        raise DispatchError('Неизвестное действие.')
    target = await session.get(RequestStatus, next_code)
    if target is None or (next_code != old and target.is_initial):
        raise DispatchError('Целевой статус недоступен.', 409)
    if next_code != old and target.requires_reason:
        reason = clean_text(rejection_reason, 1000, 'Причина отказа')
        if not reason:
            raise DispatchError('Укажите причину отказа.')
    # All validation precedes mutation.
    if action == 'take':
        r.dispatcher_id = actor.id
        r.accepted_at = datetime.now(timezone.utc)
    else:
        if next_code == old and (r.address, r.agreed_price, r.internal_comment, r.scheduled_at) == (new_address, price, note, scheduled):
            return
        r.address, r.agreed_price, r.internal_comment = new_address, price, note
        r.scheduled_at = scheduled
    r.version += 1
    if next_code != old:
        r.status_code = next_code
        r.rejection_reason = reason
        history = RequestStatusHistory(request_id=r.id, old_status_code=old,
                                       new_status_code=next_code, changed_by_id=actor.id,
                                       public_comment=reason)
        session.add(history)
        if next_code == 'rejected':
            await session.execute(update(Appointment).where(Appointment.request_id == r.id,
                Appointment.is_cancelled.is_(False)).values(is_cancelled=True))
        await session.flush()
        client = await session.get(User, r.client_id)
        if client is not None and client.is_active:
            session.add(Notification(request_id=r.id, recipient_telegram_id=client.telegram_id,
                event_type='request.status_changed',
                payload={'history_id': history.id, 'status_code': next_code, 'status_name': target.name,
                         'public_comment': reason,
                         'scheduled_at': r.scheduled_at.isoformat() if r.scheduled_at is not None else None,
                         'agreed_price': str(r.agreed_price) if r.agreed_price is not None else None},
                deduplication_key=f'request:{r.id}:status:{history.id}:{client.telegram_id}'))
    if next_code == old and previous_scheduled != r.scheduled_at:
        client = await session.get(User, r.client_id)
        if client is not None and client.is_active:
            session.add(Notification(request_id=r.id, recipient_telegram_id=client.telegram_id,
                event_type='request.time_changed',
                payload={'status_code': r.status_code,
                         'scheduled_at': r.scheduled_at.astimezone(timezone.utc).isoformat() if r.scheduled_at else None},
                deduplication_key=f'request:{r.id}:time:{r.version}:{client.telegram_id}'))
    elif next_code == old and previous_price != r.agreed_price:
        client = await session.get(User, r.client_id)
        if client is not None and client.is_active:
            session.add(Notification(request_id=r.id, recipient_telegram_id=client.telegram_id,
                event_type='request.price_changed',
                payload={'status_code': r.status_code,
                         'agreed_price': str(r.agreed_price) if r.agreed_price is not None else None},
                deduplication_key=f'request:{r.id}:price:{r.version}:{client.telegram_id}'))
    await session.flush()
