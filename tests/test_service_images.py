from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.bot.catalog_screens import service_card
from app.bot.ui_config import UIConfigError
from app.bot.ui_media import MAX_UPLOAD
from app.services import catalog_admin, service_images
from test_dispatch_web import web, sign_in, csrf  # noqa: F401
from test_models import db, create_example  # noqa: F401


def raster():
    out = BytesIO()
    Image.new('RGB', (160, 80), 'orange').save(out, 'PNG')
    return out.getvalue()


def test_image_roundtrip_and_external_urls_ignored():
    encoded = service_images.encode_image(raster())
    assert encoded.startswith(service_images.PREFIX)
    data = service_images.decode_image(encoded)
    with Image.open(BytesIO(data)) as image:
        assert image.format == 'JPEG' and image.size == (160, 80)
        assert not image.getexif()
    for value in (None, '', 'https://example.com/a.jpg', '/etc/passwd',
                  'data:image/svg+xml;base64,abc', service_images.PREFIX + 'invalid'):
        assert service_images.decode_image(value) is None


@pytest.mark.parametrize('bad', [b'<svg/>', b'x'*(MAX_UPLOAD+1), b''])
def test_invalid_service_image(bad):
    with pytest.raises(UIConfigError):
        service_images.encode_image(bad)


def test_individual_service_descriptions():
    category = NS(id=1, name='Клининг')
    first = NS(id=11, name='Уборка', description='Строка 1\nСтрока 2', price=Decimal(500), price_unit='час')
    second = NS(id=12, name='Окна', description='Мытьё рам', price=None, price_unit=None)
    a, b = service_card(first, category), service_card(second, category)
    assert first.description in a.text and first.description not in b.text
    assert second.description in b.text and second.description not in a.text
    assert '500 ₽ / час' in a.text and 'По согласованию' in b.text
    assert a.rows[0][0].action.value == 'req:new:11' and b.rows[0][0].action.value == 'req:new:12'


def test_service_image_routes(web, monkeypatch):
    client, actor, _ = web
    stamp = datetime.now(timezone.utc)
    item = NS(id=2, name='Услуга', description='Описание', is_active=True, sort_order=0,
              updated_at=stamp, price=Decimal(500), price_unit='час', category_id=1, image_url=None)
    cat = NS(id=1, name='Клининг', is_active=True)
    async def save(session, **kwargs):
        assert kwargs['actor_id'] == actor.id and kwargs['service_id'] == 2
        if kwargs['expected_updated_at'] != stamp.isoformat():
            raise catalog_admin.DirectoryError('Карточка уже изменена.', 409)
        item.image_url = kwargs['image_url']
    setter = AsyncMock(side_effect=save)
    monkeypatch.setattr(catalog_admin, 'get_item', AsyncMock(return_value=item))
    monkeypatch.setattr(catalog_admin, 'list_categories', AsyncMock(return_value=[cat]))
    monkeypatch.setattr(catalog_admin, 'set_service_image', setter)
    path = '/catalog/service/2/image'
    assert client.get(path).status_code == 303
    sign_in(client)
    assert client.get(path).status_code == 403
    actor.role = 'admin'
    page = client.get('/catalog/service/2')
    assert page.status_code == 200 and 'Фотография услуги' in page.text
    form = {'csrf': csrf(page), 'expected_updated_at': stamp.isoformat(), 'action': 'upload'}
    files = {'image': ('sample.png', raster(), 'image/png')}
    assert client.post(path, data={**form, 'csrf':'bad'}, files=files).status_code == 403
    setter.assert_not_awaited()
    assert client.post(path, data=form, files={'image': ('x.svg', b'<svg/>', 'image/svg+xml')}).status_code == 400
    setter.assert_not_awaited()
    assert client.post(path, data=form, files=files).status_code == 303
    assert setter.await_count == 1
    result = client.get(path)
    assert result.status_code == 200 and result.headers['content-type'] == 'image/jpeg'
    assert result.headers['cache-control'] == 'no-store'
    assert result.content == service_images.decode_image(item.image_url)
    assert 'src="/catalog/service/2/image"' in client.get('/catalog/service/2').text
    assert 'data:image/jpeg;base64,' not in client.get('/catalog/service/2').text
    assert client.post(path, data={**form, 'expected_updated_at':'old'}, files=files).status_code == 409
    assert client.post(path, data={**form, 'action':'remove'}).status_code == 303
    assert item.image_url is None and client.get(path).status_code == 404


async def test_service_image_database(db):
    from app.database.models import Employee, Service
    from uuid import uuid4
    _, _, request = await create_example(db)
    service = await db.get(Service, request.service_id)
    admin = Employee(role='admin', full_name='Тест', login=uuid4().hex, password_hash='test-only')
    db.add(admin)
    await db.flush()
    await db.refresh(service)
    stamp = service.updated_at.isoformat()
    image = service_images.encode_image(raster())
    await catalog_admin.set_service_image(db, actor_id=admin.id, service_id=service.id,
                                          expected_updated_at=stamp, image_url=image)
    await db.refresh(service)
    assert service.image_url == image and service_images.decode_image(service.image_url)
    with pytest.raises(catalog_admin.DirectoryError) as err:
        await catalog_admin.set_service_image(db, actor_id=admin.id, service_id=service.id,
                                              expected_updated_at=stamp, image_url=None)
    assert err.value.status_code == 409
    await catalog_admin.set_service_image(db, actor_id=admin.id, service_id=service.id,
                                          expected_updated_at=service.updated_at.isoformat(), image_url=None)
    await db.refresh(service)
    assert service.image_url is None


async def test_service_screen_uses_selected_service_image(monkeypatch):
    pytest.importorskip('aiogram')
    from app.bot.handlers import catalog as handler
    cat = NS(id=1, name='Клининг')
    first = NS(id=11, name='Уборка', description='Первое описание', price=None,
               price_unit=None, category_id=1, image_url=service_images.encode_image(raster()))
    second = NS(id=12, name='Окна', description='Другое описание', price=None,
                price_unit=None, category_id=1, image_url=None)
    monkeypatch.setattr(handler.catalog, 'get_service', AsyncMock(side_effect=[first, second]))
    monkeypatch.setattr(handler.catalog, 'get_category', AsyncMock(return_value=cat))
    monkeypatch.setattr(handler.catalog, 'list_categories', AsyncMock(return_value=[cat]))
    screen1 = await handler.service_screen('session', 11, 0)
    screen2 = await handler.service_screen('session', 12, 0)
    assert screen1.illustration == service_images.decode_image(first.image_url)
    assert screen2.illustration is None
    assert first.description in screen1.text and second.description in screen2.text
    assert screen1.rows[0][0].action.value == 'req:new:11'
    assert screen2.rows[0][0].action.value == 'req:new:12'
