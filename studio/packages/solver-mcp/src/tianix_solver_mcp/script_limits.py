"""OS resource limits for the expression worker (not a general Python sandbox)."""
import os


def install_limits():
    if os.name != 'nt':
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (2*1024**3, 2*1024**3))
        resource.setrlimit(resource.RLIMIT_CPU, (30, 30))
        return
    import ctypes as c
    from ctypes import wintypes as w
    class Basic(c.Structure):
        _fields_ = [('processTime', c.c_longlong), ('jobTime', c.c_longlong), ('flags', w.DWORD),
                    ('minWorkingSet', c.c_size_t), ('maxWorkingSet', c.c_size_t), ('processLimit', w.DWORD),
                    ('affinity', c.c_size_t), ('priority', w.DWORD), ('scheduling', w.DWORD)]
    class IO(c.Structure):
        _fields_ = [(name, c.c_ulonglong) for name in ('readOperations','writeOperations','otherOperations','readBytes','writeBytes','otherBytes')]
    class Extended(c.Structure):
        _fields_ = [('basic', Basic), ('io', IO), ('processMemory', c.c_size_t), ('jobMemory', c.c_size_t),
                    ('peakProcessMemory', c.c_size_t), ('peakJobMemory', c.c_size_t)]
    kernel = c.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    limits = Extended(); limits.basic.flags = 0x100 | 0x2; limits.basic.processTime = 30 * 10_000_000
    limits.processMemory = 2 * 1024**3
    if not handle or not kernel.SetInformationJobObject(handle,9,c.byref(limits),c.sizeof(limits)) or not kernel.AssignProcessToJobObject(handle,kernel.GetCurrentProcess()):
        raise RuntimeError('无法建立项目脚本资源限制')
    # Keep the job handle alive until process exit.
    globals()['_job_handle'] = handle
