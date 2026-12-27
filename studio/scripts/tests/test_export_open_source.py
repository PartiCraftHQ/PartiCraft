"""Unit and integration tests for scripts/export-open-source.py."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest

STUDIO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = STUDIO_ROOT / 'scripts' / 'export-open-source.py'
POLICY_PATH = STUDIO_ROOT / 'contracts' / 'open_source_export_policy.json'

_spec = importlib.util.spec_from_file_location('export_open_source', SCRIPT_PATH)
assert _spec is not None and _spec.loader is not None
exporter = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(exporter)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', '-c', 'core.autocrlf=false', *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding='utf-8',
        check=True,
    )
    return proc.stdout


def _make_mini_repo(tmp_path: Path, files: dict[str, bytes | str]) -> Path:
    repo = tmp_path / 'mini-studio'
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, 'init', '--quiet')
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding='utf-8')
    _git(repo, 'add', '-A')
    _git(repo, 'commit', '--quiet', '-m', 'init')
    return repo


def test_clean_repo_check_and_controlled_export_manifest(tmp_path: Path):
    repo = _make_mini_repo(
        tmp_path,
        {
            'AGENTS.md': '# private governance charter\n',
            'DEVELOPMENT-MANIFEST.json': '{"internal": true}\n',
            'third_party/precision-cad/OCP-Apache-2.0.txt': 'Apache License 2.0\n',
            'packages/demo/src/app.py': 'def hello() -> str:\n    return "ok"\n',
            'services/agent-runtime/legacy.rs': 'const BAD: &str = "phc_' + 'livekey999999999999999";\n',
            '.env.example': 'OPENAI_API_KEY=\n',
        },
    )
    # Untracked .local directory MUST NOT be exported
    local_dir = repo / '.local' / 'runtime'
    local_dir.mkdir(parents=True)
    (local_dir / 'secret.txt').write_text('should never copy', encoding='utf-8')

    check_res = exporter.run_export(source_root=repo, policy_path=POLICY_PATH, scope='all')
    assert check_res['ok'] is True, check_res['findings']
    included_paths = {item['path'] for item in check_res['files']}
    excluded_paths = {item['path'] for item in check_res['excluded']}
    assert 'packages/demo/src/app.py' in included_paths
    assert '.env.example' in excluded_paths
    assert 'third_party/precision-cad/OCP-Apache-2.0.txt' in included_paths
    assert 'AGENTS.md' in excluded_paths
    assert 'DEVELOPMENT-MANIFEST.json' in excluded_paths
    assert 'services/agent-runtime/legacy.rs' in excluded_paths

    out_dir = tmp_path / 'exported'
    export_res = exporter.run_export(source_root=repo, policy_path=POLICY_PATH, scope='all', output_dir=out_dir)
    assert export_res['ok'] is True
    assert (out_dir / 'packages/demo/src/app.py').is_file()
    assert not (out_dir / 'AGENTS.md').exists()
    assert not (out_dir / '.local').exists()
    assert not (out_dir / 'services/agent-runtime').exists()
    manifest = json.loads((out_dir / 'EXPORT_MANIFEST.json').read_text(encoding='utf-8'))
    assert manifest['source_commit'] == export_res['source_commit']
    assert manifest['license_summary']['default_license'] == 'Apache-2.0'
    app_rec = next(item for item in manifest['files'] if item['path'] == 'packages/demo/src/app.py')
    assert app_rec['sha256'] == hashlib.sha256((out_dir / 'packages/demo/src/app.py').read_bytes()).hexdigest()


@pytest.mark.parametrize(
    'filename,payload,expected_scanner',
    [
        # 1. Credentials scanner (high-entropy / production keys, PEM, Authorization)
        ('packages/a/src/key.py', 'KEY = "' + 'sk-' + 'live9xK2mP7qR4vW8zN3bC6fH1jL"\n', 'credentials'),
        ('packages/a/src/key.py', 'KEY = "' + 'AIza' + 'SyC9xK2mP7qR4vW8zN3bC6fH1jL0qW2"\n', 'credentials'),
        ('packages/a/src/key.py', 'KEY = "' + 'ghp_' + '9xK2mP7qR4vW8zN3bC6fH1jL0qW2eR5tY"\n', 'credentials'),
        ('packages/a/src/key.pem', '-----BEGIN ' + 'RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n', 'credentials'),
        ('packages/a/src/auth.txt', 'Authorization' + ': Bearer liveToken9xK2mP7qR4vW8zN3\n', 'credentials'),
        ('packages/a/src/auth.txt', 'Authorization' + ': Basic cHJvZF91c2VyOnByb2RfcGFzc3dvcmQ=\n', 'credentials'),
        # 2. Generic machine paths, including escaped Windows literals
        ('packages/a/src/cfg.py', 'P = r"F:\\' + 'PartiCraft-build\\x"\n', 'internal_paths'),
        ('packages/a/src/cfg.py', 'P = r"D:\\\\' + 'Users\\\\dev.name-1\\\\work"\n', 'internal_paths'),
        ('packages/a/src/cfg.py', 'P = "F:/' + '_pc_' + 'tmp/scratch"\n', 'internal_paths'),
        ('packages/a/src/cfg.py', 'P = r"C:\\' + 'Users\\' + 'developer\\work"\n', 'internal_paths'),
        ('packages/a/src/cfg.py', 'P = "' + '/Users/' + 'developer/work"\n', 'internal_paths'),
        # 3. Closed solver private imports (AST)
        ('packages/a/src/bridge.py', 'import coupled_solver\n', 'closed_solver_imports'),
        ('packages/a/src/bridge.py', 'from mpmgpu.kernel import run\n', 'closed_solver_imports'),
        ('packages/a/tests/test_bad.py', 'import mpmgpu\n', 'closed_solver_imports'),
        # 4. Telemetry content capture & PostHog keys
        (
            'services/a/src/otel.py',
            'ENV = {"' + 'OTEL_INSTRUMENTATION_GENAI_' + 'CAPTURE_MESSAGE_CONTENT": "true"}\n',
            'telemetry_capture',
        ),
        (
            'services/a/src/otel.py',
            'flag = os.getenv("' + 'OTEL_INSTRUMENTATION_GENAI_' + 'CAPTURE_MESSAGE_CONTENT")\n',
            'telemetry_capture',
        ),
        ('services/a/src/ph.py', 'KEY = "' + 'phc_' + '9xK2mP7qR4vW8zN3bC6fH1jL"\n', 'telemetry_capture'),
    ],
)
def test_all_five_scanners_hard_block_violations(tmp_path: Path, filename: str, payload: bytes | str, expected_scanner: str):
    repo = _make_mini_repo(tmp_path, {filename: payload})
    res = exporter.run_export(source_root=repo, policy_path=POLICY_PATH, scope='all')
    assert res['ok'] is False
    scanners = {item['scanner'] for item in res['findings']}
    assert expected_scanner in scanners, f'Expected {expected_scanner} in {res["findings"]}'

    # Export with --output MUST NOT write files when findings exist
    out_dir = tmp_path / 'blocked-export'
    blocked = exporter.run_export(source_root=repo, policy_path=POLICY_PATH, scope='all', output_dir=out_dir)
    assert blocked['ok'] is False
    assert not out_dir.exists()


def test_unauthorized_large_binary_is_hard_blocked(tmp_path: Path):
    repo = _make_mini_repo(tmp_path, {'examples/huge.bin': b'\x00\x01\x02\x03' * 1_500_000})
    res = exporter.run_export(source_root=repo, policy_path=POLICY_PATH, scope='all')
    assert res['ok'] is False
    assert any(
        item['scanner'] == 'binaries_and_bytecode' and item['rule'] == 'unauthorized_large_binary'
        for item in res['findings']
    )


@pytest.mark.parametrize('ext', ['.pyd', '.map', '.exe', '.dll', '.so', '.dylib', '.pfx', '.p12', '.key', '.pem'])
def test_forbidden_binary_extension_hard_blocks_even_if_policy_allows_path(tmp_path: Path, ext: str):
    policy = exporter.load_policy(POLICY_PATH)
    policy['excluded_globs'] = {}
    custom_policy = tmp_path / 'policy.json'
    custom_policy.write_text(json.dumps(policy), encoding='utf-8')
    repo = _make_mini_repo(tmp_path / f'repo_{ext.lstrip(".")}', {f'packages/a/native{ext}': b'MZ\x00\x00'})
    res = exporter.run_export(source_root=repo, policy_path=custom_policy, scope='all')
    assert res['ok'] is False
    assert any(item['scanner'] == 'binaries_and_bytecode' and item['rule'] == 'forbidden_extension' for item in res['findings'])


def test_p0_1_multibyte_utf8_straddling_8192_boundary_is_fully_scanned(tmp_path: Path):
    # Place a 3-byte UTF-8 Chinese character ('中' == b'\xe4\xb8\xad') across byte indices 8191..8193
    # so raw[:8192] ends mid-codepoint with single lead byte 0xe4.
    line_chunk = b'# ' + (b'x' * 76) + b'\n'  # 79 bytes per comment line
    repeat_count = 8191 // len(line_chunk)
    prefix = line_chunk * repeat_count
    rem = 8191 - len(prefix)
    assert rem >= 3
    prefix += b'# ' + (b'y' * (rem - 2))
    assert len(prefix) == 8191

    cjk_char = '中'.encode('utf-8')
    assert len(cjk_char) == 3
    padding_after = b'z' * 900 + b'\n'
    high_entropy_key = 'KEY = "' + 'sk-proj-' + '9xK2mP7qR4vW8zN3bC6fH1jL5tY0uI"\n'
    closed_import = 'import coupled_solver\n'
    raw = prefix + cjk_char + padding_after + high_entropy_key.encode('utf-8') + closed_import.encode('utf-8')

    # Verify exact boundary alignment: bytes 8191..8193 are the 3 bytes of '中', and payload is past offset 9000.
    assert raw[8191:8194] == cjk_char
    with pytest.raises(UnicodeDecodeError):
        raw[:8192].decode('utf-8')
    assert raw.index(b'sk-proj-') > 9000
    assert raw.index(b'import coupled_solver') > 9000

    repo = _make_mini_repo(tmp_path, {'packages/demo/src/straddle.py': raw})
    res = exporter.run_export(source_root=repo, policy_path=POLICY_PATH, scope='all')
    assert res['ok'] is False
    rules = {(f['scanner'], f['rule']) for f in res['findings']}
    assert ('credentials', 'openai_or_anthropic_key') in rules, res['findings']
    assert ('closed_solver_imports', 'forbidden_import') in rules, res['findings']
    assert ('binary_or_encoding', 'invalid_utf8_text') not in rules


def test_p0_1_invalid_utf8_or_nul_in_known_text_file_hard_blocks_and_never_skips_scan(tmp_path: Path):
    leaked_key = 'KEY = "' + 'sk-proj-' + '9xK2mP7qR4vW8zN3bC6fH1jL5tY0uI"\n'
    nul_py = b'# header\x00with nul\n' + leaked_key.encode('utf-8') + b'import coupled_solver\n'
    bad_utf8_md = b'# invalid \xff\xfe byte sequence\n' + leaked_key.encode('utf-8')

    repo = _make_mini_repo(
        tmp_path,
        {
            'packages/demo/src/with_nul.py': nul_py,
            'packages/demo/README.md': bad_utf8_md,
        },
    )
    res = exporter.run_export(source_root=repo, policy_path=POLICY_PATH, scope='all')
    assert res['ok'] is False
    by_path: dict[str, set[tuple[str, str]]] = {}
    for item in res['findings']:
        by_path.setdefault(item['path'], set()).add((item['scanner'], item['rule']))

    assert ('binary_or_encoding', 'invalid_utf8_text') in by_path['packages/demo/src/with_nul.py']
    assert ('credentials', 'openai_or_anthropic_key') in by_path['packages/demo/src/with_nul.py']
    assert ('closed_solver_imports', 'forbidden_import') in by_path['packages/demo/src/with_nul.py']

    assert ('binary_or_encoding', 'invalid_utf8_text') in by_path['packages/demo/README.md']
    assert ('credentials', 'openai_or_anthropic_key') in by_path['packages/demo/README.md']


def test_p0_2_test_files_do_not_exempt_real_keys_merely_from_test_or_secret_variable_names(tmp_path: Path):
    leak_body = (
        'test_secret = "' + 'sk-proj-' + '9xK2mP7qR4vW8zN3bC6fH1jL5tY0uI"\n'
        'test_ph = "' + 'phc_' + '9xK2mP7qR4vW8zN3bC6fH1jL5tY0uI"\n'
    )
    repo = _make_mini_repo(tmp_path / 'neg', {'tests/test_leak.py': leak_body})
    res = exporter.run_export(source_root=repo, policy_path=POLICY_PATH, scope='all')
    assert res['ok'] is False
    cred_findings = [f for f in res['findings'] if f['scanner'] == 'credentials']
    assert len(cred_findings) == 2, res['findings']
    assert {f['rule'] for f in cred_findings} == {'openai_or_anthropic_key', 'posthog_key'}
    assert {f['line'] for f in cred_findings} == {1, 2}

    # Explicit synthetic placeholder in matched_text or explicit `# export-gate: synthetic-fixture` in tests/ passes default check,
    # while `# export-gate: synthetic-fixture` in production code is NEVER exempted.
    pem_line = 'PEM = "-----BEGIN ' + 'RSA PRIVATE KEY-----"  # export-gate: synthetic-fixture\n'
    synthetic_key = 'K = "' + 'sk-proj-' + 'dummy1234567890abcdef"\n'
    repo_ok = _make_mini_repo(
        tmp_path / 'pos',
        {
            'tests/test_redaction_fixture.py': pem_line + synthetic_key,
        },
    )
    res_ok = exporter.run_export(source_root=repo_ok, policy_path=POLICY_PATH, scope='all')
    assert res_ok['ok'] is True, res_ok['findings']

    res_strict = exporter.run_export(source_root=repo_ok, policy_path=POLICY_PATH, scope='all', strict_tests=True)
    assert res_strict['ok'] is False

    repo_prod_comment = _make_mini_repo(
        tmp_path / 'prod_abuse',
        {'packages/a/src/prod.py': pem_line},
    )
    res_prod = exporter.run_export(source_root=repo_prod_comment, policy_path=POLICY_PATH, scope='all')
    assert res_prod['ok'] is False
    assert any(f['scanner'] == 'credentials' and f['rule'] == 'pem_private_key' for f in res_prod['findings'])


def test_p0_3_policy_casefold_exclusions_and_nested_agent_charter_globs():
    policy = exporter.load_policy(POLICY_PATH)
    for excluded_rel in (
        'CODEX_SETUP.md',
        'codex_setup.md',
        'scripts/hub024_host_evidence.md',
        'SCRIPTS/HUB024_HOST_EVIDENCE.MD',
        'docs/hub024_studio_playback.md',
        'docs/agent-tool-acceptance.md',
        'docs/next-work-plan.md',
        'DOCS/NEXT-WORK-PLAN.MD',
        'AGENTS.md',
        'apps/studio/AGENTS.md',
        'packages/AGENTS.md',
        'packages/sub/CLAUDE.md',
        'GEMINI.md',
        'services/particraft-agent/GEMINI.md',
    ):
        inc, _reason = exporter.classify_path(excluded_rel, policy)
        assert inc is False, f'Expected {excluded_rel} to be excluded'


def _create_dir_link_or_junction(target: Path, link_path: Path) -> None:
    import os

    if os.name == 'nt':
        import _winapi

        _winapi.CreateJunction(str(target), str(link_path))
    else:
        link_path.symlink_to(target, target_is_directory=True)


def test_p1_1_intermediate_reparse_point_and_output_path_escape_are_blocked(tmp_path: Path):
    import os
    import shutil

    outside = tmp_path / 'outside_secret_dir'
    outside.mkdir()
    (outside / 'mod.py').write_text('X = 1\n', encoding='utf-8')

    repo = _make_mini_repo(
        tmp_path,
        {
            'packages/linked_pkg/mod.py': 'X = 1\n',
        },
    )
    # Replace intermediate directory packages/linked_pkg with a junction/symlink escaping source_root!
    linked_dir = repo / 'packages' / 'linked_pkg'
    shutil.rmtree(linked_dir)
    _create_dir_link_or_junction(outside, linked_dir)
    try:
        res = exporter.run_export(source_root=repo, policy_path=POLICY_PATH, scope='all')
        assert res['ok'] is False
        assert any(
            f['scanner'] == 'binaries_and_bytecode' and f['rule'] in ('symlink_or_reparse_point', 'path_escape')
            for f in res['findings']
        ), res['findings']

        out_dir = tmp_path / 'blocked_out'
        out_res = exporter.run_export(source_root=repo, policy_path=POLICY_PATH, scope='all', output_dir=out_dir)
        assert out_res['ok'] is False
        assert not out_dir.exists()
    finally:
        linked_dir.rmdir() if os.name == 'nt' else linked_dir.unlink()

    # Validate _copy_verified_export_file rejects path traversal, absolute paths, and target parent reparse points
    clean_repo = _make_mini_repo(tmp_path / 'clean_src', {'packages/ok/app.py': 'A = 1\n'})
    export_target = tmp_path / 'clean_dst'
    export_target.mkdir()
    for bad_rel in ('../escape.py', 'packages/../../escape.py', '/abs/path.py', 'C:/abs/path.py', r'packages\ok\app.py'):
        with pytest.raises(ValueError):
            exporter._copy_verified_export_file(clean_repo, export_target, bad_rel)

    # Plant a junction inside export_target/packages -> outside
    planted_parent = export_target / 'packages'
    _create_dir_link_or_junction(outside, planted_parent)
    try:
        with pytest.raises(ValueError, match='Refusing to traverse|escaped'):
            exporter._copy_verified_export_file(clean_repo, export_target, 'packages/ok/app.py')
        assert not (outside / 'ok' / 'app.py').exists()
    finally:
        planted_parent.rmdir() if os.name == 'nt' else planted_parent.unlink()


def test_p1_2_third_party_notice_html_and_dependencies_have_zero_dead_links_or_retired_entries():
    tp_dir = STUDIO_ROOT / 'third_party'
    retired_files = (
        'third_party/NOTICE.html',
        'third_party/dependencies.json',
        'third_party/upstream.json',
        'third_party/agent-runtime/LICENSE',
    )
    for rel_path in retired_files:
        assert not (STUDIO_ROOT / rel_path).exists(), f'Retired third-party file must be removed: {rel_path}'
    assert not (tp_dir / 'agent-runtime').exists(), 'Retired third_party/agent-runtime directory must be removed'

    res = exporter.run_export(source_root=STUDIO_ROOT, policy_path=POLICY_PATH, scope='host')
    assert res['ok'] is True, f'Unexpected host-scope export gate findings: {res["findings"]}'
    exported_set = {item['path'] for item in res['files']}

    for rel_path in retired_files:
        assert rel_path not in exported_set, f'Retired third-party file must not be in host export: {rel_path}'

    active_notices = (
        'third_party/precision-cad/OCP-Apache-2.0.txt',
        'third_party/precision-cad/OCCT-LGPL-2.1.txt',
        'third_party/precision-cad/OCCT-LGPL-exception.txt',
        'third_party/FFmpeg.md',
    )
    for rel_path in active_notices:
        assert (STUDIO_ROOT / rel_path).is_file(), f'Missing active third-party notice: {rel_path}'
        assert rel_path in exported_set, f'Active third-party notice missing from host export: {rel_path}'

    gmsh_license = 'third_party/precision-cad/Gmsh-LICENSE.txt'
    assert gmsh_license in exported_set
    assert b'GNU General Public License' in (STUDIO_ROOT / gmsh_license).read_bytes()

    forbidden_token = ('goo' + 'se').casefold()
    token_hits: list[str] = []
    for item in res['files']:
        rel_path = item['path']
        if forbidden_token in rel_path.casefold():
            token_hits.append(f'path:{rel_path}')
        raw = (STUDIO_ROOT / rel_path).read_bytes()
        if b'\x00' in raw[:8192]:
            continue
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            continue
        if forbidden_token in text.casefold():
            token_hits.append(f'content:{rel_path}')
    assert token_hits == [], f'Forbidden retired upstream token found in host export: {token_hits}'


def test_real_repository_host_scope_passes_with_zero_findings():
    res = exporter.run_export(source_root=STUDIO_ROOT, policy_path=POLICY_PATH, scope='host')
    assert res['ok'] is True, f'Unexpected host-scope export gate findings: {res["findings"]}'
    assert res['summary']['finding_count'] == 0
    assert res['summary']['included_count'] > 50
    present = res['license_summary']['upstream_notices_present']
    assert 'third_party/precision-cad/OCP-Apache-2.0.txt' in present
    assert 'third_party/precision-cad/OCCT-LGPL-2.1.txt' in present
    assert 'third_party/precision-cad/OCCT-LGPL-exception.txt' in present


@pytest.mark.parametrize('strict', [False, True])
def test_numbered_relative_paths_are_blocked_by_default(tmp_path, monkeypatch, strict):
    monkeypatch.delenv('PARTICRAFT_INTERNAL_DENY_PATTERNS', raising=False)
    paths = [f'../0{index}_示例目录_SampleDir/file.txt' for index in range(6)]
    repo = _make_mini_repo(tmp_path, {'packages/demo/tests/paths.txt': '\n'.join(paths)})
    result = exporter.run_export(source_root=repo, scope='host', strict_tests=strict)
    assert not result['ok']
    assert [f['rule'] for f in result['findings']] == ['numbered_project_dir'] * len(paths)


def test_ci_path_patterns_are_optional_and_private(tmp_path, monkeypatch):
    repo = _make_mini_repo(tmp_path, {'packages/demo/note.txt': 'internal-sample-42'})
    key = 'PARTICRAFT_INTERNAL_DENY_PATTERNS'
    monkeypatch.delenv(key, raising=False)
    assert exporter.run_export(source_root=repo)['ok']
    monkeypatch.setenv(key, 'other-pattern\ninternal-sample-[0-9]+')
    result = exporter.run_export(source_root=repo)
    assert [f['rule'] for f in result['findings']] == ['ci_deny_2']
    assert 'internal-sample' not in json.dumps(result)
    monkeypatch.setenv(key, '(')
    with pytest.raises(ValueError, match=key):
        exporter.run_export(source_root=repo)


@pytest.mark.parametrize('name', [
    'session.DB', 'test.sqlite3', 'db.sqlite-wal', 'data.SQLite-shm', 'Auth.json',
    'auth-cache.JSON', 'saved-oAuth-token.json', '.env', '.env.dev', '.env.example.old',
])
def test_runtime_and_source_exclude_private_files_at_any_depth(name):
    spec = importlib.util.spec_from_file_location('runtime_assets', STUDIO_ROOT / 'scripts/portable_runtime_assets.py')
    assets = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(assets)
    policy = exporter.load_policy()
    for prefix in ('', 'packages/a/data/'):
        assert not exporter.classify_path(prefix + name, policy)[0]
    assert exporter.classify_path('packages/a/data/.env.example', policy)[0]
    assert assets.private_runtime_file(name)
    assert not assets.private_runtime_file('.env.example')
