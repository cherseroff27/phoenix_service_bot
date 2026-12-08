"""Prepare, upload and explicitly deploy a clean tagged Phoenix release over SSH."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import uuid
import zipfile

from scripts.prepare_release import prepare, ROOT, git


def run(args):
    subprocess.run(args, cwd=ROOT, check=True)


def migration_request(version, before, after, compatible):
    if not any((before, after, compatible)):
        return None
    if (not version or not before or not after or before == after or not compatible
            or any(not re.fullmatch(r'[A-Za-z0-9_]{1,32}', v, re.ASCII) for v in (before, after))):
        raise ValueError('Use --version, both exact revisions and --compatible-expansion for a reviewed additive migration')
    return before, after


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--host', default='deploy@48.102.10.40')
    p.add_argument('--key', type=Path, default=Path.home()/'.ssh'/'phoenix_f3')
    actions = p.add_mutually_exclusive_group(required=True)
    actions.add_argument('--version')
    actions.add_argument('--rollback', action='store_true')
    actions.add_argument('--resume', action='store_true', help='Resume the recorded pending candidate without restoring or downgrading the DB')
    actions.add_argument('--status', action='store_true')
    p.add_argument('--migrate-from')
    p.add_argument('--migrate-to')
    p.add_argument('--compatible-expansion', action='store_true', help='Confirm reviewed backward-compatible additive change')
    args = p.parse_args()
    try:
        migration = migration_request(args.version, args.migrate_from, args.migrate_to, args.compatible_expansion)
    except ValueError as exc:
        p.error(str(exc))
    if not re.fullmatch(r'[A-Za-z0-9_-]+@[A-Za-z0-9.-]+', args.host) or not args.key.is_file():
        p.error('Invalid SSH host or missing SSH key')
    options = ['-i', str(args.key), '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes']
    ssh = ['ssh', *options]
    archive = prepare(args.version) if args.version else None
    operation = 'deploy' if archive else 'rollback' if args.rollback else 'resume' if args.resume else 'status'
    action = 'deploy ' + args.version if archive else operation
    if migration:
        run([sys.executable, '-m', 'scripts.rehearse_migration', '--from-revision', migration[0], '--to-revision', migration[1]])
        if git('status', '--porcelain', '--untracked-files=all') or git('rev-parse', 'HEAD') != git('rev-parse', '--verify', f'refs/tags/{args.version}^{{commit}}'):
            raise RuntimeError('Sources changed during migration rehearsal')
        action += ' with compatible schema expansion ' + ' -> '.join(migration)
    if not args.status and input(f'{action} on {args.host}? Type YES: ').strip() != 'YES':
        print('Cancelled; server unchanged.')
        return
    # Unique directory, no overwriting files on the server. SSH authenticates the host.
    remote = '/home/' + args.host.split('@', 1)[0] + '/.phoenix-upload-' + uuid.uuid4().hex
    run([*ssh, args.host, f'umask 077; mkdir {shlex.quote(remote)}'])
    try:
        with tempfile.TemporaryDirectory() as work:
            updater = Path(work)/'update_production.py'
            backup = Path(work)/'backup_database.py'
            if archive:
                with zipfile.ZipFile(archive) as z:
                    updater.write_bytes(z.read('deploy/update_production.py'))
                    backup.write_bytes(z.read('scripts/backup_database.py'))
            else:
                updater.write_bytes((ROOT/'deploy'/'update_production.py').read_bytes())
                backup.write_bytes((ROOT/'scripts'/'backup_database.py').read_bytes())
            uploads = [str(updater), str(backup)] + ([str(archive)] if archive else [])
            run(['scp', *options, *uploads, f'{args.host}:{remote}/'])
            updater_hash = hashlib.sha256(updater.read_bytes()).hexdigest()
            remote_script = remote+'/update_production.py'
            remote_backup = remote+'/backup_database.py'
            backup_hash = hashlib.sha256(backup.read_bytes()).hexdigest()
            argv = ['sudo', 'python3', remote_script, operation]
            if archive:
                argv.extend([remote+'/'+archive.name, hashlib.sha256(archive.read_bytes()).hexdigest()])
            if migration:
                argv.extend(['--migrate-from', migration[0], '--migrate-to', migration[1], '--compatible-expansion'])
            # Use a tty for sudo and keep secrets out of command-line arguments.
            cmd = f"test \"$(sha256sum {shlex.quote(remote_script)} | cut -d ' ' -f 1)\" = {updater_hash} && " + f"test \"$(sha256sum {shlex.quote(remote_backup)} | cut -d ' ' -f 1)\" = {backup_hash} && " + shlex.join(argv)
            run([*ssh, '-t', args.host, cmd])
    finally:
        # Only the unique upload directory is removed; releases, state and backups persist.
        try:
            run([*ssh, args.host, f'rm -rf -- {shlex.quote(remote)}'])
        except subprocess.CalledProcessError:
            print('Upload cleanup failed; server release data is not affected.')


if __name__ == '__main__':
    main()
