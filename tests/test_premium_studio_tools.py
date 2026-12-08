"""Tool layouts keep the existing backend contracts and access checks."""
from html.parser import HTMLParser
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from app.bot.ui_config import default_config
from app.bot.ui_media import update_media, MEDIA_SLOTS
from app.bot.ui_notification_config import NOTIFICATIONS
from app.services import bot_ui, bot_ui_versions as versions
from test_dispatch_web import web, sign_in, csrf  # noqa: F401
from test_bot_ui_media_notifications import image_data


class Forms(HTMLParser):
    def __init__(self, html):
        super().__init__(); self.forms=[]; self.current=None; self.nav=[]; self.in_nav=False
        self.feed(html)
    def handle_starttag(self, tag, attrs):
        a=dict(attrs)
        if tag=='form':
            self.current=(a, {}); self.forms.append(self.current)
        if tag=='input' and self.current and 'name' in a:
            self.current[1][a['name']]=a
        if tag=='nav' and a.get('aria-label')=='Инструменты Phoenix Studio': self.in_nav=True
        if tag=='a' and self.in_nav: self.nav.append(a)
    def handle_endtag(self, tag):
        if tag=='form': self.current=None
        if tag=='nav': self.in_nav=False


@pytest.fixture
def tools(web, monkeypatch):
    client, employee, _=web
    cfg=update_media(default_config(), 'home', image_data())
    monkeypatch.setattr(bot_ui, 'get_draft', AsyncMock(return_value=bot_ui.Draft(7,cfg)))
    monkeypatch.setattr(versions,'selected_id', AsyncMock(return_value=4))
    monkeypatch.setattr(versions,'history', AsyncMock(return_value=([NS(id=4,action='publish',draft_revision=7,restored_from_id=None,author='Админ',published_at='2026-12-08')],3)))
    monkeypatch.setattr(versions,'get_version', AsyncMock(return_value=(NS(id=4,content_hash=versions.digest(cfg)),cfg)))
    return client,employee


@pytest.mark.parametrize('path',['simulator','notifications','media','versions'])
def test_tools_navigation_and_access(tools,path):
    client,employee=tools
    url='/bot-ui/'+path
    assert client.get(url).status_code==303
    sign_in(client)
    assert client.get(url).status_code==403
    employee.role='admin'
    page=client.get(url)
    assert page.status_code==200
    assert 'premium/studio-tools.css' in page.text and 'premium/studio-tools.js' in page.text
    nav=Forms(page.text).nav
    assert len(nav)==5
    assert [a['href'] for a in nav if a.get('aria-current')=='page']==[url]
    assert "style-src 'self'" in page.headers['Content-Security-Policy']


def test_notification_native_fields(tools):
    client,employee=tools;sign_in(client);employee.role='admin'
    for key in NOTIFICATIONS:
        page=client.get('/bot-ui/notifications?key='+key)
        assert page.status_code==200
        forms=[(a,b) for a,b in Forms(page.text).forms if a.get('id')=='studio-notice-form']
        assert len(forms)==1
        a,fields=forms[0]
        assert a['action']=='/bot-ui/notifications'
        assert set(fields)=={'csrf','revision','key','heading'}
        assert fields['key']['value']==key and fields['revision']['value']=='7'
        assert 'form="studio-notice-form"' in page.text
        assert 'data-notice-mode' in page.text


def test_media_native_forms(tools):
    client,employee=tools;sign_in(client);employee.role='admin'
    page=client.get('/bot-ui/media')
    forms=[(a,b) for a,b in Forms(page.text).forms if a.get('action','').startswith('/bot-ui/media/')]
    assert len(forms)==len(MEDIA_SLOTS)+1
    for a,fields in forms:
        action=fields['action']['value']
        assert set(fields)==({'csrf','revision','action','image'} if action=='upload' else {'csrf','revision','action'})
        assert fields['revision']['value']=='7'
        if action=='upload': assert a['enctype']=='multipart/form-data'
    assert '/bot-ui/media/home/7' in page.text
    assert 'Изображение не выбрано' in page.text


def test_version_forms_and_pagination(tools):
    client,employee=tools;sign_in(client);employee.role='admin'
    page=client.get('/bot-ui/versions?inspect=4')
    assert page.status_code==200 and 'no-store'==page.headers['Cache-Control']
    forms=[fields for a,fields in Forms(page.text).forms if a.get('action')=='/bot-ui/versions']
    assert [f['action']['value'] for f in forms]==['publish','default','restore']
    for fields in forms:
        assert set(fields)=={'csrf','revision','selected','action','confirm'} | ({'source'} if fields['action']['value']=='restore' else set())
        assert fields['revision']['value']=='7' and fields['selected']['value']=='4'
        assert 'required' in fields['confirm'] and 'checked' not in fields['confirm']
    assert forms[-1]['source']['value']=='4'
    assert '/bot-ui/versions?before=3' in page.text


def test_editor_has_shared_tool_navigation_on_every_screen(tools):
    from app.bot.ui_registry import REGISTRY
    client,employee=tools
    sign_in(client);employee.role='admin'
    expected=['/bot-ui','/bot-ui/simulator','/bot-ui/notifications','/bot-ui/media','/bot-ui/versions']
    for url in ['/bot-ui', *('/bot-ui/screens/'+key for key in REGISTRY)]:
        page=client.get(url)
        assert page.status_code==200
        assert 'premium/studio-tools.css' in page.text
        nav=Forms(page.text).nav
        assert [a['href'] for a in nav]==expected
        assert [a['href'] for a in nav if a.get('aria-current')=='page']==['/bot-ui']
        assert page.text.index('aria-label="Инструменты Phoenix Studio"') < page.text.index('class="studio-grid"')
        assert 'form="studio-editor"' in page.text
        assert "style-src 'self'" in page.headers['Content-Security-Policy']
