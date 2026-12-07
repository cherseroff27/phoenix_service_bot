"""Draft storage only: runtime screens never read drafts."""
from dataclasses import dataclass

from sqlalchemy import select, text
from app.bot.ui_config import UIConfigError, default_config, validate_config
from app.database.models import BotUIDraft, Employee


@dataclass(frozen=True, slots=True)
class Draft:
    revision: int
    config: dict


async def get_draft(session):
    row = await session.scalar(select(BotUIDraft).where(BotUIDraft.id == 1).execution_options(populate_existing=True))
    return Draft(row.revision, validate_config(row.config)) if row is not None else Draft(0, default_config())


async def save_draft(session, *, actor_id, expected_revision, config):
    config = validate_config(config)
    if type(expected_revision) is not int or expected_revision < 0:
        raise UIConfigError('Недопустимая версия черновика.')
    actor = await session.scalar(select(Employee).where(Employee.id == actor_id).with_for_update().execution_options(populate_existing=True))
    if actor is None or not actor.is_active or actor.role != 'admin':
        raise UIConfigError('Доступ запрещён.')
    # Lock initialization even when there is no row; serializes competing administrators.
    await session.execute(text('SELECT pg_advisory_xact_lock(73510943)'))
    row = await session.scalar(select(BotUIDraft).where(BotUIDraft.id == 1).with_for_update().execution_options(populate_existing=True))
    if expected_revision != (row.revision if row is not None else 0):
        raise UIConfigError('Черновик уже изменён. Обновите страницу и проверьте настройки.')
    if row is None:
        row = BotUIDraft(id=1, revision=1, config=config, updated_by_id=actor.id)
        session.add(row)
    else:
        row.config, row.revision, row.updated_by_id = config, row.revision + 1, actor.id
    await session.flush()
    return Draft(row.revision, validate_config(row.config))
