import subprocess
import sys
from unittest.mock import Mock

import pytest

from scripts import run_local_services as launcher


def test_local_launcher_modules_and_interpreter(monkeypatch):
    popen = Mock()
    monkeypatch.setattr(launcher.subprocess, 'Popen', popen)
    assert list(launcher.MODULES.values()) == [
        'app.bot.main', 'app.web.main', 'app.worker.main',
    ]
    child = launcher.Child('worker', launcher.MODULES['worker'])
    child.start()
    popen.assert_called_once_with([sys.executable, '-u', '-m', 'app.worker.main'], cwd=launcher.ROOT)


def test_local_launcher_preflight_stops_on_error(monkeypatch):
    run = Mock(side_effect=[None, subprocess.CalledProcessError(1, 'check_database')])
    monkeypatch.setattr(launcher.subprocess, 'run', run)
    with pytest.raises(subprocess.CalledProcessError):
        launcher.preflight()
    assert run.call_count == 2
    assert run.call_args_list[0].args[0][:4] == ['docker', 'compose', 'up', '-d']


def test_local_launcher_restart_limit():
    child = launcher.Child('worker', 'app.worker.main', started_at=10)
    for attempt in range(1, 4):
        launcher.schedule_restart(child, 11)
        assert child.restarts == attempt
        assert child.restart_at == 11 + launcher.RESTART_DELAY
    with pytest.raises(RuntimeError, match='restart limit'):
        launcher.schedule_restart(child, 11)
    launcher.schedule_restart(child, 10 + launcher.STABLE_SECONDS)
    assert child.restarts == 1


def test_local_launcher_lock(tmp_path):
    path = tmp_path / 'launcher.lock'
    with launcher.launcher_lock(path):
        with pytest.raises(RuntimeError):
            with launcher.launcher_lock(path):
                pass
    with launcher.launcher_lock(path):
        pass


def test_local_launcher_cleanup_on_start_failure(monkeypatch):
    first = launcher.Child('bot', 'app.bot.main')
    second = launcher.Child('web', 'app.web.main')
    process = Mock()
    process.poll.return_value = None
    process.wait.side_effect = [subprocess.TimeoutExpired('bot', 0), 0]
    monkeypatch.setattr(launcher.subprocess, 'Popen', Mock(side_effect=[process, OSError('start failed')]))
    with pytest.raises(OSError, match='start failed'):
        launcher.supervise([first, second])
    process.terminate.assert_called_once()
