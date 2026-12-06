"""Build discovery-driven compact publication figure selections."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from notebooks.analysis.publication.data import Discovery
from notebooks.analysis.publication.labels import model_display_name
from notebooks.analysis.publication.plan import (
    CORE_PROBLEMS,
    LUNA,
    QWEN3,
    QWEN14,
    QWEN32,
    FigureSpec,
    SeriesSpec,
    _baselines,
)

Setting = tuple[int, float]
SeriesKey = tuple[str, int, float, str, str]
_REFERENCE_LABELS = {"cmaes": "CMA-ES", "de": "DE", "pso": "PSO"}
_CORE = frozenset(CORE_PROBLEMS)
_CORE_MODELS = (QWEN14, QWEN32, QWEN3, LUNA)
_CORE_SETTINGS = ((10, 0.0), (10, 0.2), (50, 0.0), (50, 0.2))
_DESCRIPTIVE = (
    "Descriptive comparison. Recorded timeouts and execution contracts may differ or be "
    "undocumented. Only the function intersection within each panel is aggregated, with "
    "equal weight per function. Refer to the panel-specific recorded constraints."
)


@dataclass(frozen=True, slots=True)
class CompactPanel:
    """One equal-function ECDF panel and its matched source selection."""

    title: str
    spec: FigureSpec


@dataclass(frozen=True, slots=True)
class CompactFigure:
    """Panels exported side by side with a shared target pool and legend."""

    folder: str
    slug: str
    purpose: str
    limitation: str
    descriptive: bool
    panels: tuple[CompactPanel, ...]
    function_profiles: bool = False


def _key(item: SeriesSpec) -> SeriesKey:
    return (
        item.model or item.strategy,
        item.dimension,
        item.noise_std,
        (item.mode or "explicit"),
        item.strategy,
    )


def _model_label(model: str) -> str:
    return model_display_name(model)


def _reference_series(setting: Setting, suffix: str = "") -> tuple[SeriesSpec, ...]:
    dim, noise = setting
    return tuple(replace(item, label=item.label + suffix) for item in _baselines(dim, noise))


def _matched_functions(
    index: dict[SeriesKey, set[int]], series: Iterable[SeriesSpec]
) -> tuple[int, ...]:
    functions = set(_CORE)
    for solver in series:
        functions.intersection_update(index.get(_key(solver), ()))
    return tuple(sorted(functions))


def _panel(
    title: str,
    functions: tuple[int, ...],
    series: tuple[SeriesSpec, ...],
    *,
    slug: str,
    purpose: str,
) -> CompactPanel:
    return CompactPanel(
        f"{title}<br><sup>f{' · f'.join(map(str, functions))}</sup>",
        FigureSpec(
            folder="",
            slug=slug,
            purpose=purpose,
            problem_ids=functions,
            series=series,
            kinds=("aggregate_ecdf",),
            descriptive=True,
            strict_timeout=False,
        ),
    )


def _overall_panel(
    models: Sequence[str],
    setting: Setting,
    mode: str,
    strategy: str,
    functions: tuple[int, ...],
) -> CompactPanel:
    dim, noise = setting
    series = tuple(
        SeriesSpec(_model_label(model), model, mode, strategy, dim, noise) for model in models
    ) + _reference_series(setting)
    return _panel(
        f"{dim}D · σ={noise:g} · {mode.title()} · {strategy.title()}",
        functions,
        series,
        slug=f"{dim}d_std_{noise:g}_{mode}_{strategy}",
        purpose="All models and references at the same recorded configuration.",
    )


def _overall_figures(
    index: dict[SeriesKey, set[int]], models: Sequence[str]
) -> tuple[CompactFigure, ...]:
    # Preserve the four-model cohort on every function shared by all selected traces.
    core_panels = []
    for setting in _CORE_SETTINGS:
        candidate = _overall_panel(_CORE_MODELS, setting, "explicit", "baseline", CORE_PROBLEMS)
        matched = _matched_functions(index, candidate.spec.series)
        if matched:
            core_panels.append(
                _overall_panel(_CORE_MODELS, setting, "explicit", "baseline", matched)
            )
    core_panels = tuple(core_panels)
    core = CompactFigure(
        "01_overall_models",
        "core_four_models",
        "Four core models on the five core functions, at 10D and 50D with σ=0 and σ=0.2.",
        _DESCRIPTIVE,
        True,
        core_panels,
        function_profiles=True,
    )

    extensions = set(models).difference(_CORE_MODELS)
    # Open a separate comparison for each new coverage pattern. Future models
    # join one another only when they cover exactly the same scope in that panel.
    by_coverage = defaultdict(list)
    for model, dim, noise, mode, strategy in sorted(index):
        if model not in extensions:
            continue
        setting = (dim, noise)
        functions = set(index[model, dim, noise, mode, strategy])
        for reference in _reference_series(setting):
            functions.intersection_update(index.get(_key(reference), ()))
        by_peers = defaultdict(list)
        for function in sorted(functions):
            peers = tuple(
                peer
                for peer in _CORE_MODELS
                if function in index.get((peer, dim, noise, mode, strategy), ())
            )
            if peers:
                by_peers[peers].append(function)
        for peers, matched in by_peers.items():
            by_coverage[setting, mode, strategy, peers, tuple(matched)].append(model)

    figures = [core] if core_panels else []
    for (setting, mode, strategy, peers, functions), added_models in by_coverage.items():
        panel = _overall_panel((*peers, *added_models), setting, mode, strategy, functions)
        scope = "_".join(f"f{function}" for function in functions)
        model_group = "_".join(model.replace(".", "-") for model in added_models)
        figures.append(
            CompactFigure(
                "01_overall_models",
                f"extended_{model_group}_{panel.spec.slug}_{scope}",
                "Additional models compared with core models on their shared benchmark scope.",
                _DESCRIPTIVE,
                True,
                (panel,),
                function_profiles=True,
            )
        )
    return tuple(figures)


def _configured_panels(
    index: dict[SeriesKey, set[int]],
    models: Sequence[str],
    settings: Sequence[Setting],
    *,
    strategies: bool,
) -> tuple[CompactPanel, ...]:
    candidates: dict[Setting, tuple[CompactPanel, ...]] = {}
    for dim, noise in settings:
        panels = []
        for model in models:
            options = sorted(
                {
                    (mode, strategy)
                    for name, d, n, mode, strategy in index
                    if (model, dim, noise) == (name, d, n)
                    and (mode == "explicit" if strategies else strategy == "baseline")
                },
            )
            if len(options) < 2:
                continue
            series = tuple(
                SeriesSpec(
                    (strategy if strategies else mode).title(), model, mode, strategy, dim, noise
                )
                for mode, strategy in options
            ) + _reference_series((dim, noise))
            if matched := _matched_functions(index, series):
                panels.append(
                    _panel(
                        f"{_model_label(model)} · {dim}D · σ = {noise:g}",
                        matched,
                        series,
                        slug=model,
                        purpose="Within-model comparison across recorded configurations.",
                    )
                )
        candidates[(dim, noise)] = tuple(panels)
    return max(
        candidates.items(),
        key=lambda item: (len(item[1]), item[0] == (10, 0.2)),
        default=((), ()),
    )[1]


def _function_matches(
    index: dict[SeriesKey, set[int]], series: tuple[SeriesSpec, ...]
) -> Iterable[tuple[tuple[int, ...], tuple[SeriesSpec, ...]]]:
    """When levels lack a global intersection, group functions by the levels they share."""
    if common := _matched_functions(index, series):
        yield common, series
        return
    by_levels: dict[tuple[SeriesSpec, ...], list[int]] = defaultdict(list)
    for problem in CORE_PROBLEMS:
        available = tuple(item for item in series if problem in index.get(_key(item), ()))
        if len(available) >= 2:
            by_levels[available].append(problem)
    for available, problems in by_levels.items():
        yield tuple(problems), available


def _sweep_groups(
    index: dict[SeriesKey, set[int]],
    models: Sequence[str],
    settings: Sequence[Setting],
    *,
    vary_noise: bool,
) -> Iterable[tuple[str, str, str, tuple[CompactPanel, ...]]]:
    sweep_groups: dict[float, list[Setting]] = defaultdict(list)
    for setting in settings:
        sweep_groups[setting[0 if vary_noise else 1]].append(setting)
    for fixed, levels in sorted(sweep_groups.items()):
        panels = []
        panel_refs: dict[tuple[int, ...], set[SeriesSpec]] = defaultdict(set)
        for model in models:
            protocols = {(key[3], key[4]) for key in index if key[0] == model}
            represented: set[Setting] = set()
            for mode, strategy in sorted(
                protocols, key=lambda protocol: (protocol != ("explicit", "baseline"), protocol)
            ):
                series = tuple(
                    SeriesSpec(
                        f"Champion · σ = {noise:g}" if vary_noise else f"Champion · {dim}D",
                        model,
                        mode,
                        strategy,
                        dim,
                        noise,
                    )
                    for dim, noise in levels
                    if index.get((model, dim, noise, mode, strategy), set()) & _CORE
                )
                if len(series) < 2:
                    continue
                matches = tuple(_function_matches(index, series))
                covered = {
                    (item.dimension, item.noise_std)
                    for _, matching_series in matches
                    for item in matching_series
                }
                if not covered - represented:
                    continue
                represented.update(covered)
                for matched, champions in matches:
                    level_labels = tuple(item.label.partition(" · ")[2] for item in champions)
                    control = f"{fixed:g}D" if vary_noise else f"σ = {fixed:g}"
                    subtitle = f"{control} · {mode.title()} {strategy}"
                    if len(matches) > 1:
                        subtitle += " · " + " / ".join(level_labels)
                    panels.append(
                        _panel(
                            f"{_model_label(model)} · {subtitle}",
                            matched,
                            champions,
                            slug=f"{model}_{mode}_{strategy}_{len(panels) + 1}",
                            purpose="Within-model sweep on the intersection of eligible functions.",
                        )
                    )
                    references = tuple(
                        ref
                        for item, label in zip(champions, level_labels, strict=True)
                        for ref in _reference_series(
                            (item.dimension, item.noise_std), f" · {label}"
                        )
                        if set(matched) <= index.get(_key(ref), set())
                    )
                    if references:
                        panel_refs[matched].update(references)
        if panels:
            if vary_noise:
                folder = "05_noise_conditions"
                slug = f"aggregate_noise_{fixed:g}d"
                purpose = f"Compare noise coefficients at {fixed:g}D."
            else:
                folder = "06_dimensionality"
                slug = f"aggregate_dimensions_sigma_{fixed:g}"
                purpose = f"Compare dimensions at σ = {fixed:g}."
            for matched, references in sorted(panel_refs.items()):
                ordered_refs = tuple(
                    sorted(references, key=lambda ref: (ref.dimension, ref.noise_std, ref.strategy))
                )
                panels.append(
                    _panel(
                        "References",
                        matched,
                        ordered_refs,
                        slug="references_" + "_".join(map(str, matched)),
                        purpose="Classical reference curves with the same eligible functions.",
                    )
                )
            yield folder, slug, purpose, tuple(panels)


def compact_plan(discovery: Discovery) -> tuple[CompactFigure, ...]:
    """Select common functions by provenance only, never by optimizer outcomes."""
    index: dict[SeriesKey, set[int]] = defaultdict(set)
    models = set()
    settings = set()
    for condition in discovery.eligible:
        index[
            condition.model,
            condition.dimension,
            condition.noise_std,
            condition.mode,
            condition.strategy,
        ].add(condition.problem_id)
        if not condition.is_reference:
            models.add(condition.model)
            settings.add((condition.dimension, condition.noise_std))
    model_order, setting_order = sorted(models), sorted(settings)
    groups = (
        (
            "03_prompt_strategies",
            "aggregate_strategies",
            "Compare available explicit prompt strategies in a separate panel per model.",
            _configured_panels(index, model_order, setting_order, strategies=True),
        ),
        (
            "04_environment_information",
            "aggregate_modes",
            "Compare Implicit and Explicit baseline in a separate panel per model.",
            _configured_panels(index, model_order, setting_order, strategies=False),
        ),
        *_sweep_groups(index, model_order, setting_order, vary_noise=True),
        *_sweep_groups(index, model_order, setting_order, vary_noise=False),
    )
    return _overall_figures(index, model_order) + tuple(
        CompactFigure(folder, slug, purpose, _DESCRIPTIVE, True, panels)
        for folder, slug, purpose, panels in groups
        if panels
    )
