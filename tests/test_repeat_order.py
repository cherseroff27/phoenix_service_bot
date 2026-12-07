from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.services import requests, catalog


@pytest.mark.parametrize('source_id,available,allowed', [(12, True, True), (12, False, False), (None, True, False)])
async def test_repeat_resolves_owned_terminal_service(monkeypatch, source_id, available, allowed):
    service = NS(id=12, name='Новая услуга', price=Decimal('1500'), price_unit='час')
    session = NS(scalar=AsyncMock(return_value=source_id))
    get = AsyncMock(return_value=service if available else None)
    monkeypatch.setattr(catalog, 'get_service', get)
    if allowed:
        assert await requests.repeat_service(session, 42, 18) is service
    else:
        with pytest.raises(requests.RequestError):
            await requests.repeat_service(session, 42, 18)
    query = session.scalar.call_args.args[0]
    sql = str(query.compile(dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True}))
    assert 'users.telegram_id = 42' in sql and 'users.is_active IS true' in sql
    assert 'requests.id = 18' in sql and 'request_statuses.is_terminal IS true' in sql
    if source_id is None:
        get.assert_not_awaited()
    else:
        get.assert_awaited_once_with(session, source_id)


class State:
    def __init__(self, current=None, data=None):
        self.current, self.data = current, data or {}
    async def get_state(self): return getattr(self.current, 'state', self.current)
    async def get_data(self): return self.data.copy()
    async def set_state(self, value): self.current = value
    async def set_data(self, value): self.data = value.copy()
    async def update_data(self, **values): self.data.update(values)
    async def clear(self): self.current, self.data = None, {}


def bot_setup(monkeypatch):
    pytest.importorskip('aiogram')
    from app.bot.handlers import requests as bot
    monkeypatch.setattr(bot, 'Message', NS)
    monkeypatch.setattr(bot, 'active_user', AsyncMock(return_value=True))
    monkeypatch.setattr(bot.urgent_call, 'get_fee', AsyncMock(return_value=None))
    @asynccontextmanager
    async def factory(): yield 'session'
    message = NS(chat=NS(type='private', id=42), from_user=NS(id=42), answer=AsyncMock(), edit_text=AsyncMock(), edit_reply_markup=AsyncMock())
    query = NS(message=message, from_user=NS(id=42), data='req:repeat:18', answer=AsyncMock())
    return bot, factory, message, query


async def test_repeat_legal_guard_and_wizard(monkeypatch):
    bot, factory, message, query = bot_setup(monkeypatch)
    require = AsyncMock(return_value=False)
    monkeypatch.setattr(bot.legal_flow, 'require', require)
    service = NS(id=12, name='Текущая услуга', price=Decimal('2000'), price_unit='час')
    resolve = AsyncMock(return_value=service)
    monkeypatch.setattr(requests, 'repeat_service', resolve)
    state = State()
    await bot.request_callback(query, state, factory)
    resolve.assert_not_awaited()
    require.return_value = True
    await bot.request_callback(query, state, factory)
    resolve.assert_awaited_once_with('session', 42, 18)
    assert state.data['repeat'] and state.data['service_id'] == 12
    assert 'comment' not in state.data and 'priority' not in state.data
    assert await state.get_state() == bot.RequestDraft.priority.state
    assert '2 000 ₽' in message.edit_text.await_args.args[0]
    await bot.request_callback(query, state, factory)
    resolve.assert_awaited_once()


async def test_repeat_price_change_refreshes_confirmation(monkeypatch):
    bot, factory, message, query = bot_setup(monkeypatch)
    @asynccontextmanager
    async def begin(): yield 'write'
    class Factory:
        def __call__(self): return factory()
    sessions = Factory()
    sessions.begin = begin
    create = AsyncMock(side_effect=requests.CatalogChanged('Изменилась цена'))
    monkeypatch.setattr(requests, 'create_request', create)
    monkeypatch.setattr(bot.consents, 'eligible', AsyncMock(return_value=True))
    monkeypatch.setattr(bot.legal_flow, 'require', AsyncMock(return_value=True))
    service = NS(id=12, name='Услуга', price=Decimal('2500'), price_unit='час')
    monkeypatch.setattr(catalog, 'get_service', AsyncMock(return_value=service))
    key = 'a'*32
    state = State(bot.RequestDraft.confirm, {'repeat':True, 'service_id':12, 'priority':'normal', 'comment':'Новая задача',
        'key':key, 'idempotency_key':'b'*32, 'catalog_snapshot':('Услуга', Decimal('2000'), 'час')})
    query.data = f'req:ok:{key}'
    await bot.request_callback(query, state, sessions)
    assert create.call_args.kwargs['expected_catalog'][1] == Decimal('2000')
    assert state.data['catalog_snapshot'][1] == Decimal('2500') and state.data['key'] != key
    assert state.data['idempotency_key'] == 'b'*32
    assert '2 500 ₽' in message.edit_text.await_args.args[0]
    await bot.request_callback(query, state, sessions)
    create.assert_awaited_once()
