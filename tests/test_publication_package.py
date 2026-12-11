"""Focused contracts for the consolidated publication components."""

import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from notebooks.analysis.publication.analysis import (
    PreparedPublication,
    PublicationAnalysis,
    PublicationPanel,
)
from notebooks.analysis.publication.data import Discovery, PublicationData
from notebooks.analysis.publication.exporter import PublicationExporter
from notebooks.analysis.publication.plan import (
    FigurePanelSpec,
    PublicationFigure,
    PublicationPlanner,
    SeriesSpec,
    _sweep_panels,
)
from notebooks.analysis.publication.render import (
    FigureRenderer,
    PublicationStyle,
    _marker,
    _style,
)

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
    assert data._champions_loaded is False


def test_planner_requires_validated_data() -> None:
    with pytest.raises(ValueError, match="No validated benchmark conditions"):
        PublicationPlanner(Discovery((), ())).build()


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
        PublicationPanel(1, "", {"Qwen2.5-Coder-14B": runs}),
        PublicationPanel(8, "", {"Qwen2.5-Coder-14B": runs}),
    ]
    prepared = analysis.prepare(panels, {1: [1.0], 8: [1.0]})
    aggregates = analysis.aggregate_panels({"All selected functions": panels}, prepared)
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
            PublicationPanel(1, "σ = 0", {"GPT-6 Luna · σ = 0": runs}),
            PublicationPanel(8, "σ = 0", {"GPT-6 Luna · σ = 0": runs}),
        ]
    }
    compact_prepared = analysis.prepare(
        noise_panels["Noise comparison"],
        {1: [1.0], 8: [1.0]},
        distinct_series=True,
    )
    compact_aggregate = analysis.aggregate_panels(noise_panels, compact_prepared)[
        "Noise comparison"
    ]
    compact_figure, _ = renderer.build_compact_ecdf(
        noise_panels,
        compact_prepared,
        {"Noise comparison": compact_aggregate},
        budget=100,
    )
    assert len(compact_figure.data) == 1


def test_five_panel_layout_centers_the_complete_final_subplot() -> None:
    analysis = PublicationAnalysis(budget=100)
    runs = [RunTrace(evaluations=np.array([1, 10]), raw_objectives=np.array([2.0, 0.5]))]
    panels = [
        PublicationPanel(problem, f"f{problem}", {"Qwen2.5-Coder-14B": runs})
        for problem in (1, 8, 11, 15, 21)
    ]
    prepared = analysis.prepare(panels, {problem: [1.0] for problem in (1, 8, 11, 15, 21)})
    figure, _, _ = FigureRenderer().build_profiles(panels, prepared, budget=100, center_last=True)

    final_domain = figure.layout.xaxis5.domain
    assert sum(final_domain) / 2 == pytest.approx(0.5)
    final_title = next(
        annotation for annotation in figure.layout.annotations if "f21" in annotation.text
    )
    assert final_title.x == pytest.approx(0.5)


def test_condition_sweep_draws_gapped_observations_without_connecting_missing_levels() -> None:
    figure = FigureRenderer().build_condition_sweep(
        {
            "Shared functions": {
                "GPT-6 Luna · σ=1": np.array([0.0, 0.2, 0.4]),
                "GPT-6 Luna · σ=10": np.array([0.0, 0.2, 0.8]),
            }
        },
        x_prefix="σ",
        x_title="Noise coefficient σ",
        categories=(1, 2, 10),
        columns=1,
    )

    trace = figure.data[0]
    assert trace.mode == "lines+markers"
    assert trace.connectgaps is False
    assert list(trace.y) == [0.4, None, 0.8]


def test_condition_sweep_keeps_boundary_markers_visible_and_models_on_top() -> None:
    figure = FigureRenderer().build_condition_sweep(
        {
            "Shared functions": {
                "Claude Sonnet 5.5 · σ=0": np.array([0.0, 1.0]),
                "Claude Sonnet 5.5 · σ=0.2": np.array([1.0, 0.0]),
                "CMA-ES · σ=0": np.array([0.0, 1.0]),
                "CMA-ES · σ=0.2": np.array([1.0, 0.0]),
            }
        },
        x_prefix="σ",
        x_title="Noise coefficient σ",
        categories=(0, 0.2),
        columns=1,
    )

    assert [trace.name for trace in figure.data] == ["CMA-ES", "Claude Sonnet 5.5"]
    for trace in figure.data:
        assert trace.cliponaxis is False
        assert trace.marker.size == 10
        assert list(trace.x) == ["0", "0.2"]
        assert list(trace.y) == [1.0, 0.0]
    assert figure.data[0].marker.line.color == "white"
    assert figure.data[0].marker.line.width == 1.25
    assert figure.data[1].marker.line.color == "#7851A9"
    assert figure.data[1].marker.line.width == 1.4


def test_dimension_sweep_reuses_broader_model_coverage_in_narrower_panel_scopes() -> None:
    qwen14 = "qwen2.5-coder-14b-instruct-q4_k_m.gguf"
    qwen32 = "qwen2.5-coder-32b-instruct-q4_k_m.gguf"
    claude = "anthropic.claude-sonnet-5-5"
    models = (qwen14, qwen32, claude)
    index = {}
    for dimension in (2, 10, 50):
        for model in models:
            if model == claude and dimension == 2:
                continue
            functions = (1, 8, 11) if model == claude else (1, 8, 11, 15, 21)
            index[model, dimension, 0.2, "explicit", "baseline"] = set(functions)
        for reference in ("cmaes", "de", "pso"):
            index[reference, dimension, 0.2, "explicit", reference] = {1, 8, 11, 15, 21}

    panels = _sweep_panels(
        index,
        models,
        dimension=10,
        levels=(2, 10, 50),
        varying="dimension",
    )

    narrow = next(panel for panel in panels if panel.problem_ids == (1, 8, 11))
    wide = next(panel for panel in panels if panel.problem_ids == (1, 8, 11, 15, 21))
    assert narrow.title == "Three-function comparison (f₁, f₈, f₁₁)"
    assert wide.title == "Five-function comparison (f₁, f₈, f₁₁, f₁₅, f₂₁)"
    for model in (qwen14, qwen32):
        dimensions = {item.dimension for item in narrow.series if item.model == model}
        assert dimensions == {2, 10, 50}
        assert any(item.model == model for item in wide.series)
    assert {item.dimension for item in narrow.series if item.model == claude} == {10, 50}
    assert not any(item.model == claude for item in wide.series)

    complete_claude_index = dict(index)
    for dimension in (10, 50):
        complete_claude_index[claude, dimension, 0.2, "explicit", "baseline"] = {
            1,
            8,
            11,
            15,
            21,
        }
    consolidated = _sweep_panels(
        complete_claude_index,
        models,
        dimension=10,
        levels=(2, 10, 50),
        varying="dimension",
    )

    assert len(consolidated) == 1
    assert consolidated[0].problem_ids == (1, 8, 11, 15, 21)
    assert {item.dimension for item in consolidated[0].series if item.model == claude} == {10, 50}


def test_model_and_reference_styles_are_stable_and_distinct() -> None:
    model_names = (
        "qwen2.5-coder-14b-instruct-q4_k_m.gguf",
        "gwdg.qwen2.5-coder-14b-instruct-q4_k_m.gguf",
        "qwen2.5-coder-32b-instruct-q4_k_m.gguf",
        "gwdg.qwen2.5-coder-32b-instruct-q4_k_m.gguf",
        "gwdg.qwen3-coder-next",
        "openai.gpt-6-luna",
        "GPT-6 Luna · σ=2",
        "anthropic.claude-sonnet-5-5",
        "Claude Sonnet 5.5",
        "CMA-ES",
        "DE",
        "PSO",
    )
    colors = [_style(name)["color"] for name in model_names]
    assert colors == [
        "#0072B2",
        "#0072B2",
        "#009E73",
        "#009E73",
        "#D55E00",
        "#CC79A7",
        "#CC79A7",
        "#7851A9",
        "#7851A9",
        "#222222",
        "#606060",
        "#999999",
    ]
    distinct_colors = (colors[0], colors[2], colors[4], colors[5], colors[7], *colors[9:])
    assert len(set(distinct_colors)) == 8
    assert [_marker(name) for name in model_names] == [
        "circle",
        "circle",
        "square",
        "square",
        "triangle-up",
        "diamond",
        "diamond",
        "x",
        "x",
        "circle",
        "square",
        "diamond",
    ]
    assert [_style(name)["dash"] for name in model_names[9:]] == ["dash", "dashdot", "dot"]
    with pytest.raises(ValueError, match="No publication style is registered"):
        _style("unrecognized-model")


def test_family_bars_use_registered_colors_and_hatching() -> None:
    figure = FigureRenderer().build_family_bars(
        {
            "Separable": {
                "Qwen2.5-Coder-14B": np.array([0.6]),
                "Qwen2.5-Coder-32B": np.array([0.5]),
                "Qwen3-Coder-Next": np.array([0.4]),
                "GPT-6 Luna": np.array([0.3]),
                "Claude Sonnet 5.5": np.array([0.2]),
                "CMA-ES": np.array([0.7]),
                "DE": np.array([0.8]),
                "PSO": np.array([0.9]),
            }
        }
    )

    assert {trace.marker.color for trace in figure.data} == {
        "#0072B2",
        "#009E73",
        "#D55E00",
        "#CC79A7",
        "#7851A9",
        "#222222",
        "#606060",
        "#999999",
    }
    assert {trace.marker.pattern.shape for trace in figure.data} == {
        "/",
        "\\",
        "x",
        ".",
        "+",
        "-",
        "|",
        "",
    }
    assert {trace.marker.pattern.size for trace in figure.data} == {12}
    assert {trace.marker.pattern.solidity for trace in figure.data} == {0.2}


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
    aggregates = analysis.aggregate_panels(panels, prepared)["Shared scope"]
    assert set(aggregates) == {"A", "B"}


def test_renderer_applies_custom_style_and_default_constructor() -> None:
    renderer = FigureRenderer(PublicationStyle(panel_width=720, font_size=21))
    runs = [RunTrace(evaluations=np.array([1]), raw_objectives=np.array([1.0]))]
    panels = [PublicationPanel(1, "", {"gwdg.qwen3-coder-next": runs})]
    analysis = PublicationAnalysis(budget=100)
    prepared = analysis.prepare(panels, {1: [1.0]})
    figure, _, _ = renderer.build_profiles(panels, prepared, budget=100)
    assert figure.layout.width == 720
    assert figure.layout.font.size == 21


def test_exporter_validates_unique_png_manifest_paths(tmp_path: Path) -> None:
    exporter = PublicationExporter(tmp_path, output=tmp_path / "figures")
    exporter.output.mkdir()
    destination = exporter.output / "01_overall_effectiveness.png"
    destination.write_bytes(b"png")
    exporter._validate_successful_paths(
        [
            {
                "status": "exported",
                "filename": destination.name,
                "path": destination.relative_to(tmp_path).as_posix(),
            }
        ]
    )
    assert destination.is_file()


def test_dimensionality_manifest_records_noise_scope_and_model_coverage() -> None:
    title = "Five-function comparison (f₁, f₈, f₁₁, f₁₅, f₂₁)"
    series = (
        SeriesSpec("Qwen14 · D=10", "qwen14", "explicit", "baseline", 10, 0.2),
        SeriesSpec("Qwen14 · D=50", "qwen14", "explicit", "baseline", 50, 0.2),
    )
    panel = FigurePanelSpec(title, (1, 8, 11, 15, 21), series)
    figure = PublicationFigure("05_dimensionality.png", "dimension_final", "", (panel,))

    metadata = PublicationExporter._row_metadata(figure, {title: panel}, [], {}, {}, {}, {})

    assert metadata["shared_noise_coefficients"] == "[0.2]"
    assert json.loads(metadata["compact_panels"]) == {title: {"functions": [1, 8, 11, 15, 21]}}
    assert json.loads(metadata["model_coverage_by_panel"]) == {title: {"qwen14": [10, 50]}}


def test_high_noise_ecdf_uses_dimension_wide_dynamic_axis_ranges() -> None:
    titles = (
        "D=10 · σ=1",
        "D=50 · σ=1",
        "D=10 · σ=2",
        "D=50 · σ=2",
        "D=10 · σ=10",
        "D=50 · σ=10",
    )
    panels = {title: [object()] for title in titles}
    groups = {title: title.split(" · ", 1)[0] for title in titles}
    values = {
        title: {"GPT-6 Luna": np.full(4, 0.58 if groups[title] == "D=10" else 0.21)}
        for title in titles
    }
    prepared = PreparedPublication(np.array([1, 10, 100, 1000]), {1: [1.0]}, {})

    figure, _ = FigureRenderer().build_compact_ecdf(
        panels, prepared, values, budget=1000, y_axis_groups=groups
    )

    for axis_number in (1, 3, 5):
        suffix = "" if axis_number == 1 else str(axis_number)
        assert tuple(getattr(figure.layout, f"yaxis{suffix}").range) == (0.0, 0.6)
    for axis_number in (2, 4, 6):
        axis = getattr(figure.layout, f"yaxis{axis_number}")
        assert tuple(axis.range) == (0.0, 0.25)
        assert axis.showticklabels is True
    assert figure.layout.meta["dimension_y_scales"] == {
        "D=10": {"range_percent": [0, 60], "tick_percent": 10},
        "D=50": {"range_percent": [0, 25], "tick_percent": 5},
    }
