"""Conservative Phoenix updater: ordinary releases and explicit additive upgrades.

The existing /opt/phoenix_service remains the infrastructure/backup directory.
Release sources and state live under releases/. No volume or DB restore operation.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import time
import uuid
import zipfile

ROOT = Path('/opt/phoenix_service')
REVISION = '20261205_02'
REVISION_ID = re.compile(r'[A-Za-z0-9_]{1,32}\Z', re.ASCII)
RELEASE_DIR = re.compile(r'v[0-9]+\.[0-9]+\.[0-9]+-[0-9a-f]{12}-[0-9a-f]{8}\Z', re.ASCII)
LIVE = 'phoenix-service:local'
SERVICES = ('bot', 'web', 'worker')
VERSION = re.compile(r'v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z', re.ASCII)
ROOT_FILES = {'Dockerfile.production', 'compose.production.yml', 'constraints.production.txt',
              'pyproject.toml', 'alembic.ini', '.dockerignore', '.env.production.example'}
DIRS = {'app', 'scripts', 'deploy', 'migrations'}
EXTENSIONS = {'.py', '.html', '.css', '.js', '.sql', '.mako', '.json', '.toml', '.yaml',
              '.yml', '.ini', '.sh', '.service', '.timer', '.svg', '.png', '.webp', '.jpg', '.ico'}
REQUIRED = ROOT_FILES | {'app/production.py', 'deploy/Caddyfile', 'deploy/setup_roles.sql',
                        'deploy/phoenix-backup.service', 'deploy/phoenix-backup.timer',
                        'deploy/start_production.sh', 'deploy/update_production.py',
                        'scripts/backup_database.py', 'scripts/prepare_production_env.py', 'migrations/env.py'}
# Frozen host infrastructure. The daily backup script stays installed on the host;
# release backups use the separately uploaded, revision-aware helper.
FROZEN = {'compose.production.yml', 'deploy/Caddyfile', 'deploy/setup_roles.sql',
          'deploy/phoenix-backup.service', 'deploy/phoenix-backup.timer', 'deploy/start_production.sh',
          'scripts/prepare_production_env.py', '.env.production.example'}


VENDOR_PREFIX = 'app/web/static/premium/vendor/'
VENDOR_LICENSES = {VENDOR_PREFIX + name for name in (
    'bootstrap.LICENSE.txt', 'sortablejs.LICENSE.txt', 'lucide.LICENSE.txt')}


def allowed(name: str) -> bool:
    if name in VENDOR_LICENSES:
        return True
    if name in ROOT_FILES:
        return True
    p = PurePosixPath(name)
    if str(p) != name or '\\' in name or p.is_absolute() or len(p.parts) < 2 or p.parts[0] not in DIRS:
        return False
    if any(x.startswith('.') or x.lower() in {'__pycache__', 'data', 'secrets', 'credentials', 'backups', 'logs', 'uploads'} for x in p.parts):
        return False
    return p.suffix.lower() in EXTENSIONS or name in {'deploy/Caddyfile', 'migrations/README'}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def unpack(archive: Path, checksum: str, dest: Path) -> dict:
    if archive.stat().st_size > 64*1024*1024 or not re.fullmatch(r'[0-9a-f]{64}', checksum):
        raise ValueError('Invalid archive size or checksum')
    # Read once: verify the exact bytes that are extracted.
    import io
    data = archive.read_bytes()
    if sha(data) != checksum:
        raise ValueError('Archive SHA256 mismatch')
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        entries = z.infolist()
        names = [e.filename for e in entries]
        if (len(names) != len(set(names)) or len(names) > 2000 or sum(e.file_size for e in entries) > 128*1024*1024
                or any(e.is_dir() or (e.external_attr >> 16) & 0o170000 not in (0, 0o100000) for e in entries)
                or any(n != 'release-manifest.json' and not allowed(n) for n in names)):
            raise ValueError('Unsafe release archive')
        manifest = json.loads(z.read('release-manifest.json'))
        if not VERSION.fullmatch(manifest['version']) or not re.fullmatch(r'[0-9a-f]{40}', manifest['commit']):
            raise ValueError('Invalid release identity')
        files = manifest['files']
        if set(names) != set(files) | {'release-manifest.json'} or not REQUIRED <= files.keys():
            raise ValueError('Release file list mismatch')
        for name, expected in files.items():
            content = z.read(name)
            if sha(content) != expected:
                raise ValueError('File checksum mismatch')
            target = dest/name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        (dest/'release-manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    return manifest


def normalized(path: Path) -> bytes:
    return path.read_bytes().replace(b'\r\n', b'\n')


def revision_files(base):
    return {p.relative_to(base).as_posix(): normalized(p) for p in (base/'migrations').rglob('*')
            if p.is_file() and '__pycache__' not in p.parts and p.suffix in {'.py', '.mako'}}


V160_CHAIN = ('20261207_04', '20261208_01', '20261208_02')
V160_REVISIONS = {
    'migrations/versions/20261208_01_request_materials.py': '624ffeb8953684386d959064beeefaf27613608fd76254a9f6bc77ac935d2ed1',
    'migrations/versions/20261208_02_request_trash.py': '104a5222cccb52af673dac08f3e32cbad9deddfee3ea09303cfac4d8bfb10fde',
}
V150_COMMIT = '25c77b7abb2c29b3fcdcf3839d4e1be4da6f4865'


def planned_chain(before, after):
    if (before, after) == (V160_CHAIN[0], V160_CHAIN[-1]):
        return V160_CHAIN[1:]
    return (after,)


def check_frozen(stage: Path, root: Path, schema_root=None, migration=False) -> None:
    for name in sorted(FROZEN):
        if normalized(stage/name) != normalized(root/name):
            raise RuntimeError(f'Infrastructure change requires separate review: {name}')
    schema_root = schema_root or root
    existing, candidate = revision_files(schema_root), revision_files(stage)
    if normalized(stage/'alembic.ini') != normalized(schema_root/'alembic.ini'):
        raise RuntimeError('Migration change blocked: Alembic configuration changed')
    if not migration:
        if existing != candidate:
            raise RuntimeError('Migration change blocked: use explicit migration mode')
        return
    if any(candidate.get(name) != data for name, data in existing.items()):
        raise RuntimeError('Migration change blocked: existing history changed')
    added = set(candidate) - set(existing)
    if migration == (V160_CHAIN[0], V160_CHAIN[-1]):
        if added != set(V160_REVISIONS) or any(sha(candidate[name]) != expected for name, expected in V160_REVISIONS.items()):
            raise RuntimeError('Expected exactly the two reviewed v1.6.0 revision files')
        return
    if len(added) != 1 or any(not re.fullmatch(r'migrations/versions/[A-Za-z0-9_]+\.py', x) for x in added):
        raise RuntimeError('Exactly one new revision file is allowed per migration release')


def exact_revision(value):
    if not isinstance(value, str) or not REVISION_ID.fullmatch(value):
        raise RuntimeError('Invalid exact revision')
    return value


def schema_root(folder, state):
    source = (state or {}).get('schema_source')
    if source is None:
        if (state or {}).get('revision', REVISION) != REVISION:
            raise RuntimeError('Missing recorded schema source')
        return ROOT
    if not isinstance(source, str) or not RELEASE_DIR.fullmatch(source):
        raise RuntimeError('Invalid schema source')
    path = folder/source
    if not path.is_dir() or path.is_symlink():
        raise RuntimeError('Recorded schema source unavailable')
    return path


def state_revision(state):
    return exact_revision((state or {}).get('revision', REVISION))


def save_state(folder, current, previous, expected, source=None):
    value = {'current': current, 'previous': previous, 'revision': expected}
    if source is not None:
        value['schema_source'] = source
    atomic_json(folder/'state.json', value)


def run(*args, capture=False, cwd=None):
    return subprocess.run([str(x) for x in args], cwd=cwd or ROOT, check=True,
                          stdout=subprocess.PIPE if capture else None, text=True).stdout


def compose(*args, capture=False):
    return run('docker', 'compose', '-p', 'phoenix_service_production', '--env-file', '.env.production',
               '-f', 'compose.production.yml', *args, capture=capture)


def image_id(image):
    value = run('docker', 'image', 'inspect', '--format', '{{.Id}}', image, capture=True).strip()
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', value):
        raise RuntimeError('Invalid image ID')
    return value


def container_info(service):
    cid = compose('ps', '-q', service, capture=True).strip()
    if not re.fullmatch(r'[0-9a-f]{12,64}', cid):
        raise RuntimeError(f'Expected exactly one running container: {service}')
    # Only non-secret state fields, never container environment.
    image, running, restarts = run('docker', 'inspect', '--format', '{{.Image}} {{.State.Running}} {{.RestartCount}}', cid, capture=True).split()
    return cid, image, running == 'true', int(restarts)


def revision():
    return compose('exec', '-T', 'postgres', 'psql', '-X', '-v', 'ON_ERROR_STOP=1', '-At', '-U', 'postgres',
                   '-d', 'phoenix_service_db', '-c', 'SELECT version_num FROM alembic_version', capture=True).strip()


def require_revision(expected=REVISION):
    if revision() != exact_revision(expected):
        raise RuntimeError('Unexpected DB revision; no automatic update or rollback')


def domain():
    lines = (ROOT/'.env.production').read_text(encoding='utf-8-sig').splitlines()
    values = [s.partition('=')[2] for s in lines if s.startswith('WEB_DOMAIN=')]
    if len(values) != 1 or not re.fullmatch(r'[a-z0-9.-]+', values[0]):
        raise RuntimeError('Invalid WEB_DOMAIN')
    return values[0]


def health():
    response = run('curl', '-fsS', '--max-time', '10', 'https://'+domain()+'/healthz', capture=True)
    if json.loads(response) != {'status': 'ok'}:
        raise RuntimeError('HTTPS health check failed')


def running_image():
    ids = set()
    for s in SERVICES:
        _, image, running, _ = container_info(s)
        if not running:
            raise RuntimeError(f'{s} not running')
        ids.add(image)
    if ids != {image_id(LIVE)}:
        raise RuntimeError('Containers and active image tag disagree; investigate before updating')
    return ids.pop()


def ready(expected):
    deadline = time.monotonic() + 90
    markers = {'bot': 'Run polling for bot', 'worker': 'Notification worker started'}
    while True:
        try:
            infos = {s: container_info(s) for s in SERVICES}
            if any(not running or image != expected or restarts for _, image, running, restarts in infos.values()):
                raise RuntimeError('Unexpected container image or restart')
            for s, marker in markers.items():
                p = subprocess.run(['docker', 'logs', '--tail', '200', infos[s][0]], check=True, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, cwd=ROOT)
                if marker not in p.stdout or 'TelegramConflictError' in p.stdout:
                    raise RuntimeError(f'{s} startup not confirmed')
            health()
            time.sleep(8)
            if any(container_info(s) != info for s, info in infos.items()):
                raise RuntimeError('Container state changed during stability check')
            health()
            return
        except (RuntimeError, ValueError, subprocess.CalledProcessError):
            if time.monotonic() >= deadline:
                raise RuntimeError('New application did not pass startup checks') from None
            time.sleep(3)


def switch(image, expected=REVISION):
    require_revision(expected)
    image_id(image)
    compose('stop', *SERVICES)
    run('docker', 'image', 'tag', image, LIVE)
    compose('up', '-d', '--no-build', '--pull', 'never', '--no-deps', '--force-recreate',
            '--wait', '--wait-timeout', '90', *SERVICES)
    ready(image_id(image))


def legacy_target(record, expected):
    if expected != V160_CHAIN[-1]:
        return False
    version = record.get('version', '')
    if not VERSION.fullmatch(version):
        raise RuntimeError('Unknown rollback image version')
    if tuple(map(int, version[1:].split('.'))) >= (1, 6, 0):
        return False
    if version != 'v1.5.0' or record.get('commit') != V150_COMMIT:
        raise RuntimeError('Legacy image not reviewed for the expanded schema')
    return True


# Any historical new-screen snapshot is incompatible with the old Studio.
# Never erase user data or rewrite immutable snapshots to force a rollback.
V160_ROLLBACK_SQL = """SELECT CASE WHEN
        EXISTS (SELECT 1 FROM requests WHERE trashed_at IS NOT NULL)
        OR EXISTS (SELECT 1 FROM purged_requests)
        OR EXISTS (SELECT 1 FROM requests WHERE materials <> '[]'::jsonb)
        OR EXISTS (SELECT 1 FROM services WHERE image_url LIKE 'data:image/jpeg;base64,%')
        OR EXISTS (SELECT 1 FROM bot_ui_drafts WHERE (config->'screens') ? 'order.materials')
        OR EXISTS (SELECT 1 FROM bot_ui_versions WHERE (config->'screens') ? 'order.materials')
        THEN 'blocked' ELSE 'safe' END"""


def require_legacy_compatibility(record, expected):
    if not legacy_target(record, expected):
        return
    if live_sql(V160_ROLLBACK_SQL) != 'safe':
        raise RuntimeError('Rollback to v1.5.0 blocked: new data requires v1.6.0 or a compatible forward release')


def switch_record(record, expected):
    if legacy_target(record, expected):
        # Stop all writers before the definitive check to close the race between
        # preflight and switching. The pending journal is already durable.
        require_revision(expected)
        require_legacy_compatibility(record, expected)
        compose('stop', *SERVICES)
        require_legacy_compatibility(record, expected)
    switch(record['image'], expected)


def atomic_json(path, value):
    tmp = path.with_suffix('.tmp')
    with tmp.open('w', encoding='utf-8') as f:
        json.dump(value, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_state(folder):
    p = folder/'state.json'
    return json.loads(p.read_text()) if p.exists() else None


@contextmanager
def locked(folder):
    import fcntl  # Linux server only; pure helpers can be tested on Windows.
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_uid != 0:
        raise RuntimeError('Release directory must be root-owned and not a symlink')
    folder.chmod(0o700)
    with (folder/'update.lock').open('a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another update is running') from None
        yield


def preflight(expected=REVISION):
    run('python3', '-m', 'scripts.prepare_production_env', 'check')
    compose('config', '--quiet')
    require_revision(expected)
    health()
    return running_image()


def backup(expected=REVISION):
    # The client uploads the release-matched verifier alongside this updater.
    # The installed daily backup unit and its host-side script are not changed.
    helper = Path(__file__).resolve().with_name('backup_database.py')
    if not helper.is_file():
        raise RuntimeError('Release backup verifier missing from upload')
    run('python3', helper, '--production', '--project-root', ROOT,
        '--expected-revision', exact_revision(expected), 'create', '--verify')


def protect(image, label):
    tag = 'phoenix-service:retained-'+label+'-'+uuid.uuid4().hex[:12]
    run('docker', 'image', 'tag', image, tag)
    return tag


def transition(folder, old, target, previous, expected=REVISION, source=None):
    """Same-schema transition. Record recovery before touching live containers."""
    journal = folder/'pending.json'
    atomic_json(journal, {'old': old, 'target': target, 'previous': previous, 'revision': expected,
                          'schema_source': source})
    try:
        switch_record(target, expected)
        save_state(folder, target, old, expected, source)
    except (Exception, KeyboardInterrupt):
        print('Switch failed; attempting same-schema recovery.', flush=True)
        try:
            switch_record(old, expected)
            save_state(folder, old, previous, expected, source)
        except (Exception, KeyboardInterrupt):
            print('RECOVERY NOT CONFIRMED. Run --rollback; pending journal retained.', flush=True)
            raise
        journal.unlink()
        print('Previous image restored. Update FAILED.', flush=True)
        raise
    journal.unlink()
    print('Active version:', target['version'], flush=True)


def candidate_command(release, candidate, *args):
    override = release/'check-image.yml'
    override.write_text('services:\n  initdb:\n    image: '+candidate+'\n', encoding='utf-8')
    return run('docker', 'compose', '-p', 'phoenix_service_production', '--env-file', '.env.production',
               '-f', 'compose.production.yml', '-f', override, 'run', '--rm', '--no-deps', '-T', '--pull', 'never',
               '--entrypoint', 'python', 'initdb', *args)


def validate_chain(release, candidate, before, after):
    # Load the actual candidate graph. Only the exact reviewed two-step path
    # or the original single linear revision is accepted.
    code = ("import sys; from alembic.config import Config; from alembic.script import ScriptDirectory; "
            "s=ScriptDirectory.from_config(Config('alembic.ini')); a,b,*expected=sys.argv[1:]; "
            "nodes=list(reversed(list(s.iterate_revisions(b,a)))); "
            "parents=[a]+expected[:-1]; "
            "ok=(s.get_heads()==[b] and s.get_revision(a).revision==a and "
            "[r.revision for r in nodes]==expected and "
            "all(r.down_revision==parent and not r.dependencies for r,parent in zip(nodes,parents))); "
            "sys.exit(0 if ok else 'Unexpected migration chain')")
    candidate_command(release, candidate, '-c', code, exact_revision(before), exact_revision(after), *planned_chain(before, after))


def live_sql(sql):
    return compose('exec', '-T', 'postgres', 'psql', '-X', '-v', 'ON_ERROR_STOP=1', '-At', '-U', 'postgres',
                   '-d', 'phoenix_service_db', '-c', sql, capture=True).strip()


def live_columns():
    return json.loads(live_sql("""SELECT coalesce(json_agg(json_build_array(c.table_name,c.column_name)
        ORDER BY c.table_name,c.ordinal_position), '[]'::json)
        FROM information_schema.columns c JOIN information_schema.tables t
          ON t.table_schema=c.table_schema AND t.table_name=c.table_name
        WHERE c.table_schema='public' AND t.table_type='BASE TABLE' AND c.table_name <> 'alembic_version'"""))


def identifier(value):
    return '"'+value.replace('"','""')+'"'


def live_fingerprint(columns):
    tables = {}
    for table, column in columns:
        tables.setdefault(table, []).append(column)
    if not tables:
        raise RuntimeError('No application tables to verify')
    result = {}
    for table, cols in tables.items():
        values = ','.join(identifier(c) for c in cols)
        sql = ("SELECT count(*) || ':' || encode(sha256(convert_to("
               "coalesce(string_agg(h,'' ORDER BY h),''),'UTF8')),'hex') FROM ("
               "SELECT encode(sha256(convert_to(jsonb_build_array("+values+
               ")::text,'UTF8')),'hex') AS h FROM public."+identifier(table)+") AS row_hashes")
        value = live_sql(sql)
        if not re.fullmatch(r'[0-9]+:[0-9a-f]{64}', value):
            raise RuntimeError('Invalid data fingerprint')
        result[table] = value
    return result


def require_no_migration_container():
    active = run('docker', 'ps', '--filter', 'label=com.docker.compose.project=phoenix_service_production',
                 '--filter', 'label=com.docker.compose.service=initdb', '--format', '{{.ID}}', capture=True).strip()
    if active:
        raise RuntimeError('An initdb/migration container is still running; do not switch images')


def verify_runtime_permissions():
    # The owner performs DDL, but ordinary app connections need the new objects.
    # Do not grant privileges automatically or allow application writes to Alembic.
    sql = """SELECT (
        has_schema_privilege('phoenix_app','public','USAGE')
        AND NOT has_schema_privilege('phoenix_app','public','CREATE')
        AND has_table_privilege('phoenix_app','public.alembic_version','SELECT')
        AND NOT has_table_privilege('phoenix_app','public.alembic_version','INSERT')
        AND NOT has_table_privilege('phoenix_app','public.alembic_version','UPDATE')
        AND NOT has_table_privilege('phoenix_app','public.alembic_version','DELETE')
        AND NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relkind IN ('r','p') AND c.relname <> 'alembic_version'
              AND NOT (has_table_privilege('phoenix_app',c.oid,'SELECT')
                  AND has_table_privilege('phoenix_app',c.oid,'INSERT')
                  AND has_table_privilege('phoenix_app',c.oid,'UPDATE')
                  AND has_table_privilege('phoenix_app',c.oid,'DELETE')))
        AND NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relkind='S'
              AND NOT (has_sequence_privilege('phoenix_app',c.oid,'USAGE')
                  AND has_sequence_privilege('phoenix_app',c.oid,'SELECT'))))"""
    if live_sql(sql) != 't':
        raise RuntimeError('Runtime database permissions did not pass validation')


def verify_migration(folder, pending):
    require_revision(pending['after'])
    source = pending['target']['source']
    release = schema_root(folder, {'revision': pending['after'], 'schema_source': source})
    candidate = pending['target']['retained_tag']
    if image_id(candidate) != pending['target']['image']:
        raise RuntimeError('Migration candidate image changed')
    candidate_command(release, candidate, '-m', 'alembic', 'check')
    verify_runtime_permissions()
    # Never auto-resume an image after an unexpected data/schema change.
    columns, snapshot = pending.get('columns'), pending.get('fingerprint')
    if not columns or not snapshot or not set(map(tuple, columns)) <= set(map(tuple, live_columns())):
        raise RuntimeError('Migration removed existing columns or has no verified snapshot')
    if live_fingerprint(columns) != snapshot:
        raise RuntimeError('Migration changed existing data; manual recovery required')
    print('Existing application data preserved.', flush=True)


def recover_migration(folder, pending):
    require_no_migration_container()
    actual = revision()
    if actual == pending['before']:
        # Verify the original data and schema if DDL might have started.
        if pending.get('fingerprint'):
            columns = pending['columns']
            if not set(map(tuple, columns)) <= set(map(tuple, live_columns())) or live_fingerprint(columns) != pending['fingerprint']:
                raise RuntimeError('Source revision retained but existing data changed; manual recovery required')
            # Old image must see its original schema. If it was already a
            # compatible rollback image, its Alembic head can be older; use
            # the schema release that defines the actual source revision.
            if pending.get('schema_source'):
                release = schema_root(folder, {'revision': actual, 'schema_source': pending['schema_source']})
                source_tag = 'phoenix-service:release-'+release.name
                candidate_command(release, source_tag, '-m', 'alembic', 'check')
            else:
                candidate_command(folder/pending['target']['source'], pending['old']['retained_tag'], '-m', 'alembic', 'check')
        switch_record(pending['old'], actual)
        save_state(folder, pending['old'], pending['previous'], actual, pending.get('schema_source'))
    elif actual == pending['after']:
        # Only the explicitly reviewed backwards-compatible expansion is accepted.
        # If new services may have accepted writes, comparing the pre-migration
        # snapshot would be incorrect. A durable validation marker is required.
        if not pending.get('validated'):
            verify_migration(folder, pending)
        switch_record(pending['old'], actual)
        save_state(folder, pending['old'], None, actual, pending['target']['source'])
    else:
        raise RuntimeError('Unknown DB revision; no automatic recovery or restore')
    (folder/'pending.json').unlink()
    print('Previous application image restored; database was not downgraded.', flush=True)


def migration_transition(folder, old, target, previous, before, after, source):
    journal = folder/'pending.json'
    pending = {'kind': 'migration', 'old': old, 'target': target, 'previous': previous,
               'before': before, 'after': after, 'schema_source': source, 'validated': False}
    atomic_json(journal, pending)
    try:
        require_no_migration_container()
        require_revision(before)
        compose('stop', *SERVICES)
        require_revision(before)
        backup(before)
        pending['columns'] = live_columns()
        pending['fingerprint'] = live_fingerprint(pending['columns'])
        atomic_json(journal, pending)
        release = folder/target['source']
        if image_id(target['retained_tag']) != target['image']:
            raise RuntimeError('Migration candidate image changed')
        candidate_command(release, target['retained_tag'], '-m', 'alembic', 'upgrade', after)
        require_no_migration_container()
        verify_migration(folder, pending)
        pending['validated'] = True
        atomic_json(journal, pending)
        switch_record(target, after)
        save_state(folder, target, old, after, target['source'])
    except (Exception, KeyboardInterrupt):
        print('Migration release failed; attempting non-destructive recovery.', flush=True)
        try:
            recover_migration(folder, pending)
        except (Exception, KeyboardInterrupt):
            print('RECOVERY NOT CONFIRMED. Pending journal retained. Do not restore or downgrade automatically.', flush=True)
            raise
        raise
    journal.unlink()
    print('Active version:', target['version'], flush=True)


def deploy(folder, archive, checksum, migration=None):
    if (folder/'pending.json').exists():
        raise RuntimeError('Interrupted update: inspect status, then use rollback or resume')
    state = read_state(folder)
    expected = state_revision(state)
    source = (state or {}).get('schema_source')
    reference = schema_root(folder, state)
    if migration is not None:
        require_no_migration_container()
        before, after = map(exact_revision, migration)
        if before != expected or before == after:
            raise RuntimeError('Requested migration does not match active schema')
    current = preflight(expected)
    if state and state['current']['image'] != current:
        raise RuntimeError('Recorded version differs from running containers')
    old = state['current'] if state else {'version': 'v1.0.0', 'image': current}
    staging = Path(tempfile.mkdtemp(prefix='stage-', dir=folder))
    try:
        manifest = unpack(archive, checksum, staging)
        if manifest['version'] == old['version']:
            raise RuntimeError('This version is already active; use a new version')
        if migration == (V160_CHAIN[0], V160_CHAIN[-1]) and (
                old.get('version') != 'v1.5.0' or old.get('commit') != V150_COMMIT
                or manifest['version'] != 'v1.6.0'):
            raise RuntimeError('Two-revision release is reserved for reviewed v1.5.0 -> v1.6.0')
        check_frozen(staging, ROOT, reference, migration or False)
        release = folder/(manifest['version']+'-'+manifest['commit'][:12]+'-'+uuid.uuid4().hex[:8])
        staging.rename(release)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    candidate = 'phoenix-service:release-'+release.name
    run('docker', 'build', '-t', candidate, '-f', release/'Dockerfile.production', release)
    image = image_id(candidate)
    if migration is None:
        candidate_command(release, candidate, '-m', 'alembic', 'check')
    else:
        validate_chain(release, candidate, before, after)
    require_revision(expected)
    if running_image() != current:
        raise RuntimeError('Live image changed during build')
    if migration is None:
        backup(expected)
    old = {**old, 'retained_tag': protect(current, 'previous')}
    target = {'version': manifest['version'], 'commit': manifest['commit'], 'image': image,
              'retained_tag': candidate, 'source': release.name}
    previous = (state or {}).get('previous')
    if migration is None:
        transition(folder, old, target, previous, expected, source)
    else:
        migration_transition(folder, old, target, previous, before, after, source)


def rollback(folder):
    journal = folder/'pending.json'
    if journal.exists():
        pending = json.loads(journal.read_text())
        if pending.get('kind') == 'migration':
            recover_migration(folder, pending)
            return
        expected = exact_revision(pending.get('revision', REVISION))
        require_revision(expected)
        switch_record(pending['old'], expected)
        save_state(folder, pending['old'], pending['previous'], expected, pending.get('schema_source'))
        journal.unlink()
        print('Interrupted update recovered:', pending['old']['version'])
        return
    state = read_state(folder)
    expected = state_revision(state)
    require_revision(expected)
    if not state or not state.get('previous'):
        raise RuntimeError('No previous release recorded')
    run('python3', '-m', 'scripts.prepare_production_env', 'check')
    compose('config', '--quiet')
    if image_id(LIVE) != state['current']['image']:
        raise RuntimeError('Recorded version differs from active image tag')
    image_id(state['previous']['image'])
    require_legacy_compatibility(state['previous'], expected)
    backup(expected)
    transition(folder, state['current'], state['previous'], state['previous'], expected, state.get('schema_source'))


def resume_pending(folder):
    journal = folder/'pending.json'
    if not journal.is_file():
        raise RuntimeError('No pending transition to resume')
    pending = json.loads(journal.read_text())
    target = pending['target']
    expected = exact_revision(pending['after'] if pending.get('kind') == 'migration' else pending.get('revision', REVISION))
    if expected != V160_CHAIN[-1] or legacy_target(target, expected):
        raise RuntimeError('Resume is reserved for a pending v1.6.0-compatible candidate on schema 20261208_02')
    require_no_migration_container()
    require_revision(expected)
    run('python3', '-m', 'scripts.prepare_production_env', 'check')
    compose('config', '--quiet')
    if image_id(target['retained_tag']) != target['image']:
        raise RuntimeError('Recorded candidate image changed')
    compose('stop', *SERVICES)
    require_revision(expected)
    if pending.get('kind') == 'migration':
        source = target['source']
        if not pending.get('validated'):
            verify_migration(folder, pending)
            pending['validated'] = True
            atomic_json(journal, pending)
        else:
            release = schema_root(folder, {'revision': expected, 'schema_source': source})
            candidate_command(release, target['retained_tag'], '-m', 'alembic', 'check')
            verify_runtime_permissions()
    else:
        source = pending.get('schema_source')
        schema_root(folder, {'revision': expected, 'schema_source': source})
        release = schema_root(folder, {'revision': expected, 'schema_source': target['source']})
        candidate_command(release, target['retained_tag'], '-m', 'alembic', 'check')
        verify_runtime_permissions()
    backup(expected)
    switch_record(target, expected)
    save_state(folder, target, pending['old'], expected, source)
    journal.unlink()
    print('Pending candidate resumed:', target['version'], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    d = sub.add_parser('deploy')
    d.add_argument('archive', type=Path)
    d.add_argument('checksum')
    d.add_argument('--migrate-from')
    d.add_argument('--migrate-to')
    d.add_argument('--compatible-expansion', action='store_true')
    sub.add_parser('rollback')
    sub.add_parser('resume')
    sub.add_parser('status')
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Run with sudo on the Phoenix VPS')
    os.umask(0o077)
    # Reject alternate Docker daemon or Compose project settings.
    for key in list(os.environ):
        if key.startswith(('COMPOSE_', 'DOCKER_')):
            os.environ.pop(key)
    folder = ROOT/'releases'
    with locked(folder):
        if args.action == 'deploy':
            if any((args.migrate_from, args.migrate_to, args.compatible_expansion)) and not all((args.migrate_from, args.migrate_to, args.compatible_expansion)):
                parser.error('Provide both exact revisions and --compatible-expansion')
            migration = (args.migrate_from, args.migrate_to) if args.migrate_from else None
            deploy(folder, args.archive, args.checksum, migration)
        elif args.action == 'rollback':
            rollback(folder)
        elif args.action == 'resume':
            resume_pending(folder)
        else:
            print('Revision:', revision())
            print('Pending recovery:', (folder/'pending.json').exists())
            state = read_state(folder)
            print(json.dumps(state, indent=2) if state else 'No managed release yet; initial baseline: v1.0.0')
            print('Active image tag:', image_id(LIVE))
            compose('ps', '-a')


if __name__ == '__main__':
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        # Do not dump container env or settings. Only our own diagnostics and exception type.
        print('Release operation failed:', str(exc) if isinstance(exc, (ValueError, RuntimeError)) else type(exc).__name__)
        raise SystemExit(1) from None
