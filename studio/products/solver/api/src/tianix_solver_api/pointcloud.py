"""Full or explicitly bounded public display data; solver arrays remain authoritative."""

from collections import OrderedDict
from concurrent.futures import Future
from math import gcd
import json
from pathlib import Path
import struct
import threading
import numpy as np

MAX_PREVIEW_POINTS = 200_000
CHUNK = 262_144
CACHE_BYTES = 64 * 1024 * 1024
_cache = OrderedDict()
_pending = {}
_cache_size = 0
_lock = threading.Lock()
# Limit simultaneous large NPZ inflations without blocking health/status routes.
_read_slots = threading.Semaphore(1)


def sample_indices(count, limit):
    if limit is None or limit == 0:
        return np.arange(count, dtype=np.int64)
    limit = min(count, max(1, min(int(limit), MAX_PREVIEW_POINTS)))
    if not count:
        return np.empty(0, dtype=np.int64)
    stride = max(1, int(count * 0.6180339887498949))
    while gcd(stride, count) != 1:
        stride += 1
    indices = (np.arange(limit, dtype=np.int64) * stride) % count
    if count > limit:
        matches = np.flatnonzero(indices == count - 1)
        if len(matches):
            indices[matches[0]], indices[-1] = indices[-1], indices[matches[0]]
        else:
            indices[-1] = count - 1
    return indices


def summarize(values, count, vector=False, scale=1.0):
    if values.shape != ((count, 3) if vector else (count,)):
        raise ValueError("粒子字段维度无效")
    low = np.full(3 if vector else 1, np.inf)
    high = -low.copy()
    for start in range(0, count, CHUNK):
        block = values[start : start + CHUNK]
        if not np.isfinite(block).all():
            raise ValueError("粒子字段数值无效")
        low = np.minimum(low, np.min(block, axis=0))
        high = np.maximum(high, np.max(block, axis=0))
    return [np.atleast_1d(low * scale).tolist(), np.atleast_1d(high * scale).tolist()]


def read_preview(
    path, prefix="", position_key="x", fields=None, limit=MAX_PREVIEW_POINTS, scale=1.0
):
    fields = fields or {}
    with np.load(path, allow_pickle=False) as data:
        positions = data[prefix + position_key]
        count = len(positions)
        if not count:
            raise ValueError("没有可显示的粒子")
        bounds = summarize(positions, count, vector=True, scale=scale)
        indices = sample_indices(count, limit)
        sampled = np.asarray(positions[indices] * scale, dtype="<f4")
        del positions
        columns, ranges = {}, {}
        for key, source_spec in fields.items():
            if isinstance(source_spec, (tuple, list)):
                source, component = source_spec[0], source_spec[1] if len(source_spec) > 1 else None
            else:
                source, component = source_spec, None
            if prefix + source not in data.files:
                continue
            values = data[prefix + source]
            if values.shape not in ((count,), (count, 3)):
                raise ValueError("结果字段维度无效")
            lo, hi = np.inf, -np.inf
            for start in range(0, count, CHUNK):
                chunk = values[start : start + CHUNK]
                if not np.isfinite(chunk).all():
                    raise ValueError("结果字段数值无效")
                if chunk.ndim == 2:
                    chunk = (
                        chunk[:, int(component)]
                        if component is not None
                        else np.linalg.norm(chunk, axis=1)
                    )
                lo, hi = min(lo, float(chunk.min())), max(hi, float(chunk.max()))
            selected = values[indices]
            if selected.ndim == 2:
                selected = (
                    selected[:, int(component)]
                    if component is not None
                    else np.linalg.norm(selected, axis=1)
                )
            columns[key] = np.asarray(selected, dtype="<f4")
            ranges[key] = [lo, hi]
            del values
        time = (
            float(np.asarray(data["time"]).reshape(()))
            if "time" in data.files
            else None
        )
        if time is not None and not np.isfinite(time):
            raise ValueError("结果时间无效")
    return dict(
        positions=sampled,
        ids=indices.astype("<u4"),
        fields=columns,
        ranges=ranges,
        total_points=count,
        bounding_box=bounds,
        time=time,
    )


def encode_cloud(previews, metadata=None):
    if len({p["time"] for p in previews}) > 1:
        raise ValueError("不同材料的帧时间不一致，不能合并显示")
    positions = np.concatenate([p["positions"] for p in previews])
    shared = set.intersection(*(set(p["fields"]) for p in previews))
    fields = {
        key: np.concatenate([p["fields"][key] for p in previews])
        for key in sorted(shared)
    }
    ids, offset = [], 0
    for p in previews:
        ids.append(p["ids"] + offset)
        offset += p["total_points"]
    bounds = np.array([p["bounding_box"] for p in previews])
    header = dict(
        version=1,
        count=len(positions),
        total_points=offset,
        bounding_box=[
            bounds[:, 0].min(axis=0).tolist(),
            bounds[:, 1].max(axis=0).tolist(),
        ],
        time=previews[0]["time"],
        time_unit="s",
        fields=list(fields),
        field_ranges={
            key: [
                min(p["ranges"][key][0] for p in previews),
                max(p["ranges"][key][1] for p in previews),
            ]
            for key in shared
        },
        sampled=len(positions) < offset,
        sampling="none" if len(positions) == offset else "deterministic-permutation",
        **(metadata or {}),
    )
    raw = json.dumps(header, ensure_ascii=False, allow_nan=False).encode("utf8")
    raw += b" " * (-len(raw) % 4)
    return (
        b"MPM1"
        + struct.pack("<I", len(raw))
        + raw
        + positions.tobytes()
        + np.concatenate(ids).astype("<u4").tobytes()
        + b"".join(v.tobytes() for v in fields.values())
    )


def cached_cloud(sources, limit=MAX_PREVIEW_POINTS, metadata=None):
    """Sources: (path, prefix, position_key, scale, fields), immutable file signatures."""
    global _cache_size
    limit = None if limit is None or limit == 0 else max(1, min(int(limit), MAX_PREVIEW_POINTS))
    key = (
        tuple(
            (
                str(p),
                Path(p).stat().st_mtime_ns,
                Path(p).stat().st_size,
                prefix,
                position,
                scale,
                tuple(fields.items()),
            )
            for p, prefix, position, scale, fields in sources
        ),
        limit,
        json.dumps(metadata, sort_keys=True),
    )
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
        wait = _pending.get(key)
        if wait is None:
            wait = _pending[key] = Future()
            leader = True
        else:
            leader = False
    if not leader:
        return wait.result(timeout=120)
    try:
        with _read_slots:
            previews = [
                read_preview(
                    p, prefix, position, fields, None if limit is None else max(1, limit // len(sources)), scale
                )
                for p, prefix, position, scale, fields in sources
            ]
            data = encode_cloud(previews, metadata)
        with _lock:
            while _cache and _cache_size + len(data) > CACHE_BYTES:
                _, old = _cache.popitem(last=False)
                _cache_size -= len(old)
            if len(data) <= CACHE_BYTES:
                _cache[key] = data
                _cache_size += len(data)
        wait.set_result(data)
        return data
    except BaseException as error:
        wait.set_exception(error)
        raise
    finally:
        with _lock:
            _pending.pop(key, None)
