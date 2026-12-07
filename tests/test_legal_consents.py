"""Legal event service, protected writes and read-only administrative registry."""
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from uuid import uuid4
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text
from app.config import get_settings
from app.database.models import Employee, LegalVersion
from app.database.session import create_engine, create_session_factory
from app.services import legal, legal_consents as c
from test_dispatch_web import web, sign_in  # noqa: F401


def version(kind, id=1):
    return NS(kind=kind,id=id,number=id,body='Текст документа',content_hash='a'*64)


@pytest.mark.parametrize('terms,privacy,expected', [
    (None,None,False), ('accept',None,False), ('decline','acknowledge',False),
    ('accept','accept',False), ('accept','acknowledge',True),
])
async def test_required_decisions(monkeypatch,terms,privacy,expected):
    async def latest(session, telegram_id, version_id):
        decision = terms if version_id==1 else privacy
        return NS(event_type=decision) if decision else None
    monkeypatch.setattr(c,'latest_event',latest)
    monkeypatch.setattr(legal,'current_version',AsyncMock(side_effect=[version('terms',1),version('privacy',2)]))
    monkeypatch.setattr(legal,'enforcement_active',AsyncMock(return_value=True))
    lock=AsyncMock()
    monkeypatch.setattr(c,'lock',lock)
    assert await c.eligible(None,42,protect_write=True) is expected
    lock.assert_awaited_once()


async def test_no_publication_is_not_agreement(monkeypatch):
    monkeypatch.setattr(legal,'current_version',AsyncMock(return_value=None))
    monkeypatch.setattr(c,'latest_event',AsyncMock())
    assert await c.required_status(None,42)==(['terms','privacy'],None)
    c.latest_event.assert_not_awaited()


@pytest.mark.parametrize('kind,action', [('privacy','accept'),('terms','acknowledge'),('terms','withdraw'),('consent','acknowledge')])
async def test_wrong_event_type(monkeypatch,kind,action):
    monkeypatch.setattr(c,'lock',AsyncMock())
    session=NS(scalar=AsyncMock(return_value=None),get=AsyncMock(return_value=version(kind)),add=lambda _:pytest.fail('Unexpected insert'))
    with pytest.raises(legal.LegalError):
        await c.record(session,42,1,action,'key')


async def test_stale_revision_and_duplicate(monkeypatch):
    monkeypatch.setattr(c,'lock',AsyncMock())
    session=NS(scalar=AsyncMock(return_value=None),get=AsyncMock(return_value=version('terms')),add=lambda _:pytest.fail('Unexpected insert'))
    monkeypatch.setattr(legal,'current_version',AsyncMock(return_value=version('terms',2)))
    with pytest.raises(legal.LegalError,match='Редакция изменилась'):
        await c.record(session,42,1,'accept','key')
    session.scalar.return_value=NS(telegram_id=42,document_version_id=1,event_type='accept')
    assert not await c.record(session,42,1,'accept','key')
    with pytest.raises(legal.LegalError):
        await c.record(session,43,1,'accept','key')


async def test_event_stores_exact_version(monkeypatch):
    monkeypatch.setattr(c,'lock',AsyncMock())
    monkeypatch.setattr(legal,'current_version',AsyncMock(return_value=version('terms')))
    monkeypatch.setattr(c,'latest_event',AsyncMock(return_value=None))
    rows=[]
    session=NS(scalar=AsyncMock(return_value=None),get=AsyncMock(return_value=version('terms')),add=rows.append,flush=AsyncMock())
    assert await c.record(session,42,1,'accept','key')
    assert len(rows)==1
    assert (rows[0].telegram_id, rows[0].document_version_id, rows[0].event_type, rows[0].method)==(42,1,'accept','telegram_inline')
    session.flush.assert_awaited_once()


def test_registry_access_filter_and_escaping(web,monkeypatch):
    client,actor,_=web
    assert client.get('/documents/events').status_code==303
    sign_in(client)
    assert client.get('/documents/events').status_code==403
    actor.role='admin'
    ev=NS(id=8,telegram_id=42,created_at=datetime.now(timezone.utc),event_type='withdraw',method='telegram_inline')
    rows=[(ev,version('consent'),NS(full_name='<script>test</script>'))]
    repository=AsyncMock(return_value=rows)
    monkeypatch.setattr(c,'registry',repository)
    page=client.get('/documents/events?telegram_id=42')
    assert page.status_code==200 and 'Отзыв' in page.text and '&lt;script&gt;' in page.text
    assert '/legal/consent/1' in page.text and page.headers['cache-control']=='no-store'
    assert repository.await_args.args[1:]==(42,None)
    exported=client.get('/documents/events?telegram_id=42&export=csv')
    assert exported.status_code==200 and exported.headers['content-disposition']=='attachment; filename="legal-events.csv"'
    assert '42;consent;1;' in exported.text and ';withdraw;telegram_inline;' in exported.text and 'script' not in exported.text
    for query in ['telegram_id=-1','telegram_id=abc','telegram_id=9223372036854775808','before=0']:
        assert client.get('/documents/events?'+query).status_code==400


async def test_legal_events_database():
    engine=create_engine(testing=True)
    settings=get_settings()
    try:
        async with create_session_factory(engine)() as session:
            actual=await session.scalar(text('SELECT current_database()'))
            assert actual==settings.test_postgres_db and actual!=settings.postgres_db and actual.endswith('_test_db')
            actor=Employee(full_name='Тест юридических событий',role='admin',login=uuid4().hex,password_hash='test-only')
            session.add(actor)
            await session.flush()
            async def publish(kind):
                previous=await legal.current_version(session,kind)
                body='Тест '+uuid4().hex
                row=LegalVersion(kind=kind,number=previous.number+1 if previous else 1,body=body,
                    content_hash=legal.digest(body),company_snapshot=legal.DEFAULT_COMPANY,
                    template_snapshot=body,published_by_id=actor.id)
                session.add(row)
                await session.flush()
                return row
            terms,privacy,consent=[await publish(k) for k in ('terms','privacy','consent')]
            tg=10**15+uuid4().int%10**14
            preview=await legal.activation_preview(session)
            if preview['record'] is None:
                await legal.activate_enforcement(session,actor.id,preview['token'],'yes')
            assert not await c.eligible(session,tg)
            key=uuid4().hex
            assert await c.record(session,tg,terms.id,'accept',key)
            assert not await c.record(session,tg,terms.id,'accept',key)
            assert await c.record(session,tg,privacy.id,'acknowledge',uuid4().hex)
            assert await c.eligible(session,tg)
            assert await c.record(session,tg,consent.id,'decline',uuid4().hex)
            assert await c.eligible(session,tg)
            assert await c.record(session,tg,consent.id,'accept',uuid4().hex)
            assert (await c.active_consent(session,tg)).id==consent.id
            newer=await publish('consent')
            assert await c.record(session,tg,newer.id,'decline',uuid4().hex)
            assert (await c.active_consent(session,tg)).id==consent.id
            assert await c.record(session,tg,consent.id,'withdraw',uuid4().hex)
            assert await c.active_consent(session,tg) is None
            assert await c.eligible(session,tg)
            new_terms=await publish('terms')
            assert not await c.eligible(session,tg)
            with pytest.raises(legal.LegalError,match='Редакция изменилась'):
                await c.record(session,tg,terms.id,'accept',uuid4().hex)
            assert await c.record(session,tg,new_terms.id,'accept',uuid4().hex)
            assert await c.eligible(session,tg)
            records=await c.registry(session,tg)
            assert len(records)==7 and records[0][1].id==new_terms.id
            assert all(row[2] is None for row in records)
            await session.rollback()
    finally:
        await engine.dispose()


class StateStub:
    def __init__(self, data=None, current=None): self.data=data or {}; self.current=current
    async def get_data(self): return self.data.copy()
    async def get_state(self): return self.current
    async def update_data(self, **values): self.data.update(values)
    async def clear(self): self.data={}; self.current=None
    async def set_state(self,state): self.current=state


async def test_bot_prompt_and_stale_button(monkeypatch):
    pytest.importorskip('aiogram')
    from app.bot import legal_flow
    from app.bot.handlers import client
    monkeypatch.setattr(client,'Message',NS)
    message=NS(answer=AsyncMock(),chat=NS(type='private',id=42))
    state=StateStub()
    await legal_flow.present(message,state,version('terms'),continuation='register')
    old=state.data['legal_prompt']['nonce']
    await legal_flow.present(message,state,version('privacy',2),continuation='register')
    query=NS(message=message,from_user=NS(id=42),data=f'legal:act:{old}:accept',id='cb1',answer=AsyncMock())
    record=AsyncMock()
    monkeypatch.setattr(c,'record',record)
    await client.legal_decision(query,state,None)
    record.assert_not_awaited()
    assert query.answer.await_args.kwargs['show_alert']


async def test_bot_registration_write_rechecks(monkeypatch):
    pytest.importorskip('aiogram')
    from app.bot.handlers import client
    @asynccontextmanager
    async def begin(): yield 'transaction'
    factory=NS(begin=begin)
    state=StateStub({'full_name':'Тест Клиент'})
    message=NS(answer=AsyncMock(),from_user=NS(id=42))
    eligibility=AsyncMock(return_value=False)
    monkeypatch.setattr(c,'eligible',eligibility)
    save=AsyncMock()
    monkeypatch.setattr(client,'save_profile',save)
    monkeypatch.setattr(client.legal_flow,'require',AsyncMock(return_value=False))
    await client.finish(message,state,factory,'79900000000','manual')
    eligibility.assert_awaited_once_with('transaction',42,protect_write=True)
    save.assert_not_awaited()
    assert not state.data


async def test_bot_new_order_guard(monkeypatch):
    pytest.importorskip('aiogram')
    from app.bot.handlers import requests
    monkeypatch.setattr(requests,'Message',NS)
    monkeypatch.setattr(requests,'active_user',AsyncMock(return_value=True))
    check=AsyncMock(return_value=False)
    monkeypatch.setattr(requests.legal_flow,'require',check)
    service=AsyncMock()
    monkeypatch.setattr(requests.catalog,'get_service',service)
    message=NS(answer=AsyncMock(),chat=NS(type='private',id=42))
    query=NS(message=message,from_user=NS(id=42),data='req:new:12',answer=AsyncMock())
    state=StateStub()
    await requests.request_callback(query,state,None)
    check.assert_awaited_once_with(message,state,None,42,continuation='order')
    service.assert_not_awaited()
    assert state.current is None
