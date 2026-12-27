"""Read screen pixels only inside a verified product-owned native CAD window."""
import argparse
import ctypes
import hashlib
import json
import time
import traceback
from ctypes import wintypes as w
from pathlib import Path
from zipfile import ZipFile
from PIL import Image

user = ctypes.WinDLL('user32', use_last_error=True)
kernel = ctypes.WinDLL('kernel32', use_last_error=True)
gdi = ctypes.WinDLL('gdi32', use_last_error=True)
user.SetProcessDpiAwarenessContext.argtypes = [w.HANDLE]
user.SetProcessDpiAwarenessContext(w.HANDLE(-4))
for name in ('GetParent', 'GetForegroundWindow'):
    getattr(user, name).restype = w.HWND
user.GetParent.argtypes = [w.HWND]
user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
user.GetAncestor.argtypes = [w.HWND, w.UINT]
user.GetAncestor.restype = w.HWND
user.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
user.WindowFromPoint.argtypes = [w.POINT]
user.WindowFromPoint.restype = w.HWND
user.IsChild.argtypes = [w.HWND, w.HWND]
user.IsChild.restype = w.BOOL
user.IsWindowVisible.argtypes = [w.HWND]
user.IsIconic.argtypes = [w.HWND]
user.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
user.AttachThreadInput.argtypes = [w.DWORD, w.DWORD, w.BOOL]
user.SetForegroundWindow.argtypes = [w.HWND]
user.BringWindowToTop.argtypes = [w.HWND]
user.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
user.GetDC.argtypes = [w.HWND]
user.GetDC.restype = w.HDC
user.ReleaseDC.argtypes = [w.HWND, w.HDC]
kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
kernel.OpenProcess.restype = w.HANDLE
kernel.CloseHandle.argtypes = [w.HANDLE]
kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
gdi.CreateCompatibleDC.argtypes = [w.HDC]
gdi.CreateCompatibleDC.restype = w.HDC
gdi.SelectObject.argtypes = [w.HDC, w.HANDLE]
gdi.SelectObject.restype = w.HANDLE
gdi.DeleteObject.argtypes = [w.HANDLE]
gdi.DeleteDC.argtypes = [w.HDC]
gdi.BitBlt.argtypes = [w.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                       w.HDC, ctypes.c_int, ctypes.c_int, w.DWORD]

class Header(ctypes.Structure):
    _fields_ = [('size', w.DWORD), ('width', w.LONG), ('height', w.LONG),
                ('planes', w.WORD), ('bits', w.WORD), ('compression', w.DWORD),
                ('image_size', w.DWORD), ('x_meter', w.LONG), ('y_meter', w.LONG),
                ('used', w.DWORD), ('important', w.DWORD)]

class Info(ctypes.Structure):
    _fields_ = [('header', Header), ('colors', w.DWORD * 3)]

gdi.CreateDIBSection.argtypes = [w.HDC, ctypes.POINTER(Info), w.UINT,
                               ctypes.POINTER(ctypes.c_void_p), w.HANDLE, w.DWORD]
gdi.CreateDIBSection.restype = w.HANDLE

def process_identity(hwnd):
    pid = w.DWORD()
    thread = user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    assert thread and pid.value, 'Window no longer exists'
    handle = kernel.OpenProcess(0x1000, False, pid.value)
    assert handle, 'Cannot verify window process'
    try:
        text = ctypes.create_unicode_buffer(32768)
        size = w.DWORD(len(text))
        assert kernel.QueryFullProcessImageNameW(handle, 0, text, ctypes.byref(size)), 'Cannot read verified window process executable'
        return pid.value, thread, Path(text.value).resolve()
    finally:
        kernel.CloseHandle(handle)

def provider_path(directory):
    """Resolve the selected provider without assuming a particular registry id."""
    current_path = directory / '.particraft/geometry/current.json'
    current = json.loads(current_path.read_text(encoding='utf-8')) if current_path.exists() else {}
    provider = current.get('provider', 'native')
    assert isinstance(provider, str) and provider, 'Invalid native provider'
    import re
    name = re.sub(r'[^a-zA-Z0-9_-]', '_', provider)[:60]
    return directory / '.particraft/geometry/providers' / (name + '-' + hashlib.sha256(provider.encode()).hexdigest()[:8])

def verify_shared_context(directory, repo, engine, native_runtime=None):
    """An old per-conversation host receipt cannot identify a shared live view."""
    if not engine.get('runtime_base'):
        return {}
    shared_base = Path(engine['runtime_base']).resolve()
    allowed = ((native_runtime or repo / '.local/runtime').resolve().parent / 'data/native-geometry').resolve()
    import re
    assert shared_base.parent == allowed and re.fullmatch(r'native-[0-9a-f]{16}', shared_base.name), 'Unverified shared native runtime directory'
    shared = json.loads((shared_base / 'engine.json').read_text(encoding='utf-8'))
    assert shared.get('runtime_id') == engine.get('runtime_id') and shared.get('provider') == engine.get('provider'), 'Shared native runtime changed'
    assert Path(shared.get('active_directory') or '').resolve() == directory.resolve(), 'Shared native viewport belongs to another conversation'
    assert shared.get('context_generation') is not None and shared.get('context_generation') == engine.get('context_generation'), 'Native context generation changed'
    assert shared.get('pid') == engine.get('pid') and shared.get('native_window') == engine.get('native_window'), 'Shared native window changed'
    return {'runtime_id': shared['runtime_id'], 'active_directory': shared['active_directory'], 'context_generation': shared['context_generation']}

def product_window(directory, repo, focus=False, native_runtime=None, expected_parent_pid=None):
    base = provider_path(directory)
    engine = json.loads((base / 'engine.json').read_text(encoding='utf-8'))
    context = verify_shared_context(directory, repo, engine, native_runtime)
    request = json.loads((base / 'host.json').read_text(encoding='utf-8'))
    # A minimized owner legitimately publishes hosted/visible=false. Verify
    # real process/window ownership before --focus, then wait for a fresh ready
    # acknowledgment; an old hidden acknowledgment cannot block owner restore.
    native, parent = int(engine['native_window']), int(request['parent'])
    host_window = int(engine.get('host_window', native))
    initial_request_id = request.get('request_id')
    evidence = dict(native_window=str(native), host_window=str(host_window), parent=str(parent),
                    verified_ownership_chain=False, focus=dict(requested=bool(focus)), **context)

    def verify(condition, reason, message, **details):
        evidence.update(details)
        if not condition:
            raise CaptureVerificationError(message, dict(evidence, reason=reason, stage='native-window-identity'))

    native_pid, native_thread, native_exe = process_identity(native)
    parent_pid, parent_thread, parent_exe = process_identity(parent)
    evidence.update(native_pid=native_pid, parent_pid=parent_pid, native_executable=str(native_exe), parent_executable=str(parent_exe))
    verify(native_pid == engine['pid'], 'native_pid_mismatch', 'Native window belongs to a different native process', expected_native_pid=engine['pid'])
    expected_native_exe = ((native_runtime or repo / '.local/runtime') / 'native/bin/particraft-native.exe').resolve()
    branded = expected_native_exe.with_name('PartiCraft.exe')
    if branded.is_file():
        expected_native_exe = branded
    verify(native_exe == expected_native_exe, 'native_executable_mismatch', 'Native window executable is not the configured native runtime', expected_native_executable=str(expected_native_exe))
    expected_parent_exe = (repo / 'node_modules/electron/dist/electron.exe').resolve()
    verify(parent_exe == expected_parent_exe, 'desktop_executable_mismatch', 'Native owner executable is not this checkout Electron runtime', expected_parent_executable=str(expected_parent_exe))
    verify(expected_parent_pid is None or parent_pid == expected_parent_pid, 'desktop_pid_mismatch', 'Native owner belongs to a different desktop session', expected_parent_pid=expected_parent_pid)
    evidence.update(native_parent=str(user.GetParent(native) or 0), host_parent=str(user.GetParent(host_window) or 0))
    if host_window != native:
        verify(engine.get('hosting_mode') == 'native-container', 'hosting_mode_mismatch', 'Native container hosting mode is not verified')
        host_pid, host_thread, host_exe = process_identity(host_window)
        verify(host_pid == native_pid and host_exe == native_exe, 'host_process_mismatch', 'Native host belongs to a different process', host_pid=host_pid, host_executable=str(host_exe))
        verify(user.GetParent(native) == host_window, 'native_parent_mismatch', 'Native window is not a child of the verified host')
    else:
        host_pid, host_thread, host_exe = native_pid, native_thread, native_exe
    verify(user.GetParent(host_window) == parent, 'host_owner_mismatch', 'Native host is not owned by the verified desktop window')
    title = ctypes.create_unicode_buffer(512)
    user.GetWindowTextW(parent, title, len(title))
    verify('PartiCraft' in title.value, 'desktop_title_mismatch', 'Verified desktop window does not have the product title', parent_title=title.value)
    evidence['verified_ownership_chain'] = True

    def foreground_state():
        handle = user.GetForegroundWindow() or 0
        pid = w.DWORD()
        user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        return dict(window=str(handle), root_owner=str(user.GetAncestor(handle, 3) or 0), pid=pid.value)

    def reject(reason, message):
        raise CaptureVerificationError(message, dict(evidence, reason=reason,
            stage='native-window-readiness', foreground=foreground_state()))

    if not request.get('visible'):
        reject('native_pane_not_requested', 'Native pane is not requested visible; no screen captured')
    if focus:
        evidence['focus']['before'] = foreground_state()
        current_thread = kernel.GetCurrentThreadId()
        foreground_thread = user.GetWindowThreadProcessId(user.GetForegroundWindow(), None)
        attached = []
        try:
            for thread in {foreground_thread, parent_thread} - {0, current_thread}:
                if user.AttachThreadInput(current_thread, thread, True):
                    attached.append(thread)
            if user.IsIconic(parent) or not user.IsWindowVisible(parent):
                evidence['focus']['restore_previous_visible'] = bool(user.ShowWindow(parent, 9))
            evidence['focus']['bring_to_top_return'] = bool(user.BringWindowToTop(parent))
            evidence['focus']['set_foreground_return'] = bool(user.SetForegroundWindow(parent))
        finally:
            for thread in attached:
                user.AttachThreadInput(current_thread, thread, False)
    deadline = time.monotonic() + (2. if focus else 0.)
    while True:
        # Accept only a coherent *current* request/ack pair. Appearance and
        # heartbeat metadata are irrelevant, but identities are not relaxed.
        verify_shared_context(directory, repo, engine, native_runtime)
        request = json.loads((base / 'host.json').read_text(encoding='utf-8'))
        try:
            ack = json.loads((base / 'host-ack.json').read_text(encoding='utf-8'))
        except FileNotFoundError:
            ack = {}  # A newly requested host may not have published its first ack.
        assert int(request['parent']) == parent, 'Native owner changed while waiting for capture'
        verify(process_identity(native) == (native_pid, native_thread, native_exe), 'native_process_changed', 'Native process changed while waiting for capture')
        verify(process_identity(parent) == (parent_pid, parent_thread, parent_exe), 'desktop_process_changed', 'Desktop owner process changed while waiting for capture')
        verify(process_identity(host_window) == (host_pid, host_thread, host_exe), 'host_process_changed', 'Native host process changed while waiting for capture')
        native_parent, host_parent = user.GetParent(native) or 0, user.GetParent(host_window) or 0
        verify(native_parent == (host_window if host_window != native else parent), 'native_parent_changed', 'Native window parent changed while waiting for capture', native_parent=str(native_parent))
        evidence['host_parent'] = str(host_parent)
        evidence['host_readiness'] = dict(request_id=request.get('request_id'), ack_request_id=ack.get('request_id'),
            requested_visible=request.get('visible'), acknowledged_visible=ack.get('visible'), hosted=ack.get('hosted'),
            parent_minimized=bool(user.IsIconic(parent)), native_visible=bool(user.IsWindowVisible(native)),
            host_visible=bool(user.IsWindowVisible(host_window)))
        foreground = foreground_state()
        evidence['focus']['after'] = foreground
        # Qt can briefly clear the owned tool HWND's owner while restoring it.
        # The bridge's next host tick reapplies that owner before publishing a
        # ready ack. Wait only for an unready transition,
        # after this call verified the complete real chain before --focus.
        # This branch never permits pixels or activates another window.
        reattach_pending = bool(focus and host_window != native and host_parent == 0 and initial_request_id
            and request.get('request_id') == initial_request_id
            and ack.get('request_id') == initial_request_id and request.get('visible')
            and (not ack.get('hosted') or not ack.get('visible')))
        verify(host_parent == parent or reattach_pending, 'host_owner_changed', 'Native host owner changed while waiting for capture')
        if reattach_pending:
            evidence['host_reattach_wait'] = dict(
                observations=evidence.get('host_reattach_wait', {}).get('observations', 0) + 1,
                request_id=initial_request_id, temporary_host_parent='0', expected_parent=str(parent))
        reason = message = None
        if reattach_pending:
            reason, message = 'native_host_reattach_pending', 'Native host has not restored its verified owner; no screen captured'
        elif not request.get('visible'):
            reason, message = 'native_pane_not_requested', 'Native pane is not requested visible; no screen captured'
        elif ack.get('request_id') != request.get('request_id'):
            reason, message = 'native_host_request_pending', 'Native host has not acknowledged the current request; no screen captured'
        elif not ack.get('hosted') or not ack.get('visible'):
            reason, message = 'native_host_not_ready', 'Native host is not ready or visible; no screen captured'
        elif int(ack.get('parent', 0)) != parent or int(ack.get('native_window', native)) != native or int(ack.get('host_window', native)) != host_window:
            reject('native_host_identity_changed', 'Native host acknowledgment belongs to different windows; no screen captured')
        elif host_window != native and (ack.get('hosting_mode') != 'native-container' or int(ack.get('native_parent', 0)) != host_window or int(ack.get('host_parent', 0)) != parent):
            reject('native_host_identity_changed', 'Native host acknowledgment has a different ownership chain; no screen captured')
        elif int(foreground['root_owner']) != parent:
            reason, message = 'product_not_foreground', 'Product not foreground; no screen captured'
        elif not user.IsWindowVisible(native) or not user.IsWindowVisible(host_window) or user.IsIconic(parent):
            reason, message = 'native_window_not_visible', 'Native window is not visible; no screen captured'
        if reason is None:
            break
        if not focus or reason == 'native_pane_not_requested' or time.monotonic() >= deadline:
            reject(reason, message)
        time.sleep(.05)
    assert process_identity(native) == (native_pid, native_thread, native_exe), 'Native process changed while waiting for capture'
    assert process_identity(parent) == (parent_pid, parent_thread, parent_exe), 'Desktop owner process changed while waiting for capture'
    rect, outer, native_rect = w.RECT(), w.RECT(), w.RECT()
    assert user.GetWindowRect(host_window, ctypes.byref(rect)), 'Cannot read verified native host bounds'
    assert user.GetWindowRect(native, ctypes.byref(native_rect)), 'Cannot read verified native viewport bounds'
    assert user.GetWindowRect(parent, ctypes.byref(outer)), 'Cannot read verified desktop owner bounds'
    assert outer.left <= rect.left < rect.right <= outer.right, 'Native host horizontal bounds exceed verified desktop owner'
    assert outer.top <= rect.top < rect.bottom <= outer.bottom, 'Native host vertical bounds exceed verified desktop owner'
    bounds = (rect.left, rect.top, rect.right, rect.bottom)
    assert rect.right - rect.left > 100 and rect.bottom - rect.top > 100, 'Verified native host is too small to capture'
    document = json.loads((base / 'document.json').read_text(encoding='utf-8'))
    shapes = {}
    for doc in document.get('documents', []):
        model = Path(doc.get('path') or '')
        if not model.is_absolute(): model = directory / model
        if model.is_file():
            with ZipFile(model) as native_file:
                shapes[doc['name']] = {name: hashlib.sha256(native_file.read(name)).hexdigest()
                                       for name in native_file.namelist() if name.lower().endswith('.brp')}
    return dict(evidence, bounds=bounds,
                native_bounds=(native_rect.left, native_rect.top, native_rect.right, native_rect.bottom),
                verified_product_foreground=True, verified_ownership_chain=True, request_id=ack['request_id'],
                document_revision=document.get('revision'), shape_fingerprints=shapes)


class CaptureVerificationError(RuntimeError):
    def __init__(self, message, evidence):
        super().__init__(message)
        self.evidence = dict(evidence, ok=False, error=message)


def hit_test_native_region(evidence):
    """Sample visible HWND ownership without moving or activating a window."""
    native = int(evidence['native_window'])
    native_pid = evidence['native_pid']
    capture = evidence['bounds']
    target = evidence['native_bounds']
    left, top = max(capture[0], target[0]), max(capture[1], target[1])
    right, bottom = min(capture[2], target[2]), min(capture[3], target[3])
    points = []
    if right-left > 4 and bottom-top > 4:
        for fy in (.2, .5, .8):
            for fx in (.2, .5, .8):
                x, y = left + round((right-left)*fx), top + round((bottom-top)*fy)
                hit = user.WindowFromPoint(w.POINT(x, y)) or 0
                pid = w.DWORD()
                user.GetWindowThreadProcessId(hit, ctypes.byref(pid))
                descendant = bool(hit and (hit == native or user.IsChild(native, hit)))
                chain, seen, current = [], set(), hit
                while current and current not in seen:
                    seen.add(current)
                    owner = w.DWORD()
                    user.GetWindowThreadProcessId(current, ctypes.byref(owner))
                    chain.append(dict(window=str(current), pid=owner.value))
                    if current == native:
                        break
                    current = user.GetAncestor(current, 1) or 0  # GA_PARENT excludes owner popups.
                points.append(dict(point=[x,y], hit_window=str(hit), hit_pid=pid.value,
                    native_descendant=descendant, parent_chain=chain,
                    passed=pid.value == native_pid and descendant))
    return dict(checked_at=time.time(), sample_bounds=[left,top,right,bottom], points=points,
        passed=bool(points) and all(point['passed'] for point in points),
        method='WindowFromPoint; native PID plus target HWND/IsChild ancestry',
        limitation='Nine interior points before and after capture; unsampled pixels and transient occlusion between samples are not proven.')


def verify_hit_test(evidence, phase):
    result = hit_test_native_region(evidence)
    evidence.setdefault('hit_tests', {})[phase] = result
    if not result['passed']:
        raise CaptureVerificationError('Native capture is occluded or HWND ownership is unverified (' + phase + ')', evidence)


def save_capture_failure(output, error):
    """Keep rejection metadata only, never an unverified screen image."""
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    target = output.with_suffix('.capture-failed.json')
    if target.exists():
        target = output.with_name(output.stem + '.capture-failed-' + str(time.time_ns()) + '.json')
    evidence = dict(getattr(error, 'evidence', {}), ok=False,
        error_type=type(error).__name__, error=str(error) or type(error).__name__, requested_image=str(output))
    evidence.setdefault('reason', 'capture_verification_failed')
    evidence['failure_frames'] = [dict(path=frame.filename, line=frame.lineno, function=frame.name)
                                  for frame in traceback.extract_tb(error.__traceback__)[-8:]]
    with target.open('x', encoding='utf-8') as stream:
        json.dump(evidence, stream, ensure_ascii=False, indent=2)
    error.evidence = evidence
    error.evidence_path = str(target)
    return target


def _screen_region(bounds):
    left, top, right, bottom = bounds
    width, height = right-left, bottom-top
    screen = user.GetDC(None)
    dc = gdi.CreateCompatibleDC(screen)
    info = Info()
    info.header = Header(ctypes.sizeof(Header), width, -height, 1, 32, 0, width*height*4, 0, 0, 0, 0)
    bits = ctypes.c_void_p()
    bitmap = gdi.CreateDIBSection(screen, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
    assert bitmap and bits.value, 'Cannot allocate verified screen region bitmap'
    old = gdi.SelectObject(dc, bitmap)
    try:
        # Read only the verified rectangle, never the whole desktop.
        assert gdi.BitBlt(dc, 0, 0, width, height, screen, left, top, 0x00CC0020 | 0x40000000), 'Cannot read verified screen region pixels'
        return Image.frombytes('RGB', (width, height), ctypes.string_at(bits, width*height*4), 'raw', 'BGRX')
    finally:
        gdi.SelectObject(dc, old)
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)
        user.ReleaseDC(None, screen)

def capture_product_window(directory, repo, focus=False, native_runtime=None, product_context=False, expected_parent_pid=None):
    evidence = product_window(directory, repo, focus, native_runtime, expected_parent_pid)
    capture_bounds = evidence['bounds']
    if product_context:
        parent = int(evidence['parent'])
        user.GetClientRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
        user.ClientToScreen.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
        client = w.RECT()
        assert user.GetClientRect(parent, ctypes.byref(client)), 'Cannot read verified product client bounds'
        origin = w.POINT(client.left, client.top)
        assert user.ClientToScreen(parent, ctypes.byref(origin)), 'Cannot map verified product client bounds to screen'
        capture_bounds = (origin.x, origin.y, origin.x + client.right - client.left,
                          origin.y + client.bottom - client.top)
        evidence['product_client_bounds'] = capture_bounds
    verify_hit_test(evidence, 'before')
    evidence['captured_at'] = time.time()
    image = _screen_region(capture_bounds)
    evidence['finished_at'] = time.time()
    verify_hit_test(evidence, 'after')
    after = product_window(directory, repo, native_runtime=native_runtime, expected_parent_pid=expected_parent_pid)
    assert evidence['bounds'] == after['bounds'] and evidence['request_id'] == after['request_id'], 'Window moved during capture'
    assert evidence['document_revision'] == after['document_revision'] and evidence['shape_fingerprints'] == after['shape_fingerprints'], 'Geometry changed during capture'
    assert evidence.get('runtime_id') == after.get('runtime_id') and evidence.get('context_generation') == after.get('context_generation') and evidence.get('active_directory') == after.get('active_directory'), 'Shared native context changed during capture'
    assert evidence['native_bounds'] == after['native_bounds'], 'Native viewport moved during capture'
    evidence['sampled_hit_tests_passed'] = True
    evidence['pixel_sha256'] = hashlib.sha256(image.tobytes()).hexdigest()
    return image, evidence

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--product-context', action='store_true', help='Include only the verified product client area')
    parser.add_argument('--native-runtime', type=Path)
    parser.add_argument('--no-focus', action='store_true', help='Refuse capture unless the product is already foreground')
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]
    output = args.output.resolve()
    assert output.is_relative_to(repo), 'Diagnostic images must stay inside this checkout'
    if args.native_runtime:
        args.native_runtime = args.native_runtime.resolve()
        assert args.native_runtime.is_relative_to(repo / '.local/tmp'), 'Custom native runtime must stay inside checkout temporary runtime directory'
    try:
        image, evidence = capture_product_window(args.directory, repo, focus=not args.no_focus,
            native_runtime=args.native_runtime, product_context=args.product_context)
    except Exception as error:
        failure = save_capture_failure(output, error)
        print(json.dumps(dict(ok=False, error=str(error) or type(error).__name__, evidence_path=str(failure)), ensure_ascii=True))
        raise SystemExit(1)
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output)
    evidence['image'] = str(output)
    output.with_suffix('.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
    # Keep the subprocess protocol ASCII on Windows even when its console
    # encoding is CP936; the evidence file itself remains proper UTF-8.
    print(json.dumps(evidence, ensure_ascii=True))
