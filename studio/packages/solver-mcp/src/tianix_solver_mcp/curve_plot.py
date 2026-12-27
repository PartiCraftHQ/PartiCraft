"""Convenient result plotting with product preferences.

Full project Python remains available; this optional tool handles ordinary
result tables and gives generated charts a consistent, localized appearance.
"""
from __future__ import annotations

import csv
import io
import json
import locale as system_locale
import os
import re
from pathlib import Path
from typing import Any

import numpy as np


MAX_READ_BYTES = 512 * 1024 * 1024
MAX_VALUES = 20_000_000
MAX_RENDER_POINTS = 250_000
SUPPORTED_INPUTS = {".csv", ".tsv", ".txt", ".dat", ".npy", ".npz", ".json"}
SUPPORTED_OUTPUTS = {".png", ".svg", ".pdf"}
CURVE_FONT_SIZE = 36
CURVE_AXIS_LINE_WIDTH = 3.6
CURVE_LINE_WIDTH = 4.2

_FIELD_LABELS_ZH = {
    "time_s": "时间",
    "time": "时间",
    "t": "时间",
    "step": "步数",
    "frame": "帧",
    "iteration": "迭代次数",
    "iterations": "迭代次数",
    "pressure": "压力",
    "pressure_min": "压力最小值",
    "pressure_max": "压力最大值",
    "velocity": "速度",
    "speed": "速度",
    "displacement": "位移",
    "stress": "应力",
    "strain": "应变",
    "mass": "质量",
    "temperature": "温度",
    "fn_n": "法向接触力",
    "ft_n": "切向接触力",
    "fx_n": "X向接触力",
    "fy_n": "Y向接触力",
    "fz_n": "Z向接触力",
    "force_norm_n": "接触合力",
    "tn_pa": "法向接触应力",
    "tt_pa": "切向接触应力",
    "contact_area_m2": "接触面积",
}


def _is_chinese_locale(value: str | None) -> bool:
    normalized = str(value or "").strip().lower().replace("_", "-")
    return normalized.startswith("zh-") or normalized in {"zh", "chinese", "中文"} or "chinese" in normalized


def _contains_cjk(value: Any) -> bool:
    return any("\u3400" <= character <= "\u9fff" for character in str(value or ""))


def plotting_fonts(*, chinese=True, size=CURVE_FONT_SIZE, weight='normal'):
    """Reusable Matplotlib fonts/settings for arbitrary engineering figures.

    Use ``with matplotlib.rc_context(fonts['settings']): ...`` and apply
    ``fonts['localized']`` to text when mixing Latin and Chinese labels.
    The return receipt diagnoses missing CJK fonts before a costly redraw.
    """
    from matplotlib.font_manager import FontProperties, findfont
    def choose(candidates):
        for candidate in candidates:
            try:
                findfont(FontProperties(family=candidate), fallback_to_default=False)
            except (OSError, ValueError):
                continue
            return candidate
        return None
    latin = choose(('Arial', 'Aptos', 'DejaVu Sans')) or 'DejaVu Sans'
    localized = choose(('Microsoft YaHei', 'SimHei', 'Noto Sans CJK SC', 'Noto Sans CJK JP',
                        'Source Han Sans SC', 'WenQuanYi Zen Hei', 'SimSun')) if chinese else latin
    families = list(dict.fromkeys([localized or latin, latin]))
    return dict(localized=FontProperties(family=families, size=size, weight=weight),
                latin=FontProperties(family=latin, size=size, weight=weight),
                settings={'font.family': families, 'axes.unicode_minus': False},
                localized_family=localized, latin_family=latin,
                warnings=['没有找到中文字体，请安装Noto Sans CJK或选择环境中已授权的中文字体。'] if chinese and not localized else [])


def _preferred_locale(requested: Any) -> str:
    if requested:
        return str(requested)
    candidates = [
        os.environ.get("LC_ALL", ""),
        os.environ.get("LANG", ""),
        (system_locale.getlocale()[0] or ""),
    ]
    return next((candidate for candidate in candidates if candidate), "en-US")


def _display_field_name(name: str, locale_name: str) -> str:
    pressure = re.fullmatch(r"(pressure_(?:min|max))_(pa|kpa|mpa|gpa|bar|mbar|psi|atm)", name, re.IGNORECASE)
    if pressure:
        field, unit = pressure.groups()
        unit = {"pa": "Pa", "kpa": "kPa", "mpa": "MPa", "gpa": "GPa"}.get(unit.lower(), unit.lower())
        label = _display_field_name(field.lower(), locale_name)
        return f"{label}（{unit}）" if _is_chinese_locale(locale_name) else f"{label} ({unit})"
    if _is_chinese_locale(locale_name):
        return _FIELD_LABELS_ZH.get(name.lower(), name)
    return name.replace("_", " ").title() if name.lower() in _FIELD_LABELS_ZH else name


def _safe_relative(root: Path, value: str, *, folder: str, default_name: str) -> Path:
    raw = str(value or "").strip().replace("\\", "/")
    if not raw:
        raw = default_name
    candidate = Path(raw)
    allowed_root = (root / folder).resolve()
    if candidate.is_absolute():
        result = candidate.resolve()
        if not result.is_relative_to(allowed_root):
            raise ValueError("文件路径必须位于当前对话的指定目录")
        return result
    if any(part in ("", ".", "..") for part in candidate.parts):
        raise ValueError("文件路径必须位于当前对话的指定目录")
    parts = candidate.parts
    if parts and parts[0].lower() == folder.lower():
        candidate = Path(*parts[1:])
    if not candidate.parts:
        raise ValueError("文件名不能为空")
    result = (root / folder / candidate).resolve()
    if not result.is_relative_to(allowed_root):
        raise ValueError("文件路径必须位于当前对话的指定目录")
    return result


def _source_path(root: Path, source: str) -> Path:
    path = _safe_relative(root, source, folder="results", default_name="")
    if path.suffix.lower() not in SUPPORTED_INPUTS:
        raise ValueError("曲线工具支持 CSV、TSV、TXT、DAT、NPY、NPZ 或 JSON 结果文件")
    if not path.is_file():
        raise ValueError("结果文件不存在，请先用结果工具把文件下载到当前对话的 results 文件夹")
    if path.stat().st_size > MAX_READ_BYTES:
        raise ValueError("结果文件超过受控曲线工具的 512 MB 读取上限")
    return path


def _numeric(values: Any, label: str) -> np.ndarray:
    try:
        array = np.asarray(values, dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"字段“{label}”不是数值数据") from exc
    if array.dtype.kind not in "fiu":
        raise ValueError(f"字段“{label}”不是数值数据")
    if array.size == 0 or array.size > MAX_VALUES:
        raise ValueError(f"字段“{label}”为空或超过受控规模")
    if array.ndim == 0:
        array = array.reshape(1)
    elif array.ndim != 1:
        if array.ndim == 2 and 1 in array.shape:
            array = array.reshape(-1)
        else:
            raise ValueError(f"字段“{label}”不是一维曲线；请明确选择一个分量")
    return array


def _delimiter(line: str) -> str | None:
    try:
        dialect = csv.Sniffer().sniff(line, delimiters=",\t; ")
        return dialect.delimiter
    except csv.Error:
        return "," if "," in line else None


def _is_numeric_row(line: str, delimiter: str | None) -> bool:
    tokens = line.split(delimiter) if delimiter else line.split()
    try:
        [float(token.strip()) for token in tokens if token.strip()]
    except ValueError:
        return False
    return bool(tokens)


def _text_data(path: Path) -> tuple[dict[str, np.ndarray], list[str]]:
    # Excel commonly emits UTF-8 with BOM. Decode once, so header detection,
    # numeric parsing and the names returned to the Agent see the same text.
    lines = [line.strip() for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines() if line.strip() and not line.lstrip().startswith("#")]
    if not lines:
        raise ValueError("结果文件没有可绘制的数据")
    delimiter = _delimiter(lines[0])
    has_header = not _is_numeric_row(lines[0], delimiter)
    stream = io.StringIO("\n".join(lines))
    if has_header:
        names = next(csv.reader([lines[0]], delimiter=delimiter)) if delimiter else lines[0].split()
        names = [name.strip() for name in names]
        data = np.genfromtxt(stream, delimiter=delimiter, names=True, dtype=float, encoding="utf8", autostrip=True, comments="#")
        if data.dtype.names is None:
            raise ValueError("结果文件表头无法识别")
        if len(names) != len(data.dtype.names) or len(set(names)) != len(names):
            raise ValueError("结果文件表头含重复或无法对应的列名，请明确区分数据列")
        columns = {}
        # NumPy sanitizes punctuation/spaces and reserved identifiers in dtype
        # field names. Those internal names must not replace actual CSV names.
        for name, internal in zip(names, data.dtype.names):
            columns[name] = _numeric(data[internal], name)
        return columns, list(columns)
    data = np.loadtxt(stream, delimiter=delimiter, ndmin=1)
    data = np.asarray(data, dtype=float)
    if data.ndim == 1:
        return {"value": _numeric(data, "value")}, ["value"]
    if data.shape[1] < 1:
        raise ValueError("结果文件没有可绘制的列")
    columns = {f"column_{index}": _numeric(data[:, index], f"column_{index}") for index in range(data.shape[1])}
    return columns, list(columns)


def _json_data(path: Path) -> tuple[dict[str, np.ndarray], list[str]]:
    value = json.loads(path.read_text(encoding="utf8"))
    if isinstance(value, dict):
        if isinstance(value.get("history"), list):
            value = value["history"]
        elif all(isinstance(item, list) for item in value.values()):
            columns = {str(key): _numeric(item, str(key)) for key, item in value.items()}
            return columns, list(columns)
    if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
        names = list(dict.fromkeys(key for item in value for key in item))
        columns = {}
        for name in names:
            items = [item.get(name, np.nan) for item in value]
            try:
                columns[name] = _numeric(items, name)
            except ValueError:
                continue
        if columns:
            return columns, list(columns)
    raise ValueError("JSON 结果需要是数值列数组或记录列表")


def _load(path: Path) -> tuple[dict[str, np.ndarray], list[str]]:
    suffix = path.suffix.lower()
    if suffix in {".csv", ".tsv", ".txt", ".dat"}:
        return _text_data(path)
    if suffix == ".json":
        return _json_data(path)
    if suffix == ".npy":
        with path.open("rb") as handle:
            data = np.load(handle, allow_pickle=False)
        array = np.asarray(data, dtype=float)
        if array.ndim == 1:
            return {"value": _numeric(array, "value")}, ["value"]
        if array.ndim != 2 or array.shape[1] < 1:
            raise ValueError("NPY 结果需要是一维数组或二维表格")
        columns = {f"column_{index}": _numeric(array[:, index], f"column_{index}") for index in range(array.shape[1])}
        return columns, list(columns)
    with np.load(path, allow_pickle=False) as data:
        columns = {str(name): _numeric(data[name], str(name)) for name in data.files}
    return columns, list(columns)


def _pick_x(columns: dict[str, np.ndarray], requested: str | None) -> tuple[str | None, np.ndarray]:
    if requested:
        if requested not in columns:
            raise ValueError(f"没有找到横轴字段“{requested}”。可用字段：{', '.join(columns)}")
        return requested, columns[requested]
    for name in ("time_s", "time", "t", "step", "frame", "iteration", "iterations"):
        if name in columns:
            return name, columns[name]
    first = next(iter(columns))
    if len(columns) > 1:
        return first, columns[first]
    return None, np.arange(columns[first].size, dtype=float)


def _pick_y(columns: dict[str, np.ndarray], x_name: str | None, requested: Any) -> list[tuple[str, np.ndarray]]:
    names = [requested] if isinstance(requested, str) and requested else requested if isinstance(requested, list) and requested else []
    if names:
        selected = []
        for name in names:
            if not isinstance(name, str) or name not in columns:
                raise ValueError(f"没有找到纵轴字段“{name}”。可用字段：{', '.join(columns)}")
            selected.append((name, columns[name]))
        return selected
    selected = [(name, values) for name, values in columns.items() if name != x_name]
    if not selected:
        selected = [(next(iter(columns)), next(iter(columns.values())))]
    return selected[:8]


def _render_points(array: np.ndarray) -> np.ndarray:
    if array.size <= MAX_RENDER_POINTS:
        return array
    indices = np.linspace(0, array.size - 1, MAX_RENDER_POINTS, dtype=np.int64)
    return array[indices]


def _legend_overlaps_series(axis: Any, legend: Any, series: list[tuple[str, np.ndarray, np.ndarray]]) -> bool:
    """Return whether an in-axes legend covers a meaningful part of a curve."""
    canvas = axis.figure.canvas
    canvas.draw()
    renderer = canvas.get_renderer()
    legend_box = legend.get_window_extent(renderer=renderer).expanded(1.06, 1.12)
    for _, x_data, y_data in series:
        count = min(x_data.size, 8_000)
        indices = np.linspace(0, x_data.size - 1, count, dtype=np.int64)
        points = axis.transData.transform(np.column_stack((x_data[indices], y_data[indices])))
        inside = (
            (points[:, 0] >= legend_box.x0)
            & (points[:, 0] <= legend_box.x1)
            & (points[:, 1] >= legend_box.y0)
            & (points[:, 1] <= legend_box.y1)
        )
        # A few points are enough to move the legend: a thick line can cross
        # between sampled values, and a false positive only costs the outside
        # layout while a false negative hides result data under the legend.
        if int(inside.sum()) >= 3:
            return True
    return False


def plot_result_curve(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    """Read a current-conversation result artifact and render a line chart."""
    from .image_delivery import presentation
    image_presentation = presentation(args.get('presentation'), 'deliverable')
    root = root.resolve()
    source = _source_path(root, str(args.get("source") or ""))
    columns, available = _load(source)
    x_name, x_values = _pick_x(columns, str(args.get("x") or "") or None)
    y_series = _pick_y(columns, x_name, args.get("y"))
    x_values = _numeric(x_values, x_name or "index")
    series: list[tuple[str, np.ndarray, np.ndarray]] = []
    for name, values in y_series:
        if values.size != x_values.size:
            raise ValueError(f"横轴与字段“{name}”长度不一致（{x_values.size} 对 {values.size}）")
        finite = np.isfinite(x_values) & np.isfinite(values)
        if int(finite.sum()) < 2:
            raise ValueError(f"字段“{name}”没有至少两个有效数值点")
        series.append((name, _render_points(x_values[finite]), _render_points(values[finite])))

    output = _safe_relative(root, str(args.get("filename") or ""), folder="reports", default_name="曲线图.png")
    if output.suffix.lower() not in SUPPORTED_OUTPUTS:
        raise ValueError("曲线图输出格式只能是 PNG、SVG 或 PDF")
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as exc:  # pragma: no cover - depends on an optional runtime package
        raise ValueError("当前运行环境没有可用的曲线绘图库，请安装 matplotlib 后重试") from exc
    locale_name = _preferred_locale(args.get("locale"))
    requested_labels = args.get("series_labels") or {}
    if not isinstance(requested_labels, dict) or any(
        not isinstance(key, str) or not isinstance(label, str)
        for key, label in requested_labels.items()
    ):
        raise ValueError("曲线图例应为字段名到显示名称的文字对应表")
    series_labels = {name: requested_labels.get(name, _display_field_name(name, locale_name))
                     for name, _, _ in series}
    chinese_locale = _is_chinese_locale(locale_name) or any(
        _contains_cjk(args.get(key)) for key in ("title", "x_label", "y_label")
    ) or _contains_cjk(source.stem) or any(_contains_cjk(label) for label in series_labels.values())
    fonts = plotting_fonts(chinese=chinese_locale, size=CURVE_FONT_SIZE, weight='bold')
    settings = {
        "axes.unicode_minus": False,
        "font.size": CURVE_FONT_SIZE,
        "font.weight": "bold",
        "axes.labelweight": "bold",
        "axes.titleweight": "bold",
        "xtick.labelsize": CURVE_FONT_SIZE,
        "ytick.labelsize": CURVE_FONT_SIZE,
        "legend.fontsize": CURVE_FONT_SIZE,
    }
    settings.update(fonts['settings'])
    plt.rcParams.update(settings)
    localized_font = fonts['localized']
    latin_font = fonts['latin']
    figure, axis = plt.subplots(figsize=(16.0, 9.0), dpi=160)
    figure.subplots_adjust(left=0.14, right=0.90, bottom=0.28, top=0.94)
    try:
        colors = ("#3478f6", "#df4b55", "#2a9d8f", "#e9a227", "#7b61a8", "#5d6d7e")
        for index, (name, x_data, y_data) in enumerate(series):
            axis.plot(
                x_data,
                y_data,
                color=colors[index % len(colors)],
                linewidth=CURVE_LINE_WIDTH,
                solid_capstyle="round",
                label=series_labels[name],
            )
        title = str(args.get("title") or source.stem)
        x_label = str(args.get("x_label") or (_display_field_name(x_name, locale_name) if x_name else ("样本序号" if chinese_locale else "Sample")))
        y_label = str(args.get("y_label") or ("数值" if chinese_locale else "Value"))
        axis.set_xlabel(x_label, fontproperties=localized_font, labelpad=16)
        axis.set_ylabel(y_label, fontproperties=localized_font, labelpad=16)
        axis.tick_params(
            axis="both",
            which="major",
            labelsize=CURVE_FONT_SIZE,
            width=CURVE_AXIS_LINE_WIDTH,
            length=12,
            pad=9,
        )
        for label in axis.get_xticklabels() + axis.get_yticklabels():
            label.set_fontproperties(latin_font)
        axis.grid(False)
        for spine in axis.spines.values():
            spine.set_visible(True)
            spine.set_linewidth(CURVE_AXIS_LINE_WIDTH)
            spine.set_color("#1f2937")
        legend_font = localized_font if chinese_locale else latin_font
        # Keep the legend in the plotting area unless its bounding box covers
        # actual data; this keeps ordinary charts compact and readable.
        if len(series) > 1:
            legend = axis.legend(
                loc="upper right",
                frameon=False,
                handlelength=2.5,
                borderaxespad=0.4,
                prop=legend_font,
            )
            legend_placement = "inside"
            if _legend_overlaps_series(axis, legend, series):
                legend.remove()
                figure.subplots_adjust(right=0.74)
                axis.legend(
                    loc="center left",
                    bbox_to_anchor=(1.02, 0.5),
                    frameon=False,
                    handlelength=2.5,
                    borderaxespad=0.0,
                    prop=legend_font,
                )
                legend_placement = "outside"
        else:
            legend_placement = "none"
        figure.text(0.5, 0.045, title, ha="center", va="bottom", fontproperties=localized_font)
        # Matplotlib's axes tight bounds collapse the long dimension of axis
        # labels for layout. Include their full extents without replacing the
        # existing legend/annotation bounds or shrinking the user's font.
        export_artists = [axis.xaxis.label, axis.yaxis.label,
                          *axis.get_default_bbox_extra_artists(), *figure.texts]
        figure.savefig(output, transparent=False, facecolor="white", bbox_inches="tight", pad_inches=0.2,
                       bbox_extra_artists=export_artists)
    finally:
        plt.close(figure)
    result = {
        "ok": True,
        "summary": f"已根据 {source.name} 生成曲线图，共 {len(series)} 条曲线。",
        "file": str(output.relative_to(root)).replace("\\", "/"),
        "source": str(source.relative_to(root)).replace("\\", "/"),
        "fields": available,
        "x_field": x_name or "index",
        "y_fields": [name for name, _, _ in series],
        "series_labels": series_labels,
        "point_count": int(series[0][1].size),
        "legend_placement": legend_placement,
        "font": {key: fonts[key] for key in ('localized_family', 'latin_family', 'warnings')},
        "image_presentation": image_presentation,
        "artifact_class": image_presentation,
    }
    if output.suffix.lower() == ".png" and output.stat().st_size <= 10 * 1024 * 1024:
        from .image_delivery import image_content
        result["_agent_image"] = image_content(output.read_bytes(), output,
            image_presentation)
        result.update(image_presentation=image_presentation, image_source_path=str(output.resolve()))
        if image_presentation == 'deliverable':
            result['_user_image'] = result['_agent_image']
    return result
