"""Add version storage to the already migrated LOCAL TEST database only.

Revision 04 is not released. The production updater permits one new migration.
No tables or existing rows are removed; main and production are never modified.
"""
import asyncio
import importlib
from pathlib import Path
import sys

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from app.config import get_settings
from app.database.base import Base
from app.database import models  # noqa: F401
from app.database.session import create_engine
from scripts import rehearse_migration as rehearsal
from scripts.run_local_services import launcher_lock


def reconcile(connection):
    if connection.execute(text('SELECT current_database()')).scalar_one() != rehearsal.TEST:
        raise RuntimeError('Refusing non-test database')
    connection.execute(text('SELECT pg_advisory_xact_lock(73510943)'))
    context = MigrationContext.configure(connection, opts={'compare_type': True})
    if context.get_current_heads() != ('20261207_04',):
        raise RuntimeError('Expected TEST revision 20261207_04')
    changes = compare_metadata(context, Base.metadata)
    if changes:
        if len(changes) != 1 or changes[0][0] != 'add_table' or changes[0][1].name != 'bot_ui_versions':
            raise RuntimeError('Unexpected test schema drift; no changes applied')
        module = importlib.import_module('migrations.versions.20261207_04_bot_ui_drafts')
        module.create_versions(Operations(context))
    if compare_metadata(context, Base.metadata):
        raise RuntimeError('Schema still differs; transaction rolled back')
    triggers = set(connection.execute(text("""SELECT tgname FROM pg_trigger
        WHERE tgrelid = 'public.bot_ui_versions'::regclass AND NOT tgisinternal
        AND tgenabled = 'O'""")).scalars())
    if not {'phoenix_bot_ui_version_immutable','phoenix_bot_ui_version_no_truncate'} <= triggers:
        raise RuntimeError('Missing immutable history triggers')


async def run():
    engine = create_engine(testing=True)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(reconcile)
    finally:
        await engine.dispose()


def main():
    rehearsal.validate_settings(get_settings())
    rehearsal.local_docker_guard()
    with launcher_lock(Path(sys.prefix)/'.phoenix_local_services.lock'):
        asyncio.run(run())
    print('Local TEST schema reconciled at 20261207_04; existing data preserved.')


if __name__ == '__main__':
    main()
