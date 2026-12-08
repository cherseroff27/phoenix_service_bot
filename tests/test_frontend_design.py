import base64
import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest
from app.web import frontend_assets as assets
from scripts import install_frontend_assets as installer
from test_dispatch_web import web, sign_in  # noqa: F401


def mock_registry(*, corrupt=False, link=False, wrong_version=False):
    payloads = {}
    for name, (version, members) in assets.PACKAGES.items():
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode='w:gz') as archive:
            for member in members:
                data = member.encode()
                info = tarfile.TarInfo('package/' + member)
                info.size = len(data)
                if link:
                    info.type = tarfile.SYMTYPE
                    info.linkname = '/etc/passwd'
                archive.addfile(info, io.BytesIO(data))
        blob = stream.getvalue()
        url = f'{installer.REGISTRY}{name}/-/{name}-{version}.tgz'
        sha = base64.b64encode(hashlib.sha512(blob).digest()).decode()
        payloads[url] = blob + (b'bad' if corrupt else b'')
        payloads[f'{installer.REGISTRY}{name}/{version}'] = json.dumps({'name': name,
            'version': 'wrong' if wrong_version else version,
            'dist': {'tarball': url, 'integrity': 'sha512-' + sha}}).encode()
    return payloads.__getitem__


def test_local_assets_install_and_verify(tmp_path):
    root = tmp_path / 'vendor'
    assert not assets.verified_assets(root)
    installer.install(root, mock_registry())
    assert assets.verified_assets(root)
    assert set(str(p.relative_to(root)).replace('\\','/') for p in root.rglob('*') if p.is_file()) == assets.EXPECTED | {'manifest.json'}
    installer.install(root, lambda _: pytest.fail('Already installed must not fetch'))
    (root / 'Sortable.min.js').write_text('modified')
    assert not assets.verified_assets(root)
    with pytest.raises(RuntimeError, match='Refusing'):
        installer.install(root, mock_registry())


@pytest.mark.parametrize('kwargs', [{'corrupt':True}, {'link':True}, {'wrong_version':True}])
def test_invalid_archive_leaves_no_vendor(tmp_path, kwargs):
    root = tmp_path / 'vendor'
    with pytest.raises(ValueError):
        installer.install(root, mock_registry(**kwargs))
    assert not root.exists()
    assert list(tmp_path.iterdir()) == []


def test_manifest_version_and_missing_file(tmp_path):
    root = tmp_path / 'vendor'
    installer.install(root, mock_registry())
    manifest = root / 'manifest.json'
    initial = manifest.read_text()
    changed = json.loads(initial); changed['versions']['sortablejs'] = 'other'
    manifest.write_text(json.dumps(changed)); assert not assets.verified_assets(root)
    manifest.write_text(initial); (root / 'icons/flame.svg').unlink()
    assert not assets.verified_assets(root)


def test_lab_auth_and_shell_isolation(web, monkeypatch):
    client, employee, _ = web
    monkeypatch.setattr(assets, 'verified_assets', lambda: False)
    assert client.get('/design-system').status_code == 303
    sign_in(client)
    assert client.get('/design-system').status_code == 403
    employee.role = 'admin'
    page = client.get('/design-system')
    assert page.status_code == 200
    assert 'Библиотеки ещё не установлены' in page.text
    assert 'premium/vendor/' not in page.text
    assert 'premium/components.js' in page.text
    assert "style-src 'self'" in page.headers['content-security-policy']
    assert 'unsafe-inline' not in page.headers['content-security-policy']
    assert client.post('/design-system').status_code == 405
    assert 'premium/shell.css' in client.get('/requests').text
    assert 'premium/lab.js' not in client.get('/requests').text
    assert 'premium/vendor/Sortable.min.js' not in client.get('/requests').text
    employee.is_active = False
    assert client.get('/design-system').status_code == 303


def test_verified_lab_links_only_local_assets(web, monkeypatch):
    client, employee, _ = web
    employee.role = 'admin'; sign_in(client)
    monkeypatch.setattr(assets, 'verified_assets', lambda: True)
    page = client.get('/design-system')
    assert page.status_code == 200
    assert 'Локальные библиотеки проверены' in page.text
    assert 'premium/vendor/Sortable.min.js' in page.text
    assert 'premium/vendor/bootstrap-grid.min.css' in page.text
    assert 'premium/vendor/icons/circle-help.svg' in page.text
    assert 'cdn.' not in page.text
    for filename in ['tokens.css','components.css','components.js','lab.js']:
        assert client.get('/static/premium/' + filename).status_code == 200
