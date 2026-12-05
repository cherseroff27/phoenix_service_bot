from decimal import Decimal
from uuid import uuid4

from sqlalchemy import text

from app.config import get_settings
from app.database.models import Service, ServiceCategory
from app.database.session import create_engine, create_session_factory
from app.services.catalog import (format_price, get_category, get_service, list_categories,
                                  list_services, paginate, service_text)


def test_catalog_price_format():
    assert format_price(Decimal('1250'), 'час') == '1 250 ₽ / час'
    assert format_price(Decimal('5000')) == '5 000 ₽'
    assert format_price(Decimal('1250.50')) == '1 250,50 ₽'
    assert format_price(None) == 'По согласованию'
    assert format_price(Decimal('0')) == '0 ₽'


def test_catalog_pagination():
    assert paginate(list(range(15)), 0) == (list(range(6)), 0, 3)
    assert paginate(list(range(15)), 2) == ([12, 13, 14], 2, 3)
    assert paginate(list(range(15)), 99) == ([12, 13, 14], 2, 3)
    assert paginate([], 5) == ([], 0, 1)


def test_service_card():
    s = Service(name='Уборка', description='Описание', price=Decimal('5000'))
    result = service_text(s)
    assert 'Уборка' in result and 'Описание' in result and '5 000 ₽' in result
    assert 'диспетчер' in result
    s.description = '  '
    assert 'Подробности уточнит' in service_text(s)


async def test_catalog_visibility_and_live_changes():
    settings = get_settings()
    engine = create_engine(testing=True)
    try:
        async with create_session_factory(engine)() as session:
            database = await session.scalar(text('SELECT current_database()'))
            assert database == settings.test_postgres_db and database != settings.postgres_db
            assert database.endswith('_test_db')
            try:
                code = uuid4().hex
                category = ServiceCategory(code=code, name='Test catalogue', sort_order=99)
                session.add(category)
                await session.flush()
                first = Service(category_id=category.id, code=code+'.a', name='A', price=Decimal('10'), sort_order=2)
                second = Service(category_id=category.id, code=code+'.b', name='B', price=Decimal('20'), sort_order=1)
                hidden = Service(category_id=category.id, code=code+'.c', name='C', is_active=False)
                session.add_all([first, second, hidden])
                await session.flush()
                assert category.id in [c.id for c in await list_categories(session)]
                assert [s.id for s in await list_services(session, category.id)] == [second.id, first.id]
                assert await get_service(session, hidden.id) is None
                first.price = Decimal('35')
                await session.flush()
                assert (await get_service(session, first.id)).price == Decimal('35')
                category.is_active = False
                await session.flush()
                assert await get_category(session, category.id) is None
                assert category.id not in [c.id for c in await list_categories(session)]
                assert await list_services(session, category.id) == []
                assert await get_service(session, first.id) is None
            finally:
                await session.rollback()
    finally:
        await engine.dispose()
