"""Independent staff archive; client history is derived from terminal status."""
import re

from sqlalchemy import select
from app.database.models import Employee, RequestArchiveEvent, RequestStatus, ServiceRequest
from app.services.dispatch_actions import DispatchError


async def history(session, request_id):
    return (await session.execute(select(RequestArchiveEvent, Employee.full_name)
        .join(Employee, Employee.id == RequestArchiveEvent.actor_id)
        .where(RequestArchiveEvent.request_id == request_id)
        .order_by(RequestArchiveEvent.id.desc()))).all()


def can_manage(request, actor):
    return actor.role == 'admin' or (actor.role == 'dispatcher' and request.dispatcher_id == actor.id)


async def change(session, *, request_id, actor_id, expected_event, action):
    if action not in ('archive', 'restore'):
        raise DispatchError('Неизвестное действие.')
    actor = await session.scalar(select(Employee).where(Employee.id == actor_id)
        .with_for_update().execution_options(populate_existing=True))
    if actor is None or not actor.is_active or actor.role not in ('admin', 'dispatcher'):
        raise DispatchError('Доступ запрещён.', 403)
    request = await session.scalar(select(ServiceRequest).where(ServiceRequest.id == request_id)
        .with_for_update().execution_options(populate_existing=True))
    if request is None or getattr(request, 'trashed_at', None) is not None:
        raise DispatchError('Заявка не найдена.', 404)
    if not can_manage(request, actor):
        raise DispatchError('Архивировать может администратор или ответственный диспетчер.', 403)
    status = await session.get(RequestStatus, request.status_code)
    if status is None or not status.is_terminal:
        raise DispatchError('Архивировать или восстановить можно только завершённую заявку.', 409)
    latest = await session.scalar(select(RequestArchiveEvent).where(RequestArchiveEvent.request_id == request_id)
        .order_by(RequestArchiveEvent.id.desc()).limit(1))
    if expected_event != (latest.id if latest else 0):
        raise DispatchError('Состояние архива изменилось. Обновите карточку.', 409)
    archived = latest is not None and latest.action == 'archive'
    if archived == (action == 'archive'):
        raise DispatchError('Заявка уже находится в выбранном разделе.', 409)
    session.add(RequestArchiveEvent(request_id=request_id, actor_id=actor_id, action=action))
    await session.flush()


BULK_LIMIT = 20


def parse_selection(values):
    """Parse version-bound checkbox values; never accept unbounded or duplicate ids."""
    if not 1 <= len(values) <= BULK_LIMIT:
        raise DispatchError(f'Выберите от 1 до {BULK_LIMIT} заявок.')
    result = {}
    for value in values:
        match = re.fullmatch(r'([0-9]{1,19}):([0-9]{1,19})', value) if isinstance(value, str) else None
        if match is None:
            raise DispatchError('Некорректный выбор заявок. Обновите список.')
        request_id, event_id = map(int, match.groups())
        if not 0 < request_id <= 2**63-1 or not 0 <= event_id <= 2**63-1 or request_id in result:
            raise DispatchError('Некорректный выбор заявок. Обновите список.')
        result[request_id] = event_id
    return result


async def bulk_tokens(session, rows, statuses, actor):
    terminal = {status.code for status in statuses if status.is_terminal}
    ids = [row[0].id for row in rows if row[0].status_code in terminal and can_manage(row[0], actor)]
    if not ids:
        return {}
    # Fetch one event per eligible request (PostgreSQL DISTINCT ON). A concurrent
    # archive between list and token retrieval must not expose an archive action.
    latest = (await session.execute(select(RequestArchiveEvent.request_id, RequestArchiveEvent.id, RequestArchiveEvent.action)
        .where(RequestArchiveEvent.request_id.in_(ids)).distinct(RequestArchiveEvent.request_id)
        .order_by(RequestArchiveEvent.request_id, RequestArchiveEvent.id.desc()))).all()
    result = dict.fromkeys(ids, 0)
    for request_id, event_id, action in latest:
        if action == 'archive':
            result.pop(request_id, None)
        else:
            result[request_id] = event_id
    return result


async def bulk_archive(session, *, actor_id, selection):
    items = parse_selection(selection)
    # Savepoint rolls back the entire batch even if a caller catches the error.
    # Same actor -> request lock order as single operations; sort request ids.
    async with session.begin_nested():
        for request_id, expected_event in sorted(items.items()):
            try:
                await change(session, request_id=request_id, actor_id=actor_id,
                             expected_event=expected_event, action='archive')
            except DispatchError as exc:
                raise DispatchError(f'Заявка № {request_id}: {exc} Ни одна заявка не архивирована.', exc.status_code) from exc
    return len(items)
