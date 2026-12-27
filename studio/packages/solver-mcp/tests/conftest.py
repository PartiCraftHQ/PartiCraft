"""Portable repository imports and isolated public CPU reader installation."""
import importlib.util
import json
from pathlib import Path
import shutil
import sys

import pytest


ROOT = Path(__file__).resolve().parents[3]
for relative in (
    'packages/solver-mcp/src',
    'packages/solver-sdk/src',
    'packages/solver-adapter-sdk/src',
    'packages/preprocessing/src',
    'packages/cad-runtime/src',
    'packages/plotting/src',
    'packages/solver-mcp/tests',
):
    candidate = ROOT / relative
    path = str(candidate)
    if candidate.is_dir() and path not in sys.path:
        sys.path.insert(0, path)


@pytest.fixture
def public_cpu_reader(tmp_path_factory, monkeypatch):
    """Use frozen public readers and real NumPy/VTK, never a user's installation."""
    from tianix_solver_mcp import full_results

    for name in ('numpy', 'vtkmodules'):
        if importlib.util.find_spec(name) is None:
            pytest.skip(f'Public CPU result decoding requires {name} in the test interpreter')
    installation_root = tmp_path_factory.mktemp('public-cpu-reader')
    packages = installation_root / 'packages'
    source = Path(__file__).parent / 'fixtures/public_cpu_reader'
    shutil.copytree(source / 'mpm_integration', packages / 'mpm_integration')
    installation = installation_root / 'installation.json'
    installation.write_text(json.dumps(dict(python=sys.executable,
        package_alias=str(packages), installation_root=str(installation_root))), encoding='utf-8')
    worker = installation_root / 'worker.py'
    # The maintained worker deliberately removes site-packages. Restore only
    # this test interpreter's binary dependency locations after its real SDK
    # identity checks; reader/VTK/hash/field/lazy-broker code remains unchanged.
    worker.write_text('''import ast, importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location('public_cpu_worker', WORKER)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
activate = module.activate_public_sdk
def test_installation(path):
    activate(path)
    sys.path.extend(DEPENDENCIES)
module.activate_public_sdk = test_installation
globals().update({name: value for name, value in vars(module).items() if not name.startswith('__')})
if __name__ == '__main__':
    # Execute the maintained CLI itself, so argument/receipt/error behavior
    # cannot drift into a second test-only implementation.
    entry = ast.parse(Path(module.__file__).read_text(encoding='utf-8')).body[-1]
    assert isinstance(entry, ast.If) and ast.unparse(entry.test) == "__name__ == '__main__'"
    module.__dict__['__name__'] = '__main__'
    exec(compile(ast.Module(body=[entry], type_ignores=[]), module.__file__, 'exec'), module.__dict__)
'''.replace('WORKER', repr(str(Path(full_results.__file__).with_name('full_result_worker.py'))))
   .replace('DEPENDENCIES', repr([p for p in sys.path if 'site-packages' in p.lower() or 'dist-packages' in p.lower()])),
        encoding='utf-8')
    monkeypatch.setattr(full_results, 'runtime_helper', lambda solver_id=None: (
        dict(python=sys.executable, worker=str(worker)), installation))
    return installation

