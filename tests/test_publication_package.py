"""Focused contracts for the consolidated publication components."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from notebooks.analysis.publication.analysis import PublicationAnalysis
from notebooks.analysis.publication.data import Discovery, PublicationData
from notebooks.analysis.publication.exporter import _compact_aggregates
from notebooks.analysis.publication.plan import PublicationPlanner
from notebooks.analysis.publication.render import FigureRenderer, PublicationPanel

from benchmark.domain.vos import RunTrace


def test_analysis_uses_the_publication_grid_and_equal_function_weight() -> None:
    analysis = PublicationAnalysis(budget=100)
    np.testing.assert_array_equal(analysis.grid, np.geomspace(1, 100, 300))
    aggregate = analysis.aggregate_ecdf(
        {
            1: {"solver": np.array([0.0, 0.5])},
            8: {"solver": np.array([1.0, 0.5])},
        },
        (1, 8),
    )
    np.testing.assert_array_equal(aggregate["solver"], [0.5, 0.5])


def test_analysis_rejects_unmatched_function_coverage() -> None:
    analysis = PublicationAnalysis()
    with pytest.raises(ValueError, match="matching function coverage"):
        analysis.aggregate_ecdf(
            {
                1: {"solver": np.array([0.0])},
                8: {"other": np.array([1.0])},
            },
            (1, 8),
        )


def test_publication_data_does_not_open_the_synthesis_database_until_needed(
    tmp_path: Path,
) -> None:
    data = PublicationData(tmp_path)
    assert data.champions == {}


def test_planner_keeps_the_eight_publication_groups() -> None:
    supplementary, compact = PublicationPlanner(Discovery((), ())).build()
    expected = {
        "01_overall_models",
        "02_function_profiles",
        "03_prompt_strategies",
        "04_environment_information",
        "05_noise_conditions",
        "06_dimensionality",
        "07_full_suite",
        "08_function_families",
    }
    assert {spec.folder for spec in supplementary} == expected
    assert compact == ()


def test_analysis_preserves_failed_trial_denominator() -> None:
    analysis = PublicationAnalysis(budget=10)
    run = RunTrace(evaluations=np.array([]), raw_objectives=np.array([]))
    stats = analysis.compute_statistics([run], [1.0])
    np.testing.assert_array_equal(stats.ecdf, np.zeros(300))


def test_analysis_caches_statistics_for_reused_figure_outputs(monkeypatch) -> None:
    analysis = PublicationAnalysis(budget=10)
    run = [RunTrace(evaluations=np.array([1]), raw_objectives=np.array([0.5]))]
    original = analysis._engine.compute_trajectory_and_ecdf
    calls = 0

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(analysis._engine, "compute_trajectory_and_ecdf", counted)
    first = analysis.compute_statistics(run, [1.0])
    second = analysis.compute_statistics(run, [1.0])
    assert first is second
    assert calls == 1


def test_renderer_uses_prepared_curves_without_calculating_them() -> None:
    analysis = PublicationAnalysis(budget=100)
    runs = [
        RunTrace(evaluations=np.array([1, 10]), raw_objectives=np.array([4.0, 0.5])),
        RunTrace(evaluations=np.array([1, 10]), raw_objectives=np.array([3.0, 0.25])),
    ]
    panels = [
        PublicationPanel(1, "", {"Solver": runs}),
        PublicationPanel(8, "", {"Solver": runs}),
    ]
    prepared = analysis.prepare(panels, {1: [1.0], 8: [1.0]})
    by_function = {
        panel.problem_id: {
            solver: prepared.curves[panel.problem_id, id(series)].ecdf
            for solver, series in panel.curves.items()
        }
        for panel in panels
    }
    aggregates = {"All selected functions": analysis.aggregate_ecdf(by_function, (1, 8))}
    renderer = FigureRenderer()
    convergence, ecdf, targets = renderer.build_profiles(panels, prepared, budget=100)
    aggregate, aggregate_targets = renderer.build_aggregate_ecdf(
        panels, prepared, aggregates, budget=100
    )
    assert len(convergence.data) == 6
    assert len(ecdf.data) == 2
    assert len(aggregate.data) == 1
    assert targets == aggregate_targets

    noise_panels = {
        "Noise comparison": [
            PublicationPanel(1, "σ = 0", {"Champion · σ = 0": runs}),
            PublicationPanel(8, "σ = 0", {"Champion · σ = 0": runs}),
        ]
    }
    compact_prepared = analysis.prepare(
        noise_panels["Noise comparison"],
        {1: [1.0], 8: [1.0]},
        distinct_series=True,
    )
    compact_curves = {
        panel.problem_id: {
            solver: compact_prepared.curves[panel.problem_id, id(series)].ecdf
            for solver, series in panel.curves.items()
        }
        for panel in noise_panels["Noise comparison"]
    }
    compact_aggregate = analysis.aggregate_ecdf(compact_curves, (1, 8))
    compact_figure, _ = renderer.build_compact_ecdf(
        noise_panels,
        compact_prepared,
        {"Noise comparison": compact_aggregate},
        budget=100,
    )
    assert len(compact_figure.data) == 1


def test_compact_aggregation_merges_distinct_series_for_the_same_function() -> None:
    analysis = PublicationAnalysis(budget=100)
    runs_a = [RunTrace(evaluations=np.array([1]), raw_objectives=np.array([0.25]))]
    runs_b = [RunTrace(evaluations=np.array([1]), raw_objectives=np.array([2.0]))]
    panels = {
        "Shared scope": [
            PublicationPanel(1, "", {"A": runs_a}),
            PublicationPanel(1, "", {"B": runs_b}),
            PublicationPanel(8, "", {"A": runs_a}),
            PublicationPanel(8, "", {"B": runs_b}),
        ]
    }
    prepared = analysis.prepare(panels["Shared scope"], {1: [1.0], 8: [1.0]})
    aggregates = _compact_aggregates(analysis, panels, prepared)["Shared scope"]
    assert set(aggregates) == {"A", "B"}
