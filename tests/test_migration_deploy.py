"""Migration release policy and recovery tests; do not contact Docker or production."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from deploy import update_production as u
from scripts import backup_database as b, deploy_release as client

BEFORE = '20261205_02'
AFTER = '20261207_01'
SOURCE = 'v1.2.0-aaaaaaaaaaaa-12345678'
OLD = {'version': 'v1.1.0', 'image': 'old', 'retained_tag': 'old-tag'}
TARGET = {'version': 'v1.2.0', 'image': 'new', 'retained_tag': 'candidate', 'source': SOURCE}
COLS = [['users', 'id']]
HASH = {'users': '1:'+ 'a'*64}


@pytest.mark.parametrize('args', [(None, BEFORE, AFTER, True), ('v1.2.0', BEFORE, AFTER, False),
                                   ('v1.2.0', BEFORE, BEFORE, True), ('v1.2.0', None, AFTER, True),
                                   ('v1.2.0', 'head', None, True), ('v1.2.0', 'a;b', AFTER, True)])
def test_explicit_migration_flag(args):
    with pytest.raises(ValueError):
        client.migration_request(*args)


def test_request_ordinary_and_migration():
    assert client.migration_request('v1.2.0', None, None, False) is None
    assert client.migration_request('v1.2.0', BEFORE, AFTER, True) == (BEFORE, AFTER)


def frozen_fixture(tmp_path):
    root, stage = tmp_path/'root', tmp_path/'stage'
    for base in (root, stage):
        for name in u.FROZEN | {'alembic.ini', 'migrations/env.py', 'migrations/versions/old.py'}:
            path = base/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('same')
    return root, stage


def test_one_new_revision_only(tmp_path):
    root, stage = frozen_fixture(tmp_path)
    with pytest.raises(RuntimeError, match='Exactly one'):
        u.check_frozen(stage, root, migration=True)
    (stage/'migrations/versions/new.py').write_text('new')
    u.check_frozen(stage, root, migration=True)
    with pytest.raises(RuntimeError, match='Migration change blocked'):
        u.check_frozen(stage, root)
    (stage/'migrations/versions/other.py').write_text('other')
    with pytest.raises(RuntimeError, match='Exactly one'):
        u.check_frozen(stage, root, migration=True)


@pytest.mark.parametrize('name', ['migrations/env.py', 'migrations/versions/old.py', 'alembic.ini', 'compose.production.yml'])
def test_old_history_and_infrastructure_immutable(tmp_path, name):
    root, stage = frozen_fixture(tmp_path)
    (stage/'migrations/versions/new.py').write_text('new')
    (stage/name).write_text('changed')
    with pytest.raises(RuntimeError):
        u.check_frozen(stage, root, migration=True)


def test_schema_reference_after_rollback(tmp_path):
    source = tmp_path/SOURCE
    source.mkdir()
    assert u.schema_root(tmp_path, {'current': OLD, 'revision': AFTER, 'schema_source': SOURCE}) == source
    for state in ({'revision': AFTER}, {'revision': AFTER, 'schema_source': '../escape'},
                  {'revision': AFTER, 'schema_source': 'v1.2.0-aaaaaaaaaaaa-12345679'}):
        with pytest.raises(RuntimeError):
            u.schema_root(tmp_path, state)


@pytest.fixture
def simulation(tmp_path, monkeypatch):
    events = []
    db = {'revision': BEFORE, 'fingerprint': HASH, 'upgrade': 'success', 'startup': 'success'}
    (tmp_path/SOURCE).mkdir()
    monkeypatch.setattr(u, 'atomic_json', lambda p,v: p.write_text(json.dumps(v)))
    monkeypatch.setattr(u, 'revision', lambda: db['revision'])
    monkeypatch.setattr(u, 'require_no_migration_container', lambda: None)
    monkeypatch.setattr(u, 'compose', lambda *args: events.append(('compose', args)))
    monkeypatch.setattr(u, 'backup', lambda r: events.append(('backup', r)))
    monkeypatch.setattr(u, 'live_columns', lambda: COLS)
    monkeypatch.setattr(u, 'live_fingerprint', lambda c: db['fingerprint'])
    monkeypatch.setattr(u, 'image_id', lambda tag: 'new')
    monkeypatch.setattr(u, 'verify_runtime_permissions', lambda: events.append(('permissions',)))
    def command(release, tag, *args):
        events.append(('candidate', tag, args))
        if 'upgrade' in args:
            pending = json.loads((tmp_path/'pending.json').read_text())
            assert pending['fingerprint'] == HASH and not pending['validated']
            if db['upgrade'] == 'transaction_error':
                raise RuntimeError('migration failed')
            db['revision'] = 'unexpected' if db['upgrade'] == 'unexpected' else AFTER
            if db['upgrade'] == 'data_loss':
                db['fingerprint'] = {'users':'0:'+'b'*64}
    def switch(image, expected):
        assert db['revision'] == expected
        if image == 'new':
            assert json.loads((tmp_path/'pending.json').read_text())['validated']
        events.append(('switch', image, expected))
        if image == 'new' and db['startup'] == 'failure':
            raise RuntimeError('startup failed')
    monkeypatch.setattr(u, 'candidate_command', command)
    monkeypatch.setattr(u, 'switch', switch)
    return events, db


def apply(folder):
    u.migration_transition(folder, OLD, TARGET, None, BEFORE, AFTER, None)


def test_migration_success_order(tmp_path, simulation):
    events, db = simulation
    apply(tmp_path)
    assert events == [('compose', ('stop', *u.SERVICES)), ('backup', BEFORE),
                      ('candidate','candidate',('-m','alembic','upgrade',AFTER)),
                      ('candidate','candidate',('-m','alembic','check')), ('permissions',),
                      ('switch','new',AFTER)]
    assert u.read_state(tmp_path) == {'current':TARGET,'previous':OLD,'revision':AFTER,'schema_source':SOURCE}
    assert not (tmp_path/'pending.json').exists()


def test_failed_backup_never_migrates(tmp_path, simulation, monkeypatch):
    events, db = simulation
    def fail(rev):
        raise RuntimeError('backup failed')
    monkeypatch.setattr(u, 'backup', fail)
    with pytest.raises(RuntimeError, match='backup failed'):
        apply(tmp_path)
    assert events == [('compose', ('stop', *u.SERVICES)), ('switch','old',BEFORE)]
    assert db['revision'] == BEFORE and not (tmp_path/'pending.json').exists()


def test_failed_migration_recovers_old_schema(tmp_path, simulation):
    events, db = simulation
    db['upgrade'] = 'transaction_error'
    with pytest.raises(RuntimeError, match='migration failed'):
        apply(tmp_path)
    assert ('candidate','old-tag',('-m','alembic','check')) in events
    assert events[-1] == ('switch','old',BEFORE)
    assert u.read_state(tmp_path)['revision'] == BEFORE
    assert not (tmp_path/'pending.json').exists()


def test_failed_startup_keeps_expanded_schema(tmp_path, simulation):
    events, db = simulation
    db['startup'] = 'failure'
    with pytest.raises(RuntimeError, match='startup failed'):
        apply(tmp_path)
    assert events[-2:] == [('switch','new',AFTER),('switch','old',AFTER)]
    assert u.read_state(tmp_path) == {'current':OLD,'previous':None,'revision':AFTER,'schema_source':SOURCE}
    assert not (tmp_path/'pending.json').exists()
    assert all('downgrade' not in str(event) for event in events)


@pytest.mark.parametrize('failure', ['unexpected','data_loss'])
def test_unsafe_migration_fails_closed(tmp_path, simulation, failure):
    events, db = simulation
    db['upgrade'] = failure
    with pytest.raises(RuntimeError):
        apply(tmp_path)
    assert not any(event[0]=='switch' for event in events)
    assert (tmp_path/'pending.json').exists()


def test_interrupted_validated_migration_preserves_new_writes(tmp_path, simulation):
    events, db = simulation
    db.update(revision=AFTER, fingerprint={'users':'2:'+'c'*64})
    pending = {'kind':'migration','old':OLD,'target':TARGET,'previous':None,'before':BEFORE,'after':AFTER,
               'validated':True,'fingerprint':HASH,'columns':COLS}
    (tmp_path/'pending.json').write_text(json.dumps(pending))
    u.rollback(tmp_path)
    assert events == [('switch','old',AFTER)]
    assert u.read_state(tmp_path)['revision'] == AFTER
    assert not (tmp_path/'pending.json').exists()


def test_running_migration_blocks_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(u, 'run', lambda *a, **kw:'123abc')
    with pytest.raises(RuntimeError, match='still running'):
        u.recover_migration(tmp_path, {})


def test_runtime_permissions_failure(monkeypatch):
    monkeypatch.setattr(u, 'live_sql', lambda sql:'f')
    with pytest.raises(RuntimeError, match='permissions'):
        u.verify_runtime_permissions()


def test_backup_accepts_exact_new_revision(tmp_path, monkeypatch, capsys):
    archive = tmp_path/'safe.dump'
    archive.write_bytes(b'PGDMP')
    calls=[]
    def run(prod, command, *args, **kwargs):
        calls.append((command,args))
        if 'SELECT version_num' in command:
            return SimpleNamespace(stdout=AFTER+'\n')
        if 'information_schema.tables' in str(args):
            return SimpleNamespace(stdout=('11' if 'table_name IN' in str(args) else '12')+'\n')
        return SimpleNamespace(stdout='1\n')
    monkeypatch.setattr(b,'run',run)
    b.restore_check(False, archive, AFTER)
    assert f'12 tables, revision {AFTER}' in capsys.readouterr().out
    with pytest.raises(RuntimeError, match='Unexpected restored'):
        b.restore_check(False, archive, BEFORE)
    assert 'dropdb' in calls[-1][0]


def test_backup_rejects_invalid_revision_before_restore(tmp_path, monkeypatch):
    monkeypatch.setattr(b,'run',lambda *a, **k: pytest.fail('must not run'))
    with pytest.raises(ValueError):
        b.restore_check(False,tmp_path/'safe.dump','bad;rev')


def test_same_schema_transition_after_migration(tmp_path, monkeypatch):
    events=[]
    monkeypatch.setattr(u, 'atomic_json', lambda p,v: p.write_text(json.dumps(v)))
    monkeypatch.setattr(u,'switch',lambda image, rev: events.append((image,rev)))
    u.transition(tmp_path,TARGET,OLD,None,AFTER,SOURCE)
    assert events == [('old',AFTER)]
    assert u.read_state(tmp_path)['schema_source'] == SOURCE
    assert u.read_state(tmp_path)['revision'] == AFTER


def test_candidate_graph_code_executes_on_actual_alembic(tmp_path, monkeypatch):
    import subprocess
    import sys
    # Synthetic graph must remain independent of future real project revisions.
    (tmp_path/'alembic.ini').write_text('[alembic]\nscript_location = %(here)s/migrations\n')
    versions = tmp_path/'migrations'/'versions'
    versions.mkdir(parents=True)
    for rev,parent in [('20261205_01',None),(BEFORE,'20261205_01'),(AFTER,BEFORE)]:
        (versions/f'{rev}.py').write_text(
            f'revision={rev!r}\ndown_revision={parent!r}\nbranch_labels=None\ndepends_on=None\n')
    monkeypatch.setattr(u,'candidate_command',lambda release, tag, *args: subprocess.run(
        [sys.executable,*args],cwd=tmp_path,check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE))
    u.validate_chain(tmp_path,'candidate',BEFORE,AFTER)
    with pytest.raises(subprocess.CalledProcessError):
        u.validate_chain(tmp_path,'candidate','20261205_01',AFTER)


def test_permission_failure_retains_pending_without_startup(tmp_path, simulation, monkeypatch):
    events, db = simulation
    def fail():
        raise RuntimeError('permissions invalid')
    monkeypatch.setattr(u,'verify_runtime_permissions',fail)
    with pytest.raises(RuntimeError,match='permissions invalid'):
        apply(tmp_path)
    assert db['revision']==AFTER
    assert not any(e[0]=='switch' for e in events)
    assert (tmp_path/'pending.json').exists()


def test_rollback_source_revision_with_changed_data_refused(tmp_path, simulation):
    events, db = simulation
    db['fingerprint'] = {'users':'0:'+'b'*64}
    pending = {'kind':'migration','old':OLD,'target':TARGET,'previous':None,'before':BEFORE,'after':AFTER,
               'validated':False,'fingerprint':HASH,'columns':COLS}
    (tmp_path/'pending.json').write_text(json.dumps(pending))
    with pytest.raises(RuntimeError, match='existing data changed'):
        u.rollback(tmp_path)
    assert not events
    assert (tmp_path/'pending.json').exists()


def test_deploy_refuses_incorrect_migration_source_before_preflight(tmp_path, monkeypatch):
    monkeypatch.setattr(u,'require_no_migration_container',lambda:None)
    monkeypatch.setattr(u,'preflight',lambda r:pytest.fail('must not contact live stack'))
    with pytest.raises(RuntimeError,match='does not match active schema'):
        u.deploy(tmp_path,tmp_path/'archive.zip','hash',('incorrect',AFTER))


def test_backup_command_passes_actual_revision_and_root(tmp_path, monkeypatch):
    helper = tmp_path/'backup_database.py'
    helper.touch()
    monkeypatch.setattr(u,'__file__',str(tmp_path/'update_production.py'))
    calls=[]
    monkeypatch.setattr(u,'run',lambda *args,**kwargs:calls.append(args))
    u.backup(AFTER)
    assert calls==[('python3',helper,'--production','--project-root',u.ROOT,'--expected-revision',AFTER,'create','--verify')]
