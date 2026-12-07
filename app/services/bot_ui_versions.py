"""Version selection and immutable history."""
from hashlib import sha256
import json

from sqlalchemy import select, text
from app.bot.ui_config import UIConfigError, default_config, validate_config
from app.database.models import BotUIVersion, Employee
from app.services.bot_ui import get_draft


def digest(config):
    return sha256(json.dumps(config, sort_keys=True, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def verified_config(row):
    config = validate_config(row.config)
    if digest(config) != row.content_hash:
        raise UIConfigError('Контрольная сумма версии не совпадает.')
    return config


async def selected_id(session):
    return (await session.scalar(select(BotUIVersion.id).order_by(BotUIVersion.id.desc()).limit(1))) or 0


async def selected_config(session):
    row = await session.scalar(select(BotUIVersion).order_by(BotUIVersion.id.desc()).limit(1))
    return (row.id, verified_config(row)) if row is not None else (0, default_config())


async def history(session, before=None):
    stmt = select(BotUIVersion.id, BotUIVersion.content_hash, BotUIVersion.action,
        BotUIVersion.draft_revision, BotUIVersion.restored_from_id,
        BotUIVersion.published_by_id, BotUIVersion.published_at, Employee.full_name.label('author')).join(
        Employee, Employee.id == BotUIVersion.published_by_id)
    if before is not None:
        stmt = stmt.where(BotUIVersion.id < before)
    rows = (await session.execute(stmt.order_by(BotUIVersion.id.desc()).limit(51))).all()
    return rows[:50], rows[49].id if len(rows) > 50 else None


async def get_version(session, version_id):
    row = await session.scalar(select(BotUIVersion).where(BotUIVersion.id == version_id))
    if row is None:
        raise UIConfigError('Версия не найдена.')
    return row, verified_config(row)


async def select_version(session, *, actor_id, expected_selected, expected_draft, action, source_id=None):
    if (type(expected_selected) is not int or expected_selected < 0 or
        type(expected_draft) is not int or expected_draft < 0 or
        action not in ('publish', 'restore', 'default') or
        (action == 'restore' and (type(source_id) is not int or source_id <= 0)) or
        (action != 'restore' and source_id is not None)):
        raise UIConfigError('Недопустимые параметры публикации.')
    actor = await session.scalar(select(Employee).where(Employee.id == actor_id).with_for_update().execution_options(populate_existing=True))
    if actor is None or not actor.is_active or actor.role != 'admin':
        raise UIConfigError('Доступ запрещён.')
    # Same lock and order as save_draft: serialize draft edits and selections.
    await session.execute(text('SELECT pg_advisory_xact_lock(73510943)'))
    current = await selected_id(session)
    if current != expected_selected:
        raise UIConfigError('Выбранная версия уже изменилась. Обновите страницу.')
    draft = await get_draft(session)
    if draft.revision != expected_draft:
        raise UIConfigError('Черновик уже изменён. Обновите страницу.')
    if action == 'publish':
        config = draft.config
    elif action == 'restore':
        _, config = await get_version(session, source_id)
    else:
        config = default_config()
    config = validate_config(config)
    row = BotUIVersion(config=config, content_hash=digest(config), action=action,
        draft_revision=draft.revision if action == 'publish' else None,
        restored_from_id=source_id, published_by_id=actor.id)
    session.add(row)
    await session.flush()
    return row.id
