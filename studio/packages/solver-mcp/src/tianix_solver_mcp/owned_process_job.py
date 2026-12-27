"""An owned Windows child tree dies with its desktop pipe/job handle.

No executable-name scan or PID-based tree termination is used. The desktop
starts this guard immediately after its own child and waits for readiness.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time

from . import native_geometry as g
from .native_lifecycle import _WindowsProcess, _identity_matches, ProcessProofError


def _snapshot(kernel, ctypes, w):
    class Entry(ctypes.Structure):
        _fields_ = [('dwSize', w.DWORD), ('cntUsage', w.DWORD), ('pid', w.DWORD),
                    ('heap', ctypes.c_size_t), ('module', w.DWORD), ('threads', w.DWORD),
                    ('parent', w.DWORD), ('priority', w.LONG), ('flags', w.DWORD), ('exe', w.WCHAR * 260)]
    kernel.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = w.HANDLE
    kernel.Process32FirstW.argtypes = [w.HANDLE, ctypes.POINTER(Entry)]
    kernel.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(Entry)]
    handle = kernel.CreateToolhelp32Snapshot(2, 0)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise OSError('Owned process ancestry is unavailable.')
    try:
        result = {}
        entry = Entry(); entry.dwSize = ctypes.sizeof(Entry)
        more = kernel.Process32FirstW(handle, ctypes.byref(entry))
        while more:
            result[int(entry.pid)] = int(entry.parent)
            more = kernel.Process32NextW(handle, ctypes.byref(entry))
        return result
    finally:
        kernel.CloseHandle(handle)


class OwnedWindowsJob:
    def __init__(self, request):
        import ctypes
        from ctypes import wintypes as w
        self.ctypes, self.w = ctypes, w
        self.processes = []
        self.handle = None
        identity = g.process_identity(request.get('pid'))
        if (not identity or not _identity_matches(identity, {'executable': request.get('executable'),
                                                               'created_token': identity['created_token']})
                or not request['not_before'] <= identity['created_at'] <= request['not_after']
                or request['not_after'] - request['not_before'] > 90):
            raise ValueError('The newly spawned child identity could not be verified.')
        root = _WindowsProcess(dict(pid=request['pid'], process_identity=identity), allow_terminate=True,
                               extra_access=0x0100)
        self.processes.append(root)
        self.kernel = kernel = root.kernel
        parents = _snapshot(kernel, ctypes, w)
        if parents.get(request['pid']) != request.get('parent_pid'):
            self.close()
            raise ValueError('The child no longer belongs to this desktop process.')
        class BasicLimit(ctypes.Structure):
            _fields_ = [('process_time', ctypes.c_longlong), ('job_time', ctypes.c_longlong),
                        ('flags', w.DWORD), ('min_working', ctypes.c_size_t), ('max_working', ctypes.c_size_t),
                        ('active_limit', w.DWORD), ('affinity', ctypes.c_size_t), ('priority', w.DWORD), ('scheduling', w.DWORD)]
        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in ('read_ops', 'write_ops', 'other_ops', 'read_bytes', 'write_bytes', 'other_bytes')]
        class ExtendedLimit(ctypes.Structure):
            _fields_ = [('basic', BasicLimit), ('io', IoCounters), ('process_memory', ctypes.c_size_t),
                        ('job_memory', ctypes.c_size_t), ('peak_process', ctypes.c_size_t), ('peak_job', ctypes.c_size_t)]
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
        kernel.CreateJobObjectW.restype = w.HANDLE
        kernel.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        kernel.IsProcessInJob.argtypes = [w.HANDLE, w.HANDLE, ctypes.POINTER(w.BOOL)]
        kernel.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
        kernel.QueryInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p]
        try:
            self.handle = kernel.CreateJobObjectW(None, None)
            limits = ExtendedLimit(); limits.basic.flags = 0x2000  # KILL_ON_JOB_CLOSE
            if (not self.handle or not kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))
                    or not kernel.AssignProcessToJobObject(self.handle, root.handle)):
                raise OSError('Unable to contain the owned child process tree.')
            # Future descendants inherit the job. Adopt any descendants born
            # before assignment, proving each current parent and creation time.
            owned = {request['pid']: identity}
            for _ in range(16):
                parents = _snapshot(kernel, ctypes, w)
                added = False
                for pid, parent in parents.items():
                    if pid in owned or parent not in owned:
                        continue
                    if not _identity_matches(g.process_identity(parent) or {}, owned[parent]):
                        continue  # An exited/recycled parent PID is not ancestry proof.
                    child_identity = g.process_identity(pid)
                    if not child_identity or child_identity['created_at'] < owned[parent]['created_at']:
                        continue
                    try:
                        process = _WindowsProcess(dict(pid=pid, process_identity=child_identity), allow_terminate=True,
                                                  extra_access=0x0100)
                    except ProcessProofError as error:
                        if error.code in ('stopped', 'process_identity_changed'):
                            continue
                        raise
                    self.processes.append(process)
                    present = w.BOOL()
                    if (not kernel.IsProcessInJob(process.handle, self.handle, ctypes.byref(present))
                            or (not present.value and not kernel.AssignProcessToJobObject(self.handle, process.handle))):
                        raise OSError('Unable to contain an owned child process.')
                    owned[pid] = child_identity
                    added = True
                if not added:
                    break
            else:
                raise OSError('Owned child ancestry did not settle during startup.')
            self.identity = identity
        except BaseException:
            self.close()
            raise

    def stop(self, timeout=5):
        c, w, kernel = self.ctypes, self.w, self.kernel
        class Accounting(c.Structure):
            _fields_ = [('user', c.c_longlong), ('kernel', c.c_longlong), ('period_user', c.c_longlong),
                        ('period_kernel', c.c_longlong), ('faults', w.DWORD), ('total', w.DWORD),
                        ('active', w.DWORD), ('terminated', w.DWORD)]
        if not kernel.TerminateJobObject(self.handle, 1):
            raise OSError('Owned process job termination failed.')
        deadline = time.monotonic() + timeout
        while True:
            accounting = Accounting()
            if not kernel.QueryInformationJobObject(self.handle, 1, c.byref(accounting), c.sizeof(accounting), None):
                raise OSError('Owned process job exit is unconfirmed.')
            if accounting.active == 0:
                return
            if time.monotonic() >= deadline:
                raise TimeoutError('Owned process job exit is unconfirmed.')
            time.sleep(.025)

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None
        for process in self.processes:
            process.close()
        self.processes.clear()


def main():
    job = None
    try:
        if os.name != 'nt':
            raise ValueError('Owned Windows job guard is available only on Windows.')
        request = json.loads(sys.stdin.buffer.readline().decode('utf-8'))
        job = OwnedWindowsJob(request)
        print(json.dumps(dict(ready=True, identity=job.identity)), flush=True)
        # EOF means the desktop disappeared; closing the job still reaps its
        # entire owned tree. No daemon thread survives interpreter shutdown.
        sys.stdin.buffer.readline()
        job.stop()
        print(json.dumps(dict(ok=True, stopped=True)), flush=True)
    except BaseException as error:
        print(json.dumps(dict(ok=False, error_type=type(error).__name__, error=str(error))), flush=True)
    finally:
        if job:
            job.close()


if __name__ == '__main__':
    main()
