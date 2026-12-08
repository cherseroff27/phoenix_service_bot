"""Reversible staff trash; explicit test-only retention and bounded deletion."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from sqlalchemy import and_, delete, func, or_, select
from app.database.models import (Appointment, Employee, Notification, PurgedRequest,
    RequestArchiveEvent, RequestStatus, RequestStatusHistory, ServiceRequest, User)
from app.services.dispatch_actions import DispatchError
from app.services.request_archive import parse_selection

RETENTION_DAYS = 30
BATCH = 20


def eligible(request, status, *, test):
    # Genuine orders must be terminal; unclaimed new test orders may also be removed.
    return status is not None and (status.is_terminal or (test and status.is_initial
        and request.dispatcher_id is None))


async def actor_for(session, actor_id):
    actor = await session.scalar(select(Employee).where(Employee.id == actor_id)
        .with_for_update().execution_options(populate_existing=True))
    if actor is None or not actor.is_active or actor.role != 'admin':
        raise DispatchError('Корзина доступна только администратору.', 403)
    return actor


async def lock_request(session, request_id):
    return await session.scalar(select(ServiceRequest).where(ServiceRequest.id == request_id)
        .with_for_update().execution_options(populate_existing=True))


async def locked_notifications(session, request_id):
    # Serialize with reserve_one; no deletion while a delivery is in flight.
    return (await session.scalars(select(Notification).where(Notification.request_id == request_id)
        .order_by(Notification.id).with_for_update().execution_options(populate_existing=True))).all()


async def change(session, *, actor_id, selection, action, confirm='', now=None):
    if action not in ('trash', 'trash_test', 'restore'):
        raise DispatchError('Неизвестное действие.')
    if action == 'trash_test' and confirm.strip() != 'ТЕСТ':
        raise DispatchError('Для тестовых заявок введите ТЕСТ: они будут удалены через 30 дней.')
    items = parse_selection(selection)
    now = now or datetime.now(timezone.utc)
    async with session.begin_nested():
        await actor_for(session, actor_id)
        for request_id, version in sorted(items.items()):
            r = await lock_request(session, request_id)
            if r is None:
                raise DispatchError('Заявка не найдена.', 404)
            if r.version != version:
                raise DispatchError('Заявка изменена. Обновите список. Ни одна заявка не изменена.', 409)
            if action == 'restore':
                if r.trashed_at is None:
                    raise DispatchError('Заявка уже восстановлена.', 409)
                r.trashed_at = r.trashed_by_id = r.purge_after = None
            else:
                if r.trashed_at is not None:
                    raise DispatchError('Заявка уже в корзине.', 409)
                status = await session.get(RequestStatus, r.status_code)
                if not eligible(r, status, test=action == 'trash_test'):
                    raise DispatchError('Завершите заявку. Только новая непринятая тестовая заявка может быть удалена без завершения.', 409)
                if action == 'trash_test':
                    # No test cleanup of work with a live assignment or payment terms.
                    if r.agreed_price is not None or await session.scalar(select(Appointment.id).where(
                        Appointment.request_id == r.id, Appointment.is_cancelled.is_(False)).limit(1)) is not None:
                        raise DispatchError('Есть согласованная стоимость или действующее назначение. Автоудаление запрещено.', 409)
                    if any(n.state == 'processing' for n in await locked_notifications(session, r.id)):
                        raise DispatchError('Идёт отправка уведомления. Повторите операцию позже.', 409)
                r.trashed_at = now
                r.trashed_by_id = actor_id
                r.purge_after = now + timedelta(days=RETENTION_DAYS) if action == 'trash_test' else None
            r.version += 1
        await session.flush()
    return len(items)


async def listing(session, page=1):
    q = select(ServiceRequest, RequestStatus.name).join(RequestStatus, RequestStatus.code == ServiceRequest.status_code).where(ServiceRequest.trashed_at.is_not(None))
    total = await session.scalar(select(func.count()).select_from(q.subquery()))
    pages = max(1, (total + BATCH - 1) // BATCH)
    page = max(1, min(page, pages))
    rows = (await session.execute(q.order_by(ServiceRequest.trashed_at.desc(), ServiceRequest.id.desc()).offset((page-1)*BATCH).limit(BATCH))).all()
    return rows, total, page, pages


async def purge_due(session, now=None, *, after_request_id=None):
    """Caller owns transaction. Only explicit expired tests. Lock client before request,
    as create_request does; the digest receipt fences reuse of the deleted draft."""
    now = now or datetime.now(timezone.utc)
    q = (select(ServiceRequest.id, ServiceRequest.client_id)
         .join(RequestStatus, RequestStatus.code == ServiceRequest.status_code)
         .where(ServiceRequest.purge_after <= now, ServiceRequest.agreed_price.is_(None),
                or_(RequestStatus.is_terminal.is_(True), and_(RequestStatus.is_initial.is_(True), ServiceRequest.dispatcher_id.is_(None))),
                ~select(Appointment.id).where(Appointment.request_id == ServiceRequest.id, Appointment.is_cancelled.is_(False)).exists(),
                ~select(Notification.id).where(Notification.request_id == ServiceRequest.id, Notification.state == 'processing').exists()))
    if after_request_id is not None:
        q = q.where(ServiceRequest.id > after_request_id)
    candidates = (await session.execute(q.order_by(ServiceRequest.client_id, ServiceRequest.id).limit(BATCH))).all()
    count = 0
    for request_id, client_id in candidates:
        await session.scalar(select(User.id).where(User.id == client_id).with_for_update())
        r = await lock_request(session, request_id)
        if r is None or r.trashed_at is None or r.purge_after is None or r.purge_after > now:
            continue
        status = await session.get(RequestStatus, r.status_code)
        if not eligible(r, status, test=True) or r.agreed_price is not None:
            continue
        if await session.scalar(select(Appointment.id).where(Appointment.request_id == r.id,
                Appointment.is_cancelled.is_(False)).limit(1)) is not None:
            continue
        if any(n.state == 'processing' for n in await locked_notifications(session, r.id)):
            continue
        session.add(PurgedRequest(request_id=r.id, key_digest=sha256(r.idempotency_key.bytes).hexdigest(),
                                 actor_id=r.trashed_by_id, purged_at=now))
        # Foreign keys are deliberately RESTRICT: explicitly delete only this test's children.
        for model in (Notification, Appointment, RequestStatusHistory, RequestArchiveEvent):
            await session.execute(delete(model).where(model.request_id == request_id))
        await session.delete(r)
        await session.flush()
        count += 1
    return count
