"""Plot distinct model conditions already assessed by the read-only audit."""

from collections.abc import Sequence

import pandas as pd
import plotly.graph_objects as go
from notebooks.analysis.plotting.style import FONT_FAMILY

from shared.domain.bbob import BBOBFunction

_CONDITION = ["model", "dim", "noise_std", "problem_id", "mode", "strategy"]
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
        return 7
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
) -> go.Figure:
    """Show the same dimension, noise and function coordinates for every model."""
    planned = benchmarks.loc[
        benchmarks["model"].isin(models), [*_CONDITION, "status", "runs_found"]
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
        observed_benchmarks["model"].isin(models) & observed_benchmarks["recorded_trials"].gt(0),
        _CONDITION,
    ].drop_duplicates()
    observed = observed.merge(planned[_CONDITION], on=_CONDITION, how="left", indicator=True)
    observed = observed.loc[observed["_merge"].eq("left_only"), _CONDITION]
    space = pd.concat([planned[_CONDITION], observed], ignore_index=True)
    rows = sorted(set(zip(space["dim"], space["noise_std"], strict=True)))
    functions = tuple(range(1, 25))
    row_labels = [f"{dim}D · std {std:g}" for dim, std in rows]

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
            y=row_labels,
            z=z,
            customdata=custom,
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
                "%{customdata[0]}<br>%{y}<br>%{customdata[1]}"
                "<br>Planned conditions: %{customdata[2]}"
                "<br>Completed benchmarks: %{customdata[3]}"
                "<br>Planned conditions with champions: %{customdata[4]}"
                "<br>Trials found in planned conditions: %{customdata[5]}"
                "<br>Extra conditions with recorded trials: %{customdata[6]}<extra></extra>"
            ),
        )
    )
    figure.update_layout(
        title_text=title,
        template="plotly_white",
        font_family=FONT_FAMILY,
        height=max(500, 30 * len(rows) + 155),
        margin=dict(l=125, r=260, t=120, b=65),
        updatemenus=[dict(buttons=buttons, x=0, y=1.02, xanchor="left", yanchor="bottom")],
    )
    figure.update_xaxes(title_text="BBOB function", tickmode="array", tickvals=figure.data[0].x)
    figure.update_yaxes(autorange="reversed", title_text="Dimension and noise")
    return figure


def model_plan_overview(counts: pd.DataFrame, models: Sequence[str]) -> go.Figure:
    """Compare completed native benchmarks against each model's configured plan."""
    frame = counts.set_index("model").reindex(models)
    planned = frame["planned_cells"]
    completed = frame["benchmark_completed_cells"]
    coverage = completed.div(planned.where(planned.gt(0))).mul(100).fillna(0)
    figure = go.Figure(
        go.Bar(
            x=coverage,
            y=frame.index,
            orientation="h",
            text=[
                f"{done:,} / {total:,}" if total else "No plan"
                for done, total in zip(
                    completed.fillna(0).astype(int), planned.fillna(0).astype(int), strict=True
                )
            ],
            textposition="outside",
            cliponaxis=False,
            marker_color="#235C79",
            hovertemplate="%{y}<br>%{text} planned conditions completed (%{x:.1f}%)<extra></extra>",
        )
    )
    figure.update_layout(
        title_text="Completed native benchmarks within each model’s audit plan",
        template="plotly_white",
        font_family=FONT_FAMILY,
        height=180 + 30 * len(models),
        margin=dict(r=110),
    )
    figure.update_xaxes(title_text="Share of planned conditions", range=[0, 100], ticksuffix="%")
    figure.update_yaxes(autorange="reversed", automargin=True)
    return figure
