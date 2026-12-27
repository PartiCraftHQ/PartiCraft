"""Move/minimize only the verified product owner; restore its original bounds."""
import argparse
import ctypes
import importlib.util
import json
import time
from ctypes import wintypes as w
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('directory', type=Path)
args = parser.parse_args()
repo = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('native_pixels', Path(__file__).with_name('capture-native-geometry-ui.py'))
pixels = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pixels)
user = pixels.user
user.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT]
user.SetWindowPos.restype = w.BOOL
output = repo / 'artifacts/native-geometry-foundation'
output.mkdir(parents=True, exist_ok=True)
before = pixels.product_window(args.directory, repo, focus=True)
parent, native_host = int(before['parent']), int(before['host_window'])
rect = w.RECT()
assert user.GetWindowRect(parent, ctypes.byref(rect))
original = (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
report = {'before': before, 'original_owner_bounds': original, 'passed': False}
try:
    # Move slightly left, remaining inside the current display and keeping size.
    assert user.SetWindowPos(parent, None, original[0] - 25, original[1] + 10, original[2], original[3], 0x14)
    time.sleep(.4)
    moved = pixels.product_window(args.directory, repo, focus=True)
    assert moved['bounds'][0] == before['bounds'][0] - 25
    assert moved['bounds'][1] == before['bounds'][1] + 10
    assert moved['bounds'][2] - moved['bounds'][0] == before['bounds'][2] - before['bounds'][0]
    image, evidence = pixels.capture_product_window(args.directory, repo)
    image.save(output / 'native-ui-owner-moved.png')
    report['moved'] = evidence
    user.ShowWindow(parent, 6)
    time.sleep(.4)
    assert user.IsIconic(parent)
    assert not user.IsWindowVisible(native_host), 'Native surface remained visible after owner minimization'
    report['minimized_native_hidden'] = True
finally:
    user.ShowWindow(parent, 9)
    user.SetWindowPos(parent, None, *original, 0x14)
    time.sleep(.4)
    restored = pixels.product_window(args.directory, repo, focus=True)
    assert restored['bounds'] == before['bounds'], 'Native view failed to follow restored owner'
    report['restored'] = restored
report['passed'] = True
(output / 'native-window-lifecycle.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps({'passed': True, 'owner_move': True, 'minimized_hidden': True, 'restored_bounds': restored['bounds']}))
