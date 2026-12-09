"""Declare publication cohorts and derive the frozen comparison figure plan."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from notebooks.analysis.publication.data import Discovery

FigureKind = Literal["convergence", "ecdf", "aggregate_ecdf"]
Mode = Literal["explicit", "implicit"]

QWEN14 = "qwen2.5-coder-14b-instruct-q4_k_m.gguf"
QWEN32 = "qwen2.5-coder-32b-instruct-q4_k_m.gguf"
QWEN3 = "gwdg.qwen3-coder-next"
LUNA = "openai.gpt-6-luna"

CORE_PROBLEMS = (1, 8, 11, 15, 21)
EXTENDED_PROBLEMS = tuple(range(1, 25))
STRATEGIES = ("baseline", "thinking", "vectorization", "guided")
FAMILIES = (
    ("separable", "Separable functions", tuple(range(1, 6))),
    ("low_moderate_conditioning", "Low or moderately conditioned functions", tuple(range(6, 10))),
    ("high_ill_conditioning", "Highly ill-conditioned functions", tuple(range(10, 15))),
    (
        "multimodal_adequate_structure",
        "Multimodal functions with adequate global structure",
        tuple(range(15, 20)),
    ),
    (
        "multimodal_weak_structure",
        "Multimodal functions with weak global structure",
        tuple(range(20, 25)),
    ),
)


@dataclass(frozen=True, slots=True)
class SeriesSpec:
    """Select one generated or classical optimizer for a benchmark condition."""

    label: str
    model: str | None
    mode: Mode | None
    strategy: str
    dimension: int = 10
    noise_std: float = 0.2


@dataclass(frozen=True, slots=True)
class FigureSpec:
    """Select the same optimizer roles for every function in a figure set."""

    folder: str
    slug: str
    purpose: str
    problem_ids: tuple[int, ...]
    series: tuple[SeriesSpec, ...]
    kinds: tuple[FigureKind, ...] = ("convergence", "ecdf")
    descriptive: bool = False
    strict_timeout: bool = True
    limitation: str = ""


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


_MODEL_DISPLAY_NAMES = {
    "cma-es": "CMA-ES",
    "de": "DE",
    "pso": "PSO",
    "qwen2.5-coder-14b": "Qwen 14B",
    "qwen2.5-coder-32b": "Qwen 32B",
    "qwen3-coder-next": "Qwen3",
    "gpt-6 luna": "Luna",
    "gpt-6-luna": "Luna",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "baseline": "Baseline",
    "thinking": "Thinking",
    "vectorization": "Vectorization",
    "guided": "Guided",
    "explicit": "Explicit",
    "implicit": "Implicit",
}


def model_display_name(model: str) -> str:
    """Return the established publication display name for a solver or model ID."""
    key = model.casefold().removeprefix("gwdg.").removeprefix("openai.").removeprefix("anthropic.")
    key = key.removesuffix("-instruct-q4_k_m.gguf")
    return _MODEL_DISPLAY_NAMES.get(key, model)


def _baselines(dimension: int = 10, noise_std: float = 0.2) -> tuple[SeriesSpec, ...]:
    return tuple(
        SeriesSpec(label, None, None, strategy, dimension, noise_std)
        for label, strategy in (("CMA-ES", "cmaes"), ("DE", "de"), ("PSO", "pso"))
    )


# Frozen comparison plan and optional discovery-driven extensions.
PLAN_VERSION = "v2"
FAMILY_FOLDER = "08_function_families"
_MODELS = (
    ("qwen14", QWEN14, "Qwen2.5-Coder-14B"),
    ("qwen32", QWEN32, "Qwen2.5-Coder-32B"),
    ("qwen3", QWEN3, "Qwen3-Coder-Next"),
    ("luna", LUNA, "GPT-6 Luna"),
)
_LEGACY_TIMEOUT = "Historical execution timeout evidence for Qwen2.5-Coder-14B is incomplete."
_CONTROLLED_FUNCTIONS = (8, 15)
_LUNA_MATCHED_FUNCTIONS = (1, 8, 11)


def _model_series(entries: tuple[tuple[str, str], ...]) -> tuple[SeriesSpec, ...]:
    return tuple(SeriesSpec(label, model, "explicit", "baseline") for model, label in entries)


def _model_comparisons() -> tuple[FigureSpec, ...]:
    qwen = ((QWEN32, "Qwen2.5-Coder-32B"), (QWEN3, "Qwen3-Coder-Next"))
    cohorts = (
        ("matched_qwen", CORE_PROBLEMS, qwen, ""),
        ("matched_luna_qwen", _LUNA_MATCHED_FUNCTIONS, ((LUNA, "GPT-6 Luna"), *qwen), ""),
        ("qwen14_reference", CORE_PROBLEMS, ((QWEN14, "Qwen2.5-Coder-14B"),), _LEGACY_TIMEOUT),
    )
    specs = []
    for slug, problems, entries, limitation in cohorts:
        series = (*_model_series(entries), *_baselines())
        options = dict(
            descriptive=bool(limitation), strict_timeout=not limitation, limitation=limitation
        )
        specs.extend(
            (
                FigureSpec(
                    "01_overall_models",
                    slug,
                    "Equal-function aggregate over the declared shared function set.",
                    problems,
                    series,
                    kinds=("aggregate_ecdf",),
                    **options,
                ),
                FigureSpec(
                    "02_function_profiles",
                    slug,
                    "Function-specific convergence and ECDF profiles of the same cohort.",
                    problems,
                    series,
                    **options,
                ),
            )
        )
    return tuple(specs)


def _within_models() -> tuple[FigureSpec, ...]:
    specs = []
    for slug, model, name in _MODELS:
        strategies = ("baseline", "vectorization") if model == LUNA else STRATEGIES
        limitation = _LEGACY_TIMEOUT if model == QWEN14 else ""
        options = dict(
            descriptive=bool(limitation), strict_timeout=not limitation, limitation=limitation
        )
        specs.extend(
            (
                FigureSpec(
                    "03_prompt_strategies",
                    slug,
                    f"{name}: compare explicit prompt strategies at 10D and std 0.2.",
                    CORE_PROBLEMS,
                    tuple(SeriesSpec(s.title(), model, "explicit", s) for s in strategies)
                    + _baselines(),
                    **options,
                ),
                FigureSpec(
                    "04_environment_information",
                    slug,
                    f"{name}: compare Implicit and Explicit baseline at 10D and std 0.2.",
                    CORE_PROBLEMS,
                    (
                        SeriesSpec("Explicit", model, "explicit", "baseline"),
                        SeriesSpec("Implicit", model, "implicit", "baseline"),
                        *_baselines(),
                    ),
                    **options,
                ),
            )
        )
        if model == LUNA:
            # Keep the two historical timeout cohorts separate in these figures.
            specs[-2:] = [
                replace(spec, slug=f"{slug}_{seconds}s", problem_ids=problems)
                for spec in specs[-2:]
                for seconds, problems in ((60, _LUNA_MATCHED_FUNCTIONS), (30, (15, 21)))
            ]

        for problem in _CONTROLLED_FUNCTIONS:
            for folder, values, varying in (
                (
                    "05_noise_conditions",
                    (0.0, 0.2) if model == LUNA else (0.0, 0.05, 0.1, 0.2),
                    "noise",
                ),
                ("06_dimensionality", (10, 50) if model == LUNA else (2, 10, 50), "dimension"),
            ):
                conditions = [(10, v) if varying == "noise" else (int(v), 0.2) for v in values]
                series = tuple(
                    s
                    for dim, noise in conditions
                    for s in (
                        SeriesSpec(name, model, "explicit", "baseline", dim, noise),
                        *_baselines(dim, noise),
                    )
                )
                specs.append(
                    FigureSpec(
                        folder,
                        f"{slug}_f{problem:02d}",
                        f"{name}: compare {varying} conditions with references for each panel.",
                        (problem,),
                        series,
                        descriptive=True,
                        strict_timeout=False,
                        limitation=(
                            "Each condition uses a separately synthesized champion. "
                            "Recorded execution constraints may vary across conditions."
                            + (f" {limitation}" if limitation else "")
                        ),
                    )
                )
    return tuple(specs)


def _suite(mode: Mode) -> tuple[FigureSpec, ...]:
    series = (SeriesSpec("Qwen3-Coder-Next", QWEN3, mode, "baseline"), *_baselines())
    limitation = (
        "Implicit used a 60 s timeout on the five core functions and 30 s on the other 19. "
        "The aggregate is descriptive and does not establish a ranking against Explicit."
        if mode == "implicit"
        else ""
    )
    return tuple(
        FigureSpec(
            folder,
            f"qwen3_{mode}",
            purpose,
            EXTENDED_PROBLEMS,
            series,
            kinds=("aggregate_ecdf",),
            descriptive=bool(limitation),
            strict_timeout=not limitation,
            limitation=limitation,
        )
        for folder, purpose in (
            ("07_full_suite", f"{mode.title()} Qwen3 baseline across all 24 functions."),
            (FAMILY_FOLDER, f"{mode.title()} Qwen3 baseline by the five BBOB function families."),
        )
    )


def family_panels(spec: FigureSpec) -> dict[str, tuple[int, ...]] | None:
    """Identify the fixed aggregate panel definitions for family figures."""
    if spec.folder == FAMILY_FOLDER:
        return {label: problems for _, label, problems in FAMILIES}
    return None


def comparison_plan(discovery: Discovery | None = None) -> tuple[FigureSpec, ...]:
    """Return the declared figures and extend the Luna f8 profiles where validated."""
    specs = (*_model_comparisons(), *_within_models(), *_suite("explicit"), *_suite("implicit"))
    if discovery is not None:
        template = next(
            spec
            for spec in specs
            if spec.folder == "05_noise_conditions" and spec.slug == "luna_f08"
        )
        references = {
            (item.model, item.dimension, item.noise_std)
            for item in discovery.eligible
            if item.problem_id == 8 and item.is_reference
        }
        profiles = []
        for dim in (10, 50):
            for mode in ("explicit", "implicit"):
                levels = sorted(
                    {
                        item.noise_std
                        for item in discovery.eligible
                        if item.model == LUNA
                        and item.problem_id == 8
                        and item.dimension == dim
                        and item.mode == mode
                        and item.strategy == "baseline"
                    }
                )
                if len(levels) < 2:
                    continue
                series = tuple(
                    item
                    for noise in levels
                    for item in (
                        SeriesSpec("GPT-6 Luna", LUNA, mode, "baseline", dim, noise),
                        *(
                            ref
                            for ref in _baselines(dim, noise)
                            if (ref.strategy, dim, noise) in references
                        ),
                    )
                )
                profiles.append(
                    replace(
                        template,
                        slug=f"luna_f08_{dim}d_{mode}",
                        series=series,
                        purpose=f"GPT-6 Luna: {dim}D {mode.title()} baseline across validated noise levels.",
                    )
                )
        if profiles:
            specs = tuple(spec for spec in specs if spec is not template) + tuple(profiles)
    return tuple(sorted(specs, key=lambda spec: spec.folder))


# Discovery-driven planning for the authoritative compact workflow.
Setting = tuple[int, float]
SeriesKey = tuple[str, int, float, str, str]
_CORE = frozenset(CORE_PROBLEMS)
_CORE_MODELS = (QWEN14, QWEN32, QWEN3, LUNA)
_CORE_SETTINGS = ((10, 0.0), (10, 0.2), (50, 0.0), (50, 0.2))
_DESCRIPTIVE = (
    "Descriptive comparison. Recorded timeouts and execution contracts may differ or be "
    "undocumented. Only the function intersection within each panel is aggregated, with "
    "equal weight per function. Refer to the panel-specific recorded constraints."
)


def _key(item: SeriesSpec) -> SeriesKey:
    return (
        item.model or item.strategy,
        item.dimension,
        item.noise_std,
        (item.mode or "explicit"),
        item.strategy,
    )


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
        SeriesSpec(model_display_name(model), model, mode, strategy, dim, noise) for model in models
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
                        f"{model_display_name(model)} · {dim}D · σ = {noise:g}",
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
                            f"{model_display_name(model)} · {subtitle}",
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


def _compact_figures(discovery: Discovery) -> tuple[CompactFigure, ...]:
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


class PublicationPlanner:
    """Build compact comparisons and supplementary figures by publication group."""

    def __init__(self, discovery: Discovery) -> None:
        self.discovery = discovery
        self._specifications = comparison_plan(discovery)

    def _group(self, folder: str) -> tuple[FigureSpec, ...]:
        return tuple(spec for spec in self._specifications if spec.folder == folder)

    def _model_comparisons(self) -> tuple[FigureSpec, ...]:
        return self._group("01_overall_models")

    def _function_profiles(self) -> tuple[FigureSpec, ...]:
        return self._group("02_function_profiles")

    def _prompt_strategies(self) -> tuple[FigureSpec, ...]:
        return self._group("03_prompt_strategies")

    def _environment_information(self) -> tuple[FigureSpec, ...]:
        return self._group("04_environment_information")

    def _noise_comparisons(self) -> tuple[FigureSpec, ...]:
        return self._group("05_noise_conditions")

    def _dimension_comparisons(self) -> tuple[FigureSpec, ...]:
        return self._group("06_dimensionality")

    def _function_families(self) -> tuple[FigureSpec, ...]:
        return self._group(FAMILY_FOLDER)

    def _function_suite(self) -> tuple[FigureSpec, ...]:
        return self._group("07_full_suite")

    def build(self) -> tuple[tuple[FigureSpec, ...], tuple[CompactFigure, ...]]:
        """Return revised supplementary specifications and compact figures."""
        groups = (
            self._model_comparisons(),
            self._function_profiles(),
            self._prompt_strategies(),
            self._environment_information(),
            self._noise_comparisons(),
            self._dimension_comparisons(),
            self._function_suite(),
            self._function_families(),
        )
        return tuple(spec for group in groups for spec in group), _compact_figures(self.discovery)
