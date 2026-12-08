"""Run the published bot UI on a disposable clone of the LOCAL development DB."""
import argparse
import os
from pathlib import Path
import sys
import tempfile

from scripts import rehearse_migration as rehearsal
from app.worker.preview import RECIPIENTS_ENV, AFTER_ENV, parse_recipients
from scripts.run_local_services import Child, MODULES, launcher_lock, supervise

TARGET = '20261208_02'
SUPPORTED_SOURCES = ('20261207_04', '20261208_01', TARGET)


def validate_preview_path(config, before):
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    if before not in SUPPORTED_SOURCES:
        raise RuntimeError(f'Expected local source revision in {SUPPORTED_SOURCES}; got {before}')
    if ScriptDirectory.from_config(Config(str(config))).get_heads() != [TARGET]:
        raise RuntimeError(f'Preview target {TARGET} must match the single candidate head')
    return rehearsal.migration_path(config, before, TARGET) if before != TARGET else []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--with-test-bot', action='store_true', help='Use only a dedicated local test bot token')
    parser.add_argument('--with-test-worker', action='store_true', help='Send real notifications only to approved test IDs for newly created requests')
    args = parser.parse_args()
    if args.with_test_worker and not args.with_test_bot:
        parser.error('--with-test-worker requires --with-test-bot')
    from app.config import get_settings
    settings = get_settings()
    rehearsal.validate_settings(settings)
    rehearsal.local_docker_guard()
    if settings.web_host not in ('127.0.0.1', 'localhost', '::1'):
        raise RuntimeError('Preview requires a loopback web host')
    if args.with_test_bot and input('Dedicated LOCAL test Telegram bot token configured? Type YES: ').strip() != 'YES':
        print('Cancelled; no database changes.')
        return
    with launcher_lock(Path(sys.prefix)/'.phoenix_local_services.lock'):
        source = rehearsal.MAIN
        before = rehearsal.get_revision(source)
        config = rehearsal.ROOT/'alembic.ini'
        validate_preview_path(config, before)
        recipients = None
        if args.with_test_bot:
            print('Only approved test accounts may use the bot. Worker (if enabled) sends only for new requests.')
            print('Known local client/staff Telegram IDs (for identification only):')
            print(rehearsal.psql(source, "SELECT 'client' AS role, telegram_id, full_name FROM users WHERE is_active AND telegram_id IS NOT NULL UNION ALL SELECT role, telegram_id, full_name FROM employees WHERE is_active AND telegram_id IS NOT NULL ORDER BY 1, 2"))
            try:
                recipients = parse_recipients(input('Approved test Telegram IDs (comma separated): '))
            except ValueError as exc:
                parser.error(str(exc))
            if input('Use only these test Telegram IDs? Type YES: ').strip() != 'YES':
                print('Cancelled; no database changes.')
                return
        with tempfile.TemporaryDirectory(prefix='phoenix-ui-preview-') as directory:
            with rehearsal.clone(source, Path(directory)) as scratch:
                cols = rehearsal.table_columns(scratch)
                snapshot = rehearsal.fingerprint(scratch, cols)
                rehearsal.alembic(config, scratch, 'upgrade', TARGET)
                rehearsal.alembic(config, scratch, 'check')
                if rehearsal.get_revision(scratch) != TARGET:
                    raise RuntimeError('Target revision not reached')
                rehearsal.assert_preserved(scratch, cols, snapshot)
                original = {k: os.environ.get(k) for k in ('POSTGRES_DB', RECIPIENTS_ENV, AFTER_ENV)}
                try:
                    os.environ['POSTGRES_DB'] = scratch
                    print('Preview uses a disposable database; all edits will be discarded on exit.', flush=True)
                    names = ['web', 'bot'] if args.with_test_bot else ['web']
                    if recipients is not None:
                        os.environ[RECIPIENTS_ENV] = ','.join(str(x) for x in sorted(recipients))
                        os.environ[AFTER_ENV] = rehearsal.psql(scratch, 'SELECT coalesce(max(id), 0) FROM requests')
                        if args.with_test_worker:
                            names.append('worker')
                            print('Worker enabled: approved test recipients and new requests only.', flush=True)
                        else:
                            print('Worker is disabled.', flush=True)
                    else:
                        os.environ.pop(RECIPIENTS_ENV, None)
                        os.environ.pop(AFTER_ENV, None)
                        print('Worker is disabled.', flush=True)
                    print('Open local web panel /bot-ui. Ctrl+C stops the preview.', flush=True)
                    supervise([Child(name, MODULES[name]) for name in names])
                finally:
                    for key, value in original.items():
                        if value is None:
                            os.environ.pop(key, None)
                        else:
                            os.environ[key] = value
        if rehearsal.get_revision(source) != before:
            raise RuntimeError('Source revision unexpectedly changed')
        print('Preview closed. Source schema unchanged:', before, flush=True)


if __name__ == '__main__':
    main()
