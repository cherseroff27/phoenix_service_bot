"""Local-only migration rehearsal safeguards, without contacting any database."""
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from scripts import rehearse_migration as r


@pytest.mark.parametrize('override', [
    {'app_env':'production'}, {'postgres_host':'postgres'},
    {'postgres_port':5432}, {'postgres_db':'other'}, {'test_postgres_db':'other_test_db'},
])
def test_guard_refuses_nonlocal_settings(override):
    values = dict(app_env='development', postgres_host='127.0.0.1', postgres_port=5433,
                  postgres_db=r.MAIN, test_postgres_db=r.TEST)
    values.update(override)
    with pytest.raises(RuntimeError, match='refused'):
        r.validate_settings(SimpleNamespace(**values))


def test_local_settings_allowed():
    r.validate_settings(SimpleNamespace(app_env='development', postgres_host='localhost', postgres_port=5433,
                                       postgres_db=r.MAIN, test_postgres_db=r.TEST))


@pytest.mark.parametrize('name', [r.MAIN, r.TEST, 'postgres', 'phoenix_rehearsal_bad', '../other'])
def test_scratch_guard(name):
    with pytest.raises(ValueError):
        r.safe_scratch(name)


def test_context_remote_refused(monkeypatch):
    for key in ('DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(r, 'run', lambda *a, **k: SimpleNamespace(stdout='ssh://remote'))
    with pytest.raises(RuntimeError, match='local Docker'):
        r.local_docker_guard()


def test_context_env_refused(monkeypatch):
    monkeypatch.setenv('DOCKER_HOST', 'tcp://remote:2376')
    monkeypatch.setattr(r, 'run', lambda *a, **k: pytest.fail('must not contact Docker'))
    with pytest.raises(RuntimeError, match='alternate Docker'):
        r.local_docker_guard()


def test_migration_path_exact_and_forward(tmp_path):
    # Use temporary probe versions, not the current project head: this test must
    # continue passing after real revisions are added in future releases.
    cfg = tmp_path/'alembic.ini'
    cfg.write_text('[alembic]\nscript_location = %(here)s/migrations\n', encoding='utf-8')
    versions = tmp_path/'migrations'/'versions'
    versions.mkdir(parents=True)
    for rev,parent in [('base_1',None),('mid_2','base_1'),('head_3','mid_2')]:
        (versions/f'{rev}.py').write_text(f'revision={rev!r}\ndown_revision={parent!r}\nbranch_labels=None\ndepends_on=None\n', encoding='utf-8')
    assert r.migration_path(cfg, 'base_1', 'head_3') == ['mid_2','head_3']
    with pytest.raises(RuntimeError, match='single candidate head'):
        r.migration_path(cfg, 'head_3', 'base_1')
    with pytest.raises(ValueError):
        r.migration_path(cfg, 'head_3', 'head_3')


def test_alembic_forces_scratch_env(monkeypatch):
    monkeypatch.setenv('POSTGRES_DB',r.MAIN)
    monkeypatch.setenv('APP_ENV','production')
    name = 'phoenix_rehearsal_'+'a'*32
    run = Mock()
    monkeypatch.setattr(r,'run',run)
    r.alembic(Path('alembic.ini'),name,'upgrade','head_3')
    assert run.call_args.kwargs['env']['POSTGRES_DB'] == name
    assert run.call_args.kwargs['env']['APP_ENV'] == 'development'
    assert run.call_args.kwargs['env']['POSTGRES_HOST'] == '127.0.0.1'
    assert run.call_args.args[-2:] == ('upgrade','head_3')
    with pytest.raises(ValueError):
        r.alembic(Path('alembic.ini'),r.MAIN,'upgrade','head_3')
    assert run.call_count == 1


def test_clone_cleans_after_failed_restore(tmp_path, monkeypatch):
    calls=[]
    def db(command,*args,**kw):
        calls.append((command,args))
        if 'pg_dump' in command:
            kw['stdout'].write(b'PGDMP')
        if 'pg_restore -U' in command:
            raise subprocess.CalledProcessError(1,'pg_restore')
    monkeypatch.setattr(r,'db',db)
    with pytest.raises(subprocess.CalledProcessError):
        with r.clone(r.MAIN,tmp_path):
            pytest.fail('restore failed')
    assert 'pg_dump' in calls[0][0] and calls[0][1] == (r.MAIN,)
    created = next(args[0] for cmd,args in calls if 'createdb' in cmd)
    assert r.SCRATCH.fullmatch(created)
    assert 'dropdb' in calls[-1][0] and calls[-1][1] == (created,)


def test_clone_does_not_drop_when_creation_fails(tmp_path, monkeypatch):
    calls=[]
    def db(command,*args,**kw):
        calls.append(command)
        if 'pg_dump' in command:
            kw['stdout'].write(b'PGDMP')
        if 'createdb' in command:
            raise subprocess.CalledProcessError(1,'createdb')
    monkeypatch.setattr(r,'db',db)
    with pytest.raises(subprocess.CalledProcessError):
        with r.clone(r.TEST,tmp_path):
            pytest.fail('creation failed')
    assert not any('dropdb' in c for c in calls)


def test_fingerprint_quotes_identifiers_and_never_uses_source(monkeypatch):
    name = 'phoenix_rehearsal_'+'a'*32
    db = Mock(return_value='2:'+'f'*64)
    monkeypatch.setattr(r,'psql',db)
    assert r.fingerprint(name,[('weird"table','weird"column')]) == {'weird"table':'2:'+'f'*64}
    assert 'public."weird""table"' in db.call_args.args[1]
    assert '"weird""column"' in db.call_args.args[1]
    with pytest.raises(ValueError):
        r.fingerprint(r.MAIN,[('users','id')])
    assert db.call_count == 1


def test_preservation_rejects_missing_column(monkeypatch):
    monkeypatch.setattr(r,'table_columns',lambda db: [])
    with pytest.raises(RuntimeError,match='removed'):
        r.assert_preserved('phoenix_rehearsal_'+'a'*32,[['users','id']],{'users':'1:'+'a'*64})


def test_preservation_rejects_modified_rows(monkeypatch):
    columns=[['users','id']]
    monkeypatch.setattr(r,'table_columns',lambda db: columns)
    monkeypatch.setattr(r,'fingerprint',lambda db,cols: {'users':'1:'+'b'*64})
    with pytest.raises(RuntimeError,match='Existing rows changed: users'):
        r.assert_preserved('phoenix_rehearsal_'+'a'*32,columns,{'users':'1:'+'a'*64})


def test_probe_uses_temporary_migration_files(tmp_path, monkeypatch):
    root=tmp_path/'root'
    temp=tmp_path/'temp'
    root.mkdir(); temp.mkdir()
    (root/'alembic.ini').write_text('[alembic]\nscript_location = %(here)s/migrations\n')
    (root/'migrations'/'versions').mkdir(parents=True)
    (root/'migrations'/'versions'/'existing.py').write_text('revision="base"')
    monkeypatch.setattr(r,'ROOT',root)
    cfg=r.probe_config(temp,'base')
    assert cfg == temp/'alembic.ini'
    assert sorted(p.name for p in (root/'migrations'/'versions').iterdir()) == ['existing.py']
    assert r.EXPECTED_FAILURE in (temp/'migrations'/'versions'/'failure.py').read_text()
    compile((temp/'migrations'/'versions'/'probe.py').read_text(),'probe','exec')
    compile((temp/'migrations'/'versions'/'failure.py').read_text(),'failure','exec')
