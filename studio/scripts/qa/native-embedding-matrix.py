"""Run the native embedding matrix against an explicitly selected review instance.

The Node driver uses CDP/inspector; this file also provides fresh user32 evidence.
No application is launched, killed, modeled, or solved by this command.
"""
import argparse
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[2]


def probe(request, menu=False):
    if os.name != 'nt':
        raise RuntimeError('Real native window evidence requires Windows and an interactive desktop')
    from ctypes import wintypes as w
    user = ctypes.WinDLL('user32', use_last_error=True)
    signatures = {
        'IsWindow': ([w.HWND], w.BOOL), 'IsWindowVisible': ([w.HWND], w.BOOL),
        'IsIconic': ([w.HWND], w.BOOL), 'GetParent': ([w.HWND], w.HWND),
        'GetWindow': ([w.HWND, w.UINT], w.HWND),
        'GetWindowLongPtrW': ([w.HWND, ctypes.c_int], ctypes.c_ssize_t),
        'GetWindowRect': ([w.HWND, ctypes.POINTER(w.RECT)], w.BOOL),
        'GetWindowThreadProcessId': ([w.HWND, ctypes.POINTER(w.DWORD)], w.DWORD),
        'GetDpiForWindow': ([w.HWND], w.UINT),
        'GetWindowDpiAwarenessContext': ([w.HWND], w.HANDLE),
        'AreDpiAwarenessContextsEqual': ([w.HANDLE, w.HANDLE], w.BOOL),
        'SetThreadDpiAwarenessContext': ([w.HANDLE], w.HANDLE),
        'ClientToScreen': ([w.HWND, ctypes.POINTER(w.POINT)], w.BOOL),
        'ScreenToClient': ([w.HWND, ctypes.POINTER(w.POINT)], w.BOOL),
        'WindowFromPoint': ([w.POINT], w.HWND),
        'GetAncestor': ([w.HWND, w.UINT], w.HWND),
        'GetForegroundWindow': ([], w.HWND),
        'GetCursorPos': ([ctypes.POINTER(w.POINT)], w.BOOL),
        'SetCursorPos': ([ctypes.c_int, ctypes.c_int], w.BOOL),
        'PostMessageW': ([w.HWND, w.UINT, w.WPARAM, w.LPARAM], w.BOOL),
        'GetClassNameW': ([w.HWND, w.LPWSTR, ctypes.c_int], ctypes.c_int),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(user, name)
        function.argtypes, function.restype = arguments, result
    previous_context = user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    if not previous_context:
        raise RuntimeError('Cannot enter a physical-pixel per-monitor DPI inspection context')

    def pid(hwnd):
        value = w.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(value))
        return value.value

    def rectangle(hwnd):
        value = w.RECT()
        if not user.GetWindowRect(hwnd, ctypes.byref(value)):
            raise ctypes.WinError(ctypes.get_last_error())
        return dict(x=value.left, y=value.top, width=value.right-value.left, height=value.bottom-value.top)

    def window(hwnd):
        valid = bool(user.IsWindow(hwnd))
        return dict(hwnd=str(hwnd), valid=valid, pid=pid(hwnd), parent=str(user.GetParent(hwnd) or 0),
                    owner=str(user.GetWindow(hwnd, 4) or 0), visible=bool(user.IsWindowVisible(hwnd)),
                    style=user.GetWindowLongPtrW(hwnd, -16) & 0xffffffff,
                    ex_style=user.GetWindowLongPtrW(hwnd, -20) & 0xffffffff,
                    dpi=user.GetDpiForWindow(hwnd), dpi_context=str(user.GetWindowDpiAwarenessContext(hwnd) or 0),
                    screen_bounds=rectangle(hwnd) if valid else None)

    try:
        handles = {key: int(request[key] or 0) for key in ('desktop', 'host', 'native')}
        if not user.IsWindow(handles['desktop']) or pid(handles['desktop']) != request['electron_pid'] or any(
                user.IsWindow(handles[key]) and pid(handles[key]) != request['native_pid'] for key in ('host', 'native')):
            raise RuntimeError('Selected HWND belongs to a different process; no input sent')
        desktop, host, native = (handles[key] for key in ('desktop', 'host', 'native'))
        windows = {key: window(hwnd) for key, hwnd in handles.items()}
        visible = bool(request['host_request'].get('visible') and user.IsWindowVisible(desktop) and not user.IsIconic(desktop))
        checks = dict(handles=all(item['valid'] for item in windows.values()) if visible else True,
                      parent_chain=(user.GetParent(native) == host and not user.GetWindow(native, 4)) if visible else True,
                      owner=(user.GetWindow(host, 4) == desktop and user.GetParent(host) == desktop) if visible else True,
                      window_styles=(not bool(windows['host']['style'] & 0x40000000) and bool(windows['host']['style'] & 0x80000000)
                                     and bool(windows['native']['style'] & 0x40000000) and not bool(windows['native']['style'] & 0x80000000)
                                     and not bool(windows['desktop']['style'] & 0x40000000)) if visible else True,
                      visibility=all(windows[key]['visible'] == visible for key in ('host', 'native')),
                      dpi_context=(all(item['dpi'] > 0 for item in windows.values())
                                   and all(user.GetWindowDpiAwarenessContext(hwnd) for hwnd in handles.values())
                                   and all(bool(user.AreDpiAwarenessContextsEqual(user.GetWindowDpiAwarenessContext(desktop),
                                                   user.GetWindowDpiAwarenessContext(handles[key]))) for key in ('host', 'native'))) if visible else True,
                      bounds=True)
        if visible and not checks['handles']:
            raise RuntimeError('Selected visible native/host HWND no longer exists')
        expected = None
        if visible:
            bounds = request['host_request']
            scale = windows['desktop']['dpi'] / 96
            origin = w.POINT(round(bounds['x'] * scale), round(bounds['y'] * scale))
            if not user.ClientToScreen(desktop, ctypes.byref(origin)):
                raise ctypes.WinError(ctypes.get_last_error())
            expected = dict(x=origin.x, y=origin.y, width=max(1, round(bounds['width']*scale)), height=max(1, round(bounds['height']*scale)))
            checks['bounds'] = all(abs(windows['host']['screen_bounds'][key]-expected[key]) <= 1 for key in expected)
        callback_type = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        electron_menus = []
        above_host = set()
        prior = user.GetWindow(host, 3)
        while prior and prior not in above_host:
            above_host.add(prior)
            prior = user.GetWindow(prior, 3)

        @callback_type
        def electron_popup(hwnd, _):
            name = ctypes.create_unicode_buffer(256)
            user.GetClassNameW(hwnd, name, 256)
            if pid(hwnd) == request['electron_pid'] and user.IsWindowVisible(hwnd) and name.value == '#32768':
                electron_menus.append(dict(hwnd=str(hwnd), screen_bounds=rectangle(hwnd), above_host=hwnd in above_host))
            return True

        user.EnumWindows.argtypes = [callback_type, w.LPARAM]
        user.EnumWindows.restype = w.BOOL
        user.EnumWindows(electron_popup, 0)
        below_host = set()
        following = user.GetWindow(host, 2)
        while following and following not in below_host:
            below_host.add(following)
            following = user.GetWindow(following, 2)
        checks['z_order'] = (not bool(windows['host']['ex_style'] & 8) and desktop in below_host
                             and all(item['above_host'] for item in electron_menus)) if visible else not any(
                                 windows[key]['visible'] for key in ('host', 'native'))
        result = dict(ok=all(checks.values()), observed_at=time.time(), checks=checks, windows=windows,
                      applicable={key: visible or key in ('visibility', 'z_order') for key in checks},
                      expected_visible=visible, expected_screen_bounds=expected, electron_menus=electron_menus)
        if not menu:
            return result
        if not visible or user.GetAncestor(user.GetForegroundWindow(), 3) != desktop:
            raise RuntimeError('Native right-click needs this verified QA owner in the foreground')
        rect = windows['native']['screen_bounds']
        point = w.POINT(rect['x']+rect['width']//2, rect['y']+rect['height']//2)
        target = user.WindowFromPoint(point)
        if pid(target) != request['native_pid']:
            raise RuntimeError('Native right-click location is covered by another window; no input sent')
        original_cursor = w.POINT()
        user.GetCursorPos(ctypes.byref(original_cursor))
        menu_handles = []
        @callback_type
        def collect(hwnd, _):
            name = ctypes.create_unicode_buffer(256)
            user.GetClassNameW(hwnd, name, 256)
            if pid(hwnd) == request['native_pid'] and user.IsWindowVisible(hwnd) and 'QWindowPopup' in name.value:
                menu_handles.append(hwnd)
            return True

        user.EnumWindows.argtypes = [callback_type, w.LPARAM]
        user.EnumWindows.restype = w.BOOL
        try:
            if not user.SetCursorPos(point.x, point.y):
                raise ctypes.WinError(ctypes.get_last_error())
            local = w.POINT(point.x, point.y)
            user.ScreenToClient(target, ctypes.byref(local))
            packed = ((local.y & 0xffff) << 16) | (local.x & 0xffff)
            for message, buttons in ((0x204, 2), (0x205, 0)):
                if not user.PostMessageW(target, message, buttons, packed):
                    raise ctypes.WinError(ctypes.get_last_error())
            deadline = time.monotonic()+3
            while not menu_handles and time.monotonic() < deadline:
                user.EnumWindows(collect, 0)
                time.sleep(.05)
            if len(menu_handles) != 1:
                raise RuntimeError('Native right-click did not expose exactly one observable Qt popup')
            popup = rectangle(menu_handles[0])
            # Clamping at monitor edges is valid; the trigger must touch/lie inside
            # the popup (with a small native shadow tolerance), never another screen.
            positioned = (popup['x']-12 <= point.x <= popup['x']+popup['width']+12 and
                          popup['y']-12 <= point.y <= popup['y']+popup['height']+12)
            result['native_menu'] = dict(ok=positioned, trigger=dict(x=point.x, y=point.y),
                                         popup=popup, hwnd=str(menu_handles[0]), input='WM_RBUTTONDOWN/UP to verified native widget')
            result['ok'] = result['ok'] and positioned
        finally:
            for hwnd in menu_handles:
                user.PostMessageW(hwnd, 0x100, 0x1b, 0)
                user.PostMessageW(hwnd, 0x101, 0x1b, 0)
            current = w.POINT()
            if user.GetCursorPos(ctypes.byref(current)) and (current.x, current.y) == (point.x, point.y):
                user.SetCursorPos(original_cursor.x, original_cursor.y)
        return result
    finally:
        user.SetThreadDpiAwarenessContext(previous_context)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, help='New output directory under control/work/V2-04')
    parser.add_argument('--config', type=Path, help='Optional explicit UI selectors and QA navigation targets')
    parser.add_argument('--session-id', help='Select one existing QA conversation; never creates a conversation')
    parser.add_argument('--session-receipt', type=Path, default=REPO.parent/'control/work/review/electron-owned.json')
    parser.add_argument('--main-port', type=int, default=9327)
    parser.add_argument('--cdp-port', type=int, default=9427)
    parser.add_argument('--renderer-port', type=int, default=5277)
    parser.add_argument('--probe', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--native-menu', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.probe or args.native_menu:
        try:
            print(json.dumps(dict(ok=True, result=probe(json.load(sys.stdin), menu=args.native_menu)), ensure_ascii=True))
        except Exception as error:
            print(json.dumps(dict(ok=False, error=str(error)), ensure_ascii=True))
            return 1
        return 0
    output = (args.out or REPO.parent/'control/work/V2-04'/('matrix-'+time.strftime('%Y%m%d-%H%M%S'))).resolve()
    allowed = (REPO.parent/'control/work/V2-04').resolve()
    if not output.is_relative_to(allowed) or output == allowed or output.exists():
        parser.error('--out must be a new directory under control/work/V2-04')
    command = [str(REPO/'.local/tools/node/node.exe'), str(Path(__file__).with_suffix('.cjs')),
               '--out', str(output), '--session-receipt', str(args.session_receipt.resolve()),
               '--main-port', str(args.main_port), '--cdp-port', str(args.cdp_port), '--renderer-port', str(args.renderer_port)]
    for name in ('config', 'session_id'):
        if getattr(args, name):
            command.extend(['--'+name.replace('_', '-'), str(getattr(args, name))])
    return subprocess.run(command, cwd=REPO, check=False).returncode


if __name__ == '__main__':
    raise SystemExit(main())
