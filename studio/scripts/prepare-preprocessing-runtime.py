"""Stage a portable no-solver distribution without modifying the live runtime."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
from importlib.metadata import distributions

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('--output', type=Path, required=True)
parser.add_argument('--refresh-readers', action='store_true')
parser.add_argument('--independent-cad', action='store_true')
parser.add_argument('--independent-agent', action='store_true', default=True,
                    help='Use independent Python Agent (particraft_agent, sole maintained runtime)')
args = parser.parse_args()
target = args.output.resolve()
allowed = (root / '.local/build').resolve()
if not target.is_relative_to(allowed) or target.name != 'runtime' or (target.exists() and not args.refresh_readers):
    raise SystemExit('Use a new .local/build/<build>/runtime directory; existing runtimes are never overwritten.')
source = root / '.local/runtime'
if args.refresh_readers:
    if json.loads((target / 'particraft-distribution.json').read_text(encoding='utf8'))['edition'] != 'preprocessing':
        raise RuntimeError('Reader refresh only accepts an existing preprocessing staging directory')
else:
    target.mkdir(parents=True)


def ignore(directory, names):
    return [name for name in names if name in ('__pycache__', '.git', '.pytest_cache', 'staging', 'ccx.exe')
            or name.endswith(('.pyc', '.log')) or runtime_assets.private_runtime_file(name)
            or name.startswith(('cupy', 'fastrlock'))]


asset_spec = importlib.util.spec_from_file_location('portable_runtime_assets', root / 'scripts/portable_runtime_assets.py')
runtime_assets = importlib.util.module_from_spec(asset_spec)
asset_spec.loader.exec_module(runtime_assets)

# Explicit components prevent accidental inclusion of solver deliveries, CUDA,
# local Whisper weights, FFmpeg binaries, credentials, projects, logs, and caches.
vtk_prune_report = None
if not args.refresh_readers:
    components = ['python']
    if not args.independent_cad:
        components += ['skills', 'studio']
    for name in components:
        print('Staging ' + name, flush=True)
        shutil.copytree(source / name, target / name, ignore=ignore)
    # Older embedded Python builds omitted the wheel's out-of-tree Gmsh notice.
    notice = target / 'python/share/doc/gmsh/LICENSE.txt'
    if not notice.is_file() or not notice.stat().st_size:
        notice.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / 'third_party/precision-cad/Gmsh-LICENSE.txt', notice)
    vtk_prune_report = runtime_assets.prune_headless_vtk(target / 'python', verify=True)
    if vtk_prune_report.get('pruned'):
        saved_mb = vtk_prune_report['saved_bytes'] / (1024 * 1024)
        print(
            f"Pruned headless VTK: removed {vtk_prune_report['removed_pyds']} pyds and "
            f"{vtk_prune_report['removed_dlls']} dlls ({saved_mb:.1f} MB saved), self-check passed.",
            flush=True,
        )
    if args.independent_cad:
        (target / 'studio').mkdir()
        for name in ('profile.py', 'particraft.ico'):
            shutil.copy2(source / 'studio' / name, target / 'studio' / name)
        shutil.copytree(source / 'skills', target / 'skills', ignore=ignore)

lock = json.loads((source / 'mpm-runtime.lock.json').read_text(encoding='utf8'))
shutil.copy2(source / 'mpm-runtime.lock.json', target / 'mpm-runtime.lock.json')

# Reuse the same hash-checked public assets as the source handoff. A received
# preprocessing checkout intentionally has no private solver delivery/wheels.
spec = importlib.util.spec_from_file_location('development_export', root / 'scripts/export-development.py')
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)
assets = exporter.preprocessing_assets(lock, skip_agent=True)
reference_manifest = json.loads(assets['solver-reference/reference-manifest.json'])
if reference_manifest['source_delivery_manifest_sha256'] != lock['delivery_manifest_sha256']:
    raise RuntimeError('Public input reference does not match the product lock')
files = {}
for name, raw in assets.items():
    if not name.startswith(('solver-reference/', 'result-reader/')):
        continue
    if runtime_assets.private_runtime_file(Path(name).name):
        continue
    destination = (target / name).resolve()
    if not destination.is_relative_to(target):
        raise RuntimeError('Unsafe preprocessing asset path')
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(raw)
    files[name] = hashlib.sha256(raw).hexdigest()
if args.refresh_readers:
    print('Standalone CPU result readers staged', flush=True)
    raise SystemExit(0)

# Schema validation belongs to the CPU environment prepared by bootstrap.
# Never acquire it by opening a numerical engine wheel during packaging.
site = target / 'python/Lib/site-packages'
installed = {item.metadata['Name'].lower().replace('_', '-') for item in distributions(path=[str(site)])}
if not {'jsonschema', 'jsonschema-specifications', 'referencing', 'rpds-py'}.issubset(installed):
    raise RuntimeError('CPU schema dependencies are incomplete; run preprocessing bootstrap before packaging')
if args.independent_cad and (
    'cadquery-ocp-novtk' not in installed or not (site / 'particraft_cad/__main__.py').is_file()
):
    raise RuntimeError('The independent CAD Python runtime is not staged.')
if not {'httpx', 'websockets'}.issubset(installed) or not (site / 'particraft_agent/__main__.py').is_file():
    raise RuntimeError('The independent Agent Python runtime (particraft_agent) is not staged.')

python_manifest = dict(python='3.13.5', dependencies={
    item.metadata['Name']: item.version for item in distributions(path=[str(site)])})
(target / 'python-manifest.json').write_text(json.dumps(python_manifest, indent=2), encoding='utf8')
(target / 'particraft-distribution.json').write_text(json.dumps(dict(
    format='particraft.distribution/1', edition='preprocessing', submission_available=False,
    included=['particraft_agent', 'precision_cad',
              'gmsh', 'cartesian_grid', 'particle_conversion', 'plotting', 'result_import'],
    message='暂时缺乏计算环境，无法运行。'), ensure_ascii=False, indent=2), encoding='utf8')

for forbidden in (
    'agent', 'solvers', 'solver-bundles', 'cuda', 'mpm-launcher.py',
    'python/Lib/site-packages/mpm',
    'models/whisper-base-q8_0.bin', 'media/whisper', 'media/ffmpeg.exe', 'media/ffprobe.exe',
):
    if (target / forbidden).exists():
        raise RuntimeError('Forbidden runtime artifact unexpectedly included: ' + forbidden)

summary = dict(runtime=str(target), edition='preprocessing', references=len(files))
if vtk_prune_report:
    summary['vtk_prune'] = vtk_prune_report
print(json.dumps(summary, ensure_ascii=False), flush=True)
