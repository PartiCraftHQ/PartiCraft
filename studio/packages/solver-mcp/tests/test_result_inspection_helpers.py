import base64
import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image

from tianix_solver_mcp import image_delivery, project_python, curve_plot


def test_project_results_image_and_download_provenance_preserve_bytes(tmp_path):
    path = tmp_path / 'results/job/artifact/final.png'
    path.parent.mkdir(parents=True)
    Image.new('RGB', (12, 9), (0, 120, 255)).save(path)
    raw = path.read_bytes()
    folder = tmp_path / '.particraft/result-downloads'
    folder.mkdir(parents=True)
    receipt = dict(job_id='actual-job', manifest_revision='saved-revision', files=[dict(
        path=str(path), artifact_id='actual-image', sha256=hashlib.sha256(raw).hexdigest())])
    (folder / 'receipt.json').write_text(json.dumps(receipt), encoding='utf8')
    inspected = image_delivery.inspect_image(tmp_path, {'path': str(path)})
    assert inspected['source']['job_id'] == 'actual-job'
    assert inspected['source']['manifest_revision'] == 'saved-revision'
    assert base64.b64decode(inspected['_agent_image']['data']) == raw == path.read_bytes()
    assert inspected['_agent_image']['annotations']['audience'] == ['assistant']
    assert image_delivery.inspect_image(tmp_path, dict(path=str(path), presentation='deliverable'))['_agent_image']['annotations']['audience'] == ['assistant', 'user']
    Image.new('RGB', (12, 9), 'red').save(path)
    with pytest.raises(ValueError, match='下载来源不一致'):
        image_delivery.inspect_image(tmp_path, {'path': str(path)})


def test_image_ownership_project_attachment_missing_and_decode(tmp_path):
    project = tmp_path / 'project'
    root = project / 'conversations/one'
    root.mkdir(parents=True)
    (root / 'conversation.json').write_text(json.dumps({'project': {'rootPath': str(project)}}), encoding='utf8')
    image = project / 'shared.png'
    Image.new('RGB', (3, 2), 'green').save(image)
    assert image_delivery.inspect_image(root, {'path': str(image)})['width'] == 3
    outside = tmp_path / 'outside.png'
    Image.new('RGB', (3, 2), 'red').save(outside)
    with pytest.raises(ValueError, match='不属于'):
        image_delivery.inspect_image(root, {'path': str(outside)})
    assert image_delivery.inspect_image(root, {'path': str(outside)}, allowed_paths=[outside])['source']['kind'] == 'authorized_attachment'
    with pytest.raises(ValueError, match='不存在'):
        image_delivery.inspect_image(root, {'path': 'results/missing.png'})
    invalid = root / 'fake.png'
    invalid.write_bytes(b'not image pixels')
    with pytest.raises(ValueError, match='无法解码'):
        image_delivery.inspect_image(root, {'path': str(invalid)})


def test_image_junction_does_not_grant_external_directory(tmp_path):
    root, outside = tmp_path / 'root', tmp_path / 'outside'
    root.mkdir(); outside.mkdir()
    image = outside / 'real.png'
    Image.new('RGB', (3, 2), 'red').save(image)
    try:
        (root / 'results').symlink_to(outside, target_is_directory=True)
    except OSError:
        import _winapi
        _winapi.CreateJunction(str(outside), str(root / 'results'))
    with pytest.raises(ValueError, match='不属于'):
        image_delivery.inspect_image(root, {'path': 'results/real.png'})


def make_log(root, data):
    folder = project_python._base(root) / 'tasks/python-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
    folder.mkdir(parents=True)
    log = folder / 'stdout.log'
    log.write_bytes(data)
    project_python._write(folder / 'task.json', dict(task_id='python-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', log_path=str(log), status='completed'))
    return log


def test_log_range_tail_search_continuation_and_growing_snapshot(tmp_path):
    raw = ('真实水压 Pa -100\n' * 10000).encode()
    log = make_log(tmp_path, raw)
    before = log.read_bytes()
    seen, offset, size = b'', 0, len(raw)
    while offset is not None:
        result = project_python.read_log(tmp_path, dict(task_id='python-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', offset=offset, length=8192, snapshot_bytes=size))
        assert len(result['text']) <= 8192
        seen += raw[result['offset']:result['offset'] + result['bytes_read']]
        offset = result['next_offset']
    assert seen == before == log.read_bytes()
    tail = project_python.read_log(tmp_path, dict(task_id='python-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', tail_bytes=31))
    assert tail['offset'] == len(raw) - 31 and tail['next_offset'] is None
    with log.open('ab') as output: output.write(b'new lines\n')
    pinned = project_python.read_log(tmp_path, dict(task_id='python-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', tail_bytes=31, snapshot_bytes=size))
    assert pinned['text'] == tail['text']
    needle = '水压'.encode()
    found, offset = [], 0
    while offset is not None:
        result = project_python.read_log(tmp_path, dict(task_id='python-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', search='水压', offset=offset, length=93, snapshot_bytes=size))
        found += result['match_offsets']
        offset = result['next_offset']
    expected = [i for i in range(len(raw)) if raw.startswith(needle, i)]
    assert found == expected


def test_log_refuses_foreign_task_path_and_invalid_range(tmp_path):
    make_log(tmp_path, b'original')
    with pytest.raises(ValueError):
        project_python.read_log(tmp_path, dict(task_id='../foreign'))
    with pytest.raises(ValueError):
        project_python.read_log(tmp_path, dict(task_id='python-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', length=100000))


def test_font_fallback_is_shared_by_generic_plots_and_reports_missing_cjk(monkeypatch):
    from matplotlib import font_manager
    def available(properties, **kwargs):
        family = properties.get_family()[0]
        if family not in ('Noto Sans CJK SC', 'DejaVu Sans'):
            raise ValueError('missing')
        return '/font/' + family
    monkeypatch.setattr(font_manager, 'findfont', available)
    fonts = curve_plot.plotting_fonts(chinese=True, size=18)
    assert fonts['localized_family'] == 'Noto Sans CJK SC' and not fonts['warnings']
    assert fonts['settings']['axes.unicode_minus'] is False
    monkeypatch.setattr(font_manager, 'findfont', lambda *a, **kw: (_ for _ in ()).throw(ValueError('missing')))
    assert curve_plot.plotting_fonts(chinese=True)['warnings']


@pytest.mark.parametrize('absolute', [True, False])
def test_nested_download_csv_plots_in_place_with_chinese_minus_and_units(tmp_path, absolute):
    path = tmp_path / 'results/job/artifact/压力.csv'
    path.parent.mkdir(parents=True)
    path.write_text('time,pressure\n0,-100\n0.5,-50\n1,10\n', encoding='utf-8-sig')
    before = path.read_bytes()
    result = curve_plot.plot_result_curve(tmp_path, dict(source=str(path if absolute else path.relative_to(tmp_path)),
        x='time', y='pressure', title='水压变化', x_label='时间 / s', y_label='水压 / Pa', locale='zh-CN'))
    assert result['point_count'] == 3 and result['y_fields'] == ['pressure']
    assert result['font']['localized_family'] and not result['font']['warnings']
    assert path.read_bytes() == before and not (tmp_path / 'results/压力.csv').exists()
