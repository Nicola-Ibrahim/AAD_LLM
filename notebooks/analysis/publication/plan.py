"""Declare the eight thesis publication figures from validated conditions."""

from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from notebooks.analysis.publication.data import Discovery

from shared.domain.bbob import BBOBFunction

FigureKind = Literal[
    "aggregate_ecdf",
    "noise_final",
    "convergence_profiles",
    "dimension_final",
    "high_noise_profiles",
    "family_bars",
]
Mode = Literal["explicit", "implicit"]

QWEN14 = "qwen2.5-coder-14b-instruct-q4_k_m.gguf"
QWEN32 = "qwen2.5-coder-32b-instruct-q4_k_m.gguf"
QWEN3 = "gwdg.qwen3-coder-next"
LUNA = "openai.gpt-6-luna"
CORE_MODELS = (QWEN14, QWEN32, QWEN3, LUNA)
CORE_PROBLEMS = (1, 8, 11, 15, 21)
EXTENDED_PROBLEMS = tuple(range(1, 25))
NOISE_LEVELS = (1.0, 2.0, 10.0)
DIMENSIONS = (2, 10, 50)
FAMILIES = (
    ("Separable", tuple(range(1, 6))),
    ("Low or moderately conditioned", tuple(range(6, 10))),
    ("Highly ill-conditioned", tuple(range(10, 15))),
    ("Multimodal with adequate global structure", tuple(range(15, 20))),
    ("Multimodal with weak global structure", tuple(range(20, 25))),
)
REFERENCES = ("cmaes", "de", "pso")
FUNCTION_TITLE_CATEGORIES = {
    1: "Separable",
    8: "Low/moderate conditioning",
    11: "Ill-conditioned, unimodal",
    15: "Multimodal, adequate global structure",
    21: "Multimodal, weak global structure",
}


def _function_title(problem_id: int, detail: str = "") -> str:
    function = BBOBFunction.from_id(problem_id)
    function_name = function.function_name if function else f"Function {problem_id}"
    if problem_id == 15:
        function_name = "Rastrigin"
    name = f"{function_name} (f{problem_id})"
    category = FUNCTION_TITLE_CATEGORIES.get(
        problem_id, function.hardness_group if function else "Unknown"
    )
    title = f"{name} · {detail}" if detail else name
    return f'{title}<br><span style="font-size: 11px">({category})</span>'


@dataclass(frozen=True, slots=True)
class SeriesSpec:
    """One validated generated champion or classical solver condition."""

    label: str
    model: str | None
    mode: Mode | None
    strategy: str
    dimension: int = 10
    noise_std: float = 0.2


@dataclass(frozen=True, slots=True)
class FigurePanelSpec:
    """A panel's matched function set and its source conditions."""

    title: str
    problem_ids: tuple[int, ...]
    series: tuple[SeriesSpec, ...]
    strict_timeout: bool = True

    def __post_init__(self) -> None:
        if not self.problem_ids or not self.series:
            raise ValueError(f"Figure panel {self.title!r} has no matched data to plot")


@dataclass(frozen=True, slots=True)
class PublicationFigure:
    """One exported PNG and its panels, declared by the thesis figure contract."""

    filename: str
    kind: FigureKind
    purpose: str
    panels: tuple[FigurePanelSpec, ...]
    columns: int = 2
    family_groups: tuple[tuple[str, tuple[int, ...]], ...] = ()

    def __post_init__(self) -> None:
        if not self.panels:
            raise ValueError(f"Publication figure {self.filename!r} has no data panels")


def model_display_name(model: str) -> str:
    """Return a short consistent label without provider prefixes."""
    key = model.casefold().removeprefix("gwdg.").removeprefix("openai.").removeprefix("anthropic.")
    if key.endswith("-instruct-q4_k_m.gguf"):
        key = key.removesuffix("-instruct-q4_k_m.gguf")
    if key == "qwen2.5-coder-14b":
        return "Qwen2.5-Coder-14B"
    if key == "qwen2.5-coder-32b":
        return "Qwen2.5-Coder-32B"
    if key == "qwen3-coder-next":
        return "Qwen3-Coder-Next"
    if key in {"gpt-6-luna", "gpt-6 luna"}:
        return "GPT-6 Luna"
    if key == "claude-sonnet-5-5":
        return "Claude Sonnet 5.5"
    return model


def _condition_index(discovery: Discovery) -> dict[tuple[str, int, float, str, str], set[int]]:
    index: dict[tuple[str, int, float, str, str], set[int]] = defaultdict(set)
    for condition in discovery.eligible:
        index[
            condition.model,
            condition.dimension,
            float(condition.noise_std),
            condition.mode,
            condition.strategy,
        ].add(condition.problem_id)
    return index


def _reference_functions(
    index: dict[tuple[str, int, float, str, str], set[int]],
    dimension: int,
    noise: float,
    *,
    candidates: tuple[int, ...] = CORE_PROBLEMS,
) -> set[int]:
    functions = set(candidates)
    for reference in REFERENCES:
        functions.intersection_update(
            index.get((reference, dimension, noise, "explicit", reference), ())
        )
    return functions


def _matching_functions(
    index: dict[tuple[str, int, float, str, str], set[int]],
    models: tuple[str, ...],
    dimension: int,
    noise: float,
    *,
    mode: str = "explicit",
    strategy: str = "baseline",
    candidates: tuple[int, ...] = CORE_PROBLEMS,
) -> tuple[int, ...]:
    functions = _reference_functions(index, dimension, noise, candidates=candidates)
    for model in models:
        functions.intersection_update(index.get((model, dimension, noise, mode, strategy), ()))
    return tuple(sorted(functions))


def _series_for(
    index: dict[tuple[str, int, float, str, str], set[int]],
    models: tuple[str, ...],
    dimension: int,
    noise: float,
    functions: tuple[int, ...],
    *,
    mode: str = "explicit",
    strategy: str = "baseline",
    condition_label: str = "",
    candidates: tuple[int, ...] | None = None,
) -> tuple[SeriesSpec, ...]:
    """Include a solver only if it has every function in the panel scope."""
    series = []
    for model in models:
        available = index.get((model, dimension, noise, mode, strategy), set())
        if functions and set(functions).issubset(available):
            suffix = f" · {condition_label}" if condition_label else ""
            series.append(
                SeriesSpec(
                    model_display_name(model) + suffix,
                    model,
                    mode,
                    strategy,
                    dimension,
                    noise,
                )
            )
    refs = _reference_functions(
        index, dimension, noise, candidates=candidates if candidates is not None else functions
    )
    if functions and set(functions).issubset(refs):
        suffix = f" · {condition_label}" if condition_label else ""
        series.extend(
            SeriesSpec(label + suffix, None, None, name, dimension, noise)
            for name, label in (("cmaes", "CMA-ES"), ("de", "DE"), ("pso", "PSO"))
        )
    return tuple(series)


def _panel(
    title: str,
    functions: tuple[int, ...],
    series: tuple[SeriesSpec, ...],
    *,
    strict_timeout: bool = True,
) -> FigurePanelSpec:
    return FigurePanelSpec(title, functions, series, strict_timeout)


def _claude_models(discovery: Discovery) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                item.model
                for item in discovery.eligible
                if "claude-sonnet-5-5" in item.model.casefold()
            }
        )
    )


def _investigated_models(discovery: Discovery) -> tuple[str, ...]:
    available = {item.model for item in discovery.eligible if not item.is_reference}
    return tuple(
        model for model in (*CORE_MODELS, *_claude_models(discovery)) if model in available
    )


def _overall_figure(index: dict, kind: FigureKind = "aggregate_ecdf") -> PublicationFigure:
    panels = []
    claude = tuple(sorted({key[0] for key in index if "claude-sonnet-5-5" in key[0]}))
    for noise, label in ((0.0, "Deterministic · σ=0"), (0.2, "Stochastic · σ=0.2")):
        models = CORE_MODELS
        if claude and len(_matching_functions(index, (*CORE_MODELS, *claude), 10, noise)) == len(
            CORE_PROBLEMS
        ):
            models = (*CORE_MODELS, *claude)
        functions = _matching_functions(index, models, 10, noise)
        series = _series_for(index, models, 10, noise, functions)
        panels.append(
            _panel(
                label,
                functions,
                series,
                strict_timeout=False,
            )
        )
    return PublicationFigure(
        "01_overall_effectiveness.png",
        kind,
        "Descriptive Explicit Baseline comparison; some historical model timeout evidence is unknown. "
        "Each panel uses the validated common function intersection.",
        tuple(panels),
        columns=2,
    )


def _sweep_panels(
    index: dict,
    models: tuple[str, ...],
    *,
    dimension: int,
    levels: tuple[float, ...],
    varying: Literal["noise", "dimension"],
) -> tuple[FigurePanelSpec, ...]:
    """Group sweep points by exact function coverage so unmatched scopes stay separate."""
    by_coverage: dict[tuple[int, ...], list[SeriesSpec]] = defaultdict(list)
    coverage_records = []
    for level in levels:
        dim, noise = (dimension, level) if varying == "noise" else (int(level), 0.2)
        available_models = tuple(
            model for model in models if index.get((model, dim, noise, "explicit", "baseline"))
        )
        if not available_models:
            continue
        for model in available_models:
            matched = _matching_functions(index, (model,), dim, noise)
            if not matched:
                continue
            coverage_records.append((dim, noise, model, matched))
            condition = f"σ={noise:g}" if varying == "noise" else f"D={dim}"
            if varying == "noise":
                by_coverage[matched].extend(
                    _series_for(
                        index,
                        (model,),
                        dim,
                        noise,
                        matched,
                        condition_label=condition,
                    )
                )
    if varying == "dimension":
        claude_models = tuple(model for model in models if "claude-sonnet-5-5" in model.casefold())
        claude_has_complete_coverage = bool(claude_models) and all(
            set(CORE_PROBLEMS).issubset(index.get((model, dim, 0.2, "explicit", "baseline"), set()))
            for model in claude_models
            for dim in (10, 50)
        )
        function_scopes = (
            (CORE_PROBLEMS,)
            if claude_has_complete_coverage
            else tuple(sorted({record[3] for record in coverage_records}))
        )
        for functions in function_scopes:
            for dim, noise, model, matched in coverage_records:
                if set(functions).issubset(matched):
                    by_coverage[functions].extend(
                        _series_for(
                            index,
                            (model,),
                            dim,
                            noise,
                            functions,
                            condition_label=f"D={dim}",
                        )
                    )
    panels = []
    for functions, series in sorted(by_coverage.items()):
        # A reference point can be selected once for each available model at the same
        # setting; remove exact duplicate source conditions while retaining all models.
        unique = {}
        for item in series:
            unique[(item.label, item.model, item.dimension, item.noise_std)] = item
        if varying == "noise":
            title = f"D={dimension} · f={','.join(map(str, functions))}"
        else:
            subscripts = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
            function_names = ", ".join(f"f{problem}".translate(subscripts) for problem in functions)
            count_label = {3: "Three", 5: "Five"}.get(len(functions), str(len(functions)))
            title = f"{count_label}-function comparison ({function_names})"
        panels.append(
            _panel(
                title,
                functions,
                tuple(unique.values()),
                strict_timeout=False,
            )
        )
    return tuple(panels)


def _noise_figure(index: dict, models: tuple[str, ...]) -> PublicationFigure:
    panels = tuple(
        panel
        for dimension in (10, 50)
        for panel in _sweep_panels(
            index,
            models,
            dimension=dimension,
            levels=tuple(
                sorted({key[2] for key in index if key[0] in models and key[1] == dimension})
            ),
            varying="noise",
        )
    )
    return PublicationFigure(
        "02_noise_intensity.png",
        "noise_final",
        "Final ECDF attainment by noise coefficient; panels separate exact function coverage.",
        panels,
        columns=2,
    )


def _convergence_figure(index: dict, models: tuple[str, ...]) -> PublicationFigure:
    panels = []
    for problem in CORE_PROBLEMS:
        available = tuple(
            model
            for model in models
            if problem in index.get((model, 10, 0.2, "explicit", "baseline"), ())
        )
        refs = _reference_functions(index, 10, 0.2, candidates=(problem,))
        series = _series_for(index, available, 10, 0.2, (problem,)) if refs else ()
        if series:
            panels.append(
                _panel(
                    _function_title(problem),
                    (problem,),
                    series,
                    strict_timeout=False,
                )
            )
    return PublicationFigure(
        "03_landscape_convergence.png",
        "convergence_profiles",
        "Median clean best-so-far optimality gaps and interquartile ranges on each core function.",
        tuple(panels),
        columns=2,
    )


def _high_noise_profiles(index: dict, models: tuple[str, ...]) -> PublicationFigure:
    claude = tuple(model for model in models if "claude-sonnet-5-5" in model.casefold())
    candidates = tuple(model for model in (LUNA, *claude) if model in models)
    panels = []
    for noise in NOISE_LEVELS:
        dimension = 10
        available = tuple(
            model
            for model in candidates
            if index.get((model, dimension, noise, "explicit", "baseline"))
        )
        functions = _matching_functions(index, available, dimension, noise, candidates=(8,))
        series = _series_for(index, available, dimension, noise, functions)
        panels.append(
            _panel(
                _function_title(8, f"σ={noise:g}"),
                functions,
                series,
                strict_timeout=True,
            )
        )
    return PublicationFigure(
        "04_high_noise_rosenbrock.png",
        "high_noise_profiles",
        "Rosenbrock convergence for Luna, eligible Claude champions, and classical references.",
        tuple(panels),
        columns=3,
    )


class PublicationPlanner:
    """Build the eight figures requested for the thesis experiments chapter."""

    def __init__(self, discovery: Discovery) -> None:
        self.discovery = discovery
        self.index = _condition_index(discovery)
        self.models = _investigated_models(discovery)

    def build(self) -> tuple[PublicationFigure, ...]:
        """Return exactly eight figure specifications, with conditions from validation only."""
        if not self.discovery.eligible:
            raise ValueError(
                "No validated benchmark conditions are available for publication figures"
            )
        figures = [
            _overall_figure(self.index),
            _noise_figure(self.index, self.models),
            _convergence_figure(self.index, self.models),
            _high_noise_profiles(self.index, self.models),
            PublicationFigure(
                "05_dimensionality.png",
                "dimension_final",
                "Final ECDF attainment across dimensions at σ=0.2.",
                _sweep_panels(
                    self.index,
                    self.models,
                    dimension=10,
                    levels=DIMENSIONS,
                    varying="dimension",
                ),
                columns=2,
            ),
        ]

        full_functions = _matching_functions(
            self.index, (QWEN3,), 10, 0.2, candidates=EXTENDED_PROBLEMS
        )
        full_series = _series_for(
            self.index, (QWEN3,), 10, 0.2, full_functions, candidates=EXTENDED_PROBLEMS
        )
        full_panel = _panel(
            f"Complete BBOB suite ({len(full_functions)} functions)",
            full_functions,
            full_series,
        )
        figures.append(
            PublicationFigure(
                "06_full_suite.png",
                "aggregate_ecdf",
                "Equal-function ECDF across the validated Qwen3 and reference function suite.",
                (full_panel,),
                columns=1,
            )
        )
        figures.append(
            PublicationFigure(
                "07_function_families.png",
                "family_bars",
                "Final family ECDF attainment reusing the full-suite trials and targets.",
                (full_panel,),
                columns=1,
                family_groups=FAMILIES,
            )
        )
        figures.append(_high_noise_comparison(self.index, self.models))
        return tuple(figures)


def _high_noise_comparison(index: dict, models: tuple[str, ...]) -> PublicationFigure:
    claude = tuple(model for model in models if "claude-sonnet-5-5" in model.casefold())
    requested = tuple(model for model in (LUNA, *claude) if model in models)
    panels = []
    for noise in NOISE_LEVELS:
        for dimension in (10, 50):
            available = tuple(
                model
                for model in requested
                if set(CORE_PROBLEMS).issubset(
                    index.get((model, dimension, noise, "explicit", "baseline"), set())
                )
            )
            # Keep Luna's established five-function scope. Add Claude only when its
            # complete matched coverage is available; partial coverage is never filled.
            functions = tuple(
                problem
                for problem in CORE_PROBLEMS
                if all(
                    problem in index.get((reference, dimension, noise, "explicit", reference), ())
                    for reference in REFERENCES
                )
            )
            if LUNA not in available or len(functions) != len(CORE_PROBLEMS):
                functions = _matching_functions(index, available, dimension, noise)
            else:
                available = tuple(
                    model
                    for model in available
                    if set(functions).issubset(
                        index.get((model, dimension, noise, "explicit", "baseline"), set())
                    )
                )
            series = _series_for(index, available, dimension, noise, functions)
            panels.append(
                _panel(
                    f"D={dimension} · σ={noise:g}",
                    functions,
                    series,
                    strict_timeout=True,
                )
            )
    return PublicationFigure(
        "08_high_noise_comparison.png",
        "aggregate_ecdf",
        "Luna, validated Claude conditions, and references on matched functions.",
        tuple(panels),
        columns=2,
    )
