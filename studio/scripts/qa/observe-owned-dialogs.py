"""Read-only Win32 dialog observation for one explicitly identified QA app."""
import argparse
import ctypes
from ctypes import wintypes as w
from datetime import datetime, timezone
import json
from pathlib import Path
import time

parser = argparse.ArgumentParser()
parser.add_argument('--pid', type=int, required=True)
parser.add_argument('--seconds', type=float, default=30)
parser.add_argument('--output', type=Path, required=True)
args = parser.parse_args()
user = ctypes.WinDLL('user32', use_last_error=True)
callback = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
user.EnumWindows.argtypes = [callback, w.LPARAM]
user.EnumChildWindows.argtypes = [w.HWND, callback, w.LPARAM]
user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
user.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
user.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
user.IsWindowVisible.argtypes = [w.HWND]
user.GetWindow.argtypes = [w.HWND, w.UINT]
user.GetWindow.restype = w.HWND
started = datetime.now(timezone.utc).isoformat()
seen = {}
deadline = time.monotonic() + args.seconds
while time.monotonic() < deadline:
    @callback
    def visit(hwnd, _):
        pid = w.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value != args.pid or not user.IsWindowVisible(hwnd):
            return True
        kind = ctypes.create_unicode_buffer(128)
        user.GetClassNameW(hwnd, kind, len(kind))
        if kind.value != '#32770':
            return True
        text = ctypes.create_unicode_buffer(16384)
        user.GetWindowTextW(hwnd, text, len(text))
        children = []

        @callback
        def child(window, _):
            value = ctypes.create_unicode_buffer(16384)
            user.GetWindowTextW(window, value, len(value))
            if value.value:
                children.append(value.value)
            return True

        user.EnumChildWindows(hwnd, child, 0)
        seen[str(hwnd)] = {'hwnd': str(hwnd), 'owner': str(user.GetWindow(hwnd, 4)),
                           'pid': pid.value, 'class': kind.value, 'title': text.value,
                           'texts': children, 'last_seen_utc': datetime.now(timezone.utc).isoformat()}
        return True

    user.EnumWindows(visit, 0)
    args.output.write_text(json.dumps({'pid': args.pid, 'started_at': started,
                                     'dialogs': list(seen.values()), 'observer_alive': True},
                                    ensure_ascii=False, indent=2), encoding='utf-8')
    time.sleep(.05)
args.output.write_text(json.dumps({'pid': args.pid, 'started_at': started,
                                 'completed_at': datetime.now(timezone.utc).isoformat(),
                                 'dialogs': list(seen.values()), 'observer_alive': False},
                                ensure_ascii=False, indent=2), encoding='utf-8')
