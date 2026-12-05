"""Catalogue maintenance and read-only client directory."""
from uuid import uuid4

from sqlalchemy import func, or_, select

from app.database.models import Employee, Service, ServiceCategory, ServiceRequest, RequestStatus, User
from app.services.dispatch_actions import parse_price, DispatchError

PAGE_SIZE = 20


class DirectoryError(ValueError):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def clean_fields(kind, *, name, active, sort_order, description='', price='', price_unit=''):
    def clean(value, limit, required=False):
        value = value.strip()
        if (required and not value) or len(value) > limit or '\x00' in value:
            raise DirectoryError(f'Некорректное поле: требуется не более {limit} символов.')
        return value
    if kind not in ('category', 'service') or active not in ('yes', 'no'):
        raise DirectoryError('Недопустимый тип или статус.')
    if not sort_order.isascii() or not sort_order.isdecimal() or len(sort_order) > 6:
        raise DirectoryError('Порядок сортировки: целое число от 0 до 999999.')
    result = dict(name=clean(name, 200, True), is_active=active == 'yes', sort_order=int(sort_order))
    if kind == 'service':
        try:
            amount = parse_price(price)
        except DispatchError as exc:
            raise DirectoryError(str(exc)) from exc
        result.update(description=clean(description, 3000), price=amount,
                      price_unit=clean(price_unit, 100) or None)
    return result


async def list_categories(session):
    return (await session.scalars(select(ServiceCategory).order_by(ServiceCategory.sort_order, ServiceCategory.id))).all()


async def list_services(session, *, category_id=0, search='', page=1):
    q = select(Service, ServiceCategory.name, ServiceCategory.is_active).join(ServiceCategory, ServiceCategory.id == Service.category_id)
    if category_id:
        q = q.where(Service.category_id == category_id)
    if search:
        q = q.where(Service.name.icontains(search, autoescape=True))
    return await paged(session, q, page, ServiceCategory.sort_order, Service.sort_order, Service.id)


async def paged(session, query, page, *order):
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(page, pages))
    rows = (await session.execute(query.order_by(*order).offset((page-1)*PAGE_SIZE).limit(PAGE_SIZE))).all()
    return rows, total, page, pages


async def get_item(session, kind, item_id):
    model = ServiceCategory if kind == 'category' else Service
    return await session.get(model, item_id)


async def save_item(session, *, actor_id, kind, item_id=None, expected_updated_at='', category_id=0, **fields):
    values = clean_fields(kind, **fields)
    actor = await session.scalar(select(Employee).where(Employee.id == actor_id).with_for_update().execution_options(populate_existing=True))
    if actor is None or not actor.is_active or actor.role != 'admin':
        raise DirectoryError('Доступ разрешён только администратору.', 403)
    model = ServiceCategory if kind == 'category' else Service
    if kind == 'service':
        if not 0 < category_id <= 2**63-1 or await session.get(ServiceCategory, category_id) is None:
            raise DirectoryError('Выберите существующую категорию.')
        values['category_id'] = category_id
    if item_id is None:
        item = model(code=f'{kind}-{uuid4().hex}', **values)
        session.add(item)
    else:
        item = await session.scalar(select(model).where(model.id == item_id).with_for_update().execution_options(populate_existing=True))
        if item is None:
            raise DirectoryError('Запись не найдена.', 404)
        if item.updated_at.isoformat() != expected_updated_at:
            raise DirectoryError('Карточка уже изменена. Проверьте актуальные данные.', 409)
        for key, value in values.items():
            setattr(item, key, value)
    await session.flush()
    return item


async def list_clients(session, *, search='', page=1):
    count = select(func.count(ServiceRequest.id)).where(ServiceRequest.client_id == User.id).correlate(User).scalar_subquery()
    q = select(User, count.label('request_count'))
    if search:
        q = q.where(or_(User.full_name.icontains(search, autoescape=True), User.phone.contains(search, autoescape=True)))
    return await paged(session, q, page, User.created_at.desc(), User.id.desc())


async def client_detail(session, client_id, page=1):
    client = await session.get(User, client_id)
    if client is None:
        return None, [], 0, 1, 1
    q = select(ServiceRequest, RequestStatus.name).join(RequestStatus, RequestStatus.code == ServiceRequest.status_code).where(ServiceRequest.client_id == client_id)
    rows, total, page, pages = await paged(session, q, page, ServiceRequest.created_at.desc(), ServiceRequest.id.desc())
    return client, rows, total, page, pages
