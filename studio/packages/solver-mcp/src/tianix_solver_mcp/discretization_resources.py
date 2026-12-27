"""Lightweight, explicitly resumed waiting for frozen preprocessing tasks.

Only the maintained grid/particle generator may repeat from its frozen inputs.
Arbitrary project scripts, native edits and unknown failures are never replayed.
The existing task supervisor owns this wait and all native children, so ordinary
task cancellation also stops a resource monitor without relying on PID scans.
"""
import hashlib
import time
from pathlib import Path
from uuid import uuid4

from particraft_preprocessing import resources
from . import native_geometry as native

SCHEMA = 'particraft-discretization-resource-wait/v1'


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


class ResourceCapacityBlocked(RuntimeError):
    def __init__(self, message, estimate):
        super().__init__(message)
        self.estimate = estimate


def verify_request(path, digest):
    if file_digest(path) != digest:
        raise ValueError('冻结离散请求已变化，未恢复或重放任务。')


def verify_resume_inputs(root, request):
    """Recheck complete saved versions, not labels or similar geometry."""
    state = native.task_result(root)
    if (state.get('task') or {}).get('status') in ('queued', 'running'):
        raise ValueError('当前模型仍在修改，未恢复旧版本离散任务。')
    documents = (state.get('document') or {}).get('documents') or []
    for source in (request['source'], request.get('grid_geometry_source')):
        if source is None:
            continue
        original, frozen = Path(source['path']).resolve(), Path(source['snapshot_path']).resolve()
        if not frozen.is_relative_to(root.resolve()):
            raise ValueError('冻结来源不属于当前对话，未恢复任务。')
        if any(not path.is_file() or file_digest(path) != source['sha256']
               for path in (original, frozen)):
            raise ValueError('等待期间来源模型或冻结文件已变化，未恢复旧版本离散任务。')
        matches = [doc for doc in documents if doc.get('path') and Path(doc['path']).resolve() == original]
        if (len(matches) != 1 or matches[0].get('saved_current') is not True
                or matches[0].get('sha256') != source['sha256']):
            raise ValueError('无法确认当前模型仍是任务接受时的已保存版本，请先核对来源。')
    grid_source = request['source'].get('grid_source')
    if grid_source:
        manifest = Path(grid_source['path'])
        if not manifest.resolve().is_relative_to(root.resolve()):
            raise ValueError('背景网格不属于当前对话，未恢复任务。')
        if file_digest(manifest) != grid_source['manifest_sha256']:
            raise ValueError('等待期间背景网格清单已变化，未恢复任务。')
        data = native.read_json(manifest)
        frozen_manifest = Path(request['grid_manifest'])
        if not frozen_manifest.resolve().is_relative_to(root.resolve()):
            raise ValueError('冻结网格不属于当前对话，未恢复任务。')
        if file_digest(frozen_manifest) != request.get('grid_manifest_sha256'):
            raise ValueError('等待期间冻结网格清单已变化，未恢复任务。')
        frozen = native.read_json(frozen_manifest)
        for axis in 'xyz':
            expected = request['grid_axes_sha256'][axis]
            for base, record in ((manifest, data), (frozen_manifest, frozen)):
                path = (base.parent / record['grid']['axes'][axis]).resolve()
                if (not path.is_relative_to(base.parent.resolve()) or not path.is_file()
                        or file_digest(path) != expected):
                    raise ValueError('等待期间背景网格轴完整性已变化，未恢复任务。')


def wait_for_resources(root, request_file, request, digest, blocked, *, poll_seconds=5):
    """No native child remains alive while this small process waits."""
    output = Path(request['output_directory'])
    wait_id = uuid4().hex
    state = dict(schema=SCHEMA, wait_id=wait_id, request_sha256=digest,
                 state='awaiting_confirmation', reason=str(blocked), resources=blocked.estimate,
                 created_at=time.time(), observed_at=time.time(), native_child_released=True,
                 restart_boundary='frozen_generation_before_manifest_publication')
    previous = native.read_json(output / 'progress.json')
    state['previous_progress'] = {key: previous[key] for key in
        ('phase', 'candidate_count', 'candidates_done', 'accepted_count') if key in previous}

    def publish():
        native.atomic_json(output / 'resource-wait.json', state)
        native.atomic_json(output / 'progress.json', dict(phase='resource_wait', resource_wait=dict(state)))

    publish()
    authorized, monitor = False, False
    while True:
        if not authorized:
            control = native.read_json(output / 'resource-resume.json')
            if control.get('wait_id') != wait_id or control.get('request_sha256') != digest:
                time.sleep(min(1, poll_seconds))
                continue
            authorized, monitor = True, control.get('monitor_when_available') is True
            state.update(state='monitoring' if monitor else 'checking', resume_id=control['resume_id'])
        verify_request(request_file, digest)
        try:
            reservation = dict(blocked.estimate, estimated_peak_memory_bytes=
                blocked.estimate.get('restart_memory_bytes', blocked.estimate['estimated_peak_memory_bytes']))
            observation = resources.check_generation_resources(reservation, output)
            if (blocked.estimate.get('memory_check') == 'insufficient'
                    and observation['memory_check'] == 'unavailable'):
                raise OSError('暂时无法读取物理可用内存，尚未确认可以恢复。')
        except (MemoryError, OSError) as error:
            state.update(reason=str(error), observed_at=time.time(),
                         resources=getattr(error, 'resources', state['resources']))
            if not monitor:
                authorized = False
                state['state'] = 'awaiting_confirmation'
                # A new decision must not be consumed a second time.
                wait_id = state['wait_id'] = uuid4().hex
            publish()
            time.sleep(poll_seconds if monitor else min(1, poll_seconds))
            continue
        verify_resume_inputs(root, request)
        state.update(state='resuming', resources=observation, observed_at=time.time())
        publish()
        return
