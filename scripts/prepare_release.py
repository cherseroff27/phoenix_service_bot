"""Build a release from an exact, clean Git tag after local tests."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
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


def git(*args: str) -> str:
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True).strip()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def local_test_guard() -> None:
    # Existing integration tests use get_settings() and a separate local DB.
    from app.config import get_settings
    settings = get_settings()
    if (settings.app_env != 'development' or settings.postgres_host not in {'localhost', '127.0.0.1', '::1'}
            or settings.postgres_port != 5433 or settings.postgres_db != 'phoenix_service_db'
            or settings.test_postgres_db != 'phoenix_service_test_db'):
        raise RuntimeError('Expected development and local PostgreSQL on port 5433; refusing tests')


def verify_archived_frontend(files: dict) -> None:
    """Check the actual Git archive, not just the working directory."""
    from app.web.frontend_assets import EXPECTED, verified_assets
    required = EXPECTED | {'manifest.json'}
    included = {name[len(VENDOR_PREFIX):] for name in files if name.startswith(VENDOR_PREFIX)}
    if included != required:
        raise RuntimeError('Frontend bundle missing or contains unexpected files; commit all verified vendor assets')
    with tempfile.TemporaryDirectory(prefix='phoenix-release-assets-') as tmp:
        root = Path(tmp) / 'vendor'
        for name in sorted(required):
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(files[VENDOR_PREFIX + name])
        if not verified_assets(root):
            raise RuntimeError('Frontend bundle in Git archive failed integrity verification')


def prepare(version: str) -> Path:
    if not VERSION.fullmatch(version):
        raise ValueError('Use version vX.Y.Z')
    if git('status', '--porcelain', '--untracked-files=all'):
        raise RuntimeError('Commit all changes first; working tree must be clean')
    commit = git('rev-parse', '--verify', f'refs/tags/{version}^{{commit}}')
    if commit != git('rev-parse', 'HEAD'):
        raise RuntimeError('HEAD must match the release tag so tests cover this version')
    # Stable releases must be reachable from main, not an experimental branch alone.
    subprocess.run(['git', 'merge-base', '--is-ancestor', commit, 'main'], cwd=ROOT, check=True)
    local_test_guard()
    subprocess.run([sys.executable, '-m', 'scripts.install_frontend_assets', '--check'], cwd=ROOT, check=True)
    subprocess.run([sys.executable, '-m', 'pytest', '-q'], cwd=ROOT, check=True)
    if git('status', '--porcelain', '--untracked-files=all') or git('rev-parse', 'HEAD') != commit:
        raise RuntimeError('Sources changed during tests')
    raw = subprocess.check_output(['git', 'archive', '--format=zip', commit], cwd=ROOT)
    files = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            if not allowed(entry.filename):
                if PurePosixPath(entry.filename).parts[0] in DIRS:
                    raise RuntimeError(f'Unapproved tracked runtime file: {entry.filename}')
                continue
            if (entry.external_attr >> 16) & 0o170000 not in (0, 0o100000):
                raise RuntimeError('Non-regular file in Git archive')
            files[entry.filename] = archive.read(entry)
    if not REQUIRED <= files.keys():
        raise RuntimeError('Required deployment files missing: ' + ', '.join(sorted(REQUIRED - files.keys())))
    verify_archived_frontend(files)
    manifest = {'version': version, 'commit': commit, 'files': {p: digest(data) for p, data in sorted(files.items())}}
    out = ROOT / 'releases' / f'phoenix-{version}-{commit[:12]}.zip'
    out.parent.mkdir(exist_ok=True)
    tmp = out.with_suffix('.tmp')
    try:
        with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name, data in sorted(files.items()):
                archive.writestr(name, data)
            archive.writestr('release-manifest.json', json.dumps(manifest, indent=2, sort_keys=True))
        with zipfile.ZipFile(tmp) as archive:
            if archive.testzip() is not None:
                raise RuntimeError('Invalid release archive')
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)
    print(f'Release: {out.name}\nCommit: {commit}\nSHA256: {digest(out.read_bytes())}', flush=True)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', required=True)
    args = parser.parse_args()
    prepare(args.version)


if __name__ == '__main__':
    main()
