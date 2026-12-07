"""Rehearse Alembic upgrades only on a disposable LOCAL PostgreSQL database.

The development/source database is read-only throughout. This command cannot
run against the production Compose project and never starts a Telegram bot.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
MAIN = 'phoenix_service_db'
TEST = 'phoenix_service_test_db'
SCRATCH = re.compile(r'phoenix_rehearsal_[0-9a-f]{32}\Z', re.ASCII)
REV = re.compile(r'[A-Za-z0-9_]{1,32}\Z', re.ASCII)
PROBE = 'phoenix_rehearsal_probe'
FAIL = 'phoenix_rehearsal_failure'
EXPECTED_FAILURE = 'PHOENIX_REHEARSAL_EXPECTED_FAILURE'


def run(*args, **kw):
    return subprocess.run([str(x) for x in args], cwd=ROOT, check=True, **kw)


def validate_settings(settings):
    if (settings.app_env != 'development' or settings.postgres_host not in {'localhost', '127.0.0.1', '::1'}
            or settings.postgres_port != 5433 or settings.postgres_db != MAIN
            or settings.test_postgres_db != TEST):
        raise RuntimeError('Expected development database on localhost:5433; refused')


def local_docker_guard():
    if any(k in os.environ for k in ('DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH')):
        raise RuntimeError('Unset alternate Docker connection environment variables first')
    endpoint = run('docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}',
                   stdout=subprocess.PIPE, text=True).stdout.strip()
    if not (endpoint.startswith('npipe://') or endpoint.startswith('unix://')) or '\n' in endpoint:
        raise RuntimeError('Only a local Docker socket is supported')


def db(command, *args, **kw):
    # This project and filename are the local development Compose stack only.
    return run('docker', 'compose', '-p', 'phoenix_service', '-f', ROOT/'docker-compose.yml',
               'exec', '-T', 'postgres', 'sh', '-ec',
               'test "$POSTGRES_DB" = phoenix_service_db; '+command, 'sh', *args, **kw)


def safe_scratch(name):
    if not SCRATCH.fullmatch(name):
        raise ValueError('Refusing to modify a non-rehearsal database')
    return name


def psql(database, sql):
    if database not in (MAIN, TEST):
        safe_scratch(database)
    return db('exec psql -X -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$1" -c "$2"',
              database, sql, stdout=subprocess.PIPE, text=True, encoding='utf-8').stdout.strip()


def get_revision(database):
    value = psql(database, 'SELECT version_num FROM public.alembic_version')
    if not REV.fullmatch(value):
        raise RuntimeError('Expected exactly one valid Alembic revision')
    return value


def migration_path(config, before, after):
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    if not REV.fullmatch(before) or not REV.fullmatch(after) or before == after:
        raise ValueError('Supply distinct exact revision identifiers')
    scripts = ScriptDirectory.from_config(Config(str(config)))
    if scripts.get_heads() != [after]:
        raise RuntimeError('Target must be the single candidate head')
    if scripts.get_revision(before).revision != before:
        raise RuntimeError('Source revision must be exact')
    chain = list(scripts.iterate_revisions(after, before))
    parent = before
    for node in reversed(chain):
        if node.down_revision != parent or node.dependencies:
            raise RuntimeError('Only a linear upgrade chain is supported')
        parent = node.revision
    if not chain or parent != after:
        raise RuntimeError('No valid forward migration path')
    return [node.revision for node in reversed(chain)]


def ident(name):
    return '"'+name.replace('"','""')+'"'


def table_columns(database):
    safe_scratch(database)
    return json.loads(psql(database, """
        SELECT coalesce(json_agg(json_build_array(c.table_name,c.column_name)
            ORDER BY c.table_name,c.ordinal_position), '[]'::json)
        FROM information_schema.columns c JOIN information_schema.tables t
            ON t.table_schema=c.table_schema AND t.table_name=c.table_name
        WHERE c.table_schema='public' AND t.table_type='BASE TABLE'
          AND c.table_name <> 'alembic_version'
    """))


def fingerprint(database, columns):
    """Compare only pre-existing columns; no personal values are printed."""
    safe_scratch(database)
    tables = {}
    for table, column in columns:
        tables.setdefault(table, []).append(column)
    result = {}
    for table, cols in tables.items():
        values = ','.join(ident(c) for c in cols)
        sql = ("SELECT count(*) || ':' || encode(sha256(convert_to("
               "coalesce(string_agg(h,'' ORDER BY h),''),'UTF8')),'hex') FROM ("
               "SELECT encode(sha256(convert_to(jsonb_build_array("+values+
               ")::text,'UTF8')),'hex') AS h FROM public."+ident(table)+") AS row_hashes")
        digest = psql(database, sql)
        if not re.fullmatch(r'[0-9]+:[0-9a-f]{64}', digest):
            raise RuntimeError('Invalid data fingerprint')
        result[table] = digest
    return result


def assert_preserved(database, columns, before):
    if not set(map(tuple, columns)) <= set(map(tuple, table_columns(database))):
        raise RuntimeError('Existing table or column removed')
    after = fingerprint(database, columns)
    if before != after:
        changed = sorted(name for name in before if before[name] != after.get(name))
        raise RuntimeError('Existing rows changed: '+', '.join(changed))
    print(f'Existing data preserved: {len(before)} tables, {sum(int(x.split(":")[0]) for x in before.values())} rows', flush=True)


@contextmanager
def clone(source, temp):
    if source not in (MAIN, TEST):
        raise ValueError('Source must be a local development or test database')
    scratch = safe_scratch('phoenix_rehearsal_'+uuid4().hex)
    dump = temp/'source.dump'
    with dump.open('xb') as f:
        if os.name == 'posix':
            os.chmod(dump, 0o600)
        db('exec pg_dump -U "$POSTGRES_USER" -d "$1" -Fc --no-owner --no-acl', source, stdout=f)
    if not dump.stat().st_size:
        raise RuntimeError('Empty dump')
    with dump.open('rb') as f:
        db('exec pg_restore --list', stdin=f, stdout=subprocess.DEVNULL)
    db('exec createdb -U "$POSTGRES_USER" --maintenance-db=postgres --template=template0 "$1"', scratch)
    try:
        with dump.open('rb') as f:
            db('exec pg_restore -U "$POSTGRES_USER" -d "$1" --exit-on-error --single-transaction --no-owner --no-acl', scratch, stdin=f)
        print('Local database cloned:', scratch, flush=True)
        yield scratch
    finally:
        db('exec dropdb -U "$POSTGRES_USER" --maintenance-db=postgres "$1"', safe_scratch(scratch))
        print('Temporary database removed.', flush=True)


def alembic(config, scratch, *args, capture=False):
    safe_scratch(scratch)
    # Existing local credentials are inherited, but destination is fixed to our
    # random scratch DB and local host. Never set production mode or start services.
    env = {k:v for k,v in os.environ.items() if k.upper() not in {'POSTGRES_DB','POSTGRES_HOST','POSTGRES_PORT','APP_ENV'}}
    env.update(APP_ENV='development', POSTGRES_HOST='127.0.0.1', POSTGRES_PORT='5433', POSTGRES_DB=scratch)
    return run(sys.executable, '-m', 'alembic', '-c', config, *args, env=env,
               **({'stdout':subprocess.PIPE, 'stderr':subprocess.STDOUT, 'text':True} if capture else {}))


def probe_config(temp, before):
    if not REV.fullmatch(before):
        raise ValueError('Invalid source revision')
    config = temp/'alembic.ini'
    shutil.copyfile(ROOT/'alembic.ini', config)
    shutil.copytree(ROOT/'migrations', temp/'migrations', ignore=shutil.ignore_patterns('__pycache__'))
    versions = temp/'migrations'/'versions'
    (versions/'probe.py').write_text(f'''from alembic import op\nimport sqlalchemy as sa\nrevision = {PROBE!r}\ndown_revision = {before!r}\nbranch_labels = None\ndepends_on = None\ndef upgrade():\n    op.create_table('phoenix_rehearsal_probe', sa.Column('id', sa.Integer(), primary_key=True))\n    op.execute('INSERT INTO phoenix_rehearsal_probe (id) VALUES (1)')\ndef downgrade():\n    op.drop_table('phoenix_rehearsal_probe')\n''', encoding='utf-8')
    (versions/'failure.py').write_text(f'''from alembic import op\nimport sqlalchemy as sa\nrevision = {FAIL!r}\ndown_revision = {PROBE!r}\nbranch_labels = None\ndepends_on = None\ndef upgrade():\n    op.create_table('phoenix_rehearsal_failed', sa.Column('id', sa.Integer(), primary_key=True))\n    raise RuntimeError({EXPECTED_FAILURE!r})\ndef downgrade():\n    op.drop_table('phoenix_rehearsal_failed')\n''', encoding='utf-8')
    return config


def rehearse(source, before, after, self_test=False):
    from app.config import get_settings
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    settings = get_settings()
    validate_settings(settings)
    local_docker_guard()
    if psql(source, 'SELECT current_database()') != source:
        raise RuntimeError('Source database mismatch')
    if psql(source, 'SELECT current_user') != settings.postgres_user:
        raise RuntimeError('Local database role differs from application settings')
    config = ROOT/'alembic.ini'
    actual = get_revision(source)
    if self_test:
        if ScriptDirectory.from_config(Config(str(config))).get_heads() != [actual]:
            raise RuntimeError('Self-test requires the source schema at the current code head')
        before = actual
    else:
        if actual != before:
            raise RuntimeError(f'Source revision is {actual}, not {before}; refused')
        print('Planned revisions:', ', '.join(migration_path(config, before, after)), flush=True)
    with tempfile.TemporaryDirectory(prefix='phoenix-rehearsal-') as work:
        temp = Path(work)
        with clone(source, temp) as scratch:
            if get_revision(scratch) != before:
                raise RuntimeError('Restored revision mismatch')
            columns = table_columns(scratch)
            if not columns:
                raise RuntimeError('No existing application tables found')
            snapshot = fingerprint(scratch, columns)
            if self_test:
                # Baseline model/schema consistency, then deliberately exercise
                # both a real additive DDL change and failed transactional DDL.
                alembic(config, scratch, 'check')
                candidate = probe_config(temp, before)
                alembic(candidate, scratch, 'upgrade', PROBE)
                if get_revision(scratch) != PROBE or psql(scratch, 'SELECT count(*) FROM public.phoenix_rehearsal_probe') != '1':
                    raise RuntimeError('Probe migration not applied')
                assert_preserved(scratch, columns, snapshot)
                try:
                    alembic(candidate, scratch, 'upgrade', FAIL, capture=True)
                except subprocess.CalledProcessError as exc:
                    if EXPECTED_FAILURE not in (exc.stdout or ''):
                        raise RuntimeError('Unexpected reason for failed probe') from None
                else:
                    raise RuntimeError('Expected migration failure did not occur')
                if (get_revision(scratch) != PROBE or
                        psql(scratch, "SELECT to_regclass('public.phoenix_rehearsal_failed') IS NULL") != 't'):
                    raise RuntimeError('Failed migration was not rolled back')
                assert_preserved(scratch, columns, snapshot)
                print('Transactional failure recovery verified.', flush=True)
            else:
                alembic(config, scratch, 'upgrade', after)
                if get_revision(scratch) != after:
                    raise RuntimeError('Target revision not reached')
                alembic(config, scratch, 'check')
                assert_preserved(scratch, columns, snapshot)
    if get_revision(source) != before:
        raise RuntimeError('Source revision changed concurrently; investigate')
    print('Migration rehearsal passed. Source schema unchanged:', before, flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', choices=['main','test'], default='main')
    p.add_argument('--self-test', action='store_true')
    p.add_argument('--from-revision')
    p.add_argument('--to-revision')
    args = p.parse_args()
    if args.self_test:
        if args.from_revision or args.to_revision:
            p.error('--self-test cannot be combined with revision arguments')
    elif not args.from_revision or not args.to_revision:
        p.error('Use --self-test or provide both exact revisions')
    rehearse(MAIN if args.source == 'main' else TEST, args.from_revision, args.to_revision, args.self_test)


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        print('Migration rehearsal failed:', str(exc) if isinstance(exc, (RuntimeError, ValueError)) else type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
