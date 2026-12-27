"""An abnormal host exit must not leave numerical workers running."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest


@pytest.mark.skipif(os.name != 'nt', reason='Windows process lifetime contract')
def test_host_crash_terminates_its_child(tmp_path):
    sdk = Path(__file__).resolve().parents[3] / 'packages/solver-adapter-sdk/src'
    pid_file = tmp_path / 'owned-child.pid'
    program = '''
import os, sys, subprocess, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from tianix_adapter_sdk.process_host import guard_service_process
guard_service_process()
child = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'])
Path(sys.argv[2]).write_text(str(child.pid))
time.sleep(30)
'''
    host = subprocess.Popen([sys.executable, '-c', program, str(sdk), str(pid_file)],
                            creationflags=subprocess.CREATE_NO_WINDOW)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    child_handle = None
    try:
        deadline = time.monotonic() + 5
        while not pid_file.exists():
            assert host.poll() is None and time.monotonic() < deadline
            time.sleep(.01)
        child_handle = kernel.OpenProcess(0x100000, False, int(pid_file.read_text()))
        assert child_handle
        assert kernel.WaitForSingleObject(child_handle, 0) == 258
        host.kill(); host.wait(5)
        assert kernel.WaitForSingleObject(child_handle, 5000) == 0
    finally:
        if host.poll() is None: host.kill(); host.wait(5)
        if child_handle: kernel.CloseHandle(child_handle)
