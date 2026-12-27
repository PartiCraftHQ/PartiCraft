"""HUB-087 J2 host hardening regression tests: P0-HOST-1, P0-HOST-2, P1-6, P1-7, P1-8."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys

from PIL import Image
import pytest

from tianix_solver_mcp import curve_plot, image_delivery, project_python as runner


def _make_link_or_junction(target: Path, link_path: Path, *, is_dir: bool = False) -> bool:
    try:
        link_path.symlink_to(target, target_is_directory=is_dir)
        return True
    except OSError:
        if os.name == 'nt' and is_dir:
            import _winapi
            _winapi.CreateJunction(str(target), str(link_path))
            return True
        return False


def test_p0_host_1_desktop_bound_preserves_session_owner(tmp_path, monkeypatch):
    """P0-HOST-1: desktop_bound=True + PARTICRAFT_DESKTOP_PID must not clobber session owner string."""
    monkeypatch.setattr(runner, '_runtime_python', lambda: Path(sys.executable))
    monkeypatch.setenv('PARTICRAFT_DESKTOP_PID', str(os.getpid()))
    runner._write(tmp_path / 'conversation.json', {'sessionId': 'sess-desktop-1'})

    result = runner.run_task(
        tmp_path,
        {
            'source': 'print("desktop-bound-ok")',
            'title': 'desktop bound test',
            'wait_seconds': 15,
            'desktop_bound': True,
        },
        session_id='sess-desktop-1',
    )
    task = result['task']
    assert task['status'] == 'completed'
    assert 'desktop-bound-ok' in task['stdout_tail']
    assert task['seq'] >= 2

    task_dir = runner._base(tmp_path) / 'tasks' / task['task_id']
    saved = runner._read(task_dir / 'task.json')
    assert saved['_session_id'] == 'sess-desktop-1'
    assert isinstance(saved['_desktop_owner'], dict)
    assert saved['_desktop_owner']['pid'] == os.getpid()


def test_p0_host_2_real_worker_subprocess_events_and_clean_user_env(tmp_path, monkeypatch):
    """P0-HOST-2: real --worker subprocess (no Popen mock) writes events.jsonl with increasing seq and isolates secrets."""
    studio_root = Path(__file__).resolve().parents[3]
    bundled_runtime = studio_root / '.local/runtime'
    if (bundled_runtime / 'python/python.exe').is_file():
        monkeypatch.setenv('PARTICRAFT_RUNTIME_ROOT', str(bundled_runtime))
    else:
        monkeypatch.setattr(runner, '_runtime_python', lambda: Path(sys.executable))
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-' + 'host-secret-must-not-leak-123456')
    monkeypatch.setenv('SOLVER_API_KEY', 'solver-secret-must-not-leak')
    runner._write(tmp_path / 'conversation.json', {'sessionId': 'sess-real-worker'})

    script = (
        'import json, os, time\n'
        'print("line-one", flush=True)\n'
        'time.sleep(0.05)\n'
        'print(json.dumps({"has_openai": "OPENAI_API_KEY" in os.environ, '
        '"has_solver": "SOLVER_API_KEY" in os.environ, '
        '"has_pythonpath": "PYTHONPATH" in os.environ}), flush=True)\n'
    )
    res = runner.run_task(
        tmp_path,
        {'source': script, 'title': 'real worker test', 'wait_seconds': 15},
        session_id='sess-real-worker',
    )
    task = res['task']
    assert task['status'] == 'completed'
    assert 'line-one' in task['stdout_tail']
    env_probe = json.loads(task['stdout_tail'].strip().splitlines()[-1])
    assert env_probe == {'has_openai': False, 'has_solver': False, 'has_pythonpath': False}

    task_dir = runner._base(tmp_path) / 'tasks' / task['task_id']
    events_path = task_dir / 'events.jsonl'
    assert events_path.is_file()
    events = [json.loads(line) for line in events_path.read_text(encoding='utf-8').splitlines() if line.strip()]
    seqs = [e['seq'] for e in events]
    assert seqs == [1, 2, 3]
    assert [e['status'] for e in events] == ['queued', 'running', 'completed']

    polled = runner.task_result(tmp_path, task['task_id'], since_seq=1, log_offset=0, session_id='sess-real-worker')['task']
    assert polled['seq'] == 3
    assert 'line-one' in polled['log_delta']


def test_p0_host_2_sync_python_modules_blocks_shared_local_junction(tmp_path):
    """P0-HOST-2: sync-python-modules.py must refuse writing through an external .local junction unless allowed."""
    studio_root = Path(__file__).resolve().parents[3]
    script_path = studio_root / 'scripts' / 'sync-python-modules.py'
    spec = importlib.util.spec_from_file_location('sync_python_modules_under_test', script_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    external_local = tmp_path / 'external_shared_local'
    (external_local / 'runtime/python/Lib/site-packages').mkdir(parents=True)
    worktree_studio = tmp_path / 'worktree_studio'
    worktree_studio.mkdir()
    assert _make_link_or_junction(external_local, worktree_studio / '.local', is_dir=True)

    with pytest.raises(RuntimeError, match='shared .local junction/symlink'):
        mod.sync(worktree_studio)

    # Explicit override passes the junction guard (will only fail later if source dirs are absent in temp root).
    mod._guard_shared_local_junction(worktree_studio, allow_shared_junction=True)


def test_p1_6_cross_chunk_boundary_redaction_in_project_python_logs(tmp_path):
    """P1-6: secrets straddling 4 KiB / custom read_log chunk boundaries must never leak."""
    tid = 'python-' + 'b' * 32
    task_dir = runner._base(tmp_path) / 'tasks' / tid
    task_dir.mkdir(parents=True)
    runner._write(tmp_path / 'conversation.json', {'sessionId': 'S1'})
    log_path = task_dir / 'stdout.log'

    secret_sk = 'sk-' + 'BoundarySecretToken1234567890ABCDEF'
    secret_basic = 'dXNlcjpwYXNzV29yZDEyMzQ1'
    secret_env = 'MySuperSecretOpenAIKey987654321'
    # Place secrets right across the 4096-byte boundary and 8192-byte boundary (with word separator).
    pad1 = b'A' * (4096 - 11) + b' '
    chunk1 = f'{secret_sk}\n'.encode('utf-8')
    pad2 = b'B' * (4096 - len(chunk1) - 19) + b' '
    chunk2 = f'Authorization: Basic {secret_basic}\nOPENAI_API_KEY={secret_env}\n'.encode('utf-8')
    pad3 = b'C' * 200
    raw = pad1 + chunk1 + pad2 + chunk2 + pad3
    log_path.write_bytes(raw)
    runner._write(
        task_dir / 'task.json',
        {'task_id': tid, 'status': 'completed', 'seq': 2, 'log_path': str(log_path), '_session_id': 'S1'},
    )

    # 1) task_result incremental log_offset (4 KiB chunks)
    offset = 0
    deltas = []
    while offset < len(raw):
        res = runner.task_result(tmp_path, tid, log_offset=offset, session_id='S1')['task']
        deltas.append(res['log_delta'])
        assert res['next_log_offset'] > offset
        offset = res['next_log_offset']
    joined_delta = ''.join(deltas)
    for forbidden in ('BoundarySecret', '1234567890ABCDEF', secret_basic, secret_env):
        assert forbidden not in joined_delta

    # 2) read_log with explicit 4096-byte windows
    offset = 0
    pages = []
    while offset is not None:
        page = runner.read_log(tmp_path, {'task_id': tid, 'offset': offset, 'length': 4096}, session_id='S1')
        pages.append(page['text'])
        offset = page['next_offset']
    joined_pages = ''.join(pages)
    for forbidden in ('BoundarySecret', '1234567890ABCDEF', secret_basic, secret_env):
        assert forbidden not in joined_pages

    # 3) _public stdout_tail when secret straddles the tail start (size - 4096)
    tail_log_tid = 'python-' + 'c' * 32
    tail_dir = runner._base(tmp_path) / 'tasks' / tail_log_tid
    tail_dir.mkdir(parents=True)
    tail_log = tail_dir / 'stdout.log'
    tail_raw = (b'X' * 500) + b'GITHUB_TOKEN=ghp_' + b'TailBoundarySecret123456789012345\n' + (b'Y' * 4080)
    tail_log.write_bytes(tail_raw)
    runner._write(
        tail_dir / 'task.json',
        {'task_id': tail_log_tid, 'status': 'completed', 'seq': 2, 'log_path': str(tail_log), '_session_id': 'S1'},
    )
    pub = runner.task_result(tmp_path, tail_log_tid, session_id='S1')['task']
    assert 'TailBoundarySecret' not in pub['stdout_tail']
    assert '123456789012345' not in pub['stdout_tail']


def test_p1_7_rejects_symlink_and_reparse_escape_in_task_files(tmp_path):
    """P1-7: task files escaping task_dir via symlink/junction or path traversal must be rejected."""
    tid = 'python-' + 'd' * 32
    task_dir = runner._base(tmp_path) / 'tasks' / tid
    task_dir.mkdir(parents=True)
    runner._write(tmp_path / 'conversation.json', {'sessionId': 'S1'})
    outside = tmp_path / 'outside_secret.txt'
    outside.write_text('TOP_SECRET_DATA', encoding='utf-8')

    # Case 1: log_path pointing outside task_dir
    runner._write(
        task_dir / 'task.json',
        {'task_id': tid, 'status': 'completed', 'seq': 2, 'log_path': str(outside), '_session_id': 'S1'},
    )
    with pytest.raises(ValueError):
        runner.task_result(tmp_path, tid)
    with pytest.raises(ValueError):
        runner.read_log(tmp_path, {'task_id': tid})

    # Case 2: Junction directory inside task_dir redirecting stdout.log outside
    outside_dir = tmp_path / 'outside_dir'
    outside_dir.mkdir()
    (outside_dir / 'stdout.log').write_text('OUTSIDE_LOG', encoding='utf-8')
    linked_sub = task_dir / 'linked'
    assert _make_link_or_junction(outside_dir, linked_sub, is_dir=True)
    runner._write(
        task_dir / 'task.json',
        {'task_id': tid, 'status': 'completed', 'seq': 2, 'log_path': str(linked_sub / 'stdout.log'), '_session_id': 'S1'},
    )
    with pytest.raises(ValueError):
        runner.task_result(tmp_path, tid)
    with pytest.raises(ValueError):
        runner.read_log(tmp_path, {'task_id': tid})

    # Case 3: File symlink for follow_up.json / desktop-1.json (when OS permits file symlinks)
    (task_dir / 'stdout.log').write_text('safe log', encoding='utf-8')
    runner._write(
        task_dir / 'task.json',
        {'task_id': tid, 'status': 'completed', 'seq': 2, 'log_path': str(task_dir / 'stdout.log'), '_session_id': 'S1'},
    )
    fake_follow = tmp_path / 'evil_follow.json'
    fake_follow.write_text(json.dumps({
        'kind': 'project_python', 'op_id': tid, 'session_id': 'S1',
        'intent_revision': 1, 'instruction': 'hi', 'state': 'waiting',
    }), encoding='utf-8')
    if _make_link_or_junction(fake_follow, task_dir / 'follow_up.json', is_dir=False):
        with pytest.raises(ValueError):
            runner._owned(task_dir, 'S1')


def test_p1_8_inspect_image_blocks_sibling_conversations_and_sets_artifact_class(tmp_path):
    """P1-8 & P0-AGENT-1: forbid ../对话-B cross-conversation reads; allow shared assets; set artifact_class."""
    # Layout A: <project>/conversations/对话-A vs <project>/conversations/对话-B
    project = tmp_path / 'proj'
    conv_a = project / 'conversations' / '对话-A'
    conv_b = project / 'conversations' / '对话-B'
    shared = project / 'assets'
    for d in (conv_a, conv_b, shared):
        d.mkdir(parents=True)
    (conv_a / 'conversation.json').write_text(json.dumps({'project': {'rootPath': str(project)}}), encoding='utf-8')
    (conv_b / 'conversation.json').write_text(json.dumps({'project': {'rootPath': str(project)}}), encoding='utf-8')

    own_img = conv_a / 'own.png'
    sibling_img = conv_b / 'private.png'
    shared_img = shared / 'shared_ref.png'
    for img_path in (own_img, sibling_img, shared_img):
        Image.new('RGB', (8, 8), (10, 20, 30)).save(img_path)

    own_res = image_delivery.inspect_image(conv_a, {'path': 'own.png', 'presentation': 'deliverable'})
    assert own_res['artifact_class'] == 'deliverable'
    shared_res = image_delivery.inspect_image(conv_a, {'path': '../../assets/shared_ref.png'})
    assert shared_res['artifact_class'] == 'diagnostic'

    with pytest.raises(ValueError, match='跨会话'):
        image_delivery.inspect_image(conv_a, {'path': '../对话-B/private.png'})
    # Explicit attachment authorization still works
    assert image_delivery.inspect_image(conv_a, {'path': str(sibling_img)}, allowed_paths=[sibling_img])['ok'] is True

    # Layout B: flat <project>/对话-A vs <project>/对话-B
    flat_proj = tmp_path / 'flat_proj'
    flat_a = flat_proj / '对话-A'
    flat_b = flat_proj / '对话-B'
    flat_shared = flat_proj / 'shared'
    for d in (flat_a, flat_b, flat_shared):
        d.mkdir(parents=True)
    (flat_a / 'conversation.json').write_text(json.dumps({'project': {'rootPath': str(flat_proj)}}), encoding='utf-8')
    Image.new('RGB', (8, 8), (40, 50, 60)).save(flat_b / 'secret.png')
    Image.new('RGB', (8, 8), (40, 50, 60)).save(flat_shared / 'ok.png')

    assert image_delivery.inspect_image(flat_a, {'path': '../shared/ok.png'})['ok'] is True
    with pytest.raises(ValueError, match='跨会话'):
        image_delivery.inspect_image(flat_a, {'path': '../对话-B/secret.png'})

    # Verify capture_result and plot_result_curve artifact_class
    cap_deliv = image_delivery.capture_result(conv_a, own_img.read_bytes(), purpose='deliverable')
    assert cap_deliv['artifact_class'] == 'deliverable'
    cap_diag = image_delivery.capture_result(conv_a, own_img.read_bytes(), purpose='diagnostic')
    assert cap_diag['artifact_class'] == 'diagnostic'

    csv_path = conv_a / 'results' / 'data.csv'
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    csv_path.write_text('t,y\n0,1\n1,2\n2,3\n', encoding='utf-8')
    plot_res = curve_plot.plot_result_curve(conv_a, {'source': 'results/data.csv', 'x': 't', 'y': ['y']})
    assert plot_res['artifact_class'] == 'deliverable'


def test_s4_p1_a_d_1024b_overlap_long_jwt_bearer_digest_and_camelcase_tokens(tmp_path):
    """P1-A & P1-D: 1024B overlap redacts 400+ byte JWT/Bearer across 4096B boundaries + Digest & camelCase *Token."""
    assert runner.REDACT_OVERLAP_BYTES == 1024

    tid = 'python-' + 'e' * 32
    task_dir = runner._base(tmp_path) / 'tasks' / tid
    task_dir.mkdir(parents=True)
    runner._write(tmp_path / 'conversation.json', {'sessionId': 'S1'})
    log_path = task_dir / 'stdout.log'

    # 1) 540+ byte JWT straddling byte 4096 (320 bytes before 4096, 220+ bytes after 4096 -> >256B old overlap!)
    jwt_hdr = 'eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCIsImtpZCI6ImtleS0xMjM0NTY3ODkwIn0'
    jwt_pay = 'eyJzdWIiOiJ1c2VyLTEyMzQ1Njc4OTAiLCJyb2xlIjoiYWRtaW4iLCJjbGFpbXMiOi' + ('JLongJwtClaimSegmentX' * 14)
    jwt_sig = 'SigPartStart_' + ('Z9y8X7w6V5u4T3s2R1q0' * 8) + '_SigTailEnd'
    long_jwt = f'{jwt_hdr}.{jwt_pay}.{jwt_sig}'
    assert len(long_jwt) >= 540

    # 2) 480+ byte opaque Bearer token straddling byte 8192 (310 bytes before 8192, 170+ bytes after 8192)
    long_bearer_secret = 'OpaqueBearerHead_' + ('AbCdEfGhIjKlMnOpQrSt1234' * 19) + '_OpaqueBearerTail'
    long_bearer = f'Bearer {long_bearer_secret}'
    assert len(long_bearer) >= 480

    # 3) Multi-parameter Digest header & camelCase *Token entries
    digest_line = (
        'Authorization: Digest username="Mufasa", realm="testrealm", '
        'nonce="dcd98b7102dd2f", qop=auth, response="6629fae49393a05397450978507c4ef1"\n'
    )
    camel_line = (
        'accessToken=camel_acc_secret_111 refreshToken=camel_ref_secret_222 '
        '{"idToken":"camel_id_333","authToken":"camel_auth_444","bridgeToken":"camel_bridge_555",'
        '"sessionToken":"camel_sess_666","bearerToken":"camel_bear_777","apiToken":"camel_api_888",'
        '"clientToken":"camel_cli_999","secretToken":"camel_sec_000"} --bridgeToken cli_bridge_tok_xyz\n'
    )

    # Position long_jwt so 330 bytes sit left of 4096 and >210 bytes sit right of 4096
    prefix_1 = b'P' * (4096 - 330) + b' '
    seg_jwt = (long_jwt + '\n').encode('utf-8')
    assert len(prefix_1) < 4096 < len(prefix_1) + len(seg_jwt)
    assert 4096 - len(prefix_1) > 256  # Strictly exceeds old 256-byte overlap!

    cur_len = len(prefix_1) + len(seg_jwt)
    prefix_2 = b'Q' * (8192 - cur_len - 320) + b' '
    seg_bearer = (long_bearer + '\n' + digest_line + camel_line).encode('utf-8')
    assert cur_len + len(prefix_2) < 8192 < cur_len + len(prefix_2) + len(long_bearer)
    assert 8192 - (cur_len + len(prefix_2)) > 256  # Strictly exceeds old 256-byte overlap!

    raw = prefix_1 + seg_jwt + prefix_2 + seg_bearer + (b'R' * 300)
    log_path.write_bytes(raw)
    runner._write(
        task_dir / 'task.json',
        {'task_id': tid, 'status': 'completed', 'seq': 2, 'log_path': str(log_path), '_session_id': 'S1'},
    )

    forbidden_fragments = (
        jwt_hdr,
        'JLongJwtClaimSegmentX',
        'SigPartStart_',
        '_SigTailEnd',
        'OpaqueBearerHead_',
        'AbCdEfGhIjKlMnOpQrSt1234',
        '_OpaqueBearerTail',
        'Mufasa',
        '6629fae49393a05397450978507c4ef1',
        'camel_acc_secret_111',
        'camel_ref_secret_222',
        'camel_id_333',
        'camel_auth_444',
        'camel_bridge_555',
        'camel_sess_666',
        'camel_bear_777',
        'camel_api_888',
        'camel_cli_999',
        'camel_sec_000',
        'cli_bridge_tok_xyz',
    )

    # Check incremental 4096-byte task_result log_delta polling
    offset = 0
    deltas: list[str] = []
    while offset < len(raw):
        polled = runner.task_result(tmp_path, tid, log_offset=offset, session_id='S1')['task']
        deltas.append(polled['log_delta'])
        offset = polled['next_log_offset']
    full_delta = ''.join(deltas)
    for frag in forbidden_fragments:
        assert frag not in full_delta, f'Leaked {frag!r} across task_result 4096B log_delta chunks'

    # Check explicit 4096-byte read_log pagination
    offset = 0
    pages: list[str] = []
    while offset is not None:
        pg = runner.read_log(tmp_path, {'task_id': tid, 'offset': offset, 'length': 4096}, session_id='S1')
        pages.append(pg['text'])
        offset = pg['next_offset']
    full_pages = ''.join(pages)
    for frag in forbidden_fragments:
        assert frag not in full_pages, f'Leaked {frag!r} across read_log 4096B pages'

    # Check stdout_tail when 540B JWT straddles (size - 4096)
    tail_tid = 'python-' + 'f' * 32
    tail_dir = runner._base(tmp_path) / 'tasks' / tail_tid
    tail_dir.mkdir(parents=True)
    tail_log = tail_dir / 'stdout.log'
    tail_raw = (b'H' * 600) + b' ' + long_jwt.encode('utf-8') + b'\n' + (b'T' * (4096 - 210))
    tail_log.write_bytes(tail_raw)
    runner._write(
        tail_dir / 'task.json',
        {'task_id': tail_tid, 'status': 'completed', 'seq': 2, 'log_path': str(tail_log), '_session_id': 'S1'},
    )
    tail_text = runner.task_result(tmp_path, tail_tid, session_id='S1')['task']['stdout_tail']
    for frag in (jwt_hdr, 'JLongJwtClaimSegmentX', 'SigPartStart_', '_SigTailEnd'):
        assert frag not in tail_text, f'Leaked {frag!r} across stdout_tail boundary'


def test_j2_final_seal_host_digest_escaped_quotes_and_chunk_boundary(tmp_path):
    """J2-补漏 [P1]: host log redaction scrubs Authorization: Digest with escaped quotes \\" including across 4 KiB boundaries."""
    import time

    tid = 'python-' + '9' * 32
    task_dir = runner._base(tmp_path) / 'tasks' / tid
    task_dir.mkdir(parents=True)
    runner._write(tmp_path / 'conversation.json', {'sessionId': 'S1'})
    log_path = task_dir / 'stdout.log'

    digest_plain = 'Authorization: Digest username="Mufasa", realm="a\\"b", qop=auth, response="deadbeef12345678"'
    digest_json = json.dumps({
        'Authorization': 'Digest username="Mufasa", realm="a\\"b", response="cafebabe87654321"',
        'Accept': 'application/json',
    })
    digest_curl = f"curl -H '{digest_plain}' https://solver.internal/api"

    # Place digest_plain right across the 4096-byte boundary so realm="a\"b" sits left and response="..." sits right
    prefix = b'L' * (4096 - 48) + b'\n'
    body = (digest_plain + '\n' + digest_json + '\n' + digest_curl + '\n').encode('utf-8')
    assert len(prefix) < 4096 < len(prefix) + len(digest_plain)
    raw = prefix + body + (b'M' * 256)
    log_path.write_bytes(raw)
    runner._write(
        task_dir / 'task.json',
        {'task_id': tid, 'status': 'completed', 'seq': 2, 'log_path': str(log_path), '_session_id': 'S1'},
    )

    # Verify incremental task_result log_delta
    offset = 0
    deltas: list[str] = []
    while offset < len(raw):
        polled = runner.task_result(tmp_path, tid, log_offset=offset, session_id='S1')['task']
        deltas.append(polled['log_delta'])
        offset = polled['next_log_offset']
    joined_delta = ''.join(deltas)

    # Verify read_log pagination & stdout_tail
    offset = 0
    pages: list[str] = []
    while offset is not None:
        pg = runner.read_log(tmp_path, {'task_id': tid, 'offset': offset, 'length': 4096}, session_id='S1')
        pages.append(pg['text'])
        offset = pg['next_offset']
    joined_pages = ''.join(pages)
    tail_out = runner.task_result(tmp_path, tid, session_id='S1')['task']['stdout_tail']

    for text_out in (joined_delta, joined_pages, tail_out):
        for secret_frag in ('Mufasa', 'deadbeef12345678', 'cafebabe87654321'):
            assert secret_frag not in text_out, f'Leaked {secret_frag!r} in host log output: {text_out!r}'
        assert '"Accept": "application/json"' in text_out
        assert 'https://solver.internal/api' in text_out

    # Linear-time non-backtracking guard on adversarial escaped quotes
    t0 = time.perf_counter()
    adv = 'Authorization: Digest realm="' + (r'\"' * 20000) + '", response="deadbeef12345678"'
    red_adv = runner._redact_windowed_text('', adv, '')
    assert (time.perf_counter() - t0) < 0.25
    assert 'deadbeef12345678' not in red_adv

