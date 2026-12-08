from unittest.mock import AsyncMock
from sqlalchemy.dialects import postgresql
from app.services import dispatch, dispatch_actions, request_archive
from test_dispatch_web import web, sign_in, csrf  # noqa: F401
from test_requests import example, make_request  # noqa: F401


def test_dispatch_table_and_filters(web, monkeypatch):
    client, _, seen = web
    sign_in(client)
    counts = AsyncMock(return_value={'new': 35, 'in_progress': 7})
    monkeypatch.setattr(dispatch, 'status_counts', counts)
    page = client.get('/requests?status=new&priority=urgent&q=ФН-000042')
    assert page.status_code == 200
    assert 'class="pd-table"' in page.text and 'data-dispatch' in page.text
    assert '<strong>35</strong>' in page.text and '<strong>7</strong>' in page.text
    assert 'view=kanban' in page.text and 'priority=urgent' in page.text
    assert 'data-open-request href="/requests/42"' in page.text
    assert counts.call_args.kwargs == {'priority':'urgent','search':'ФН-000042','archived':False}
    assert seen['status'] == 'new'


def test_kanban_permissions_and_version(web):
    client, _, _ = web
    sign_in(client)
    page = client.get('/requests?view=kanban')
    assert page.status_code == 200 and 'class="pd-board"' in page.text
    assert 'data-column="new"' in page.text and 'data-column="in_progress"' in page.text
    assert 'data-request-id="42" data-version="1" data-targets="in_progress"' in page.text
    assert 'class="pd-table"' not in page.text
    assert 'Перетаскивание предлагает переход' in page.text


def test_archive_stays_table(web):
    client, _, seen = web
    sign_in(client)
    page = client.get('/requests?archive=1&view=kanban')
    assert page.status_code == 200 and 'Архив заявок' in page.text
    assert 'class="pd-table"' in page.text and 'class="pd-board"' not in page.text
    assert seen['archived'] is True


def test_bulk_archive_keeps_view(web, monkeypatch):
    client, _, _ = web
    sign_in(client)
    action = AsyncMock(return_value=1)
    monkeypatch.setattr(request_archive, 'bulk_archive', action)
    monkeypatch.setattr(request_archive, 'bulk_tokens', AsyncMock(return_value={42:0}))
    page = client.get('/requests?view=kanban&q=foo')
    assert 'name="selected" value="42:0"' in page.text
    response = client.post('/requests/archive-bulk', data={'csrf':csrf(page),'selected':'42:0','q':'foo','view':'kanban'})
    assert response.status_code == 303 and 'view=kanban' in response.headers['location'] and 'q=foo' in response.headers['location']
    action.assert_awaited_once()


def test_detail_fragment_contains_original_action_and_csrf(web):
    client, _, _ = web
    sign_in(client)
    page=client.get('/requests/42')
    assert page.status_code==200 and 'data-request-detail data-detail-version="1"' in page.text
    assert 'action="/requests/42/action"' in page.text and 'value="take"' in page.text
    assert csrf(page) and '&lt;script&gt;alert(1)&lt;/script&gt;' in page.text
    assert 'pd-detail-help' in page.text
    assert 'unsafe-inline' not in page.headers['content-security-policy']


def test_drawer_conflict_preserves_renderable_detail(web, monkeypatch):
    client, _, _=web
    sign_in(client)
    action=AsyncMock(side_effect=dispatch_actions.DispatchError('Заявка уже изменена.',409))
    monkeypatch.setattr(dispatch_actions,'apply_action',action)
    page=client.post('/requests/42/action',data={'csrf':csrf(client.get('/requests/42')),'version':'1','action':'take'})
    assert page.status_code==409 and 'data-request-detail' in page.text and 'Заявка уже изменена.' in page.text
    action.call_args.args[0].rollback.assert_awaited_once()


def test_board_assets_and_guest_access(web):
    client, _, _=web
    assert client.get('/requests?view=kanban').status_code==303
    for asset in ('dispatch.css','dispatch.js'):
        page=client.get('/static/premium/'+asset)
        assert page.status_code==200 and 'unsafe-inline' not in page.headers['content-security-policy']


async def test_counts_query_aggregates_filtered_collection():
    from types import SimpleNamespace
    session=SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(all=lambda:[('new',25),('agreed',3)])))
    assert await dispatch.status_counts(session,priority='urgent',search='test',archived=True)=={'new':25,'agreed':3}
    stmt=session.execute.call_args.args[0]
    compiled=stmt.compile(dialect=postgresql.dialect())
    sql=str(compiled)
    assert 'GROUP BY' in sql and 'request_archive_events' in sql and 'LIMIT' in sql  # only latest archive event
    assert 'archive' in compiled.params.values() and 'urgent' in compiled.params.values() and 'test' in compiled.params.values()
    assert stmt._limit_clause is None


async def test_counts_database_archive_and_search(example):
    session,user,_,_,service,employee,_=example
    # Use a unique searchable service name to isolate these rows in the test DB.
    service.name='Counts '+service.code
    await session.flush()
    first=await make_request(session,user,service)
    second=await make_request(session,user,service)
    async def act(r,action,**kw):
        await dispatch_actions.apply_action(session,request_id=r.id,actor_id=employee.id,expected_version=r.version,action=action,**kw)
    await act(first,'take')
    await act(first,'transition',target_status='rejected',rejection_reason='Тест')
    await request_archive.change(session,request_id=first.id,actor_id=employee.id,expected_event=0,action='archive')
    assert await dispatch.status_counts(session,search=service.code)=={'new':1}
    assert await dispatch.status_counts(session,search=service.code,archived=True)=={'rejected':1}
    assert await dispatch.status_counts(session,search=service.code,priority='normal')=={}
