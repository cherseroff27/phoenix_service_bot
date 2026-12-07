from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from app.database.models import RequestArchiveEvent
from app.services import request_archive, dispatch_actions


@pytest.mark.parametrize('role,actor_id,assigned,allowed', [
    ('admin', 1, None, True), ('dispatcher', 1, 1, True),
    ('dispatcher', 1, 2, False), ('executor', 1, 1, False),
])
def test_archive_permissions(role, actor_id, assigned, allowed):
    assert request_archive.can_manage(SimpleNamespace(dispatcher_id=assigned),
        SimpleNamespace(role=role, id=actor_id)) == allowed


def test_archive_event_ddl():
    ddl = str(CreateTable(RequestArchiveEvent.__table__).compile(dialect=postgresql.dialect()))
    assert 'REFERENCES requests' in ddl and 'REFERENCES employees' in ddl
    assert "action IN ('archive', 'restore')" in ddl


@pytest.mark.parametrize('action,expected,latest,terminal,actor_role,code', [
    ('archive', 0, None, True, 'admin', None),
    ('restore', 8, 'archive', True, 'dispatcher', None),
    ('archive', 8, 'restore', True, 'dispatcher', None),
    ('archive', 0, None, False, 'admin', 409),
    ('archive', 0, 'restore', True, 'admin', 409),
    ('archive', 8, 'archive', True, 'admin', 409),
    ('restore', 0, None, True, 'admin', 409),
    ('archive', 0, None, True, 'executor', 403),
])
async def test_archive_change(action, expected, latest, terminal, actor_role, code):
    actor = SimpleNamespace(id=1, role=actor_role, is_active=True)
    request = SimpleNamespace(id=2, status_code='completed', dispatcher_id=1, version=4)
    event = SimpleNamespace(id=8, action=latest) if latest else None
    rows = []
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[actor, request, event]),
        get=AsyncMock(return_value=SimpleNamespace(is_terminal=terminal)), add=rows.append,
        flush=AsyncMock())
    args = dict(request_id=2, actor_id=1, expected_event=expected, action=action)
    if code:
        with pytest.raises(dispatch_actions.DispatchError) as exc:
            await request_archive.change(session, **args)
        assert exc.value.status_code == code and not rows
    else:
        await request_archive.change(session, **args)
        assert len(rows) == 1 and rows[0].action == action and rows[0].request_id == 2
    assert request.status_code == 'completed' and request.version == 4


@pytest.mark.parametrize('selection', [[], ['1:0'] * 21, ['1:0', '1:5'], ['0:0'], ['1:-1'], ['1'], ['x:1'], ['9223372036854775808:0'], ['1:9223372036854775808'], [None]])
def test_bulk_selection_rejects_invalid_values(selection):
    with pytest.raises(dispatch_actions.DispatchError):
        request_archive.parse_selection(selection)


async def test_bulk_selection_and_order(monkeypatch):
    from contextlib import asynccontextmanager
    @asynccontextmanager
    async def nested():
        yield
    session = SimpleNamespace(begin_nested=nested)
    change = AsyncMock()
    monkeypatch.setattr(request_archive, 'change', change)
    assert await request_archive.bulk_archive(session, actor_id=3, selection=['8:4', '2:0']) == 2
    assert [c.kwargs for c in change.await_args_list] == [
        dict(request_id=2, actor_id=3, expected_event=0, action='archive'),
        dict(request_id=8, actor_id=3, expected_event=4, action='archive')]


async def test_bulk_failure_reports_atomic_rollback(monkeypatch):
    from contextlib import asynccontextmanager
    effects = []
    @asynccontextmanager
    async def nested():
        try:
            yield
        except Exception:
            effects.append('rollback')
            raise
    session = SimpleNamespace(begin_nested=nested)
    change = AsyncMock(side_effect=[None, dispatch_actions.DispatchError('Состояние архива изменилось.', 409)])
    monkeypatch.setattr(request_archive, 'change', change)
    with pytest.raises(dispatch_actions.DispatchError, match='Ни одна заявка') as exc:
        await request_archive.bulk_archive(session, actor_id=3, selection=['8:4', '2:0'])
    assert exc.value.status_code == 409 and effects == ['rollback']


async def test_bulk_tokens_filter_terminal_owner_and_already_archived():
    actor = SimpleNamespace(role='dispatcher', id=1)
    rows = [(SimpleNamespace(id=i, status_code=status, dispatcher_id=owner), None, None)
            for i, status, owner in [(1,'completed',1), (2,'rejected',1), (3,'new',1), (4,'completed',2), (5,'completed',1)]]
    statuses = [SimpleNamespace(code=code, is_terminal=code != 'new') for code in ('completed','rejected','new')]
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [(2, 5, 'restore'), (5, 7, 'archive')])))
    assert await request_archive.bulk_tokens(session, rows, statuses, actor) == {1: 0, 2: 5}
    session.execute.assert_awaited_once()
