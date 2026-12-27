"""Real isolated Python process trees; no Agent, CAD, solver or application."""
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from tianix_solver_mcp import owned_process_job as jobs

pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='Windows owned-job implementation')


def fixture_tree(tmp_path, *, delay=0):
    target = tmp_path / 'child.json'
    code = ('import subprocess,sys,time,json; from pathlib import Path; '
            f'time.sleep({delay!r}); '
            'child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"]); '
            f'target=Path({str(target)!r}); temporary=target.with_suffix(".tmp"); '
            'temporary.write_text(json.dumps(child.pid)); temporary.replace(target); time.sleep(30)')
    before = time.time()
    root = subprocess.Popen([sys.executable, '-c', code])
    request = dict(pid=root.pid, executable=sys.executable, parent_pid=__import__('os').getpid(),
                   not_before=before-1, not_after=time.time()+1)
    return root, request, target


def child_pid(target):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if target.is_file():
            try:
                return json.loads(target.read_text())
            except (OSError, ValueError):
                pass
        time.sleep(.02)
    pytest.fail('Owned Python child fixture did not start.')


def stopped(pid):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if not jobs.g.process_alive(pid):
            return True
        time.sleep(.02)
    return False


def test_future_descendant_inherits_owned_job_and_is_confirmed_stopped(tmp_path):
    root, request, output = fixture_tree(tmp_path, delay=.25)
    guard = None
    try:
        guard = jobs.OwnedWindowsJob(request)
        child = child_pid(output)
        assert jobs.g.process_alive(child)
        guard.stop()
        assert stopped(root.pid) and stopped(child)
    finally:
        if guard: guard.close()
        if root.poll() is None: root.kill()
        root.wait(timeout=3)


def test_pre_assignment_descendant_is_adopted_and_dies_when_guard_closes(tmp_path):
    root, request, output = fixture_tree(tmp_path)
    guard = None
    try:
        child = child_pid(output)
        guard = jobs.OwnedWindowsJob(request)
        guard.close()
        guard = None
        assert stopped(root.pid) and stopped(child)
    finally:
        if guard: guard.close()
        if root.poll() is None: root.kill()
        root.wait(timeout=3)


@pytest.mark.parametrize('alter', [{'parent_pid': 1}, {'executable': 'unrelated.exe'},
                                  {'not_before': 0, 'not_after': 100}])
def test_unrelated_or_stale_child_authority_is_refused_without_killing(alter):
    root = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    try:
        request = dict(pid=root.pid, executable=sys.executable, parent_pid=__import__('os').getpid(),
                       not_before=time.time()-2, not_after=time.time()+1)
        request.update(alter)
        with pytest.raises(ValueError):
            jobs.OwnedWindowsJob(request)
        assert root.poll() is None
    finally:
        root.kill()
        root.wait(timeout=3)
