"""Conservative Phoenix production updater, schema-preserving releases only.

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
# These files are used by the already running stack outside the release image.
FROZEN = {'compose.production.yml', 'deploy/Caddyfile', 'deploy/setup_roles.sql',
          'deploy/phoenix-backup.service', 'deploy/phoenix-backup.timer', 'deploy/start_production.sh',
          'scripts/backup_database.py', 'scripts/prepare_production_env.py', '.env.production.example'}


def allowed(name: str) -> bool:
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


def check_frozen(stage: Path, root: Path) -> None:
    for name in sorted(FROZEN):
        if normalized(stage/name) != normalized(root/name):
            raise RuntimeError(f'Infrastructure change requires separate review: {name}')
    def revisions(base):
        return {p.relative_to(base).as_posix(): normalized(p) for p in (base/'migrations').rglob('*')
                if p.is_file() and '__pycache__' not in p.parts and p.suffix in {'.py', '.mako'}}
    if revisions(stage) != revisions(root) or normalized(stage/'alembic.ini') != normalized(root/'alembic.ini'):
        raise RuntimeError('Migration change blocked: this updater only supports unchanged schema')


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


def require_revision():
    if revision() != REVISION:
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


def switch(image):
    require_revision()
    image_id(image)
    compose('stop', *SERVICES)
    run('docker', 'image', 'tag', image, LIVE)
    compose('up', '-d', '--no-build', '--pull', 'never', '--no-deps', '--force-recreate',
            '--wait', '--wait-timeout', '90', *SERVICES)
    ready(image_id(image))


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


def preflight():
    run('python3', '-m', 'scripts.prepare_production_env', 'check')
    compose('config', '--quiet')
    require_revision()
    health()
    return running_image()


def backup():
    # Known existing script verifies the dump in a scratch DB; no restore into live DB.
    run('python3', '-m', 'scripts.backup_database', '--production', 'create', '--verify')


def protect(image, label):
    tag = 'phoenix-service:retained-'+label+'-'+uuid.uuid4().hex[:12]
    run('docker', 'image', 'tag', image, tag)
    return tag


def transition(folder, old, target, previous):
    """Record recovery before touching live containers; never overwrite DB."""
    journal = folder/'pending.json'
    atomic_json(journal, {'old': old, 'target': target, 'previous': previous, 'revision': REVISION})
    try:
        switch(target['image'])
        atomic_json(folder/'state.json', {'current': target, 'previous': old, 'revision': REVISION})
    except (Exception, KeyboardInterrupt):
        print('Switch failed; attempting same-schema recovery.', flush=True)
        try:
            switch(old['image'])
            atomic_json(folder/'state.json', {'current': old, 'previous': previous, 'revision': REVISION})
        except (Exception, KeyboardInterrupt):
            print('RECOVERY NOT CONFIRMED. Run --rollback; pending journal retained.', flush=True)
            raise
        journal.unlink()
        print('Previous image restored. Update FAILED.', flush=True)
        raise
    journal.unlink()
    print('Active version:', target['version'], flush=True)


def deploy(folder, archive, checksum):
    if (folder/'pending.json').exists():
        raise RuntimeError('Interrupted update: run rollback before deploying')
    current = preflight()
    state = read_state(folder)
    if state and state['current']['image'] != current:
        raise RuntimeError('Recorded version differs from running containers')
    old = state['current'] if state else {'version': 'v1.0.0', 'image': current}
    staging = Path(tempfile.mkdtemp(prefix='stage-', dir=folder))
    try:
        manifest = unpack(archive, checksum, staging)
        if manifest['version'] == old['version']:
            raise RuntimeError('This version is already active; use a new version')
        check_frozen(staging, ROOT)
        release = folder/(manifest['version']+'-'+manifest['commit'][:12]+'-'+uuid.uuid4().hex[:8])
        staging.rename(release)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    candidate = 'phoenix-service:release-'+release.name
    run('docker', 'build', '-t', candidate, '-f', release/'Dockerfile.production', release)
    expected = image_id(candidate)
    # Candidate must be schema-compatible; use owner environment from initdb,
    # but override its command so it cannot migrate or seed the live database.
    override = release/'check-image.yml'
    override.write_text('services:\n  initdb:\n    image: '+candidate+'\n', encoding='utf-8')
    run('docker', 'compose', '-p', 'phoenix_service_production', '--env-file', '.env.production',
        '-f', 'compose.production.yml', '-f', override, 'run', '--rm', '--no-deps', '-T', '--pull', 'never',
        '--entrypoint', 'python', 'initdb', '-m', 'alembic', 'check')
    require_revision()
    if running_image() != current:
        raise RuntimeError('Live image changed during build')
    backup()
    old = {**old, 'retained_tag': protect(current, 'previous')}
    target = {'version': manifest['version'], 'commit': manifest['commit'], 'image': expected, 'retained_tag': candidate, 'source': release.name}
    transition(folder, old, target, state.get('previous') if state else None)


def rollback(folder):
    require_revision()
    journal = folder/'pending.json'
    if journal.exists():
        pending = json.loads(journal.read_text())
        # No migration was permitted; recover the known old image even if the new one is half-started.
        switch(pending['old']['image'])
        atomic_json(folder/'state.json', {'current': pending['old'], 'previous': pending['previous'], 'revision': REVISION})
        journal.unlink()
        print('Interrupted update recovered:', pending['old']['version'])
        return
    state = read_state(folder)
    if not state or not state.get('previous'):
        raise RuntimeError('No previous release recorded')
    # A rollback must also work if the current bot/web/worker is unhealthy.
    run('python3', '-m', 'scripts.prepare_production_env', 'check')
    compose('config', '--quiet')
    if image_id(LIVE) != state['current']['image']:
        raise RuntimeError('Recorded version differs from active image tag')
    image_id(state['previous']['image'])
    backup()
    transition(folder, state['current'], state['previous'], state['previous'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    d = sub.add_parser('deploy')
    d.add_argument('archive', type=Path)
    d.add_argument('checksum')
    sub.add_parser('rollback')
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
            deploy(folder, args.archive, args.checksum)
        elif args.action == 'rollback':
            rollback(folder)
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
