"""Managed Gmsh worker execution and its structured diagnostics."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


def _write_ascii_msh(mesh: dict[str, object], path: Path) -> None:
    """Write the merged neutral mesh as a small, portable MSH 2.2 file."""
    lines = ['$MeshFormat', '2.2 0 8', '$EndMeshFormat', '$Nodes', str(len(mesh.get('nodes') or []))]
    for row in mesh.get('nodes', []) or []:
        lines.append(f'{int(row[0])} {float(row[1]):.16g} {float(row[2]):.16g} {float(row[3]):.16g}')
    lines.extend(['$EndNodes', '$Elements'])
    elements = [row for block in mesh.get('element_blocks', []) or []
                for row in (block.get('elements', []) if isinstance(block, dict) else [])]
    lines.append(str(len(elements)))
    for block in mesh.get('element_blocks', []) or []:
        if not isinstance(block, dict):
            continue
        gmsh_type = int(block.get('gmsh_type', 0))
        for row in block.get('elements', []) or []:
            lines.append(' '.join(str(int(value)) for value in [row[0], gmsh_type, 0, *row[1:]]))
    lines.append('$EndElements')
    path.write_text('\n'.join(lines) + '\n', encoding='ascii')


def _run_gmsh_worker_for_graph(graph_payload: dict[str, object], root: Path, output_msh: Path,
                               output_mesh_json: Path, mesh_size: float, algorithm3d: int,
                               element_order: int, optimize: bool) -> dict[str, object]:
    """Run the isolated exact-volume worker and load its complete JSON mesh."""
    worker = Path(__file__).with_name('gmsh_worker.py')
    env = {key: value for key, value in os.environ.items()
           if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA'}}
    env['PYTHONIOENCODING'] = 'utf-8'
    for blas_key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
        env.setdefault(blas_key, '1')
    request = {'graph': graph_payload, 'mesh_size': mesh_size,
               'algorithm3d': algorithm3d, 'element_order': element_order,
               'optimize': optimize, 'project_root': str(root.resolve()),
               'output_msh': str(output_msh.resolve()), 'output_mesh_json': str(output_mesh_json.resolve())}
    process = subprocess.run(
        [sys.executable, '-I', '-X', 'utf8', str(worker)],
        input=json.dumps(request, ensure_ascii=False), text=True, encoding='utf8', errors='replace',
        capture_output=True, timeout=180, cwd=root, env=env,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    raw = [line for line in process.stdout.splitlines() if line.strip()]
    payload = json.loads(raw[-1]) if raw else {}
    if process.returncode != 0 or not payload.get('ok'):
        raise ValueError(_format_gmsh_worker_error(payload, process.stderr))
    return json.loads(output_mesh_json.read_text(encoding='utf8'))


def _format_gmsh_worker_error(payload: dict[str, object], stderr: str = '') -> str:
    """Turn worker diagnostics into a concise actionable Agent message."""
    message = str(payload.get('error') or stderr[-4000:] or 'Gmsh 体网格进程未返回结果')
    diagnostic = payload.get('diagnostic')
    if isinstance(diagnostic, dict) and diagnostic.get('kind') == 'cad_unit_conflict':
        source = diagnostic.get('source_units')
        target = diagnostic.get('target_units')
        expected = diagnostic.get('expected_scale')
        feature_id = diagnostic.get('feature_id')
        return (f'{message} 单位诊断：特征 {feature_id} 的源单位为 {source}、目标单位为 {target}，'
                f'正确换算比例应为 {expected:g}；请只保留 source_units，或把 unit_scale 改为该值。')
    return message
