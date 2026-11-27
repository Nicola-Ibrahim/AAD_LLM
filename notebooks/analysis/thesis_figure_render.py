"""Prepare comparable publication curves from validated benchmark traces."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import ceil

import numpy as np
import plotly.graph_objects as go
from notebooks.analysis.plotting.style import (
    FONT_FAMILY,
    STRATEGY_COLORS,
    get_rgba_fill,
    get_solver_line_style,
)
from plotly.subplots import make_subplots

from benchmark.domain.services.ecdf import EcdfConvergenceEngine
from benchmark.domain.vos import BenchmarkCondition, BenchmarkDataset, RunTrace
from shared.domain.bbob import BBOBFunction

TARGET_RULE = (
    "For each function, pool traces from all selected solvers and panels of the comparison. "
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

_STYLES = {
    "qwen2.5-coder-14b": "#CC79A7",
    "qwen2.5-coder-32b": "#009E73",
    "qwen3-coder-next": "#0072B2",
    "gpt-6 luna": "#E69F00",
    "openai.gpt-6-luna": "#E69F00",
}
_BASELINES = {"cma-es", "de", "pso"}


@dataclass(frozen=True, slots=True)
class PublicationPanel:
    """One function and benchmark condition, with validated trials by display label."""

    problem_id: int
    label: str
    curves: Mapping[str, Sequence[RunTrace]]
    noise_std: float = 0.0

    @property
    def title(self) -> str:
        name = BBOBFunction.get_name(self.problem_id)
        return f"{name} · {self.label}" if self.label else name


def _resolve_targets(
    panels: Sequence[PublicationPanel], supplied: Mapping[int, Sequence[float]] | None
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
            for panel in group:
                for solver, runs in panel.curves.items():
                    for run in runs:
                        dataset.add_run(key, solver, run)
            array = engine.compute_adaptive_targets(dataset, target_noise)
        if array.ndim != 1 or not array.size or not np.all(np.isfinite(array) & (array > 0)):
            raise ValueError(f"f{problem} needs a finite, positive ECDF target array")
        targets[problem] = array.tolist()
    return targets


def _style(solver: str) -> dict[str, str | float]:
    label = solver.casefold()
    line = get_solver_line_style(solver)
    if label in _BASELINES:
        return line | {"dash": "dot", "width": 1.8}
    strategy = next((part for part in STRATEGY_COLORS if label == part), None)
    color = (
        STRATEGY_COLORS.get(strategy)
        if strategy
        else next((color for key, color in _STYLES.items() if key in label), None)
    )
    if label in {"explicit", "implicit"}:
        color = STRATEGY_COLORS["baseline"]
    return line | {
        "color": color or line["color"],
        "dash": "dash" if "implicit" in label else "solid",
        "width": 2.3,
    }


def _figure(
    titles: Sequence[str], *, columns: int, budget: int, convergence: bool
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
        subplot_titles=list(titles),
        vertical_spacing=0.32 / rows if rows > 1 else 0,
        horizontal_spacing=0.10,
    )
    figure.update_layout(
        template="plotly_white",
        font=dict(family=FONT_FAMILY, size=13, color="#17212c"),
        width=max(760, 380 * columns),
        height=310 * rows + 150,
        showlegend=True,
        legend=dict(
            orientation="h",
            x=0.5,
            xanchor="center",
            y=-0.20 / rows,
            yanchor="top",
            tracegroupgap=8,
        ),
        margin=dict(l=76, r=28, t=54, b=166),
        paper_bgcolor="white",
        plot_bgcolor="white",
    )
    figure.update_annotations(font_size=14)
    figure.update_xaxes(
        type="log",
        range=[0, np.log10(budget)],
        title_text="Objective evaluations",
        showline=True,
        linecolor="#526071",
        gridcolor="#e5e8ed",
    )
    y_axes = (
        {
            "type": "log",
            "title_text": "Best clean gap",
        }
        if convergence
        else {
            "range": [0, 1],
            "dtick": 0.25,
            "title_text": "Fraction of targets attained",
        }
    )
    figure.update_yaxes(showline=True, linecolor="#526071", gridcolor="#e5e8ed", **y_axes)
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
        name=solver,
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
    fill_color = get_rgba_fill(str(line["color"]), 0.12)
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
    engine = EcdfConvergenceEngine()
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
            with np.errstate(invalid="ignore"):
                median, low, high, attainment = engine.compute_trajectory_and_ecdf(
                    list(runs), grid, np.asarray(target_arrays[panel.problem_id])
                )
            showlegend = solver not in seen
            _add_convergence(
                convergence, position, solver, grid, median, low, high, line, showlegend
            )
            ecdf.add_trace(_series(solver, grid, attainment, line, showlegend), **position)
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
    titles = [f"{name} ({len(ids)} functions)" for name, ids in groups.items()]
    figure, columns = _figure(titles, columns=2, budget=budget, convergence=False)
    engine = EcdfConvergenceEngine()
    grid = np.geomspace(1, budget, 300)
    curves = {
        (panel.problem_id, solver): engine.compute_ecdf(
            list(runs), grid, np.asarray(target_arrays[panel.problem_id])
        )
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
    figure.update_yaxes(title_text="Mean target attainment")
    return figure, target_arrays
