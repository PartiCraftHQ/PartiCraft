"""Client-side workspace scoping preserved independently of solver execution."""
import json

import pytest

from tianix_solver_mcp.server import SolverMcpAdapter, _load_state, _save_state


def test_mcp_context_is_scoped_restored_and_rejects_wrong_session(tmp_path, monkeypatch):
    adapter = SolverMcpAdapter()
    monkeypatch.setattr(adapter.client, 'register_workspace', lambda directory: None)
    for name in ('甲', '乙'):
        directory = tmp_path / 'conversations' / name
        directory.mkdir(parents=True)
        (directory / 'conversation.json').write_text(json.dumps({'project': {'rootPath': str(tmp_path)}, 'sessionId': name}), encoding='utf-8')
        with adapter.conversation({'agent-working-dir': str(directory), 'agent-session-id': name}):
            assert _load_state() == {}
            _save_state(geometry_id=name)
    with adapter.conversation({'agent-working-dir': str(tmp_path / 'conversations/甲'), 'agent-session-id': '甲'}):
        assert _load_state()['geometry_id'] == '甲'
    with pytest.raises(ValueError, match='不匹配'):
        with adapter.conversation({'agent-working-dir': str(tmp_path / 'conversations/甲'), 'agent-session-id': '乙'}):
            pass
    with pytest.raises(ValueError, match='未绑定'):
        with adapter.conversation({}):
            pass
