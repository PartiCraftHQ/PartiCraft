"""Bounded native shutdown using a verified process incarnation, never a PID kill.

The native GUI consumes shutdown.json cooperatively. Discard may additionally
terminate the same already verified OS handle when a busy kernel cannot yield.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
import time
from uuid import uuid4

from . import native_geometry as g


class ProcessProofError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _identity_matches(actual: dict, expected: dict) -> bool:
    try:
        return (bool(expected.get('created_token'))
                and str(actual.get('created_token')) == str(expected['created_token'])
                and os.path.normcase(str(Path(actual['executable']).resolve()))
                == os.path.normcase(str(Path(expected['executable']).resolve())))
    except (KeyError, TypeError, ValueError, OSError):
        return False


class _WindowsProcess:
    """All verification, wait and termination use one non-recycled HANDLE."""
    def __init__(self, state, *, allow_terminate, extra_access=0):
        import ctypes
        from ctypes import wintypes
        self.ctypes, self.wintypes = ctypes, wintypes
        self.kernel = kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
        kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                   wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        access = 0x100000 | 0x1000 | (0x0001 if allow_terminate else 0) | extra_access
        self.handle = kernel.OpenProcess(access, False, state['pid'])
        self.allow_terminate = allow_terminate
        if not self.handle:
            raise ProcessProofError('stopped' if ctypes.get_last_error() == 87 else 'process_access_unavailable')
        try:
            if self.wait(0):
                raise ProcessProofError('stopped')
            size = wintypes.DWORD(32768)
            image = ctypes.create_unicode_buffer(size.value)
            created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
            if (not kernel.QueryFullProcessImageNameW(self.handle, 0, image, ctypes.byref(size))
                    or not kernel.GetProcessTimes(self.handle, ctypes.byref(created), ctypes.byref(exited),
                                                  ctypes.byref(kernel_time), ctypes.byref(user_time))):
                raise ProcessProofError('process_identity_unavailable')
            actual = dict(executable=image.value,
                          created_token=str((created.dwHighDateTime << 32) | created.dwLowDateTime))
            if not _identity_matches(actual, state['process_identity']):
                raise ProcessProofError('process_identity_changed')
        except BaseException:
            self.close()
            raise

    def wait(self, seconds):
        outcome = self.kernel.WaitForSingleObject(self.handle, max(0, math.ceil(seconds * 1000)))
        if outcome not in (0, 258):
            raise ProcessProofError('process_wait_unavailable')
        return outcome == 0

    def terminate(self):
        if not self.allow_terminate:
            raise ProcessProofError('termination_not_authorized')
        if not self.wait(0) and not self.kernel.TerminateProcess(self.handle, 1):
            raise ProcessProofError('process_termination_failed')

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class _PidfdProcess:
    def __init__(self, state, *, allow_terminate):
        if not hasattr(os, 'pidfd_open'):
            raise ProcessProofError('safe_process_handle_unavailable')
        self.fd = os.pidfd_open(state['pid'])
        self.allow_terminate = allow_terminate
        if not _identity_matches(g.process_identity(state['pid']) or {}, state['process_identity']):
            self.close()
            raise ProcessProofError('process_identity_changed')

    def wait(self, seconds):
        import select
        return bool(select.select([self.fd], [], [], seconds)[0])

    def terminate(self):
        import signal
        if not self.allow_terminate or not hasattr(signal, 'pidfd_send_signal'):
            raise ProcessProofError('safe_process_termination_unavailable')
        signal.pidfd_send_signal(self.fd, signal.SIGKILL)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def _open_process(state, *, allow_terminate):
    return (_WindowsProcess if os.name == 'nt' else _PidfdProcess)(state, allow_terminate=allow_terminate)


def shutdown_engine(root: Path, args: dict) -> dict:
    """Stop only this project's recorded engine after strict ownership checks."""
    save = args.get('save', True)
    force = args.get('force_after_timeout', False)
    if not isinstance(save, bool) or not isinstance(force, bool) or (save and force):
        raise ValueError('保存退出不能强制终止；save和force_after_timeout应为布尔值。')
    try:
        grace = float(args.get('grace_seconds', 3))
    except (TypeError, ValueError) as error:
        raise ValueError('退出等待时间应为0到15之间的有限秒数。') from error
    if not math.isfinite(grace) or not 0 <= grace <= 15:
        raise ValueError('退出等待时间应为0到15之间的有限秒数。')
    expected = args.get('expected_engine')
    if (not isinstance(expected, dict) or type(expected.get('pid')) is not int or expected['pid'] <= 0
            or not isinstance(expected.get('process_identity'), dict)
            or not expected['process_identity'].get('created_token')):
        raise ValueError('退出请求缺少原生进程的创建身份，未发送停止请求。')
    root = Path(root).resolve()
    provider = args.get('provider') or expected.get('provider') or 'native'
    base = g.provider_paths(root, provider)
    recorded = g.read_json(base / 'engine.json')
    keys = ('provider', 'pid', 'runtime_id', 'runtime_base', 'process_identity')
    if not recorded or any(recorded.get(key) != expected.get(key) for key in keys):
        return dict(ok=False, stopped=False, save_requested=save, save_completed=False,
                    forced=False, diagnostic='engine_receipt_changed')
    owns_project = getattr(g, '_engine_owns_project', None)
    if callable(owns_project) and not owns_project(recorded, root):
        return dict(ok=False, stopped=False, save_requested=save, save_completed=False,
                    forced=False, diagnostic='runtime_project_mismatch')
    runtime = Path(recorded['runtime_base']).resolve() if recorded.get('runtime_base') else None
    physical = g.read_json(runtime / 'engine.json') if runtime else recorded
    active = physical.get('active_directory')
    try:
        same_directory = (active is None or isinstance(active, str) and bool(active)
                          and Path(active).resolve() == root)
    except (OSError, ValueError):
        same_directory = False
    if any(physical.get(key) != recorded.get(key) for key in keys) or not same_directory:
        return dict(ok=False, stopped=False, save_requested=save, save_completed=False,
                    forced=False, diagnostic='runtime_owner_changed')
    # Registry/path/executable validation remains owned by the engine adapter.
    registry_verified = g.engine_process_alive(recorded)
    previous = g.read_json(base / 'shutdown.json')
    binding = dict(directory=str(root), pid=recorded['pid'], runtime_id=recorded.get('runtime_id'))
    previous_matches = (all(previous.get(key) == value for key, value in binding.items())
                        and previous.get('save') is save and isinstance(previous.get('request_id'), str)
                        and bool(previous['request_id']))
    previous_ack = g.read_json(base / 'shutdown-ack.json')
    saved_before = bool(save and previous_matches and previous_ack.get('save_completed') is True
                        and all(previous_ack.get(key) == previous.get(key)
                                for key in ('request_id', 'directory', 'pid', 'runtime_id')))
    try:
        process = _open_process(recorded, allow_terminate=not save and force)
    except ProcessProofError as error:
        return dict(ok=error.code == 'stopped' and (not save or saved_before), stopped=error.code == 'stopped',
                    save_requested=save, save_completed=saved_before if error.code == 'stopped' else False,
                    forced=False, diagnostic=error.code)
    try:
        if not registry_verified:
            return dict(ok=False, stopped=False, save_requested=save, save_completed=False,
                        forced=False, diagnostic='managed_process_identity_unverified')
        request_id = previous['request_id'] if previous_matches else uuid4().hex
        marker = dict(request_id=request_id, directory=str(root), pid=recorded['pid'],
                      runtime_id=recorded.get('runtime_id'), disposition='save' if save else 'discard',
                      save=save, requested_at=time.time())
        # Discard is durable before any quit event or force. The GUI checks it
        # again at every save/publication boundary, even after a kernel yields.
        g.atomic_json(base / 'shutdown.json', marker)
        control = dict(g.read_json(base / 'host.json'), **marker, quit=True, visible=False)
        g.atomic_json(base / 'host.json', control)
        if runtime:
            g.atomic_json(runtime / 'control.json', control)
        stopped = process.wait(grace)
        forced = False
        if not stopped and not save and force:
            process.terminate()
            forced = True
            stopped = process.wait(2)
        ack = g.read_json(base / 'shutdown-ack.json')
        acknowledged = all(ack.get(key) == marker.get(key) for key in ('request_id', 'directory', 'pid', 'runtime_id'))
        saved = bool(save and acknowledged and ack.get('save_completed') is True)
        if save and not stopped and not saved:
            # A bounded failure returns control to the desktop. Withdraw only
            # this request so choosing "return" cannot close it minutes later.
            for target in (base / 'host.json', runtime / 'control.json' if runtime else None):
                if target is None:
                    continue
                pending = g.read_json(target)
                if pending.get('request_id') == request_id:
                    g.atomic_json(target, dict(pending, quit=False, disposition='withdrawn'))
            pending = g.read_json(base / 'shutdown.json')
            if pending.get('request_id') == request_id:
                g.atomic_json(base / 'shutdown.json', dict(pending, disposition='withdrawn'))
        result = dict(ok=bool(stopped and (not save or saved)), stopped=stopped,
                      save_requested=save, save_completed=saved, forced=forced,
                      request_id=request_id, shutdown_path=str(base / 'shutdown.json'))
        if not stopped:
            result['diagnostic'] = 'native_shutdown_not_confirmed'
        elif save and not saved:
            result['diagnostic'] = 'save_acknowledgement_missing'
        return result
    finally:
        process.close()
