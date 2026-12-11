"""Prepare comparable publication curves from validated benchmark traces."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import ceil, floor, log10

import numpy as np
import plotly.graph_objects as go
from notebooks.analysis.benchmark.plotting.style import (
    FONT_FAMILY,
    get_rgba_fill,
    get_solver_line_style,
)
from notebooks.analysis.publication.analysis import (
    DEFAULT_BUDGET,
    PreparedPublication,
    PublicationPanel,
)
from notebooks.analysis.publication.plan import model_display_name
from plotly.subplots import make_subplots


@dataclass(frozen=True, slots=True)
class PublicationStyle:
    """Shared typography, geometry and line treatments for publication plots."""

    panel_width: int = 440
    panel_height: int = 340
    text_color: str = "#17212c"
    axis_color: str = "#526071"
    grid_color: str = "#e5e8ed"
    font_size: int = 15
    band_opacity: float = 0.10
    horizontal_spacing: float = 0.15
    row_title_space: float = 0.42
    left_margin: int = 90
    right_margin: int = 23
    top_margin: int = 43
    untitled_top_margin: int = 13
    bottom_margin: int = 150
    legend_offset: int = 88
    x_label_offset: int = 38
    y_label_offset: int = 73

    @property
    def axis(self) -> dict:
        return dict(
            showline=True,
            linecolor=self.axis_color,
            gridcolor=self.grid_color,
            ticks="outside",
            ticklen=3,
            zeroline=False,
        )


_STYLE = PublicationStyle()
# Canonical display name, color, and dash. Keep these fixed across comparisons.
_SERIES_STYLE = {
    "cma-es": ("CMA-ES", "#444444", "dash", "circle"),
    "de": ("DE", "#44AA99", "dot", "square"),
    "pso": ("PSO", "#999933", "dashdot", "diamond"),
    "qwen2.5-coder-14b": ("Qwen 14B", "#AA4499", "longdashdot", "circle"),
    "qwen2.5-coder-32b": ("Qwen 32B", "#117733", "longdash", "square"),
    "qwen3-coder-next": ("Qwen3", "#0072B2", "solid", "diamond"),
    "gpt-6 luna": ("Luna", "#CC6677", "longdashdot", "triangle-up"),
    "gpt-6-luna": ("Luna", "#CC6677", "longdashdot", "triangle-up"),
    "claude-sonnet-5-5": ("Claude Sonnet 5.5", "#B85C00", "dashdot", "hexagon"),
    "baseline": ("Baseline", "#0072B2", "solid", "circle"),
    "thinking": ("Thinking", "#AA4499", "dash", "square"),
    "vectorization": ("Vectorization", "#117733", "longdash", "diamond"),
    "guided": ("Guided", "#B85C00", "longdashdot", "triangle-up"),
    "explicit": ("Explicit", "#0072B2", "solid", "circle"),
    "implicit": ("Implicit", "#B85C00", "longdash", "square"),
}
_BASELINES = {"cma-es", "de", "pso"}
_LEGEND_RANK = {
    "qwen2.5-coder-14b": 10,
    "qwen2.5-coder-32b": 20,
    "qwen3-coder-next": 30,
    "gpt-6 luna": 40,
    "gpt-6-luna": 40,
    "claude-sonnet-5-5": 50,
    "cma-es": 60,
    "de": 70,
    "pso": 80,
}
_SHORT_FAMILIES = {
    "Low or moderately conditioned": "Low or moderately<br>conditioned",
    "Highly ill-conditioned": "Highly<br>ill-conditioned",
    "Multimodal with adequate global structure": "Multimodal with adequate<br>global structure",
    "Multimodal with weak global structure": "Multimodal with weak<br>global structure",
}


def _panel_labels(titles: Sequence[str]) -> list[str]:
    if len(titles) == 1:
        return list(titles)
    return [
        f"({chr(ord('a') + index)}) {title}" if title else "" for index, title in enumerate(titles)
    ]


def _series_key(solver: str) -> str:
    return (
        solver.casefold().removeprefix("gwdg.").removeprefix("openai.").removeprefix("anthropic.")
    )


def _display_name(solver: str) -> str:
    role, separator, condition = solver.partition(" · ")
    if separator and role.casefold() == "champion":
        return condition
    return model_display_name(solver)


def _style(solver: str) -> dict[str, str | float]:
    solver = solver.partition(" · ")[0]
    key = _series_key(solver).removesuffix("-instruct-q4_k_m.gguf")
    key = {"claude sonnet 5.5": "claude-sonnet-5-5"}.get(key, key)
    if key in _SERIES_STYLE:
        _, color, dash, _ = _SERIES_STYLE[key]
        return dict(color=color, dash=dash, width=1.8 if key in _BASELINES else 2.4)
    label_key = next(
        (key for key, (label, _, _, _) in _SERIES_STYLE.items() if label == solver), None
    )
    if label_key is not None:
        _, color, dash, _ = _SERIES_STYLE[label_key]
        return dict(color=color, dash=dash, width=2.4)
    return get_solver_line_style(solver)


def _legend_rank(solver: str) -> int:
    solver = solver.partition(" · ")[0]
    key = _series_key(solver).removesuffix("-instruct-q4_k_m.gguf")
    key = {"claude sonnet 5.5": "claude-sonnet-5-5"}.get(key, key)
    return _LEGEND_RANK.get(key, 55)


def _marker(solver: str) -> str:
    key = _series_key(solver).removesuffix("-instruct-q4_k_m.gguf")
    key = {"claude sonnet 5.5": "claude-sonnet-5-5"}.get(key, key)
    if key in _SERIES_STYLE:
        return _SERIES_STYLE[key][3]
    label_key = next(
        (key for key, (label, _, _, _) in _SERIES_STYLE.items() if label == solver), None
    )
    return _SERIES_STYLE[label_key][3] if label_key else "circle"


def _noise_legend_text(
    noise_levels: Sequence[str],
    noise_labels: Mapping[str, str],
    colors: Mapping[str, str],
    role_samples: Mapping[str, str],
) -> str:
    """Build one inline legend row for noise colors and solver line styles."""
    parts = [
        f'<span style="color:{colors[level]}">━━━━</span>&nbsp;{noise_labels[level]}'
        for level in noise_levels
    ]
    dash_samples = {
        "solid": "━━━━",
        "dash": "╌╌╌╌",
        "dot": "······",
        "dashdot": "—·—·",
        "longdash": "╌╌╌╌╌╌",
        "longdashdot": "—·—·—",
    }
    parts.extend(
        f'<span style="color:#424242">{dash_samples.get(dash, "━━━━")}</span>&nbsp;{role}'
        for role, dash in role_samples.items()
    )
    return "&nbsp;&nbsp;&nbsp;".join(parts)


def _figure(
    titles: Sequence[str],
    *,
    columns: int,
    budget: int,
    convergence: bool,
    legend_rows: int = 1,
    legend_font_size: int | None = None,
    minimum_width: int = 620,
    show_legend: bool = True,
    center_last: bool = False,
    panel_width: int | None = None,
    panel_height: int | None = None,
    style: PublicationStyle = _STYLE,
) -> tuple[go.Figure, int]:
    if not titles or columns < 1 or budget < 2:
        raise ValueError("A publication figure requires panels, columns, and a budget above one")
    columns = min(columns, len(titles))
    centered_layout = (
        center_last and columns == 2 and len(titles) > columns and len(titles) % columns == 1
    )
    rows = ceil(len(titles) / columns)
    grid_columns = columns * 2 if centered_layout else columns
    if centered_layout:
        specs = []
        for row in range(rows):
            if row == rows - 1:
                specs.append([None, {"colspan": 2}, None, None])
            else:
                specs.append([{"colspan": 2}, None, {"colspan": 2}, None])
    else:
        specs = [
            [{} if row * columns + col < len(titles) else None for col in range(columns)]
            for row in range(rows)
        ]
    figure = make_subplots(
        rows=rows,
        cols=grid_columns,
        specs=specs,
        subplot_titles=_panel_labels(titles),
        vertical_spacing=style.row_title_space / rows if rows > 1 else 0,
        horizontal_spacing=style.horizontal_spacing,
    )
    top = style.top_margin if any(titles) else style.untitled_top_margin
    extra_legend_height = 23 * (legend_rows - 1)
    bottom = style.bottom_margin + extra_legend_height
    height = (panel_height or style.panel_height) * rows + 105 + extra_legend_height
    plot_height = height - top - bottom
    figure.update_layout(
        template="plotly_white",
        font=dict(family=FONT_FAMILY, size=style.font_size, color=style.text_color),
        width=max(minimum_width, (panel_width or style.panel_width) * columns),
        height=height,
        showlegend=show_legend,
        legend=dict(
            orientation="h",
            x=0.5,
            xanchor="center",
            y=-style.legend_offset / plot_height,
            yanchor="top",
            font=dict(size=legend_font_size or style.font_size),
            bgcolor="rgba(255,255,255,0)",
            borderwidth=0,
        ),
        margin=dict(
            l=style.left_margin,
            r=style.right_margin,
            t=top,
            b=bottom,
        ),
        paper_bgcolor="white",
        plot_bgcolor="white",
    )
    decades = range(floor(log10(budget)) + 1)
    figure.update_xaxes(
        type="log",
        range=[0, np.log10(budget)],
        tickmode="array",
        tickvals=[10**power for power in decades],
        ticktext=["1" if power == 0 else f"10<sup>{power}</sup>" for power in decades],
        **style.axis,
    )
    y_axes = (
        {"type": "log", "exponentformat": "power", "showexponent": "all"}
        if convergence
        else {"range": [0, 1], "dtick": 0.25, "tickformat": ".0%"}
    )
    figure.update_yaxes(**style.axis, **y_axes)
    figure.add_annotation(
        text="Objective evaluations",
        xref="paper",
        yref="paper",
        x=0.5,
        y=0,
        yshift=-style.x_label_offset,
        yanchor="top",
        showarrow=False,
    )
    figure.add_annotation(
        text="Best-so-far clean optimality gap" if convergence else "Fraction of targets attained",
        xref="paper",
        yref="paper",
        x=0,
        y=0.5,
        xshift=-style.y_label_offset,
        textangle=-90,
        showarrow=False,
    )
    return figure, columns


def _gap_for_display(values: np.ndarray) -> np.ndarray:
    return np.where(np.isfinite(values), np.maximum(values, 1e-12), np.nan)


def _series(
    solver: str,
    grid: np.ndarray,
    values: np.ndarray,
    line: dict[str, str | float],
    showlegend: bool,
) -> go.Scatter:
    return go.Scatter(
        x=grid,
        y=values,
        name=_display_name(solver),
        legendgroup=solver,
        legendrank=_legend_rank(solver),
        showlegend=showlegend,
        mode="lines",
        line=line,
        connectgaps=False,
    )


def _add_convergence(
    figure: go.Figure,
    position: dict[str, int],
    solver: str,
    grid: np.ndarray,
    median: np.ndarray,
    low: np.ndarray,
    high: np.ndarray,
    line: dict[str, str | float],
    showlegend: bool,
    style: PublicationStyle = _STYLE,
) -> None:
    _add_convergence_band(figure, position, solver, grid, low, high, line, style)
    figure.add_trace(_series(solver, grid, _gap_for_display(median), line, showlegend), **position)


def _add_convergence_band(
    figure: go.Figure,
    position: dict[str, int],
    solver: str,
    grid: np.ndarray,
    low: np.ndarray,
    high: np.ndarray,
    line: dict[str, str | float],
    style: PublicationStyle = _STYLE,
) -> None:
    # Draw a band only where both bounds are finite. The primary median remains independent.
    finite = np.isfinite(low) & np.isfinite(high)
    fill_color = get_rgba_fill(str(line["color"]), style.band_opacity)
    for values, fill in ((high, None), (low, "tonexty")):
        figure.add_trace(
            go.Scatter(
                x=grid,
                y=_gap_for_display(np.where(finite, values, np.nan)),
                mode="lines",
                line=dict(width=0),
                fill=fill,
                fillcolor=fill_color,
                legendgroup=solver,
                showlegend=False,
                hoverinfo="skip",
                connectgaps=False,
            ),
            **position,
        )


class FigureRenderer:
    """Build publication figures from validated panels and prepared numerical inputs."""

    def __init__(self, style: PublicationStyle = _STYLE) -> None:
        self.style = style

    def build_profiles(
        self,
        panels: Sequence[PublicationPanel],
        prepared: PreparedPublication,
        *,
        budget: int = DEFAULT_BUDGET,
        columns: int = 2,
        targets: Mapping[int, Sequence[float]] | None = None,
        center_last: bool = False,
        panel_width: int | None = None,
        panel_height: int | None = None,
    ) -> tuple[go.Figure, go.Figure, dict[int, list[float]]]:
        """Build convergence and ECDF figures from the same selected observations."""
        titles = [panel.title for panel in panels]
        convergence, columns = _figure(
            titles,
            columns=columns,
            budget=budget,
            convergence=True,
            center_last=center_last,
            panel_width=panel_width,
            panel_height=panel_height,
            style=self.style,
        )
        ecdf, _ = _figure(
            titles,
            columns=columns,
            budget=budget,
            convergence=False,
            center_last=center_last,
            panel_width=panel_width,
            panel_height=panel_height,
            style=self.style,
        )
        target_arrays = prepared.targets
        grid = prepared.grid
        seen = set()
        first_axis = {}
        positions = []
        for index, panel in enumerate(panels):
            if center_last and len(panels) > columns and len(panels) % columns == 1:
                is_final_panel = index == len(panels) - 1
                row = ceil(len(panels) / columns) - 1 if is_final_panel else index // columns
                col = 1 if is_final_panel else (index % columns) * 2
            else:
                row, col = divmod(index, columns)
            position = dict(row=row + 1, col=col + 1)
            axis = first_axis.setdefault(panel.problem_id, "y" if index == 0 else f"y{index + 1}")
            current_axis = "y" if index == 0 else f"y{index + 1}"
            if axis != current_axis:
                convergence.update_yaxes(matches=axis, **position)
            positions.append(position)
            for solver, runs in panel.curves.items():
                stats = prepared.statistics_for(panel, solver)
                showlegend = solver not in seen
                _add_convergence_band(
                    convergence,
                    position,
                    solver,
                    grid,
                    stats.lower,
                    stats.upper,
                    _style(solver),
                    self.style,
                )
                ecdf.add_trace(
                    _series(solver, grid, stats.ecdf, _style(solver), showlegend), **position
                )
                seen.add(solver)
        seen.clear()
        for panel, position in zip(panels, positions, strict=True):
            for solver in panel.curves:
                stats = prepared.statistics_for(panel, solver)
                convergence.add_trace(
                    _series(
                        solver,
                        grid,
                        _gap_for_display(stats.median),
                        _style(solver),
                        solver not in seen,
                    ),
                    **position,
                )
                seen.add(solver)
        return convergence, ecdf, target_arrays

    def build_aggregate_ecdf(
        self,
        panels: Sequence[PublicationPanel],
        prepared: PreparedPublication,
        aggregates: Mapping[str, Mapping[str, np.ndarray]],
        *,
        budget: int = DEFAULT_BUDGET,
        families: Mapping[str, Sequence[int]] | None = None,
    ) -> tuple[go.Figure, dict[int, list[float]]]:
        """Render prepared equal-function aggregates."""
        if not panels:
            raise ValueError("An aggregate ECDF requires at least one function")
        target_arrays = prepared.targets
        groups = families or {"All selected functions": tuple(panel.problem_id for panel in panels)}
        titles = (
            [f"{_SHORT_FAMILIES.get(name, name)} ({len(ids)})" for name, ids in groups.items()]
            if len(groups) > 1
            else [f"Complete BBOB suite ({len(panels)} functions)"]
        )
        figure, columns = _figure(
            titles, columns=2, budget=budget, convergence=False, style=self.style
        )
        grid = prepared.grid
        for index, name in enumerate(groups):
            row, col = divmod(index, columns)
            for solver, values in aggregates[name].items():
                figure.add_trace(
                    _series(solver, grid, values, _style(solver), index == 0),
                    row=row + 1,
                    col=col + 1,
                )
        return figure, target_arrays

    def build_compact_ecdf(
        self,
        panels: Mapping[str, Sequence[PublicationPanel]],
        prepared: PreparedPublication,
        aggregates: Mapping[str, Mapping[str, np.ndarray]],
        *,
        budget: int = DEFAULT_BUDGET,
    ) -> tuple[go.Figure, dict[int, list[float]]]:
        """Draw matched function averages with one set of shared targets and a shared legend."""
        if not panels or any(not group for group in panels.values()):
            raise ValueError("Each compact ECDF panel requires benchmark functions")
        target_arrays = prepared.targets
        grid = prepared.grid
        by_panel = dict(aggregates)

        labels = dict.fromkeys(solver for panel in by_panel.values() for solver in panel)
        conditions = dict.fromkeys(
            solver.split(" · ", 1)[1] for solver in labels if " · " in solver
        )
        palette = ("#0072B2", "#B85C00", "#117733", "#AA4499", "#6A5ACD", "#8C564B")
        colors = {
            condition: palette[index % len(palette)] for index, condition in enumerate(conditions)
        }
        noise_levels = sorted(
            (condition for condition in conditions if condition.startswith("σ = ")),
            key=lambda condition: float(condition.removeprefix("σ = ")),
        )
        noise_legend = len(noise_levels) == len(conditions) and bool(noise_levels)
        noise_labels = {
            condition: "σ=" + condition.removeprefix("σ = ") for condition in noise_levels
        }
        if noise_legend:
            noise_palette = (0, 0.05, 0.1, 0.2, 1, 2, 10)
            level_colors = dict(zip(noise_palette, (*palette, "#CC6677"), strict=True))
            for condition in noise_levels:
                level = float(condition.removeprefix("σ = "))
                colors[condition] = level_colors.get(level, colors[condition])
        styles = {}
        for solver in labels:
            role, separator, condition = solver.partition(" · ")
            key = _series_key(role)
            if separator and key in {*_BASELINES, "champion"}:
                dash = _SERIES_STYLE[key][2] if key in _BASELINES else "solid"
                styles[solver] = dict(
                    color=colors[condition], dash=dash, width=1.4 if key in _BASELINES else 2.6
                )
            else:
                styles[solver] = _style(solver)
        width = max(1340 if noise_legend else 620, self.style.panel_width * min(2, len(panels)))
        role_samples = {
            solver.partition(" · ")[0]: styles[solver]["dash"]
            for solver in labels
            if " · " in solver
        }
        legend_labels = (
            (*noise_labels.values(), *role_samples)
            if noise_legend
            else tuple(map(_display_name, labels))
        )
        legend_rows = (
            1
            if noise_legend
            else max(1, ceil(sum(40 + len(label) * 8 for label in legend_labels) / (width - 120)))
        )
        figure, columns = _figure(
            tuple(by_panel),
            columns=2,
            budget=budget,
            convergence=False,
            legend_rows=legend_rows,
            legend_font_size=12 if noise_legend else None,
            minimum_width=1340 if noise_legend else 620,
            show_legend=not noise_legend,
            style=self.style,
        )
        seen = set()
        for index, curves in enumerate(by_panel.values()):
            row, col = divmod(index, columns)
            for solver, values in curves.items():
                figure.add_trace(
                    _series(
                        solver,
                        grid,
                        values,
                        styles[solver],
                        not noise_legend and solver not in seen,
                    ),
                    row=row + 1,
                    col=col + 1,
                )
                seen.add(solver)
        if noise_legend:
            plot_height = figure.layout.height - figure.layout.margin.t - figure.layout.margin.b
            figure.add_annotation(
                text=_noise_legend_text(noise_levels, noise_labels, colors, role_samples),
                xref="paper",
                yref="paper",
                x=0.5,
                y=-self.style.legend_offset / plot_height,
                xanchor="center",
                yanchor="top",
                showarrow=False,
                font=dict(family=FONT_FAMILY, size=12, color=self.style.text_color),
                bgcolor="rgba(255,255,255,0)",
                borderwidth=0,
                borderpad=6,
            )
        return figure, target_arrays

    def build_condition_sweep(
        self,
        panels: Mapping[str, Mapping[str, np.ndarray]],
        *,
        x_prefix: str,
        x_title: str,
        categories: Sequence[float],
        columns: int = 2,
    ) -> go.Figure:
        """Plot final equal-function ECDF attainment across dimensions or noise levels.

        Input series labels end with `` · {x_prefix}={value}``; the suffix identifies
        the x position while the preceding label selects the stable model/reference style.
        """
        if not panels or not categories:
            raise ValueError("A condition sweep requires panels and x-axis categories")
        titles = tuple(panels)
        columns = min(columns, len(titles))
        rows = ceil(len(titles) / columns)
        specs = [
            [{} if row * columns + col < len(titles) else None for col in range(columns)]
            for row in range(rows)
        ]
        figure = make_subplots(
            rows=rows,
            cols=columns,
            specs=specs,
            subplot_titles=_panel_labels(titles),
            horizontal_spacing=self.style.horizontal_spacing,
            vertical_spacing=self.style.row_title_space / rows if rows > 1 else 0,
        )
        seen = set()
        category_labels = [f"{value:g}" for value in categories]
        category_order = {label: index for index, label in enumerate(category_labels)}
        for panel_index, series in enumerate(panels.values()):
            row, col = divmod(panel_index, columns)
            by_solver: dict[str, list[tuple[str, float]]] = defaultdict(list)
            for label, curve in series.items():
                solver, separator, condition = label.rpartition(" · ")
                if not separator or not condition.startswith(f"{x_prefix}="):
                    raise ValueError(f"Sweep series lacks an {x_prefix} condition: {label}")
                value = condition.removeprefix(f"{x_prefix}=")
                if value not in category_order:
                    raise ValueError(f"Unexpected sweep category {value!r} in {label}")
                by_solver[solver].append((value, float(curve[-1])))
            for solver, points in sorted(by_solver.items(), key=lambda item: _legend_rank(item[0])):
                observed = dict(points)
                name = _display_name(solver)
                figure.add_trace(
                    go.Scatter(
                        x=category_labels,
                        y=[observed.get(category) for category in category_labels],
                        mode="lines+markers",
                        name=name,
                        legendgroup=solver,
                        legendrank=_legend_rank(solver),
                        showlegend=solver not in seen,
                        line=_style(solver),
                        marker=dict(size=9, symbol=_marker(solver)),
                        connectgaps=False,
                    ),
                    row=row + 1,
                    col=col + 1,
                )
                seen.add(solver)
        height = max(self.style.panel_height * rows + 150, 490)
        figure.update_layout(
            template="plotly_white",
            font=dict(family=FONT_FAMILY, size=self.style.font_size, color=self.style.text_color),
            width=max(980, self.style.panel_width * columns),
            height=height,
            barmode="group",
            legend=dict(
                orientation="h",
                x=0.5,
                xanchor="center",
                y=-0.20,
                yanchor="top",
                bgcolor="rgba(0,0,0,0)",
                borderwidth=0,
            ),
            margin=dict(l=88, r=28, t=self.style.top_margin, b=115),
            paper_bgcolor="white",
            plot_bgcolor="white",
        )
        figure.update_xaxes(
            type="category",
            categoryorder="array",
            categoryarray=category_labels,
            title_text=x_title,
            **self.style.axis,
        )
        figure.update_yaxes(
            range=[0, 1],
            dtick=0.25,
            tickformat=".0%",
            title_text="Final target attainment",
            **self.style.axis,
        )
        return figure

    def build_family_bars(
        self,
        families: Mapping[str, Mapping[str, np.ndarray]],
    ) -> go.Figure:
        """Show final equal-function ECDF attainment by BBOB function family."""
        if not families:
            raise ValueError("A function-family comparison requires at least one family")
        solvers = tuple(dict.fromkeys(solver for curves in families.values() for solver in curves))
        solvers = tuple(sorted(solvers, key=_legend_rank))
        figure = go.Figure()
        for solver in reversed(solvers):
            available = [family for family, curves in families.items() if solver in curves]
            figure.add_trace(
                go.Bar(
                    y=[_SHORT_FAMILIES.get(family, family) for family in available],
                    x=[float(families[family][solver][-1]) for family in available],
                    name=_display_name(solver),
                    legendgroup=solver,
                    legendrank=_legend_rank(solver),
                    marker_color=_style(solver)["color"],
                    marker_pattern_shape={"cmaes": "/", "de": "\\", "pso": "x"}.get(
                        _series_key(solver), ""
                    ),
                    orientation="h",
                )
            )
        figure.update_layout(
            template="plotly_white",
            font=dict(family=FONT_FAMILY, size=self.style.font_size, color=self.style.text_color),
            width=1000,
            height=max(440, 82 * len(families) + 145),
            barmode="group",
            bargap=0.24,
            legend=dict(
                orientation="h",
                x=0.5,
                xanchor="center",
                y=-0.18,
                yanchor="top",
                bgcolor="rgba(0,0,0,0)",
                borderwidth=0,
            ),
            margin=dict(l=245, r=45, t=28, b=95),
            paper_bgcolor="white",
            plot_bgcolor="white",
        )
        figure.update_xaxes(
            range=[0, 1],
            dtick=0.25,
            tickformat=".0%",
            title_text="Final target attainment",
            **self.style.axis,
        )
        figure.update_yaxes(
            categoryorder="array",
            categoryarray=[
                _SHORT_FAMILIES.get(family, family) for family in reversed(tuple(families))
            ],
            **self.style.axis,
        )
        return figure
