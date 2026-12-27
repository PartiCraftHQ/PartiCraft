import json
import os
from pathlib import Path
import subprocess
import sys
import numpy as np
import pytest
from tianix_solver_mcp.project_script import ScientificScript
from tianix_solver_mcp.parameter_report import parameter_report


@pytest.mark.parametrize('source', [
    'import os', 'x = np.__dict__', 'x = open("secret")',
    'np.savez("../outside.npz", x=[1])', 'np.savez("results/result.npz", x=[1])',
    'x = pv.read("inputs/link.vtm")',
    'x = np.array([1], dtype="object")', 'for i in [1]:\n    x = i',
])
def test_forbids_ambient_access_and_unbounded_operations(tmp_path, source):
    with pytest.raises((ValueError, KeyError)):
        ScientificScript(tmp_path).run(source)
    assert not (tmp_path.parent/'outside.npz').exists()


def test_isolated_worker_finds_geometry_libraries_under_cmd_environment(tmp_path):
    env = {k:v for k,v in os.environ.items() if k.upper() in {'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','USERPROFILE','APPDATA','LOCALAPPDATA'}}
    source = 'import numpy as np\nx=np.linspace(0,1,9)\nX,Y=np.meshgrid(x,x)\nz=0.1+0.1*np.sin(X*np.pi)*np.sin(Y*np.pi)\nnp.savez("inputs/terrain.npz",x=x,y=x,heights=z)'
    python = os.environ.get('TIANIX_TEST_PYTHON', sys.executable)
    result = subprocess.run([python, '-I', '-X', 'utf8', str(Path(__file__).resolve().parents[1]/'src/tianix_solver_mcp/project_script.py')],
        input=json.dumps(dict(root=str(tmp_path), source=source)), capture_output=True, text=True, encoding='utf8', env=env, timeout=35)
    assert result.returncode == 0, result.stderr
    assert len(json.loads(result.stdout)['assets']) == 1
    with np.load(tmp_path/'inputs/terrain.npz',allow_pickle=False) as data:
        assert data['heights'].shape == (9,9)


def test_parameter_table_keeps_all_explicit_values_and_assumptions():
    result = parameter_report(dict(material=dict(E=100000,nu=.3),loads=dict(body_acceleration=[0,0,-9.81])),
                              ['材料按均匀弹性体假设'], dict(count=1000,spacing=.01))
    assert len(result['rows']) == 5
    assert '弹性模量（Pa）' in result['table']
    assert '真实粒子数量' in result['table']
    assert '-9.81' in result['table']
    assert '材料按均匀弹性体假设' in result['document']
