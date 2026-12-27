"""Real loopback TCP capacity; fake registry, no solver or numerical worker."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.client import HTTPResponse
import json
import os
from pathlib import Path
import socket
import socketserver
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tianix_compute import server as gateway
from tianix_adapter_sdk import process_host


def exercise_nine_connections(tmp_path, authorized, patches):
    """A scheduling pause after listen must not reject a normal nine-job burst.

    Driving main() covers the actual production server constructor. The gate
    isolates listen backlog capacity from handler/worker execution and timing.
    No application service or upstream endpoint is contacted.
    """
    key = 'fixture-burst-key-only'
    count = 9
    jobs = {f'job-fixture-{i}': {'job_id': f'job-fixture-{i}', 'status': 'queued'} for i in range(count)}
    calls, closed, main_errors = [], threading.Event(), []

    class Registry:
        def __init__(self, root, upstream, upstream_key):
            assert root == tmp_path

        def detail(self, identity, workspace):
            calls.append((identity, workspace))
            return jobs[identity]

    patches.enter_context(patch.object(gateway, 'ProtocolGateway', Registry))
    patches.enter_context(patch.object(gateway, 'ComputeStore', lambda *args: SimpleNamespace(root=tmp_path, close=closed.set)))
    patches.enter_context(patch.object(process_host, 'guard_service_process', lambda: None))
    patches.enter_context(patch.dict(os.environ, {'SOLVER_API_KEY': key, 'TIANIX_MPM_UPSTREAM_KEY': 'fixture-unused-upstream-key'}))
    patches.enter_context(patch.object(sys, 'argv', ['compute-service-test', '--port', '0', '--state-dir', str(tmp_path),
                                      '--upstream', 'http://127.0.0.1:1']))
    ready, allow_accept = threading.Event(), threading.Event()
    holder = {}
    original_serve = socketserver.BaseServer.serve_forever

    def gated_serve(server, poll_interval=.5):
        holder['server'] = server
        ready.set()
        assert allow_accept.wait(5), 'Test must always release its owned listener'
        return original_serve(server, poll_interval=.01)

    patches.enter_context(patch.object(socketserver.BaseServer, 'serve_forever', gated_serve))

    def run_main():
        try:
            gateway.main()
        except BaseException as exc:
            main_errors.append(exc)

    thread = threading.Thread(target=run_main, name='owned-burst-http-main')
    sockets = []
    thread.start()
    try:
        assert ready.wait(3), main_errors
        server = holder['server']
        address = server.server_address
        assert address[0] == '127.0.0.1' and address[1] not in (18788, 18789)
        barrier = threading.Barrier(count)

        def connect(index):
            barrier.wait(3)
            try:
                connection = socket.create_connection(address, timeout=.5)
                auth = f'Authorization: Bearer {key}\r\n' if authorized else ''
                request = (f'GET /v1/jobs/job-fixture-{index}/detail HTTP/1.1\r\nHost: localhost\r\n'
                           f'{auth}X-Workspace-Id: fixture-workspace\r\nConnection: close\r\n\r\n')
                connection.sendall(request.encode('ascii'))
                return index, connection, None
            except OSError as exc:
                if 'connection' in locals():
                    connection.close()
                return index, None, {'type': type(exc).__name__, 'errno': exc.errno, 'message': str(exc)}

        with ThreadPoolExecutor(max_workers=count) as pool:
            attempts = list(pool.map(connect, range(count)))
        sockets = [connection for _, connection, _ in attempts if connection is not None]
        failures = [error for _, _, error in attempts if error is not None]
        # Resume the exact production listener and consume all accepted HTTP
        # responses even on a failing old-capacity baseline, before cleanup.
        allow_accept.set()
        responses = []
        for index, connection, error in attempts:
            if connection is None:
                continue
            connection.settimeout(3)
            response = HTTPResponse(connection)
            response.begin()
            responses.append((index, response.status, json.loads(response.read())))
            response.close()
        assert not failures, {'backlog': server.request_queue_size, 'accepted': len(sockets),
                              'requested': count, 'connection_failures': failures}
        assert len(responses) == count
        if authorized:
            assert all(status == 200 and value == jobs[f'job-fixture-{index}'] for index, status, value in responses)
            assert sorted(calls) == sorted((identity, 'fixture-workspace') for identity in jobs)
        else:
            assert all(status == 401 and value['error']['message'] == '未通过本地服务身份验证' for _, status, value in responses)
            assert calls == []
    finally:
        allow_accept.set()
        if ready.is_set():
            holder['server'].shutdown()
        thread.join(4)
        for connection in sockets:
            connection.close()
        assert not thread.is_alive(), 'Owned HTTP listener thread leaked'
        assert closed.is_set(), 'main() must close its fake store'
        assert not main_errors, main_errors


class HTTPBurstTests(unittest.TestCase):
    def run_burst(self, authorized):
        with tempfile.TemporaryDirectory(prefix='particraft-http-burst-') as tmp, ExitStack() as patches:
            exercise_nine_connections(Path(tmp), authorized, patches)

    def test_owned_job_reads_buffer_during_accept_pause(self):
        self.run_burst(True)

    def test_authentication_remains_required_during_burst(self):
        self.run_burst(False)
