"""Manual assignments and daily schedule. Callers own transactions."""
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Appointment, Employee, RequestStatus, ServiceRequest
from app.services.dispatch import WEB_ROLES
from app.services.dispatch_actions import DispatchError, parse_scheduled_at
from app.services.requests import ENTERPRISE_TZ


def parse_day(value: str = '') -> date:
    if not value:
        return datetime.now(ENTERPRISE_TZ).date()
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value or not 1900 <= day.year <= 9998:
            raise ValueError
        return day
    except ValueError as exc:
        raise DispatchError('Укажите корректную дату.') from exc


def parse_interval(start_date: str, start_time: str, end_date: str, end_time: str):
    start = parse_scheduled_at(f'{start_date}T{start_time}')
    end = parse_scheduled_at(f'{end_date}T{end_time}')
    if end <= start:
        raise DispatchError('Окончание работ должно быть позже начала.')
    return start, end


def can_manage(request, actor, status):
    return bool(getattr(request, 'trashed_at', None) is None and actor.is_active and actor.role in WEB_ROLES and status is not None
                and not status.is_terminal and not status.is_initial
                and request.dispatcher_id is not None
                and (actor.role == 'admin' or request.dispatcher_id == actor.id))


async def list_executors(session: AsyncSession, *, active_only=True):
    q = select(Employee).where(Employee.role == 'executor')
    if active_only:
        q = q.where(Employee.is_active.is_(True))
    return (await session.scalars(q.order_by(Employee.full_name, Employee.id))).all()


async def request_appointments(session: AsyncSession, request_id: int):
    return (await session.execute(select(Appointment, Employee.full_name, Employee.specialization)
        .join(Employee, Employee.id == Appointment.employee_id)
        .where(Appointment.request_id == request_id)
        .order_by(Appointment.is_cancelled, Appointment.start_at, Appointment.id))).all()


async def day_schedule(session: AsyncSession, day: date, employee_id: int = 0):
    start = datetime.combine(day, time.min, tzinfo=ENTERPRISE_TZ).astimezone(timezone.utc)
    end = start + timedelta(days=1)
    q = (select(Appointment, Employee.full_name, ServiceRequest, RequestStatus.name)
         .join(Employee, Employee.id == Appointment.employee_id)
         .join(ServiceRequest, ServiceRequest.id == Appointment.request_id)
         .join(RequestStatus, RequestStatus.code == ServiceRequest.status_code)
         .where(ServiceRequest.trashed_at.is_(None), Appointment.is_cancelled.is_(False), Appointment.start_at < end,
                Appointment.end_at > start))
    if employee_id:
        q = q.where(Appointment.employee_id == employee_id)
    rows = (await session.execute(q.order_by(Appointment.start_at, Employee.full_name, Appointment.id))).all()
    # A negotiated start must be matched by at least one active assignment.
    # Additional team members may start at different times.
    pending = (await session.execute(select(ServiceRequest, RequestStatus.name)
        .join(RequestStatus, RequestStatus.code == ServiceRequest.status_code)
        .where(ServiceRequest.trashed_at.is_(None), ServiceRequest.scheduled_at >= start, ServiceRequest.scheduled_at < end,
               RequestStatus.is_terminal.is_(False),
               ~select(Appointment.id).where(Appointment.request_id == ServiceRequest.id,
                   Appointment.is_cancelled.is_(False),
                   Appointment.start_at == ServiceRequest.scheduled_at).exists())
        .order_by(ServiceRequest.scheduled_at, ServiceRequest.id))).all() if not employee_id else []
    return rows, pending


async def apply_assignment(session: AsyncSession, *, request_id: int, actor_id: int,
                           expected_version: int, action: str, appointment_id: int = 0,
                           employee_id: int = 0, start_date: str = '', start_time: str = '',
                           end_date: str = '', end_time: str = ''):
    # Same lock order as dispatch_actions. Lock executor to serialize bookings
    # across different requests and employee deactivation.
    actor = await session.scalar(select(Employee).where(Employee.id == actor_id)
        .with_for_update().execution_options(populate_existing=True))
    if actor is None or not actor.is_active or actor.role not in WEB_ROLES:
        raise DispatchError('Доступ запрещён.', 403)
    r = await session.scalar(select(ServiceRequest).where(ServiceRequest.id == request_id)
        .with_for_update().execution_options(populate_existing=True))
    if r is None or getattr(r, 'trashed_at', None) is not None:
        raise DispatchError('Заявка не найдена.', 404)
    if r.version != expected_version:
        raise DispatchError('Заявка уже изменена. Обновите карточку.', 409)
    status = await session.get(RequestStatus, r.status_code)
    if not can_manage(r, actor, status):
        raise DispatchError('Назначения может изменять ответственный диспетчер или администратор незавершённой заявки.', 403)
    if action not in ('add', 'move', 'cancel'):
        raise DispatchError('Неизвестное действие.')
    appointment = None
    if action != 'add':
        if not 0 < appointment_id <= 2**63-1:
            raise DispatchError('Назначение не найдено.', 404)
        appointment = await session.scalar(select(Appointment).where(Appointment.id == appointment_id,
            Appointment.request_id == r.id).with_for_update().execution_options(populate_existing=True))
        if appointment is None or appointment.is_cancelled:
            raise DispatchError('Назначение не найдено или отменено.', 409)
        # Replacement is explicit cancel + add, avoiding ambiguous changes.
        employee_id = appointment.employee_id
    if not 0 < employee_id <= 2**63-1:
        raise DispatchError('Выберите исполнителя.')
    executor = await session.scalar(select(Employee).where(Employee.id == employee_id)
        .with_for_update().execution_options(populate_existing=True))
    if executor is None or executor.role != 'executor' or (action != 'cancel' and not executor.is_active):
        raise DispatchError('Исполнитель недоступен.')
    if action == 'cancel':
        appointment.is_cancelled = True
    else:
        start, end = parse_interval(start_date, start_time, end_date, end_time)
        q = (select(Appointment.id).join(ServiceRequest, ServiceRequest.id == Appointment.request_id)
            .join(RequestStatus, RequestStatus.code == ServiceRequest.status_code)
            .where(Appointment.employee_id == executor.id, Appointment.is_cancelled.is_(False),
                   RequestStatus.is_terminal.is_(False), Appointment.start_at < end, Appointment.end_at > start))
        if appointment is not None:
            q = q.where(Appointment.id != appointment.id)
        if await session.scalar(q.limit(1)) is not None:
            raise DispatchError('Исполнитель уже занят в этот интервал. Выберите другое время или сотрудника.', 409)
        if appointment is None:
            session.add(Appointment(request_id=r.id, employee_id=executor.id, start_at=start, end_at=end))
        else:
            appointment.start_at, appointment.end_at = start, end
    r.version += 1
    await session.flush()
