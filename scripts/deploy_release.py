"""Prepare, upload and explicitly deploy a clean tagged Phoenix release over SSH."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import uuid
import zipfile

from scripts.prepare_release import prepare, ROOT


def run(args):
    subprocess.run(args, cwd=ROOT, check=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--host', default='deploy@48.102.10.40')
    p.add_argument('--key', type=Path, default=Path.home()/'.ssh'/'phoenix_f3')
    actions = p.add_mutually_exclusive_group(required=True)
    actions.add_argument('--version')
    actions.add_argument('--rollback', action='store_true')
    actions.add_argument('--status', action='store_true')
    args = p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]+@[A-Za-z0-9.-]+', args.host) or not args.key.is_file():
        p.error('Invalid SSH host or missing SSH key')
    options = ['-i', str(args.key), '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes']
    ssh = ['ssh', *options]
    archive = prepare(args.version) if args.version else None
    action = 'deploy ' + args.version if archive else 'rollback' if args.rollback else 'status'
    if not args.status and input(f'{action} on {args.host}? Type YES: ').strip() != 'YES':
        print('Cancelled; server unchanged.')
        return
    # Unique directory, no overwriting files on the server. SSH authenticates the host.
    remote = '/home/' + args.host.split('@', 1)[0] + '/.phoenix-upload-' + uuid.uuid4().hex
    run([*ssh, args.host, f'umask 077; mkdir {shlex.quote(remote)}'])
    try:
        with tempfile.TemporaryDirectory() as work:
            updater = Path(work)/'update_production.py'
            if archive:
                with zipfile.ZipFile(archive) as z:
                    updater.write_bytes(z.read('deploy/update_production.py'))
            else:
                updater.write_bytes((ROOT/'deploy'/'update_production.py').read_bytes())
            uploads = [str(updater)] + ([str(archive)] if archive else [])
            run(['scp', *options, *uploads, f'{args.host}:{remote}/'])
            updater_hash = hashlib.sha256(updater.read_bytes()).hexdigest()
            remote_script = remote+'/update_production.py'
            argv = ['sudo', 'python3', remote_script, 'deploy' if archive else 'rollback' if args.rollback else 'status']
            if archive:
                argv.extend([remote+'/'+archive.name, hashlib.sha256(archive.read_bytes()).hexdigest()])
            # Use a tty for sudo and keep secrets out of command-line arguments.
            cmd = f"test \"$(sha256sum {shlex.quote(remote_script)} | cut -d ' ' -f 1)\" = {updater_hash} && " + shlex.join(argv)
            run([*ssh, '-t', args.host, cmd])
    finally:
        # Only the unique upload directory is removed; releases, state and backups persist.
        try:
            run([*ssh, args.host, f'rm -rf -- {shlex.quote(remote)}'])
        except subprocess.CalledProcessError:
            print('Upload cleanup failed; server release data is not affected.')


if __name__ == '__main__':
    main()
