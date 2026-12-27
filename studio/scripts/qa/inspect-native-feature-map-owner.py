"""Inspect an exact developer Electron window; optionally restore that verified owner."""
import argparse
import ctypes
from ctypes import wintypes as w
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--title', required=True)
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--restore', action='store_true')
    parser.add_argument('--expected-hwnd')
    args = parser.parse_args()
    assert args.pid > 0 and args.title.startswith('PartiCraft QA feature-map-')
    user = ctypes.WinDLL('user32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    user.SetProcessDpiAwarenessContext.argtypes = [w.HANDLE]
    user.SetProcessDpiAwarenessContext(w.HANDLE(-4))
    user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    user.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    user.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    user.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
    user.GetClientRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
    user.IsWindowVisible.argtypes = [w.HWND]
    user.ClientToScreen.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
    callback_type = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.EnumWindows.argtypes = [callback_type, w.LPARAM]
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    windows = []

    @callback_type
    def inspect(hwnd, _):
        pid = w.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value != args.pid:
            return True
        title = ctypes.create_unicode_buffer(32768)
        user.GetWindowTextW(hwnd, title, len(title))
        if title.value != args.title:
            return True
        name = ctypes.create_unicode_buffer(256)
        user.GetClassNameW(hwnd, name, len(name))
        rect, client, point = w.RECT(), w.RECT(), w.POINT()
        assert user.GetWindowRect(hwnd, ctypes.byref(rect))
        assert user.GetClientRect(hwnd, ctypes.byref(client))
        assert user.ClientToScreen(hwnd, ctypes.byref(point))
        windows.append(dict(hwnd=str(int(hwnd)), pid=pid.value, title=title.value,
                            window_class=name.value, visible=bool(user.IsWindowVisible(hwnd)),
                            bounds=[rect.left, rect.top, rect.right-rect.left, rect.bottom-rect.top],
                            client_origin=[point.x, point.y],
                            client_size=[client.right-client.left, client.bottom-client.top]))
        return True

    assert user.EnumWindows(inspect, 0)
    assert len(windows) == 1, 'The exact QA owner title/PID did not select one window.'
    process = kernel.OpenProcess(0x1000, False, args.pid)
    assert process
    try:
        executable = ctypes.create_unicode_buffer(32768)
        size = w.DWORD(len(executable))
        assert kernel.QueryFullProcessImageNameW(process, 0, executable, ctypes.byref(size))
        actual = Path(executable.value).resolve()
        assert actual == (args.repo / 'node_modules/electron/dist/electron.exe').resolve()
        windows[0]['executable'] = str(actual)
    finally:
        kernel.CloseHandle(process)
    if args.restore:
        assert args.expected_hwnd == windows[0]['hwnd'], 'The selected QA owner handle changed.'
        hwnd = w.HWND(int(windows[0]['hwnd']))
        user.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
        user.SetForegroundWindow.argtypes = [w.HWND]
        user.ShowWindow(hwnd, 9)  # Restore only the explicitly verified QA window.
        user.SetForegroundWindow(hwnd)
        rect = w.RECT()
        assert user.GetWindowRect(hwnd, ctypes.byref(rect))
        windows[0]['restored_bounds'] = [rect.left, rect.top, rect.right-rect.left, rect.bottom-rect.top]
    print(json.dumps(windows[0], ensure_ascii=True))


if __name__ == '__main__':
    main()
