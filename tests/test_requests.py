from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from app.config import get_settings
from app.database.models import (
    Employee, Notification, RequestStatusHistory, Service, ServiceCategory,
    ServiceRequest, User,
)
from app.database.session import create_engine, create_session_factory
from app.services import requests


def test_request_comment_validation():
    assert requests.validate_comment('  Нужно устранить протечку.  ') == 'Нужно устранить протечку.'
    for value in ('', '   ', 'x' * 2001, '\x00'):
        with pytest.raises(requests.RequestError):
            requests.validate_comment(value)
    assert len(requests.validate_comment('x' * 2000)) == 2000


def test_request_public_card():
    r = ServiceRequest(id=123, service_name_snapshot='Сантехника', priority='urgent',
                       catalog_price_snapshot=Decimal('1250'), catalog_price_unit_snapshot='час',
                       agreed_price=Decimal('1500'), comment='Протечка', internal_comment='SECRET',
                       client_phone_snapshot='79900000000', rejection_reason='PRIVATE',
                       created_at=datetime(2026, 12, 4, 10, tzinfo=timezone.utc))
    result = requests.request_text(r, 'Согласована')
    for value in ('ФН-000123', 'Сантехника', 'Срочно', '04.12.2026 13:00', '1 250 ₽ / час', '1 500 ₽', 'Протечка', 'Согласована'):
        assert value in result
    for value in ('SECRET', 'PRIVATE', '79900000000'):
        assert value not in result


@pytest.fixture
async def example():
    settings = get_settings()
    engine = create_engine(testing=True)
    try:
        async with create_session_factory(engine)() as session:
            actual = await session.scalar(text('SELECT current_database()'))
            assert actual == settings.test_postgres_db and actual != settings.postgres_db
            assert actual.endswith('_test_db')
            try:
                code = uuid4().hex
                user = User(telegram_id=uuid4().int % (2**62) + 1, full_name='Тестовый Клиент', phone='79901234567')
                other = User(telegram_id=uuid4().int % (2**62) + 1, full_name='Другой Клиент', phone='79901234568')
                category = ServiceCategory(code=code, name='Тестовая категория')
                employee = Employee(full_name='Тестовый Диспетчер', role='dispatcher', login=code,
                                    password_hash='test-only', telegram_id=uuid4().int % (2**62) + 1)
                executor = Employee(full_name='Тестовый Исполнитель', role='executor', telegram_id=uuid4().int % (2**62) + 1)
                session.add_all([user, other, category, employee, executor])
                await session.flush()
                service = Service(category_id=category.id, code=code, name='Тестовая услуга', price=Decimal('1250'), price_unit='час')
                session.add(service)
                await session.flush()
                yield session, user, other, category, service, employee, executor
            finally:
                await session.rollback()
    finally:
        await engine.dispose()


async def make_request(session, user, service, key=None):
    return await requests.create_request(session, telegram_id=user.telegram_id,
        service_id=service.id, priority='urgent', comment='Тестовая заявка', idempotency_key=key or uuid4())


async def test_create_request_and_retry(example):
    session, user, _, _, service, employee, executor = example
    key = uuid4()
    first = await make_request(session, user, service, key)
    again = await make_request(session, user, service, key)
    assert first.id == again.id
    assert first.status_code == 'new'
    assert first.client_phone_snapshot == user.phone
    assert first.service_name_snapshot == service.name
    assert first.catalog_price_snapshot == Decimal('1250')
    assert await session.scalar(select(func.count()).select_from(ServiceRequest).where(ServiceRequest.idempotency_key == key)) == 1
    history = (await session.scalars(select(RequestStatusHistory).where(RequestStatusHistory.request_id == first.id))).all()
    assert len(history) == 1 and history[0].new_status_code == 'new' and history[0].old_status_code is None
    events = (await session.scalars(select(Notification).where(Notification.request_id == first.id))).all()
    assert sum(e.recipient_telegram_id == employee.telegram_id and e.event_type == 'request.created' and e.state == 'pending' for e in events) == 1
    assert all(e.recipient_telegram_id != executor.telegram_id for e in events)


async def test_request_access_isolation(example):
    session, user, other, _, service, _, _ = example
    key = uuid4()
    first = await make_request(session, user, service, key)
    assert (await requests.get_request(session, user.telegram_id, first.id))[0].id == first.id
    assert await requests.get_request(session, other.telegram_id, first.id) is None
    assert (await requests.list_requests(session, other.telegram_id))[0] == []
    with pytest.raises(requests.RequestError):
        await make_request(session, other, service, key)
    user.is_active = False
    await session.flush()
    assert await requests.get_request(session, user.telegram_id, first.id) is None
    with pytest.raises(requests.RequestError):
        await make_request(session, user, service)


async def test_request_visibility_and_snapshots(example):
    session, user, _, category, service, _, _ = example
    first = await make_request(session, user, service)
    original_name = service.name
    service.name = 'Новое название'
    service.price = Decimal('2000')
    await session.flush()
    assert first.service_name_snapshot == original_name and first.catalog_price_snapshot == Decimal('1250')
    service.is_active = False
    await session.flush()
    with pytest.raises(requests.RequestError):
        await make_request(session, user, service)
    service.is_active = True
    category.is_active = False
    await session.flush()
    with pytest.raises(requests.RequestError):
        await make_request(session, user, service)
    assert (await requests.get_request(session, user.telegram_id, first.id))[0].id == first.id


async def test_request_history_pagination(example):
    session, user, _, _, service, _, _ = example
    ids = [(await make_request(session, user, service)).id for _ in range(6)]
    rows, page, pages = await requests.list_requests(session, user.telegram_id, 0)
    assert (page, pages) == (0, 2)
    assert [r.id for r, _ in rows] == list(reversed(ids[1:]))
    rows, page, pages = await requests.list_requests(session, user.telegram_id, 99)
    assert (page, pages) == (1, 2) and [r.id for r, _ in rows] == ids[:1]


async def test_archive_separate_from_client_history(example):
    from app.services import request_archive, dispatch, dispatch_actions
    session, user, other, _, service, employee, _ = example
    r = await make_request(session, user, service)
    r.dispatcher_id = employee.id
    await session.flush()
    with pytest.raises(dispatch_actions.DispatchError):
        await request_archive.change(session, request_id=r.id, actor_id=employee.id, expected_event=0, action='archive')
    r.status_code = 'completed'
    await session.flush()
    assert not (await requests.list_requests(session, user.telegram_id))[0]
    assert (await requests.list_requests(session, user.telegram_id, history=True))[0][0][0].id == r.id
    assert not (await requests.list_requests(session, other.telegram_id, history=True))[0]
    search = 'ФН-'+str(r.id)
    assert (await dispatch.list_dispatch_requests(session, search=search))[1] == 1
    await request_archive.change(session, request_id=r.id, actor_id=employee.id, expected_event=0, action='archive')
    assert (await dispatch.list_dispatch_requests(session, search=search))[1] == 0
    assert any(row[0].id == r.id for row in (await dispatch.list_dispatch_requests(session, search=search, archived=True))[0])
    events = await request_archive.history(session, r.id)
    assert events[0][0].action == 'archive'
    await request_archive.change(session, request_id=r.id, actor_id=employee.id, expected_event=events[0][0].id, action='restore')
    assert any(row[0].id == r.id for row in (await dispatch.list_dispatch_requests(session, search=search))[0])
    assert len(await request_archive.history(session, r.id)) == 2
    assert r.status_code == 'completed'
    assert (await requests.list_requests(session, user.telegram_id, history=True))[0][0][0].id == r.id


async def test_repeat_order_database(example):
    session, user, other, category, service, _, _ = example
    old = await make_request(session, user, service)
    with pytest.raises(requests.RequestError):
        await requests.repeat_service(session, user.telegram_id, old.id)
    old.status_code = 'completed'
    old.address = 'Старый адрес'
    old.agreed_price = Decimal('3000')
    old.internal_comment = 'Служебная информация'
    old.scheduled_at = datetime(2026, 12, 4, tzinfo=timezone.utc)
    await session.flush()
    with pytest.raises(requests.RequestError):
        await requests.repeat_service(session, other.telegram_id, old.id)
    service.price = Decimal('2000')
    service.name = 'Текущее название'
    await session.flush()
    offer = await requests.repeat_service(session, user.telegram_id, old.id)
    snapshot = requests.catalog_snapshot(offer)
    assert snapshot == ('Текущее название', Decimal('2000'), 'час')
    service.price = Decimal('2300')
    await session.flush()
    key = uuid4()
    args = dict(telegram_id=user.telegram_id, service_id=offer.id, priority='normal', comment='Новая задача', idempotency_key=key)
    with pytest.raises(requests.CatalogChanged):
        await requests.create_request(session, **args, expected_catalog=snapshot)
    assert await session.scalar(select(func.count()).select_from(ServiceRequest).where(ServiceRequest.idempotency_key == key)) == 0
    new = await requests.create_request(session, **args, expected_catalog=requests.catalog_snapshot(service))
    assert new.id != old.id and new.status_code == 'new' and old.status_code == 'completed'
    assert new.catalog_price_snapshot == Decimal('2300') and old.catalog_price_snapshot == Decimal('1250')
    assert new.service_name_snapshot == 'Текущее название' and new.comment == 'Новая задача'
    assert new.priority == 'normal' and all(getattr(new, field) is None for field in ('address','agreed_price','scheduled_at','internal_comment','dispatcher_id','rejection_reason'))
    assert (await requests.create_request(session, **args, expected_catalog=snapshot)).id == new.id
    service.is_active = False
    await session.flush()
    with pytest.raises(requests.RequestError):
        await requests.repeat_service(session, user.telegram_id, old.id)
    service.is_active = True
    category.is_active = False
    await session.flush()
    with pytest.raises(requests.RequestError):
        await requests.repeat_service(session, user.telegram_id, old.id)


async def test_bulk_archive_database(example):
    from app.services import request_archive, dispatch_actions, dispatch
    session, user, _, _, service, employee, _ = example
    first, second = [await make_request(session, user, service) for _ in range(2)]
    first.status_code = 'completed'
    first.dispatcher_id = employee.id
    second.dispatcher_id = employee.id
    await session.flush()
    ids = [first.id, second.id]
    selection = [f'{i}:0' for i in ids]
    with pytest.raises(dispatch_actions.DispatchError):
        await request_archive.bulk_archive(session, actor_id=employee.id, selection=selection)
    assert not await request_archive.history(session, ids[0])
    second.status_code = 'rejected'
    await session.flush()
    assert await request_archive.bulk_archive(session, actor_id=employee.id, selection=selection) == 2
    for i in ids:
        assert (await request_archive.history(session, i))[0][0].action == 'archive'
        assert (await dispatch.list_dispatch_requests(session, search=f'ФН-{i}', archived=True))[1] == 1
    with pytest.raises(dispatch_actions.DispatchError):
        await request_archive.bulk_archive(session, actor_id=employee.id, selection=selection)
    for i in ids:
        assert len(await request_archive.history(session, i)) == 1
