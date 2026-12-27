from pathlib import Path

import numpy as np
import pytest

from tianix_solver_mcp.curve_plot import plot_result_curve, _load, _display_field_name
from tianix_solver_mcp import studio_mcp


def test_plot_result_curve_reads_history_csv_and_returns_report(tmp_path):
    results = tmp_path / "results"
    results.mkdir()
    (results / "history.csv").write_text(
        "time,pressure,velocity\n0,0,0\n0.1,2,0.5\n0.2,5,1.1\n",
        encoding="utf8",
    )

    result = plot_result_curve(
        tmp_path,
        {
            "source": "results/history.csv",
            "y": ["pressure", "velocity"],
            "title": "结果历史",
            "filename": "reports/history.png",
        },
    )

    output = tmp_path / "reports" / "history.png"
    assert result["ok"] is True
    assert result["x_field"] == "time"
    assert result["y_fields"] == ["pressure", "velocity"]
    assert result["point_count"] == 3
    assert result["_user_image"]["mimeType"] == "image/png"
    assert result["_agent_image"]["type"] == "image"
    assert output.is_file()
    assert output.read_bytes().startswith(b"\x89PNG")


def test_plot_result_curve_auto_selects_npz_time_and_field(tmp_path):
    results = tmp_path / "results"
    results.mkdir()
    np.savez(results / "history.npz", time=np.arange(4), displacement=np.array([0.0, 0.2, 0.4, 0.8]))

    result = plot_result_curve(tmp_path, {"source": "history.npz", "filename": "curve.svg"})

    assert result["x_field"] == "time"
    assert result["y_fields"] == ["displacement"]
    assert (tmp_path / "reports" / "curve.svg").read_text(encoding="utf8").startswith("<?xml")


def test_plot_result_curve_uses_first_column_as_x_for_headerless_table(tmp_path):
    results = tmp_path / "results"
    results.mkdir()
    (results / "table.dat").write_text("0 10\n1 12\n2 15\n", encoding="utf8")

    result = plot_result_curve(tmp_path, {"source": "table.dat"})

    assert result["x_field"] == "column_0"
    assert result["y_fields"] == ["column_1"]


def test_plot_result_curve_reads_tab_delimited_history(tmp_path):
    results = tmp_path / "results"
    results.mkdir()
    (results / "table.txt").write_text("time\tvalue\n0\t1\n1\t3\n", encoding="utf8")

    result = plot_result_curve(tmp_path, {"source": "table.txt"})

    assert result["x_field"] == "time"
    assert result["y_fields"] == ["value"]


@pytest.mark.parametrize('suffix, delimiter', [('.csv', ','), ('.tsv', '\t'), ('.txt', '\t'), ('.dat', ';')])
def test_utf8_bom_tables_preserve_actual_chinese_names_and_unit_punctuation(tmp_path, suffix, delimiter):
    source = tmp_path / ('压力数据' + suffix)
    source.write_text(delimiter.join(['时间 (s)', 'pressure_max_Pa', '自定义压力（Pa）']) + '\n'
                      + delimiter.join(['0', '10', '2']) + '\n'
                      + delimiter.join(['1', '20', '3']) + '\n', encoding='utf-8-sig')
    columns, names = _load(source)
    assert names == ['时间 (s)', 'pressure_max_Pa', '自定义压力（Pa）']
    np.testing.assert_array_equal(columns['时间 (s)'], [0, 1])
    np.testing.assert_array_equal(columns['自定义压力（Pa）'], [2, 3])
    assert not any(name.startswith('\ufeff') for name in names)


def test_headerless_utf8_bom_numeric_table_does_not_turn_first_number_into_a_header(tmp_path):
    source = tmp_path / '数值.tsv'
    source.write_text('0\t10\n1\t20\n', encoding='utf-8-sig')
    columns, names = _load(source)
    assert names == ['column_0', 'column_1']
    np.testing.assert_array_equal(columns['column_0'], [0, 1])
    np.testing.assert_array_equal(columns['column_1'], [10, 20])


@pytest.mark.parametrize('field, expected', [
    ('pressure_max_Pa', '压力最大值（Pa）'),
    ('pressure_min_kPa', '压力最小值（kPa）'),
    ('pressure_max_MPa', '压力最大值（MPa）'),
    ('pressure_min', '压力最小值'),
    ('custom_signal_A', 'custom_signal_A'),
    ('pressure_max_user_units', 'pressure_max_user_units'),
])
def test_only_standard_pressure_field_names_and_known_units_are_localized(field, expected):
    assert _display_field_name(field, 'zh-CN') == expected
    assert _display_field_name('custom_signal_A', 'en-US') == 'custom_signal_A'


def test_bom_curve_uses_exact_x_name_and_user_legend_label_overrides_translation(tmp_path):
    results = tmp_path / 'results'
    results.mkdir()
    (results / 'pressure.csv').write_text(
        '时间s,pressure_min_Pa,pressure_max_Pa\n0,0,10\n1,1,20\n', encoding='utf-8-sig')
    result = plot_result_curve(tmp_path, {
        'source': 'pressure.csv', 'x': '时间s',
        'y': ['pressure_min_Pa', 'pressure_max_Pa'], 'locale': 'zh-CN',
        'series_labels': {'pressure_max_Pa': '用户指定上限'}, 'filename': '压力.svg',
    })
    assert result['x_field'] == '时间s'
    assert result['series_labels'] == {
        'pressure_min_Pa': '压力最小值（Pa）', 'pressure_max_Pa': '用户指定上限',
    }
    svg = (tmp_path / 'reports/压力.svg').read_text(encoding='utf-8')
    assert '压力最小值（Pa）' in svg and '用户指定上限' in svg


def test_plot_result_curve_accepts_download_result_absolute_path_inside_workspace(tmp_path):
    results = tmp_path / "results"
    results.mkdir()
    source = results / "history.csv"
    source.write_text("time,value\n0,1\n1,3\n", encoding="utf8")

    result = plot_result_curve(tmp_path, {"source": str(source)})

    assert result["source"] == "results/history.csv"


def test_studio_plot_tool_is_read_only_and_does_not_require_bridge(tmp_path, monkeypatch):
    results = tmp_path / "results"
    results.mkdir()
    (results / "history.csv").write_text("time,value\n0,1\n1,3\n", encoding="utf8")
    monkeypatch.setattr(studio_mcp.shared, "_project_root", lambda: tmp_path)
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)

    result = adapter.invoke("plot_result_curve", {"source": "history.csv"})

    assert result["ok"] is True
    assert (tmp_path / "reports" / "曲线图.png").is_file()


@pytest.mark.parametrize("source", ["../outside.csv", "reports/inside.csv", ""])
def test_plot_result_curve_rejects_invalid_or_missing_result_path(tmp_path, source):
    with pytest.raises(ValueError):
        plot_result_curve(tmp_path, {"source": source})


def test_plot_result_curve_reports_available_fields(tmp_path):
    results = tmp_path / "results"
    results.mkdir()
    (results / "history.csv").write_text("time,value\n0,1\n1,2\n", encoding="utf8")

    with pytest.raises(ValueError, match="可用字段"):
        plot_result_curve(tmp_path, {"source": "history.csv", "y": "missing"})
