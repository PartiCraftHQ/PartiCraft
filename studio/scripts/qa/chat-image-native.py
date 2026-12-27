"""Guarded private-QA menu/clipboard observations. Never invokes on import."""
import argparse
import ctypes as c
from ctypes import wintypes as w
import datetime
import hashlib
import json
from pathlib import Path
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['inspect', 'identify', 'choose', 'clipboard'])
    parser.add_argument('--owner-pid', type=int, required=True)
    parser.add_argument('--creation')
    parser.add_argument('--label')
    parser.add_argument('--sequence', type=int)
    parser.add_argument('--expected-file')
    parser.add_argument('--project-root')
    args = parser.parse_args()
    user, kernel = c.WinDLL('user32', use_last_error=True), c.WinDLL('kernel32', use_last_error=True)
    user.GetForegroundWindow.restype = w.HWND
    user.SendMessageW.restype = c.c_ssize_t
    user.SendMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.GetProcessTimes.argtypes = [w.HANDLE] + [c.POINTER(w.FILETIME)] * 4
    user.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
    user.GetWindowRect.argtypes = [w.HWND, c.POINTER(w.RECT)]
    user.GetClipboardSequenceNumber.restype = w.UINT
    handle = kernel.OpenProcess(0x1000, False, args.owner_pid)
    if not handle: raise RuntimeError('Private QA owner process is unavailable')
    times = [w.FILETIME() for _ in range(4)]
    try:
        if not kernel.GetProcessTimes(handle, *(c.byref(v) for v in times)): raise c.WinError()
        created = str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
    finally: kernel.CloseHandle(handle)
    if args.creation and args.creation != created: raise RuntimeError('Owner PID was reused; no input sent')
    def pid(hwnd):
        value = w.DWORD()
        user.GetWindowThreadProcessId(hwnd, c.byref(value))
        return value.value
    foreground = user.GetForegroundWindow()
    if args.action in ('identify', 'choose') and pid(foreground) != args.owner_pid:
        raise RuntimeError('Foreground is not the private QA owner; no input sent')
    result = dict(owner_pid=args.owner_pid, creation=created, foreground=int(foreground or 0),
                  foreground_pid=pid(foreground), at=datetime.datetime.now(datetime.timezone.utc).isoformat())
    if args.action == 'choose':
        menus = []
        callback_type = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        def visit(hwnd, _):
            name = c.create_unicode_buffer(128)
            user.GetClassNameW(hwnd, name, len(name))
            if name.value == '#32768' and pid(hwnd) == args.owner_pid and user.IsWindowVisible(hwnd): menus.append(hwnd)
            return True
        callback = callback_type(visit)
        user.EnumWindows(callback, 0)
        if len(menus) != 1: raise RuntimeError('Expected exactly one private native popup menu')
        menu_window = menus[0]
        menu = user.SendMessageW(menu_window, 0x01E1, 0, 0)  # MN_GETHMENU
        user.GetMenuItemCount.argtypes = [w.HMENU]
        user.GetMenuStringW.argtypes = [w.HMENU, w.UINT, w.LPWSTR, c.c_int, w.UINT]
        user.GetMenuState.argtypes = [w.HMENU, w.UINT, w.UINT]
        user.GetMenuItemRect.argtypes = [w.HWND, w.HMENU, w.UINT, c.POINTER(w.RECT)]
        labels = []
        for index in range(user.GetMenuItemCount(menu)):
            text = c.create_unicode_buffer(256)
            user.GetMenuStringW(menu, index, text, len(text), 0x400)
            labels.append(text.value)
        if args.label not in labels: raise RuntimeError('Requested image action is absent from private menu')
        index = labels.index(args.label)
        if user.GetMenuState(menu, index, 0x400) & 3: raise RuntimeError('Requested image action is disabled')
        rectangle, whole = w.RECT(), w.RECT()
        if not user.GetMenuItemRect(None, menu, index, c.byref(rectangle)): raise c.WinError()
        if not user.GetWindowRect(menu_window, c.byref(whole)): raise c.WinError()
        x, y = (rectangle.left + rectangle.right)//2, (rectangle.top + rectangle.bottom)//2
        if not (whole.left <= x < whole.right and whole.top <= y < whole.bottom): raise RuntimeError('Menu item bounds are inconsistent')
        if pid(user.GetForegroundWindow()) != args.owner_pid or pid(menu_window) != args.owner_pid:
            raise RuntimeError('Private popup lost ownership before click')
        sequence = user.GetClipboardSequenceNumber()
        user.SetCursorPos(x, y)
        user.mouse_event(2, 0, 0, 0, 0)
        user.mouse_event(4, 0, 0, 0, 0)
        result.update(clicked=True, label=args.label, menu_window=int(menu_window), labels=labels,
                      point=[x,y], clipboard_sequence_before=sequence)
    elif args.action == 'clipboard':
        root = Path(args.project_root).resolve()
        source = Path(args.expected_file).resolve()
        if not source.is_relative_to(root/'reports') or source.suffix.lower() != '.png':
            raise RuntimeError('Expected image is not a private QA report PNG')
        deadline = time.monotonic() + 2
        while user.GetClipboardSequenceNumber() == args.sequence and time.monotonic() < deadline: time.sleep(.05)
        if user.GetClipboardSequenceNumber() == args.sequence: raise RuntimeError('Clipboard did not change after actual image menu selection')
        # Reject unrelated clipboard owners before accessing its contents.
        user.GetClipboardOwner.restype = w.HWND
        owner = pid(user.GetClipboardOwner())
        class PROCESSENTRY32W(c.Structure):
            _fields_ = [('dwSize',w.DWORD),('cntUsage',w.DWORD),('th32ProcessID',w.DWORD),
              ('th32DefaultHeapID',c.c_size_t),('th32ModuleID',w.DWORD),('cntThreads',w.DWORD),
              ('th32ParentProcessID',w.DWORD),('pcPriClassBase',c.c_long),('dwFlags',w.DWORD),('szExeFile',w.WCHAR*260)]
        kernel.CreateToolhelp32Snapshot.restype = w.HANDLE
        snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
        parents, entry = {}, PROCESSENTRY32W()
        entry.dwSize = c.sizeof(entry)
        kernel.Process32FirstW.argtypes = [w.HANDLE, c.POINTER(PROCESSENTRY32W)]
        kernel.Process32NextW.argtypes = [w.HANDLE, c.POINTER(PROCESSENTRY32W)]
        try:
            valid = kernel.Process32FirstW(snapshot, c.byref(entry))
            while valid:
                parents[entry.th32ProcessID] = entry.th32ParentProcessID
                valid = kernel.Process32NextW(snapshot, c.byref(entry))
        finally: kernel.CloseHandle(snapshot)
        ancestors, cursor = set(), owner
        while cursor and cursor not in ancestors:
            ancestors.add(cursor)
            cursor = parents.get(cursor, 0)
        if args.owner_pid not in ancestors: raise RuntimeError('Clipboard owner is not private QA; contents were not read')
        from PIL import Image, ImageGrab
        image = ImageGrab.grabclipboard()
        if not isinstance(image, Image.Image): raise RuntimeError('Clipboard has no real image pixels')
        with Image.open(source) as expected:
            expected = expected.convert('RGB')
            actual = image.convert('RGB')
            if actual.size != expected.size or actual.tobytes() != expected.tobytes():
                raise RuntimeError('Copied image pixels differ from the actual delivered PNG')
        result.update(clipboard_owner_pid=owner, formats=['actual native image bitmap'], size=list(actual.size),
                      pixel_sha256=hashlib.sha256(actual.tobytes()).hexdigest(), matches_source=True)
    print(json.dumps(result, ensure_ascii=False))

if __name__ == '__main__': main()
