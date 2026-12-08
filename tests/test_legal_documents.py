"""Legal constructor tests; real PostgreSQL case rolls back all changes."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.config import get_settings
from app.database.models import Employee, LegalVersion
from app.database.session import create_engine, create_session_factory
from app.services import legal
from test_dispatch_web import csrf, sign_in, web  # noqa: F401


@pytest.mark.parametrize('kind', list(legal.KINDS))
def test_default_templates(kind):
    body = legal.render_template(legal.DEFAULT_TEMPLATES[kind], legal.clean_company(legal.DEFAULT_COMPANY))
    assert 'ООО «Феникс-Трэйд»' in body and '{{' not in body and '[УТОЧНИТЬ:' in body
    assert 'Германия' not in body


@pytest.mark.parametrize('template', ['', '{{unknown}}', '{{company_name.__class__}}', '{% for x in y %}', '{{ company_name }}', 'a\x00', 'a'*30001])
def test_invalid_templates(template):
    with pytest.raises(legal.LegalError):
        legal.render_template(template, legal.DEFAULT_COMPANY)


@pytest.mark.parametrize('field,value', [('inn','abc'), ('email','no'), ('ogrn','123'), ('company_name',''), ('company_name','{{inn}}'), ('bot_username','wrong')])
def test_invalid_company(field,value):
    with pytest.raises(legal.LegalError):
        legal.clean_company({**legal.DEFAULT_COMPANY,field:value})


def test_render_and_revision():
    body = legal.render_template('Компания {{company_name}}\r\nИНН {{inn}}',legal.DEFAULT_COMPANY)
    assert body == 'Компания ООО «Феникс-Трэйд»\nИНН 9001015172'
    a = legal.snapshot_token(legal.DEFAULT_COMPANY,'текст',1,2)
    assert a != legal.snapshot_token(legal.DEFAULT_COMPANY,'текст',1,3)
    assert a != legal.snapshot_token(legal.DEFAULT_COMPANY,'текст',2,2)
    assert a != legal.snapshot_token(legal.DEFAULT_COMPANY,'другой текст',1,2)


def test_telegram_chunks():
    value = ('Соглашение 😀\n'*4000)
    chunks = legal.telegram_chunks(value)
    assert ''.join(chunks)==value
    assert all(len(c.encode('utf-16-le'))//2<=3500 for c in chunks)


async def test_publish_needs_confirmation_and_resolved_text(monkeypatch):
    session = SimpleNamespace(add=lambda row: pytest.fail('Unexpected publication'), flush=AsyncMock())
    lock = AsyncMock()
    monkeypatch.setattr(legal,'lock_admin',lock)
    with pytest.raises(legal.LegalError):
        await legal.publish(session,1,'terms','token','')
    lock.assert_not_awaited()
    monkeypatch.setattr(legal,'draft_data',AsyncMock(return_value={'token':'token','draft_revision':1,'body':'[УТОЧНИТЬ: тест]'}))
    with pytest.raises(legal.LegalError, match='Предпросмотр устарел'):
        await legal.publish(session,1,'terms','stale','yes')
    with pytest.raises(legal.LegalError, match='пометки'):
        await legal.publish(session,1,'terms','token','yes')


def test_legal_web_access(web):
    client, actor, _ = web
    assert client.get('/documents').status_code == 303
    sign_in(client)
    assert client.get('/documents').status_code == 403
    assert client.post('/documents/terms/publish',data={'csrf':csrf(client.get('/requests')),'expected_token':'x','confirmed':'yes'}).status_code==403
    assert 'href="/documents"' not in client.get('/requests').text
    actor.role='admin'
    assert 'href="/documents"' in client.get('/requests').text


def test_legal_web_preview_publish_and_public(web,monkeypatch):
    client,actor,_=web
    actor.role='admin'
    draft={'kind':'terms','template':'<script>x</script> {{inn}}','body':'<script>x</script> 9001015172',
           'token':'abc','draft_revision':1,'company':legal.DEFAULT_COMPANY}
    version=SimpleNamespace(number=1,body=draft['body'],published_at=datetime.now(timezone.utc),content_hash=legal.digest(draft['body']),published_by_id=1)
    monkeypatch.setattr(legal,'company_data',AsyncMock(return_value=(legal.DEFAULT_COMPANY,1)))
    monkeypatch.setattr(legal,'activation_preview',AsyncMock(return_value={'record':None,'ready':False,'versions':{},'token':'test'}))
    monkeypatch.setattr(legal,'draft_data',AsyncMock(return_value=draft.copy()))
    monkeypatch.setattr(legal,'history',AsyncMock(return_value=[]))
    monkeypatch.setattr(legal,'current_version',AsyncMock(return_value=None))
    save=AsyncMock()
    monkeypatch.setattr(legal,'save_draft',save)
    publish=AsyncMock(return_value=version)
    monkeypatch.setattr(legal,'publish',publish)
    assert client.get('/legal/terms').status_code==404
    assert '9001015172' not in client.get('/legal').text
    sign_in(client)
    assert client.get('/documents').status_code==200
    assert client.get('/documents/company').status_code==200
    page=client.get('/documents/terms')
    assert page.status_code==200 and '&lt;script&gt;' in page.text and 'legal-editor.js' in page.text
    assert client.get('/documents/unknown').status_code==404
    assert client.post('/documents/terms',data={'csrf':'bad','expected_token':'abc','template':draft['template']}).status_code==403
    save.assert_not_awaited()
    assert client.post('/documents/terms',data={'csrf':csrf(page),'expected_token':'abc','template':draft['template']}).headers['location']=='/documents/terms/preview'
    preview=client.get('/documents/terms/preview')
    assert '&lt;script&gt;' in preview.text and '<script>x</script>' not in preview.text
    assert client.post('/documents/terms/publish',data={'csrf':csrf(preview),'expected_token':'abc','confirmed':'yes'}).headers['location']=='/legal/terms/1'
    publish.assert_awaited_once()
    monkeypatch.setattr(legal,'current_version',AsyncMock(return_value=version))
    monkeypatch.setattr(legal,'version_by_number',AsyncMock(return_value=version))
    public=client.get('/legal/terms/1')
    assert public.status_code==200 and '&lt;script&gt;' in public.text and '<script>x</script>' not in public.text
    assert 'name="csrf"' not in public.text


async def test_legal_database():
    settings=get_settings()
    engine=create_engine(testing=True)
    try:
        async with create_session_factory(engine)() as session:
            actual=await session.scalar(text('SELECT current_database()'))
            assert actual==settings.test_postgres_db and actual!=settings.postgres_db and actual.endswith('_test_db')
            # Transaction rolled back on exit; use fresh test DB state, not production.
            actor=Employee(full_name='Юридический тест',role='admin',login=uuid4().hex,password_hash='test-only')
            session.add(actor)
            await session.flush()
            company,rev=await legal.company_data(session)
            company={**company,'company_name':'Тестовая компания '+uuid4().hex}
            await legal.save_company(session,actor.id,company,rev)
            draft=await legal.draft_data(session,'terms')
            await legal.save_draft(session,actor.id,'terms','Тестовая редакция: {{company_name}}',draft['token'])
            draft=await legal.draft_data(session,'terms')
            first=await legal.publish(session,actor.id,'terms',draft['token'],'yes')
            number, body, vid=first.number,first.body,first.id
            await legal.save_company(session,actor.id,{**company,'company_name':'Другая компания'},rev+1)
            assert (await legal.version_by_number(session,'terms',number)).body==body
            with pytest.raises(legal.LegalError,match='устарел'):
                await legal.publish(session,actor.id,'terms',draft['token'],'yes')
            new=await legal.draft_data(session,'terms')
            second=await legal.publish(session,actor.id,'terms',new['token'],'yes')
            assert second.number==number+1 and 'Другая компания' in second.body
            assert (await legal.current_version(session,'terms')).id==second.id
            with pytest.raises(DBAPIError):
                async with session.begin_nested():
                    await session.execute(text('UPDATE legal_versions SET body=:body WHERE id=:id'),{'body':'changed','id':vid})
            await session.rollback()
    finally:
        await engine.dispose()


def test_real_legal_migration_graph():
    from pathlib import Path
    from scripts.rehearse_migration import migration_path
    config=Path(__file__).resolve().parents[1]/'alembic.ini'
    assert migration_path(config,'20261205_02','20261208_02')==['20261207_01','20261207_02','20261207_03','20261207_04','20261208_01','20261208_02']


async def test_publication_snapshot_uses_server_data(monkeypatch):
    draft={'token':'x','draft_revision':1,'body':'Текст компании','company':dict(legal.DEFAULT_COMPANY),'template':'{{company_name}}'}
    rows=[]
    session=SimpleNamespace(add=rows.append,flush=AsyncMock())
    monkeypatch.setattr(legal,'lock_admin',AsyncMock())
    monkeypatch.setattr(legal,'draft_data',AsyncMock(return_value=draft))
    monkeypatch.setattr(legal,'current_version',AsyncMock(return_value=SimpleNamespace(number=3,content_hash='old')))
    result=await legal.publish(session,12,'terms','x','yes')
    assert result is rows[0] and result.number==4 and result.body==draft['body']
    assert result.content_hash==legal.digest(result.body) and result.published_by_id==12
    assert result.company_snapshot==draft['company'] and result.template_snapshot==draft['template']


@pytest.mark.parametrize('operation,status,message', [
    ('company', 400, 'Некорректные реквизиты'),
    ('company', 409, 'Реквизиты уже изменены'),
    ('draft', 400, 'Некорректная переменная'),
    ('draft', 409, 'Черновик изменён'),
    ('publish', 400, 'В тексте остались пометки для согласования'),
    ('publish', 409, 'Предпросмотр устарел'),
    ('publish', 403, 'Доступ разрешён только администратору'),
])
def test_legal_error_after_rollback(web, monkeypatch, operation, status, message):
    """Simulate rollback expiring the ORM actor: error pages must use scalars."""
    client, actor, _ = web
    actor.role = 'admin'
    actor.full_name = 'Тестовый администратор'
    draft = {'kind':'terms', 'template':'Текст {{inn}}', 'body':'Текст 9001015172',
             'token':'abc', 'draft_revision':1, 'company':legal.DEFAULT_COMPANY}
    monkeypatch.setattr(legal, 'company_data', AsyncMock(return_value=(legal.DEFAULT_COMPANY,1)))
    monkeypatch.setattr(legal, 'draft_data', AsyncMock(return_value=draft.copy()))
    monkeypatch.setattr(legal, 'history', AsyncMock(return_value=[]))
    expired = []

    def expire_actor():
        expired.append(True)
        for field in ('id', 'full_name', 'role'):
            delattr(actor, field)

    async def reject(session, *args):
        session.rollback.side_effect = expire_actor
        raise legal.LegalError(message, status)

    sign_in(client)
    if operation == 'company':
        monkeypatch.setattr(legal, 'save_company', reject)
        path = '/documents/company'
        form = {**legal.DEFAULT_COMPANY, 'revision': '1'}
    elif operation == 'draft':
        monkeypatch.setattr(legal, 'save_draft', reject)
        path = '/documents/terms'
        form = {'expected_token': 'abc', 'template': 'Несохранённый текст'}
    else:
        monkeypatch.setattr(legal, 'publish', reject)
        path = '/documents/terms/publish'
        form = {'expected_token': 'abc', 'confirmed': 'yes'}
    page = client.get('/documents/company' if operation == 'company' else '/documents/terms/preview')
    response = client.post(path, data={**form, 'csrf': csrf(page)})
    assert expired == [True]
    assert response.status_code == status
    assert message in response.text and 'Тестовый администратор' in response.text
    assert 'href="/documents"' in response.text
    if operation == 'draft':
        assert 'Несохранённый текст' in response.text


@pytest.mark.parametrize('role, signed_in, revoked, show_admin', [
    ('admin', False, False, False),
    ('admin', True, False, True),
    ('dispatcher', True, False, False),
    ('admin', True, True, False),
])
def test_public_legal_navigation(web, monkeypatch, role, signed_in, revoked, show_admin):
    client, actor, _ = web
    actor.role = role
    version = SimpleNamespace(number=1, body='Public text', published_at=datetime.now(timezone.utc),
                              content_hash='a'*64)
    monkeypatch.setattr(legal, 'current_version', AsyncMock(return_value=version))
    monkeypatch.setattr(legal, 'version_by_number', AsyncMock(return_value=version))
    if signed_in:
        assert sign_in(client).status_code == 303
    if revoked:
        actor.is_active = False
    for path in ('/legal', '/legal/terms', '/legal/terms/1'):
        response = client.get(path)
        assert response.status_code == 200
        assert ('href="/documents"' in response.text) is show_admin
        assert ('← Все документы' in response.text) is (path != '/legal')
        assert 'name="csrf"' not in response.text
        assert response.headers['cache-control'] == 'no-store'
    expected = 200 if show_admin else 403 if signed_in and not revoked else 303
    if show_admin:
        monkeypatch.setattr(legal, 'company_data', AsyncMock(return_value=(legal.DEFAULT_COMPANY, 1)))
        monkeypatch.setattr(legal, 'activation_preview', AsyncMock(return_value={'record':None,'ready':False,'versions':{},'token':'test'}))
    assert client.get('/documents').status_code == expected
