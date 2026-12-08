from datetime import date, datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.services import schedule, dispatch, dispatch_actions
from app.web.schedule_view import timeline
from test_dispatch_web import web, sign_in, csrf  # noqa: F401

DAY = date(2026, 12, 8)

def dt(hour, minute=0, day=8):
    return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)


def fixture_rows():
    staff = [NS(id=7, full_name='Мастер 1', specialization='Клининг', is_active=True),
             NS(id=8, full_name='Мастер 2', specialization=None, is_active=False)]
    actor = NS(id=1, is_active=True, role='dispatcher')
    states = [NS(code='agreed', is_initial=False, is_terminal=False),
              NS(code='completed', is_initial=False, is_terminal=True)]
    def row(i, start, end, *, employee=7, status='agreed', owner=1):
        a = NS(id=i, employee_id=employee, start_at=start, end_at=end, is_cancelled=False)
        r = NS(id=i+40, version=2, status_code=status, dispatcher_id=owner,
               service_name_snapshot='Уборка <script>test</script>', address=None)
        return a, 'Мастер', r, 'Согласована' if status=='agreed' else 'Завершена'
    rows = [row(1,dt(6),dt(8)),row(2,dt(7),dt(9),status='completed'),
            row(3,dt(8),dt(10),owner=2),row(4,dt(20,30,7),dt(1)),
            row(5,dt(20),dt(22),employee=8)]
    return staff, actor, states, rows


def test_timeline_clip_and_overlaps():
    staff, actor, states, rows = fixture_rows()
    lanes = timeline(DAY,staff,rows,actor,states)
    e = {ev['a'].id:ev for lane in lanes for ev in lane['events']}
    assert (e[1]['first'],e[1]['last']) == (540,660)
    assert e[1]['level'] != e[2]['level']
    assert e[1]['level'] == e[3]['level']
    assert lanes[0]['levels'] == 2
    assert e[4]['first'] == 0 and e[4]['last'] == 240 and e[4]['clipped']
    assert e[5]['last'] == 1440 and e[5]['clipped']


def test_timeline_permissions():
    staff, actor, states, rows = fixture_rows()
    e = {ev['a'].id:ev for lane in timeline(DAY,staff,rows,actor,states) for ev in lane['events']}
    assert e[1]['editable'] and e[1]['draggable']
    assert not e[2]['editable'] and not e[3]['editable'] and not e[5]['editable']
    assert e[4]['editable'] and not e[4]['draggable']
    actor.role='admin'
    assert next(ev for ev in timeline(DAY,staff,rows,actor,states)[0]['events'] if ev['a'].id==3)['editable']


def test_timeline_filter_and_empty():
    staff, actor, states, rows = fixture_rows()
    assert len(timeline(DAY,staff,rows,actor,states,8))==1
    assert timeline(DAY,staff,[],actor,states)[0]['levels']==1
    assert timeline(DAY,[],[],actor,states)==[]
    historical=timeline(DAY,[],rows,actor,states)
    assert historical and all(not ev['editable'] for lane in historical for ev in lane['events'])


def test_timeline_skips_cancelled_and_outside():
    staff, actor, states, rows = fixture_rows()
    rows[0][0].is_cancelled=True
    rows[1][0].start_at=dt(10,day=9); rows[1][0].end_at=dt(11,day=9)
    ids={ev['a'].id for lane in timeline(DAY,staff,rows,actor,states) for ev in lane['events']}
    assert ids=={3,4,5}


def test_timeline_web(web,monkeypatch):
    client,_,_=web
    staff,actor,states,rows=fixture_rows()
    monkeypatch.setattr(schedule,'list_executors',AsyncMock(return_value=staff))
    monkeypatch.setattr(schedule,'day_schedule',AsyncMock(return_value=(rows,[])))
    monkeypatch.setattr(dispatch,'list_statuses',AsyncMock(return_value=states))
    assert client.get('/schedule').status_code==303
    sign_in(client)
    response=client.get('/schedule?day=2026-12-08')
    assert response.status_code==200
    html=response.text
    assert 'data-first="540"' in html and 'data-last="660"' in html
    assert 'data-draggable="1"' in html and 'data-draggable="0"' in html
    assert 'Уборка &lt;script&gt;test&lt;/script&gt;' in html
    assert '/requests/41/assignments' in html and 'data-list' in html
    assert 'premium/schedule.js' in html
    assert "style-src 'self'" in response.headers['content-security-policy']


def test_timeline_move_uses_existing_csrf_and_version(web,monkeypatch):
    client,_,_=web
    sign_in(client)
    token=csrf(client.get('/requests/42'))
    action=AsyncMock()
    monkeypatch.setattr(schedule,'apply_assignment',action)
    fields=dict(version='7',action='move',appointment_id='123',start_date='2026-12-08',start_time='09:15',end_date='2026-12-08',end_time='11:45')
    assert client.post('/requests/42/assignments',data=dict(fields,csrf='wrong')).status_code==403
    action.assert_not_awaited()
    response=client.post('/requests/42/assignments',data=dict(fields,csrf=token))
    assert response.status_code==303
    assert response.headers['location']=='/requests/42/assignments?saved=1'
    assert action.call_args.kwargs['expected_version']==7
    assert action.call_args.kwargs['appointment_id']==123
    assert action.call_args.kwargs['action']=='move'
