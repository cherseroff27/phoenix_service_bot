from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from app.bot.ui_config import UIConfigError, default_config
from app.services import bot_ui, bot_ui_versions as versions
from test_dispatch_web import web, sign_in, csrf  # noqa: F401
from test_requests import example  # noqa: F401


def test_digest_order_and_unicode():
    a=default_config(); b=dict(reversed(list(a.items())))
    assert versions.digest(a)==versions.digest(b)
    b=deepcopy(b); b['screens']['home']['text']='Новый текст'
    assert versions.digest(a)!=versions.digest(b)


def test_verified_copy_and_corruption():
    config=default_config(); row=NS(config=config,content_hash=versions.digest(config))
    returned=versions.verified_config(row)
    assert returned==config and returned is not config
    returned['screens']['home']['text']='Different'
    assert returned!=config
    row.content_hash='0'*64
    with pytest.raises(UIConfigError,match='Контрольная'):
        versions.verified_config(row)


async def test_empty_selected():
    session=NS(scalar=AsyncMock(return_value=None))
    assert await versions.selected_id(session)==0
    assert await versions.selected_config(session)==(0,default_config())


@pytest.mark.parametrize('actor',[None,NS(is_active=False,role='admin'),NS(is_active=True,role='dispatcher')])
async def test_publish_denied(actor):
    session=NS(scalar=AsyncMock(return_value=actor),execute=AsyncMock())
    with pytest.raises(UIConfigError,match='Доступ'):
        await versions.select_version(session,actor_id=1,expected_selected=0,expected_draft=0,action='publish')
    session.execute.assert_not_awaited()


@pytest.mark.parametrize('changes',[{'expected_selected':-1},{'expected_draft':True},{'action':'unsafe'},{'action':'restore'},{'source_id':1},{'action':'restore','source_id':0}])
async def test_invalid_selection(changes):
    session=NS(scalar=AsyncMock())
    args=dict(actor_id=1,expected_selected=0,expected_draft=0,action='publish');args.update(changes)
    with pytest.raises(UIConfigError):
        await versions.select_version(session,**args)
    session.scalar.assert_not_awaited()


@pytest.mark.parametrize('stale',['draft','selected'])
async def test_conflict(stale,monkeypatch):
    session=NS(scalar=AsyncMock(return_value=NS(id=1,is_active=True,role='admin')),execute=AsyncMock(),add=Mock())
    monkeypatch.setattr(versions,'selected_id',AsyncMock(return_value=2 if stale=='selected' else 1))
    monkeypatch.setattr(versions,'get_draft',AsyncMock(return_value=bot_ui.Draft(2,default_config())))
    with pytest.raises(UIConfigError,match='измен'):
        await versions.select_version(session,actor_id=1,expected_selected=1,expected_draft=1,action='publish')
    session.add.assert_not_called()


@pytest.mark.parametrize('action',['publish','restore','default'])
async def test_snapshot_selection(action,monkeypatch):
    draft=default_config();draft['screens']['home']['text']='Черновик'
    old=default_config();old['screens']['home']['text']='Предыдущая версия'
    monkeypatch.setattr(versions,'selected_id',AsyncMock(return_value=4))
    monkeypatch.setattr(versions,'get_draft',AsyncMock(return_value=bot_ui.Draft(7,draft)))
    monkeypatch.setattr(versions,'get_version',AsyncMock(return_value=(NS(id=2),old)))
    session=NS(scalar=AsyncMock(return_value=NS(id=1,is_active=True,role='admin')),execute=AsyncMock(),add=Mock())
    async def flush(): session.add.call_args.args[0].id=5
    session.flush=flush
    assert await versions.select_version(session,actor_id=1,expected_selected=4,expected_draft=7,action=action,source_id=2 if action=='restore' else None)==5
    row=session.add.call_args.args[0]
    assert row.action==action and row.published_by_id==1
    assert row.draft_revision==(7 if action=='publish' else None)
    assert row.restored_from_id==(2 if action=='restore' else None)
    assert row.config=={'publish':draft,'restore':old,'default':default_config()}[action]
    assert row.content_hash==versions.digest(row.config)


def test_version_web(web,monkeypatch):
    client,employee,_=web
    cfg=default_config(); cfg['screens']['home']['text']='<script>bad</script>'
    monkeypatch.setattr(bot_ui,'get_draft',AsyncMock(return_value=bot_ui.Draft(3,cfg)))
    monkeypatch.setattr(versions,'selected_id',AsyncMock(return_value=4))
    monkeypatch.setattr(versions,'history',AsyncMock(return_value=([],None)))
    monkeypatch.setattr(versions,'get_version',AsyncMock(return_value=(NS(id=4,content_hash=versions.digest(cfg)),cfg)))
    save=AsyncMock(return_value=5);monkeypatch.setattr(versions,'select_version',save)
    assert client.get('/bot-ui/versions').status_code==303
    sign_in(client)
    assert client.get('/bot-ui/versions').status_code==403
    employee.role='admin'
    page=client.get('/bot-ui/versions?inspect=4')
    assert page.status_code==200 and '&lt;script&gt;bad&lt;/script&gt;' in page.text
    assert '<script>bad</script>' not in page.text
    form={'csrf':csrf(page),'revision':3,'selected':4,'action':'restore','source':4,'confirm':'yes'}
    assert client.post('/bot-ui/versions',data={**form,'csrf':'bad'}).status_code==403
    assert client.post('/bot-ui/versions',data={**form,'confirm':''}).status_code==400
    assert client.post('/bot-ui/versions',data={**form,'extra':'1'}).status_code==400
    save.assert_not_awaited()
    assert client.post('/bot-ui/versions',data=form).status_code==303
    assert save.call_args.kwargs==dict(actor_id=1,expected_selected=4,expected_draft=3,action='restore',source_id=4)
    save.side_effect=UIConfigError('Черновик уже изменён')
    assert client.post('/bot-ui/versions',data=form).status_code==409


async def test_versions_database(example):
    session,_,_,_,_,employee,_=example
    employee.role='admin';await session.flush()
    initial=await versions.selected_id(session)
    draft=await bot_ui.get_draft(session)
    cfg=deepcopy(draft.config);cfg['screens']['home']['text']='Версия первая'
    draft=await bot_ui.save_draft(session,actor_id=employee.id,expected_revision=draft.revision,config=cfg)
    first=await versions.select_version(session,actor_id=employee.id,expected_selected=initial,expected_draft=draft.revision,action='publish')
    cfg2=deepcopy(cfg);cfg2['screens']['home']['text']='Версия вторая'
    draft=await bot_ui.save_draft(session,actor_id=employee.id,expected_revision=draft.revision,config=cfg2)
    assert await versions.selected_config(session)==(first,cfg)
    second=await versions.select_version(session,actor_id=employee.id,expected_selected=first,expected_draft=draft.revision,action='publish')
    third=await versions.select_version(session,actor_id=employee.id,expected_selected=second,expected_draft=draft.revision,action='restore',source_id=first)
    assert await versions.selected_config(session)==(third,cfg)
    assert (await bot_ui.get_draft(session)).config==cfg2
    fourth=await versions.select_version(session,actor_id=employee.id,expected_selected=third,expected_draft=draft.revision,action='default')
    assert await versions.selected_config(session)==(fourth,default_config())
    rows,_=await versions.history(session)
    assert [r.id for r in rows[:4]]==[fourth,third,second,first]
    assert rows[1].restored_from_id==first
    for sql in (f'UPDATE bot_ui_versions SET content_hash=\'bad\' WHERE id={first}',f'DELETE FROM bot_ui_versions WHERE id={first}'):
        with pytest.raises(DBAPIError):
            async with session.begin_nested(): await session.execute(text(sql))
    assert (await versions.get_version(session,first))[1]==cfg


def test_reconcile_refuses_main():
    from scripts.reconcile_bot_ui_test_schema import reconcile
    connection=Mock();connection.execute.return_value.scalar_one.return_value='phoenix_service_db'
    with pytest.raises(RuntimeError,match='non-test'):
        reconcile(connection)
    assert connection.execute.call_count==1


@pytest.mark.parametrize('heads',[('20261207_03',),('20261207_04','unexpected')])
def test_reconcile_refuses_revision(heads,monkeypatch):
    from scripts import reconcile_bot_ui_test_schema as helper
    connection=Mock();connection.execute.return_value.scalar_one.return_value=helper.rehearsal.TEST
    context=Mock();context.get_current_heads.return_value=heads
    monkeypatch.setattr(helper.MigrationContext,'configure',Mock(return_value=context))
    compare=Mock();monkeypatch.setattr(helper,'compare_metadata',compare)
    with pytest.raises(RuntimeError,match='Expected TEST revision'):
        helper.reconcile(connection)
    compare.assert_not_called()


def test_reconcile_refuses_unrelated_drift(monkeypatch):
    from scripts import reconcile_bot_ui_test_schema as helper
    connection=Mock();connection.execute.return_value.scalar_one.return_value=helper.rehearsal.TEST
    context=Mock();context.get_current_heads.return_value=('20261207_04',)
    monkeypatch.setattr(helper.MigrationContext,'configure',Mock(return_value=context))
    monkeypatch.setattr(helper,'compare_metadata',Mock(return_value=[('add_table',NS(name='unexpected'))]))
    operations=Mock();monkeypatch.setattr(helper,'Operations',operations)
    with pytest.raises(RuntimeError,match='Unexpected test schema drift'):
        helper.reconcile(connection)
    operations.assert_not_called()
