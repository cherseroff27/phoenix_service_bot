"""Run the legal constructor on a disposable clone of the LOCAL development DB."""
import argparse
import os
from pathlib import Path
import sys
import tempfile

from scripts import rehearse_migration as rehearsal
from scripts.run_local_services import Child, MODULES, launcher_lock, supervise

TARGET = '20261207_01'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--with-test-bot', action='store_true', help='Use only a dedicated local test bot token')
    args = parser.parse_args()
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
        if before != '20261205_02':
            raise RuntimeError('Expected the unchanged source revision 20261205_02')
        config = rehearsal.ROOT/'alembic.ini'
        rehearsal.migration_path(config, before, TARGET)
        with tempfile.TemporaryDirectory(prefix='phoenix-legal-preview-') as directory:
            with rehearsal.clone(source, Path(directory)) as scratch:
                cols = rehearsal.table_columns(scratch)
                snapshot = rehearsal.fingerprint(scratch, cols)
                rehearsal.alembic(config, scratch, 'upgrade', TARGET)
                rehearsal.alembic(config, scratch, 'check')
                if rehearsal.get_revision(scratch) != TARGET:
                    raise RuntimeError('Target revision not reached')
                rehearsal.assert_preserved(scratch, cols, snapshot)
                original = os.environ.get('POSTGRES_DB')
                try:
                    os.environ['POSTGRES_DB'] = scratch
                    print('Preview uses a disposable database; all edits will be discarded on exit.', flush=True)
                    print('Open local web panel /documents. Ctrl+C stops the preview. Worker is disabled.', flush=True)
                    names = ['web', 'bot'] if args.with_test_bot else ['web']
                    supervise([Child(name, MODULES[name]) for name in names])
                finally:
                    if original is None:
                        os.environ.pop('POSTGRES_DB', None)
                    else:
                        os.environ['POSTGRES_DB'] = original
        if rehearsal.get_revision(source) != before:
            raise RuntimeError('Source revision unexpectedly changed')
        print('Preview closed. Source schema unchanged:', before, flush=True)


if __name__ == '__main__':
    main()
