"""Image visibility and durable file delivery; no modeling or example execution."""
from pathlib import Path
import base64

import pytest

from tianix_solver_mcp import image_delivery as delivery
from tianix_solver_mcp import studio_mcp
from tianix_solver_mcp import server


def test_diagnostic_pixels_remain_available_to_the_agent_without_public_delivery(tmp_path):
    original = tmp_path / '.particraft/actual.png'
    result = delivery.capture_result(tmp_path, b'image bytes', source=original)
    image = result['_agent_image']
    assert base64.b64decode(image['data']) == b'image bytes'
    assert image['annotations']['audience'] == ['assistant']
    assert image['_meta']['particraft/presentation'] == 'diagnostic'
    assert result['image_presentation'] == 'diagnostic'
    assert image['_meta']['particraft/source_path'] == str(original.resolve())
    assert 'file' not in result and not (tmp_path / 'reports').exists()


def test_deliverable_uses_an_actual_reports_file_and_preserves_same_named_existing_images(tmp_path):
    first = delivery.capture_result(tmp_path, b'original', purpose='deliverable', filename='最终模型.png')
    second = delivery.capture_result(tmp_path, b'updated', purpose='deliverable', filename='最终模型.png')
    assert first['file'] == 'reports/最终模型.png'
    assert second['file'] == 'reports/最终模型-2.png'
    assert (tmp_path / first['file']).read_bytes() == b'original'
    assert (tmp_path / second['file']).read_bytes() == b'updated'
    image = second['_agent_image']
    assert image['annotations']['audience'] == ['assistant', 'user']
    assert second['image_presentation'] == 'deliverable'
    assert Path(second['image_source_path']).read_bytes() == b'updated'
    assert Path(image['_meta']['particraft/source_path']).read_bytes() == b'updated'


@pytest.mark.parametrize('name', ['../原始资料.png', 'folder/a.png', r'folder\a.png', 'a.exe'])
def test_image_filename_cannot_replace_outside_assets(tmp_path, name):
    with pytest.raises(ValueError):
        delivery.capture_result(tmp_path, b'pixels', purpose='deliverable', filename=name)
    assert not (tmp_path / 'reports').exists() or not list((tmp_path / 'reports').iterdir())


def test_only_explicit_presentation_values_are_accepted(tmp_path):
    with pytest.raises(ValueError):
        delivery.capture_result(tmp_path, b'pixels', purpose='silently-share')


def test_linked_report_directory_cannot_write_outside_the_project(tmp_path):
    project = tmp_path / 'project'
    outside = tmp_path / 'unrelated'
    project.mkdir()
    outside.mkdir()
    try:
        (project / 'reports').symlink_to(outside, target_is_directory=True)
    except OSError as error:
        import os
        if os.name != 'nt':
            pytest.skip(f'Directory symlinks unavailable: {error}')
        import _winapi
        _winapi.CreateJunction(str(outside), str(project / 'reports'))
    with pytest.raises(ValueError, match='项目之外'):
        delivery.capture_result(project, b'pixels', purpose='deliverable')
    assert list(outside.iterdir()) == []


def test_agent_schemas_expose_both_image_intents_and_capture_filename():
    definitions = {name: contract for name, _, contract in studio_mcp.EXTRA_TOOLS}
    for name in ('capture_view', 'plot_result_curve'):
        assert definitions[name]['properties']['presentation']['enum'] == ['diagnostic', 'deliverable']
    assert 'filename' in definitions['capture_view']['properties']


def test_shared_tool_image_reaches_agent_and_user_once_without_duplicate_payload(tmp_path):
    image = delivery.image_content(b'actual figure pixels', tmp_path / 'reports/曲线.png', 'deliverable')
    message = server._tool_result(dict(ok=True, _agent_image=image, _user_image=image))
    images = [item for item in message['content'] if item['type'] == 'image']
    assert len(images) == 1
    assert images[0]['annotations']['audience'] == ['assistant', 'user']


def test_opened_downloaded_png_is_a_durable_delivery_with_acp_fallback(tmp_path):
    # The public result download stores actual bytes below results/job/artifact.
    data = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aJ1cAAAAASUVORK5CYII=')
    path = tmp_path / 'results/job-one/artifact-one/压力曲线.png'
    path.parent.mkdir(parents=True)
    path.write_bytes(data)

    result = server._opened_result(path)
    response = server._tool_result(result)
    images = [item for item in response['content'] if item['type'] == 'image']
    assert len(images) == 1
    assert base64.b64decode(images[0]['data']) == path.read_bytes()
    assert images[0]['mimeType'] == 'image/png'
    assert images[0]['annotations']['audience'] == ['assistant', 'user']
    assert images[0]['_meta']['particraft/presentation'] == 'deliverable'
    assert images[0]['_meta']['particraft/source_path'] == str(path.resolve())
    assert response['structuredContent']['image_presentation'] == 'deliverable'
    assert response['structuredContent']['image_source_path'] == str(path.resolve())
    assert result['path'] == str(path)


def test_opened_non_image_result_keeps_the_existing_file_receipt(tmp_path):
    path = tmp_path / 'results/压力数据.csv'
    path.parent.mkdir()
    path.write_text('时间,压力\n0,1\n', encoding='utf-8-sig')
    assert server._opened_result(path) == {
        'ok': True,
        'summary': f'结果文件 {path.name} 已在当前对话目录，可直接打开。',
        'filename': path.name,
        'path': str(path),
    }
