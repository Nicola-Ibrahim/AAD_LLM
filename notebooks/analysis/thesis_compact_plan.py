"""Select compact thesis comparison panels from validated benchmark records."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from notebooks.analysis.thesis_discovery import Discovery
from notebooks.analysis.thesis_figure_groups import CORE_PROBLEMS, FigureSpec, SeriesSpec

Setting = tuple[int, float]
SeriesKey = tuple[str, int, float, str, str]
_REFERENCE_LABELS = {"cmaes": "CMA-ES", "de": "DE", "pso": "PSO"}
_CORE = frozenset(CORE_PROBLEMS)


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


def _key(item: SeriesSpec) -> SeriesKey:
    return (
        item.model or item.strategy,
        item.dimension,
        item.noise_std,
        (item.mode or "explicit"),
        item.strategy,
    )


def _model_label(model: str) -> str:
    name = model.removesuffix(".gguf").removesuffix("-instruct-q4_k_m")
    if "." in name and not name[0].isdigit():
        provider, rest = name.split(".", 1)
        if provider.isalpha():
            return rest
    return name


def _reference_series(setting: Setting, suffix: str = "") -> tuple[SeriesSpec, ...]:
    dim, noise = setting
    return tuple(
        SeriesSpec(label + suffix, None, None, solver, dim, noise)
        for solver, label in _REFERENCE_LABELS.items()
    )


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


def _overall(
    index: dict[SeriesKey, set[int]], models: Sequence[str], settings: Sequence[Setting]
) -> tuple[CompactPanel, ...]:
    protocols = sorted({(key[3], key[4]) for key in index if key[0] in models})
    candidates = []
    for mode, strategy in protocols:
        panels = []
        for dim, noise in settings:
            series = tuple(
                SeriesSpec(_model_label(model), model, mode, strategy, dim, noise)
                for model in models
            ) + _reference_series((dim, noise))
            if matched := _matched_functions(index, series):
                panels.append(
                    _panel(
                        f"{dim}D · std {noise:g} · {mode} · {strategy}",
                        matched,
                        series,
                        slug=f"{dim}d_std_{noise:g}",
                        purpose="All models and references at the same recorded configuration.",
                    )
                )
        candidates.append((mode, strategy, tuple(panels)))
    if not candidates:
        return ()
    # Preserve the usual explicit baseline comparison when available. Fall back
    # to the configuration with the most shared settings, without looking at scores.
    return max(candidates, key=lambda item: (len(item[2]), item[:2] == ("explicit", "baseline")))[2]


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
                        f"{_model_label(model)} · {dim}D · std {noise:g}",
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


def _sweep(
    index: dict[SeriesKey, set[int]],
    models: Sequence[str],
    settings: Sequence[Setting],
    *,
    vary_noise: bool,
) -> tuple[CompactPanel, ...]:
    sweep_groups: dict[float, list[Setting]] = defaultdict(list)
    for setting in settings:
        sweep_groups[setting[0 if vary_noise else 1]].append(setting)
    candidates = {}
    for fixed, levels in sorted(sweep_groups.items()):
        panels = []
        panel_refs = {}
        for model in models:
            champions = []
            references = []
            for dim, noise in levels:
                suffix = f" · std {noise:g}" if vary_noise else f" · {dim}D"
                series = SeriesSpec("Champion" + suffix, model, "explicit", "baseline", dim, noise)
                ref = _reference_series((dim, noise), suffix)
                if _matched_functions(index, (series, *ref)):
                    champions.append(series)
                    references.extend(ref)
            if len(champions) < 2:
                continue
            matched = _matched_functions(index, (*champions, *references))
            if not matched:
                continue
            control = f"{fixed:g}D" if vary_noise else f"std {fixed:g}"
            panels.append(
                _panel(
                    f"{_model_label(model)} · {control}",
                    matched,
                    tuple(champions),
                    slug=model,
                    purpose="Within-model sweep on the intersection of eligible functions.",
                )
            )
            capsule = (matched, tuple(references))
            if capsule not in panel_refs:
                settings_label = (
                    "std " + "/".join(f"{item.noise_std:g}" for item in champions)
                    if vary_noise
                    else "/".join(str(item.dimension) for item in champions) + "D"
                )
                panel_refs[capsule] = _panel(
                    f"References · {settings_label}",
                    matched,
                    tuple(references),
                    slug=f"references_{len(panel_refs) + 1}",
                    purpose="Classical references at every setting for the same function set.",
                )
        candidates[fixed] = (len(panels), (*panels, *panel_refs.values()))
    return max(
        candidates.items(),
        key=lambda item: (item[1][0], item[0] == (10 if vary_noise else 0.2)),
        default=(None, (0, ())),
    )[1][1]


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
            "01_overall_models",
            "descriptive_overall",
            "Descriptive comparison of all available models within each shared setting.",
            _overall(index, model_order, setting_order),
        ),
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
        (
            "05_noise_conditions",
            "aggregate_noise",
            "Compare noise levels using matched functions in each language-model panel.",
            _sweep(index, model_order, setting_order, vary_noise=True),
        ),
        (
            "06_dimensionality",
            "aggregate_dimensions",
            "Compare dimensions using matched functions in each language-model panel.",
            _sweep(index, model_order, setting_order, vary_noise=False),
        ),
    )
    limitation = (
        "Descriptive comparison. Recorded timeouts and execution contracts may differ or be "
        "undocumented. Only the function intersection within each panel is aggregated, with "
        "equal weight per function. Refer to the panel-specific recorded constraints."
    )
    return tuple(
        CompactFigure(folder, slug, purpose, limitation, True, panels)
        for folder, slug, purpose, panels in groups
        if panels
    )
