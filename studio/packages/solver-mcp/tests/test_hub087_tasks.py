import hashlib
import sys
import pytest
from tianix_solver_mcp import project_python as runner


def test_incremental_wait_and_explicit_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_runtime_python", lambda: sys.executable)
    runner._write(tmp_path / "conversation.json", dict(sessionId="A"))
    monkeypatch.setenv("PARTICRAFT_CLAIM_SESSION_ID", "A")
    source = "print(1)"
    key = "request"
    task_id = "python-" + hashlib.sha256(key.encode()).hexdigest()[:32]
    directory = runner._base(tmp_path) / "tasks" / task_id
    directory.mkdir(parents=True)
    log = directory / "stdout.log"
    runner._write(directory / "task.json", dict(task_id=task_id, status="running", _session_id="A", seq=1,
                  source_sha256=hashlib.sha256(source.encode()).hexdigest(), log_path=str(log)))
    args = dict(source=source, idempotency_key=key)
    assert runner.run_task(tmp_path, args, session_id="A")["task"]["task_id"] == task_id
    with pytest.raises(ValueError, match="different source"):
        runner.run_task(tmp_path, dict(args, source="print(2)"), session_id="A")
    log.write_bytes("中文".encode()[:4])
    task = runner.task_result(tmp_path, task_id, log_offset=0, follow_up="inspect", session_id="A")["task"]
    assert task["next_log_offset"] == 3 and task["log_delta"] == "中"
    assert "stdout_tail" not in task and "log_path" not in task
    log.write_bytes("中文".encode())
    assert runner.task_result(tmp_path, task_id, log_offset=3)["task"]["log_delta"] == "文"
    assert runner.task_result(tmp_path, task_id, since_seq=1, wait_seconds=.01)["task"]["unchanged"]
    runner._update(directory, status="failed", exit_code=17)
    assert not runner.claim_follow_up(tmp_path, task_id, 1, 1, "stale", session_id="A")
    event = dict(action="claim_python", roots=[str(tmp_path)], root=str(tmp_path), task_id=task_id,
                 intent_revision=1, terminal_seq=2, claimant="first")
    assert runner._host_tasks(event)["claimed"]
    assert not runner._host_tasks(dict(event, claimant="second"))["claimed"]
    observed = runner.observe_follow_up(tmp_path, runner.task_result(tmp_path, task_id),
                                        {"agent-session-id": "A", "python-wait-owner": "live", "python-wait-revision": 1})
    assert observed["continuation_claimed"] is False
    assert not runner.claim_follow_up(tmp_path, task_id, 1, 2, "second")
    task = runner.task_result(tmp_path, task_id, since_seq=1, cancel_follow_up=True, session_id="A")["task"]
    assert task["exit_code"] == 17 and task["seq"] == 2
    assert runner._read(directory / "follow_up.json")["state"] == "cancelled"
    assert (directory / "events.jsonl").is_file()


def test_restart_and_exclusive_claim(tmp_path):
    import subprocess
    from concurrent.futures import ThreadPoolExecutor

    runner._write(tmp_path / "conversation.json", dict(sessionId="A"))
    key = "restart"
    tid = "python-" + hashlib.sha256(key.encode()).hexdigest()[:32]
    directory = runner._base(tmp_path) / "tasks" / tid
    submit = """
from tianix_solver_mcp import project_python as p
from pathlib import Path
import sys, os
root = Path(sys.argv[1])
p._runtime_python = lambda: Path(sys.executable)
def launch(*args, **kwargs):
    with (root / 'starts').open('a') as stream:
        stream.write('1')
    os._exit(12)
p.subprocess.Popen = launch
if sys.argv[2] == 'interrupt':
    mkdir = Path.mkdir
    def interrupt(path, *args, **kwargs):
        mkdir(path, *args, **kwargs)
        if path.name.startswith('python-'):
            os._exit(11)
    Path.mkdir = interrupt
p.run_task(root, dict(source='pass', idempotency_key='restart', wait_seconds=0), session_id='A')
"""
    for mode, code in [('interrupt', 11), ('launch', 12), ('retry', 0)]:
        assert subprocess.run([sys.executable, '-c', submit, str(tmp_path), mode], timeout=15).returncode == code
    assert (tmp_path / 'starts').read_text() == '1'
    runner._update(directory, status='failed', exit_code=17)
    for session in ['B', None]:
        with pytest.raises(ValueError):
            runner.task_result(tmp_path, tid, session_id=session, follow_up='steal')
    runner.task_result(tmp_path, tid, session_id='A', follow_up='inspect')
    path = directory / 'follow_up.json'
    before = path.read_bytes()
    for patch in [dict(cancel_follow_up=True), dict(follow_up='replace')]:
        with pytest.raises(ValueError):
            runner.task_result(tmp_path, tid, session_id='B', **patch)
    result = runner.task_result(tmp_path, tid)
    assert 'intent_revision' not in runner.observe_follow_up(tmp_path, result, {
        'agent-session-id': 'B', 'python-wait-owner': 'A'})
    assert not runner.claim_follow_up(tmp_path, tid, 1, 2, 'A', session_id='B')
    assert path.read_bytes() == before

    def claim(i):
        return runner.claim_follow_up(tmp_path, tid, 1, 2, str(i), session_id='A')

    with ThreadPoolExecutor(4) as pool:
        assert sum(bool(value) for value in pool.map(claim, range(4))) == 1
    receipt = directory / 'task.json'
    before = path.read_bytes()
    for invalid in [{}, dict(runner._read(receipt), _session_id=None)]:
        runner._write(receipt, invalid)
        with pytest.raises(ValueError):
            runner.task_result(tmp_path, tid, session_id='A', cancel_follow_up=True)
        assert path.read_bytes() == before

def test_session_reads(tmp_path, monkeypatch):
    from tianix_solver_mcp import integration_tools, studio_adapter
    tid = 'python-' + 'a' * 32
    directory = runner._base(tmp_path) / 'tasks' / tid
    directory.mkdir(parents=True)
    log = directory / 'stdout.log'
    log.write_bytes(b'synthetic-A')
    runner._write(tmp_path / 'conversation.json', dict(sessionId='A'))
    receipt = dict(task_id=tid, status='failed', seq=2, log_path=str(log), _session_id='A')
    runner._write(directory / 'task.json', receipt)
    adapter = studio_adapter.StudioAdapter()
    monkeypatch.setattr(studio_adapter.shared, '_project_root', lambda: tmp_path)
    monkeypatch.setenv('MPM_CONVERSATION_DIR', str(tmp_path))
    args = dict(task_id=tid)
    for owner, caller in [('B', 'A'), ('A', 'B'), ('', 'A'), ('A', None)]:
        monkeypatch.setenv('PARTICRAFT_STUDIO_SESSION_ID', owner)
        adapter.metadata = {'agent-session-id': caller}
        with pytest.raises(ValueError):
            adapter.invoke('get_project_python_task', args)
        with pytest.raises(ValueError):
            integration_tools.invoke(tmp_path, 'read_project_python_log', dict(args, session_id='A'), adapter)
    adapter.metadata = {'agent-session-id': 'A'}
    assert adapter.invoke('get_project_python_task', args)['task']['stdout_tail'] == 'synthetic-A'
    assert integration_tools.invoke(tmp_path, 'read_project_python_log', args, adapter)['text'] == 'synthetic-A'
    for caller in ['B', None]:
        for options in [{}, dict(log_offset=0), dict(include_static=True), dict(since_seq=2, wait_seconds=1)]:
            with pytest.raises(ValueError):
                runner.task_result(tmp_path, tid, session_id=caller, **options)
        with pytest.raises(ValueError):
            runner.cancel_task(tmp_path, tid, session_id=caller)
    runner._write(directory / 'task.json', dict(receipt, _session_id=None))
    with pytest.raises(ValueError):
        adapter.invoke('get_project_python_task', args)
    assert runner.task_result(tmp_path, tid)['task']['stdout_tail'] == 'synthetic-A'


def test_revoke_dispatch_race(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    tid = 'python-' + 'a' * 32
    directory = runner._base(tmp_path) / 'tasks' / tid
    directory.mkdir(parents=True)
    runner._write(tmp_path / 'conversation.json', dict(sessionId='A'))
    task = dict(task_id=tid, status='completed', seq=2, log_path=str(directory / 'stdout.log'), _session_id='A')
    runner._write(directory / 'task.json', task)
    runner._intent(directory, 'one', 'A')
    event = dict(roots=[str(tmp_path)], root=str(tmp_path), task_id=tid, intent_revision=1,
                 terminal_seq=2, claimant='live')
    revoke = dict(event, action='revoke_python')
    monkeypatch.setenv('PARTICRAFT_CLAIM_SESSION_ID', 'B')
    assert not runner._host_tasks(revoke)['revoked']
    monkeypatch.setenv('PARTICRAFT_CLAIM_SESSION_ID', 'A')
    meta = {'agent-session-id': 'A', 'python-wait-owner': 'live', 'python-wait-revision': 1}

    def observe(**extra):
        return runner.observe_follow_up(tmp_path, dict(task=task), {**meta, **extra})['continuation_claimed']

    runner._write(directory / 'desktop-1.json', dict(state='completed'))
    assert observe()
    assert runner._host_tasks(revoke)['revoked']
    assert not observe(**{'python-dispatch-seq': 2})
    runner._intent(directory, 'two', 'A')
    assert not runner._host_tasks(revoke)['revoked']
    assert not observe()
    runner._write(directory / 'desktop-2.json', dict(state='cancelled'))
    meta['python-wait-revision'] = 2
    assert not observe()
    (directory / 'desktop-2.json').unlink()
    assert not observe()
    runner._intent(directory, 'three', 'A')
    event.update(intent_revision=3)
    assert runner._host_tasks(dict(event, action='claim_python'))['claimed']
    dispatch = dict(event, action='dispatch_python')
    assert not runner._host_tasks(dict(dispatch, claimant='other'))['authorized']
    assert not runner._host_tasks(dict(dispatch, terminal_seq=1))['authorized']
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(runner._host_tasks, [dispatch, dict(event, action='revoke_python')])
    assert a['authorized'] != b['revoked']
    assert not runner._host_tasks(dispatch)['authorized']
    assert not runner._host_tasks(dict(event, action='claim_python'))['claimed']
