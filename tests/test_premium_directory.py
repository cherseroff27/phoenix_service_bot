"""Directory presentation contract: unchanged routes, form names and access."""
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from html.parser import HTMLParser

from app.services import catalog_admin as directory, employees
from test_dispatch_web import web, sign_in  # noqa: F401


class FormFields(HTMLParser):
    def __init__(self, html):
        super().__init__(); self.names = set(); self.feed(html)
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('input', 'textarea', 'select', 'button') and 'name' in attrs:
            self.names.add(attrs['name'])


def data(monkeypatch):
    stamp = datetime(2026, 12, 8, tzinfo=timezone.utc)
    categories = [NS(id=1, name='Клининг', is_active=True, sort_order=0, updated_at=stamp), NS(id=2, name='Ремонт', is_active=False, sort_order=1, updated_at=stamp)]
    services = [NS(id=3, name='Уборка <script>', description='Описание', is_active=True, sort_order=0, updated_at=stamp, price=Decimal('500'), price_unit='час', category_id=1), NS(id=4, name='Мытьё окон', description='', is_active=False, sort_order=1, updated_at=stamp, price=None, price_unit='', category_id=1)]
    member = NS(id=12, full_name='Мастер <script>', role='dispatcher', phone='79900000000', specialization='Клининг', login='master', is_active=True, telegram_id=123, updated_at=stamp)
    profile = NS(id=5, full_name='Клиент <script>', phone='79900000000', is_active=True, telegram_id=123, created_at=stamp)
    request = NS(id=6, status_code='in_progress', service_name_snapshot='Уборка', created_at=stamp, scheduled_at=None)
    monkeypatch.setattr(directory,'list_categories',AsyncMock(return_value=categories))
    monkeypatch.setattr(directory,'list_services',AsyncMock(return_value=([(services[0],categories[0].name,False),(services[1],categories[0].name,True)],42,2,3)))
    monkeypatch.setattr(directory,'ordered_items',AsyncMock(return_value=services))
    monkeypatch.setattr(directory,'get_item',AsyncMock(return_value=services[0]))
    monkeypatch.setattr(directory,'list_clients',AsyncMock(return_value=([(profile,4)],42,2,3)))
    monkeypatch.setattr(directory,'client_detail',AsyncMock(return_value=(profile,[(request,'В работе')],1,1,1)))
    monkeypatch.setattr(employees,'list_employees',AsyncMock(return_value=([member],42,2,3)))
    monkeypatch.setattr(employees,'get_employee',AsyncMock(return_value=member))
    return categories,services,member,profile,request


def test_catalog_directory_table_filters_and_disabled_parent(web, monkeypatch):
    client, actor, _ = web; actor.role='admin'; data(monkeypatch); sign_in(client)
    response=client.get('/catalog?category_id=1&q=abc&page=2'); html=response.text
    assert response.status_code==200 and 'dir-table' in html and 'dir-selected' in html
    assert 'Уборка &lt;script&gt;' in html and 'Категория отключена' in html
    assert '/catalog?category_id=1&amp;order=1' in html
    assert 'category_id=1&amp;q=abc&amp;page=3' in html


def test_client_directory_and_history_role_visibility(web, monkeypatch):
    client,actor,_=web; data(monkeypatch); sign_in(client)
    html=client.get('/clients?q=abc&page=2').text
    assert 'dir-table' in html and 'Клиент &lt;script&gt;' in html and 'q=abc&amp;page=3' in html
    html=client.get('/clients/5').text
    assert 'История заявок' in html and '/requests/6' in html and '/documents/events?telegram_id=' not in html
    actor.role='admin'
    assert '/documents/events?telegram_id=123' in client.get('/clients/5').text


def test_employee_directory_filter_fields(web, monkeypatch):
    client,actor,_=web; actor.role='admin'; data(monkeypatch); sign_in(client)
    html=client.get('/employees?q=abc&role=dispatcher&activity=active&page=2').text
    assert 'dir-table' in html and 'Мастер &lt;script&gt;' in html
    assert {'q','role','activity'} <= FormFields(html).names
    assert 'activity=active' in html and 'page=3' in html


def test_editor_keeps_form_fields_and_grouping(web, monkeypatch):
    client,actor,_=web; actor.role='admin'; data(monkeypatch); sign_in(client)
    html=client.get('/catalog/service/3').text
    assert {'csrf','expected_updated_at','name','category_id','description','price','price_unit','sort_order','active'} <= FormFields(html).names
    assert 'dir-save' in html and 'dir-price-help' in html
    html=client.get('/employees/12').text
    assert {'csrf','expected_updated_at','full_name','phone','specialization','login','password','repeat_password','active','code','operation'} <= FormFields(html).names
    assert 'dir-staff-telegram' in html and 'dir-save' in html
    html=client.get('/employees/new?role=executor').text
    assert 'password' not in FormFields(html).names and 'role' in FormFields(html).names


def test_order_preserves_version_ids_and_alternative_controls(web, monkeypatch):
    client,actor,_=web; actor.role='admin'; data(monkeypatch); sign_in(client)
    html=client.get('/catalog/order?kind=service&category_id=1').text
    assert {'csrf','kind','category_id','expected_version','raw_order'} <= FormFields(html).names
    assert 'value="3,4"' in html and 'data-active="no"' in html
    assert 'dir-moves' in html and 'data-move="up"' in html and 'catalog-order.js' in html
    assert 'order-preview' in html
