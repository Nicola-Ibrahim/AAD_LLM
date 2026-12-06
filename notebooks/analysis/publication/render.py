"""Prepare comparable publication curves from validated benchmark traces."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from math import ceil, floor, log10

import numpy as np
import plotly.graph_objects as go
from notebooks.analysis.benchmark.plotting.style import (
    FONT_FAMILY,
    get_rgba_fill,
    get_solver_line_style,
)
from notebooks.analysis.publication.curves import prepare_curve_statistics
from notebooks.analysis.publication.labels import model_display_name
from plotly.subplots import make_subplots

from benchmark.domain.services.ecdf import EcdfConvergenceEngine
from benchmark.domain.vos import BenchmarkCondition, BenchmarkDataset, RunTrace
from shared.domain.bbob import BBOBFunction

TARGET_RULE = (
    "For each function, pool traces from all selected solvers and panels of the comparison. "
    "Count each source trial identity only once in the target pool. "
    "Use the existing 51-target adaptive rule on this pool. Use the noisy rule whenever any "
    "selected panel has positive noise, including mixed clean/noisy comparisons. For the "
    "lower bound, use the minimum per-trial positive gap floored at 1e-8 (clean) or the fifth "
    "percentile of per-trial minima floored at 1e-3 (noisy). The upper bound is the median "
    "of first positive gaps constrained to [1e2, 1e4]. Use logarithmic spacing and the "
    "engine's existing default bounds when there are no eligible positive gaps or the "
    "computed bounds are degenerate. Share the resulting exact array across all curves "
    "for that function."
)
CONVERGENCE_RULE = (
    "At each point on a 300-point logarithmic evaluation grid, report median and "
    "interquartile range of the best recorded clean gap so far. Carry recorded incumbents "
    "forward as in the existing analysis. Missing incumbents before the first measurement "
    "do not create observations. Nonfinite summaries are omitted from the log plot; "
    "finite gaps below 1e-12, including zero, use 1e-12 only for display."
)


@dataclass(frozen=True, slots=True)
class PublicationStyle:
    """Shared typography, geometry and line treatments for publication plots."""

    panel_width: int = 440
    panel_height: int = 300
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
    bottom_margin: int = 145
    legend_offset: int = 82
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
    "cma-es": ("CMA-ES", "#444444", "dash"),
    "de": ("DE", "#777777", "dot"),
    "pso": ("PSO", "#222222", "dashdot"),
    "qwen2.5-coder-14b": ("Qwen 14B", "#AA4499", "longdashdot"),
    "qwen2.5-coder-32b": ("Qwen 32B", "#117733", "longdash"),
    "qwen3-coder-next": ("Qwen3", "#0072B2", "solid"),
    "gpt-6 luna": ("Luna", "#B85C00", "longdashdot"),
    "gpt-6-luna": ("Luna", "#B85C00", "longdashdot"),
    "claude-sonnet-5-5": ("Claude Sonnet 5.5", "#CC6677", "dashdot"),
    "baseline": ("Baseline", "#0072B2", "solid"),
    "thinking": ("Thinking", "#AA4499", "dash"),
    "vectorization": ("Vectorization", "#117733", "longdash"),
    "guided": ("Guided", "#B85C00", "longdashdot"),
    "explicit": ("Explicit", "#0072B2", "solid"),
    "implicit": ("Implicit", "#B85C00", "longdash"),
}
_BASELINES = {"cma-es", "de", "pso"}
_SHORT_FAMILIES = {
    "Separable functions": "Separable",
    "Low or moderately conditioned functions": "Low / moderate conditioning",
    "Highly ill-conditioned functions": "High ill-conditioning",
    "Multimodal functions with adequate global structure": "Multimodal · adequate structure",
    "Multimodal functions with weak global structure": "Multimodal · weak structure",
}


@dataclass(frozen=True, slots=True)
class PublicationPanel:
    """One function and benchmark condition, with validated trials by display label."""

    problem_id: int
    label: str
    curves: Mapping[str, Sequence[RunTrace]]
    noise_std: float = 0.0
    trial_sources: Mapping[str, tuple[str, Sequence[tuple[int, int]]]] = field(default_factory=dict)

    @property
    def title(self) -> str:
        name = BBOBFunction.get_name(self.problem_id)
        landscape = BBOBFunction.get_class(self.problem_id)
        detail = f"{landscape} · {self.label}" if self.label else landscape
        return f"{name}<br><sup>{detail}</sup>"


def _resolve_targets(
    panels: Sequence[PublicationPanel],
    supplied: Mapping[int, Sequence[float]] | None,
    *,
    distinct_series: bool = False,
) -> dict[int, list[float]]:
    by_function = defaultdict(list)
    for panel in panels:
        if not panel.curves or any(not runs for runs in panel.curves.values()):
            raise ValueError(f"{panel.title} has a solver without trials")
        by_function[panel.problem_id].append(panel)
    engine = EcdfConvergenceEngine()
    targets = {}
    for problem, group in by_function.items():
        if supplied is not None:
            array = np.asarray(supplied[problem], dtype=float)
        else:
            # Pool for the target calculation only. The artificial dimension is not a
            # scientific claim, and traces retain their own panel membership for plotting.
            target_noise = max(panel.noise_std for panel in group)
            key = BenchmarkCondition(dim=1, noise_std=target_noise, problem_id=problem)
            dataset = BenchmarkDataset()
            seen = set()
            for panel in group:
                for solver, runs in panel.curves.items():
                    source = panel.trial_sources.get(solver)
                    if source is not None and len(source[1]) != len(runs):
                        raise ValueError(f"{panel.title}: trial identities do not match {solver}")
                    for index, run in enumerate(runs):
                        identity = (
                            (source[0], source[1][index])
                            if source is not None
                            else (id(runs), index)
                        )
                        if (source is not None or distinct_series) and identity in seen:
                            continue
                        seen.add(identity)
                        dataset.add_run(key, solver, run)
            array = engine.compute_adaptive_targets(dataset, target_noise)
        if array.ndim != 1 or not array.size or not np.all(np.isfinite(array) & (array > 0)):
            raise ValueError(f"f{problem} needs a finite, positive ECDF target array")
        targets[problem] = array.tolist()
    return targets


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
    key = _series_key(solver).removesuffix("-instruct-q4_k_m.gguf")
    if key in _SERIES_STYLE:
        _, color, dash = _SERIES_STYLE[key]
        return dict(color=color, dash=dash, width=1.8 if key in _BASELINES else 2.4)
    label_key = next((key for key, (label, _, _) in _SERIES_STYLE.items() if label == solver), None)
    if label_key is not None:
        _, color, dash = _SERIES_STYLE[label_key]
        return dict(color=color, dash=dash, width=2.4)
    return get_solver_line_style(solver)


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
) -> tuple[go.Figure, int]:
    if not titles or columns < 1 or budget < 2:
        raise ValueError("A publication figure requires panels, columns, and a budget above one")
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
        vertical_spacing=_STYLE.row_title_space / rows if rows > 1 else 0,
        horizontal_spacing=_STYLE.horizontal_spacing,
    )
    if len(titles) == 5 and columns == 2:
        left, right = figure.layout.xaxis5.domain
        shift = 0.5 - (left + right) / 2
        figure.layout.xaxis5.domain = (left + shift, right + shift)

    top = _STYLE.untitled_top_margin
    extra_legend_height = 23 * (legend_rows - 1)
    bottom = _STYLE.bottom_margin + extra_legend_height
    height = _STYLE.panel_height * rows + 105 + extra_legend_height
    plot_height = height - top - bottom
    figure.update_layout(
        template="plotly_white",
        font=dict(family=FONT_FAMILY, size=_STYLE.font_size, color=_STYLE.text_color),
        width=max(minimum_width, _STYLE.panel_width * columns),
        height=height,
        showlegend=show_legend,
        legend=dict(
            orientation="h",
            x=0.5,
            xanchor="center",
            y=-_STYLE.legend_offset / plot_height,
            yanchor="top",
            font=dict(size=legend_font_size or _STYLE.font_size),
            bgcolor="rgba(255,255,255,0.95)",
            bordercolor="#E2E8F0",
            borderwidth=1,
        ),
        margin=dict(
            l=_STYLE.left_margin,
            r=_STYLE.right_margin,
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
        **_STYLE.axis,
    )
    y_axes = (
        {"type": "log", "exponentformat": "power", "showexponent": "all"}
        if convergence
        else {"range": [0, 1], "dtick": 0.25, "tickformat": ".0%"}
    )
    figure.update_yaxes(**_STYLE.axis, **y_axes)
    figure.add_annotation(
        text="Objective evaluations",
        xref="paper",
        yref="paper",
        x=0.5,
        y=0,
        yshift=-_STYLE.x_label_offset,
        yanchor="top",
        showarrow=False,
    )
    figure.add_annotation(
        text="Best clean gap" if convergence else "Fraction of targets attained",
        xref="paper",
        yref="paper",
        x=0,
        y=0.5,
        xshift=-_STYLE.y_label_offset,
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
) -> None:
    # Draw a band only where both bounds are finite. The primary median remains independent.
    finite = np.isfinite(low) & np.isfinite(high)
    fill_color = get_rgba_fill(str(line["color"]), _STYLE.band_opacity)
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
    figure.add_trace(_series(solver, grid, _gap_for_display(median), line, showlegend), **position)


def build_profiles(
    panels: Sequence[PublicationPanel],
    *,
    budget: int = 100_000,
    columns: int = 2,
    targets: Mapping[int, Sequence[float]] | None = None,
) -> tuple[go.Figure, go.Figure, dict[int, list[float]]]:
    """Build convergence and ECDF figures from the same selected observations."""
    titles = [panel.title for panel in panels]
    convergence, columns = _figure(titles, columns=columns, budget=budget, convergence=True)
    ecdf, _ = _figure(titles, columns=columns, budget=budget, convergence=False)
    target_arrays = _resolve_targets(panels, targets)
    grid = np.geomspace(1, budget, 300)
    seen = set()
    first_axis = {}
    for index, panel in enumerate(panels):
        row, col = divmod(index, columns)
        position = dict(row=row + 1, col=col + 1)
        axis = first_axis.setdefault(panel.problem_id, "y" if index == 0 else f"y{index + 1}")
        if axis != ("y" if index == 0 else f"y{index + 1}"):
            convergence.update_yaxes(matches=axis, **position)
        for solver, runs in panel.curves.items():
            line = _style(solver)
            stats = prepare_curve_statistics(
                runs, grid, np.asarray(target_arrays[panel.problem_id])
            )
            showlegend = solver not in seen
            _add_convergence(
                convergence,
                position,
                solver,
                grid,
                stats.median,
                stats.lower,
                stats.upper,
                line,
                showlegend,
            )
            ecdf.add_trace(_series(solver, grid, stats.ecdf, line, showlegend), **position)
            seen.add(solver)
    return convergence, ecdf, target_arrays


def build_aggregate_ecdf(
    panels: Sequence[PublicationPanel],
    *,
    budget: int = 100_000,
    targets: Mapping[int, Sequence[float]] | None = None,
    families: Mapping[str, Sequence[int]] | None = None,
) -> tuple[go.Figure, dict[int, list[float]]]:
    """Average function-wise attainment with equal weight and matched solver coverage."""
    if not panels:
        raise ValueError("An aggregate ECDF requires at least one function")
    by_function = {panel.problem_id: panel for panel in panels}
    if len(by_function) != len(panels):
        raise ValueError("An aggregate ECDF requires precisely one panel per function")
    solvers = list(panels[0].curves)
    if any(set(panel.curves) != set(solvers) for panel in panels):
        raise ValueError("An aggregate ECDF requires matching function coverage for all solvers")
    groups = families if families is not None else {"All selected functions": tuple(by_function)}
    if not groups or any(not ids or len(ids) != len(set(ids)) for ids in groups.values()):
        raise ValueError("ECDF groups need unique, nonempty function selections")
    if any(problem not in by_function for ids in groups.values() for problem in ids):
        raise ValueError("An ECDF group requests a function absent from the validated data")
    target_arrays = _resolve_targets(panels, targets)
    titles = (
        [f"{_SHORT_FAMILIES.get(name, name)} ({len(ids)})" for name, ids in groups.items()]
        if len(groups) > 1
        else [""]
    )
    figure, columns = _figure(titles, columns=2, budget=budget, convergence=False)
    grid = np.geomspace(1, budget, 300)
    curves = {
        (panel.problem_id, solver): prepare_curve_statistics(
            runs, grid, np.asarray(target_arrays[panel.problem_id])
        ).ecdf
        for panel in panels
        for solver, runs in panel.curves.items()
    }
    for index, ids in enumerate(groups.values()):
        row, col = divmod(index, columns)
        for solver in solvers:
            values = np.mean([curves[problem, solver] for problem in ids], axis=0)
            figure.add_trace(
                _series(solver, grid, values, _style(solver), index == 0), row=row + 1, col=col + 1
            )
    return figure, target_arrays


def build_compact_ecdf(
    panels: Mapping[str, Sequence[PublicationPanel]],
    *,
    budget: int = 100_000,
    targets: Mapping[int, Sequence[float]] | None = None,
) -> tuple[go.Figure, dict[int, list[float]]]:
    """Draw matched function averages with one set of shared targets and a shared legend."""
    if not panels or any(not group for group in panels.values()):
        raise ValueError("Each compact ECDF panel requires benchmark functions")
    target_arrays = _resolve_targets(
        [panel for group in panels.values() for panel in group], targets, distinct_series=True
    )
    grid = np.geomspace(1, budget, 300)
    by_panel: dict[str, dict[str, np.ndarray]] = {}
    computed: dict[tuple[int, int], np.ndarray] = {}
    for title, group in panels.items():
        by_function: dict[int, dict[str, np.ndarray]] = defaultdict(dict)
        for panel in group:
            function = panel.problem_id
            curves = by_function[function]
            for solver, runs in panel.curves.items():
                if solver in curves:
                    raise ValueError(f"{title}: duplicate {solver} curve for f{function}")
                key = (function, id(runs))
                if key not in computed:
                    computed[key] = prepare_curve_statistics(
                        runs, grid, np.asarray(target_arrays[function])
                    ).ecdf
                curves[solver] = computed[key]
        solvers = tuple(next(iter(by_function.values())))
        if any(set(curves) != set(solvers) for curves in by_function.values()):
            raise ValueError(f"{title}: aggregate curves require matching function coverage")
        by_panel[title] = {
            solver: np.mean([curves[solver] for curves in by_function.values()], axis=0)
            for solver in solvers
        }

    labels = dict.fromkeys(solver for panel in by_panel.values() for solver in panel)
    conditions = dict.fromkeys(solver.split(" · ", 1)[1] for solver in labels if " · " in solver)
    palette = ("#0072B2", "#B85C00", "#117733", "#AA4499", "#6A5ACD", "#8C564B")
    colors = {
        condition: palette[index % len(palette)] for index, condition in enumerate(conditions)
    }
    noise_levels = sorted(
        (condition for condition in conditions if condition.startswith("σ = ")),
        key=lambda condition: float(condition.removeprefix("σ = ")),
    )
    noise_legend = len(noise_levels) == len(conditions) and bool(noise_levels)
    noise_labels = {condition: "σ=" + condition.removeprefix("σ = ") for condition in noise_levels}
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
    width = max(1340 if noise_legend else 620, _STYLE.panel_width * min(2, len(panels)))
    role_samples = {
        solver.partition(" · ")[0]: styles[solver]["dash"] for solver in labels if " · " in solver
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
    )
    seen = set()
    for index, curves in enumerate(by_panel.values()):
        row, col = divmod(index, columns)
        for solver, values in curves.items():
            figure.add_trace(
                _series(
                    solver, grid, values, styles[solver], not noise_legend and solver not in seen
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
            y=-_STYLE.legend_offset / plot_height,
            xanchor="center",
            yanchor="top",
            showarrow=False,
            font=dict(family=FONT_FAMILY, size=12, color=_STYLE.text_color),
            bgcolor="rgba(255,255,255,0.95)",
            bordercolor="#E2E8F0",
            borderwidth=1,
            borderpad=6,
        )
    return figure, target_arrays
