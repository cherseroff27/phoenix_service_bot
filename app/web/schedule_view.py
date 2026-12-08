"""Read-only projection for the daily timeline; never changes an assignment."""
from datetime import datetime, time, timedelta
from math import ceil, floor
from types import SimpleNamespace

from app.services.requests import ENTERPRISE_TZ, local_datetime_input
from app.services.schedule import can_manage


def timeline(day, executors, rows, actor, statuses, employee_id=0):
    start = datetime.combine(day, time.min, tzinfo=ENTERPRISE_TZ)
    end = start + timedelta(days=1)
    by_status = {s.code: s for s in statuses}
    lanes = {e.id: dict(employee=e, events=[], ends=[]) for e in executors
             if not employee_id or e.id == employee_id}
    for a, employee_name, r, status_name in sorted(rows, key=lambda row: (row[0].start_at, row[0].id)):
        lane = lanes.get(a.employee_id)
        if a.is_cancelled or (employee_id and a.employee_id != employee_id):
            continue
        if lane is None:
            # Historical assignments may belong to an employee who no longer has the executor role.
            lane = lanes[a.employee_id] = dict(employee=SimpleNamespace(id=a.employee_id,
                full_name=employee_name, specialization='Прежний исполнитель', is_active=False), events=[], ends=[])
        left, right = max(a.start_at, start), min(a.end_at, end)
        if right <= left:
            continue
        first = floor((left - start).total_seconds() / 60)
        last = ceil((right - start).total_seconds() / 60)
        level = next((i for i, until in enumerate(lane['ends']) if until <= first), len(lane['ends']))
        if level == len(lane['ends']):
            lane['ends'].append(last)
        else:
            lane['ends'][level] = last
        editable = bool(lane['employee'].is_active and can_manage(r, actor, by_status.get(r.status_code)))
        draggable = editable and a.start_at >= start and a.end_at <= end and not any(
            (a.start_at.second, a.start_at.microsecond, a.end_at.second, a.end_at.microsecond))
        lane['events'].append(dict(a=a, r=r, status_name=status_name, first=first, last=last,
            level=level, editable=editable, draggable=draggable,
            start=local_datetime_input(a.start_at), end=local_datetime_input(a.end_at),
            clipped=a.start_at < start or a.end_at > end))
    return [dict(employee=lane['employee'], events=lane['events'], levels=max(1, len(lane['ends']))
                 ) for lane in lanes.values()]
