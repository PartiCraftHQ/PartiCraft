"""Read-only legacy-client transport, attachment and result presentation regressions."""
from tianix_solver_mcp.server import SolverMcpAdapter, _public_result_summary
from tianix_solver_sdk.client import SolverApiClient


def test_client_sanitizes_non_latin_attachment_header_filename() -> None:
    assert SolverApiClient._header_filename("示例 几何体.stl") == "geometry.stl"
    assert SolverApiClient._header_filename("model.yaml") == "model.yaml"

def test_mcp_result_summary_exposes_user_metrics_only() -> None:
    result = _public_result_summary(
        {
            "water_particle_count": 24,
            "steps": 2,
            "pressure_min": 1.0,
            "pressure": {"solver": "internal", "iterations": 9},
            "run_dir": "D:/private",
        }
    )
    assert result == {"water_particle_count": 24, "steps": 2, "pressure_min": 1.0}
    assert "pressure" not in result
    assert "run_dir" not in result

def test_geometry_attachment_accepts_quoted_windows_path(tmp_path) -> None:
    adapter = SolverMcpAdapter()
    path = tmp_path / "山地 模型.obj"
    path.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="utf-8")
    resolved, content = adapter._geometry_attachment(f'"{path}"')
    assert resolved == path
    assert content.startswith(b"v 0 0 0")

def test_mcp_legacy_text_clients_receive_metrics_without_exposing_json_to_users():
    import json
    from tianix_solver_mcp.server import _tool_result, _result_materials
    manifest = {'summary': {'particle_count': 16, 'water_particle_count': 32}, 'fields_by_phase': {'water': [{'key': 'pressure', 'unit': 'Pa'}], 'solid': [{'key': 'displacement_magnitude', 'unit': 'm'}]}}
    result = {'ok': True, 'summary': '计算已完成。', 'materials': _result_materials(manifest)}
    reply = _tool_result(result)
    visible = [item['text'] for item in reply['content'] if not item.get('annotations') or 'user' in item['annotations']['audience']]
    assert visible == ['计算已完成。']
    machine = json.loads(reply['content'][1]['text'])
    assert [m['particle_count'] for m in machine['materials']] == [32, 16]
    assert reply['structuredContent'] == result

def test_real_result_image_is_a_user_attachment_not_model_base64(tmp_path):
    import base64
    from tianix_solver_mcp.server import _opened_result, _tool_result
    image = tmp_path / '最后一帧.png'
    pixels = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aWQAAAABJRU5ErkJggg==')
    image.write_bytes(pixels)
    reply = _tool_result(_opened_result(image))
    attachment = next(item for item in reply['content'] if item['type'] == 'image')
    assert base64.b64decode(attachment['data']) == pixels
    assert attachment['annotations']['audience'] == ['user']
    assert '_user_image' not in reply['structuredContent']
    assert all(attachment['data'] not in item.get('text','') for item in reply['content'])
