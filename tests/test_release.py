"""Pure release tests: no DB, Docker or network required."""
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile

import pytest
from scripts import prepare_release as pack
from deploy import update_production as update


def digest(data):
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize('name', ['.env', '.env.production', 'app/.env', 'app/../x.py', 'app//x.py',
                                  '../app/x.py', '/app/x.py', 'app\\x.py', 'app/data/x.json',
                                  'scripts/secrets/token.py', 'scripts/secret.key', 'backups/a.dump',
                                  'app/__pycache__/x.pyc', 'app/x.zip', 'tests/test_release.py'])
def test_unsafe_files(name):
    assert not pack.allowed(name)
    assert not update.allowed(name)


@pytest.mark.parametrize('name', ['app/bot/main.py', 'app/web/static/logo.png', 'deploy/Caddyfile',
                                  'migrations/README', 'compose.production.yml', '.env.production.example',
                                  'deploy/update_production.py'])
def test_safe_files(name):
    assert pack.allowed(name) and update.allowed(name)


def create_archive(tmp, extra=None, bad_manifest=False):
    archive = tmp/'source.zip'
    files = {name: b'content' for name in update.REQUIRED}
    files.update(extra or {})
    manifest = {'version': 'v1.0.1', 'commit': 'a'*40, 'files': {n:digest(b) for n,b in files.items()}}
    if bad_manifest:
        manifest['files']['compose.production.yml'] = '0'*64
    with zipfile.ZipFile(archive, 'w') as z:
        for n,b in files.items():
            z.writestr(n,b)
        z.writestr('release-manifest.json', json.dumps(manifest))
    return archive, digest(archive.read_bytes())


def test_archive_roundtrip(tmp_path):
    archive, checksum = create_archive(tmp_path)
    dest = tmp_path/'stage'
    dest.mkdir()
    result = update.unpack(archive, checksum, dest)
    assert result['version'] == 'v1.0.1'
    assert (dest/'compose.production.yml').read_bytes() == b'content'
    assert not (dest/'.env.production').exists()


@pytest.mark.parametrize('name', ['../evil.py', 'app/../evil.py', '.env.production', 'app/.env'])
def test_archive_rejects_bad_paths(tmp_path, name):
    archive, checksum = create_archive(tmp_path, {name:b'bad'})
    dest = tmp_path/'stage'
    dest.mkdir()
    with pytest.raises(ValueError, match='Unsafe'):
        update.unpack(archive, checksum, dest)
    assert list(dest.iterdir()) == []


def test_archive_rejects_bad_hash(tmp_path):
    archive, checksum = create_archive(tmp_path, bad_manifest=True)
    with pytest.raises(ValueError, match='SHA256'):
        update.unpack(archive, '0'*64, tmp_path/'stage')
    with pytest.raises(ValueError, match='File checksum'):
        update.unpack(archive, checksum, tmp_path/'stage')


def frozen_pair(tmp):
    roots = [tmp/'server', tmp/'candidate']
    for i, root in enumerate(roots):
        for name in update.FROZEN | {'alembic.ini', 'migrations/versions/rev.py', 'migrations/env.py'}:
            p = root/name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'content\r\n' if i == 0 else b'content\n')
    return roots


def test_frozen_configuration_and_migrations(tmp_path):
    root, stage = frozen_pair(tmp_path)
    update.check_frozen(stage, root)
    (stage/'migrations/versions/new.py').write_text('new migration')
    with pytest.raises(RuntimeError, match='Migration change blocked'):
        update.check_frozen(stage, root)
    (stage/'migrations/versions/new.py').unlink()
    (stage/'compose.production.yml').write_text('different')
    with pytest.raises(RuntimeError, match='Infrastructure change'):
        update.check_frozen(stage, root)


def test_successful_switch(tmp_path, monkeypatch):
    old = {'version': 'v1.0.0', 'image': 'old'}
    target = {'version': 'v1.0.1', 'image': 'new'}
    calls = []
    def switch(image, expected):
        assert expected == update.REVISION
        assert (tmp_path/'pending.json').exists()
        calls.append(image)
    monkeypatch.setattr(update, 'switch', switch)
    # Windows cannot fsync a directory; test the state machine with a portable writer.
    monkeypatch.setattr(update, 'atomic_json', lambda p,v: p.write_text(json.dumps(v)))
    update.transition(tmp_path, old, target, None)
    assert calls == ['new']
    assert update.read_state(tmp_path)['current'] == target
    assert update.read_state(tmp_path)['previous'] == old
    assert not (tmp_path/'pending.json').exists()


def test_failed_switch_recovers(tmp_path, monkeypatch):
    old = {'version': 'v1.0.0', 'image': 'old'}
    target = {'version': 'v1.0.1', 'image': 'new'}
    calls = []
    def switch(image, expected):
        assert expected == update.REVISION
        calls.append(image)
        if image == 'new':
            raise RuntimeError('startup failed')
    monkeypatch.setattr(update, 'switch', switch)
    monkeypatch.setattr(update, 'atomic_json', lambda p,v: p.write_text(json.dumps(v)))
    with pytest.raises(RuntimeError, match='startup failed'):
        update.transition(tmp_path, old, target, None)
    assert calls == ['new', 'old']
    assert update.read_state(tmp_path)['current'] == old
    assert not (tmp_path/'pending.json').exists()


def test_recovery_failure_keeps_journal(tmp_path, monkeypatch):
    old = {'version': 'v1.0.0', 'image': 'old'}
    target = {'version': 'v1.0.1', 'image': 'new'}
    def fail(image, expected):
        assert expected == update.REVISION
        raise RuntimeError('startup failed')
    monkeypatch.setattr(update, 'switch', fail)
    monkeypatch.setattr(update, 'atomic_json', lambda p,v: p.write_text(json.dumps(v)))
    with pytest.raises(RuntimeError):
        update.transition(tmp_path, old, target, None)
    assert json.loads((tmp_path/'pending.json').read_text())['old'] == old


def test_switch_never_changes_db_or_proxy(monkeypatch):
    calls = []
    monkeypatch.setattr(update, 'require_revision', lambda expected: calls.append(('revision',)))
    monkeypatch.setattr(update, 'image_id', lambda i: 'sha256:'+ 'a'*64)
    monkeypatch.setattr(update, 'compose', lambda *args, **kw: calls.append(args))
    monkeypatch.setattr(update, 'run', lambda *args, **kw: calls.append(args))
    monkeypatch.setattr(update, 'ready', lambda i: calls.append(('ready',)))
    update.switch('candidate')
    assert calls[1] == ('stop', 'bot', 'web', 'worker')
    assert calls[2] == ('docker', 'image', 'tag', 'candidate', update.LIVE)
    assert calls[3][-3:] == update.SERVICES
    assert '--no-deps' in calls[3] and '--no-build' in calls[3]
    assert not any('postgres' in call or 'caddy' in call or 'down' in call for call in calls)


def test_schema_revision_guard(monkeypatch):
    monkeypatch.setattr(update, 'revision', lambda: 'other')
    with pytest.raises(RuntimeError, match='Unexpected DB revision'):
        update.require_revision()


def test_backup_failure_prevents_switch(tmp_path, monkeypatch):
    root, stage = frozen_pair(tmp_path)
    folder = tmp_path/'releases'
    folder.mkdir()
    calls = []
    monkeypatch.setattr(update, 'ROOT', root)
    monkeypatch.setattr(update, 'preflight', lambda expected: 'old')
    def unpack(archive, checksum, dest):
        import shutil
        shutil.copytree(stage, dest, dirs_exist_ok=True)
        return {'version': 'v1.0.1', 'commit': 'a'*40}
    monkeypatch.setattr(update, 'unpack', unpack)
    monkeypatch.setattr(update, 'run', lambda *args, **kw: calls.append(args))
    monkeypatch.setattr(update, 'image_id', lambda image: 'new')
    monkeypatch.setattr(update, 'require_revision', lambda expected: None)
    monkeypatch.setattr(update, 'running_image', lambda: 'old')
    def fail(expected):
        assert expected == update.REVISION
        raise RuntimeError('backup failed')
    monkeypatch.setattr(update, 'backup', fail)
    monkeypatch.setattr(update, 'transition', lambda *args: pytest.fail('must not switch'))
    with pytest.raises(RuntimeError, match='backup failed'):
        update.deploy(folder, tmp_path/'unused.zip', 'checksum')
    assert not (folder/'pending.json').exists()
    assert not (folder/'state.json').exists()
    assert any('check' in call for call in calls)


def test_pending_recovery(tmp_path, monkeypatch):
    old = {'version': 'v1.0.0', 'image': 'old'}
    (tmp_path/'pending.json').write_text(json.dumps({'old': old, 'target': {'image': 'new'}, 'previous': None}))
    calls = []
    monkeypatch.setattr(update, 'require_revision', lambda expected: None)
    monkeypatch.setattr(update, 'switch', lambda image, expected: calls.append(image))
    monkeypatch.setattr(update, 'atomic_json', lambda p,v: p.write_text(json.dumps(v)))
    update.rollback(tmp_path)
    assert calls == ['old']
    assert not (tmp_path/'pending.json').exists()
    assert update.read_state(tmp_path)['current'] == old


def test_manual_rollback_does_not_require_broken_service_health(tmp_path, monkeypatch):
    old = {'version': 'v1.0.0', 'image': 'old'}
    new = {'version': 'v1.0.1', 'image': 'new'}
    (tmp_path/'state.json').write_text(json.dumps({'current':new, 'previous':old}))
    calls = []
    monkeypatch.setattr(update, 'require_revision', lambda expected: None)
    monkeypatch.setattr(update, 'run', lambda *args, **kw: None)
    monkeypatch.setattr(update, 'compose', lambda *args, **kw: None)
    monkeypatch.setattr(update, 'image_id', lambda image: 'new' if image == update.LIVE else image)
    monkeypatch.setattr(update, 'backup', lambda expected: calls.append('backup'))
    monkeypatch.setattr(update, 'preflight', lambda expected: pytest.fail('unhealthy app must not prevent rollback'))
    monkeypatch.setattr(update, 'transition', lambda folder, current, previous, saved, expected, source: calls.append((current,previous)))
    update.rollback(tmp_path)
    assert calls == ['backup', (new,old)]
