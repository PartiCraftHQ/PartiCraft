"""UTF-8 must not depend on the console locale (including Python isolated mode)."""
import io
import json
from tianix_solver_mcp import server


def test_reply_uses_utf8_even_with_windows_legacy_stdout(monkeypatch):
    buffer = io.BytesIO()
    stdout = io.TextIOWrapper(buffer, encoding='gbk')
    monkeypatch.setattr(server.sys, 'stdout', stdout)
    server._reply(2, {'tools': [{'name': '模型', 'description': '创建当前实体'}]})
    data = json.loads(buffer.getvalue().decode('utf8'))
    assert data['result']['tools'][0]['description'] == '创建当前实体'
