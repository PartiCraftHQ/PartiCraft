"""Stable transport sampling and a single color scale for result playback."""
import hashlib
import json
import math
from pathlib import Path

import numpy as np


def safe_budget(dataset, requested, max_bytes):
    # Float64 JSON numbers need at most 25 bytes, plus separators. Reserve
    # headers/ranges separately, so the service never needs a different
    # byte-driven sample size as decimal representations change over time.
    columns = 4 + sum(math.prod(f.get('shape') or [1]) for f in dataset['fields'])
    metadata = 65536 + 2048 * len(dataset['fields'])
    return min(requested, max(1, (max_bytes - metadata) // (27 * columns)))


def sequence_ranges(frames, job_id, revision, dataset_id):
    scales, cohorts = {}, {}
    def add(key, low, high, scope):
        if not (math.isfinite(low) and math.isfinite(high)): return
        previous = scales.get(key)
        if previous:
            low, high = min(low, previous['min']), max(high, previous['max'])
            if previous['scope'] != scope: scope = 'sequence-preview'
        scales[key] = dict(min=low, max=high, scope=scope)
    for frame in frames:
        if frame.get('status') != 'ready': raise ValueError('部分真实结果帧尚未准备完成，未开始播放。')
        path = Path(frame['decoded_point_cloud_path'])
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != frame['decoded_point_cloud_sha256']:
            raise ValueError('结果显示缓存摘要不一致。')
        with np.load(path, allow_pickle=False) as values:
            header = json.loads(str(values['_metadata'].item()))
            cloud = header['cloud']
            topology = cloud['topology_revision']
            digest = hashlib.sha256(json.dumps(cloud['entity_ids']).encode()).hexdigest()
            if topology in cohorts and cohorts[topology] != digest:
                raise ValueError('同一拓扑的逐帧预览更换了粒子，未以闪烁的抽样开始播放。')
            cohorts[topology] = digest
            for field, array_key in header['field_arrays'].items():
                array = np.asarray(values[array_key]).reshape((len(cloud['entity_ids']), -1))
                limits = cloud.get('ranges', {}).get(field, {})
                for component in range(array.shape[1]):
                    v = array[:, component]; v = v[np.isfinite(v)]
                    if not len(v): continue
                    low, high = limits.get('min'), limits.get('max')
                    if isinstance(low, list): low = low[component]
                    if isinstance(high, list): high = high[component]
                    full = isinstance(low, (int,float)) and isinstance(high, (int,float)) and math.isfinite(low) and math.isfinite(high)
                    low, high = (float(low), float(high)) if full else (float(v.min()), float(v.max()))
                    add(field + '|' + str(component), low, high, 'sequence-full' if full else 'sequence-preview')
                    if array.shape[1] == 1: add(field + '|magnitude', low, high, 'sequence-full' if full else 'sequence-preview')
                if array.shape[1] > 1:
                    v = np.linalg.norm(array, axis=1); v = v[np.isfinite(v)]
                    if len(v): add(field + '|magnitude', float(v.min()), float(v.max()), 'sequence-preview')
    return dict(status='ready', schema='particraft-sequence-color-ranges/v1', job_id=job_id,
                manifest_revision=revision, dataset_id=dataset_id, frames=len(frames), ranges=scales,
                cohort_sha256_by_topology=cohorts)
