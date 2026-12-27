"""Unit tests for solver_discovery subprocess telemetry stripping and solver-not-installed payload (HUB-087 J4)."""
from __future__ import annotations

from pathlib import Path

from tianix_solver_sdk.solver_discovery import (
    build_solver_not_installed_payload,
    build_solver_subprocess_env,
)


def test_build_solver_subprocess_env_strips_telemetry_case_insensitively():
    genai_key = 'OTEL_INSTRUMENTATION_GENAI_' + 'CAPTURE_MESSAGE_CONTENT'
    base_env = {
        genai_key: '1',
        genai_key.lower(): '1',
        'OTEL_EXPORTER_OTLP_ENDPOINT': 'https://otel.example.invalid',
        'otel_exporter_otlp_headers': 'x-token=dummy',
        'OTEL_SDK_DISABLED': 'false',
        'Otel_Sdk_Custom': '1',
        'POSTHOG_API_KEY': 'phc_' + 'dummyfixturekey0000000000',
        'posthog_host': 'https://ph.example.invalid',
        'PARTICRAFT_TELEMETRY_ENABLED': 'true',
        'particraft_telemetry_url': 'https://telemetry.example.invalid',
        'TIANIX_TELEMETRY_ENDPOINT': 'https://tianix.example.invalid',
        'tianix_telemetry_mode': 'full',
        'PARTICRAFT_KEEP_VAR': 'preserved',
    }
    extra_env = {
        'PostHog_Project': 'dummy',
        'TIANIX_MPM_UPSTREAM_KEY': 'local-token-ok',
    }

    cleaned = build_solver_subprocess_env(base_env, extra=extra_env)
    upper_remaining = {k.upper() for k in cleaned}
    for blocked_prefix in (
        'OTEL_INSTRUMENTATION_GENAI_',
        'OTEL_EXPORTER_',
        'OTEL_SDK_',
        'POSTHOG_',
        'PARTICRAFT_TELEMETRY_',
        'TIANIX_TELEMETRY_',
    ):
        assert not any(k.startswith(blocked_prefix) for k in upper_remaining), f'Leaked {blocked_prefix} in {cleaned}'

    assert cleaned['PARTICRAFT_KEEP_VAR'] == 'preserved'
    assert cleaned['TIANIX_MPM_UPSTREAM_KEY'] == 'local-token-ok'
    assert cleaned['PYTHONUTF8'] == '1'


def test_build_solver_not_installed_payload_defaults_to_solver_not_installed(tmp_path: Path):
    studio = tmp_path / 'frontend-studio'
    (studio / 'contracts' / 'solver_public').mkdir(parents=True)
    (studio / 'contracts' / 'solver_public' / 'VERSION').write_text('1.9.16\n', encoding='utf-8')

    payload = build_solver_not_installed_payload(studio_root=studio, env={})
    assert payload['ok'] is False
    assert payload['code'] == 'SOLVER_NOT_INSTALLED'
    assert payload['error_code'] == 'solver_not_installed'
    assert payload['retryable'] is False
    assert payload['compatible_solver_version'] == '1.9.16'
    assert 'mpm-solver.exe' in payload['message']
    assert 'PARTICRAFT_UNIFIED_SOLVER_ENTRY' in payload['message']
