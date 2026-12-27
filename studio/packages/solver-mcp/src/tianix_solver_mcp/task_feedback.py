"""Agent feedback about observed task progress, without execution quotas.

An unchanged receipt is not a failed task. In particular native geometry can
spend a long time inside a single upstream operation without printing output.
"""
from __future__ import annotations

import hashlib
import json
import time


TASK_TOOLS = {
    'run_native_geometry': 'native', 'get_geometry_task': 'native',
    'run_project_python': 'python', 'get_project_python_task': 'python',
    'create_cartesian_grid': 'discretization',
    'fill_geometry_particles': 'discretization', 'get_discretization_task': 'discretization',
}


def _completion_evidence(result, task):
    """Describe evidence already returned; do not run checks or judge the goal."""
    available = []
    if task.get('stdout') or task.get('stdout_tail') or task.get('log_bytes'):
        available.append(('task_log_output', '任务日志输出'))
    delivery = result.get('delivery_state') or {}
    documents = (result.get('document') or {}).get('documents') or []
    shapes = delivery.get('visible_shapes') or [
        feature for document in documents if isinstance(document, dict)
        for feature in document.get('features') or [] if isinstance(feature, dict)]
    if any(any(key in shape for key in ('dimensions', 'volume', 'valid'))
           for shape in shapes if isinstance(shape, dict)):
        available.append(('current_published_measurements', '当前发布的已有测量'))
    if (any(document.get('path') and document.get('sha256')
            for document in documents if isinstance(document, dict))
            or any(shape.get('path') and shape.get('file_sha256_at_publication')
                   for shape in shapes if isinstance(shape, dict))):
        available.append(('native_file_publication', '原生文件发布记录'))
    if any(checkpoint.get('native_view_presented') is True
           for checkpoint in task.get('checkpoints') or [] if isinstance(checkpoint, dict)):
        available.append(('task_native_view_receipt', '本任务原生绘制回执'))
    if (result.get('discretization') or {}).get('manifest_path'):
        available.append(('discretization_metadata', '离散产物清单'))
    return available


class TaskFeedback:
    def __init__(self):
        self.observations = {}

    def observe(self, session, name, result):
        family = TASK_TOOLS.get(name)
        if not family or not isinstance(result, dict):
            return result
        task = result.get('task')
        if not isinstance(task, dict) or not task.get('task_id') or not task.get('status'):
            return result
        status = task['status']
        # Do not use elapsed time, polling timestamps, or the unrelated current
        # viewport/document as proof that this particular task has advanced.
        evidence = {key: task[key] for key in (
            'status', 'started_at', 'completed_at', 'stdout', 'stdout_tail', 'log_bytes',
            'checkpoints', 'checkpoint_count', 'error', 'traceback', 'returncode',
        ) if key in task}
        evidence['progress'] = result.get('progress')
        evidence['discretization'] = result.get('discretization')
        signature = hashlib.sha256(json.dumps(evidence, ensure_ascii=False, sort_keys=True,
                                              default=str).encode('utf-8')).hexdigest()
        key = (str(session or ''), family, task['task_id'])
        now = time.monotonic()
        previous = self.observations.get(key)
        changed = previous is None or signature != previous[0]
        changed_at = now if changed else previous[1]
        self.observations[key] = (signature, changed_at)
        if len(self.observations) > 256:
            # Memory retention only; evicting an observation never limits work.
            self.observations.pop(next(iter(self.observations)))
        observation = 'first_observation' if previous is None else 'advanced' if changed else 'unchanged'
        feedback = dict(
            observation=observation, status=status,
            seconds_since_observed_progress=round(max(0., now - changed_at), 3),
        )
        if status == 'completed' and result.get('ok') is not False:
            feedback['completion_evidence'] = [key for key, _ in _completion_evidence(result, task)]
        return {**result, 'task_feedback': feedback}
