"""Stage explicit, verified runtime members and prune headless VTK binaries."""
from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

def private_runtime_file(name: str) -> bool:
    lower = name.casefold()
    if name == '.env.example':
        return False
    return any(fnmatchcase(lower, pattern) for pattern in (
        '.env', '.env.*', 'credentials.env', '*.db', '*.sqlite*', 'auth*.json', '*oauth*.json',
    ))


INDEPENDENT_AGENT_REQUIRED_MODULES = (
    '__init__.py',
    '__main__.py',
    'agent.py',
    'websocket.py',
)

HEADLESS_VTK_KEEP_PREFIXES = (
    'vtkCommon',
    'vtkFilters',
    'vtkIOCore',
    'vtkIOXML',
    'vtkIOGeometry',
    'vtkIOLegacy',
    'vtkIOPLY',
    'vtkIOImage',
    'vtkIOParallelXML',
    'vtkImaging',
    'vtkParallelCore',
)

HEADLESS_VTK_EXCLUDE_TOKENS = (
    'OpenGL2',
    'RayTracing',
    'Rendering',
    'Interaction',
    'Charts',
    'Views',
    'OpenXR',
    'Qt',
)


def verify_native_runtime(studio: Path, maintained_studio: Path) -> list[str]:
    """Verify the complete maintained bridge package without external CAD imports.

    Discover all Python members so a newly extracted module automatically
    becomes part of the portable runtime closure and its source identity.
    """
    source, target = maintained_studio / 'particraft_native', studio / 'particraft_native'
    expected = {path.relative_to(source).as_posix(): path for path in source.rglob('*.py')}
    if not {'__init__.py', 'context.py', 'runtime.py'} <= expected.keys():
        raise ValueError('Maintained native bridge package is incomplete')
    actual = {path.relative_to(target).as_posix(): path for path in target.rglob('*.py')}
    if expected.keys() != actual.keys():
        raise ValueError('Native bridge module inventory differs from maintained source')
    for name in sorted(expected):
        if actual[name].read_bytes() != expected[name].read_bytes():
            raise ValueError('Native bridge module differs from maintained source: ' + name)
    return ['particraft_native/' + name for name in sorted(expected)]


def verify_independent_agent_runtime(python_root: Path) -> list[str]:
    """Verify the staged independent Python Agent (particraft_agent) inside python/Lib/site-packages."""
    pkg = Path(python_root) / 'Lib' / 'site-packages' / 'particraft_agent'
    if not pkg.is_dir():
        raise ValueError(f'Independent Python Agent package missing: {pkg}')
    found = {path.relative_to(pkg).as_posix() for path in pkg.rglob('*.py')}
    missing = [name for name in INDEPENDENT_AGENT_REQUIRED_MODULES if name not in found]
    if missing:
        raise ValueError('Independent Python Agent package is incomplete; missing: ' + ', '.join(missing))
    return ['particraft_agent/' + name for name in sorted(found)]


def stage_dictation(source: Path, target: Path, lock: dict) -> None:
    """Deprecated no-op: bundled offline Whisper dictation weights are no longer shipped."""
    return None


def read_pe_imports(pe_path: Path) -> set[str]:
    """Return lowercase imported DLL names from a Windows PE32/PE32+ binary."""
    data = pe_path.read_bytes()
    if len(data) < 0x40 or data[:2] != b'MZ':
        return set()
    pe_offset = struct.unpack_from('<I', data, 0x3C)[0]
    if pe_offset + 24 > len(data) or data[pe_offset:pe_offset + 4] != b'PE\0\0':
        return set()
    num_sections = struct.unpack_from('<H', data, pe_offset + 6)[0]
    optional_size = struct.unpack_from('<H', data, pe_offset + 20)[0]
    optional_offset = pe_offset + 24
    if optional_offset + 2 > len(data):
        return set()
    magic = struct.unpack_from('<H', data, optional_offset)[0]
    if magic == 0x20B:  # PE32+
        data_dir_offset = optional_offset + 112
    elif magic == 0x10B:  # PE32
        data_dir_offset = optional_offset + 96
    else:
        return set()
    if data_dir_offset + 16 > len(data):
        return set()
    import_rva, _ = struct.unpack_from('<II', data, data_dir_offset + 8)
    if not import_rva:
        return set()

    section_offset = optional_offset + optional_size
    sections: list[tuple[int, int, int]] = []
    for idx in range(num_sections):
        entry = section_offset + idx * 40
        if entry + 40 > len(data):
            break
        vsize, va, rsize, roff = struct.unpack_from('<IIII', data, entry + 8)
        sections.append((va, max(vsize, rsize), roff))

    def rva_to_offset(rva: int) -> int | None:
        for va, span, roff in sections:
            if va <= rva < va + span:
                return roff + (rva - va)
        return None

    offset = rva_to_offset(import_rva)
    if offset is None:
        return set()
    imports: set[str] = set()
    while offset + 20 <= len(data):
        oft, _ts, _fc, name_rva, ft = struct.unpack_from('<IIIII', data, offset)
        if oft == 0 and name_rva == 0 and ft == 0:
            break
        name_off = rva_to_offset(name_rva)
        if name_off is not None and name_off < len(data):
            end = data.find(b'\0', name_off)
            if end != -1:
                dll_name = data[name_off:end].decode('ascii', errors='ignore').strip().lower()
                if dll_name:
                    imports.add(dll_name)
        offset += 20
    return imports


def _is_headless_vtk_pyd(filename: str) -> bool:
    stem = filename.split('.', 1)[0]
    if not stem.startswith(HEADLESS_VTK_KEEP_PREFIXES):
        return False
    return not any(token in stem for token in HEADLESS_VTK_EXCLUDE_TOKENS)


def _rewrite_vtk_umbrella_file(path: Path, kept_modules: set[str]) -> None:
    if not path.is_file():
        return
    pattern = re.compile(r'^\s*from\s+(?:vtkmodules\.|\.)(vtk[A-Za-z0-9_]+)\s+import\s+\*\s*$')
    lines = path.read_text(encoding='utf-8').splitlines(keepends=True)
    filtered = []
    for line in lines:
        match = pattern.match(line.strip())
        if match and match.group(1) not in kept_modules:
            continue
        filtered.append(line)
    path.write_text(''.join(filtered), encoding='utf-8')


def _verify_pruned_vtk_runtime(python_root: Path) -> None:
    python_exe = python_root / 'python.exe'
    if not python_exe.is_file():
        raise RuntimeError(f'Packaged Python interpreter missing for VTK verification: {python_exe}')
    probe_code = r'''
import tempfile
from fnmatch import fnmatchcase
from pathlib import Path
import numpy as np
import vtk
import pyvista as pv
from vtkmodules.vtkIOXML import vtkXMLUnstructuredGridReader, vtkXMLUnstructuredGridWriter
from vtkmodules.vtkFiltersModeling import vtkSelectEnclosedPoints
from vtkmodules.vtkCommonCore import vtkPoints
from vtkmodules.vtkCommonDataModel import vtkPolyData

# 1. Verify vtkSelectEnclosedPoints on a closed PyVista surface
box = pv.Box(bounds=(-1.0, 1.0, -1.0, 1.0, -1.0, 1.0)).triangulate()
pts = vtkPoints()
pts.InsertNextPoint(0.0, 0.0, 0.0)
pts.InsertNextPoint(5.0, 5.0, 5.0)
query = vtkPolyData()
query.SetPoints(pts)
selector = vtkSelectEnclosedPoints()
selector.SetInputData(query)
selector.SetSurfaceData(box)
selector.Update()
assert selector.IsInside(0) == 1, "center point must be inside box"
assert selector.IsInside(1) == 0, "far point must be outside box"

# 2. Verify .vtu write & read roundtrip via VTK XML reader + PyVista
with tempfile.TemporaryDirectory(prefix='particraft-vtk-verify-') as tmp:
    vtu_path = Path(tmp) / 'probe.vtu'
    grid = pv.UnstructuredGrid(box.cast_to_unstructured_grid())
    grid.point_data['pressure'] = np.arange(grid.n_points, dtype=np.float64)
    writer = vtkXMLUnstructuredGridWriter()
    writer.SetFileName(str(vtu_path))
    writer.SetInputData(grid)
    assert writer.Write() == 1, "vtkXMLUnstructuredGridWriter failed"

    reader = vtkXMLUnstructuredGridReader()
    reader.SetFileName(str(vtu_path))
    reader.Update()
    out = reader.GetOutput()
    assert out.GetNumberOfPoints() == grid.n_points

    loaded = pv.read(str(vtu_path))
    assert loaded.n_points == grid.n_points
    assert 'pressure' in loaded.point_data
print('VTK_HEADLESS_VERIFY_OK')
'''
    with tempfile.TemporaryDirectory(prefix='particraft-vtk-probe-') as tmp_dir:
        proc = subprocess.run(
            [str(python_exe), '-I', '-B', '-X', 'utf8', '-c', probe_code],
            cwd=tmp_dir,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=60,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    if proc.returncode != 0 or 'VTK_HEADLESS_VERIFY_OK' not in proc.stdout:
        detail = (proc.stderr or proc.stdout or '').strip()[-800:]
        raise RuntimeError(f'Headless VTK self-check failed after pruning (rc={proc.returncode}): {detail}')


def prune_headless_vtk(python_root: Path, *, verify: bool = True) -> dict:
    """Prune unused desktop GUI/OpenGL2/RayTracing/Charts VTK binaries using PE import closure."""
    site_packages = Path(python_root) / 'Lib' / 'site-packages'
    vtk_libs = site_packages / 'vtk.libs'
    vtk_modules = site_packages / 'vtkmodules'
    if not vtk_libs.is_dir() or not vtk_modules.is_dir():
        return {'pruned': False, 'removed_pyds': 0, 'removed_dlls': 0, 'saved_bytes': 0}

    all_pyds = sorted(vtk_modules.rglob('*.pyd'))
    top_pyds_by_stem: dict[str, Path] = {}
    kept_pyds_set: set[Path] = set()

    for pyd in all_pyds:
        if pyd.parent == vtk_modules:
            stem = pyd.name.split('.', 1)[0]
            top_pyds_by_stem[stem.lower()] = pyd
            if _is_headless_vtk_pyd(pyd.name):
                kept_pyds_set.add(pyd)
        else:
            # Preserve any non-top-level helper extension inside subpackages
            kept_pyds_set.add(pyd)

    dll_map = {dll.name.lower(): dll for dll in vtk_libs.glob('*.dll')}
    required_dlls: set[str] = set()
    queue: list[Path] = list(kept_pyds_set)
    while queue:
        current = queue.pop()
        for imported in read_pe_imports(current):
            if imported in dll_map and imported not in required_dlls:
                required_dlls.add(imported)
                queue.append(dll_map[imported])
                # VTK Python wrappers import sibling vtkmodules.<Name> extensions
                # corresponding to linked vtk<Name>-<ver>.dll libraries.
                dll_stem = imported.split('-', 1)[0]
                sibling_pyd = top_pyds_by_stem.get(dll_stem)
                if sibling_pyd is not None and sibling_pyd not in kept_pyds_set:
                    kept_pyds_set.add(sibling_pyd)
                    queue.append(sibling_pyd)

    kept_pyds = sorted(kept_pyds_set)
    kept_module_names = {pyd.name.split('.', 1)[0] for pyd in kept_pyds if pyd.parent == vtk_modules}
    removed_pyds = [pyd for pyd in all_pyds if pyd not in kept_pyds_set]
    removed_dlls = [dll for key, dll in sorted(dll_map.items()) if key not in required_dlls]

    saved_bytes = 0
    for pyd in removed_pyds:
        saved_bytes += pyd.stat().st_size
        pyd.unlink()
        pyi = pyd.with_name(pyd.name.split('.', 1)[0] + '.pyi')
        if pyi.is_file():
            saved_bytes += pyi.stat().st_size
            pyi.unlink()

    for dll in removed_dlls:
        saved_bytes += dll.stat().st_size
        dll.unlink()

    _rewrite_vtk_umbrella_file(site_packages / 'vtk.py', kept_module_names)
    _rewrite_vtk_umbrella_file(vtk_modules / 'all.py', kept_module_names)

    if verify:
        _verify_pruned_vtk_runtime(Path(python_root))

    return {
        'pruned': True,
        'kept_pyds': len(kept_pyds),
        'removed_pyds': len(removed_pyds),
        'kept_dlls': len(required_dlls),
        'removed_dlls': len(removed_dlls),
        'saved_bytes': saved_bytes,
    }
