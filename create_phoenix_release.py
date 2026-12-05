from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path.cwd()
ARCHIVE = ROOT / 'phoenix_service_release.zip'
TEMP = ROOT / 'phoenix_service_release.zip.tmp'
DIRECTORIES = ('app', 'scripts', 'migrations', 'deploy')
EXTENSIONS = {'.py', '.html', '.css', '.js', '.sql', '.mako', '.json', '.toml', '.yaml', '.yml', '.ini', '.sh', '.service', '.timer'}
REQUIRED = ('pyproject.toml', 'alembic.ini', 'constraints.production.txt', 'Dockerfile.production', 'compose.production.yml', '.env.production.example', '.dockerignore', '.gitignore', 'deploy/Caddyfile')
EXCLUDED = {'__pycache__', 'logs', 'backups', 'secrets', 'uploads', 'data', 'cache', 'credentials'}


def main():
    files = set()
    for name in REQUIRED:
        path = ROOT / name
        if not path.is_file() or path.is_symlink():
            raise SystemExit(f'Required file missing or symlink: {path}')
        files.add(path)
    for directory in DIRECTORIES:
        base = ROOT / directory
        if not base.is_dir() or base.is_symlink():
            raise SystemExit(f'Required directory missing or symlink: {base}')
        for path in base.rglob('*'):
            relative = path.relative_to(ROOT)
            if any(part.startswith('.') or part.lower() in EXCLUDED for part in relative.parts):
                continue
            if path.is_symlink() or any(parent.is_symlink() for parent in path.parents if parent != ROOT):
                continue
            if path.is_file() and path.suffix.lower() in EXTENSIONS:
                files.add(path)
    try:
        with ZipFile(TEMP, 'w', ZIP_DEFLATED) as z:
            for path in sorted(files):
                z.write(path, path.relative_to(ROOT).as_posix())
        with ZipFile(TEMP) as z:
            if z.testzip() is not None:
                raise RuntimeError('Archive integrity error')
            assert set(z.namelist()) == {p.relative_to(ROOT).as_posix() for p in files}
        TEMP.replace(ARCHIVE)
    finally:
        TEMP.unlink(missing_ok=True)
    print(f'Archive: {ARCHIVE}')
    print(f'Files: {len(files)}')
    print(f'Size: {ARCHIVE.stat().st_size / 1024:.2f} KB')
    print('Integrity: OK')
    print('Review source files and example config for embedded secrets before upload.')


if __name__ == '__main__':
    main()
