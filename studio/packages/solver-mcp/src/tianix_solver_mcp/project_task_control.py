"""Desktop cancellation of accepted tasks; never waits for an AI response."""
import math
from pathlib import Path
import re

from particraft_preprocessing import task_cancellation
from . import native_geometry as native
from . import project_python


def cancel(root, request):
    root = Path(root).resolve()
    if not isinstance(request, dict):
        raise ValueError('取消操作需要明确的本轮范围或任务引用。')
    mode = request.get('mode')
    ids = None
    if mode == 'turn':
        since, through = request.get('since'), request.get('through')
        task_cancellation.record(root, since, through)
    elif mode == 'tasks':
        ids = request.get('task_ids')
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 32
                or any(not isinstance(identity, str) or not re.fullmatch(r'(?:cad|python)-[0-9a-f]{32}', identity) for identity in ids)):
            raise ValueError('请提供当前对话中的有效任务引用。')
        ids = set(ids)
    else:
        raise ValueError('取消操作需要明确的本轮范围或任务引用。')
    requested, errors, seen = [], [], set()
    native_files = list((native.paths(root) / 'providers').glob('*/tasks/cad-*.json'))
    python_files = list((root / '.particraft/python/tasks').glob('python-*/task.json'))
    for file in native_files + python_files:
        identity = file.parent.name if file.name == 'task.json' else file.stem
        if ids is not None and identity not in ids:
            continue
        try:
            if not file.resolve().is_relative_to(root):
                raise ValueError('任务记录不属于当前对话。')
            task = native.read_json(file)
            if task.get('task_id') != identity:
                raise ValueError('任务记录身份不完整。')
            accepted = (task.get('created_at'), task.get('resumed_at'))
            if ids is None and not any(not isinstance(value, bool) and isinstance(value, (int, float))
                                       and math.isfinite(value) and since <= value <= through for value in accepted):
                continue
            seen.add(identity)
            if task.get('status') in ('completed', 'failed', 'cancelled'):
                continue
            if identity.startswith('cad-'):
                native.atomic_json(file.parent.parent / 'cancel' / file.name, dict(cancel=True))
                kind = 'native'
            else:
                project_python.cancel_task(root, identity)
                kind = 'python'
            requested.append(dict(task_id=identity, title=task.get('title'), kind=kind, status='cancel_requested'))
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
            errors.append(dict(task_id=identity, error=str(error)))
    if ids is not None:
        errors.extend(dict(task_id=identity, error='当前对话中找不到该任务。') for identity in sorted(ids - seen))
    return dict(ok=not errors, requested=requested, errors=errors,
                summary='已发送停止请求；已保存的成果保留，实际终态由任务回执确认。')
