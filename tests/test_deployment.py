import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from scripts import backup_database as backups, prepare_production_env as env
from app.production import valid_domain, validate_production, web_app
from app.config import Settings
from fastapi.testclient import TestClient


def test_production_environment(tmp_path, monkeypatch):
    for key in (*env.SECRET_KEYS, 'BOT_TOKEN', 'WEB_DOMAIN'):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / '.env.production'
    env.generate(path)
    original = path.read_text()
    with pytest.raises(FileExistsError):
        env.generate(path)
    assert path.read_text() == original
    with pytest.raises(ValueError):
        env.check(path)
    path.write_text(original.replace('admin.example.com', 'admin.phoenix-services.ru').replace('replace_with_production_bot_token', '123456:' + 'X'*30))
    env.check(path)
    if os.name == 'posix':
        assert path.stat().st_mode & 0o077 == 0


def test_production_config_guard():
    settings = Settings(_env_file=None, app_env='production', postgres_host='postgres', postgres_port=5432,
                        postgres_db='phoenix_service_db', postgres_user='phoenix_app',
                        postgres_password='a'*64, web_secret_key='b'*64, bot_token='123456:'+'X'*30)
    assert valid_domain('admin.phoenix-services.ru')
    assert not valid_domain('https://admin.phoenix-services.ru')
    assert not valid_domain('admin.example.com')
    validate_production(settings, 'admin.phoenix-services.ru', 'web')
    with pytest.raises(ValueError):
        validate_production(settings, 'admin.phoenix-services.ru', 'initdb')
    with pytest.raises(ValueError):
        validate_production(settings.model_copy(update={'app_env':'development'}), 'admin.phoenix-services.ru', 'web')


def test_production_secure_cookie_and_host():
    # Login page requires a DB session: check middleware configuration without opening DB.
    app = web_app('x'*64, 'admin.phoenix-services.ru')
    session = next(m for m in app.user_middleware if m.cls.__name__ == 'SessionMiddleware')
    assert session.kwargs['https_only'] is True
    host = next(m for m in app.user_middleware if m.cls.__name__ == 'TrustedHostMiddleware')
    assert host.kwargs['allowed_hosts'] == ['admin.phoenix-services.ru']
    client = TestClient(app, base_url='https://wrong.example.org')
    assert client.get('/healthz').status_code == 400


def test_backup_binary_and_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(backups, 'ROOT', tmp_path)
    def fake_run(prod, command, *args, **kwargs):
        if 'pg_dump' in command:
            kwargs['stdout'].write(b'PGDMP\x00\xff\r\n')
        else:
            assert kwargs['stdin'].read() == b'PGDMP\x00\xff\r\n'
    monkeypatch.setattr(backups, 'run', fake_run)
    archive = backups.create_backup(False)
    assert archive.read_bytes() == b'PGDMP\x00\xff\r\n'
    assert not list(tmp_path.rglob('*.part'))
    def failed(*args, **kwargs):
        raise RuntimeError('dump failed')
    monkeypatch.setattr(backups, 'run', failed)
    with pytest.raises(RuntimeError):
        backups.create_backup(False)
    assert list(tmp_path.rglob('*.dump')) == [archive]
    assert not list(tmp_path.rglob('*.part'))


def test_restore_only_scratch_database(tmp_path, monkeypatch):
    archive = tmp_path / 'test.dump'
    archive.write_bytes(b'PGDMP')
    calls = []
    def fake_run(prod, command, *args, **kwargs):
        calls.append((command, args))
        if 'pg_restore' in command:
            raise RuntimeError('damaged archive')
    monkeypatch.setattr(backups, 'run', fake_run)
    with pytest.raises(RuntimeError):
        backups.restore_check(False, archive)
    assert 'createdb' in calls[0][0]
    assert 'dropdb' in calls[-1][0]
    names = {args[0] for _, args in calls}
    assert len(names) == 1 and next(iter(names)).startswith('phoenix_restore_')
    assert all(name not in ('phoenix_service_db','phoenix_service_test_db') for name in names)
    calls.clear()
    def create_failed(prod, command, *args, **kwargs):
        calls.append(command)
        raise RuntimeError('create failed')
    monkeypatch.setattr(backups, 'run', create_failed)
    with pytest.raises(RuntimeError):
        backups.restore_check(False, archive)
    assert len(calls) == 1 and 'createdb' in calls[0]


def test_backup_compose_isolation():
    assert backups.compose(False) == ['docker','compose','-f','docker-compose.yml']
    assert '.env.production' in backups.compose(True)
    assert 'compose.production.yml' in backups.compose(True)
