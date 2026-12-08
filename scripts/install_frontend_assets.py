"""Developer-only installation. No npm, lifecycle scripts, or CDN at runtime."""
import argparse
import base64
import hashlib
import io
import json
import tarfile
import tempfile
from pathlib import Path
from urllib.request import urlopen

from app.web.frontend_assets import PACKAGES, VERSIONS, VENDOR, verified_assets

REGISTRY = 'https://registry.npmjs.org/'
LIMIT = 32 * 1024 * 1024


def fetch(url):
    with urlopen(url, timeout=45) as response:
        if not response.geturl().startswith(REGISTRY):
            raise ValueError('Unexpected registry redirect')
        data = response.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError('Package exceeds download limit')
    return data


def package_files(name, version, members, fetcher=fetch):
    meta = json.loads(fetcher(f'{REGISTRY}{name}/{version}'))
    if meta['name'] != name or meta['version'] != version:
        raise ValueError('Unexpected package identity')
    url = f'{REGISTRY}{name}/-/{name}-{version}.tgz'
    if meta['dist']['tarball'] != url:
        raise ValueError('Unexpected tarball location')
    data = fetcher(url)
    integrity = 'sha512-' + base64.b64encode(hashlib.sha512(data).digest()).decode('ascii')
    if integrity not in meta['dist']['integrity'].split():
        raise ValueError('Registry SHA-512 mismatch')
    result = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tar:
        for source, dest in members.items():
            member = tar.getmember('package/' + source)
            if not member.isfile() or not 0 < member.size <= 1024 * 1024:
                raise ValueError(f'Invalid member: {source}')
            result[dest] = tar.extractfile(member).read()
    return result, integrity


def install(root=VENDOR, fetcher=fetch):
    if verified_assets(root):
        print('Frontend assets already verified.')
        return
    if root.exists() or root.is_symlink():
        raise RuntimeError(f'Refusing to overwrite unverified directory: {root}')
    root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='phoenix-frontend-', dir=root.parent) as tmp:
        stage = Path(tmp) / 'vendor'
        stage.mkdir()
        hashes, integrity = {}, {}
        for name, (version, members) in PACKAGES.items():
            files, integrity[name] = package_files(name, version, members, fetcher)
            for relative, data in files.items():
                path = stage / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                hashes[relative] = hashlib.sha256(data).hexdigest()
        (stage / 'manifest.json').write_text(json.dumps({'versions': VERSIONS,
            'registry_integrity': integrity, 'sha256': hashes}, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        if not verified_assets(stage):
            raise RuntimeError('Staged assets failed verification')
        if root.exists() or root.is_symlink():
            raise RuntimeError('Vendor directory appeared during installation')
        stage.rename(root)
    print('Frontend assets installed and verified:', ', '.join(f'{k}@{v}' for k,v in VERSIONS.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if args.check:
        if not verified_assets():
            raise SystemExit('Frontend assets missing or altered; install/verify before release.')
        print('Frontend assets verified.')
    else:
        install()


if __name__ == '__main__':
    main()
