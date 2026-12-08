"""Release preparation and recovery regression tests; never contact the VPS."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from sqlalchemy import text
from deploy import update_production as update
from scripts import prepare_release as pack, install_frontend_assets as installer
from app.web import frontend_assets as assets
from test_frontend_design import mock_registry
from test_requests import example, make_request  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
BEFORE, MIDDLE, AFTER = update.V160_CHAIN
LEGACY = {'version': 'v1.5.0', 'commit': update.V150_COMMIT, 'image': 'legacy', 'retained_tag': 'legacy-tag'}
SOURCE = 'v1.6.0-aaaaaaaaaaaa-12345678'
TARGET = {'version': 'v1.6.0', 'commit': 'a'*40, 'image': 'candidate', 'retained_tag': 'candidate-tag', 'source': SOURCE}


def test_release_license_allowlist():
    assert len(pack.VENDOR_LICENSES) == 3
    for name in pack.VENDOR_LICENSES:
        assert pack.allowed(name) and update.allowed(name)
    for name in ['app/private.txt', pack.VENDOR_PREFIX+'credentials.txt', pack.VENDOR_PREFIX+'../bootstrap.LICENSE.txt']:
        assert not pack.allowed(name) and not update.allowed(name)


@pytest.fixture
def bundle(tmp_path):
    root = tmp_path/'vendor'
    installer.install(root, mock_registry())
    return {pack.VENDOR_PREFIX+p.relative_to(root).as_posix():p.read_bytes() for p in root.rglob('*') if p.is_file()}


def test_archived_frontend_checks_exact_files(bundle):
    pack.verify_archived_frontend(bundle)
    name = pack.VENDOR_PREFIX+'bootstrap.LICENSE.txt'
    missing = dict(bundle); missing.pop(name)
    with pytest.raises(RuntimeError, match='bundle missing'):
        pack.verify_archived_frontend(missing)
    with pytest.raises(RuntimeError, match='unexpected'):
        pack.verify_archived_frontend({**bundle, pack.VENDOR_PREFIX+'extra.js':b'bad'})
    with pytest.raises(RuntimeError, match='integrity'):
        pack.verify_archived_frontend({**bundle, name:b'changed'})


def test_gitattributes_preserve_vendor_bytes(tmp_path, bundle):
    # Git is used by release preparation; verify archive bytes across CRLF policy.
    subprocess.run(['git','init','-q',str(tmp_path/'repo')],check=True)
    repo = tmp_path/'repo'
    shutil.copyfile(ROOT/'.gitattributes', repo/'.gitattributes')
    for name,data in bundle.items():
        path = repo/name; path.parent.mkdir(parents=True,exist_ok=True); path.write_bytes(data)
    # Add a package file containing literal CRLF and verify its original bytes.
    file = pack.VENDOR_PREFIX+'bootstrap.LICENSE.txt'
    expected = b'license\r\nline\r\n'; (repo/file).write_bytes(expected)
    subprocess.run(['git','-C',str(repo),'config','core.autocrlf','true'],check=True)
    subprocess.run(['git','-C',str(repo),'add','.'],check=True)
    assert subprocess.check_output(['git','-C',str(repo),'show',':'+file]) == expected


def test_reviewed_two_revision_files_only(tmp_path):
    root, stage = tmp_path/'old', tmp_path/'new'
    for base in (root,stage):
        for name in update.FROZEN | {'alembic.ini','migrations/env.py','migrations/versions/old.py'}:
            p=base/name; p.parent.mkdir(parents=True,exist_ok=True); p.write_text('same')
    for name in update.V160_REVISIONS:
        shutil.copyfile(ROOT/name,stage/name)
    update.check_frozen(stage,root,migration=(BEFORE,AFTER))
    with pytest.raises(RuntimeError,match='Exactly one'):
        update.check_frozen(stage,root,migration=True)
    changed=stage/next(iter(update.V160_REVISIONS)); changed.write_text(changed.read_text()+'\n# altered')
    with pytest.raises(RuntimeError,match='reviewed'):
        update.check_frozen(stage,root,migration=(BEFORE,AFTER))


def test_actual_two_revision_graph(monkeypatch):
    monkeypatch.setattr(update,'candidate_command',lambda release, candidate,*args:subprocess.run(
        [sys.executable,*args],cwd=ROOT,check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE))
    update.validate_chain(ROOT,'unused',BEFORE,AFTER)
    update.validate_chain(ROOT,'unused',MIDDLE,AFTER)
    with pytest.raises(subprocess.CalledProcessError):
        update.validate_chain(ROOT,'unused','20261207_03',AFTER)
    with pytest.raises(subprocess.CalledProcessError):
        update.validate_chain(ROOT,'unused',BEFORE,MIDDLE)


@pytest.mark.parametrize('reply', ['blocked','unexpected',''])
def test_legacy_data_guard_fails_closed(monkeypatch,reply):
    monkeypatch.setattr(update,'live_sql',lambda sql:reply)
    with pytest.raises(RuntimeError,match='blocked'):
        update.require_legacy_compatibility(LEGACY,AFTER)


def test_guard_checks_before_and_after_stopping_writers(monkeypatch):
    calls=[]
    monkeypatch.setattr(update,'require_revision',lambda rev:calls.append(('revision',rev)))
    monkeypatch.setattr(update,'live_sql',lambda sql:calls.append(('guard',sql)) or 'safe')
    monkeypatch.setattr(update,'compose',lambda *args:calls.append(('compose',args)))
    monkeypatch.setattr(update,'switch',lambda image,rev:calls.append(('switch',image,rev)))
    update.switch_record(LEGACY,AFTER)
    assert [c[0] for c in calls]==['revision','guard','compose','guard','switch']
    assert calls[2][1]==('stop',*update.SERVICES)
    assert calls[-1]==('switch','legacy',AFTER)
    calls.clear(); update.switch_record(TARGET,AFTER)
    assert calls==[('switch','candidate',AFTER)]


def test_guard_blocks_before_service_stop(monkeypatch):
    monkeypatch.setattr(update,'require_revision',lambda rev:None)
    monkeypatch.setattr(update,'live_sql',lambda sql:'blocked')
    monkeypatch.setattr(update,'compose',lambda *args:pytest.fail('must not stop services'))
    monkeypatch.setattr(update,'switch',lambda *args:pytest.fail('must not switch'))
    with pytest.raises(RuntimeError,match='blocked'):
        update.switch_record(LEGACY,AFTER)
    with pytest.raises(RuntimeError,match='not reviewed'):
        update.switch_record({**LEGACY,'commit':'0'*40},AFTER)


def test_race_at_rollback_recovers_candidate(tmp_path,monkeypatch):
    replies=iter(['safe','blocked']); calls=[]
    monkeypatch.setattr(update,'atomic_json',lambda p,v:p.write_text(json.dumps(v)))
    monkeypatch.setattr(update,'require_revision',lambda rev:None)
    monkeypatch.setattr(update,'live_sql',lambda sql:next(replies))
    monkeypatch.setattr(update,'compose',lambda *args:calls.append(args))
    monkeypatch.setattr(update,'switch',lambda image,rev:calls.append((image,rev)))
    with pytest.raises(RuntimeError,match='blocked'):
        update.transition(tmp_path,TARGET,LEGACY,LEGACY,AFTER,SOURCE)
    assert calls==[('stop',*update.SERVICES),('candidate',AFTER)]
    assert update.read_state(tmp_path)['current']==TARGET
    assert not (tmp_path/'pending.json').exists()


def test_pending_legacy_refused_then_resume_keeps_data(tmp_path,monkeypatch):
    calls=[]
    (tmp_path/SOURCE).mkdir()
    journal=tmp_path/'pending.json'
    pending={'kind':'migration','before':BEFORE,'after':AFTER,'validated':True,
             'old':LEGACY,'target':TARGET,'previous':None}
    journal.write_text(json.dumps(pending))
    monkeypatch.setattr(update,'atomic_json',lambda p,v:p.write_text(json.dumps(v)))
    monkeypatch.setattr(update,'require_revision',lambda rev:None)
    monkeypatch.setattr(update,'revision',lambda:AFTER)
    monkeypatch.setattr(update,'require_no_migration_container',lambda:None)
    monkeypatch.setattr(update,'live_sql',lambda sql:'blocked')
    monkeypatch.setattr(update,'image_id',lambda tag:'candidate')
    monkeypatch.setattr(update,'compose',lambda *args:calls.append(args))
    monkeypatch.setattr(update,'run',lambda *args,**kwargs:None)
    monkeypatch.setattr(update,'switch',lambda image,rev:calls.append((image,rev)))
    monkeypatch.setattr(update,'candidate_command',lambda release,tag,*args:calls.append(args))
    monkeypatch.setattr(update,'verify_runtime_permissions',lambda:calls.append(('permissions',)))
    monkeypatch.setattr(update,'backup',lambda rev:calls.append(('backup',rev)))
    monkeypatch.setattr(update,'live_fingerprint',lambda cols:pytest.fail('validated candidate writes must not be compared to the old snapshot'))
    with pytest.raises(RuntimeError,match='blocked'):
        update.rollback(tmp_path)
    assert journal.exists() and not calls
    update.resume_pending(tmp_path)
    assert calls[-2:]==[('backup',AFTER),('candidate',AFTER)]
    assert update.read_state(tmp_path)['current']==TARGET
    assert not journal.exists()


def test_resume_refuses_intermediate_revision(tmp_path,monkeypatch):
    (tmp_path/'pending.json').write_text(json.dumps({'kind':'migration','before':BEFORE,'after':AFTER,
      'target':TARGET,'old':LEGACY,'validated':False}))
    monkeypatch.setattr(update,'require_no_migration_container',lambda:None)
    monkeypatch.setattr(update,'revision',lambda:MIDDLE)
    monkeypatch.setattr(update,'compose',lambda *args:pytest.fail('must not stop or start services'))
    with pytest.raises(RuntimeError,match='Unexpected DB revision'):
        update.resume_pending(tmp_path)


async def test_actual_postgres_legacy_barrier(example):
    session,user,_,_,service,employee,_=example
    r=await make_request(session,user,service)
    # Each operation is rolled back by the test fixture; the guard only reads.
    r.materials=[{'kind':'photo','file_id':'test','unique_id':'test','size':1}]
    await session.flush()
    assert await session.scalar(text(update.V160_ROLLBACK_SQL))=='blocked'
    r.materials=[]; r.trashed_at=r.created_at; r.trashed_by_id=employee.id
    await session.flush()
    assert await session.scalar(text(update.V160_ROLLBACK_SQL))=='blocked'
