"""Create a self-contained embedded runtime from a pinned installed environment.

The source environment is an explicit bootstrap input. Distributed Python never
searches its site-packages; dependency names, versions and copied files are recorded.
"""
import argparse
from importlib.metadata import distribution
import json
from pathlib import Path
import shutil
import zipfile
from packaging.requirements import Requirement

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('--cuda', type=Path)
parser.add_argument('--preprocessing', action='store_true', help='CPU geometry/mesh runtime without CUDA or numerical engines')
parser.add_argument('--precision-cad', action='store_true', help='Stage the independent CAD development runtime')
parser.add_argument('--independent-agent', action='store_true', help='Stage the independent Agent dependencies')
args = parser.parse_args()
if args.preprocessing and args.cuda:
    parser.error('The preprocessing runtime does not accept CUDA.')
if args.cuda:
    cuda_version = json.loads((args.cuda / 'version.json').read_text(encoding='utf8'))['cuda']['version']
    if cuda_version.split('.')[0] != '12':
        parser.error('The pinned MPM delivery requires CUDA 12; CUDA 13 DLLs cannot be substituted.')
runtime = root / '.local/runtime/python'
runtime.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(root / '.local/downloads/python-3.13.5-embed-amd64.zip') as archive:
    archive.extractall(runtime)
site = runtime / 'Lib/site-packages'
site.mkdir(parents=True, exist_ok=True)
# CUDA 12.9 is the supported source-toolkit baseline for the current Windows
# runtime. CuPy's CUDA 13 wheel asks Windows for cublas64_13.dll, while the
# toolkit we bundle provides cublas64_12.dll; that mismatch only appears once
# the pressure/flow coupling reaches a BLAS operation. Keep the wheel family
# aligned with the toolkit family so coupled jobs fail during preparation,
# never after submission.
queue = ['numpy', 'scipy', 'PyYAML', 'matplotlib', 'imageio', 'shapely', 'pyvista', 'vtk', 'gmsh']
if args.precision_cad:
    queue.append('cadquery-ocp-novtk')
if args.independent_agent:
    queue.extend(['httpx', 'websockets'])
queue += ['jsonschema'] if args.preprocessing else ['cupy-cuda12x']
if args.preprocessing and any((site / name).exists() for name in ('cupy', 'mpm', 'mpm_integration')):
    raise RuntimeError('Use a clean preprocessing checkout; do not mix an existing solver runtime into it.')
versions = {}
files = 0
while queue:
    name = queue.pop()
    dist = distribution(name)
    canonical = dist.metadata['Name'].lower().replace('_', '-')
    if canonical in versions:
        continue
    versions[canonical] = dist.version
    for dependency in dist.requires or []:
        req = Requirement(dependency)
        if req.marker is None or req.marker.evaluate({'extra': ''}):
            queue.append(req.name)
    base = Path(dist.locate_file('')).resolve()
    for item in dist.files or []:
        source = Path(dist.locate_file(item)).resolve()
        if not source.is_relative_to(base) or not source.is_file() or source.suffix == '.pyc':
            continue
        target = site / source.relative_to(base)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Notices can change between builds even when the byte count stays the same.
        notice = any(part.endswith('.dist-info') for part in target.parts) and (
            'licenses' in target.parts or source.name.lower().startswith(('license', 'copying', 'notice'))
        )
        if notice or not target.exists() or source.stat().st_size != target.stat().st_size:
            shutil.copy2(source, target)
            files += 1
    print(f'{canonical}=={dist.version}', flush=True)

# The Windows wheel installs both the DLL and its notice outside site-packages.
gmsh_lib = Path(distribution('gmsh').locate_file('gmsh.py')).parent.parent
gmsh_library = gmsh_lib / 'gmsh-4.15.dll'
gmsh_notice = Path('share/doc/gmsh/LICENSE.txt')
notice_target = runtime / gmsh_notice
notice_target.parent.mkdir(parents=True, exist_ok=True)
shutil.copy2(gmsh_lib.parent / gmsh_notice, notice_target)
if gmsh_library.is_file():
    shutil.copy2(gmsh_library, runtime / 'Lib' / gmsh_library.name)

if args.cuda:
    cuda = args.cuda.resolve()
    target = root / '.local/runtime/cuda'
    # Only runtime libraries, JIT headers and their notices; no compiler executable.
    for folder in ('include',):
        shutil.copytree(cuda / folder, target / folder, dirs_exist_ok=True)
    for source in (cuda / 'bin').rglob('*.dll'):
        if source.name.lower().startswith(('npp', 'nvjpeg', 'nvblas', 'cusolvermg', 'cufftw')) or '.alt.' in source.name:
            continue
        destination = target / 'bin' / source.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    for name in ('LICENSE', 'EULA.txt', 'version.json'):
        shutil.copy2(cuda / name, target / name)
    # Keep real CUDA sonames. A renamed CUDA 12 DLL is not a CUDA 13 runtime.
    # The MPM delivery installs its pinned CUDA 12 CuPy wheel into separate packages.

(runtime / 'python313._pth').write_text('python313.zip\n.\nLib/site-packages\nimport site\n', encoding='utf8')
shutil.copy2(root / 'packaging/windows/sitecustomize.py', site / 'sitecustomize.py')
(root / 'packaging/windows').mkdir(parents=True, exist_ok=True)
if not args.preprocessing:
    # The optional CAD development wheels are pinned separately with hashes.
    default_versions = {k: v for k, v in versions.items() if not k.startswith('cadquery-ocp-')}
    (root / 'packaging/windows/python-runtime.lock').write_text('\n'.join(f'{k}=={v}' for k,v in sorted(default_versions.items())) + '\n', encoding='utf8')
(root / '.local/runtime/python-manifest.json').write_text(json.dumps({'python':'3.13.5','dependencies':versions,'copied_files':files,'cuda':None if args.preprocessing else '12.9'}, indent=2), encoding='utf8')
print(f'Prepared embedded Python with {len(versions)} distributions; {files} files copied')
