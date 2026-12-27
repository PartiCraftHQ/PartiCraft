"""Prepare source-checkout preprocessing assets without a solver or CUDA."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('--independent', action='store_true', default=True,
                    help='Use independent Python Agent (particraft_agent) and precision CAD (default)')
args = parser.parse_args()
runtime = root / '.local/runtime'
assets = root / 'packaging/preprocessing'
manifest = json.loads((assets / 'assets-manifest.json').read_text('utf8'))
for name, expected in manifest['files'].items():
    # Legacy Rust agent binaries (agent/*) are retired in favor of particraft_agent.
    if name.startswith('agent/'):
        continue
    source = (assets / name).resolve()
    if not source.is_relative_to(assets.resolve()) or hashlib.sha256(source.read_bytes()).hexdigest() != expected:
        raise RuntimeError('Preprocessing asset integrity mismatch: ' + name)
for name in ('cuda', 'solvers', 'solver-bundles', 'mpm-launcher.py'):
    if (runtime / name).exists():
        raise RuntimeError('Use a clean preprocessing checkout; numerical runtime found: ' + name)
for name in ('solver-reference', 'result-reader'):
    shutil.copytree(assets / name, runtime / name, dirs_exist_ok=True)
shutil.copy2(root / 'packaging/windows/mpm-runtime.lock.json', runtime / 'mpm-runtime.lock.json')
for name in ('cupy', 'mpm', 'mpm_integration'):
    if (runtime / 'python/Lib/site-packages' / name).exists():
        raise RuntimeError('Numerical engine unexpectedly present: ' + name)
agent_entry = runtime / 'python/Lib/site-packages/particraft_agent/__main__.py'
if not agent_entry.is_file():
    raise RuntimeError('Independent Python Agent (particraft_agent) is not staged in .local/runtime/python')
modeling = ['particraft_agent', 'precision_cad']
distribution = dict(format='particraft.distribution/1', edition='preprocessing',
                    submission_available=False, message='暂时缺乏计算环境，无法运行。',
                    included=[*modeling, 'gmsh', 'cartesian_grid', 'particle_conversion', 'plotting', 'result_import', 'media'])
(runtime / 'particraft-distribution.json').write_text(json.dumps(distribution, ensure_ascii=False, indent=2), 'utf8')
print(json.dumps(dict(edition='preprocessing', solver_included=False, cuda_included=False,
                     submission_available=False, agent='particraft_agent'), ensure_ascii=False))
