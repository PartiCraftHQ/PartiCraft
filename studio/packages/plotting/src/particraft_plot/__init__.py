"""PartiCraft Built-in High-Aesthetic Plotting SDK.

Lightweight, publication-grade charting helpers built on Matplotlib, NumPy, and SciPy
with automatic CJK font selection, curated colorblind-safe palettes, clean open axes,
direct value/peak callouts, and crisp 300-DPI PNG/SVG export.

Quick examples:
    import particraft_plot as pp

    pp.line_chart(
        {"试桩 A": (x, y1), "试桩 B": (x, y2)},
        title="荷载-沉降曲线对比",
        subtitle="真空负压 vs 传统堆载静力试桩",
        xlabel="荷载 Q (kN)",
        ylabel="沉降 s (mm)",
        annotate_peaks=True,
        output="reports/load_settlement.png",
    )
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg", force=True)

import matplotlib.font_manager as fm
import matplotlib.pyplot as plt
from matplotlib.ticker import AutoMinorLocator, MaxNLocator
import numpy as np


__all__ = [
    "PALETTES",
    "apply_theme",
    "figure",
    "style_axes",
    "save_figure",
    "gif_frame_durations_ms",
    "save_gif",
    "line_chart",
    "bar_chart",
    "scatter_chart",
    "dual_axis",
    "heatmap",
    "histogram",
    "multi_panel",
]

PALETTES: dict[str, list[str]] = {
    "default": [
        "#2563EB",  # Cobalt Blue
        "#EA580C",  # Vermilion Orange
        "#059669",  # Emerald Green
        "#7C3AED",  # Royal Violet
        "#DC2626",  # Signal Crimson
        "#0891B2",  # Ocean Cyan
        "#D97706",  # Warm Amber
        "#4F46E5",  # Deep Indigo
    ],
    "scientific": [
        "#0072B2",  # Okabe-Ito Blue
        "#D55E00",  # Vermilion
        "#009E73",  # Bluish Green
        "#CC79A7",  # Reddish Purple
        "#E69F00",  # Orange
        "#56B4E9",  # Sky Blue
        "#334155",  # Slate
    ],
    "cool": [
        "#1D4ED8",
        "#0284C7",
        "#0D9488",
        "#6366F1",
        "#06B6D4",
        "#475569",
    ],
    "warm": [
        "#DC2626",
        "#EA580C",
        "#D97706",
        "#B45309",
        "#E11D48",
        "#7C2D12",
    ],
}

_THEMES: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#FFFFFF",
        "axes_bg": "#FFFFFF",
        "ink": "#0F172A",
        "muted": "#475569",
        "subtle": "#64748B",
        "spine": "#CBD5E1",
        "grid": "#E2E8F0",
        "callout_bg": "#F8FAFC",
        "callout_edge": "#CBD5E1",
        "edge": "#FFFFFF",
    },
    "dark": {
        "bg": "#0F172A",
        "axes_bg": "#0F172A",
        "ink": "#F8FAFC",
        "muted": "#CBD5E1",
        "subtle": "#94A3B8",
        "spine": "#334155",
        "grid": "#1E293B",
        "callout_bg": "#1E293B",
        "callout_edge": "#475569",
        "edge": "#0F172A",
    },
}

_FONT_CACHE: list[str] | None = None


def _preferred_fonts() -> list[str]:
    global _FONT_CACHE
    if _FONT_CACHE is not None:
        return list(_FONT_CACHE)
    available = {entry.name for entry in fm.fontManager.ttflist}
    candidates = [
        "Microsoft YaHei",
        "PingFang SC",
        "Noto Sans CJK SC",
        "Source Han Sans SC",
        "SimHei",
        "Segoe UI",
        "Inter",
        "Arial",
        "DejaVu Sans",
    ]
    picked = [name for name in candidates if name in available]
    if "DejaVu Sans" not in picked:
        picked.append("DejaVu Sans")
    _FONT_CACHE = picked
    return list(picked)


def _theme_tokens(theme: str) -> dict[str, str]:
    return _THEMES.get(theme, _THEMES["light"])


def _palette_colors(palette: str | Sequence[str]) -> list[str]:
    if isinstance(palette, str):
        return list(PALETTES.get(palette, PALETTES["default"]))
    colors = [str(item) for item in palette if item]
    return colors or list(PALETTES["default"])


def apply_theme(theme: str = "light", palette: str | Sequence[str] = "default") -> dict[str, Any]:
    """Configure global Matplotlib rcParams with PartiCraft's clean modern design system."""
    t = _theme_tokens(theme)
    colors = _palette_colors(palette)
    fonts = _preferred_fonts()
    params: dict[str, Any] = {
        "font.family": "sans-serif",
        "font.sans-serif": fonts,
        "axes.unicode_minus": False,
        "figure.facecolor": t["bg"],
        "figure.edgecolor": t["bg"],
        "savefig.facecolor": t["bg"],
        "savefig.edgecolor": t["bg"],
        "axes.facecolor": t["axes_bg"],
        "axes.edgecolor": t["spine"],
        "axes.linewidth": 0.9,
        "axes.labelcolor": t["ink"],
        "axes.titlecolor": t["ink"],
        "axes.titlesize": 13.5,
        "axes.titleweight": "bold",
        "axes.titlepad": 12,
        "axes.labelsize": 10.5,
        "axes.labelweight": "medium",
        "axes.labelpad": 7,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "axes.grid.axis": "y",
        "axes.axisbelow": True,
        "axes.prop_cycle": plt.cycler(color=colors),
        "grid.color": t["grid"],
        "grid.linestyle": "-",
        "grid.linewidth": 0.75,
        "grid.alpha": 0.85,
        "xtick.color": t["muted"],
        "ytick.color": t["muted"],
        "xtick.labelsize": 9.5,
        "ytick.labelsize": 9.5,
        "xtick.major.size": 3.5,
        "ytick.major.size": 0,
        "xtick.major.width": 0.8,
        "xtick.direction": "out",
        "legend.frameon": False,
        "legend.fontsize": 9.5,
        "legend.labelcolor": t["ink"],
        "legend.handlelength": 1.8,
        "legend.borderaxespad": 0.5,
        "lines.linewidth": 2.2,
        "lines.markersize": 5.5,
        "text.color": t["ink"],
        "figure.dpi": 150,
        "savefig.dpi": 300,
    }
    plt.rcParams.update(params)
    return params


def style_axes(
    ax: plt.Axes,
    *,
    xlabel: str | None = None,
    ylabel: str | None = None,
    grid_axis: str = "y",
    minor_ticks: bool = False,
    theme: str = "light",
) -> plt.Axes:
    """Apply clean open-axis styling to an existing Matplotlib Axes."""
    t = _theme_tokens(theme)
    ax.set_facecolor(t["axes_bg"])
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color(t["spine"])
    ax.spines["bottom"].set_color(t["spine"])
    ax.spines["left"].set_linewidth(0.85)
    ax.spines["bottom"].set_linewidth(0.85)
    ax.set_axisbelow(True)
    if grid_axis in {"x", "y", "both"}:
        ax.grid(True, axis=grid_axis, color=t["grid"], linewidth=0.75, alpha=0.85)
    else:
        ax.grid(False)
    ax.tick_params(axis="x", colors=t["muted"], labelsize=9.5, length=3.5, width=0.8)
    ax.tick_params(axis="y", colors=t["muted"], labelsize=9.5, length=0)
    ax.xaxis.set_major_locator(MaxNLocator(nbins="auto", prune=None))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=6))
    if minor_ticks:
        ax.xaxis.set_minor_locator(AutoMinorLocator(2))
        ax.yaxis.set_minor_locator(AutoMinorLocator(2))
    if xlabel:
        ax.set_xlabel(xlabel, color=t["ink"], fontsize=10.5, fontweight="medium", labelpad=7)
    if ylabel:
        ax.set_ylabel(ylabel, color=t["ink"], fontsize=10.5, fontweight="medium", labelpad=8)
    return ax


def _apply_header(
    fig: plt.Figure,
    title: str | None = None,
    subtitle: str | None = None,
    *,
    theme: str = "light",
) -> None:
    t = _theme_tokens(theme)
    if title and subtitle:
        fig.suptitle(title, x=0.04, y=0.975, ha="left", fontsize=14, fontweight="bold", color=t["ink"])
        fig.text(0.04, 0.922, subtitle, ha="left", va="top", fontsize=9.8, color=t["subtle"])
    elif title:
        fig.suptitle(title, x=0.04, y=0.968, ha="left", fontsize=14, fontweight="bold", color=t["ink"])
    elif subtitle:
        fig.text(0.04, 0.955, subtitle, ha="left", va="top", fontsize=10.2, color=t["subtle"])


def figure(
    figsize: tuple[float, float] = (8.6, 5.2),
    *,
    nrows: int = 1,
    ncols: int = 1,
    theme: str = "light",
    palette: str | Sequence[str] = "default",
    title: str | None = None,
    subtitle: str | None = None,
    sharex: bool = False,
    sharey: bool = False,
    **kwargs: Any,
) -> tuple[plt.Figure, Any]:
    """Create a themed Matplotlib figure and axes with PartiCraft typography and layout."""
    apply_theme(theme=theme, palette=palette)
    fig, axes = plt.subplots(
        nrows,
        ncols,
        figsize=figsize,
        sharex=sharex,
        sharey=sharey,
        constrained_layout=False,
        **kwargs,
    )
    _apply_header(fig, title, subtitle, theme=theme)
    top = 0.84 if (title and subtitle) else 0.89 if (title or subtitle) else 0.94
    fig.subplots_adjust(left=0.10, right=0.96, bottom=0.13, top=top, wspace=0.26, hspace=0.34)
    return fig, axes


def save_figure(
    fig: plt.Figure,
    output: str | Path,
    *,
    dpi: int = 300,
    svg: bool = False,
    close: bool = True,
) -> Path:
    """Save a figure as high-DPI PNG (and optional sibling SVG) with clean margins."""
    target = Path(output)
    if not target.suffix:
        target = target.with_suffix(".png")
    target.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(
        target,
        dpi=dpi,
        bbox_inches="tight",
        pad_inches=0.18,
        facecolor=fig.get_facecolor(),
    )
    if svg:
        svg_path = target.with_suffix(".svg")
        fig.savefig(
            svg_path,
            bbox_inches="tight",
            pad_inches=0.18,
            facecolor=fig.get_facecolor(),
        )
    if close:
        plt.close(fig)
    return target.resolve()


def _normalize_line_series(series: Any) -> list[dict[str, Any]]:
    if isinstance(series, Mapping):
        items: list[dict[str, Any]] = []
        for label, value in series.items():
            if isinstance(value, Mapping):
                items.append({"label": str(label), **value})
            elif isinstance(value, (tuple, list)) and len(value) == 2:
                items.append({"label": str(label), "x": value[0], "y": value[1]})
            else:
                y = np.asarray(value, dtype=float)
                items.append({"label": str(label), "x": np.arange(len(y)), "y": y})
        return items
    if isinstance(series, tuple) and len(series) == 2 and not isinstance(series[0], Mapping):
        return [{"x": series[0], "y": series[1]}]
    if isinstance(series, Sequence) and not isinstance(series, (str, bytes)):
        if series and isinstance(series[0], Mapping):
            return [dict(item) for item in series]
        arr = np.asarray(series, dtype=float)
        if arr.ndim == 1:
            return [{"x": np.arange(len(arr)), "y": arr}]
    raise ValueError("Unsupported series format for line_chart")


def _draw_line_on_ax(
    ax: plt.Axes,
    series: Any,
    *,
    colors: Sequence[str],
    theme: str = "light",
    xlabel: str | None = None,
    ylabel: str | None = None,
    xscale: str | None = None,
    yscale: str | None = None,
    annotate_peaks: bool = False,
    highlight_bands: Sequence[tuple[float, float, str | None]] | None = None,
    reference_lines: Sequence[dict[str, Any]] | None = None,
    fill_alpha: float = 0.0,
) -> None:
    t = _theme_tokens(theme)
    items = _normalize_line_series(series)
    style_axes(ax, xlabel=xlabel, ylabel=ylabel, grid_axis="both", theme=theme)

    if highlight_bands:
        for band in highlight_bands:
            x0, x1 = float(band[0]), float(band[1])
            label = band[2] if len(band) > 2 else None
            ax.axvspan(x0, x1, color=colors[0], alpha=0.07, lw=0)
            if label:
                ax.text(
                    0.5 * (x0 + x1),
                    0.97,
                    str(label),
                    transform=ax.get_xaxis_transform(),
                    ha="center",
                    va="top",
                    fontsize=8.5,
                    color=t["subtle"],
                )

    has_labels = False
    for idx, item in enumerate(items):
        x = np.asarray(item["x"], dtype=float)
        y = np.asarray(item["y"], dtype=float)
        color = item.get("color") or colors[idx % len(colors)]
        label = item.get("label")
        if label:
            has_labels = True
        linestyle = item.get("linestyle") or item.get("style") or "-"
        marker = item.get("marker")
        linewidth = float(item.get("linewidth", 2.2))
        markevery = item.get("markevery")
        if marker is None and len(x) <= 18:
            marker = "o"
        ax.plot(
            x,
            y,
            label=label,
            color=color,
            linestyle=linestyle,
            linewidth=linewidth,
            marker=marker,
            markersize=item.get("markersize", 5.0),
            markeredgecolor=t["edge"],
            markeredgewidth=0.9 if marker else 0,
            markevery=markevery,
            zorder=3 + idx * 0.1,
        )

        if "y_low" in item and "y_high" in item:
            ax.fill_between(
                x,
                np.asarray(item["y_low"], dtype=float),
                np.asarray(item["y_high"], dtype=float),
                color=color,
                alpha=0.14,
                lw=0,
                zorder=2,
            )
        elif "yerr" in item and item["yerr"] is not None:
            yerr = np.asarray(item["yerr"], dtype=float)
            ax.fill_between(x, y - yerr, y + yerr, color=color, alpha=0.14, lw=0, zorder=2)
        elif fill_alpha > 0:
            ax.fill_between(x, y, np.nanmin(y), color=color, alpha=fill_alpha, lw=0, zorder=2)

        if annotate_peaks and len(y) > 0:
            finite_mask = np.isfinite(x) & np.isfinite(y)
            if np.any(finite_mask):
                fx, fy = x[finite_mask], y[finite_mask]
                peak_idx = int(np.argmax(np.abs(fy)))
                px, py = float(fx[peak_idx]), float(fy[peak_idx])
                ax.scatter([px], [py], s=42, color=color, edgecolor=t["edge"], linewidth=1.2, zorder=6)
                ax.annotate(
                    f"{py:.4g}",
                    xy=(px, py),
                    xytext=(0, 9),
                    textcoords="offset points",
                    ha="center",
                    va="bottom",
                    fontsize=8.5,
                    fontweight="semibold",
                    color=color,
                    bbox=dict(
                        boxstyle="round,pad=0.22",
                        facecolor=t["callout_bg"],
                        edgecolor=t["callout_edge"],
                        linewidth=0.7,
                        alpha=0.94,
                    ),
                    zorder=7,
                )

    if reference_lines:
        for ref in reference_lines:
            axis = ref.get("axis", "y")
            val = float(ref["value"])
            rcolor = ref.get("color", t["subtle"])
            rlabel = ref.get("label")
            if axis == "x":
                ax.axvline(val, color=rcolor, linestyle="--", linewidth=1.1, alpha=0.85, zorder=2.5)
                if rlabel:
                    ax.text(
                        val, 0.98, f" {rlabel}",
                        transform=ax.get_xaxis_transform(),
                        ha="left", va="top", fontsize=8.5, color=rcolor,
                    )
            else:
                ax.axhline(val, color=rcolor, linestyle="--", linewidth=1.1, alpha=0.85, zorder=2.5)
                if rlabel:
                    ax.text(
                        0.99, val, f"{rlabel} ",
                        transform=ax.get_yaxis_transform(),
                        ha="right", va="bottom", fontsize=8.5, color=rcolor,
                    )

    if xscale:
        ax.set_xscale(xscale)
    if yscale:
        ax.set_yscale(yscale)
    if has_labels:
        ncol = min(len(items), 4)
        ax.legend(loc="upper left", bbox_to_anchor=(0.0, 1.09), ncol=ncol, frameon=False)


def line_chart(
    series: Any,
    *,
    title: str | None = None,
    subtitle: str | None = None,
    xlabel: str | None = None,
    ylabel: str | None = None,
    xscale: str | None = None,
    yscale: str | None = None,
    annotate_peaks: bool = False,
    highlight_bands: Sequence[tuple[float, float, str | None]] | None = None,
    reference_lines: Sequence[dict[str, Any]] | None = None,
    fill_alpha: float = 0.0,
    output: str | Path | None = "reports/line_chart.png",
    svg: bool = False,
    theme: str = "light",
    palette: str | Sequence[str] = "default",
    figsize: tuple[float, float] = (8.8, 5.2),
    dpi: int = 300,
) -> Path | tuple[plt.Figure, plt.Axes]:
    """Create a publication-grade line / multi-curve chart."""
    colors = _palette_colors(palette)
    fig, ax = figure(figsize=figsize, theme=theme, palette=colors, title=title, subtitle=subtitle)
    _draw_line_on_ax(
        ax,
        series,
        colors=colors,
        theme=theme,
        xlabel=xlabel,
        ylabel=ylabel,
        xscale=xscale,
        yscale=yscale,
        annotate_peaks=annotate_peaks,
        highlight_bands=highlight_bands,
        reference_lines=reference_lines,
        fill_alpha=fill_alpha,
    )
    if output is None:
        return fig, ax
    return save_figure(fig, output, dpi=dpi, svg=svg)


def _draw_bar_on_ax(
    ax: plt.Axes,
    categories: Sequence[str],
    values: Sequence[float] | Mapping[str, Sequence[float]],
    *,
    colors: Sequence[str],
    theme: str = "light",
    xlabel: str | None = None,
    ylabel: str | None = None,
    horizontal: bool = False,
    show_values: bool = True,
    value_fmt: str = "{:.4g}",
) -> None:
    t = _theme_tokens(theme)
    cats = [str(c) for c in categories]
    positions = np.arange(len(cats), dtype=float)
    style_axes(ax, xlabel=xlabel, ylabel=ylabel, grid_axis="x" if horizontal else "y", theme=theme)

    if isinstance(values, Mapping):
        series_items = [(str(k), np.asarray(v, dtype=float)) for k, v in values.items()]
    else:
        series_items = [(None, np.asarray(values, dtype=float))]

    n_series = max(1, len(series_items))
    group_width = 0.72 if n_series > 1 else 0.56
    bar_width = group_width / n_series

    for idx, (label, vals) in enumerate(series_items):
        offset = (idx - (n_series - 1) / 2.0) * bar_width
        color = colors[idx % len(colors)]
        if horizontal:
            bars = ax.barh(
                positions + offset,
                vals,
                height=bar_width * 0.92,
                label=label,
                color=color,
                edgecolor=t["edge"],
                linewidth=0.6,
                zorder=3,
            )
            if show_values:
                for bar, val in zip(bars, vals):
                    ax.text(
                        val,
                        bar.get_y() + bar.get_height() / 2.0,
                        f" {value_fmt.format(val)}",
                        va="center",
                        ha="left",
                        fontsize=8.5,
                        color=t["muted"],
                    )
        else:
            bars = ax.bar(
                positions + offset,
                vals,
                width=bar_width * 0.92,
                label=label,
                color=color,
                edgecolor=t["edge"],
                linewidth=0.6,
                zorder=3,
            )
            if show_values:
                for bar, val in zip(bars, vals):
                    va = "bottom" if val >= 0 else "top"
                    dy = 4 if val >= 0 else -4
                    ax.annotate(
                        value_fmt.format(val),
                        xy=(bar.get_x() + bar.get_width() / 2.0, val),
                        xytext=(0, dy),
                        textcoords="offset points",
                        ha="center",
                        va=va,
                        fontsize=8.5,
                        color=t["muted"],
                    )

    if horizontal:
        ax.set_yticks(positions)
        ax.set_yticklabels(cats)
        ax.invert_yaxis()
        ax.margins(x=0.14)
    else:
        ax.set_xticks(positions)
        ax.set_xticklabels(cats, rotation=20 if max((len(c) for c in cats), default=0) > 8 else 0)
        ax.margins(y=0.14)

    if any(label for label, _ in series_items):
        ax.legend(loc="upper left", bbox_to_anchor=(0.0, 1.09), ncol=min(n_series, 4), frameon=False)


def bar_chart(
    categories: Sequence[str],
    values: Sequence[float] | Mapping[str, Sequence[float]],
    *,
    title: str | None = None,
    subtitle: str | None = None,
    xlabel: str | None = None,
    ylabel: str | None = None,
    horizontal: bool = False,
    show_values: bool = True,
    value_fmt: str = "{:.4g}",
    output: str | Path | None = "reports/bar_chart.png",
    svg: bool = False,
    theme: str = "light",
    palette: str | Sequence[str] = "default",
    figsize: tuple[float, float] = (8.6, 5.0),
    dpi: int = 300,
) -> Path | tuple[plt.Figure, plt.Axes]:
    """Create a clean single-series or grouped bar chart."""
    colors = _palette_colors(palette)
    fig, ax = figure(figsize=figsize, theme=theme, palette=colors, title=title, subtitle=subtitle)
    _draw_bar_on_ax(
        ax,
        categories,
        values,
        colors=colors,
        theme=theme,
        xlabel=xlabel,
        ylabel=ylabel,
        horizontal=horizontal,
        show_values=show_values,
        value_fmt=value_fmt,
    )
    if output is None:
        return fig, ax
    return save_figure(fig, output, dpi=dpi, svg=svg)


def scatter_chart(
    datasets: Any,
    *,
    title: str | None = None,
    subtitle: str | None = None,
    xlabel: str | None = None,
    ylabel: str | None = None,
    trendline: bool = False,
    output: str | Path | None = "reports/scatter_chart.png",
    svg: bool = False,
    theme: str = "light",
    palette: str | Sequence[str] = "default",
    figsize: tuple[float, float] = (8.4, 5.2),
    dpi: int = 300,
) -> Path | tuple[plt.Figure, plt.Axes]:
    """Create a translucent scatter plot with optional linear regression trendline & R^2."""
    colors = _palette_colors(palette)
    t = _theme_tokens(theme)
    fig, ax = figure(figsize=figsize, theme=theme, palette=colors, title=title, subtitle=subtitle)
    style_axes(ax, xlabel=xlabel, ylabel=ylabel, grid_axis="both", theme=theme)
    items = _normalize_line_series(datasets)

    has_labels = False
    for idx, item in enumerate(items):
        x = np.asarray(item["x"], dtype=float)
        y = np.asarray(item["y"], dtype=float)
        color = item.get("color") or colors[idx % len(colors)]
        label = item.get("label")
        if label:
            has_labels = True
        ax.scatter(
            x,
            y,
            s=item.get("size", 46),
            color=color,
            alpha=item.get("alpha", 0.78),
            edgecolor=t["edge"],
            linewidth=0.75,
            label=label,
            zorder=3,
        )
        if trendline and len(x) >= 2:
            mask = np.isfinite(x) & np.isfinite(y)
            if np.count_nonzero(mask) >= 2:
                fx, fy = x[mask], y[mask]
                slope, intercept = np.polyfit(fx, fy, 1)
                x_fit = np.linspace(float(np.min(fx)), float(np.max(fx)), 100)
                y_fit = slope * x_fit + intercept
                ss_res = float(np.sum((fy - (slope * fx + intercept)) ** 2))
                ss_tot = float(np.sum((fy - np.mean(fy)) ** 2))
                r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0
                fit_label = f"{label} fit ($R^2$={r2:.3f})" if label else f"Linear fit ($R^2$={r2:.3f})"
                has_labels = True
                ax.plot(x_fit, y_fit, color=color, linestyle="--", linewidth=1.6, alpha=0.9, label=fit_label, zorder=4)

    if has_labels:
        ax.legend(loc="upper left", bbox_to_anchor=(0.0, 1.09), ncol=min(len(items) * (2 if trendline else 1), 3), frameon=False)
    if output is None:
        return fig, ax
    return save_figure(fig, output, dpi=dpi, svg=svg)


def dual_axis(
    x: Sequence[float],
    left_series: Mapping[str, Sequence[float]] | tuple[str, Sequence[float]],
    right_series: Mapping[str, Sequence[float]] | tuple[str, Sequence[float]],
    *,
    title: str | None = None,
    subtitle: str | None = None,
    xlabel: str | None = None,
    left_ylabel: str | None = None,
    right_ylabel: str | None = None,
    output: str | Path | None = "reports/dual_axis.png",
    svg: bool = False,
    theme: str = "light",
    palette: str | Sequence[str] = "default",
    figsize: tuple[float, float] = (8.8, 5.2),
    dpi: int = 300,
) -> Path | tuple[plt.Figure, tuple[plt.Axes, plt.Axes]]:
    """Create a clean dual-Y-axis chart with color-coordinated axes and unified legend."""
    colors = _palette_colors(palette)
    t = _theme_tokens(theme)
    fig, ax_left = figure(figsize=figsize, theme=theme, palette=colors, title=title, subtitle=subtitle)
    style_axes(ax_left, xlabel=xlabel, ylabel=left_ylabel, grid_axis="y", theme=theme)
    ax_right = ax_left.twinx()
    ax_right.spines["top"].set_visible(False)
    ax_right.spines["left"].set_visible(False)
    ax_right.spines["right"].set_visible(True)
    ax_right.spines["right"].set_color(colors[1])
    ax_right.spines["right"].set_linewidth(0.95)
    ax_right.tick_params(axis="y", colors=colors[1], labelsize=9.5, length=0)
    if right_ylabel:
        ax_right.set_ylabel(right_ylabel, color=colors[1], fontsize=10.5, fontweight="medium", labelpad=8)
    ax_left.spines["left"].set_color(colors[0])
    ax_left.tick_params(axis="y", colors=colors[0])
    if left_ylabel:
        ax_left.yaxis.label.set_color(colors[0])

    x_arr = np.asarray(x, dtype=float)
    left_map = {left_series[0]: left_series[1]} if isinstance(left_series, tuple) else dict(left_series)
    right_map = {right_series[0]: right_series[1]} if isinstance(right_series, tuple) else dict(right_series)

    handles, labels = [], []
    color_idx = 0
    for name, y_vals in left_map.items():
        c = colors[color_idx % len(colors)]
        color_idx += 1
        (line,) = ax_left.plot(x_arr, np.asarray(y_vals, dtype=float), color=c, linewidth=2.2, label=name)
        handles.append(line)
        labels.append(name)
    for name, y_vals in right_map.items():
        c = colors[color_idx % len(colors)]
        color_idx += 1
        (line,) = ax_right.plot(x_arr, np.asarray(y_vals, dtype=float), color=c, linestyle="--", linewidth=2.1, label=name)
        handles.append(line)
        labels.append(name)

    ax_left.legend(handles, labels, loc="upper left", bbox_to_anchor=(0.0, 1.09), ncol=min(len(labels), 4), frameon=False)
    if output is None:
        return fig, (ax_left, ax_right)
    return save_figure(fig, output, dpi=dpi, svg=svg)


def heatmap(
    matrix: Sequence[Sequence[float]],
    *,
    xlabels: Sequence[str] | None = None,
    ylabels: Sequence[str] | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    xlabel: str | None = None,
    ylabel: str | None = None,
    cbar_label: str | None = None,
    cmap: str = "viridis",
    annotate: bool = True,
    value_fmt: str = "{:.2g}",
    output: str | Path | None = "reports/heatmap.png",
    svg: bool = False,
    theme: str = "light",
    figsize: tuple[float, float] = (7.8, 6.0),
    dpi: int = 300,
) -> Path | tuple[plt.Figure, plt.Axes]:
    """Create a clean heatmap with adaptive text contrast and refined colorbar."""
    t = _theme_tokens(theme)
    data = np.asarray(matrix, dtype=float)
    fig, ax = figure(figsize=figsize, theme=theme, title=title, subtitle=subtitle)
    im = ax.imshow(data, cmap=cmap, aspect="auto")
    ax.grid(False)
    for spine in ax.spines.values():
        spine.set_visible(False)

    if xlabels is not None:
        ax.set_xticks(np.arange(len(xlabels)))
        ax.set_xticklabels([str(v) for v in xlabels], rotation=25, ha="right")
    if ylabels is not None:
        ax.set_yticks(np.arange(len(ylabels)))
        ax.set_yticklabels([str(v) for v in ylabels])
    if xlabel:
        ax.set_xlabel(xlabel, color=t["ink"], fontsize=10.5)
    if ylabel:
        ax.set_ylabel(ylabel, color=t["ink"], fontsize=10.5)

    cbar = fig.colorbar(im, ax=ax, fraction=0.045, pad=0.03)
    cbar.outline.set_visible(False)
    cbar.ax.tick_params(colors=t["muted"], labelsize=9, length=0)
    if cbar_label:
        cbar.set_label(cbar_label, color=t["ink"], fontsize=10)

    if annotate and data.size <= 225:
        vmin, vmax = float(np.nanmin(data)), float(np.nanmax(data))
        threshold = vmin + 0.52 * (vmax - vmin) if vmax > vmin else vmin
        for r in range(data.shape[0]):
            for c in range(data.shape[1]):
                val = data[r, c]
                if not np.isfinite(val):
                    continue
                txt_color = "#0F172A" if val >= threshold else "#F8FAFC"
                ax.text(c, r, value_fmt.format(val), ha="center", va="center", fontsize=8.5, color=txt_color)

    if output is None:
        return fig, ax
    return save_figure(fig, output, dpi=dpi, svg=svg)


def histogram(
    data: Sequence[float] | Mapping[str, Sequence[float]],
    *,
    bins: int | str = "auto",
    kde: bool = True,
    title: str | None = None,
    subtitle: str | None = None,
    xlabel: str | None = None,
    ylabel: str | None = None,
    output: str | Path | None = "reports/histogram.png",
    svg: bool = False,
    theme: str = "light",
    palette: str | Sequence[str] = "default",
    figsize: tuple[float, float] = (8.6, 5.0),
    dpi: int = 300,
) -> Path | tuple[plt.Figure, plt.Axes]:
    """Create a distribution histogram with optional smooth KDE curve and mean indicator."""
    colors = _palette_colors(palette)
    t = _theme_tokens(theme)
    fig, ax = figure(figsize=figsize, theme=theme, palette=colors, title=title, subtitle=subtitle)
    style_axes(ax, xlabel=xlabel, ylabel=ylabel or ("Density" if kde else "Count"), grid_axis="y", theme=theme)

    series_map = dict(data) if isinstance(data, Mapping) else {None: data}
    has_labels = False
    for idx, (label, vals) in enumerate(series_map.items()):
        arr = np.asarray(vals, dtype=float)
        arr = arr[np.isfinite(arr)]
        if arr.size == 0:
            continue
        color = colors[idx % len(colors)]
        if label:
            has_labels = True
        ax.hist(
            arr,
            bins=bins,
            density=kde,
            alpha=0.35 if len(series_map) > 1 else 0.55,
            color=color,
            edgecolor=t["edge"],
            linewidth=0.8,
            label=label,
            zorder=3,
        )
        if kde and arr.size >= 4 and float(np.std(arr)) > 0:
            try:
                from scipy.stats import gaussian_kde

                grid = np.linspace(float(np.min(arr)), float(np.max(arr)), 240)
                ax.plot(grid, gaussian_kde(arr)(grid), color=color, linewidth=2.2, zorder=4)
            except Exception:
                pass
        mean_val = float(np.mean(arr))
        ax.axvline(mean_val, color=color, linestyle="--", linewidth=1.2, alpha=0.85, zorder=4)

    if has_labels:
        ax.legend(loc="upper left", bbox_to_anchor=(0.0, 1.09), ncol=min(len(series_map), 4), frameon=False)
    if output is None:
        return fig, ax
    return save_figure(fig, output, dpi=dpi, svg=svg)


def multi_panel(
    panels: Sequence[Mapping[str, Any]],
    *,
    ncols: int = 2,
    title: str | None = None,
    subtitle: str | None = None,
    output: str | Path | None = "reports/multi_panel.png",
    svg: bool = False,
    theme: str = "light",
    palette: str | Sequence[str] = "default",
    figsize: tuple[float, float] | None = None,
    dpi: int = 300,
) -> Path | tuple[plt.Figure, list[plt.Axes]]:
    """Compose a multi-panel publication figure with automatic (a)/(b)/(c) panel labels."""
    if not panels:
        raise ValueError("multi_panel requires at least one panel specification")
    colors = _palette_colors(palette)
    t = _theme_tokens(theme)
    n = len(panels)
    cols = max(1, min(ncols, n))
    rows = (n + cols - 1) // cols
    size = figsize or (5.4 * cols, 4.1 * rows + (0.6 if title else 0.2))
    fig, axes_grid = figure(
        figsize=size,
        nrows=rows,
        ncols=cols,
        theme=theme,
        palette=colors,
        title=title,
        subtitle=subtitle,
    )
    axes_list = list(np.atleast_1d(axes_grid).ravel())

    for idx, panel in enumerate(panels):
        ax = axes_list[idx]
        kind = str(panel.get("kind", "line")).lower()
        panel_title = panel.get("title")
        prefix = f"({chr(97 + idx)}) "
        if panel_title:
            ax.set_title(f"{prefix}{panel_title}", loc="left", fontsize=11, fontweight="semibold", color=t["ink"], pad=16)
        if kind == "bar":
            _draw_bar_on_ax(
                ax,
                panel["categories"],
                panel["values"],
                colors=colors,
                theme=theme,
                xlabel=panel.get("xlabel"),
                ylabel=panel.get("ylabel"),
                horizontal=bool(panel.get("horizontal", False)),
                show_values=bool(panel.get("show_values", True)),
            )
        else:
            _draw_line_on_ax(
                ax,
                panel["series"],
                colors=colors,
                theme=theme,
                xlabel=panel.get("xlabel"),
                ylabel=panel.get("ylabel"),
                xscale=panel.get("xscale"),
                yscale=panel.get("yscale"),
                annotate_peaks=bool(panel.get("annotate_peaks", False)),
                highlight_bands=panel.get("highlight_bands"),
                reference_lines=panel.get("reference_lines"),
                fill_alpha=float(panel.get("fill_alpha", 0.0)),
            )

    if extra_ax_list := axes_list[n:]:
        for extra_ax in extra_ax_list:
            extra_ax.set_visible(False)

    if output is None:
        return fig, axes_list[:n]
    return save_figure(fig, output, dpi=dpi, svg=svg)


_PREVIEW_BASE_FRAME_INTERVAL_MS = 180.0
_MIN_PREVIEW_FRAME_INTERVAL_MS = 30.0
_GIF_TICK_MS = 10
_TIME_UNIT_TO_MS: dict[str, float] = {
    "s": 1000.0,
    "sec": 1000.0,
    "secs": 1000.0,
    "second": 1000.0,
    "seconds": 1000.0,
    "ms": 1.0,
    "msec": 1.0,
    "millisecond": 1.0,
    "milliseconds": 1.0,
    "us": 0.001,
    "µs": 0.001,
    "μs": 0.001,
    "usec": 0.001,
    "microsecond": 0.001,
    "microseconds": 0.001,
    "min": 60000.0,
    "mins": 60000.0,
    "minute": 60000.0,
    "minutes": 60000.0,
    "h": 3600000.0,
    "hr": 3600000.0,
    "hrs": 3600000.0,
    "hour": 3600000.0,
    "hours": 3600000.0,
}


def _round_10ms(ms: float) -> int:
    """Half-up 10ms quantization matching JS Math.round(ms / 10) * 10 on non-negative values."""
    return int(np.floor(float(ms) / 10.0 + 0.5)) * 10


def _resolve_time_unit_ms(time_unit: str | None) -> float:
    if time_unit is None or (isinstance(time_unit, str) and not time_unit.strip()):
        return 1000.0
    if not isinstance(time_unit, str):
        raise ValueError("time_unit must be a string")
    cleaned = time_unit.strip()
    if cleaned in _TIME_UNIT_TO_MS:
        return _TIME_UNIT_TO_MS[cleaned]
    lowered = cleaned.lower()
    if lowered in _TIME_UNIT_TO_MS:
        return _TIME_UNIT_TO_MS[lowered]
    raise ValueError(f"Unsupported time_unit: {time_unit!r}")


def gif_frame_durations_ms(
    frames_or_times: int | Mapping[str, Any] | Sequence[Any],
    *,
    speed: float = 1.0,
    fps: float | None = None,
    total_duration_s: float | None = None,
    max_frames: int | None = None,
    sample_indices: Sequence[int] | None = None,
    timing_mode: str = "preview",
    time_unit: str | None = None,
) -> tuple[list[int], list[int]]:
    """Compute (selected_indices, durations_ms) under cross-stack contract S2-GIF-TIMING-V1."""
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not np.isfinite(speed) or not 0.1 <= float(speed) <= 10.0:
        raise ValueError("speed must be a finite number in [0.1, 10.0]")
    if timing_mode not in ("preview", "physical"):
        raise ValueError("timing_mode must be 'preview' or 'physical'")
    inferred_unit: str | None = None
    if isinstance(frames_or_times, int) and not isinstance(frames_or_times, bool):
        if frames_or_times < 1:
            raise ValueError("frame count must be >= 1")
        source_count = frames_or_times
        times: list[float] | None = None
    else:
        if isinstance(frames_or_times, Mapping):
            if isinstance(frames_or_times.get("time_unit"), str) and frames_or_times["time_unit"].strip():
                inferred_unit = frames_or_times["time_unit"].strip()
            axes = frames_or_times.get("axes")
            if not isinstance(axes, list) and isinstance(frames_or_times.get("dataset"), Mapping):
                axes = frames_or_times["dataset"].get("axes")
            if inferred_unit is None and isinstance(axes, list):
                for ax in axes:
                    if isinstance(ax, Mapping) and (ax.get("id") == "time" or ax.get("kind") == "time"):
                        if isinstance(ax.get("unit"), str) and ax["unit"].strip():
                            inferred_unit = ax["unit"].strip()
                            break
            raw_seq = frames_or_times.get("samples")
            if raw_seq is None:
                raw_seq = frames_or_times.get("frames")
            seq = list(raw_seq or ())
        else:
            seq = list(frames_or_times)
        source_count = len(seq)
        if source_count < 1:
            raise ValueError("frames_or_times must contain at least 1 item")
        parsed_times: list[float] = []
        valid_times = True
        for item in seq:
            raw = None
            if isinstance(item, Mapping):
                if inferred_unit is None:
                    if isinstance(item.get("time_unit"), str) and item["time_unit"].strip():
                        inferred_unit = item["time_unit"].strip()
                    elif isinstance(item.get("units"), Mapping) and isinstance(item["units"].get("time"), str):
                        inferred_unit = item["units"]["time"].strip()
                coords = item.get("coordinates")
                if isinstance(coords, Mapping) and "time" in coords:
                    raw = coords.get("time")
                elif "time" in item:
                    raw = item.get("time")
                elif "t" in item:
                    raw = item.get("t")
            elif not isinstance(item, bool) and isinstance(item, (int, float)):
                raw = item
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not np.isfinite(float(raw)):
                valid_times = False
                break
            parsed_times.append(float(raw))
        times = parsed_times if valid_times else None

    unit_ms = _resolve_time_unit_ms(time_unit if time_unit is not None else inferred_unit)
    speed_f = float(speed)
    base_step_ms = max(_MIN_PREVIEW_FRAME_INTERVAL_MS, _PREVIEW_BASE_FRAME_INTERVAL_MS / speed_f)

    if sample_indices is not None:
        raw_indices = list(sample_indices)
        if not raw_indices:
            raise ValueError("sample_indices must not be empty")
        selected_indices: list[int] = []
        for idx in raw_indices:
            if isinstance(idx, bool) or not isinstance(idx, int) or not 0 <= idx < source_count:
                raise ValueError("sample_indices must be integers in [0, N-1]")
            if selected_indices and idx <= selected_indices[-1]:
                raise ValueError("sample_indices must be strictly ascending")
            selected_indices.append(idx)
        if source_count == 1:
            selected_indices = [0]
        elif selected_indices[0] != 0 or selected_indices[-1] != source_count - 1:
            raise ValueError("sample_indices must start at 0 and end at N-1")
    elif max_frames is not None and source_count > max_frames:
        if max_frames < 1:
            raise ValueError("max_frames must be >= 1")
        if max_frames == 1:
            selected_indices = [source_count - 1]
        else:
            selected_indices = []
            for i in range(max_frames):
                s_idx = int(np.floor(i * (source_count - 1) / (max_frames - 1) + 0.5))
                if not selected_indices or s_idx > selected_indices[-1]:
                    selected_indices.append(s_idx)
            if selected_indices[0] != 0:
                selected_indices.insert(0, 0)
            if selected_indices[-1] != source_count - 1:
                selected_indices[-1] = source_count - 1
    else:
        selected_indices = list(range(source_count))

    kept = len(selected_indices)
    if source_count == 1 or kept == 1:
        single_ms = max(_GIF_TICK_MS, _round_10ms(base_step_ms))
        return selected_indices, [single_ms]

    sampled_times: list[float] | None = None
    if times is not None:
        candidate = [times[idx] for idx in selected_indices]
        if (
            all(np.isfinite(val) for val in candidate)
            and all(candidate[i + 1] >= candidate[i] for i in range(kept - 1))
            and (candidate[-1] - candidate[0]) > 0.0
        ):
            sampled_times = candidate

    if total_duration_s is not None:
        total_span_ms = float(total_duration_s) * 1000.0 / speed_f
        hold_step_ms = total_span_ms / float(source_count - 1)
    elif fps is not None:
        fps_step_ms = 1000.0 / (float(fps) * speed_f)
        total_span_ms = float(source_count - 1) * fps_step_ms
        hold_step_ms = fps_step_ms
    elif timing_mode == "physical" and sampled_times is not None:
        total_span_ms = (sampled_times[-1] - sampled_times[0]) * unit_ms / speed_f
        hold_step_ms = total_span_ms / float(source_count - 1)
    else:
        total_span_ms = float(source_count - 1) * base_step_ms
        hold_step_ms = base_step_ms

    if sampled_times is not None:
        s0, s_span = sampled_times[0], sampled_times[-1] - sampled_times[0]
        ideal_times = [total_span_ms * ((s_m - s0) / s_span) for s_m in sampled_times]
    else:
        denom = float(source_count - 1)
        ideal_times = [total_span_ms * (float(k_m) / denom) for k_m in selected_indices]
    ideal_times.append(total_span_ms + hold_step_ms)

    q_ticks = [_round_10ms(t_val) for t_val in ideal_times]
    durations_ms = [max(_GIF_TICK_MS, q_ticks[m + 1] - q_ticks[m]) for m in range(kept)]
    return selected_indices, durations_ms


def _encode_gif_item(item: Any, *, dpi: int, close_figures: bool):
    from io import BytesIO
    from PIL import Image

    try:
        if isinstance(item, plt.Figure):
            buf = BytesIO()
            item.savefig(buf, format="png", dpi=dpi, bbox_inches="tight", pad_inches=0.12, facecolor=item.get_facecolor())
            buf.seek(0)
            with Image.open(buf) as opened:
                rgb = opened.convert("RGB")
        elif isinstance(item, Image.Image):
            rgb = item.convert("RGB")
        elif isinstance(item, (str, Path)):
            with Image.open(item) as opened:
                rgb = opened.convert("RGB")
        else:
            arr = np.asarray(item)
            if arr.dtype != np.uint8:
                arr = np.clip(arr, 0, 255).astype(np.uint8)
            rgb = Image.fromarray(arr).convert("RGB")
        return rgb.quantize(colors=256, dither=Image.Dither.NONE)
    finally:
        if close_figures and isinstance(item, plt.Figure):
            plt.close(item)


def _insert_bounded_slot(slots: list[tuple[int, Any]], idx: int, q_img: Any, cap: int | None) -> None:
    if cap is None or len(slots) < cap:
        slots.append((idx, q_img))
        return
    if cap == 1:
        q_img.close()
        return
    best_k = 1
    best_span = (slots[2][0] if cap > 2 else idx) - slots[0][0]
    for k in range(2, cap):
        next_idx = idx if k == cap - 1 else slots[k + 1][0]
        span = next_idx - slots[k - 1][0]
        if span < best_span:
            best_span = span
            best_k = k
    _, evicted = slots.pop(best_k)
    evicted.close()
    slots.append((idx, q_img))


def save_gif(
    frames: Sequence[Any],
    output: str | Path = "reports/animation.gif",
    *,
    frame_times: int | Mapping[str, Any] | Sequence[Any] | None = None,
    speed: float = 1.0,
    fps: float | None = None,
    total_duration_s: float | None = None,
    max_frames: int | None = 120,
    sample_indices: Sequence[int] | None = None,
    timing_mode: str = "preview",
    time_unit: str | None = None,
    dpi: int = 160,
    loop: int = 0,
    close_figures: bool = True,
) -> Path:
    """Save Matplotlib Figures, PIL Images, numpy RGB arrays, or image paths as a preview-synced GIF."""
    if isinstance(frames, (list, tuple)):
        items = frames
        if not items:
            raise ValueError("save_gif requires at least one frame")
        timing_source: int | Mapping[str, Any] | Sequence[Any] = frame_times if frame_times is not None else len(items)
        selected_indices, durations_ms = gif_frame_durations_ms(
            timing_source,
            speed=speed,
            fps=fps,
            total_duration_s=total_duration_s,
            max_frames=max_frames,
            sample_indices=sample_indices,
            timing_mode=timing_mode,
            time_unit=time_unit,
        )
        if frame_times is not None and not isinstance(frame_times, (int, Mapping)):
            ft_len = len(list(frame_times))
            if ft_len != len(items) and not (sample_indices is not None and len(items) == len(selected_indices)):
                raise ValueError("frame_times length must match frames length")

        chosen_items = (
            items
            if (sample_indices is not None and len(items) == len(selected_indices) and len(items) <= max(selected_indices) + 1 and len(items) != max(selected_indices) + 1)
            else [items[idx] for idx in selected_indices]
        )

        encoded = [_encode_gif_item(item, dpi=dpi, close_figures=False) for item in chosen_items]
        if close_figures:
            for item in items:
                if isinstance(item, plt.Figure):
                    plt.close(item)
    else:
        if frames is None:
            raise ValueError("save_gif requires at least one frame")
        ft_materialized = (
            list(frame_times)
            if (frame_times is not None and not isinstance(frame_times, (int, Mapping)))
            else frame_times
        )
        if ft_materialized is not None:
            selected_indices, durations_ms = gif_frame_durations_ms(
                ft_materialized,
                speed=speed,
                fps=fps,
                total_duration_s=total_duration_s,
                max_frames=max_frames,
                sample_indices=sample_indices,
                timing_mode=timing_mode,
                time_unit=time_unit,
            )
            wanted = set(selected_indices)
            kept_count = len(selected_indices)
            stored: dict[int, Any] = {}
            total_seen = 0
            for idx, item in enumerate(frames):
                total_seen = idx + 1
                if idx in wanted or (sample_indices is not None and idx < kept_count):
                    stored[idx] = _encode_gif_item(item, dpi=dpi, close_figures=close_figures)
                elif close_figures and isinstance(item, plt.Figure):
                    plt.close(item)
            if total_seen == 0:
                raise ValueError("save_gif requires at least one frame")
            use_presampled = (
                sample_indices is not None
                and total_seen == kept_count
                and total_seen <= max(selected_indices) + 1
                and total_seen != max(selected_indices) + 1
            )
            if not use_presampled and not isinstance(ft_materialized, (int, Mapping)) and len(ft_materialized) != total_seen:
                for img in stored.values():
                    img.close()
                raise ValueError("frame_times length must match frames length")
            chosen_keys = list(range(kept_count)) if use_presampled else list(selected_indices)
            used_keys = set(chosen_keys)
            encoded = [stored[k] for k in chosen_keys]
            for k, img in stored.items():
                if k not in used_keys:
                    img.close()
        elif sample_indices is not None:
            req_indices = [int(i) for i in sample_indices]
            wanted = set(req_indices)
            kept_count = len(req_indices)
            stored = {}
            total_seen = 0
            for idx, item in enumerate(frames):
                total_seen = idx + 1
                if idx in wanted or idx < kept_count:
                    stored[idx] = _encode_gif_item(item, dpi=dpi, close_figures=close_figures)
                elif close_figures and isinstance(item, plt.Figure):
                    plt.close(item)
            if total_seen == 0:
                raise ValueError("save_gif requires at least one frame")
            timing_n = max(total_seen, (max(req_indices) + 1) if req_indices else total_seen)
            selected_indices, durations_ms = gif_frame_durations_ms(
                timing_n,
                speed=speed,
                fps=fps,
                total_duration_s=total_duration_s,
                max_frames=max_frames,
                sample_indices=sample_indices,
                timing_mode=timing_mode,
                time_unit=time_unit,
            )
            use_presampled = (
                total_seen == len(selected_indices)
                and total_seen <= max(selected_indices) + 1
                and total_seen != max(selected_indices) + 1
            )
            chosen_keys = list(range(len(selected_indices))) if use_presampled else list(selected_indices)
            used_keys = set(chosen_keys)
            encoded = [stored[k] for k in chosen_keys]
            for k, img in stored.items():
                if k not in used_keys:
                    img.close()
        else:
            cap = int(max_frames) if (max_frames is not None and int(max_frames) >= 1) else None
            slots: list[tuple[int, Any]] = []
            total_seen = 0
            for idx, item in enumerate(frames):
                total_seen = idx + 1
                q_img = _encode_gif_item(item, dpi=dpi, close_figures=close_figures)
                _insert_bounded_slot(slots, idx, q_img, cap)
            if total_seen == 0:
                raise ValueError("save_gif requires at least one frame")
            kept_indices = [i for i, _ in slots]
            encoded = [img for _, img in slots]
            _, durations_ms = gif_frame_durations_ms(
                total_seen,
                speed=speed,
                fps=fps,
                total_duration_s=total_duration_s,
                max_frames=max_frames,
                sample_indices=kept_indices,
                timing_mode=timing_mode,
                time_unit=time_unit,
            )

    target = Path(output)
    if target.suffix.lower() != ".gif":
        target = target.with_suffix(".gif")
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded[0].save(
        target,
        format="GIF",
        save_all=True,
        append_images=encoded[1:],
        duration=durations_ms,
        loop=int(loop),
    )
    return target.resolve()
