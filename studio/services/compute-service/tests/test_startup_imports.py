"""Cold metadata stays light; real result reads still load the numerical reader."""
import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[3]
IMPORT_PATHS = [str(ROOT / path) for path in (
    'services/compute-service/src', 'packages/solver-sdk/src',
    'products/solver/api/src', 'packages/solver-adapter-sdk/src',
    'adapters/common', 'adapters/abaqus', 'adapters/mapdl',
)]


def isolated_python(tmp_path, program):
    script = ('import sys\nsys.path[:0] = ' + repr(IMPORT_PATHS) + '\n'
              'from pathlib import Path\nimport json\n' + program)
    result = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', '-c', script],
                            cwd=tmp_path, env=dict(os.environ, PARTICRAFT_EDITION='preprocessing'),
                            capture_output=True, text=True, encoding='utf-8', timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_fresh_service_and_empty_job_metadata_do_not_initialize_numpy(tmp_path):
    state = isolated_python(tmp_path, """
from tianix_compute.server import handler
from tianix_compute.store import ComputeStore
from tianix_compute.protocol_gateway import ProtocolGateway
from tianix_solver_api.legacy_results import LegacyResults, frame_groups
assert 'numpy' not in sys.modules
store = ComputeStore(Path('service'), 'http://127.0.0.1:1', 'fixture-only')
handler_type = handler(store, 'fixture-only', 'http://127.0.0.1:1', 'fixture-only')
gateway = ProtocolGateway(Path('metadata'), 'http://127.0.0.1:1', 'fixture-only')
jobs = gateway.jobs({})
assert jobs['jobs'] == [] and jobs['total'] == 0 and jobs['active_count'] == 0
assert store.installations() == []
legacy = LegacyResults(Path('no-history'))
assert legacy.jobs() == [] and not legacy.has('missing')
assert frame_groups(Path('no-history')) == []
print(json.dumps({'numpy_loaded': 'numpy' in sys.modules,
    'rigid_display_loaded': 'tianix_compute.rigid_display' in sys.modules,
    'result_frames_loaded': 'tianix_solver_api.result_frames' in sys.modules,
    'pointcloud_loaded': 'tianix_solver_api.pointcloud' in sys.modules}))
""")
    assert state == dict(numpy_loaded=False, rigid_display_loaded=False,
                         result_frames_loaded=False, pointcloud_loaded=False)


def test_fresh_legacy_frame_read_initializes_numpy_on_demand_and_preserves_output(tmp_path):
    import numpy as np
    run = tmp_path/'history/run'
    run.mkdir(parents=True)
    np.savez(run/'water_000001.npz', x=[[1., 2., 3.]], v=[[3., 4., 0.]], time=.25)
    (run.parent/'state.json').write_text(json.dumps(dict(
        jobs={'saved': dict(status='completed', run_dir=str(run))}, workspaces={}, files={})), encoding='utf-8')
    state = isolated_python(tmp_path, """
from tianix_solver_api.legacy_results import LegacyResults
reader = LegacyResults(Path('history'))
assert reader.jobs()[0]['job_id'] == 'saved'
assert 'numpy' not in sys.modules
frame = reader.frame('saved', 0, binary=False)
assert 'numpy' in sys.modules
binary = reader.frame('saved', 0)
print(json.dumps({'points': frame['points'], 'time': frame['time'],
    'binary_magic': binary[:4].decode('ascii'), 'total_points': frame['total_points']}))
""")
    assert state['binary_magic'] == 'MPM1' and state['total_points'] == 1
    assert state['time'] == .25
    assert state['points'][0]['position'] == [1., 2., 3.]
    assert state['points'][0]['velocity_magnitude'] == 5.
