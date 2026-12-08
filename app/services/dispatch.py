"""Read-only dispatcher queries for the first web release."""
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Employee, RequestArchiveEvent, RequestStatus, RequestStatusHistory, ServiceRequest

WEB_ROLES = ('admin', 'dispatcher')
PAGE_SIZE = 20


async def employee_by_login(session: AsyncSession, login: str):
    return await session.scalar(select(Employee).where(
        Employee.login == login, Employee.is_active.is_(True),
        Employee.role.in_(WEB_ROLES)))


async def active_employee(session: AsyncSession, employee_id: int):
    return await session.scalar(select(Employee).where(
        Employee.id == employee_id, Employee.is_active.is_(True),
        Employee.role.in_(WEB_ROLES)))


async def list_statuses(session: AsyncSession):
    return (await session.scalars(select(RequestStatus).order_by(
        RequestStatus.sort_order, RequestStatus.code))).all()


def request_query(*, status='', priority='', search=''):
    r = ServiceRequest
    query = select(r, RequestStatus.name.label('status_name'),
                   Employee.full_name.label('dispatcher_name')).join(
        RequestStatus, RequestStatus.code == r.status_code).outerjoin(
        Employee, Employee.id == r.dispatcher_id)
    query = query.where(r.trashed_at.is_(None))
    if status:
        query = query.where(r.status_code == status)
    if priority:
        query = query.where(r.priority == priority)
    search = search.strip()[:100]
    if search:
        conditions = [r.service_name_snapshot.icontains(search, autoescape=True),
                      r.client_name_snapshot.icontains(search, autoescape=True),
                      r.client_phone_snapshot.contains(search, autoescape=True)]
        number = search.upper().removeprefix('ФН-').removeprefix('#').strip()
        if number.isascii() and number.isdecimal() and len(number) <= 19:
            if 0 < int(number) <= 2**63 - 1:
                conditions.append(r.id == int(number))
        query = query.where(or_(*conditions))
    return query


def archive_filter(query, archived):
    latest = (select(RequestArchiveEvent.action).where(RequestArchiveEvent.request_id == ServiceRequest.id)
              .order_by(RequestArchiveEvent.id.desc()).limit(1).correlate(ServiceRequest).scalar_subquery())
    return query.where(func.coalesce(latest, 'restore') == ('archive' if archived else 'restore'))


async def status_counts(session: AsyncSession, *, priority='', search='', archived=False):
    # Aggregate the whole filtered collection, not the currently displayed page.
    source = archive_filter(request_query(priority=priority, search=search), archived).subquery()
    result = await session.execute(select(source.c.status_code, func.count()).group_by(source.c.status_code))
    return dict(result.all())


async def list_dispatch_requests(session: AsyncSession, *, status='', priority='', search='', page=1, archived=False):
    query = archive_filter(request_query(status=status, priority=priority, search=search), archived)
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(page, pages))
    r = ServiceRequest
    rows = (await session.execute(query.order_by(
        case((r.status_code == 'new', 0), else_=1),
        case((r.priority == 'urgent', 0), else_=1),
        r.created_at.desc(), r.id.desc()).offset((page-1)*PAGE_SIZE).limit(PAGE_SIZE))).all()
    return rows, total, page, pages


async def request_detail(session: AsyncSession, request_id: int):
    row = (await session.execute(request_query().where(ServiceRequest.id == request_id))).one_or_none()
    if row is None:
        return None, []
    history = (await session.execute(select(RequestStatusHistory, RequestStatus.name,
        Employee.full_name).join(RequestStatus, RequestStatus.code == RequestStatusHistory.new_status_code)
        .outerjoin(Employee, Employee.id == RequestStatusHistory.changed_by_id)
        .where(RequestStatusHistory.request_id == request_id)
        .order_by(RequestStatusHistory.created_at, RequestStatusHistory.id))).all()
    return row, history
