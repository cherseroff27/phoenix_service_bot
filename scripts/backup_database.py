"""Binary PostgreSQL backups for local or production Compose, no Python DB dependencies.

Verification restores only to a newly created, randomly named temporary database.
Never pass untrusted dumps to pg_restore. The source database is never overwritten.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import os
import re
from pathlib import Path
import subprocess
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
BASE_REVISION = '20261205_02'
REVISION_PATTERN = re.compile(r'[A-Za-z0-9_]{1,32}\Z', re.ASCII)
TABLES = ('users', 'employees', 'service_categories', 'services', 'request_statuses',
          'requests', 'request_status_history', 'appointments', 'notifications', 'staff_sessions', 'alembic_version')


def compose(production: bool) -> list[str]:
    if production:
        return ['docker', 'compose', '--env-file', '.env.production', '-f', 'compose.production.yml']
    return ['docker', 'compose', '-f', 'docker-compose.yml']


def db_command(production: bool, command: str, *args: str) -> list[str]:
    # Container-local socket, with the bootstrap user of this specific stack.
    return [*compose(production), 'exec', '-T', 'postgres', 'sh', '-ec', command, 'sh', *args]


def run(production: bool, command: str, *args: str, **kwargs):
    return subprocess.run(db_command(production, command, *args), cwd=ROOT, check=True, **kwargs)


def private_directory(production: bool) -> Path:
    folder = ROOT / 'backups' / ('production' if production else 'local')
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == 'posix':
        folder.chmod(0o700)
    return folder


def create_backup(production: bool) -> Path:
    folder = private_directory(production)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    target = folder / f'phoenix-{stamp}-{uuid4().hex}.dump'
    partial = target.with_suffix('.dump.part')
    fd = os.open(partial, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_BINARY', 0), 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            run(production, 'test "$POSTGRES_DB" = phoenix_service_db; exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner --no-acl', stdout=stream)
            stream.flush()
            os.fsync(stream.fileno())
        if partial.stat().st_size == 0:
            raise RuntimeError('Empty backup')
        with partial.open('rb') as stream:
            run(production, 'exec pg_restore --list', stdin=stream, stdout=subprocess.DEVNULL)
        partial.replace(target)
        print(f'Backup: {target.relative_to(ROOT)} ({target.stat().st_size} bytes)')
        return target
    finally:
        partial.unlink(missing_ok=True)


def restore_check(production: bool, archive: Path, expected_revision: str = BASE_REVISION) -> None:
    if not REVISION_PATTERN.fullmatch(expected_revision):
        raise ValueError('Expected an exact Alembic revision')
    archive = archive.resolve(strict=True)
    if not archive.is_file() or archive.suffix != '.dump':
        raise ValueError('Select a trusted .dump created by this project')
    # No user-supplied DB names; the source and test DB cannot be selected here.
    temporary = 'phoenix_restore_' + uuid4().hex
    run(production, 'exec createdb -U "$POSTGRES_USER" --maintenance-db=postgres --template=template0 "$1"', temporary)
    try:
        with archive.open('rb') as stream:
            run(production, 'exec pg_restore -U "$POSTGRES_USER" -d "$1" --exit-on-error --single-transaction --no-owner --no-acl', temporary, stdin=stream)
        table_names = ','.join("'" + name + "'" for name in TABLES)
        sql = f"SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' AND table_name IN ({table_names});"
        result = run(production, 'exec psql -X -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$1" -c "$2"', temporary, sql, stdout=subprocess.PIPE, text=True)
        if result.stdout.strip() != str(len(TABLES)):
            raise RuntimeError('Expected application tables missing from restored database')
        rev = run(production, 'exec psql -X -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$1" -c "SELECT version_num FROM alembic_version"', temporary, stdout=subprocess.PIPE, text=True)
        if rev.stdout.strip() != expected_revision:
            raise RuntimeError('Unexpected restored schema revision')
        # Read all key tables; output counts only, never personal records.
        for table in ('users', 'employees', 'services', 'requests', 'appointments', 'notifications'):
            result = run(production, 'exec psql -X -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$1" -c "$2"', temporary, f'SELECT count(*) FROM {table}', stdout=subprocess.PIPE, text=True)
            print(f'{table}: {result.stdout.strip()}')
        total = run(production, 'exec psql -X -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$1" -c "$2"', temporary,
                    "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'",
                    stdout=subprocess.PIPE, text=True).stdout.strip()
        if not total.isdecimal() or int(total) < len(TABLES):
            raise RuntimeError('Invalid restored table count')
        print(f'Restore verified: {total} tables, revision {rev.stdout.strip()}')
    finally:
        # Do not use --force or a caller-provided name; drop only our scratch DB.
        run(production, 'exec dropdb -U "$POSTGRES_USER" --maintenance-db=postgres "$1"', temporary)
        print('Temporary restore database removed.')


def prune(production: bool, retention_days: int, keep: Path) -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    for path in private_directory(production).glob('phoenix-*.dump'):
        if path != keep and path.is_file() and not path.is_symlink() and datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < cutoff:
            path.unlink()


def main() -> None:
    global ROOT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--production', action='store_true', help='Use separate production Compose project')
    parser.add_argument('--project-root', type=Path, help='Explicit production Compose root for the uploaded release tool')
    parser.add_argument('--expected-revision', default=BASE_REVISION)
    sub = parser.add_subparsers(dest='action', required=True)
    create = sub.add_parser('create')
    create.add_argument('--verify', action='store_true')
    create.add_argument('--retention-days', type=int, default=0, help='0 disables removal; production timer uses 14')
    verify = sub.add_parser('verify')
    verify.add_argument('archive', type=Path)
    args = parser.parse_args()
    if not REVISION_PATTERN.fullmatch(args.expected_revision):
        parser.error('Expected an exact Alembic revision')
    if args.project_root is not None:
        if not args.production or args.project_root.resolve() != Path('/opt/phoenix_service'):
            parser.error('Explicit root is restricted to the production project')
        ROOT = args.project_root.resolve()
    if args.action == 'verify':
        restore_check(args.production, args.archive, args.expected_revision)
    else:
        if args.retention_days < 0:
            parser.error('Retention cannot be negative')
        archive = create_backup(args.production)
        if args.verify:
            restore_check(args.production, archive, args.expected_revision)
        if args.retention_days:
            prune(args.production, args.retention_days, archive)


if __name__ == '__main__':
    main()
