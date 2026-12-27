"""Controlled open-source export and zero-leak preflight gate for frontend-studio.

Supports:
  - `--check` (read-only in-memory scan of Git-tracked candidate export files; zero disk copies)
  - `--output <target_dir>` (export clean open-source tree to an empty target directory + EXPORT_MANIFEST.json)
  - `--scope all|host` (`all` scans entire frontend-studio; `host` scopes to packages/services/adapters/contracts/examples/third_party/scripts)

Hard-blocking scanners (exit non-zero on any finding):
  1. credentials          - API keys (sk- / phc_ / AIza / ghp_ / github_pat_), PEM private keys, Basic & Bearer tokens
  2. internal_paths       - Private monorepo / developer machine path literals
  3. closed_solver_imports - Python AST check for closed-source solver imports (coupled_solver / mpmgpu, plus prod mpm/simhub/agent_interface)
  4. telemetry_capture    - Hardcoded GenAI message-content telemetry enablement or PostHog keys
  5. binaries_and_bytecode - Forbidden binary/bytecode/sqlite files, reparse points/symlinks, or unauthorized binaries > 5 MiB
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from datetime import datetime, timezone
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY_PATH = ROOT / 'contracts' / 'open_source_export_policy.json'

# Additional CI-only regular expressions, one per line. Never export the rules.
def _internal_path_patterns():
    yield 'win_dev_user_path', re.compile(r'[A-Za-z]:[\\/]+Users[\\/]+[\w.-]+[\\/]', re.I)
    yield 'win_project_path', re.compile(r'(?<!\w)[A-Za-z]:[\\/]+PartiCraft[^\\/\s]*[\\/]', re.I)
    yield 'posix_dev_user_path', re.compile(r'(?<!:)/Users/[\w.-]+/', re.I)
    yield 'dev_scratch_tmp_dir', re.compile(r'_pc' + r'_tmp', re.I)
    yield 'numbered_project_dir', re.compile(r'\b0[0-5]_[一-鿿]{2,16}_[A-Z][A-Za-z]{2,24}\b')
    for index, pattern in enumerate(os.environ.get('PARTICRAFT_INTERNAL_DENY_PATTERNS', '').splitlines(), 1):
        if pattern.strip():
            try:
                yield f'ci_deny_{index}', re.compile(pattern)
            except re.error:
                raise ValueError(f'Invalid PARTICRAFT_INTERNAL_DENY_PATTERNS rule on line {index}') from None


_CREDENTIAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ('openai_or_anthropic_key', re.compile(r'\bsk-(?:proj-|ant-api\d+-)?[A-Za-z0-9_-]{16,}\b')),
    ('posthog_key', re.compile(r'\bphc_[A-Za-z0-9]{16,}\b')),
    ('google_api_key', re.compile(r'\bAIza[0-9A-Za-z_-]{20,}\b')),
    ('github_token', re.compile(r'\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b')),
    ('pem_private_key', re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----')),
    ('http_auth_token', re.compile(r'\bAuthorization\s*[:=]\s*(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{12,}', re.IGNORECASE)),
)

_GENAI_CAPTURE_KEY = 'OTEL_INSTRUMENTATION_GENAI_' + 'CAPTURE_MESSAGE_CONTENT'
_TELEMETRY_CAPTURE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        'otel_genai_capture_enabled',
        re.compile(
            re.escape(_GENAI_CAPTURE_KEY)
            + r'''['"]?\s*(?:[:=]|,)\s*['"]?(?:1|true|yes|on|content_only|experimental)\b''',
            re.IGNORECASE,
        ),
    ),
    (
        'otel_genai_capture_read',
        re.compile(
            r'''(?:os\.environ(?:\.get)?|os\.getenv|process\.env|env::var)\s*(?:\[|\(|\.)\s*['"]?'''
            + re.escape(_GENAI_CAPTURE_KEY),
            re.IGNORECASE,
        ),
    ),
    ('posthog_project_key', re.compile(r'\bphc_[A-Za-z0-9]{16,}\b')),
)

_SYNTHETIC_TEST_MARKERS = (
    'dummy',
    'fake',
    'placeholder',
    'synthetic',
    'must-redact',
    'redacted',
    '123456',
    'abcdef',
    '000000',
    '999999',
    'xxxxxx',
    'aaaaaa',
)

_SYNTHETIC_FIXTURE_COMMENT_RE = re.compile(r'(?:#|//)\s*export-gate:\s*synthetic-fixture\s*$')

_NON_CREDENTIAL_SK_PREFIXES = (
    'sk-screen-',
)

_KNOWN_TEXT_EXTENSIONS = (
    '.py',
    '.ts',
    '.tsx',
    '.js',
    '.cjs',
    '.mjs',
    '.json',
    '.md',
    '.ps1',
    '.yaml',
    '.yml',
    '.toml',
    '.sh',
    '.cmd',
    '.bat',
    '.css',
    '.html',
    '.htm',
    '.xml',
    '.svg',
    '.txt',
    '.ini',
    '.cfg',
    '.lock',
    '.gitignore',
    '.gitattributes',
    '.example',
)

_KNOWN_TEXT_FILENAMES = frozenset({'license', 'notice'})


def _is_known_text_path(lower_name: str) -> bool:
    return lower_name in _KNOWN_TEXT_FILENAMES or any(lower_name.endswith(ext) for ext in _KNOWN_TEXT_EXTENSIONS)


def _is_link_or_reparse(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        st = path.lstat()
        attrs = getattr(st, 'st_file_attributes', 0)
        return bool(attrs & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))
    except OSError:
        return False


def _validate_relative_export_path(rel_path: str) -> tuple[str, ...]:
    if not isinstance(rel_path, str) or not rel_path or '\\' in rel_path or ':' in rel_path:
        raise ValueError(f'Invalid export relative path: {rel_path!r}')
    posix = PurePosixPath(rel_path)
    if posix.is_absolute() or Path(rel_path).is_absolute():
        raise ValueError(f'Absolute export path is forbidden: {rel_path!r}')
    parts = posix.parts
    if not parts or any(part in ('', '.', '..') for part in parts):
        raise ValueError(f'Parent traversal or empty path segment is forbidden: {rel_path!r}')
    return parts


def _find_reparse_ancestor(path: Path, stop_root: Path) -> Path | None:
    """Walk parent directories from path upward to stop_root (excluding stop_root itself)."""
    stop_abs = Path(os.path.abspath(stop_root))
    cur = Path(os.path.abspath(path)).parent
    while cur != stop_abs:
        if len(cur.parts) <= len(stop_abs.parts):
            break
        if _is_link_or_reparse(cur):
            return cur
        cur = cur.parent
    return None


def _is_test_file(rel_posix: str) -> bool:
    parts = [p.casefold() for p in PurePosixPath(rel_posix).parts]
    name = parts[-1] if parts else ''
    return (
        'tests' in parts
        or '__tests__' in parts
        or name.startswith('test_')
        or '.test.' in name
        or '.spec.' in name
    )


def _is_synthetic_redaction_fixture(rel_posix: str, matched_text: str, line_text: str) -> bool:
    if not _is_test_file(rel_posix):
        return False
    lowered_match = matched_text.casefold()
    if any(marker in lowered_match for marker in _SYNTHETIC_TEST_MARKERS):
        return True
    return bool(_SYNTHETIC_FIXTURE_COMMENT_RE.search(line_text))


def _looks_binary(data: bytes) -> bool:
    if not data:
        return False
    if b'\x00' in data[:8192]:
        return True
    try:
        data.decode('utf-8')
        return False
    except UnicodeDecodeError:
        return True


def load_policy(policy_path: Path | None = None) -> dict[str, Any]:
    path = DEFAULT_POLICY_PATH if policy_path is None else Path(policy_path)
    policy = json.loads(path.read_text(encoding='utf-8-sig'))
    if policy.get('schema_version') != 1:
        raise ValueError(f'Unsupported open_source_export_policy schema_version: {policy.get("schema_version")!r}')
    return policy


def _git_command(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ['git', '-c', 'core.quotepath=false', *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    if proc.returncode != 0:
        raise RuntimeError(f'git {" ".join(args)} failed ({proc.returncode}): {proc.stderr.strip()}')
    return proc.stdout


def list_git_tracked_files(source_root: Path) -> tuple[str, list[str]]:
    """Return (commit_sha, sorted studio-relative POSIX paths) for Git-tracked files under source_root."""
    resolved = source_root.resolve()
    git_top = Path(_git_command(resolved, 'rev-parse', '--show-toplevel').strip()).resolve()
    commit_sha = _git_command(resolved, 'rev-parse', 'HEAD').strip()
    try:
        rel_prefix = resolved.relative_to(git_top).as_posix()
    except ValueError as exc:
        raise RuntimeError(f'source_root {resolved} is not inside Git top-level {git_top}') from exc

    if rel_prefix == '.':
        raw = _git_command(git_top, 'ls-files', '-z')
        prefix_slash = ''
    else:
        raw = _git_command(git_top, 'ls-files', '-z', '--', rel_prefix)
        prefix_slash = rel_prefix.rstrip('/') + '/'

    tracked: list[str] = []
    for entry in raw.split('\0'):
        if not entry:
            continue
        if prefix_slash:
            if not entry.startswith(prefix_slash):
                continue
            rel = entry[len(prefix_slash):]
        else:
            rel = entry
        if rel:
            tracked.append(rel)
    tracked.sort()
    return commit_sha, tracked


def classify_path(rel_posix: str, policy: dict[str, Any]) -> tuple[bool, str]:
    """Return (included, reason) for a studio-relative POSIX path."""
    lower = rel_posix.casefold()
    exact: dict[str, str] = policy.get('excluded_exact_paths', {})
    for exact_path, reason in exact.items():
        if lower == exact_path.casefold():
            return False, f'excluded_exact: {reason}'

    prefixes: dict[str, str] = policy.get('excluded_prefixes', {})
    for prefix, reason in prefixes.items():
        if lower.startswith(prefix.casefold()):
            return False, f'excluded_prefix({prefix}): {reason}'

    path_obj = PurePosixPath(rel_posix)
    name_lower = path_obj.name.casefold()
    globs: dict[str, str] = policy.get('excluded_globs', {})
    for pattern, reason in globs.items():
        pat_lower = pattern.casefold()
        if pat_lower == '**/.env.*' and path_obj.name == '.env.example':
            continue
        if fnmatch.fnmatchcase(lower, pat_lower) or fnmatch.fnmatchcase(name_lower, pat_lower):
            return False, f'excluded_glob({pattern}): {reason}'
        if pat_lower.startswith('**/'):
            tail_pat = pat_lower[3:]
            if tail_pat and not tail_pat.endswith('/**'):
                if fnmatch.fnmatchcase(lower, tail_pat) or fnmatch.fnmatchcase(name_lower, tail_pat):
                    return False, f'excluded_glob({pattern}): {reason}'
        # Also test parent directory components for **/dir/** globs
        if pat_lower.startswith('**/') and pat_lower.endswith('/**'):
            mid = pat_lower[3:-3]
            if mid in [part.casefold() for part in path_obj.parts[:-1]]:
                return False, f'excluded_glob({pattern}): {reason}'

    return True, 'included_public_source'


def _in_scope(rel_posix: str, scope: str, policy: dict[str, Any]) -> bool:
    if scope == 'all':
        return True
    if scope == 'host':
        host_prefixes = tuple(policy.get('host_scope_prefixes', ()))
        return any(rel_posix.startswith(prefix) for prefix in host_prefixes)
    raise ValueError(f'Unsupported scope: {scope!r}')


def scan_file(
    rel_posix: str,
    abs_path: Path,
    policy: dict[str, Any],
    *,
    strict_tests: bool = False,
    source_root: Path | None = None,
) -> tuple[list[dict[str, Any]], bytes | None]:
    """Run all hard-blocking scanners on a candidate export file."""
    findings: list[dict[str, Any]] = []

    def add(scanner: str, rule: str, detail: str, *, line: int | None = None) -> None:
        item: dict[str, Any] = {
            'scanner': scanner,
            'rule': rule,
            'path': rel_posix,
            'detail': detail,
        }
        if line is not None:
            item['line'] = line
        findings.append(item)

    try:
        _validate_relative_export_path(rel_posix)
    except ValueError as exc:
        add('binaries_and_bytecode', 'path_escape', str(exc))
        return findings, None

    # 5a. Symlink / NTFS reparse point & ancestor containment check
    if _is_link_or_reparse(abs_path):
        add('binaries_and_bytecode', 'symlink_or_reparse_point', 'Refusing to export symlink or Windows reparse point')
        return findings, None
    if source_root is not None:
        reparse_parent = _find_reparse_ancestor(abs_path, source_root)
        if reparse_parent is not None:
            add(
                'binaries_and_bytecode',
                'symlink_or_reparse_point',
                f'Refusing to export through symlink or Windows reparse point directory: {reparse_parent.name}',
            )
            return findings, None
        try:
            contained = abs_path.resolve().is_relative_to(source_root.resolve())
        except OSError:
            contained = False
        if not contained:
            add('binaries_and_bytecode', 'path_escape', 'Resolved candidate path escapes source_root')
            return findings, None
    if not abs_path.is_file():
        add('binaries_and_bytecode', 'missing_or_non_file', 'Tracked path does not exist as a regular file on disk')
        return findings, None

    # 5b. Forbidden binary / bytecode / sqlite extensions
    lower_name = abs_path.name.casefold()
    forbidden_exts = tuple(ext.casefold() for ext in policy.get('forbidden_export_extensions', ()))
    if any(lower_name.endswith(ext) for ext in forbidden_exts):
        add('binaries_and_bytecode', 'forbidden_extension', f'Forbidden extension in export candidate: {abs_path.name}')

    data = abs_path.read_bytes()
    size = len(data)
    max_binary_bytes = int(policy.get('max_binary_bytes', 5 * 1024 * 1024))
    authorized_large = set(policy.get('authorized_large_binaries', ()))

    if _is_known_text_path(lower_name):
        has_nul = b'\x00' in data
        try:
            decoded_text = data.decode('utf-8')
            valid_utf8 = True
        except UnicodeDecodeError:
            decoded_text = data.decode('utf-8', errors='replace')
            valid_utf8 = False
        if has_nul or not valid_utf8:
            add(
                'binary_or_encoding',
                'invalid_utf8_text',
                'Known text/source file contains NUL bytes or invalid UTF-8 sequence',
            )
        text = decoded_text.replace('\x00', '') if has_nul else decoded_text
    else:
        is_binary = False
        text = ''
        if b'\x00' in data[:8192]:
            is_binary = True
        else:
            try:
                text = data.decode('utf-8')
            except UnicodeDecodeError:
                is_binary = True
        if is_binary and size > max_binary_bytes and rel_posix not in authorized_large:
            add(
                'binaries_and_bytecode',
                'unauthorized_large_binary',
                f'Binary file size {size} bytes exceeds limit {max_binary_bytes} bytes',
            )
        if is_binary:
            return findings, data

    lines = text.splitlines()
    allow_test_fixtures = bool(policy.get('allow_synthetic_redaction_fixtures_in_tests', True)) and not strict_tests

    # 1. Sensitive credentials
    for line_no, line_text in enumerate(lines, start=1):
        for rule_name, pattern in _CREDENTIAL_PATTERNS:
            for match in pattern.finditer(line_text):
                matched = match.group(0)
                if rule_name == 'openai_or_anthropic_key' and matched.casefold().startswith(_NON_CREDENTIAL_SK_PREFIXES):
                    continue
                if allow_test_fixtures and _is_synthetic_redaction_fixture(rel_posix, matched, line_text):
                    continue
                preview = matched[:8] + '...[REDACTED]' if len(matched) > 10 else '[REDACTED]'
                add('credentials', rule_name, f'Potential credential pattern detected ({preview})', line=line_no)

    # 2. Internal monorepo & developer-machine path literals
    path_patterns = tuple(_internal_path_patterns())
    for line_no, line_text in enumerate(lines, start=1):
        for rule_name, pattern in path_patterns:
            if pattern.search(line_text):
                add('internal_paths', rule_name, f'Internal monorepo or dev-machine path literal detected ({rule_name})', line=line_no)

    # 3. Closed-source solver private imports (Python AST)
    if lower_name.endswith('.py'):
        forbidden_all = set(policy.get('closed_solver_forbidden_imports_all', ('coupled_solver', 'mpmgpu')))
        forbidden_prod = set(
            policy.get(
                'closed_solver_forbidden_imports_prod',
                ('coupled_solver', 'mpmgpu', 'mpm', 'simhub', 'agent_interface'),
            )
        )
        active_forbidden = forbidden_all if _is_test_file(rel_posix) else forbidden_prod
        try:
            tree = ast.parse(text.lstrip('\ufeff'), filename=rel_posix)
        except SyntaxError as exc:
            add('closed_solver_imports', 'python_syntax_error', f'Failed to parse Python AST: {exc.msg}', line=exc.lineno)
        else:
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split('.', 1)[0]
                        if top in active_forbidden:
                            add(
                                'closed_solver_imports',
                                'forbidden_import',
                                f'Forbidden closed-source import: import {alias.name}',
                                line=node.lineno,
                            )
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top = node.module.split('.', 1)[0]
                    if top in active_forbidden:
                        add(
                            'closed_solver_imports',
                            'forbidden_import',
                            f'Forbidden closed-source import: from {node.module}',
                            line=node.lineno,
                        )

    # 4. Telemetry content capture & PostHog key check
    for line_no, line_text in enumerate(lines, start=1):
        for rule_name, pattern in _TELEMETRY_CAPTURE_PATTERNS:
            for match in pattern.finditer(line_text):
                matched = match.group(0)
                if allow_test_fixtures and _is_synthetic_redaction_fixture(rel_posix, matched, line_text):
                    continue
                add('telemetry_capture', rule_name, f'Blocked telemetry switch or key detected ({rule_name})', line=line_no)

    return findings, data


def _copy_verified_export_file(source_root: Path, target: Path, rel_path: str) -> None:
    parts = _validate_relative_export_path(rel_path)
    resolved_source_root = source_root.resolve()
    resolved_target = target.resolve()
    if _is_link_or_reparse(target):
        raise ValueError(f'Refusing to export into symlink or reparse-point target root: {target}')

    src = source_root.joinpath(*parts)
    if _is_link_or_reparse(src) or _find_reparse_ancestor(src, source_root) is not None:
        raise ValueError(f'Refusing to copy link or reparse point: {rel_path}')
    if not src.resolve().is_relative_to(resolved_source_root):
        raise ValueError(f'Source path escaped source_root: {rel_path}')

    cur_dst = target
    for directory_part in parts[:-1]:
        cur_dst = cur_dst / directory_part
        if cur_dst.exists() or cur_dst.is_symlink():
            if _is_link_or_reparse(cur_dst) or not cur_dst.is_dir():
                raise ValueError(f'Refusing to traverse link, reparse point, or non-directory in target: {cur_dst}')
        else:
            cur_dst.mkdir()
        if _is_link_or_reparse(cur_dst) or not cur_dst.resolve().is_relative_to(resolved_target):
            raise ValueError(f'Target directory escaped export root: {cur_dst}')

    dst = cur_dst / parts[-1]
    if (dst.exists() or dst.is_symlink()) and _is_link_or_reparse(dst):
        raise ValueError(f'Refusing to overwrite link or reparse point in target: {dst}')
    if not dst.resolve().is_relative_to(resolved_target):
        raise ValueError(f'Target file escaped export root: {rel_path}')
    shutil.copy2(src, dst)


def run_export(
    *,
    source_root: Path = ROOT,
    policy_path: Path | None = None,
    scope: str = 'all',
    output_dir: Path | None = None,
    strict_tests: bool = False,
) -> dict[str, Any]:
    source_root = Path(source_root).resolve()
    policy = load_policy(policy_path)
    commit_sha, tracked_files = list_git_tracked_files(source_root)

    included_files: list[dict[str, Any]] = []
    excluded_files: list[dict[str, str]] = []
    excluded_reason_counts: Counter[str] = Counter()
    findings: list[dict[str, Any]] = []
    scoped_count = 0

    for rel_posix in tracked_files:
        if not _in_scope(rel_posix, scope, policy):
            continue
        scoped_count += 1
        included, reason = classify_path(rel_posix, policy)
        if not included:
            excluded_files.append({'path': rel_posix, 'reason': reason})
            excluded_reason_counts[reason] += 1
            continue

        abs_path = source_root / rel_posix
        file_findings, raw_bytes = scan_file(
            rel_posix,
            abs_path,
            policy,
            strict_tests=strict_tests,
            source_root=source_root,
        )
        findings.extend(file_findings)
        digest = hashlib.sha256(raw_bytes).hexdigest() if raw_bytes is not None else None
        included_files.append(
            {
                'path': rel_posix,
                'bytes': len(raw_bytes) if raw_bytes is not None else 0,
                'sha256': digest,
                'reason': reason,
            }
        )

    scanner_counts = Counter(item['scanner'] for item in findings)
    license_notices = [
        notice for notice in policy.get('upstream_license_notices', ()) if (source_root / notice).is_file()
    ]
    manifest: dict[str, Any] = {
        'schema': 'particraft.open-source-export/v1',
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'source_commit': commit_sha,
        'scope': scope,
        'ok': len(findings) == 0,
        'summary': {
            'tracked_in_scope': scoped_count,
            'included_count': len(included_files),
            'excluded_count': len(excluded_files),
            'included_bytes': sum(item['bytes'] for item in included_files),
            'finding_count': len(findings),
            'findings_by_scanner': dict(sorted(scanner_counts.items())),
            'excluded_by_reason': dict(sorted(excluded_reason_counts.items())),
        },
        'license_summary': {
            'default_license': policy.get('default_license', 'Apache-2.0'),
            'upstream_notices_present': license_notices,
        },
        'findings': findings,
        'files': included_files,
        'excluded': excluded_files,
    }

    if output_dir is not None:
        if findings:
            return manifest
        target = Path(output_dir).resolve()
        if target.is_relative_to(source_root) or source_root.is_relative_to(target):
            raise ValueError('Output directory must be outside source_root')
        if target.exists():
            if _is_link_or_reparse(target) or not target.is_dir() or any(target.iterdir()):
                raise ValueError(f'Output directory must be empty or non-existent: {target}')
        else:
            target.mkdir(parents=True, exist_ok=True)
        for entry in included_files:
            _copy_verified_export_file(source_root, target, entry['path'])
        (target / 'EXPORT_MANIFEST.json').write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8',
        )

    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true', help='Read-only scan of Git-tracked export candidates (zero copies)')
    mode.add_argument('--output', type=Path, help='Export clean public source tree + EXPORT_MANIFEST.json to empty directory')
    parser.add_argument('--scope', choices=('all', 'host'), default='all', help='File scope to scan/export (default: all)')
    parser.add_argument('--source-root', type=Path, default=ROOT, help='frontend-studio root directory')
    parser.add_argument('--policy', type=Path, default=DEFAULT_POLICY_PATH, help='Path to open_source_export_policy.json')
    parser.add_argument('--strict-tests', action='store_true', help='Disable synthetic redaction fixture tolerance in tests/')
    parser.add_argument('--json', action='store_true', help='Emit full JSON report to stdout')
    args = parser.parse_args(argv)

    result = run_export(
        source_root=args.source_root,
        policy_path=args.policy,
        scope=args.scope,
        output_dir=args.output if not args.check else None,
        strict_tests=args.strict_tests,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        summary = result['summary']
        status = 'PASS' if result['ok'] else 'FAIL'
        print(
            f'[{status}] open-source export gate (scope={result["scope"]}, commit={result["source_commit"][:10]}): '
            f'included={summary["included_count"]}, excluded={summary["excluded_count"]}, '
            f'findings={summary["finding_count"]}'
        )
        for finding in result['findings'][:50]:
            loc = f'{finding["path"]}:{finding["line"]}' if finding.get('line') else finding['path']
            print(f'  - [{finding["scanner"]}:{finding["rule"]}] {loc} — {finding["detail"]}', file=sys.stderr)
        if len(result['findings']) > 50:
            print(f'  ... and {len(result["findings"]) - 50} more findings', file=sys.stderr)
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
