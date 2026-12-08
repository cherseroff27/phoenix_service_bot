"""Client-facing request operations. The caller owns the transaction."""
from datetime import timedelta, timezone
from hashlib import sha256
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import (
    Employee, Notification, PurgedRequest, RequestStatus, RequestStatusHistory,
    Service, ServiceCategory, ServiceRequest, User,
)
from app.services.catalog import format_price
from app.services import request_materials

ENTERPRISE_TZ = timezone(timedelta(hours=3))
PAGE_SIZE = 5
PRIORITY_NAMES = {'urgent': 'Срочно', 'normal': 'Планово'}


class RequestError(ValueError):
    """An expected, safe-to-display business error."""


class UrgentCallChanged(RequestError):
    """The paid option changed; require a new explicit choice."""


class CatalogChanged(RequestError):
    """The user must review the current catalogue before creating a request."""


def catalog_snapshot(service):
    return (service.name, service.price, service.price_unit)


def validate_comment(value: str) -> str:
    value = value.strip()
    if not 1 <= len(value) <= 2000 or '\x00' in value:
        raise RequestError('Опишите задачу текстом от 1 до 2000 символов.')
    return value


async def create_request(session: AsyncSession, *, telegram_id: int,
                         service_id: int, priority: str, comment: str,
                         idempotency_key: UUID, expected_catalog=None, urgent_call_fee=None, materials=None) -> ServiceRequest:
    if priority not in PRIORITY_NAMES:
        raise RequestError('Выберите приоритет заново.')
    comment = validate_comment(comment)
    if not 0 < service_id <= 2**63 - 1:
        raise RequestError('Услуга недоступна.')
    # Lock the client during creation, including concurrent profile changes.
    client = await session.scalar(select(User).where(
        User.telegram_id == telegram_id, User.is_active.is_(True)
    ).with_for_update())
    if client is None:
        raise RequestError('Профиль недоступен. Используйте /start.')
    if await session.scalar(select(PurgedRequest.request_id).where(
            PurgedRequest.key_digest == sha256(idempotency_key.bytes).hexdigest())) is not None:
        raise RequestError('Эта тестовая заявка удалена. Начните оформление заново.')
    existing = await session.scalar(select(ServiceRequest).where(
        ServiceRequest.idempotency_key == idempotency_key
    ))
    if existing is not None:
        if existing.client_id != client.id or existing.trashed_at is not None:
            raise RequestError('Черновик недоступен. Оформите заявку заново.')
        return existing
    try:
        materials = request_materials.validate_materials([] if materials is None else materials)
    except request_materials.MaterialError as exc:
        raise RequestError(str(exc)) from exc
    # Prevent disabling the service/category while the request is being saved.
    service = await session.scalar(select(Service).join(
        ServiceCategory, ServiceCategory.id == Service.category_id
    ).where(Service.id == service_id, Service.is_active.is_(True),
            ServiceCategory.is_active.is_(True)).with_for_update(
                read=True, of=(Service, ServiceCategory)).execution_options(populate_existing=True))
    if service is None:
        raise RequestError('Услуга больше недоступна. Выберите другую услугу.')
    if expected_catalog is not None and catalog_snapshot(service) != expected_catalog:
        raise CatalogChanged('Условия услуги изменились. Проверьте актуальную стоимость и подтвердите заявку заново.')
    if urgent_call_fee is not None:
        from app.services.urgent_call import get_fee
        if (priority != 'urgent' or not isinstance(urgent_call_fee, Decimal)
                or not urgent_call_fee.is_finite() or not Decimal('0') < urgent_call_fee <= Decimal('9999999999.99')):
            raise RequestError('Некорректный выбор внеочередного вызова.')
        live_fee = await get_fee(session, lock=True)
        if live_fee is None or live_fee != urgent_call_fee:
            raise UrgentCallChanged('Стоимость или доступность внеочередного вызова изменилась. Выберите опцию заново.')
    status = await session.scalar(select(RequestStatus).where(
        RequestStatus.is_initial.is_(True)))
    if status is None:
        raise RequestError('Оформление временно недоступно. Обратитесь в диспетчерскую.')
    stmt = insert(ServiceRequest).values(
        client_id=client.id, service_id=service.id, status_code=status.code,
        priority=priority, comment=comment, idempotency_key=idempotency_key, urgent_call_fee=urgent_call_fee,
        materials=materials,
        client_name_snapshot=client.full_name, client_phone_snapshot=client.phone,
        service_name_snapshot=service.name, catalog_price_snapshot=service.price,
        catalog_price_unit_snapshot=service.price_unit,
    ).on_conflict_do_nothing(index_elements=[ServiceRequest.idempotency_key]).returning(ServiceRequest.id)
    request_id = await session.scalar(stmt)
    if request_id is None:
        existing = await session.scalar(select(ServiceRequest).where(
            ServiceRequest.idempotency_key == idempotency_key,
            ServiceRequest.client_id == client.id))
        if existing is None or existing.trashed_at is not None:
            raise RequestError('Черновик недоступен. Оформите заявку заново.')
        return existing
    session.add(RequestStatusHistory(request_id=request_id, new_status_code=status.code))
    # Persist events now; actual Telegram delivery will be implemented in sprint 5.
    recipients = await session.scalars(select(Employee.telegram_id).where(
        Employee.is_active.is_(True), Employee.role.in_(['admin', 'dispatcher']),
        Employee.telegram_id.is_not(None)))
    for recipient in recipients:
        session.add(Notification(request_id=request_id, recipient_telegram_id=recipient,
                                 event_type='request.created', payload={},
                                 deduplication_key=f'request:{request_id}:created:{recipient}'))
    await session.flush()
    return await session.get(ServiceRequest, request_id)


def own_requests(telegram_id: int):
    return (select(ServiceRequest, RequestStatus.name)
            .join(User, User.id == ServiceRequest.client_id)
            .join(RequestStatus, RequestStatus.code == ServiceRequest.status_code)
            .where(User.telegram_id == telegram_id, User.is_active.is_(True), ServiceRequest.purge_after.is_(None)))


async def list_requests(session: AsyncSession, telegram_id: int, page: int = 0, *, history: bool = False):
    base = own_requests(telegram_id).where(RequestStatus.is_terminal.is_(history))
    total = await session.scalar(select(func.count()).select_from(base.subquery()))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    rows = (await session.execute(base.order_by(ServiceRequest.created_at.desc(), ServiceRequest.id.desc())
                                  .offset(page * PAGE_SIZE).limit(PAGE_SIZE))).all()
    return rows, page, pages


async def get_request(session: AsyncSession, telegram_id: int, request_id: int):
    return (await session.execute(own_requests(telegram_id).where(
        ServiceRequest.id == request_id))).one_or_none()


async def repeat_service(session, telegram_id: int, request_id: int):
    """Resolve an owned terminal request to its live, visible service."""
    source_id = await session.scalar(own_requests(telegram_id).with_only_columns(ServiceRequest.service_id)
        .where(ServiceRequest.id == request_id, RequestStatus.is_terminal.is_(True)))
    if source_id is None:
        raise RequestError('Заявка не найдена или недоступна для повторного заказа.')
    from app.services.catalog import get_service
    service = await get_service(session, source_id)
    if service is None:
        raise RequestError('Услуга больше недоступна. Выберите другую услугу в каталоге.')
    return service


def request_number(request_id: int) -> str:
    return f'ФН-{request_id:06d}'


def local_date(value) -> str:
    # Enterprise operates at UTC+3; all database timestamps remain timezone-aware.
    return value.astimezone(ENTERPRISE_TZ).strftime('%d.%m.%Y %H:%M')


def local_datetime_input(value) -> str:
    return value.astimezone(ENTERPRISE_TZ).strftime('%Y-%m-%dT%H:%M') if value is not None else ''


def request_text(request: ServiceRequest, status_name: str) -> str:
    lines = [f'Заявка № {request_number(request.id)}', '',
             f'Услуга: {request.service_name_snapshot}', f'Статус: {status_name}',
             f'Приоритет: {PRIORITY_NAMES.get(request.priority, request.priority)}',
             f'Дата: {local_date(request.created_at)}',
             ('Согласованное время: ' + local_date(request.scheduled_at) + ' (UTC+3)'
              if request.scheduled_at is not None else 'Время оказания услуги: уточняется.'),
             f'Стоимость по каталогу: {format_price(request.catalog_price_snapshot, request.catalog_price_unit_snapshot)}',
             ('Согласованная стоимость: ' + format_price(request.agreed_price)
              if request.agreed_price is not None else 'Итоговую стоимость согласует диспетчер.'),
             '', f'Ваш комментарий:\n{request.comment}']
    if getattr(request, 'urgent_call_fee', None) is not None:
        from app.services.urgent_call import fee_text
        lines.insert(5, fee_text(request.urgent_call_fee))
    return '\n'.join(lines)
