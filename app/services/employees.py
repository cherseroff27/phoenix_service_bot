"""Staff management for the local MVP. Transactions belong to the caller."""
import re

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.database.models import Appointment, Employee, RequestStatus, ServiceRequest
from app.services.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, hash_password

ROLE_NAMES = {'admin': 'Администратор', 'dispatcher': 'Диспетчер', 'executor': 'Исполнитель'}
CREATABLE_ROLES = ('dispatcher', 'executor')


class EmployeeError(ValueError):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def clean_fields(*, full_name, phone, specialization, role, login, password, repeat_password,
                 creating=False):
    name = ' '.join(full_name.split())
    phone = phone.strip()
    specialization = specialization.strip()
    login = login.strip().lower()
    if not 3 <= len(name) <= 200 or '\x00' in name:
        raise EmployeeError('Укажите ФИО: от 3 до 200 символов.')
    if phone and not re.fullmatch(r'7[0-9]{10}', phone):
        raise EmployeeError('Телефон: 11 цифр, начиная с 7, либо оставьте поле пустым.')
    if len(specialization) > 250 or '\x00' in specialization:
        raise EmployeeError('Специализация: не более 250 символов.')
    if role not in ROLE_NAMES or (creating and role not in CREATABLE_ROLES):
        raise EmployeeError('Недопустимая роль сотрудника.')
    if role == 'executor':
        if login or password or repeat_password:
            raise EmployeeError('Исполнителю не нужны логин и пароль.')
        login = None
    else:
        if not re.fullmatch(r'[a-z0-9_.-]{3,64}', login):
            raise EmployeeError('Логин: 3–64 латинских буквы, цифры, точка, дефис или подчёркивание.')
        if creating or password or repeat_password:
            if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
                raise EmployeeError(f'Пароль должен содержать {MIN_PASSWORD_LENGTH}–{MAX_PASSWORD_LENGTH} символов.')
            if password != repeat_password:
                raise EmployeeError('Пароли не совпадают.')
    return dict(full_name=name, phone=phone or None, specialization=specialization or None, login=login)


async def list_employees(session: AsyncSession, *, search='', role='', activity='', page=1):
    query = select(Employee)
    if role in ROLE_NAMES:
        query = query.where(Employee.role == role)
    if activity in ('active', 'inactive'):
        query = query.where(Employee.is_active.is_(activity == 'active'))
    search = search.strip()[:100]
    if search:
        query = query.where(or_(Employee.full_name.icontains(search, autoescape=True),
                                Employee.specialization.icontains(search, autoescape=True),
                                Employee.phone.contains(search, autoescape=True),
                                Employee.login.icontains(search, autoescape=True)))
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    pages = max(1, (total + 19) // 20)
    page = max(1, min(page, pages))
    rows = (await session.scalars(query.order_by(Employee.is_active.desc(), Employee.full_name, Employee.id)
                                  .offset((page-1)*20).limit(20))).all()
    return rows, total, page, pages


async def get_employee(session: AsyncSession, employee_id: int):
    return await session.get(Employee, employee_id)


async def require_admin(session: AsyncSession, actor_id: int):
    actor = await session.scalar(select(Employee).where(Employee.id == actor_id)
                                 .with_for_update().execution_options(populate_existing=True))
    if actor is None or not actor.is_active or actor.role != 'admin':
        raise EmployeeError('Доступ разрешён только администратору.', 403)
    return actor


def can_edit(actor, target):
    return target.role != 'admin' or actor.id == target.id


async def flush_staff(session):
    try:
        await session.flush()
    except IntegrityError as exc:
        # Do not expose SQL, parameters or personal details to the browser.
        raise EmployeeError('Не удалось сохранить сотрудника. Проверьте уникальность логина.', 409) from exc


async def create_employee(session: AsyncSession, *, actor_id: int, role: str, **fields):
    await require_admin(session, actor_id)
    values = clean_fields(role=role, creating=True, **fields)
    encoded = await run_in_threadpool(hash_password, fields['password']) if role == 'dispatcher' else None
    employee = Employee(role=role, password_hash=encoded, is_active=True, **values)
    session.add(employee)
    await flush_staff(session)
    return employee


async def edit_employee(session: AsyncSession, *, actor_id: int, employee_id: int,
                        expected_updated_at: str, active: bool, **fields):
    actor = await require_admin(session, actor_id)
    target = await session.scalar(select(Employee).where(Employee.id == employee_id)
                                  .with_for_update().execution_options(populate_existing=True))
    if target is None:
        raise EmployeeError('Сотрудник не найден.', 404)
    if not can_edit(actor, target):
        raise EmployeeError('Другие администраторы управляют своими учётными записями самостоятельно.', 403)
    if target.updated_at.isoformat() != expected_updated_at:
        raise EmployeeError('Карточка уже изменена. Проверьте актуальные данные.', 409)
    if target.role == 'admin' and not active:
        raise EmployeeError('Отключить учётную запись администратора через эту форму нельзя.')
    values = clean_fields(role=target.role, **fields)
    if not active and target.is_active:
        if target.role == 'dispatcher':
            pending = await session.scalar(select(ServiceRequest.id).join(RequestStatus,
                RequestStatus.code == ServiceRequest.status_code).where(
                ServiceRequest.dispatcher_id == target.id, RequestStatus.is_terminal.is_(False)).limit(1))
            if pending is not None:
                raise EmployeeError('У диспетчера есть незавершённые заявки. Сначала завершите или передайте их.', 409)
        if target.role == 'executor':
            pending = await session.scalar(select(Appointment.id).join(ServiceRequest,
                ServiceRequest.id == Appointment.request_id).join(RequestStatus,
                RequestStatus.code == ServiceRequest.status_code).where(
                Appointment.employee_id == target.id, Appointment.is_cancelled.is_(False),
                RequestStatus.is_terminal.is_(False)).limit(1))
            if pending is not None:
                raise EmployeeError('У исполнителя есть незавершённые назначения. Сначала отмените или перенесите их.', 409)
    if fields['password'] and target.role != 'executor':
        target.password_hash = await run_in_threadpool(hash_password, fields['password'])
    for key, value in values.items():
        setattr(target, key, value)
    target.is_active = active
    await flush_staff(session)
    return target
