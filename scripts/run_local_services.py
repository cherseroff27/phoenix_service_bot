"""Local development supervisor. Run from the project root using its venv."""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
import subprocess
import sys
import time
from dataclasses import dataclass

ROOT = Path(__file__).resolve().parents[1]
MODULES = {'bot': 'app.bot.main', 'web': 'app.web.main', 'worker': 'app.worker.main'}
MAX_RESTARTS = 3
STABLE_SECONDS = 60
RESTART_DELAY = 5


def say(message: str) -> None:
    print(f'[launcher] {message}', flush=True)


@contextlib.contextmanager
def launcher_lock(path: Path):
    """Prevent a second supervisor, including after an unclean exit."""
    with path.open('a+b') as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            lock = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            unlock = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            lock = lambda: fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            unlock = lambda: fcntl.flock(handle, fcntl.LOCK_UN)
        try:
            lock()
        except OSError:
            raise RuntimeError('Another local launcher holds the lock (or the file is inaccessible).') from None
        try:
            yield
        finally:
            handle.seek(0)
            unlock()


def preflight() -> None:
    checks = [
        ('Starting PostgreSQL', ['docker', 'compose', 'up', '-d', '--wait', '--wait-timeout', '90', 'postgres']),
        ('Checking database connections', [sys.executable, '-m', 'scripts.check_database']),
        ('Checking main database schema (no migration applied)', [sys.executable, '-m', 'alembic', 'check']),
    ]
    for label, command in checks:
        say(label)
        subprocess.run(command, cwd=ROOT, check=True)


@dataclass
class Child:
    name: str
    module: str
    process: subprocess.Popen | None = None
    started_at: float = 0
    restarts: int = 0
    restart_at: float = 0

    def start(self) -> None:
        self.process = subprocess.Popen([sys.executable, '-u', '-m', self.module], cwd=ROOT)
        self.started_at = time.monotonic()
        say(f'{self.name}: process started (PID {self.process.pid})')


def schedule_restart(child: Child, now: float) -> None:
    if now - child.started_at >= STABLE_SECONDS:
        child.restarts = 0
    if child.restarts >= MAX_RESTARTS:
        raise RuntimeError(f'{child.name}: restart limit reached; check the preceding logs.')
    child.restarts += 1
    child.restart_at = now + RESTART_DELAY
    child.process = None
    say(f'{child.name}: restart {child.restarts}/{MAX_RESTARTS} in {RESTART_DELAY}s')


def stop_children(children: list[Child], grace: float = 8) -> None:
    # Ctrl+C is delivered to children sharing the console on Windows.
    # Give them time to release their resources, then terminate stragglers.
    processes = [c.process for c in children if c.process is not None]
    deadline = time.monotonic() + grace
    for process in processes:
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            pass
    for process in processes:
        if process.poll() is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
    for process in processes:
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def supervise(children: list[Child]) -> None:
    interrupted = False
    try:
        for child in children:
            child.start()
        say('All three processes launched. Check their startup logs. Ctrl+C stops the launcher.')
        while True:
            now = time.monotonic()
            for child in children:
                if child.process is None:
                    if now >= child.restart_at:
                        child.start()
                else:
                    code = child.process.poll()
                    if code is not None:
                        say(f'{child.name}: exited with code {code}')
                        schedule_restart(child, now)
            time.sleep(0.5)
    except KeyboardInterrupt:
        interrupted = True
        say('Stopping local services...')
    finally:
        stop_children(children, grace=8 if interrupted else 0)
        say('Application processes stopped. PostgreSQL remains running.')


def main() -> int:
    # Keep the lock in the venv, outside tracked project sources.
    lock_path = Path(sys.prefix) / '.phoenix_local_services.lock'
    try:
        with launcher_lock(lock_path):
            preflight()
            supervise([Child(name, module) for name, module in MODULES.items()])
    except KeyboardInterrupt:
        say('Startup cancelled.')
        return 130
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        say(f'Startup/supervision failed: {exc}')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
