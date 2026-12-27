"""Exercise the product wrapper against real files without rendering/CAD runs."""
import json
from pathlib import Path

import pytest

from tianix_solver_mcp import engineering, integration_tools, studio_mcp, studio_result_tools


JOB = 'job-' + 'd' * 32
OTHER = JOB + '-other'


@pytest.fixture
def wrapper(tmp_path, monkeypatch):
    monkeypatch.setattr(studio_mcp.shared, '_project_root', lambda: tmp_path)
    integration_tools._save(tmp_path, dict(jobs={JOB: dict(title='溃坝计算', status='succeeded'),
                                                OTHER: dict(title='另一项计算', status='succeeded')}))
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    return tmp_path, adapter


def prepare_plot(root, source, monkeypatch):
    source = root / source
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text('time,pressure\n0,0\n0.01,20\n', encoding='utf-8')
    target = root / 'reports/压力曲线.svg'

    def plot(actual_root, _args):
        assert actual_root == root and source.is_file()
        target.parent.mkdir(exist_ok=True)
        target.write_text('<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0L1 2"/></svg>', encoding='utf-8')
        return dict(ok=True, source=source.relative_to(root).as_posix(), file=target.relative_to(root).as_posix(),
                    point_count=2, summary='实际曲线文件已保存。')

    monkeypatch.setattr(studio_result_tools, 'plot_result_curve', plot)
    return source, target


@pytest.mark.parametrize('absolute', [False, True])
def test_wrapper_attaches_only_the_exact_registered_job_with_similar_job_prefix(wrapper, monkeypatch, absolute):
    root, adapter = wrapper
    source, target = prepare_plot(root, 'results/' + OTHER + '/artifact-pressure/水压.csv', monkeypatch)
    requested = str(source) if absolute else source.relative_to(root).as_posix()
    result = adapter.plot_result_curve(dict(source=requested, title='水体压力曲线'))
    assert result['ok'] and target.is_file()
    assert result['engineering_artifact']['job_id'] == OTHER
    artifacts = list((root / '.particraft/engineering/artifacts').glob('*.json'))
    assert len(artifacts) == 1
    registered = json.loads(artifacts[0].read_text('utf-8'))
    assert registered['job_id'] == OTHER and registered['label'] == '水体压力曲线'
    assert registered['path'] == str(target.resolve())


def test_wrapper_uses_actual_resolved_plot_source_when_input_uses_results_shorthand(wrapper, monkeypatch):
    root, adapter = wrapper
    _, target = prepare_plot(root, 'results/' + JOB + '/水压.csv', monkeypatch)
    # The actual plotting tool resolves this shorthand inside results/ and
    # returns the resolved source. The wrapper must use that receipt.
    result = adapter.plot_result_curve(dict(source=JOB + '/水压.csv'))
    assert result['ok'] and target.is_file()
    assert result['engineering_artifact']['job_id'] == JOB


@pytest.mark.parametrize('relative', [
    'results/job-not-registered/水压.csv', 'results/水压.csv', 'reports/外部整理数据.csv',
])
def test_wrapper_keeps_unknown_or_unregistered_source_unbound(wrapper, monkeypatch, relative):
    root, adapter = wrapper
    source, target = prepare_plot(root, relative, monkeypatch)
    result = adapter.plot_result_curve(dict(source=source.relative_to(root).as_posix()))
    assert result['ok'] and target.is_file()
    assert result['engineering_artifact']['job_id'] is None
    artifact_file = next((root / '.particraft/engineering/artifacts').glob('*.json'))
    assert json.loads(artifact_file.read_text('utf-8'))['job_id'] is None


@pytest.mark.parametrize('error', [OSError('工程登记写入失败'), ValueError('来源暂不可用'), RuntimeError('工程状态正在更新')])
def test_engineering_registration_failure_preserves_real_success_and_output(wrapper, monkeypatch, error):
    root, adapter = wrapper
    source, target = prepare_plot(root, 'results/' + JOB + '/水压.csv', monkeypatch)
    def fail(*_, **__):
        raise error
    monkeypatch.setattr(engineering, 'register_artifact', fail)
    result = adapter.plot_result_curve(dict(source=str(source)))
    assert result['ok'] and result['point_count'] == 2 and target.is_file()
    assert result['engineering_registration']['ok'] is False
    assert str(error) in result['engineering_registration']['error']


def test_unsuccessful_plot_never_registers_a_claimed_file(wrapper, monkeypatch):
    root, adapter = wrapper
    monkeypatch.setattr(studio_result_tools, 'plot_result_curve', lambda *_: dict(ok=False, summary='真实绘图失败'))
    monkeypatch.setattr(engineering, 'register_artifact', lambda *_: pytest.fail('Failed plot must not register output'))
    result = adapter.plot_result_curve(dict(source='results/水压.csv'))
    assert result['ok'] is False
    assert not (root / '.particraft/engineering/artifacts').exists()
