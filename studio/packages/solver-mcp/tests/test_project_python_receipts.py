"""Unreadable receipts must not become empty task updates or false completion."""
import pytest

from tianix_solver_mcp import project_python as runner


def test_transient_windows_read_failure_recovers_same_task_without_rewriting(tmp_path, monkeypatch):
    record = dict(task_id='python-' + 'a' * 32, status='running', log_path=str(tmp_path / 'output.log'))
    calls = []
    def read(path):
        calls.append(path)
        return {} if len(calls) == 1 else record
    monkeypatch.setattr(runner, '_read', read)
    monkeypatch.setattr(runner.time, 'sleep', lambda _: None)
    assert runner._task_record(tmp_path) == record
    assert len(calls) == 2
    assert not (tmp_path / 'task.json').exists()


def test_unreadable_existing_receipt_is_unknown_and_never_overwritten(tmp_path, monkeypatch):
    path = tmp_path / 'task.json'
    path.write_text('preserved unreadable original', encoding='utf8')
    monkeypatch.setattr(runner, '_read', lambda _: {})
    monkeypatch.setattr(runner.time, 'sleep', lambda _: None)
    with pytest.raises(ValueError, match='未将任务判为完成或停止'):
        runner._update(tmp_path, status='completed')
    assert path.read_text('utf8') == 'preserved unreadable original'
