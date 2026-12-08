"""Catalogue maintenance and read-only client directory."""
import hashlib
from asyncio import to_thread
import json
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.orm import defer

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
    return (await session.scalars(select(ServiceCategory).order_by(ServiceCategory.sort_order, ServiceCategory.name, ServiceCategory.id))).all()


async def list_services(session, *, category_id=0, search='', page=1):
    q = select(Service, ServiceCategory.name, ServiceCategory.is_active).options(defer(Service.image_url)).join(ServiceCategory, ServiceCategory.id == Service.category_id)
    if category_id:
        q = q.where(Service.category_id == category_id)
    if search:
        q = q.where(Service.name.icontains(search, autoescape=True))
    return await paged(session, q, page, ServiceCategory.sort_order, ServiceCategory.name, ServiceCategory.id, Service.sort_order, Service.name, Service.id)


async def paged(session, query, page, *order):
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(page, pages))
    rows = (await session.execute(query.order_by(*order).offset((page-1)*PAGE_SIZE).limit(PAGE_SIZE))).all()
    return rows, total, page, pages


async def get_item(session, kind, item_id):
    model = ServiceCategory if kind == 'category' else Service
    return await session.get(model, item_id)


# All catalogue writes take the same transaction-scoped PostgreSQL lock.
# It also serializes insertion/moves with reordering, including empty scopes.
CATALOG_LOCK = 0x50484F454E4958
MAX_ORDER = 999999


async def lock_catalog(session, actor_id):
    actor = await session.scalar(select(Employee).where(Employee.id == actor_id).with_for_update().execution_options(populate_existing=True))
    if actor is None or not actor.is_active or actor.role != 'admin':
        raise DirectoryError('Доступ разрешён только администратору.', 403)
    await session.execute(select(func.pg_advisory_xact_lock(CATALOG_LOCK)))


async def ordered_items(session, kind, category_id=0, *, lock=False):
    if kind == 'category' and category_id == 0:
        model = ServiceCategory
        query = select(model)
    elif kind == 'service' and 0 < category_id <= 2**63-1:
        model = Service
        query = select(model).options(defer(Service.image_url)).where(model.category_id == category_id)
    else:
        raise DirectoryError('Выберите категорию или услуги.', 400)
    query = query.order_by(model.sort_order, model.name, model.id).execution_options(populate_existing=True)
    if lock:
        query = query.with_for_update()
    return list((await session.scalars(query)).all())


def order_version(items, kind, category_id):
    # Include hidden items and all membership/order changes. IDs remain exact integers.
    data = [kind, category_id, [[item.id, item.sort_order, item.name, item.is_active,
             item.updated_at.isoformat()] for item in items]]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def parse_order(raw):
    if not raw or len(raw) > 200000:
        raise DirectoryError('Некорректный список элементов.')
    parts = raw.split(',')
    if len(parts) > 10000 or any(not p.isascii() or not p.isdecimal() or len(p) > 19 or not 0 < int(p) <= 2**63-1 for p in parts):
        raise DirectoryError('Некорректный список элементов.')
    ids = [int(p) for p in parts]
    if len(ids) != len(set(ids)):
        raise DirectoryError('Элементы не должны повторяться.')
    return ids


async def reorder_items(session, *, actor_id, kind, category_id, expected_version, raw_order):
    await lock_catalog(session, actor_id)
    ids = parse_order(raw_order)
    if not ((kind == 'category' and category_id == 0) or (kind == 'service' and 0 < category_id <= 2**63-1)):
        raise DirectoryError('Выберите категорию или услуги.')
    if kind == 'service' and await session.get(ServiceCategory, category_id) is None:
        raise DirectoryError('Категория не найдена.', 404)
    items = await ordered_items(session, kind, category_id, lock=True)
    if order_version(items, kind, category_id) != expected_version:
        raise DirectoryError('Каталог уже изменён. Проверьте текущий порядок и повторите действие.', 409)
    by_id = {item.id: item for item in items}
    if set(ids) != set(by_id):
        raise DirectoryError('Список должен содержать все элементы выбранного раздела, без посторонних записей.')
    for position, item_id in enumerate(ids):
        item = by_id[item_id]
        if item.sort_order != position:
            item.sort_order = position
            item.updated_at = func.clock_timestamp()
    await session.flush()


async def next_order(session, kind, category_id):
    items = await ordered_items(session, kind, category_id, lock=True)
    highest = max((item.sort_order for item in items), default=-1)
    if highest < MAX_ORDER:
        return max(0, highest + 1)
    if len(items) > MAX_ORDER:
        raise DirectoryError('Слишком много элементов в разделе.')
    for position, item in enumerate(items):
        if item.sort_order != position:
            item.sort_order = position
            item.updated_at = func.clock_timestamp()
    return len(items)


async def save_item(session, *, actor_id, kind, item_id=None, expected_updated_at='', category_id=0, **fields):
    values = clean_fields(kind, **fields)
    await lock_catalog(session, actor_id)
    model = ServiceCategory if kind == 'category' else Service
    if kind == 'service':
        if not 0 < category_id <= 2**63-1 or await session.get(ServiceCategory, category_id) is None:
            raise DirectoryError('Выберите существующую категорию.')
        values['category_id'] = category_id
    scope = category_id if kind == 'service' else 0
    if item_id is None:
        values['sort_order'] = await next_order(session, kind, scope)
        item = model(code=f'{kind}-{uuid4().hex}', **values)
        session.add(item)
    else:
        item = await session.scalar(select(model).where(model.id == item_id).with_for_update().execution_options(populate_existing=True))
        if item is None:
            raise DirectoryError('Запись не найдена.', 404)
        if item.updated_at.isoformat() != expected_updated_at:
            raise DirectoryError('Карточка уже изменена. Проверьте актуальные данные.', 409)
        # Ordinary edits (including hide/show) preserve the slot. Moves append.
        values['sort_order'] = (await next_order(session, kind, scope)
            if kind == 'service' and item.category_id != category_id else item.sort_order)
        for key, value in values.items():
            setattr(item, key, value)
    await session.flush()
    return item


async def list_clients(session, *, search='', page=1):
    count = select(func.count(ServiceRequest.id)).where(ServiceRequest.client_id == User.id, ServiceRequest.trashed_at.is_(None)).correlate(User).scalar_subquery()
    q = select(User, count.label('request_count'))
    if search:
        q = q.where(or_(User.full_name.icontains(search, autoescape=True), User.phone.contains(search, autoescape=True)))
    return await paged(session, q, page, User.created_at.desc(), User.id.desc())


async def client_detail(session, client_id, page=1):
    client = await session.get(User, client_id)
    if client is None:
        return None, [], 0, 1, 1
    q = select(ServiceRequest, RequestStatus.name).join(RequestStatus, RequestStatus.code == ServiceRequest.status_code).where(ServiceRequest.client_id == client_id, ServiceRequest.trashed_at.is_(None))
    rows, total, page, pages = await paged(session, q, page, ServiceRequest.created_at.desc(), ServiceRequest.id.desc())
    return client, rows, total, page, pages


async def set_service_image(session, *, actor_id, service_id, expected_updated_at, image_url):
    """Use the same catalogue lock/version as ordinary service edits."""
    from app.services.service_images import decode_image
    if image_url is not None and await to_thread(decode_image, image_url) is None:
        raise DirectoryError('Недопустимое изображение.')
    await lock_catalog(session, actor_id)
    item = await session.scalar(select(Service).where(Service.id == service_id)
                                .with_for_update().execution_options(populate_existing=True))
    if item is None:
        raise DirectoryError('Услуга не найдена.', 404)
    if item.updated_at.isoformat() != expected_updated_at:
        raise DirectoryError('Карточка уже изменена. Проверьте актуальные данные.', 409)
    item.image_url = image_url
    item.updated_at = func.clock_timestamp()
    await session.flush()
