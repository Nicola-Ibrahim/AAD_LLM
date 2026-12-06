"""Plot distinct model conditions from the audit and saved benchmark records."""

from collections.abc import Sequence
from itertools import chain

import pandas as pd
import plotly.graph_objects as go
from notebooks.analysis.benchmark.plotting.style import FONT_FAMILY

from shared.domain.bbob import BBOBFunction

_CONDITION = ["model", "dim", "noise_std", "problem_id", "mode", "strategy"]
_RETIRED_DIMENSIONS = {3, 5}
_STATES = (
    ("Outside audit plan", "#F4F4F5"),
    ("Outside plan · recorded trials", "#9E77C4"),
    ("Planned · no synthesis record", "#D5DBE3"),
    ("Planned · synthesis incomplete or no champion", "#D98970"),
    ("Planned · champion, benchmark missing", "#ECCC78"),
    ("Planned · benchmark incomplete or needs attention", "#F49B53"),
    ("Planned · partly benchmarked", "#72ACC6"),
    ("Planned · fully benchmarked", "#235C79"),
)
_FULLY_BENCHMARKED = len(_STATES) - 1
_COVERED_COLOR = _STATES[_FULLY_BENCHMARKED][1]
_UNCOVERED_COLOR = "#D6D9DE"


def _select(frame: pd.DataFrame, mode: str, strategy: str) -> pd.DataFrame:
    if mode != "All":
        frame = frame.loc[frame["mode"].eq(mode)]
    if strategy != "All":
        frame = frame.loc[frame["strategy"].eq(strategy)]
    return frame


def _status(group: pd.DataFrame, observed: int) -> int:
    if group.empty:
        return 1 if observed else 0
    completed = group["status"].eq("COMPLETED")
    if completed.all():
        return _FULLY_BENCHMARKED
    if completed.any():
        return 6
    statuses = group["status"]
    if (
        statuses.isin(["NEEDS_RERUN", "INVALID_ARTIFACT", "MISSING_CODE"]).any()
        or group["runs_found"].gt(0).any()
    ):
        return 5
    if group["has_champion"].any():
        return 4
    return 3 if group["has_synthesis_record"].any() else 2


def _view(
    planned: pd.DataFrame,
    observed: pd.DataFrame,
    rows: Sequence[tuple[int, float]],
    functions: Sequence[int],
) -> tuple[list[list[int]], list[list[list]]]:
    z, hover = [], []
    keys = ["dim", "noise_std", "problem_id"]
    planned_groups = dict(tuple(planned.groupby(keys)))
    observed_counts = observed.groupby(keys).size().to_dict()
    empty = planned.iloc[:0]
    for dimension, noise in rows:
        row_states, row_hover = [], []
        for problem in functions:
            key = (dimension, noise, problem)
            group = planned_groups.get(key, empty)
            extra = observed_counts.get(key, 0)
            state = _status(group, extra)
            row_states.append(state)
            row_hover.append(
                [
                    BBOBFunction.get_name(problem),
                    _STATES[state][0],
                    len(group),
                    int(group["status"].eq("COMPLETED").sum()),
                    int(group["has_champion"].sum()),
                    int(group["runs_found"].fillna(0).sum()),
                    extra,
                ]
            )
        z.append(row_states)
        hover.append(row_hover)
    return z, hover


def model_coverage_map(
    benchmarks: pd.DataFrame,
    synthesis: pd.DataFrame,
    models: Sequence[str],
    observed_benchmarks: pd.DataFrame,
    *,
    view_3d: bool = False,
) -> go.Figure:
    """Show a fixed function-by-dimension grid for each noise level."""
    planned = benchmarks.loc[
        benchmarks["model"].isin(models) & ~benchmarks["dim"].isin(_RETIRED_DIMENSIONS),
        [*_CONDITION, "status", "runs_found"],
    ].merge(
        synthesis[[*_CONDITION, "has_champion", "reason"]],
        on=_CONDITION,
        how="left",
        validate="one_to_one",
    )
    planned["has_synthesis_record"] = planned["reason"].notna() & planned["reason"].ne(
        "No synthesis experiment is recorded for this condition."
    )
    observed = observed_benchmarks.loc[
        ~observed_benchmarks["dim"].isin(_RETIRED_DIMENSIONS)
        & observed_benchmarks["recorded_trials"].gt(0),
        [*_CONDITION, "recorded_trials"],
    ]
    if not view_3d:
        observed = observed.loc[observed["model"].isin(models), _CONDITION].drop_duplicates()
        observed = observed.merge(planned[_CONDITION], on=_CONDITION, how="left", indicator=True)
        observed = observed.loc[observed["_merge"].eq("left_only"), _CONDITION]
    space = pd.concat([planned[_CONDITION], observed], ignore_index=True)
    if space.empty:
        return go.Figure()

    dimensions = sorted(space["dim"].unique())
    noise_levels = sorted(space["noise_std"].unique())
    rows = [(dim, noise) for noise in noise_levels for dim in dimensions]
    functions = tuple(range(1, 25))
    row_labels = [f"{dim:g}D" for dim, _ in rows]
    hover_labels = [[f"{dim:g}D · std {float(noise)}"] * len(functions) for dim, noise in rows]

    if view_3d:
        coverage = _recorded_coverage(planned, observed)
        scene_models = tuple(dict.fromkeys((*models, *sorted(observed["model"].unique()))))
        return _coverage_scene(
            dimensions, noise_levels, functions, coverage, scene_models, rows, hover_labels
        )

    # Each layer occupies a separate block of rows in the same heatmap.
    # Changing the visible axis range leaves the model filter selection intact.
    layers = []
    for index, noise in enumerate(noise_levels):
        start = index * len(dimensions)
        stop = start + len(dimensions)
        layers.append(
            dict(
                label=f"std {float(noise)}",
                method="relayout",
                args=[{"yaxis.range": [stop - 0.5, start - 0.5]}],
            )
        )

    buttons = []
    initial = None
    for model in models:
        plan = planned.loc[planned["model"].eq(model)]
        seen = observed.loc[observed["model"].eq(model)]
        settings = space.loc[space["model"].eq(model)]
        modes = ("All", *sorted(settings["mode"].dropna().unique()))
        strategies = ("All", *sorted(settings["strategy"].dropna().unique()))
        for mode in modes:
            for strategy in strategies:
                selected_plan, selected_obs = (
                    _select(frame, mode, strategy) for frame in (plan, seen)
                )
                if (mode, strategy) != ("All", "All") and (
                    selected_plan.empty and selected_obs.empty
                ):
                    continue
                z, custom = _view(selected_plan, selected_obs, rows, functions)
                title = f"{model}<br><sup>Mode: {mode} · Strategy: {strategy}</sup>"
                label = f"{model} · {mode} mode · {strategy} strategy"
                buttons.append(
                    dict(
                        label=label,
                        method="update",
                        args=[{"z": [z], "customdata": [custom]}, {"title.text": title}],
                    )
                )
                if initial is None:
                    initial = (z, custom, title)

    if initial is None:
        return go.Figure()
    z, custom, title = initial
    step = 1 / len(_STATES)
    colorscale = [
        [edge * step, color]
        for index, (_, color) in enumerate(_STATES)
        for edge in (index, index + 1)
    ]
    figure = go.Figure(
        go.Heatmap(
            x=[f"f{problem}" for problem in functions],
            y=list(range(len(rows))),
            z=z,
            customdata=custom,
            text=hover_labels,
            zmin=-0.5,
            zmax=len(_STATES) - 0.5,
            colorscale=colorscale,
            colorbar=dict(
                tickmode="array",
                tickvals=list(range(len(_STATES))),
                ticktext=[label for label, _ in _STATES],
                thickness=12,
                len=0.75,
            ),
            xgap=1,
            ygap=1,
            hovertemplate=(
                "%{customdata[0]}<br>%{text}<br>%{customdata[1]}"
                "<br>Planned conditions: %{customdata[2]}"
                "<br>Completed benchmarks: %{customdata[3]}"
                "<br>Planned conditions with champions: %{customdata[4]}"
                "<br>Trials found in planned conditions: %{customdata[5]}"
                "<br>Extra conditions with recorded trials: %{customdata[6]}<extra></extra>"
            ),
        )
    )
    top_margin, bottom_margin = 140, 65
    height = max(425, 42 * len(dimensions) + top_margin + bottom_margin)
    plot_height = height - top_margin - bottom_margin
    figure.update_layout(
        title_text=title,
        template="plotly_white",
        font_family=FONT_FAMILY,
        height=height,
        margin=dict(l=85, r=260, t=top_margin, b=bottom_margin),
        updatemenus=[
            dict(buttons=buttons, x=0, y=1 + 46 / plot_height, xanchor="left", yanchor="bottom"),
            dict(
                type="buttons",
                direction="right",
                buttons=layers,
                x=0,
                y=1 + 6 / plot_height,
                xanchor="left",
                yanchor="bottom",
            ),
        ],
    )
    figure.update_xaxes(title_text="BBOB function", tickmode="array", tickvals=figure.data[0].x)
    figure.update_yaxes(
        title_text="Problem dimension",
        range=[len(dimensions) - 0.5, -0.5],
        fixedrange=True,
        tickmode="array",
        tickvals=figure.data[0].y,
        ticktext=row_labels,
    )
    return figure


def _recorded_coverage(planned: pd.DataFrame, observed: pd.DataFrame) -> pd.DataFrame:
    """Combine the evidence and count each model, mode and strategy once per cell."""
    completed = planned.loc[planned["status"].eq("COMPLETED"), _CONDITION]
    evidence = pd.concat(
        [
            completed.assign(recorded_trials=0, audit_complete=True),
            observed.assign(audit_complete=False),
        ],
        ignore_index=True,
    )
    # Duplicate records may represent the same trials, so do not add their counts.
    return evidence.groupby(_CONDITION, as_index=False, dropna=False).agg(
        recorded_trials=("recorded_trials", "max"),
        audit_complete=("audit_complete", "any"),
    )


def _scene_markers(
    coverage: pd.DataFrame,
    rows: Sequence[tuple[int, float]],
    functions: Sequence[int],
) -> tuple[list[str], list[str]]:
    by_coordinate: dict[tuple[int, float, int], list[str]] = {}
    for (dimension, noise, problem, model), entries in coverage.groupby(
        ["dim", "noise_std", "problem_id", "model"]
    ):
        recorded = entries["recorded_trials"].gt(0)
        completed = entries["audit_complete"]
        by_coordinate.setdefault((dimension, noise, problem), []).append(
            f"{model}: {len(entries)} mode/strategy combinations"
            f"<br>&nbsp; {int(recorded.sum())} with recorded trials · "
            f"{int(completed.sum())} audit-confirmed complete"
        )
    colors, labels = [], []
    for dimension, noise in rows:
        for problem in functions:
            details = by_coordinate.get((dimension, noise, problem))
            colors.append(_COVERED_COLOR if details else _UNCOVERED_COLOR)
            labels.append("<br>".join(details) if details else "No benchmark evidence")
    return colors, labels


def _coverage_scene(
    dimensions: Sequence[int],
    noise_levels: Sequence[float],
    functions: Sequence[int],
    coverage: pd.DataFrame,
    models: Sequence[str],
    rows: Sequence[tuple[int, float]],
    hover_labels: Sequence[Sequence[str]],
) -> go.Figure:
    """Place experiment cells on rotatable, evenly spaced noise layers."""
    x = list(functions) * (len(dimensions) * len(noise_levels))
    y = [index for _ in noise_levels for index in range(len(dimensions)) for _ in functions]
    z = [
        layer for layer in range(len(noise_levels)) for _ in range(len(dimensions) * len(functions))
    ]
    figure = go.Figure()
    for layer in range(len(noise_levels)):
        figure.add_scatter3d(
            x=[0.5, 24.5, 24.5, 0.5, 0.5],
            y=[-0.5, -0.5, len(dimensions) - 0.5, len(dimensions) - 0.5, -0.5],
            z=[layer] * 5,
            mode="lines",
            line=dict(color="#BAC6D3", width=2),
            hoverinfo="skip",
            showlegend=False,
        )
    marker_trace = len(figure.data)
    colors, labels = _scene_markers(coverage, rows, functions)
    figure.add_scatter3d(
        x=x,
        y=y,
        z=z,
        mode="markers",
        marker=dict(
            symbol="square",
            size=5,
            color=colors,
            showscale=False,
        ),
        customdata=labels,
        text=[
            f"{BBOBFunction.get_name(problem)}<br>{label}"
            for problem, label in zip(x, chain.from_iterable(hover_labels), strict=True)
        ],
        hovertemplate="%{text}<br>%{customdata}<extra></extra>",
        showlegend=False,
    )
    buttons = [
        dict(
            label="All models",
            method="restyle",
            args=[{"marker.color": [colors], "customdata": [labels]}, [marker_trace]],
        )
    ]
    for model in dict.fromkeys(models):
        colors, labels = _scene_markers(coverage.loc[coverage["model"].eq(model)], rows, functions)
        buttons.append(
            dict(
                label=model,
                method="restyle",
                args=[{"marker.color": [colors], "customdata": [labels]}, [marker_trace]],
            )
        )
    figure.update_layout(
        title_text="3D model experiment space",
        template="plotly_white",
        font_family=FONT_FAMILY,
        height=620,
        showlegend=False,
        margin=dict(l=15, r=15, t=110, b=15),
        updatemenus=[dict(buttons=buttons, x=0, y=1.07, xanchor="left", yanchor="bottom")],
        scene=dict(
            xaxis=dict(
                title="BBOB function",
                tickvals=list(functions),
                ticktext=[f"f{problem}" for problem in functions],
            ),
            yaxis=dict(
                title="Problem dimension",
                tickvals=list(range(len(dimensions))),
                ticktext=[f"{dim:g}D" for dim in dimensions],
            ),
            zaxis=dict(
                title="Noise std",
                tickvals=list(range(len(noise_levels))),
                ticktext=[f"{float(noise)}" for noise in noise_levels],
                range=[-0.5, len(noise_levels) - 0.5],
            ),
            aspectmode="manual",
            aspectratio=dict(x=2.4, y=0.9, z=1.15),
            camera=dict(eye=dict(x=0.1, y=-2.1, z=0.85)),
        ),
    )
    return figure
