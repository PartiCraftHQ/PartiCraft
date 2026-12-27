"""OS identity/listener inspection and verified pixels for the development client.

No application is launched, imported into this process, or recovered here.
"""
import argparse
import ctypes
import importlib.util
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True

REPO = Path(__file__).resolve().parents[2]


def load_file(name, filename):
    spec = importlib.util.spec_from_file_location(name, filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def identities(pids):
    adapter = load_file('diagnostic_native_identity', REPO / 'packages/solver-mcp/src/tianix_solver_mcp/native_geometry.py')
    return {str(pid): adapter.process_identity(pid) for pid in pids}


def listeners(ports):
    if os.name != 'nt':
        raise RuntimeError('This development client currently verifies TCP ownership on Windows only')
    # TCP_TABLE_OWNER_PID_LISTENER: only listening endpoints, never user traffic.
    from ctypes import wintypes as w
    api = ctypes.WinDLL('iphlpapi', use_last_error=True)
    api.GetExtendedTcpTable.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.DWORD), w.BOOL, w.ULONG, ctypes.c_int, w.ULONG]
    size = w.DWORD()
    result = api.GetExtendedTcpTable(None, ctypes.byref(size), False, 2, 3, 0)
    if result not in (0, 122):
        raise OSError(result, 'TCP listener inventory unavailable')
    data = ctypes.create_string_buffer(size.value)
    result = api.GetExtendedTcpTable(data, ctypes.byref(size), False, 2, 3, 0)
    if result:
        raise OSError(result, 'TCP listener inventory unavailable')
    class Row(ctypes.Structure):
        _fields_ = [(key, w.DWORD) for key in ('state', 'local', 'port', 'remote', 'remote_port', 'pid')]
    count = w.DWORD.from_buffer_copy(data).value
    found = {str(port): [] for port in ports}
    for index in range(count):
        row = Row.from_buffer_copy(data, 4 + index * ctypes.sizeof(Row))
        port = ((row.port & 255) << 8) | ((row.port >> 8) & 255)
        if str(port) in found:
            address = '.'.join(str((row.local >> shift) & 255) for shift in (0, 8, 16, 24))
            found[str(port)].append({'pid': row.pid, 'address': address})
    return found


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=('inspect', 'capture'))
    args = parser.parse_args()
    request = json.load(sys.stdin)
    if args.command == 'inspect':
        return {'processes': identities(request.get('pids', [])), 'listeners': listeners(request.get('ports', []))}
    directory = Path(request['directory']).resolve()
    output = Path(request['output']).resolve()
    if not output.is_relative_to(REPO):
        raise ValueError('Diagnostic images must stay inside this checkout')
    pixels = load_file('diagnostic_product_pixels', REPO / 'scripts/qa/capture-native-geometry-ui.py')
    base = pixels.provider_path(directory)
    engine = json.loads((base / 'engine.json').read_text(encoding='utf-8'))
    actual = identities([engine['pid']])[str(engine['pid'])]
    expected = request['processIdentity']
    if not actual or actual['created_token'] != expected['created_token'] or os.path.normcase(actual['executable']) != os.path.normcase(expected['executable']):
        raise RuntimeError('Native process incarnation changed before capture')
    try:
        image, evidence = pixels.capture_product_window(directory, REPO, focus=request.get('focus', False),
                                                        expected_parent_pid=request['electronPid'])
    except Exception as error:
        pixels.save_capture_failure(output, error)
        raise
    if evidence['parent_pid'] != request['electronPid'] or evidence['native_pid'] != engine['pid']:
        raise RuntimeError('Capture belongs to a different desktop session')
    after = identities([engine['pid']])[str(engine['pid'])]
    if after != actual:
        raise RuntimeError('Native process incarnation changed during capture')
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output)
    return {**evidence, 'image': str(output), 'process_identity': actual}


if __name__ == '__main__':
    try:
        print(json.dumps({'ok': True, 'result': main()}, ensure_ascii=True))
    except Exception as exc:
        print(json.dumps({'ok': False, 'error': str(exc) or type(exc).__name__,
            'evidence_path': getattr(exc, 'evidence_path', None),
            'evidence': getattr(exc, 'evidence', None)}, ensure_ascii=True))
        sys.exit(1)
