"""Read-only access to previously saved /v1 results; no execution or defaults.

This reader understands the retired result format only. New jobs use the
public protocol and its declared representations, never filename guessing.
"""
from functools import lru_cache
import json
from pathlib import Path
from zipfile import ZipFile


def _json(path, default=None):
    if not path.is_file():
        return {} if default is None else default
    value = json.loads(path.read_text(encoding='utf-8'))
    return value


@lru_cache(maxsize=64)
def _coupled_phases(filename, modified, size):
    import numpy as np
    phases = []
    with ZipFile(filename) as archive:
        names = set(archive.namelist())
        for name in ('water', 'solid'):
            key = name + '_x.npy'
            if key not in names:
                continue
            with archive.open(key) as stream:
                version = np.lib.format.read_magic(stream)
                reader = np.lib.format.read_array_header_1_0 if version == (1, 0) else np.lib.format.read_array_header_2_0
                shape, _, dtype = reader(stream)
                if dtype.hasobject or len(shape) != 2 or shape[1] != 3:
                    raise ValueError('历史结果坐标维度无效。')
                if shape[0]:
                    phases.append(name)
    return tuple(phases)


def result_phases(directory):
    coupled = sorted(directory.glob('coupled_*.npz'))
    if coupled:
        stat = coupled[0].stat()
        return list(_coupled_phases(str(coupled[0]), stat.st_mtime_ns, stat.st_size))
    return [name for name in ('water', 'solid', 'particles') if any(directory.glob(name + '_*.npz'))]


def frame_groups(directory, phase='all'):
    phases = result_phases(directory)
    if phase != 'all':
        if phase not in phases:
            raise ValueError('所选历史材料没有结果帧。')
        phases = [phase]
    coupled = sorted(directory.glob('coupled_*.npz'))
    if coupled:
        from .result_frames import FrameSource
        return [[FrameSource(path, name + '_') for name in phases] for path in coupled]
    groups = {}
    for name in phases:
        for path in sorted(directory.glob(name + '_*.npz')):
            groups.setdefault(path.stem.split('_', 1)[1], []).append(path)
    return [groups[key] for key in sorted(groups)]


class LegacyResults:
    def __init__(self, directory: Path):
        self.directory = Path(directory)

    def state(self):
        return _json(self.directory / 'state.json')

    def has(self, identity):
        return identity in self.state().get('jobs', {})

    def jobs(self):
        state = self.state()
        result = []
        for identity, record in state.get('jobs', {}).items():
            job = {key: value for key, value in record.items()
                   if key not in ('owner_id', 'run_spec', 'request_fingerprint', 'telemetry', 'telemetry_history')}
            workspace = state.get('workspaces', {}).get(record.get('workspace_id'), {})
            job.update(job_id=identity, workspace_path=workspace.get('path'),
                       solver_name='历史物质点计算', solver_version='legacy-read-only',
                       title=record.get('title') or Path(record.get('input_path') or '历史计算').stem,
                       legacy_read_only=True)
            if job.get('status') not in ('completed', 'failed', 'cancelled', 'interrupted', 'unknown'):
                job.update(status='unknown', message='旧版本任务仅保留历史读取，未由当前服务继续执行。')
            result.append(job)
        return result

    def detail(self, identity):
        for job in self.jobs():
            if job['job_id'] == identity:
                record = self.state()['jobs'][identity]
                return dict(job, input_path=record.get('input_path'), source_path=record.get('input_path'),
                            result_path=record.get('run_dir'), effective_parameters=record.get('run_spec'),
                            results_available=job.get('status') == 'completed')
        raise KeyError('历史作业不存在。')

    def _directory(self, identity):
        job = self.detail(identity)
        if job.get('status') != 'completed':
            raise ValueError('该历史作业没有已完成的结果。')
        return Path(job['result_path']).resolve()

    def results(self, identity, phase='all'):
        directory = self._directory(identity)
        stored = _json(directory / 'manifest.json')
        if phase == 'all' and isinstance(stored, dict) and 'frames' in stored and 'datasets' not in stored:
            return dict(stored, local_directory=str(directory), legacy_read_only=True)
        from .result_frames import grouped_catalog
        groups = frame_groups(directory, phase)
        phases = result_phases(directory)
        allowed = {'.npz', '.png', '.gif', '.html', '.csv', '.vtu', '.pvd', '.json'}
        artifacts = [dict(filename=path.name, file_id='result-' + identity + '-' + path.name)
                     for path in sorted(directory.iterdir()) if path.is_file() and path.suffix.lower() in allowed
                     and path.name not in ('run.json', 'manifest.json')]
        return dict(job_id=identity, status='complete', summary=_json(directory / 'summary.json'),
                    artifacts=artifacts, **grouped_catalog(groups), phases=phases, phase=phase,
                    fields_by_phase={name: grouped_catalog(frame_groups(directory, name))['fields'] for name in phases},
                    frame_count=len(groups), local_directory=str(directory), legacy_read_only=True)

    def frame(self, identity, index, phase='all', *, binary=True, limit=0):
        groups = frame_groups(self._directory(identity), phase)
        if index < 0 or index >= len(groups):
            raise ValueError('历史结果帧超出范围。')
        from .result_frames import FIELD_SOURCES, read_group, source_ref
        if not binary:
            return dict(job_id=identity, frame_index=index, **read_group(groups[index], limit=limit))
        from .pointcloud import cached_cloud
        refs = [source_ref(path) for path in groups[index]]
        return cached_cloud([(ref.path, ref.prefix, 'x', 1.,
            {key: (spec[0], spec[3]) for key, spec in FIELD_SOURCES.items()}) for ref in refs],
            limit, {'frame_index': index, 'legacy_read_only': True})

    def file(self, identity):
        state = self.state()
        record = state.get('files', {}).get(identity)
        if record and record.get('path'):
            target = Path(record['path']).resolve()
            owned = [Path(job['run_dir']).resolve() for job in state.get('jobs', {}).values() if job.get('run_dir')]
            owned.extend(Path(ws['path']).resolve() for ws in state.get('workspaces', {}).values() if ws.get('path'))
            if target.is_file() and any(target.is_relative_to(root) for root in owned):
                return target
        for job in self.jobs():
            prefix = 'result-' + job['job_id'] + '-'
            if identity.startswith(prefix):
                root = self._directory(job['job_id'])
                target = (root / identity[len(prefix):]).resolve()
                if target.is_file() and target.is_relative_to(root):
                    return target
        raise KeyError('历史结果文件不存在。')
