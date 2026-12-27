"""Conservative resource checks before allocating display/generation arrays."""
from __future__ import annotations

import math
import os
import numbers
import shutil
from pathlib import Path


DEFAULT_DISPLAY_BUDGET = 50_000


class InsufficientMemoryError(MemoryError):
    """A measured allocation boundary, safe for the caller to defer."""
    def __init__(self, message, resources):
        super().__init__(message)
        self.resources = resources


class InsufficientDiskError(OSError):
    """A measured disk-capacity boundary before publication."""
    def __init__(self, message, resources):
        super().__init__(message)
        self.resources = resources


def available_memory_bytes():
    """Physical memory available now, or None when the OS cannot report it."""
    try:
        if os.name == 'nt':
            import ctypes
            class MemoryStatus(ctypes.Structure):
                _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong)] + [
                    (name, ctypes.c_ulonglong) for name in ('total_physical', 'available_physical',
                        'total_page', 'available_page', 'total_virtual', 'available_virtual', 'extended')]
            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.available_physical)
        elif hasattr(os, 'sysconf'):
            return int(os.sysconf('SC_AVPHYS_PAGES')) * int(os.sysconf('SC_PAGE_SIZE'))
    except (AttributeError, OSError, ValueError):
        pass
    return None


def check_allocation(required_bytes, *, available_bytes=None):
    available = available_memory_bytes() if available_bytes is None else available_bytes
    if available is not None and required_bytes > int(available * .75):
        raise InsufficientMemoryError('预计需要 %.2f GiB 可用内存，当前仅有 %.2f GiB；请释放内存后重试。'
            % (required_bytes / 2**30, available / 2**30), dict(
                estimated_peak_memory_bytes=required_bytes, estimated_disk_bytes=0,
                available_memory_bytes=available, memory_check='insufficient',
                estimate_basis='before_array_allocation', warnings=[]))


def estimate_generation(axes, particles_per_axis, *, chunk_size=65536,
                        preview_points=DEFAULT_DISPLAY_BUDGET, preview_edges=DEFAULT_DISPLAY_BUDGET):
    counts = [len(axes[name]) - 1 for name in 'xyz']
    cells = math.prod(counts)
    if particles_per_axis is not None:
        if (len(particles_per_axis) != 3 or any(isinstance(value, (bool,)) or
                not isinstance(value, numbers.Integral) or value < 1 for value in particles_per_axis)):
            raise ValueError('particles_per_axis must contain three positive integers')
    candidates = 0 if particles_per_axis is None else cells * math.prod(int(value) for value in particles_per_axis)
    edges = sum(counts[d] * math.prod(counts[j] + 1 for j in range(3) if j != d) for d in range(3))
    points_displayed = candidates if preview_points is None else min(candidates, preview_points)
    edges_displayed = edges if preview_edges is None else min(edges, preview_edges)
    # Streaming engineering output: candidates are an upper bound, not a claim
    # that the geometry retains all centers. Raw and NPY staging may coexist.
    memory = (128 * 2**20 + min(candidates, chunk_size) * 320
              + points_displayed * 64 + edges_displayed * 200
              + sum(len(axes[name]) for name in 'xyz') * 64)
    disk = candidates * 160 + points_displayed * 32 + edges_displayed * 64
    warnings = []
    if candidates >= 2_000_000:
        warnings.append('候选粒子数量较多，几何分类可能耗时较长。')
    return dict(candidate_count=candidates, grid_cell_count=cells, grid_edge_count=edges,
                estimated_peak_memory_bytes=memory, estimated_disk_bytes=disk,
                estimate_basis='streamed_upper_bound_before_geometry_classification', warnings=warnings)


def check_generation_resources(estimate, output, *, available_bytes=None, free_disk_bytes=None):
    available = available_memory_bytes() if available_bytes is None else available_bytes
    directory = Path(output).resolve()
    while not directory.exists():
        directory = directory.parent
    free = shutil.disk_usage(directory).free if free_disk_bytes is None else free_disk_bytes
    record = dict(estimate, available_memory_bytes=available, available_disk_bytes=free,
                  memory_check='unavailable' if available is None else 'passed', disk_check='passed')
    if available is not None and estimate['estimated_peak_memory_bytes'] > int(available * .75):
        record['memory_check'] = 'insufficient'
        raise InsufficientMemoryError(
            '预计需要 %.2f GiB 可用内存，当前仅有 %.2f GiB；任务已停在分配前，原始精度与数据保持不变。'
            % (estimate['estimated_peak_memory_bytes'] / 2**30, available / 2**30), record)
    if estimate['estimated_disk_bytes'] + 128 * 2**20 > free:
        record['disk_check'] = 'insufficient'
        raise InsufficientDiskError(
            '离散生成预计最多需要 %.2f GiB 临时磁盘空间，当前可用 %.2f GiB；任务已停在写入前。'
            % (estimate['estimated_disk_bytes'] / 2**30, free / 2**30), record)
    return record
