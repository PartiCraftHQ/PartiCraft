"""Public HTTP acceptance of the user's exact one-second water dam-break.

This is a real user business case, not a bundled example/conformance runner.
The service, storage, token and processes are private to this invocation.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import time
import traceback
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'packages/solver-sdk/src'))
from tianix_solver_sdk.integration import SolverIntegrationClient, SolverIntegrationError
import numpy as np

TERMINAL = {'succeeded', 'failed', 'cancelled', 'interrupted'}


def write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf8')


def wait_job(client, job_id: str, folder: Path, *, cancel_when_running=False, timeout=600):
    started = time.monotonic()
    events, states = [], []
    cursor, cancel_receipt, last_print = 0, None, 0.0
    while True:
        job = client.job(job_id)
        page = client.events(job_id, cursor, 1000)
        events.extend(page['events'])
        cursor = page['next_seq']
        sample = {'elapsed': time.monotonic()-started, 'job': job}
        if not states or states[-1]['job'] != job:
            states.append(sample)
        if time.monotonic()-last_print >= 10 or job['status'] in TERMINAL:
            print(json.dumps({'job_id': job_id, 'status': job['status'], 'progress': job['progress'], 'seconds': sample['elapsed']}, ensure_ascii=False), flush=True)
            last_print = time.monotonic()
        if cancel_when_running and cancel_receipt is None and job['status'] == 'running':
            cancel_receipt = client.command(job_id, 'cancel')
            write(folder / 'cancel-receipt.json', cancel_receipt)
        write(folder / 'job-states.json', states)
        write(folder / 'events.json', events)
        if job['status'] in TERMINAL:
            assert len({event['seq'] for event in events}) == len(events), 'Event replay duplicated sequence IDs'
            assert [e['seq'] for e in events] == sorted(e['seq'] for e in events)
            return job, cancel_receipt, time.monotonic()-started
        if time.monotonic()-started > timeout:
            client.command(job_id, 'cancel')
            raise TimeoutError('User case did not reach terminal state; cancellation requested without altering inputs.')
        time.sleep(0.1 if cancel_when_running else 0.5)


def rejected(client, request):
    try:
        value = client.validate(request)
        assert value['status'] == 'invalid', value
        return {'kind': 'invalid_validation', 'response': value}
    except SolverIntegrationError as error:
        assert error.status is not None and 400 <= error.status < 500, error.payload
        return {'kind': 'http_rejection', 'status': error.status, 'payload': error.payload}


def main() -> None:
    run_id = uuid4().hex[:12]
    private = ROOT / '.local/tmp' / ('mpm2-http-' + run_id)
    private.mkdir(parents=True)
    output = ROOT / 'artifacts/mpm-2.0.0/http-live' / run_id
    output.mkdir(parents=True)
    lock = json.loads((ROOT / 'packaging/windows/mpm-runtime.lock.json').read_text())
    runtime = ROOT / '.local/runtime'
    command = [str(runtime / 'python/python.exe'), '-I', '-X', 'utf8', str(runtime / 'mpm-launcher.py'),
               'service', '--port', '0', '--storage', str(private / 'service'), '--token-file', str(private / 'service.token')]
    report = {'passed': False, 'run_id': run_id, 'private_storage': str(private / 'service'), 'examples_executed': False,
              'solver': lock['solver'], 'assumptions': ['SI metres, kilograms, seconds, pascals', 'Gravity [0,0,-9.81] m/s²',
              'Zero normal velocity at xmin/xmax/ymin/ymax/zmin; tangential motion free', 'zmax is a water outlet; other upstream water physics defaults retained']}
    stdout_path, stderr_path = output / 'service.stdout.log', output / 'service.stderr.log'
    process, active_jobs, client = None, [], None
    try:
        with stdout_path.open('w', encoding='utf8') as stdout, stderr_path.open('w', encoding='utf8') as stderr:
            process = subprocess.Popen(command, stdout=stdout, stderr=stderr, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            report['service_pid'] = process.pid
            ready, deadline = None, time.monotonic()+60
            while time.monotonic() < deadline:
                for line in stdout_path.read_text(encoding='utf8').splitlines():
                    try:
                        candidate = json.loads(line)
                    except ValueError:
                        continue
                    if candidate.get('protocol') == 'tianix-solver-integration' and candidate.get('url'):
                        ready = candidate
                        break
                if ready:
                    break
                if process.poll() is not None:
                    raise RuntimeError('Private service exited before ready: ' + stderr_path.read_text(encoding='utf8'))
                time.sleep(0.1)
            assert ready, 'Private service did not emit its real ready JSON'
            report['ready'] = ready
            token = (private / 'service.token').read_text(encoding='utf8').strip()
            client = SolverIntegrationClient(ready['url'], token, timeout=60)
            report['protocol'] = client.protocol()
            discovered = client.solvers()
            write(output / 'solvers.json', discovered)
            descriptors = discovered.get('solvers', []) if isinstance(discovered, dict) else discovered
            descriptor = next(d for d in descriptors if d['solver'] == lock['solver'])
            assert descriptor['revision'] == lock['descriptor_revision']
            profile = next(p for p in descriptor['input_profiles'] if p['id'] == 'mpm.explicit' and p['version'] == '2.0.0')
            client.register_workspace(private / 'workspace', '用户原始纯水溃坝一秒实算验收')
            schema_bytes = client.artifact_content(profile['schema']['artifact_id'], profile['schema']['sha256'])
            (output / 'public-profile.schema.json').write_bytes(schema_bytes)
            parameters = {
                'case': {'name': '用户原始纯水溃坝一秒实算'},
                'grid': {'Lx': .38, 'Ly': .04, 'Lz': .28, 'origin': [0., 0., 0.], 'nx': 38, 'ny': 4, 'nz': 28},
                'particles': {'enabled': False},
                'water': {'enabled': True, 'box': [0., 0., 0., .10, .04, .08], 'npp_cell': 8, 'outlet_planes': ['zmax']},
                'loads': {'body_acceleration': [0., 0., -9.81]},
                'boundary': {'fixed_planes': [{'plane': plane, 'axes': [plane[0]]} for plane in ('xmin', 'xmax', 'ymin', 'ymax', 'zmin')]},
                'solver': {'dt': .001, 'total_time': 1., 'output_stride': 10},
                'output': {'write_npz': True, 'csv_history': True, 'history_stride': 1, 'particle_output_stride': 1},
            }
            envelope = {'protocol_version': '1.0.0', 'workspace_id': client.workspace_id,
                        'solver': {**descriptor['solver'], 'descriptor_revision': descriptor['revision']},
                        'operation_id': 'solve', 'profile': {'id': profile['id'], 'version': profile['version'], 'schema_sha256': profile['schema']['sha256']},
                        'document': {'parameters': parameters, 'assets': [], 'assumptions': report['assumptions']}, 'required_features': []}
            write(output / 'request.json', envelope)
            validation = client.validate(envelope)
            write(output / 'validation.json', validation)
            assert validation['status'] == 'valid', validation
            effective = client.artifact_json(validation['effective_parameters'])
            write(output / 'effective-parameters.json', effective)
            actual = effective['parameters']
            assert actual['grid']['origin'] == [0,0,0]
            assert [actual['grid'][k] for k in ('Lx','Ly','Lz','nx','ny','nz')] == [.38,.04,.28,38,4,28]
            assert actual['water']['box'] == [0,0,0,.1,.04,.08] and actual['water']['npp_cell'] == 8
            assert not actual['particles']['enabled']
            assert [actual['solver'][k] for k in ('dt','total_time','output_stride')] == [.001,1,10]
            unknown = copy.deepcopy(envelope)
            unknown['document']['parameters']['solver']['unknown_parameter_probe'] = 1
            missing = copy.deepcopy(envelope)
            missing['required_features'] = ['particraft.acceptance.nonexistent-feature']
            report['unknown_parameter'] = rejected(client, unknown)
            report['missing_feature'] = rejected(client, missing)
            key = 'user-dam-break-' + run_id
            submitted = client.submit(validation['validation_id'], key, '用户原始纯水溃坝一秒实算')
            active_jobs.append(submitted['job_id'])
            repeated = client.submit(validation['validation_id'], key, '用户原始纯水溃坝一秒实算')
            assert submitted['job_id'] == repeated['job_id']
            report['idempotency_job_id'] = submitted['job_id']
            final, _, seconds = wait_job(client, submitted['job_id'], output / 'solve')
            report['solve'] = {'job': final, 'seconds': seconds}
            assert final['status'] == 'succeeded', final
            manifest = client.results(final['job_id'])
            write(output / 'result-manifest.json', manifest)
            assert manifest['complete'] and manifest['provenance']['solver'] == envelope['solver']
            dataset = next(d for d in manifest['datasets'] if any(f['association']['spatial'] for f in d['fields']))
            sample_index = dataset['sample_index']
            samples = client.artifact_json(sample_index['artifact'])['samples'] if sample_index.get('artifact') else sample_index['inline']
            write(output / 'spatial-samples.json', samples)
            assert len(samples) == sample_index['count'] == 101
            assert abs(float(samples[0]['coordinates']['time'])) < 1e-12
            assert abs(float(samples[-1]['coordinates']['time'])-1.) < 1e-9
            frames, arrays = [], []
            for label, sample in [('first',samples[0]), ('last',samples[-1])]:
                rep = next(r for r in sample['representations'] if r['format_id'] == 'mpm.native.npz')
                content = client.artifact_content(rep['artifact']['artifact_id'], rep['artifact']['sha256'])
                (output / (label+'-frame.npz')).write_bytes(content)
                with np.load(io.BytesIO(content), allow_pickle=False) as npz:
                    values = {name:npz[name] for name in npz.files}
                numeric = {k:v for k,v in values.items() if v.dtype.kind in 'biufc'}
                assert all(np.isfinite(v).all() for v in numeric.values())
                x = values.get('x', values.get('water_x'))
                v = values.get('v', values.get('water_v'))
                pressure = values.get('pressure', values.get('water_pressure'))
                assert x is not None and x.ndim == 2 and x.shape[1] == 3 and len(x)>0
                assert v is not None and pressure is not None
                frames.append({'label':label,'time':float(values['time']), 'particle_count':len(x),
                               'bounds':[x.min(axis=0).tolist(),x.max(axis=0).tolist()],
                               'speed_max':float(np.linalg.norm(v,axis=1).max()),
                               'pressure_range':[float(pressure.min()),float(pressure.max())],
                               'arrays':{k:{'shape':list(v.shape),'dtype':str(v.dtype)} for k,v in values.items()},'all_numeric_finite':True})
                arrays.append(x)
            assert frames[0]['particle_count'] == 2560
            assert np.all(arrays[0].min(axis=0)>=0) and np.all(arrays[0].max(axis=0)<=[.10,.04,.08])
            if arrays[0].shape == arrays[1].shape:
                report['row_correspondence_displacement_max_m'] = float(np.linalg.norm(arrays[1]-arrays[0],axis=1).max())
                report['displacement_note'] = 'Same-size native frame row difference; manifest field semantics remain authoritative for particle identity.'
            report['frames'] = frames
            report['spatial_fields'] = dataset['fields']
            write(output / 'frame-checks.json', {'frames':frames,'fields':dataset['fields']})
            cancel_job = client.submit(validation['validation_id'], 'cancel-same-user-case-'+run_id, '同一真实溃坝输入运行中取消验收')
            active_jobs.append(cancel_job['job_id'])
            cancelled, cancel_ack, cancel_seconds = wait_job(client, cancel_job['job_id'], output / 'cancel', cancel_when_running=True)
            report['cancel'] = {'job':cancelled,'ack':cancel_ack,'seconds':cancel_seconds}
            assert cancel_ack is not None and cancelled['status'] == 'cancelled'
            report['passed'] = True
    except BaseException as error:
        report['error'] = {'type':type(error).__name__,'message':str(error),'traceback':traceback.format_exc()}
        raise
    finally:
        if client:
            for job_id in active_jobs:
                try:
                    if client.job(job_id)['status'] not in TERMINAL:
                        client.command(job_id, 'cancel')
                except Exception as error:
                    report.setdefault('cleanup_warnings',[]).append(str(error))
        if process and process.poll() is None:
            # The exact child created here owns a Windows Job Object. Terminating
            # that process closes its own worker tree, not another app/service.
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        report['service_exit_code'] = process.returncode if process else None
        report['service_stopped'] = process is None or process.poll() is not None
        write(output / 'report.json', report)
        print(json.dumps({'passed':report['passed'],'report':str(output/'report.json'),'service_stopped':report['service_stopped']},ensure_ascii=False),flush=True)


if __name__ == '__main__':
    main()
