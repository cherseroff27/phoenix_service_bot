"""PostgreSQL outbox with short claims and at-least-once delivery."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.database.models import Employee, Notification, RequestStatus, ServiceRequest, User
from app.bot.notification_screens import staff_message, client_message
from app.bot.ui_runtime import configured_heading


class NotificationSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', env_file_encoding='utf-8',
        env_prefix='NOTIFY_', extra='ignore')
    urgent_minutes: int = Field(5, ge=1, le=1440)
    normal_minutes: int = Field(15, ge=1, le=1440)
    repeat_minutes: int = Field(30, ge=1, le=1440)
    poll_seconds: int = Field(5, ge=1, le=60)
    max_attempts: int = Field(8, ge=1, le=30)


class DeliveryError(Exception):
    def __init__(self, kind, *, permanent=False, retry_after=0):
        super().__init__(kind)
        self.kind = kind
        self.permanent = permanent
        self.retry_after = retry_after


def reminder_slot(created_at, now, first_minutes, repeat_minutes):
    elapsed = (now - created_at).total_seconds() / 60
    return None if elapsed < first_minutes else int((elapsed-first_minutes)//repeat_minutes)


def retry_delay(attempt, retry_after=0):
    return max(5, retry_after, min(3600, 5 * 2**min(attempt-1, 10)))


async def recover_notifications(session, now):
    # Only errors known to be temporary are revived; permanent failures stay closed.
    await session.execute(update(Notification).where(
        Notification.state == 'failed', Notification.last_error.in_(
            ['telegram_temporary_error', 'telegram_rate_limit', 'attempt_limit']))
        .values(state='pending', next_attempt_at=now, locked_at=None))
    # Restore a missing creation event for every currently unclaimed request.
    rows = (await session.execute(select(ServiceRequest.id, Employee.telegram_id)
        .select_from(ServiceRequest).join(RequestStatus, RequestStatus.code == ServiceRequest.status_code)
        .join(Employee, and_(Employee.is_active.is_(True),
            Employee.role.in_(['admin', 'dispatcher']), Employee.telegram_id.is_not(None)))
        .where(RequestStatus.is_initial.is_(True), ServiceRequest.dispatcher_id.is_(None), ServiceRequest.trashed_at.is_(None)))).all()
    count = 0
    for request_id, recipient in rows:
        stmt = insert(Notification).values(request_id=request_id, recipient_telegram_id=recipient,
            event_type='request.created', payload={},
            deduplication_key=f'request:{request_id}:created:{recipient}')
        stmt = stmt.on_conflict_do_nothing(index_elements=[Notification.deduplication_key]).returning(Notification.id)
        if await session.scalar(stmt) is not None:
            count += 1
    return count


async def enqueue_reminders(session, config, now):
    """Only the current reminder slot is queued; no catch-up flood after downtime."""
    recipients = (await session.scalars(select(Employee.telegram_id).where(
        Employee.is_active.is_(True), Employee.role.in_(['admin','dispatcher']),
        Employee.telegram_id.is_not(None)))).all()
    if not recipients:
        return 0
    rows = (await session.scalars(select(ServiceRequest).join(RequestStatus,
        RequestStatus.code == ServiceRequest.status_code).where(RequestStatus.is_initial.is_(True),
        ServiceRequest.dispatcher_id.is_(None), ServiceRequest.trashed_at.is_(None), or_(
            and_(ServiceRequest.priority == 'urgent', ServiceRequest.created_at <= now-timedelta(minutes=config.urgent_minutes)),
            and_(ServiceRequest.priority == 'normal', ServiceRequest.created_at <= now-timedelta(minutes=config.normal_minutes)))))).all()
    count = 0
    for r in rows:
        first = config.urgent_minutes if r.priority == 'urgent' else config.normal_minutes
        slot = reminder_slot(r.created_at, now, first, config.repeat_minutes)
        for recipient in recipients:
            # Include threshold configuration so changed policies do not collide.
            key = f'request:{r.id}:reminder:{first}:{config.repeat_minutes}:{slot}:{recipient}'
            stmt = insert(Notification).values(request_id=r.id, recipient_telegram_id=recipient,
                event_type='request.reminder', payload={'slot':slot,'first':first,'repeat':config.repeat_minutes},
                deduplication_key=key).on_conflict_do_nothing(index_elements=[Notification.deduplication_key]).returning(Notification.id)
            if await session.scalar(stmt) is not None:
                count += 1
    return count


async def message_for(session, n, config, now):
    r = await session.get(ServiceRequest, n.request_id, populate_existing=True)
    if r is None or getattr(r, 'purge_after', None) is not None:
        return None
    status = await session.get(RequestStatus, r.status_code)
    if status is None:
        return None
    if n.event_type in ('request.created','request.reminder'):
        if not status.is_initial or r.dispatcher_id is not None:
            return None
        staff = await session.scalar(select(Employee.id).where(Employee.telegram_id == n.recipient_telegram_id,
            Employee.is_active.is_(True), Employee.role.in_(['admin','dispatcher'])))
        if staff is None:
            return None
        if n.event_type == 'request.reminder':
            first = config.urgent_minutes if r.priority == 'urgent' else config.normal_minutes
            slot = reminder_slot(r.created_at, now, first, config.repeat_minutes)
            if n.payload != {'slot':slot,'first':first,'repeat':config.repeat_minutes}:
                return None
        reminder = n.event_type == 'request.reminder'
        return staff_message(r, reminder, heading_override=configured_heading('staff.reminder' if reminder else 'staff.created'))
    if n.event_type not in ('request.status_changed','request.time_changed','request.price_changed'):
        return None
    client = await session.scalar(select(User.id).where(User.id == r.client_id,
        User.telegram_id == n.recipient_telegram_id, User.is_active.is_(True)))
    if client is None:
        return None
    if n.payload.get('status_code') != r.status_code:
        return None  # Do not deliver old statuses accumulated before the worker started.
    if n.event_type == 'request.time_changed':
        current = r.scheduled_at.astimezone(timezone.utc).isoformat() if r.scheduled_at else None
        if n.payload.get('scheduled_at') != current or status.is_terminal:
            return None
    if n.event_type == 'request.price_changed':
        if status.is_terminal or 'agreed_price' not in n.payload:
            return None
        try:
            value = n.payload['agreed_price']
            offered = Decimal(value) if value is not None else None
        except (InvalidOperation, TypeError, ValueError):
            return None
        if (offered is not None and not offered.is_finite()) or offered != r.agreed_price:
            return None
    key = 'client.' + (n.event_type.split('.')[1] if n.event_type in ('request.time_changed','request.price_changed') else r.status_code)
    return client_message(r, status.name, n.event_type, heading_override=configured_heading(key))


@dataclass(frozen=True)
class DeliveryClaim:
    id: int
    recipient: int
    attempts: int
    locked_at: datetime


async def reserve_one(session, config, now, *, preview=None):
    """Claim and validate a single message; caller commits before sending."""
    query = select(Notification).where(or_(
        and_(Notification.state == 'pending', Notification.next_attempt_at <= now),
        and_(Notification.state == 'processing', or_(Notification.locked_at.is_(None),
            Notification.locked_at <= now-timedelta(minutes=2)))))
    query = query.where(~select(ServiceRequest.id).where(ServiceRequest.id == Notification.request_id, ServiceRequest.purge_after.is_not(None)).exists())
    if preview is not None:
        query = query.where(Notification.request_id > preview.after_request_id,
                            Notification.recipient_telegram_id.in_(preview.recipients))
    n = await session.scalar(query.order_by(Notification.next_attempt_at, Notification.id)
        .limit(1).with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if n is None:
        return None
    message = await message_for(session, n, config, now)
    if message is None:
        n.state = 'failed'
        n.locked_at = None
        n.last_error = 'obsolete_or_recipient_unavailable'
        return False
    n.state = 'processing'
    n.locked_at = now
    n.attempts += 1
    return DeliveryClaim(n.id, n.recipient_telegram_id, n.attempts, now)


async def finish_delivery(session, claim, config, error, now):
    """Fence stale claims; an expired worker must not overwrite a newer claim."""
    n = await session.scalar(select(Notification).where(Notification.id == claim.id,
        Notification.state == 'processing', Notification.locked_at == claim.locked_at,
        Notification.attempts == claim.attempts).with_for_update().execution_options(populate_existing=True))
    if n is None:
        return False
    n.locked_at = None
    if error is None:
        n.state = 'sent'
        n.sent_at = now
        n.last_error = None
    elif error.permanent:
        n.state = 'failed'
        n.last_error = error.kind[:500]
    else:
        n.state = 'pending'
        n.last_error = error.kind[:500]
        # After the configured fast-retry budget, keep trying at a slower cadence.
        delay = retry_delay(n.attempts, error.retry_after)
        if n.attempts >= config.max_attempts:
            delay = max(delay, 900)
        n.next_attempt_at = now + timedelta(seconds=delay)
    return True


async def process_one(sessions, config, send, now=None, *, preview=None):
    """No database transaction or row lock is held during the bounded network call."""
    async with sessions.begin() as session:
        claim = await reserve_one(session, config, now or datetime.now(timezone.utc), preview=preview)
    if claim is None:
        return False
    if claim is False:
        return True
    # Revalidate on a fresh transaction immediately before delivery, including the
    # lease. A concurrent change after this snapshot can still race with Telegram.
    async with sessions.begin() as session:
        n = await session.scalar(select(Notification).where(Notification.id == claim.id,
            Notification.state == 'processing', Notification.locked_at == claim.locked_at,
            Notification.attempts == claim.attempts))
        if n is not None and preview is not None and (n.request_id <= preview.after_request_id or n.recipient_telegram_id not in preview.recipients):
            raise RuntimeError('Preview notification not permitted')
        message = await message_for(session, n, config, datetime.now(timezone.utc)) if n else None
    if preview is not None and claim.recipient not in preview.recipients:
        raise RuntimeError('Preview recipient not permitted')
    if message is None:
        error = DeliveryError('obsolete_or_recipient_unavailable', permanent=True)
    else:
        error = None
        try:
            await send(claim.recipient, message)
        except DeliveryError as exc:
            error = exc
    async with sessions.begin() as session:
        await finish_delivery(session, claim, config, error, datetime.now(timezone.utc))
    return True
