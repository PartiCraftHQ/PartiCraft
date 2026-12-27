"""Bounded offline checks of the installed modeling and result runtimes."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
from subprocess import CalledProcessError
import sys

from .native_geometry import runtime_root
from . import cuda_setup, precision_cad


def graphics_status():
    try:
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        if BRepPrimAPI_MakeBox(1., 1., 1.).Shape().IsNull():
            return 'unavailable'
    except (ImportError, OSError, RuntimeError):
        return 'missing'
    # The separate Electron graphics probe supplies WebGL readiness.
    return 'unchecked'


def result_status():
    try:
        import numpy
        from vtkmodules.vtkIOXML import vtkXMLUnstructuredGridReader
        from .full_results import runtime_helper
        runtime_helper('mpm.implicit.solid')
        numpy.empty(1)
        vtkXMLUnstructuredGridReader()
    except (ImportError, OSError, RuntimeError, ValueError):
        return 'missing'
    return 'ready'


def _system_memory_bytes():
    if os.name == 'nt':
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ('dwLength', ctypes.c_ulong),
                    ('dwMemoryLoad', ctypes.c_ulong),
                    ('ullTotalPhys', ctypes.c_ulonglong),
                    ('ullAvailPhys', ctypes.c_ulonglong),
                    ('ullTotalPageFile', ctypes.c_ulonglong),
                    ('ullAvailPageFile', ctypes.c_ulonglong),
                    ('ullTotalVirtual', ctypes.c_ulonglong),
                    ('ullAvailVirtual', ctypes.c_ulonglong),
                    ('ullAvailExtendedVirtual', ctypes.c_ulonglong),
                ]

            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullTotalPhys), int(status.ullAvailPhys)
        except Exception:
            pass
    return 0, 0


def _has_managed_solver():
    from tianix_solver_sdk.distribution import preprocessing_only
    from tianix_solver_sdk.solver_discovery import discover_unified_solver_entry

    if preprocessing_only():
        return False
    root = runtime_root()
    if (root / 'mpm-launcher.py').is_file():
        return True
    return discover_unified_solver_entry(env=os.environ, runtime_root=root) is not None


def main():
    projects = Path(os.environ['TIANIX_PROJECTS_DIR'])
    with ThreadPoolExecutor(max_workers=3) as checks:
        graphics = checks.submit(graphics_status)
        results = checks.submit(result_status)
        adapters = checks.submit(cuda_setup.list_windows_gpu_adapters)
        graphics_result = graphics.result()
        total_ram, available_ram = _system_memory_bytes()
        report = dict(graphics=graphics_result, results=results.result(),
                      precision_cad_ready=precision_cad.independent() and graphics_result == 'unchecked',
                      free_disk_bytes=shutil.disk_usage(projects).free,
                      cpu_cores=os.cpu_count() or 1,
                      total_ram_bytes=total_ram,
                      available_ram_bytes=available_ram,
                      managed_solver=_has_managed_solver(),
                      gpu_adapters=adapters.result())
    sys.stdout.write(json.dumps(report))


if __name__ == '__main__':
    main()
