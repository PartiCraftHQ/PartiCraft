"""Read actual system commit and this desktop's verified native process counts."""
import importlib.util
import os
import time

from . import native_geometry as native


def _system_memory():
    if os.name != 'nt':
        page = os.sysconf('SC_PAGE_SIZE')
        return dict(total_bytes=page * os.sysconf('SC_PHYS_PAGES'),
                    available_bytes=page * os.sysconf('SC_AVPHYS_PAGES'))
    import ctypes
    from ctypes import wintypes
    class Status(ctypes.Structure):
        _fields_ = [('length', wintypes.DWORD), ('load', wintypes.DWORD)] + [
            (name, ctypes.c_ulonglong) for name in ('total', 'available', 'page_total',
                'page_available', 'virtual_total', 'virtual_available', 'extended')]
    class Performance(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD)] + [(name, ctypes.c_size_t) for name in (
            'commit_total', 'commit_limit', 'commit_peak', 'physical_total', 'physical_available',
            'system_cache', 'kernel_total', 'kernel_paged', 'kernel_nonpaged', 'page_size')] + [
            (name, wintypes.DWORD) for name in ('handles', 'processes', 'threads')]
    status, performance = Status(), Performance()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise ctypes.WinError()
    memory = dict(total_bytes=status.total, available_bytes=status.available)
    performance.cb = ctypes.sizeof(performance)
    if ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(performance), performance.cb):
        memory.update(commit_bytes=performance.commit_total * performance.page_size,
                      commit_limit_bytes=performance.commit_limit * performance.page_size)
    return memory


def _process_memory(pid):
    if os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000 | 0x0010, False, pid)
    if not handle:
        return None
    try:
        class Counters(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('faults', wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in ('peak_rss', 'rss', 'peak_paged', 'paged',
                    'peak_nonpaged', 'nonpaged', 'pagefile', 'peak_pagefile', 'private')]
        value = Counters()
        value.cb = ctypes.sizeof(value)
        api = ctypes.WinDLL('psapi', use_last_error=True)
        api.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        if not api.GetProcessMemoryInfo(handle, ctypes.byref(value), value.cb):
            return None
        return value.rss, value.private
    finally:
        kernel.CloseHandle(handle)


def _load_probe():
    location = native.runtime_root() / 'studio/particraft_native/worker_job.py'
    spec = importlib.util.spec_from_file_location('_particraft_resource_probe', location)
    if spec is None or spec.loader is None:
        return None
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    return probe


def snapshot(root=None):
    result = dict(ok=True, observed_at=time.time(), memory=None,
                  cad_sessions=None, cad_workers=None, cad_rss_bytes=None, cad_private_bytes=None, object_count=None)
    if root is not None:
        document = native.read_json(native.provider_paths(root) / 'document.json')
        documents = document.get('documents')
        if (isinstance(documents, list) and document.get('publication_state') != 'synchronizing'
                and all(isinstance(item, dict) and isinstance(item.get('features'), list)
                        and not item.get('inspection_pending') for item in documents)):
            result['object_count'] = sum(len(item['features']) for item in documents)
    try:
        result['memory'] = _system_memory()
    except (OSError, ValueError, AttributeError) as error:
        result['memory_error'] = str(error)
    if not os.environ.get('PARTICRAFT_DESKTOP_OWNER'):
        return result
    probe = _load_probe()
    if probe is None:
        return result
    sessions, workers, rss, private, owners = 0, 0, 0, 0, set()
    complete = True

    def add_memory(pid, token):
        nonlocal rss, private, complete
        counters = _process_memory(pid)
        if counters is None or probe.process_created_token(pid) != token:
            complete = False
        else:
            rss += counters[0]
            private += counters[1]

    for file in native.native_data_root().glob('native-*/engine.json'):
        state = native.read_json(file)
        if not native._same_desktop(state) or not native.engine_process_alive(state):
            continue
        identity = (state['pid'], (state.get('process_identity') or {}).get('created_token'))
        if identity in owners:
            continue
        if identity[1] is None or probe.process_created_token(state['pid']) != identity[1]:
            continue
        owners.add(identity)
        sessions += 1
        add_memory(state['pid'], identity[1])
    worker = native.read_json(native.native_data_root() / 'cad-worker/state.json')
    if (isinstance(worker.get('pid'), int) and worker['pid'] > 0
            and worker.get('created_token') is not None
            and (worker.get('owner_pid'), worker.get('owner_created_token')) in owners
            and probe.process_created_token(worker['pid']) == worker['created_token']):
        alive, _code, used, committed = probe.process_status(worker['pid'])
        if alive:
            workers = 1
            add_memory(worker['pid'], worker['created_token'])
    result.update(cad_sessions=sessions, cad_workers=workers,
                  cad_rss_bytes=rss if complete else None, cad_private_bytes=private if complete else None)
    return result
