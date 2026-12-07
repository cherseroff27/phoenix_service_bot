"""Version-specific confirmations. Callers own transactions.

Publication and protected writes share a transaction lock, preventing a version
change between the eligibility check and saving a profile or request.
"""
from sqlalchemy import func, select
from app.database.models import LegalEvent, LegalVersion, User
from app.services import legal

REQUIRED = {'terms': 'accept', 'privacy': 'acknowledge'}
ACTIONS = {'terms': {'accept', 'decline'}, 'privacy': {'acknowledge', 'decline'},
           'consent': {'accept', 'decline', 'withdraw'}}
LABELS = {'accept': 'Принятие', 'acknowledge': 'Ознакомление',
          'decline': 'Отказ', 'withdraw': 'Отзыв'}


async def lock(session):
    await session.execute(select(func.pg_advisory_xact_lock(legal.LEGAL_LOCK)))


async def latest_event(session, telegram_id, version_id):
    return await session.scalar(select(LegalEvent).where(
        LegalEvent.telegram_id == telegram_id, LegalEvent.document_version_id == version_id
    ).order_by(LegalEvent.id.desc()).limit(1))


async def required_status(session, telegram_id):
    """Return (unpublished kinds, next unconfirmed version or None)."""
    missing, pending = [], None
    for kind, expected in REQUIRED.items():
        version = await legal.current_version(session, kind)
        if version is None:
            missing.append(kind)
            continue
        event = await latest_event(session, telegram_id, version.id)
        if pending is None and (event is None or event.event_type != expected):
            pending = version
    return missing, pending


async def gate_status(session, telegram_id):
    """Preparation mode preserves the existing service; it grants no consent."""
    if not await legal.enforcement_active(session):
        return [], None
    return await required_status(session, telegram_id)


async def eligible(session, telegram_id, *, protect_write=False):
    if protect_write:
        await lock(session)
    missing, pending = await gate_status(session, telegram_id)
    return not missing and pending is None


async def active_consent(session, telegram_id):
    """The latest affirmative grant supersedes earlier grants. Decline is not withdrawal."""
    row = (await session.execute(select(LegalEvent, LegalVersion).join(
        LegalVersion, LegalVersion.id == LegalEvent.document_version_id).where(
        LegalEvent.telegram_id == telegram_id, LegalVersion.kind == 'consent',
        LegalEvent.event_type.in_(('accept', 'withdraw'))
    ).order_by(LegalEvent.id.desc()).limit(1))).first()
    return row[1] if row and row[0].event_type == 'accept' else None


async def record(session, telegram_id, version_id, action, key):
    if not 0 < telegram_id <= 2**63-1 or not 0 < version_id <= 2**63-1 or not key or len(key)>128:
        raise legal.LegalError('Некорректное подтверждение.')
    await lock(session)
    prior = await session.scalar(select(LegalEvent).where(LegalEvent.idempotency_key == key))
    if prior is not None:
        if (prior.telegram_id, prior.document_version_id, prior.event_type) != (telegram_id, version_id, action):
            raise legal.LegalError('Кнопка устарела.', 409)
        return False
    version = await session.get(LegalVersion, version_id)
    if version is None or action not in ACTIONS.get(version.kind, set()):
        raise legal.LegalError('Действие недоступно.', 409)
    current = await (active_consent(session, telegram_id) if action == 'withdraw'
                     else legal.current_version(session, version.kind))
    if current is None or current.id != version_id:
        raise legal.LegalError('Редакция изменилась. Откройте документы повторно.', 409)
    last = await latest_event(session, telegram_id, version_id)
    if last is not None and last.event_type == action:
        return False
    session.add(LegalEvent(telegram_id=telegram_id, document_version_id=version_id,
                           event_type=action, method='telegram_inline', idempotency_key=key))
    await session.flush()
    return True


async def registry(session, telegram_id=None, before=None, limit=50):
    stmt = select(LegalEvent, LegalVersion, User).join(
        LegalVersion, LegalVersion.id == LegalEvent.document_version_id).outerjoin(
        User, User.telegram_id == LegalEvent.telegram_id)
    if telegram_id is not None:
        stmt = stmt.where(LegalEvent.telegram_id == telegram_id)
    if before is not None:
        stmt = stmt.where(LegalEvent.id < before)
    return list((await session.execute(stmt.order_by(LegalEvent.id.desc()).limit(limit))).all())
