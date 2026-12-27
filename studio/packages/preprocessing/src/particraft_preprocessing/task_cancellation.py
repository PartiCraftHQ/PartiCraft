"""Project-local cancellation intervals shared by dispatchers and native hosts."""
import json
import math
import os
from pathlib import Path
from uuid import uuid4


def record(root, since, through):
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not math.isfinite(value) or value <= 0 for value in (since, through)) or since > through:
        raise ValueError('取消范围必须是有效的本轮开始和停止时间。')
    folder = Path(root).resolve() / '.particraft/task-cancellations'
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / (str(round(since * 1000000)) + '-' + uuid4().hex + '.json')
    temporary = file.with_suffix('.tmp')
    temporary.write_text(json.dumps(dict(since=since, through=through)), encoding='utf-8')
    os.replace(temporary, file)


def matches(root, accepted_at):
    if isinstance(accepted_at, bool) or not isinstance(accepted_at, (int, float)) or not math.isfinite(accepted_at):
        return False
    for file in (Path(root).resolve() / '.particraft/task-cancellations').glob('*.json'):
        try:
            interval = json.loads(file.read_text(encoding='utf-8'))
            if not isinstance(interval, dict):
                continue
            since, through = interval['since'], interval['through']
            if (isinstance(since, (int, float)) and isinstance(through, (int, float))
                    and not isinstance(since, bool) and not isinstance(through, bool)
                    and math.isfinite(since) and math.isfinite(through) and 0 < since <= accepted_at <= through):
                return True
        except (OSError, ValueError, TypeError, KeyError):
            continue  # Partial/unrelated records do not cancel a task.
    return False
