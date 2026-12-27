"""Small staging fixtures verify explicit runtime closure and model identity."""
import hashlib
import importlib.util
import json
from pathlib import Path
import runpy

import pytest

spec = importlib.util.spec_from_file_location('runtime_assets_test', Path(__file__).parents[1] / 'portable_runtime_assets.py')
assets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(assets)


@pytest.fixture
def native_package(tmp_path):
    source, target = tmp_path / 'source', tmp_path / 'staged'
    for root in (source, target):
        for name in ('__init__.py', 'context.py', 'runtime.py', 'nested/new_module.py'):
            path = root / 'particraft_native' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# maintained ' + name, 'utf-8')
    return source, target


def test_native_runtime_closure_discovers_all_maintained_modules(native_package):
    source, target = native_package
    assert assets.verify_native_runtime(target, source) == [
        'particraft_native/__init__.py', 'particraft_native/context.py',
        'particraft_native/nested/new_module.py', 'particraft_native/runtime.py']


@pytest.mark.parametrize('change', ['missing', 'retired', 'modified'])
def test_native_runtime_closure_rejects_incomplete_stale_or_changed_modules(native_package, change):
    source, target = native_package
    module = target / 'particraft_native/nested/new_module.py'
    if change == 'missing':
        module.unlink()
    elif change == 'retired':
        (target / 'particraft_native/retired.py').write_text('# obsolete', 'utf-8')
    else:
        module.write_text('# previous build', 'utf-8')
    with pytest.raises(ValueError, match='Native bridge module'):
        assets.verify_native_runtime(target, source)


def test_native_runtime_closure_rejects_an_empty_maintained_source(tmp_path):
    with pytest.raises(ValueError, match='Maintained native bridge package is incomplete'):
        assets.verify_native_runtime(tmp_path / 'staged', tmp_path / 'source')


def test_independent_agent_runtime_closure_verifies_required_modules(tmp_path):
    python_root = tmp_path / 'python'
    pkg = python_root / 'Lib' / 'site-packages' / 'particraft_agent'
    pkg.mkdir(parents=True)
    for name in (*assets.INDEPENDENT_AGENT_REQUIRED_MODULES, 'telemetry.py'):
        (pkg / name).write_text('# ' + name, encoding='utf-8')
    members = assets.verify_independent_agent_runtime(python_root)
    assert 'particraft_agent/__main__.py' in members
    assert 'particraft_agent/telemetry.py' in members


def test_independent_agent_runtime_missing_module_is_rejected(tmp_path):
    python_root = tmp_path / 'python'
    pkg = python_root / 'Lib' / 'site-packages' / 'particraft_agent'
    pkg.mkdir(parents=True)
    (pkg / '__init__.py').write_text('', encoding='utf-8')
    with pytest.raises(ValueError, match='__main__.py'):
        assets.verify_independent_agent_runtime(python_root)


def test_stage_dictation_is_a_safe_noop_and_does_not_copy_whisper_weights(tmp_path):
    source, target = tmp_path / 'live-models', tmp_path / 'staged-models'
    source.mkdir()
    (source / 'whisper-base-q8_0.bin').write_bytes(b'large local weights')
    assert assets.stage_dictation(source, target, {'filename': 'whisper-base-q8_0.bin'}) is None
    assert not target.exists()


def test_prune_headless_vtk_keeps_pe_closure_and_rewrites_umbrella_imports(tmp_path):
    python_root = tmp_path / 'python'
    site = python_root / 'Lib' / 'site-packages'
    vtk_mods = site / 'vtkmodules'
    vtk_libs = site / 'vtk.libs'
    vtk_mods.mkdir(parents=True)
    vtk_libs.mkdir(parents=True)

    (vtk_mods / 'vtkCommonCore.cp313-win_amd64.pyd').write_bytes(b'keep')
    (vtk_mods / 'vtkIOXML.cp313-win_amd64.pyd').write_bytes(b'keep')
    (vtk_mods / 'vtkRenderingOpenGL2.cp313-win_amd64.pyd').write_bytes(b'drop-opengl')
    (vtk_mods / 'vtkImagingOpenGL2.cp313-win_amd64.pyd').write_bytes(b'drop-img-opengl')
    (vtk_mods / 'vtkChartsCore.cp313-win_amd64.pyd').write_bytes(b'drop-charts')
    (vtk_libs / 'vtkCommonCore-9.5.2.dll').write_bytes(b'keep-dll')
    (vtk_libs / 'vtkRenderingOpenGL2-9.5.2.dll').write_bytes(b'drop-dll')
    (site / 'vtk.py').write_text(
        'from vtkmodules.vtkCommonCore import *\n'
        'from vtkmodules.vtkRenderingOpenGL2 import *\n'
        'from vtkmodules.vtkIOXML import *\n',
        encoding='utf-8',
    )
    (vtk_mods / 'all.py').write_text(
        'from .vtkCommonCore import *\n'
        'from .vtkChartsCore import *\n'
        'from .vtkIOXML import *\n',
        encoding='utf-8',
    )

    orig_read = assets.read_pe_imports
    assets.read_pe_imports = lambda p: {'vtkcommoncore-9.5.2.dll'} if 'vtkCommonCore' in p.name else set()
    try:
        report = assets.prune_headless_vtk(python_root, verify=False)
    finally:
        assets.read_pe_imports = orig_read

    assert report['pruned'] is True
    assert report['removed_pyds'] == 3
    assert report['removed_dlls'] == 1
    assert (vtk_mods / 'vtkCommonCore.cp313-win_amd64.pyd').is_file()
    assert not (vtk_mods / 'vtkRenderingOpenGL2.cp313-win_amd64.pyd').exists()
    assert not (vtk_mods / 'vtkImagingOpenGL2.cp313-win_amd64.pyd').exists()
    assert not (vtk_libs / 'vtkRenderingOpenGL2-9.5.2.dll').exists()
    assert 'vtkRenderingOpenGL2' not in (site / 'vtk.py').read_text(encoding='utf-8')
    assert 'vtkChartsCore' not in (vtk_mods / 'all.py').read_text(encoding='utf-8')
    assert 'vtkCommonCore' in (site / 'vtk.py').read_text(encoding='utf-8')


def development_checkout(tmp_path, *, include_independent_agent: bool = True):
    script = tmp_path / 'scripts/prepare-preprocessing-development.py'
    script.parent.mkdir()
    script.write_bytes((Path(__file__).parents[1] / script.name).read_bytes())
    source = tmp_path / 'packaging/preprocessing'
    records = {}
    for name in ('solver-reference', 'result-reader'):
        folder = source / name
        folder.mkdir(parents=True)
        sample = folder / 'manifest.json'
        payload = ('{"asset":"' + name + '"}').encode()
        sample.write_bytes(payload)
        records[name + '/manifest.json'] = hashlib.sha256(payload).hexdigest()
    (source / 'assets-manifest.json').write_text(json.dumps(dict(files=records)), 'utf-8')
    (tmp_path / 'packaging/windows').mkdir(parents=True)
    (tmp_path / 'packaging/windows/mpm-runtime.lock.json').write_text('{}', 'utf-8')
    (tmp_path / '.local/runtime').mkdir(parents=True)
    if include_independent_agent:
        agent_entry = tmp_path / '.local/runtime/python/Lib/site-packages/particraft_agent/__main__.py'
        agent_entry.parent.mkdir(parents=True)
        agent_entry.write_text('# particraft_agent', 'utf-8')
    return script


def test_maintenance_bootstrap_configures_independent_python_agent_distribution(tmp_path, monkeypatch):
    import sys
    script = development_checkout(tmp_path, include_independent_agent=True)
    monkeypatch.setattr(sys, 'argv', [str(script)])
    runpy.run_path(str(script), run_name='__main__')
    dist = json.loads((tmp_path / '.local/runtime/particraft-distribution.json').read_text('utf-8'))
    assert 'particraft_agent' in dist['included']
    assert not (tmp_path / '.local/runtime/agent').exists()


def test_maintenance_bootstrap_requires_staged_independent_python_agent(tmp_path, monkeypatch):
    import sys
    script = development_checkout(tmp_path, include_independent_agent=False)
    monkeypatch.setattr(sys, 'argv', [str(script)])
    with pytest.raises(RuntimeError, match='particraft_agent'):
        runpy.run_path(str(script), run_name='__main__')


def test_embedded_python_keeps_external_gmsh_and_refreshes_dist_info_notices(tmp_path, monkeypatch):
    import importlib.metadata
    import sys
    from types import SimpleNamespace
    from zipfile import ZipFile

    script = tmp_path / 'scripts/prepare-python-runtime.py'
    script.parent.mkdir()
    script.write_bytes((Path(__file__).parents[1] / script.name).read_bytes())
    downloads = tmp_path / '.local/downloads'
    downloads.mkdir(parents=True)
    with ZipFile(downloads / 'python-3.13.5-embed-amd64.zip', 'w') as archive:
        archive.writestr('python313.zip', b'fixture')
    windows = tmp_path / 'packaging/windows'
    windows.mkdir(parents=True)
    (windows / 'sitecustomize.py').write_bytes(b'')
    site = tmp_path / 'source/Lib/site-packages'
    runtime = tmp_path / '.local/runtime/python'
    license_path = Path('example-1.dist-info/licenses/subdir/NOTICE.txt')
    external = Path('share/doc/gmsh/LICENSE.txt')
    files = {
        site / license_path: b'new',
        site / 'gmsh.py': b'# fixture',
        site.parent / 'gmsh-4.15.dll': b'fixture',
        site.parent.parent / external: b'original Gmsh notice',
        runtime / 'Lib/site-packages' / license_path: b'old',
    }
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def distribution(name):
        members = ['gmsh.py', '../../' + external.as_posix()] if name == 'gmsh' else [license_path]
        return SimpleNamespace(metadata={'Name': name}, version='1', requires=[],
                               files=members, locate_file=site.joinpath)

    monkeypatch.setattr(importlib.metadata, 'distribution', distribution)
    monkeypatch.setattr(sys, 'argv', [str(script), '--preprocessing'])
    runpy.run_path(str(script), run_name='__main__')
    assert (runtime / external).read_bytes() == b'original Gmsh notice'
    assert (runtime / 'Lib/gmsh-4.15.dll').read_bytes() == b'fixture'
    assert (runtime / 'Lib/site-packages' / license_path).read_bytes() == b'new'
