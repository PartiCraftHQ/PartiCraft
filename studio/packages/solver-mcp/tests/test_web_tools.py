"""Tests for web_search and fetch_web_page MCP tools."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

from tianix_solver_mcp import web_tools


class WebToolsTest(unittest.TestCase):
    def test_assert_public_web_url_blocks_ssrf_and_non_http(self):
        self.assertEqual(
            web_tools.assert_public_web_url('https://example.com/ship?a=1'),
            'https://example.com/ship?a=1',
        )
        for forbidden in (
            'file:///C:/Windows/win.ini',
            'ftp://example.com/data',
            'http://localhost:8080/secret',
            'http://127.0.0.1:9222/json',
            'http://192.168.1.1/admin',
            'http://10.0.0.5/internal',
            'http://172.16.5.4/api',
            'http://169.254.169.254/latest/meta-data',
            'http://[::1]:3000/',
            'https://user:pass@example.com/',
        ):
            with self.assertRaises(ValueError):
                web_tools.assert_public_web_url(forbidden)

    def test_web_tools_dispatch_via_authenticated_desktop_bridge(self):
        received: list[tuple[str, str, dict]] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get('Content-Length', '0'))
                body = json.loads(self.rfile.read(length).decode('utf-8'))
                received.append((self.path, self.headers.get('Authorization', ''), body))
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                if self.path == '/web-search':
                    reply = {
                        'ok': True,
                        'query': body['query'],
                        'engine': 'baidu',
                        'results': [
                            {
                                'title': 'KCS 集装箱船标准模型主尺度',
                                'url': 'https://www.simman2008.dk/KCS/kcs_geometry.htm',
                                'snippet': 'Lpp = 230.0 m, B = 32.2 m, D = 19.0 m, T = 10.8 m',
                                'source': 'baidu',
                            }
                        ],
                        'summary': '已联网搜索，返回 1 条结果。',
                    }
                else:
                    reply = {
                        'ok': True,
                        'url': body['url'],
                        'finalUrl': body['url'],
                        'title': 'KCS Geometry',
                        'content': 'Length between perpendiculars: 230.0 m',
                        'truncated': False,
                        'summary': '已读取网页正文。',
                    }
                self.wfile.write(json.dumps(reply, ensure_ascii=False).encode('utf-8'))

            def log_message(self, format, *args):
                return

        server = HTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        prev_url = os.environ.get('MPM_STUDIO_BRIDGE_URL')
        prev_tok = os.environ.get('MPM_STUDIO_BRIDGE_TOKEN')
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                (tmp_path / 'conversation.json').write_text(
                    json.dumps({'sessionId': 'sess-web-1'}), encoding='utf-8'
                )
                os.environ['MPM_STUDIO_BRIDGE_URL'] = f'http://127.0.0.1:{server.server_port}'
                os.environ['MPM_STUDIO_BRIDGE_TOKEN'] = 'secret-token-123'

                search_res = web_tools.invoke(
                    'web_search',
                    {'query': 'KCS 集装箱船 主尺度', 'max_results': 5},
                    tmp_path,
                    {'agent-session-id': 'sess-web-1'},
                )
                self.assertTrue(search_res['ok'])
                self.assertEqual(
                    search_res['results'][0]['url'],
                    'https://www.simman2008.dk/KCS/kcs_geometry.htm',
                )

                fetch_res = web_tools.invoke(
                    'fetch_web_page',
                    {'url': 'https://www.simman2008.dk/KCS/kcs_geometry.htm', 'max_chars': 2000},
                    tmp_path,
                    {'agent-session-id': 'sess-web-1'},
                )
                self.assertTrue(fetch_res['ok'])
                self.assertIn('230.0 m', fetch_res['content'])

                self.assertEqual(len(received), 2)
                self.assertEqual(received[0][0], '/web-search')
                self.assertEqual(received[0][1], 'Bearer secret-token-123')
                self.assertEqual(received[0][2]['sessionId'], 'sess-web-1')
                self.assertEqual(received[1][0], '/web-fetch')
        finally:
            if prev_url is None:
                os.environ.pop('MPM_STUDIO_BRIDGE_URL', None)
            else:
                os.environ['MPM_STUDIO_BRIDGE_URL'] = prev_url
            if prev_tok is None:
                os.environ.pop('MPM_STUDIO_BRIDGE_TOKEN', None)
            else:
                os.environ['MPM_STUDIO_BRIDGE_TOKEN'] = prev_tok
            server.shutdown()
            server.server_close()

    def test_independent_studio_mcp_exposes_web_search_and_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(__file__).resolve().parents[3]
            runtime_root = Path(tmp) / 'runtime'
            runtime_root.mkdir()
            (runtime_root / 'particraft-distribution.json').write_text(
                json.dumps({'included': ['precision_cad', 'particraft_agent']}),
                encoding='utf-8',
            )
            lock_src = repo_root / 'packaging/windows/mpm-runtime.lock.json'
            (runtime_root / 'mpm-runtime.lock.json').write_bytes(lock_src.read_bytes())
            command = (
                'import sys; sys.path[:0] = sys.argv[1:]; '
                'from tianix_solver_mcp.studio_mcp import main; main()'
            )
            env = {
                'SystemRoot': os.environ.get('SystemRoot', 'C:\\Windows'),
                'PARTICRAFT_RUNTIME_ROOT': str(runtime_root),
            }
            proc = subprocess.run(
                [
                    sys.executable,
                    '-I',
                    '-B',
                    '-X',
                    'utf8',
                    '-c',
                    command,
                    str(repo_root / 'packages/solver-mcp/src'),
                    str(repo_root / 'packages/solver-sdk/src'),
                    str(repo_root / 'packages/solver-adapter-sdk/src'),
                    str(repo_root / 'packages/preprocessing/src'),
                    str(repo_root / 'packages/cad-runtime/src'),
                ],
                input=json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}) + '\n',
                capture_output=True,
                text=True,
                encoding='utf-8',
                env=env,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            tools = json.loads(proc.stdout.splitlines()[0])['result']['tools']
            names = {t['name'] for t in tools}
            self.assertIn('web_search', names)
            self.assertIn('fetch_web_page', names)


if __name__ == '__main__':
    unittest.main()
