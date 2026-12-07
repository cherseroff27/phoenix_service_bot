"""Preparation and one-way activation; the original legal migration is unchanged."""
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from app.config import get_settings
from app.database.models import Employee, LegalCompany, LegalVersion
from app.database.session import create_engine, create_session_factory
from app.services import legal, legal_consents as c
from test_dispatch_web import csrf, sign_in, web  # noqa: F401


def publication(kind, id=1):
    return NS(kind=kind, id=id, number=id, content_hash='a'*64)


async def test_preparation_permits_legacy_flow_without_fabricating_events(monkeypatch):
    session = NS(get=AsyncMock(return_value=None))
    status = AsyncMock(side_effect=AssertionError('Must not require documents before activation'))
    monkeypatch.setattr(c, 'required_status', status)
    lock = AsyncMock()
    monkeypatch.setattr(c, 'lock', lock)
    assert await c.eligible(session, 42, protect_write=True)
    lock.assert_awaited_once_with(session)
    assert await c.gate_status(session, 42) == ([], None)
    status.assert_not_awaited()


@pytest.mark.parametrize('value', [False, None, {}, {'active': False}])
async def test_corrupt_activation_fails_closed(value):
    session = NS(get=AsyncMock(return_value=NS(fields={legal.ACTIVATION_KEY:value})))
    with pytest.raises(legal.LegalError):
        await c.eligible(session, 42)


async def test_activation_requires_confirmation_documents_and_fresh_versions(monkeypatch):
    session = NS(get=AsyncMock(return_value=None), add=lambda row:pytest.fail('unexpected write'), flush=AsyncMock())
    lock = AsyncMock()
    monkeypatch.setattr(legal,'lock_admin',lock)
    with pytest.raises(legal.LegalError, match='Подтвердите'):
        await legal.activate_enforcement(session,1,'token','')
    lock.assert_not_awaited()
    async def absent(session, kind):
        return publication(kind) if kind=='terms' else None
    monkeypatch.setattr(legal,'current_version',absent)
    with pytest.raises(legal.LegalError, match='Сначала опубликуйте'):
        await legal.activate_enforcement(session,1,'token','yes')
    monkeypatch.setattr(legal,'current_version',AsyncMock(side_effect=lambda s,k:publication(k,1 if k=='terms' else 2)))
    with pytest.raises(legal.LegalError, match='Редакции документов изменились'):
        await legal.activate_enforcement(session,1,'stale','yes')
    session.flush.assert_not_awaited()


async def test_activation_and_company_save_preserves_metadata(monkeypatch):
    row = NS(fields=dict(legal.DEFAULT_COMPANY), revision=4, updated_by_id=1)
    session = NS(get=AsyncMock(return_value=row), flush=AsyncMock())
    monkeypatch.setattr(legal,'lock_admin',AsyncMock())
    monkeypatch.setattr(legal,'current_version',AsyncMock(side_effect=lambda s,k:publication(k,1 if k=='terms' else 2)))
    preview = await legal.activation_preview(session)
    assert preview['ready'] and preview['record'] is None
    await legal.activate_enforcement(session,12,preview['token'],'yes')
    evidence = legal.activation_record(row)
    assert evidence['activated_by_id']==12 and evidence['versions']['privacy']['id']==2
    assert row.revision==5 and await legal.enforcement_active(session)
    values, rev = await legal.company_data(session)
    assert values==legal.DEFAULT_COMPANY and legal.ACTIVATION_KEY not in values
    await legal.save_company(session,12,{**values,'company_name':'Обновление'},rev)
    assert legal.activation_record(row)==evidence
    assert (await legal.company_data(session))[0]['company_name']=='Обновление'
    with pytest.raises(legal.LegalError, match='уже включены'):
        await legal.activate_enforcement(session,12,preview['token'],'yes')
    with pytest.raises(legal.LegalError):
        await legal.save_company(session,12,{**values,legal.ACTIVATION_KEY:'false'},row.revision)


async def test_activation_creates_company_row_if_absent(monkeypatch):
    rows=[]
    session=NS(get=AsyncMock(return_value=None),add=rows.append,flush=AsyncMock())
    monkeypatch.setattr(legal,'lock_admin',AsyncMock())
    monkeypatch.setattr(legal,'current_version',AsyncMock(side_effect=lambda s,k:publication(k,1 if k=='terms' else 2)))
    preview=await legal.activation_preview(session)
    await legal.activate_enforcement(session,12,preview['token'],'yes')
    assert len(rows)==1 and rows[0].id==1 and rows[0].revision==1
    assert legal.activation_record(rows[0])['activated_by_id']==12
    assert all(rows[0].fields[k]==v for k,v in legal.DEFAULT_COMPANY.items())


async def test_active_gate_uses_current_versions_even_if_unpublished(monkeypatch):
    monkeypatch.setattr(legal,'enforcement_active',AsyncMock(return_value=True))
    monkeypatch.setattr(legal,'current_version',AsyncMock(return_value=None))
    assert await c.gate_status(None,42)==(['terms','privacy'],None)
    assert not await c.eligible(None,42)


def test_web_activation_access_and_validation(web,monkeypatch):
    client,actor,_=web
    form={'csrf':'bad','expected_token':'token','confirmed':'yes'}
    action=AsyncMock()
    monkeypatch.setattr(legal,'activate_enforcement',action)
    assert client.post('/documents/activate',data=form).status_code==303
    sign_in(client)
    assert client.post('/documents/activate',data=form).status_code==403
    actor.role='admin'
    assert client.post('/documents/activate',data=form).status_code==403
    action.assert_not_awaited()
    monkeypatch.setattr(legal,'company_data',AsyncMock(return_value=(legal.DEFAULT_COMPANY,0)))
    monkeypatch.setattr(legal,'current_version',AsyncMock(return_value=None))
    preview={'ready':False,'record':None,'versions':{},'token':'token'}
    monkeypatch.setattr(legal,'activation_preview',AsyncMock(side_effect=lambda s:preview))
    page=client.get('/documents')
    assert 'Режим подготовки' in page.text and 'action="/documents/activate"' not in page.text
    preview.update(ready=True,versions={'terms':{'number':1},'privacy':{'number':2}})
    page=client.get('/documents')
    assert 'action="/documents/activate"' in page.text
    form['csrf']=csrf(page)
    action.side_effect=legal.LegalError('Редакции документов изменились',409)
    response=client.post('/documents/activate',data=form)
    assert response.status_code==409 and 'Редакции документов изменились' in response.text
    action.side_effect=None
    assert client.post('/documents/activate',data=form).status_code==303
    assert action.await_args.args[1:]==(actor.id,'token','yes')
    preview['record']={'activated_at':'2026-12-07T09:00:00+00:00','activated_by_id':1,'versions':preview['versions']}
    page=client.get('/documents')
    assert 'Обязательные подтверждения включены.' in page.text and 'action="/documents/activate"' not in page.text


async def test_activation_database():
    engine=create_engine(testing=True)
    settings=get_settings()
    try:
        async with create_session_factory(engine)() as session:
            actual=await session.scalar(text('SELECT current_database()'))
            assert actual==settings.test_postgres_db and actual!=settings.postgres_db and actual.endswith('_test_db')
            actor=Employee(full_name='Проверка активации',role='admin',login=uuid4().hex,password_hash='test-only')
            session.add(actor); await session.flush()
            # Isolate the singleton inside this rolled-back test transaction.
            row=await session.get(LegalCompany,1)
            if row:
                row.fields=dict(legal.DEFAULT_COMPANY)
                await session.flush()
            tg=10**15+uuid4().int%10**14
            assert await c.eligible(session,tg,protect_write=True)
            versions={}
            for kind in ('terms','privacy'):
                previous=await legal.current_version(session,kind)
                body='Test '+uuid4().hex
                v=LegalVersion(kind=kind,number=previous.number+1 if previous else 1,body=body,
                    content_hash=legal.digest(body),company_snapshot=legal.DEFAULT_COMPANY,
                    template_snapshot=body,published_by_id=actor.id)
                session.add(v); await session.flush(); versions[kind]=v
            preview=await legal.activation_preview(session)
            await legal.activate_enforcement(session,actor.id,preview['token'],'yes')
            assert not await c.eligible(session,tg,protect_write=True)
            assert not await c.registry(session,tg)
            assert await c.record(session,tg,versions['terms'].id,'accept',uuid4().hex)
            assert not await c.eligible(session,tg)
            assert await c.record(session,tg,versions['privacy'].id,'acknowledge',uuid4().hex)
            assert await c.eligible(session,tg)
            values,rev=await legal.company_data(session)
            assert legal.ACTIVATION_KEY not in values
            await legal.save_company(session,actor.id,{**values,'company_name':'Обновлённые реквизиты'},rev)
            assert await legal.enforcement_active(session)
            assert await c.eligible(session,tg)
            await session.rollback()
    finally:
        await engine.dispose()
