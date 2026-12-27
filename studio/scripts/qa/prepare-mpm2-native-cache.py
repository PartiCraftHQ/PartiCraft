"""Read a completed actual calculation via public preview; never submit a job."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'packages/solver-sdk/src'), str(ROOT / 'packages/solver-mcp/src')]
from tianix_solver_sdk.integration import SolverIntegrationClient
from tianix_solver_mcp import native_results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--report', required=True)
    parser.add_argument('--workspace', required=True)
    args = parser.parse_args()
    report_path, workspace = Path(args.report).resolve(), Path(args.workspace).resolve()
    assert workspace.is_relative_to(ROOT / '.local/tmp')
    report = json.loads(report_path.read_text(encoding='utf8'))
    private = workspace / 'public-service'
    assert not private.exists(), 'Use a new isolated display-check workspace.'
    shutil.copytree(report['private_storage'], private / 'storage')
    stdout_path, stderr_path = private / 'stdout.log', private / 'stderr.log'
    token_path = private / 'token'
    command = [str(ROOT / '.local/runtime/python/python.exe'), '-I', '-X', 'utf8',
        str(ROOT / '.local/runtime/mpm-launcher.py'), 'service', '--port', '0',
        '--storage', str(private / 'storage'), '--token-file', str(token_path)]
    with stdout_path.open('w', encoding='utf8') as stdout, stderr_path.open('w', encoding='utf8') as stderr:
        process = subprocess.Popen(command, stdout=stdout, stderr=stderr, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    output = dict(submitted_jobs=0, original_report=str(report_path), workspace=str(workspace), server_pid=process.pid)
    try:
        ready, deadline = None, time.monotonic() + 60
        while time.monotonic() < deadline:
            for line in stdout_path.read_text(encoding='utf8').splitlines():
                try:
                    value = json.loads(line)
                    if value.get('url') and value.get('protocol') == 'tianix-solver-integration': ready = value
                except ValueError: pass
            if ready: break
            if process.poll() is not None: raise RuntimeError('Private public service stopped before readiness.')
            time.sleep(.1)
        if not ready: raise RuntimeError('Private public service not ready.')
        job = report['solve']['job']
        client = SolverIntegrationClient(ready['url'], token_path.read_text(encoding='utf8').strip(), job['workspace_id'])
        catalog_path, catalog, selected = native_results.prepare(workspace, {}, client, job['job_id'])
        for future in list(native_results._PENDING.values()): future.result(timeout=120)
        errors = [json.loads(Path(sample['cache_path']).read_text(encoding='utf8')) for sample in catalog['samples']]
        assert all(frame['status'] == 'ready' for frame in errors), [frame for frame in errors if frame['status'] != 'ready']
        output.update(passed=True, job_id=job['job_id'], catalog_path=str(catalog_path), frames=len(catalog['samples']),
            first=errors[0]['preview'], last=selected['preview'], source_assets=selected['source_assets'])
    finally:
        process.terminate()
        process.wait(timeout=15)
        output['server_exit_code'] = process.returncode
        (workspace / 'cache-preparation.json').write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf8')
    print(json.dumps(dict(passed=output.get('passed', False), report=str(workspace / 'cache-preparation.json')), ensure_ascii=False))


if __name__ == '__main__': main()
