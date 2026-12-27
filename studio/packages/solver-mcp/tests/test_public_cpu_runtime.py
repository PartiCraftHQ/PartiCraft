"""The synthetic reader setup must retain production bootstrap identity checks."""
import hashlib
import json
from pathlib import Path

import pytest

from tianix_solver_mcp import full_results, native_geometry


@pytest.mark.parametrize('condition', ['ready', 'foreign-solver', 'missing-python'])
def test_runtime_helper_checks_a_fixture_installation_without_user_runtime(tmp_path, monkeypatch, condition):
    solver = dict(id='fixture-solver', version='1', build='fixture-build')
    (tmp_path / 'mpm-runtime.lock.json').write_text(json.dumps(dict(directory='fixture', solver=solver)), encoding='utf-8')
    installation = tmp_path / 'solvers/fixture/installation.json'
    installation.parent.mkdir(parents=True)
    installation.write_text(json.dumps(dict(solver=solver if condition != 'foreign-solver' else dict(solver, build='other'))), encoding='utf-8')
    python = tmp_path / 'python/python.exe'
    if condition != 'missing-python':
        python.parent.mkdir()
        python.write_bytes(b'test path only; never executed')
    monkeypatch.setattr(native_geometry, 'runtime_root', lambda: tmp_path)
    if condition == 'ready':
        helper, actual = full_results.runtime_helper()
        assert actual == installation and helper['python'] == str(python)
        assert Path(helper['worker']).name == 'full_result_worker.py'
    else:
        with pytest.raises(ValueError, match='身份不一致' if condition == 'foreign-solver' else '缺少产品捆绑'):
            full_results.runtime_helper()


def test_public_reader_fixture_matches_its_frozen_delivery_provenance():
    fixture = Path(__file__).parent / 'fixtures/public_cpu_reader'
    provenance = json.loads((fixture / 'provenance.json').read_text(encoding='utf-8'))
    assert set(provenance['members']) == {'mpm_integration/' + name for name in ('common.py', 'vtu_reader.py', 'result_reader.py')}
    for name, expected in provenance['members'].items():
        assert hashlib.sha256((fixture / name).read_bytes()).hexdigest() == expected
